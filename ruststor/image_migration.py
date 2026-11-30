# Copyright (c) 2026 RustStor
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Glance zero-copy image cloning and volume migration/retype mixin for RustStor Cinder Driver."""

import logging
import time

from cinder import exception
from cinder.i18n import _

LOG = logging.getLogger(__name__)


class RustStorImageMigrationMixin(object):
    """Mixin handling Glance clone_image/copy_volume_to_image and retype/migrate_volume."""

    def _extract_ruststor_image_source(self, image_location, image_meta):
        """Parse Glance image_location / image_meta to locate a RustStor volume or snapshot.

        Supported URL schemes:
          - ruststor://<pool_id>/<volume_name>[/<snapshot_name>]
          - ruststor://<mon_authority>/<pool_id>/<volume_name>[/<snapshot_name>]
          - cinder://<volume_id> or cinder://<store_id>/<volume_id>

        Returns (src_pool_id, src_volume_name, src_snapshot_name) or (None, None, None).
        """
        default_pool = int(self.configuration.ruststor_pool_id)
        candidate_urls = []

        if isinstance(image_location, str) and image_location:
            candidate_urls.append(image_location)
        elif isinstance(image_location, (tuple, list)):
            if len(image_location) > 0 and isinstance(image_location[0], str) and image_location[0]:
                candidate_urls.append(image_location[0])
            if len(image_location) > 1 and isinstance(image_location[1], (list, tuple)):
                for loc in image_location[1]:
                    if isinstance(loc, dict) and loc.get('url'):
                        candidate_urls.append(loc['url'])
                    elif isinstance(loc, str) and loc:
                        candidate_urls.append(loc)

        for raw_url in candidate_urls:
            url = str(raw_url).strip()
            if url.startswith('ruststor://'):
                remainder = url[len('ruststor://'):].strip('/')
                parts = [p for p in remainder.split('/') if p]
                if len(parts) >= 2:
                    if parts[0].isdigit():
                        src_pool = int(parts[0])
                        src_vol = parts[1]
                        src_snap = parts[2] if len(parts) >= 3 else None
                        return src_pool, src_vol, src_snap
                    elif len(parts) >= 3 and parts[1].isdigit():
                        src_pool = int(parts[1])
                        src_vol = parts[2]
                        src_snap = parts[3] if len(parts) >= 4 else None
                        return src_pool, src_vol, src_snap
            elif url.startswith('cinder://'):
                remainder = url[len('cinder://'):].strip('/')
                parts = [p for p in remainder.split('/') if p]
                if parts:
                    cinder_vol_id = parts[-1]
                    src_vol = (
                        cinder_vol_id
                        if cinder_vol_id.startswith('volume-')
                        else f"volume-{cinder_vol_id}"
                    )
                    return default_pool, src_vol, None

        props = (image_meta or {}).get('properties') or {}
        if isinstance(props, dict):
            rs_vol = props.get('ruststor_volume_name')
            if rs_vol:
                rs_pool = int(props.get('ruststor_pool_id', default_pool))
                rs_snap = props.get('ruststor_snapshot_name')
                return rs_pool, str(rs_vol), (str(rs_snap) if rs_snap else None)
            cinder_vol_id = props.get('cinder_volume_id')
            if cinder_vol_id:
                src_vol = (
                    str(cinder_vol_id)
                    if str(cinder_vol_id).startswith('volume-')
                    else f"volume-{cinder_vol_id}"
                )
                return default_pool, src_vol, None

        return None, None, None

    def _wait_for_volume_flatten(self, pool_id, volume_name, max_retries=120, retry_interval=2):
        """Poll get_volume_info until parent_id is cleared after triggering background flatten."""
        for _ in range(max_retries):
            info = self.client.get_volume_info(pool_id, volume_name)
            if isinstance(info, dict):
                if not info.get('parent_id'):
                    return True
            elif info:
                return True
            time.sleep(retry_interval)
        raise exception.VolumeBackendAPIException(
            data=_("Timeout waiting for volume %s to flatten") % volume_name
        )

    def clone_image(self, context, volume, image_location, image_meta, image_service):
        """Create a volume efficiently from an existing Glance image stored on RustStor.

        Uses RustStor's O(1) Redo-Model snapshot & clone engine to avoid downloading
        and writing raw image blocks across the management network.

        Returns (model_update_dict, True) when fast-cloned, or (None, False) to fall back
        to standard Glance image download.
        """
        meta = image_meta or {}
        disk_format = meta.get('disk_format')
        if disk_format and str(disk_format).lower() != 'raw':
            LOG.info("Glance image %s has disk_format=%s (not raw); skipping zero-copy clone_image.",
                     meta.get('id'), disk_format)
            return None, False

        src_pool, src_vol, src_snap = self._extract_ruststor_image_source(image_location, meta)
        if not src_vol:
            return None, False

        target_pool = int(self.configuration.ruststor_pool_id)
        new_vol_name = self._get_volume_name(volume)

        LOG.info("Performing zero-copy O(1) clone_image for volume %s from %s/%s (snap=%s)",
                 new_vol_name, src_pool, src_vol, src_snap)

        try:
            should_flatten = (
                src_pool != target_pool
                or (hasattr(self, '_should_flatten_clone') and self._should_flatten_clone(volume))
            )
            if src_snap:
                self.client.clone_volume(target_pool, src_vol, src_snap, new_vol_name)
                if should_flatten:
                    self.client.flatten_volume(target_pool, new_vol_name)
            else:
                temp_snap = f"glance-snap-{volume.id}"
                self.client.create_snapshot(src_pool, src_vol, temp_snap)
                self.client.clone_volume(target_pool, src_vol, temp_snap, new_vol_name)
                if should_flatten:
                    self.client.flatten_volume(target_pool, new_vol_name)
                    self._wait_for_volume_flatten(target_pool, new_vol_name)
                self.client.delete_snapshot(src_pool, src_vol, temp_snap)

            image_bytes = int(meta.get('size') or 0)
            image_size_gb = (
                (image_bytes + (1024 ** 3 - 1)) // (1024 ** 3)
                if image_bytes > 0
                else 0
            )
            vol_size = int(getattr(volume, 'size', 0) or 0)
            if vol_size > image_size_gb:
                LOG.info("Auto-extending fast-cloned image volume %s to %sGB (image size: %sGB)",
                         new_vol_name, vol_size, image_size_gb)
                self.client.extend_volume(target_pool, new_vol_name, vol_size)

            return {'provider_location': new_vol_name}, True
        except Exception as e:
            LOG.warning("Fast clone_image failed for volume %s (%s); falling back to image copy.",
                        volume.id, e)
            return None, False

    def copy_volume_to_image(self, context, volume, image_service, image_meta):
        """Upload a Cinder volume to Glance as an O(1) RustStor snapshot reference when raw/bare."""
        meta = image_meta or {}
        image_id = meta.get('id')
        disk_format = str(meta.get('disk_format') or 'raw').lower()
        container_format = str(meta.get('container_format') or 'bare').lower()

        if disk_format == 'raw' and container_format == 'bare' and image_id:
            pool_id = int(self.configuration.ruststor_pool_id)
            vol_name = self._get_volume_name(volume)
            snap_name = f"glance-image-{image_id}"
            direct_url = f"ruststor://{pool_id}/{vol_name}/{snap_name}"

            try:
                LOG.info("Creating zero-copy Glance image snapshot %s on volume %s (url=%s)",
                         snap_name, vol_name, direct_url)
                self.client.create_snapshot(pool_id, vol_name, snap_name)

                registered = False
                if hasattr(image_service, 'add_location'):
                    image_service.add_location(
                        context,
                        image_id,
                        direct_url,
                        {'store': 'ruststor', 'pool_id': str(pool_id)},
                    )
                    registered = True

                if hasattr(image_service, 'update'):
                    image_service.update(
                        context,
                        image_id,
                        {
                            'properties': {
                                'ruststor_pool_id': str(pool_id),
                                'ruststor_volume_name': vol_name,
                                'ruststor_snapshot_name': snap_name,
                            }
                        },
                    )
                    registered = True

                if registered:
                    return
            except Exception as e:
                LOG.warning("Zero-copy copy_volume_to_image failed for volume %s (%s); "
                            "falling back to standard image upload.", volume.id, e)

        return super(RustStorImageMigrationMixin, self).copy_volume_to_image(
            context, volume, image_service, image_meta
        )

    @staticmethod
    def _parse_backend_name(host):
        """Extract backend name from OpenStack host string ('hostname@backend#pool')."""
        if not host:
            return None
        host_str = host.get('host', '') if isinstance(host, dict) else str(host)
        if '@' in host_str:
            backend_part = host_str.split('@', 1)[-1]
            return backend_part.split('#', 1)[0]
        return host_str

    def _extract_target_pool(self, host):
        """Extract target pool_id from host dict/string, or return current pool_id."""
        default_pool = int(self.configuration.ruststor_pool_id)
        if not host:
            return default_pool
        if isinstance(host, dict):
            caps = host.get('capabilities') or {}
            if caps.get('pool_id') is not None:
                try:
                    return int(caps['pool_id'])
                except (TypeError, ValueError):
                    pass
            host_str = str(host.get('host', ''))
        else:
            host_str = str(host)
        if '#' in host_str:
            try:
                return int(host_str.rsplit('#', 1)[-1])
            except ValueError:
                pass
        return default_pool

    @staticmethod
    def _extract_type_extra_specs(new_type):
        if not new_type:
            return {}
        if isinstance(new_type, dict):
            return new_type.get('extra_specs') or {}
        return getattr(new_type, 'extra_specs', None) or {}

    def _apply_retype_policies(self, pool_id, vol_name, extra_specs, model_update):
        """Apply inline compression and async mirror policies during Cinder retype."""
        new_comp = extra_specs.get('ruststor:compression') or extra_specs.get('compression')
        if new_comp:
            self.client.set_volume_compression(pool_id, vol_name, str(new_comp).strip().lower())

        rep_val = (
            extra_specs.get('replication_enabled')
            if 'replication_enabled' in extra_specs
            else extra_specs.get('ruststor:replication_enabled')
        )
        if rep_val is not None:
            rep_norm = str(rep_val).strip().lower()
            if rep_norm in ('<is> true', 'true', '1', 'yes'):
                rep_devices = (
                    self._parse_replication_devices()
                    if hasattr(self, '_parse_replication_devices')
                    else []
                )
                target = rep_devices[0] if rep_devices else {}
                remote_mon = target.get('monitor_addr', '127.0.0.1:6001')
                remote_pool = target.get('pool_name', 'dr-pool')
                rpo = int(target.get('rpo_interval_secs', 60))
                self.client.enable_volume_mirror(
                    pool_id, vol_name, remote_mon, remote_pool, rpo_interval_secs=rpo
                )
                model_update['replication_status'] = 'enabled'
            elif rep_norm in ('<is> false', 'false', '0', 'no'):
                self.client.disable_volume_mirror(pool_id, vol_name)
                model_update['replication_status'] = 'disabled'

    def retype(self, context, volume, new_type, diff, host):
        """Convert the volume to be of the new type (QoS, inline compression, DR mirror, or cross-pool)."""
        LOG.info("Retyping volume %s to new type %s", volume.id, new_type)

        my_backend = self.configuration.safe_get('volume_backend_name') or 'RustStor'
        dest_backend = self._parse_backend_name(host)
        if dest_backend and dest_backend != my_backend:
            LOG.warning("Cannot retype volume %s to a different backend: %s (ours: %s)",
                        volume.id, dest_backend, my_backend)
            return False, None

        extra_specs = self._extract_type_extra_specs(new_type)
        new_qos_group = extra_specs.get('ruststor:qos_group', 'default')

        source_pool = int(self.configuration.ruststor_pool_id)
        target_pool = self._extract_target_pool(host)

        if target_pool != source_pool:
            migrated, model_update = self.migrate_volume(
                context, volume, host, new_type=new_type
            )
            if not migrated:
                return False, None
            model_update = dict(model_update or {})
            dest_vol_name = (
                model_update.get('provider_location')
                or self._get_volume_name(volume)
            )
            try:
                self.client.update_volume_qos(target_pool, dest_vol_name, new_qos_group)
                self._apply_retype_policies(target_pool, dest_vol_name, extra_specs, model_update)
                return True, model_update
            except Exception as e:
                LOG.error("Failed to update policies after cross-pool retype of %s: %s",
                          volume.id, e)
                return False, None

        vol_name = self._get_volume_name(volume)
        LOG.info("Updating QoS/policies of volume %s in pool %s (qos=%s)",
                 vol_name, source_pool, new_qos_group)
        try:
            model_update = {}
            self.client.update_volume_qos(source_pool, vol_name, new_qos_group)
            self._apply_retype_policies(source_pool, vol_name, extra_specs, model_update)
            return True, (model_update if model_update else None)
        except Exception as e:
            LOG.error("Failed to retype volume %s: %s", volume.id, e)
            return False, None

    def migrate_volume(self, context, volume, host, new_type=None):
        """Migrate the volume to the specified host/pool using storage-assisted migration."""
        LOG.info("Starting Storage-Assisted Migration for volume %s to host %s", volume.id, host)

        backend_name = None
        target_pool = None

        if host and 'capabilities' in host:
            backend_name = host['capabilities'].get('volume_backend_name')
            target_pool = host['capabilities'].get('pool_id')

        if not backend_name:
            host_str = host.get('host', '') if isinstance(host, dict) else str(host)
            if '#' in host_str:
                parts = host_str.split('#')
                pool_part = parts[-1]
                backend_part = parts[0].split('@')[-1]
                backend_name = backend_part
                try:
                    target_pool = int(pool_part)
                except ValueError:
                    target_pool = None
            else:
                backend_name = host_str.split('@')[-1]

        my_backend = self.configuration.safe_get('volume_backend_name') or 'RustStor'
        if backend_name != my_backend:
            LOG.warning("Destination backend %s does not match RustStor. "
                        "Falling back to host-assisted migration.", backend_name)
            return False, None

        if target_pool is None:
            target_pool = self.configuration.ruststor_pool_id

        source_pool = self.configuration.ruststor_pool_id
        if int(source_pool) == int(target_pool):
            LOG.info("Source and target pools are identical. Nothing to migrate.")
            return True, None

        vol_name = self._get_volume_name(volume)
        LOG.info("Migrating volume %s from pool %s to pool %s via backend QUIC network",
                 vol_name, source_pool, target_pool)

        temp_snap = "migrate-snap-%s" % volume.id
        temp_vol = "volume-%s-migrating" % volume.id

        try:
            self.client.create_snapshot(source_pool, vol_name, temp_snap)
            self.client.clone_volume(target_pool, vol_name, temp_snap, temp_vol)
            self.client.flatten_volume(target_pool, temp_vol)
            self._wait_for_volume_flatten(target_pool, temp_vol)

            try:
                self.client.delete_snapshot(source_pool, vol_name, temp_snap)
            except Exception as e:
                LOG.warning("Failed to clean up temporary migration snapshot: %s", e)

            try:
                self.client.delete_volume(source_pool, vol_name)
            except Exception as e:
                LOG.warning("Failed to clean up old source volume: %s", e)

            model_update = {
                'provider_location': temp_vol,
                '_name_id': volume.id,
            }
            LOG.info("Storage-Assisted Migration completed successfully for volume %s!", volume.id)
            return True, model_update

        except Exception as e:
            LOG.error("Failed storage-assisted migration for volume %s: %s. "
                      "Falling back to host-assisted.", volume.id, e)
            try:
                self.client.delete_volume(target_pool, temp_vol)
            except Exception:
                pass
            return False, None

    def update_migrated_volume(self, context, volume, new_volume,
                               original_volume_status):
        """Finalize volume naming after host-assisted or Nova live block migration."""
        pool_id = self.configuration.ruststor_pool_id
        current_name = self._get_volume_name(new_volume)
        original_name = "volume-%s" % volume.id
        new_name_id = (
            new_volume.get('_name_id') or new_volume.get('id')
            if isinstance(new_volume, dict)
            else getattr(new_volume, '_name_id', None) or new_volume.id
        )

        if original_volume_status == 'available' and current_name != original_name:
            try:
                self.client.rename_volume(pool_id, current_name, original_name)
                return {
                    '_name_id': None,
                    'provider_location': original_name,
                }
            except Exception as e:
                LOG.warning(
                    "Unable to rename migrated volume %s to %s on backend (%s); "
                    "retaining provider_location=%s.",
                    current_name, original_name, e, current_name,
                )

        return {
            '_name_id': new_name_id,
            'provider_location': current_name,
        }
