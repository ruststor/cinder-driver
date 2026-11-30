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

import logging

from cinder import exception
from cinder.i18n import _
from cinder.volume import driver

try:
    from . import client
    from . import connection
    from . import image_migration
    from . import management_backup
    from . import options
except ImportError:
    from ruststor import client
    from ruststor import connection
    from ruststor import image_migration
    from ruststor import management_backup
    from ruststor import options

LOG = logging.getLogger(__name__)


class RustStorDriver(
    connection.RustStorConnectionMixin,
    image_migration.RustStorImageMigrationMixin,
    management_backup.RustStorManagementBackupMixin,
    driver.VolumeDriver,
):
    """OpenStack Cinder Volume Driver for RustStor (Native QEMU/Libvirt & NVMe-oF)."""

    VERSION = '1.2.149'
    CI_WIKI_NAME = 'RustStor_CI'

    def __init__(self, *args, **kwargs):
        super(RustStorDriver, self).__init__(*args, **kwargs)
        self.configuration.append_config_values(options.ruststor_opts)
        self.client = None

    def _get_volume_name(self, volume):
        if not volume:
            return None
        if isinstance(volume, dict):
            return volume.get('provider_location') or ("volume-%s" % volume.get('id'))
        provider_location = getattr(volume, 'provider_location', None)
        if provider_location and not isinstance(provider_location, (str, bytes)):
            provider_location = None
        return provider_location or ("volume-%s" % volume.id)

    def _get_snapshot_name(self, snapshot):
        if not snapshot:
            return None
        if isinstance(snapshot, dict):
            return snapshot.get('provider_location') or ("snapshot-%s" % snapshot.get('id'))
        provider_location = getattr(snapshot, 'provider_location', None)
        if provider_location and not isinstance(provider_location, (str, bytes)):
            provider_location = None
        return provider_location or ("snapshot-%s" % snapshot.id)

    def _get_snapshot_volume_name(self, snapshot):
        if not snapshot:
            return None
        parent_vol = snapshot.get('volume') if isinstance(snapshot, dict) else getattr(snapshot, 'volume', None)
        if parent_vol is not None:
            if isinstance(parent_vol, dict):
                return self._get_volume_name(parent_vol)
            vol_prov = getattr(parent_vol, 'provider_location', None)
            vol_id = getattr(parent_vol, 'id', None)
            if isinstance(vol_prov, (str, bytes)) or isinstance(vol_id, (str, bytes)):
                return self._get_volume_name(parent_vol)
        snap_vol_id = snapshot.get('volume_id') if isinstance(snapshot, dict) else getattr(snapshot, 'volume_id', None)
        return "volume-%s" % snap_vol_id

    def do_setup(self, context):
        """Instantiate common class and log in to storage system."""
        api_url = self.configuration.ruststor_api_url
        api_user = self.configuration.ruststor_api_user
        api_password = self.configuration.ruststor_api_password

        if not api_url:
            msg = _("ruststor_api_url is not configured.")
            LOG.error(msg)
            raise exception.InvalidConfigurationValue(msg)

        self.client = client.RustStorClient(
            api_url=api_url,
            api_user=api_user,
            api_password=api_password,
        )

    def check_for_setup_error(self):
        """Verify that the cluster is healthy and accessible."""
        try:
            self.client.check_cluster_status()
        except Exception as e:
            msg = _("Failed to verify RustStor cluster health: %s") % e
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def get_volume_stats(self, refresh=False):
        """Return the current state of the volume service."""
        total_gb, free_gb = self.client.get_cluster_stats()

        backend_name = self.configuration.safe_get('volume_backend_name') or 'RustStor'
        protocol_mode = getattr(self.configuration, 'ruststor_protocol_mode', 'nvmeof')
        if not isinstance(protocol_mode, str) or protocol_mode not in ('nvmeof', 'native'):
            protocol_mode = 'nvmeof'
        storage_protocol = 'ruststor' if protocol_mode == 'native' else 'nvmeof'

        rep_devices = self._parse_replication_devices()
        rep_targets = [d.get('backend_id') for d in rep_devices if d.get('backend_id')]

        stats = {
            'volume_backend_name': backend_name,
            'vendor_name': 'RustStor',
            'driver_version': self.VERSION,
            'storage_protocol': storage_protocol,
            'total_capacity_gb': total_gb,
            'free_capacity_gb': free_gb,
            'reserved_percentage': self.configuration.reserved_percentage,
            'QoS_support': True,
            'multiattach': True,
            'online_extend_support': True,
            'thin_provisioning_support': True,
            'clone_across_pools': True,
            'revert_to_snapshot_support': True,
            'consistent_group_snapshot_enabled': True,
            'replication_enabled': bool(rep_targets),
            'replication_targets': rep_targets,
        }
        return stats

    def _parse_replication_devices(self):
        """Parse replication_device configuration into a list of dicts."""
        raw = getattr(self.configuration, 'replication_device', None)
        if not raw or not isinstance(raw, (list, tuple)):
            return []
        devices = []
        for entry in raw:
            if isinstance(entry, dict):
                devices.append(entry)
            elif isinstance(entry, str):
                dev = {}
                for part in entry.split(','):
                    if ':' in part:
                        k, v = part.split(':', 1)
                        dev[k.strip()] = v.strip()
                if dev:
                    devices.append(dev)
        return devices

    def _is_replication_enabled(self, volume):
        """Return True if volume_type extra_specs requests Async Mirror DR."""
        vol_type = getattr(volume, 'volume_type', None)
        if not vol_type and isinstance(volume, dict):
            vol_type = volume.get('volume_type')
        extra_specs = getattr(vol_type, 'extra_specs', None) if vol_type else None
        if extra_specs is None and isinstance(vol_type, dict):
            extra_specs = vol_type.get('extra_specs')
        if not isinstance(extra_specs, dict):
            return False
        val = extra_specs.get('replication_enabled') or extra_specs.get('ruststor:replication_enabled')
        return str(val).strip().lower() in ('<is> true', 'true', '1', 'yes')

    _IOTUNE_KEYS = frozenset([
        'total_bytes_sec', 'read_bytes_sec', 'write_bytes_sec',
        'total_iops_sec', 'read_iops_sec', 'write_iops_sec',
        'total_bytes_sec_max', 'read_bytes_sec_max', 'write_bytes_sec_max',
        'total_iops_sec_max', 'read_iops_sec_max', 'write_iops_sec_max',
        'size_iops_sec',
    ])

    def _extract_qos_specs(self, volume):
        """Extract Libvirt <iotune> QoS parameters from Cinder volume_type."""
        vol_type = getattr(volume, 'volume_type', None)
        if not vol_type and isinstance(volume, dict):
            vol_type = volume.get('volume_type')
        if not vol_type:
            return None

        qos = {}

        extra_specs = getattr(vol_type, 'extra_specs', None)
        if extra_specs is None and isinstance(vol_type, dict):
            extra_specs = vol_type.get('extra_specs')
        if isinstance(extra_specs, dict):
            for k, v in extra_specs.items():
                clean_k = k[4:] if k.startswith('qos:') else k
                if clean_k in self._IOTUNE_KEYS and v is not None:
                    qos[clean_k] = str(v)

        qos_specs_obj = getattr(vol_type, 'qos_specs', None)
        if qos_specs_obj is None and isinstance(vol_type, dict):
            qos_specs_obj = vol_type.get('qos_specs')
        if qos_specs_obj:
            specs_dict = getattr(qos_specs_obj, 'specs', None)
            if specs_dict is None and isinstance(qos_specs_obj, dict):
                specs_dict = qos_specs_obj.get('specs', qos_specs_obj)
            if isinstance(specs_dict, dict):
                for k, v in specs_dict.items():
                    clean_k = k[4:] if k.startswith('qos:') else k
                    if clean_k in self._IOTUNE_KEYS and v is not None:
                        qos[clean_k] = str(v)

        return qos if qos else None

    def create_volume(self, volume):
        """Creates a volume in RustStor."""
        pool_id = self.configuration.ruststor_pool_id
        size_gb = volume.size
        vol_name = "volume-%s" % volume.id

        qos_group = "default"
        if getattr(volume, 'volume_type', None) and getattr(volume.volume_type, 'extra_specs', None):
            qos_group = volume.volume_type.extra_specs.get('ruststor:qos_group', 'default')

        LOG.info("Creating RustStor volume %s in pool %s (Size: %sGB, QoS: %s)",
                 vol_name, pool_id, size_gb, qos_group)

        try:
            self.client.create_volume(pool_id, vol_name, size_gb, qos_group)
            model_update = {'provider_location': vol_name}
            if self._is_replication_enabled(volume):
                rep_devices = self._parse_replication_devices()
                if rep_devices:
                    target = rep_devices[0]
                    remote_mon = target.get('monitor_addr', '127.0.0.1:6001')
                    remote_pool = target.get('pool_name', 'dr-pool')
                    rpo = int(target.get('rpo_interval_secs', 60))
                    self.client.enable_volume_mirror(
                        pool_id, vol_name, remote_mon, remote_pool, rpo_interval_secs=rpo
                    )
                    model_update['replication_status'] = 'enabled'
        except Exception as e:
            msg = _("Failed to create volume %s: %s") % (vol_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        return model_update

    def delete_volume(self, volume):
        """Deletes a logical volume."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)

        LOG.info("Deleting RustStor volume %s", vol_name)
        try:
            self.client.delete_volume(pool_id, vol_name)
        except Exception as e:
            if 'not found' in str(e).lower():
                LOG.warning("Volume %s not found on deletion, ignoring.", vol_name)
                return
            msg = _("Failed to delete volume %s: %s") % (vol_name, e)
            LOG.error(msg)
            raise exception.VolumeIsBusy(volume_name=vol_name)

    def extend_volume(self, volume, new_size):
        """Extend an existing volume."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)
        LOG.info("Extending RustStor volume %s in pool %s to %sGB", vol_name, pool_id, new_size)
        try:
            self.client.extend_volume(pool_id, vol_name, new_size)
        except Exception as e:
            msg = _("Failed to extend volume %s: %s") % (vol_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def create_snapshot(self, snapshot):
        """Creates a snapshot."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_snapshot_volume_name(snapshot)
        snap_name = self._get_snapshot_name(snapshot)

        LOG.info("Creating snapshot %s for volume %s", snap_name, vol_name)
        try:
            self.client.create_snapshot(pool_id, vol_name, snap_name)
        except Exception as e:
            msg = _("Failed to create snapshot %s: %s") % (snap_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)
        return {'provider_location': snap_name}

    def delete_snapshot(self, snapshot):
        """Deletes a snapshot."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_snapshot_volume_name(snapshot)
        snap_name = self._get_snapshot_name(snapshot)

        LOG.info("Deleting snapshot %s", snap_name)
        try:
            self.client.delete_snapshot(pool_id, vol_name, snap_name)
        except Exception as e:
            if 'not found' in str(e).lower():
                LOG.warning("Snapshot %s not found on deletion, ignoring.", snap_name)
                return
            msg = _("Failed to delete snapshot %s: %s") % (snap_name, e)
            LOG.error(msg)
            raise exception.SnapshotIsBusy(snapshot_name=snap_name)

    def revert_to_snapshot(self, context, volume, snapshot):
        """Revert a volume in-place to a point-in-time snapshot in O(1)."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)
        snap_name = self._get_snapshot_name(snapshot)

        LOG.info("Reverting volume %s in pool %s to snapshot %s in O(1)",
                 vol_name, pool_id, snap_name)
        try:
            self.client.rollback_snapshot(pool_id, vol_name, snap_name)
            vol_size = int(getattr(volume, 'size', 0) or 0)
            snap_size = int(getattr(snapshot, 'volume_size', 0) or 0)
            if vol_size > snap_size > 0:
                LOG.info("Re-extending reverted volume %s from snapshot size %sGB to %sGB",
                         vol_name, snap_size, vol_size)
                self.client.extend_volume(pool_id, vol_name, vol_size)
        except Exception as e:
            msg = _("Failed to revert volume %s to snapshot %s: %s") % (vol_name, snap_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def _should_flatten_clone(self, volume):
        """Return True if volume_type extra_specs requests background clone flattening."""
        vol_type = getattr(volume, 'volume_type', None)
        if not vol_type and isinstance(volume, dict):
            vol_type = volume.get('volume_type')
        extra_specs = getattr(vol_type, 'extra_specs', None) if vol_type else None
        if extra_specs is None and isinstance(vol_type, dict):
            extra_specs = vol_type.get('extra_specs')
        if not isinstance(extra_specs, dict):
            return False
        val = extra_specs.get('ruststor:flatten_on_clone')
        return str(val).strip().lower() in ('true', '1', 'yes')

    def create_volume_from_snapshot(self, volume, snapshot):
        """Creates a volume from a snapshot (Clone)."""
        pool_id = self.configuration.ruststor_pool_id
        snap_name = self._get_snapshot_name(snapshot)
        src_vol_name = self._get_snapshot_volume_name(snapshot)
        new_vol_name = self._get_volume_name(volume)

        LOG.info("Creating volume %s from snapshot %s", new_vol_name, snap_name)
        try:
            self.client.clone_volume(pool_id, src_vol_name, snap_name, new_vol_name)

            if volume.size > snapshot.volume_size:
                LOG.info("Extending cloned volume %s from %sGB to %sGB",
                         new_vol_name, snapshot.volume_size, volume.size)
                self.client.extend_volume(pool_id, new_vol_name, volume.size)

            if self._should_flatten_clone(volume):
                self.client.flatten_volume(pool_id, new_vol_name)
        except Exception as e:
            msg = _("Failed to clone volume from snapshot %s: %s") % (snap_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)
        return {'provider_location': new_vol_name}

    def create_cloned_volume(self, volume, src_vref):
        """Creates a clone of the specified volume."""
        pool_id = self.configuration.ruststor_pool_id
        temp_snap_name = "temp-snap-%s" % volume.id
        src_vol_name = self._get_volume_name(src_vref)
        new_vol_name = self._get_volume_name(volume)

        LOG.info("Creating cloned volume %s from source %s", new_vol_name, src_vol_name)
        try:
            self.client.create_snapshot(pool_id, src_vol_name, temp_snap_name)
            self.client.clone_volume(pool_id, src_vol_name, temp_snap_name, new_vol_name)
            if self._should_flatten_clone(volume):
                self.client.flatten_volume(pool_id, new_vol_name)
                self._wait_for_volume_flatten(pool_id, new_vol_name)
            self.client.delete_snapshot(pool_id, src_vol_name, temp_snap_name)

            if volume.size > src_vref.size:
                LOG.info("Extending cloned volume %s from %sGB to %sGB",
                         new_vol_name, src_vref.size, volume.size)
                self.client.extend_volume(pool_id, new_vol_name, volume.size)
        except Exception as e:
            msg = _("Failed to create cloned volume %s: %s") % (new_vol_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)
        return {'provider_location': new_vol_name}

    def failover_host(self, context, volumes, secondary_id=None, groups=None):
        """Cinder Volume Replication v2.1 failover/failback orchestration."""
        rep_devices = self._parse_replication_devices()
        if not rep_devices:
            msg = _("No replication_device configured for failover.")
            raise exception.VolumeBackendAPIException(data=msg)

        valid_ids = [d.get('backend_id') for d in rep_devices if d.get('backend_id')]
        if secondary_id == 'default':
            target_id = 'default'
        elif secondary_id is None:
            target_id = valid_ids[0]
        elif secondary_id in valid_ids:
            target_id = secondary_id
        else:
            invalid_exc = getattr(
                exception, 'InvalidReplicationTarget', exception.VolumeBackendAPIException
            )
            raise invalid_exc(reason=_("Invalid secondary_id: %s") % secondary_id)

        pool_id = self.configuration.ruststor_pool_id
        volume_updates = []
        for vol in (volumes or []):
            vol_id = vol.get('id') if isinstance(vol, dict) else getattr(vol, 'id', None)
            vol_name = self._get_volume_name(vol)
            try:
                if target_id == 'default':
                    self.client.resync_volume_mirror(pool_id, vol_name)
                    self.client.promote_volume_mirror(pool_id, vol_name, force=True)
                    rep_status = 'enabled'
                else:
                    self.client.promote_volume_mirror(pool_id, vol_name, force=True)
                    rep_status = 'failed-over'
                volume_updates.append({
                    'volume_id': vol_id,
                    'updates': {
                        'replication_status': rep_status,
                        'provider_location': vol_name,
                    },
                })
            except Exception as e:
                LOG.error("Failover failed for volume %s: %s", vol_name, e)
                volume_updates.append({
                    'volume_id': vol_id,
                    'updates': {'status': 'error', 'replication_status': 'failover-error'},
                })

        group_updates = []
        for grp in (groups or []):
            grp_id = grp.get('id') if isinstance(grp, dict) else getattr(grp, 'id', None)
            group_updates.append({
                'group_id': grp_id,
                'updates': {'replication_status': 'failed-over' if target_id != 'default' else 'enabled'},
            })

        if groups is not None:
            return target_id, volume_updates, group_updates
        return target_id, volume_updates

    def failover(self, context, volumes, secondary_id=None, groups=None):
        """Two-phase Cinder Replication v2.1 failover step 1."""
        return self.failover_host(context, volumes, secondary_id=secondary_id, groups=groups)

    def failover_completed(self, context, secondary_id=None):
        """Two-phase Cinder Replication v2.1 failover step 2."""
        LOG.info("RustStor replication failover_completed to %s", secondary_id)
