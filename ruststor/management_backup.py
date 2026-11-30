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

"""Consistency groups, manage/unmanage, and S3/MinIO backup mixin for RustStor Cinder Driver."""

import logging
import time

from cinder import exception
from cinder.i18n import _

LOG = logging.getLogger(__name__)


class RustStorManagementBackupMixin(object):
    """Mixin handling volume groups, manage/unmanage, and storage-assisted backups."""

    def create_group(self, context, group):
        """Creates a group."""
        LOG.info("Creating volume group %s", group.id)
        return {'status': 'available'}

    def delete_group(self, context, group, volumes):
        """Deletes a group."""
        LOG.info("Deleting volume group %s", group.id)
        return {'status': 'deleted'}, [{'id': vol.id, 'status': 'deleted'} for vol in volumes]

    def update_group(self, context, group, add_volumes=None, remove_volumes=None):
        """Updates a group."""
        LOG.info("Updating volume group %s", group.id)
        return {'status': 'available'}, None, None

    def create_group_snapshot(self, context, group_snapshot, snapshots):
        """Creates a group_snapshot."""
        pool_id = self.configuration.ruststor_pool_id
        snap_name = "group-snapshot-%s" % group_snapshot.id
        volume_names = [self._get_snapshot_volume_name(snap) for snap in snapshots]

        LOG.info("Creating group snapshot %s for volumes %s", snap_name, volume_names)
        try:
            self.client.create_group_snapshot(pool_id, volume_names, snap_name)
        except Exception as e:
            msg = _("Failed to create group snapshot %s: %s") % (snap_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        return {'status': 'available'}, [{'id': snap.id, 'status': 'available'} for snap in snapshots]

    def delete_group_snapshot(self, context, group_snapshot, snapshots):
        """Deletes a group_snapshot."""
        pool_id = self.configuration.ruststor_pool_id
        snap_name = "group-snapshot-%s" % group_snapshot.id
        volume_names = [self._get_snapshot_volume_name(snap) for snap in snapshots]

        try:
            self.client.delete_group_snapshot(pool_id, volume_names, snap_name)
        except Exception as e:
            msg = _("Failed to delete group snapshot %s: %s") % (snap_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        return {'status': 'deleted'}, [{'id': snap.id, 'status': 'deleted'} for snap in snapshots]

    def create_group_from_src(self, context, group, volumes,
                              group_snapshot=None, snapshots=None,
                              source_group=None, source_vols=None):
        """Creates a volume group from a group snapshot or a source volume group."""
        pool_id = self.configuration.ruststor_pool_id
        volume_model_updates = []

        try:
            if group_snapshot and snapshots:
                default_snap_name = "group-snapshot-%s" % group_snapshot.id
                for vol, snap in zip(volumes, snapshots):
                    src_vol_name = self._get_snapshot_volume_name(snap)
                    prov_snap = getattr(snap, 'provider_location', None)
                    snap_name = (
                        prov_snap
                        if isinstance(prov_snap, str) and prov_snap
                        else default_snap_name
                    )
                    dest_vol_name = "volume-%s" % vol.id
                    self.client.clone_volume(
                        pool_id, src_vol_name, snap_name, dest_vol_name
                    )
                    snap_size = getattr(snap, 'volume_size', getattr(snap, 'size', vol.size))
                    if isinstance(snap_size, int) and vol.size > snap_size:
                        self.client.extend_volume(pool_id, dest_vol_name, vol.size)
                    volume_model_updates.append({
                        'id': vol.id,
                        'status': 'available',
                        'provider_location': dest_vol_name,
                    })
            elif source_group and source_vols:
                for vol, src_vol in zip(volumes, source_vols):
                    res = self.create_cloned_volume(vol, src_vol)
                    volume_model_updates.append({
                        'id': vol.id,
                        'status': 'available',
                        'provider_location': res.get('provider_location', "volume-%s" % vol.id),
                    })
            else:
                msg = _("create_group_from_src requires either (group_snapshot, snapshots) "
                        "or (source_group, source_vols).")
                raise exception.InvalidInput(reason=msg)
        except Exception as e:
            msg = _("Failed to create group %s from source: %s") % (group.id, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        return {'status': 'available'}, volume_model_updates

    def manage_existing(self, volume, existing_ref):
        """Brings an existing RustStor volume under Cinder management."""
        pool_id = self.configuration.ruststor_pool_id
        src_name = existing_ref.get('source-name')
        if not src_name:
            msg = _("Manage existing volume requires 'source-name' in existing_ref.")
            raise exception.InvalidInput(reason=msg)

        dest_name = "volume-%s" % volume.id
        LOG.info("Managing existing volume %s as %s", src_name, dest_name)

        try:
            info = self.client.get_volume_info(pool_id, src_name)
            if not info:
                raise exception.VolumeNotFound(volume_id=src_name)

            self.client.rename_volume(pool_id, src_name, dest_name)
            return {'provider_location': dest_name}
        except Exception as e:
            msg = _("Failed to manage existing volume %s: %s") % (src_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def manage_existing_get_size(self, volume, existing_ref):
        """Return size of volume to be managed by manage_existing."""
        pool_id = self.configuration.ruststor_pool_id
        src_name = existing_ref.get('source-name')
        if not src_name:
            msg = _("Manage existing volume requires 'source-name' in existing_ref.")
            raise exception.InvalidInput(reason=msg)

        try:
            info = self.client.get_volume_info(pool_id, src_name)
            if not info:
                raise exception.VolumeNotFound(volume_id=src_name)

            size_bytes = int(info.get('size_bytes', 0))
            size_gb = size_bytes // (1024 * 1024 * 1024)
            if size_gb == 0 and size_bytes > 0:
                size_gb = 1
            return size_gb
        except Exception as e:
            msg = _("Failed to get size of existing volume %s: %s") % (src_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def unmanage(self, volume):
        """Removes the specified volume from Cinder management without deleting on backend."""
        LOG.info("Unmanaging volume %s. It will remain intact on the RustStor backend.", volume.id)

    def manage_existing_snapshot(self, snapshot, existing_ref):
        """Brings an existing RustStor snapshot under Cinder management."""
        pool_id = self.configuration.ruststor_pool_id
        src_name = (existing_ref or {}).get('source-name')
        if not src_name:
            msg = _("Manage existing snapshot requires 'source-name' in existing_ref.")
            raise exception.InvalidInput(reason=msg)

        vol_name = self._get_snapshot_volume_name(snapshot)

        LOG.info("Managing existing snapshot %s on volume %s", src_name, vol_name)
        try:
            snaps = self.client.list_snapshots(pool_id, vol_name)
            matched = False
            for s in snaps:
                s_name = s.get('name') if isinstance(s, dict) else str(s)
                if s_name == src_name or s_name == f"{vol_name}@{src_name}":
                    matched = True
                    break
            if not matched:
                raise exception.SnapshotNotFound(snapshot_id=src_name)
            return {'provider_location': src_name}
        except Exception as e:
            msg = _("Failed to manage existing snapshot %s: %s") % (src_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def manage_existing_snapshot_get_size(self, snapshot, existing_ref):
        """Return size in GB of snapshot to be managed by manage_existing_snapshot."""
        src_name = (existing_ref or {}).get('source-name')
        if not src_name:
            msg = _("Manage existing snapshot requires 'source-name' in existing_ref.")
            raise exception.InvalidInput(reason=msg)

        vol_name = self._get_snapshot_volume_name(snapshot)
        return self.manage_existing_get_size(snapshot, {'source-name': vol_name})

    def unmanage_snapshot(self, snapshot):
        """Removes the specified snapshot from Cinder management without deleting on backend."""
        LOG.info("Unmanaging snapshot %s. It will remain intact on the RustStor backend.",
                 snapshot.id)

    def get_manageable_volumes(self, cinder_volumes, marker, limit, offset,
                               sort_keys, sort_dirs):
        """List volumes on the RustStor backend available for management by Cinder."""
        pool_id = self.configuration.ruststor_pool_id
        managed_names = set()
        for c_vol in (cinder_volumes or []):
            managed_names.add(self._get_volume_name(c_vol))
            c_id = c_vol.get('id') if isinstance(c_vol, dict) else getattr(c_vol, 'id', None)
            if c_id:
                managed_names.add(f"volume-{c_id}")

        try:
            backend_vols = self.client.list_volumes(pool_id)
        except Exception as e:
            msg = _("Failed to list manageable volumes in pool %s: %s") % (pool_id, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        entries = []
        for vol in backend_vols:
            if not isinstance(vol, dict):
                continue
            if vol.get('is_snapshot') or vol.get('is_ghost'):
                continue
            name = vol.get('name')
            if not name:
                continue
            size_bytes = int(vol.get('size_bytes', vol.get('size', 0)) or 0)
            size_gb = max(1, size_bytes // (1024 ** 3)) if size_bytes > 0 else 0
            in_use = name in managed_names
            entries.append({
                'reference': {'source-name': name},
                'size': size_gb,
                'safe_to_manage': not in_use,
                'reason_not_safe': 'Volume already managed by Cinder' if in_use else None,
                'cinder_id': None,
                'extra_info': {'pool_id': pool_id, 'id': vol.get('id')},
            })
        return entries

    def get_manageable_snapshots(self, cinder_snapshots, marker, limit, offset,
                                 sort_keys, sort_dirs):
        """List snapshots on the RustStor backend available for management by Cinder."""
        pool_id = self.configuration.ruststor_pool_id
        managed_snaps = set()
        for c_snap in (cinder_snapshots or []):
            s_id = c_snap.get('id') if isinstance(c_snap, dict) else getattr(c_snap, 'id', None)
            if s_id:
                managed_snaps.add(f"snapshot-{s_id}")
            prov = (
                c_snap.get('provider_location')
                if isinstance(c_snap, dict)
                else getattr(c_snap, 'provider_location', None)
            )
            if isinstance(prov, str) and prov:
                managed_snaps.add(prov)

        try:
            backend_vols = self.client.list_volumes(pool_id)
        except Exception as e:
            msg = _("Failed to list manageable snapshots in pool %s: %s") % (pool_id, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        entries = []
        for vol in backend_vols:
            if not isinstance(vol, dict) or not vol.get('is_snapshot') or vol.get('is_ghost'):
                continue
            full_name = vol.get('name', '')
            if '@' in full_name:
                vol_name, snap_name = full_name.split('@', 1)
            else:
                vol_name, snap_name = full_name, full_name
            size_bytes = int(vol.get('size_bytes', vol.get('size', 0)) or 0)
            size_gb = max(1, size_bytes // (1024 ** 3)) if size_bytes > 0 else 0
            in_use = snap_name in managed_snaps or full_name in managed_snaps
            entries.append({
                'reference': {'source-name': snap_name},
                'size': size_gb,
                'safe_to_manage': not in_use,
                'reason_not_safe': 'Snapshot already managed by Cinder' if in_use else None,
                'cinder_id': None,
                'extra_info': {'pool_id': pool_id, 'volume_name': vol_name},
                'source_reference': {'source-name': vol_name},
            })
        return entries

    def backup_volume(self, context, backup, backup_service):
        """Create a new backup for the specified volume."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_snapshot_volume_name(backup)
        backup_id = backup.id

        s3_endpoint = self.configuration.safe_get('backup_s3_endpoint') or 'http://127.0.0.1:9000'
        s3_bucket = self.configuration.safe_get('backup_s3_bucket') or 'cinder-backups'
        s3_access = self.configuration.safe_get('backup_s3_access') or ''
        s3_secret = self.configuration.safe_get('backup_s3_secret') or ''

        LOG.info("Initiating storage-assisted backup for volume %s to S3 bucket %s (Backup ID: %s)",
                 vol_name, s3_bucket, backup_id)

        try:
            task_id = self.client.backup_volume(
                pool_id, vol_name, s3_endpoint, s3_bucket, s3_access, s3_secret, backup_id
            )

            poll_interval = 1.0
            max_poll_interval = 10.0
            while True:
                status_res = self.client.get_backup_status(task_id)
                status = status_res.get('status', 'failed')
                progress = status_res.get('progress', 0.0)
                LOG.info("Backup Task %s: Status: %s, Progress: %d%%",
                         task_id, status, int(progress * 100))

                if status == 'completed':
                    break
                elif status == 'failed':
                    raise exception.VolumeBackendAPIException(
                        data=_("Storage-assisted backup task %s failed.") % task_id
                    )
                time.sleep(poll_interval)
                poll_interval = min(poll_interval * 1.5, max_poll_interval)

            LOG.info("Storage-assisted backup for volume %s completed successfully.", vol_name)
        except Exception as e:
            msg = _("Failed to execute storage-assisted backup for volume %s: %s") % (vol_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def restore_backup(self, context, backup, volume, backup_service):
        """Restore volume from backup."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)
        backup_id = backup.id

        s3_endpoint = self.configuration.safe_get('backup_s3_endpoint') or 'http://127.0.0.1:9000'
        s3_bucket = self.configuration.safe_get('backup_s3_bucket') or 'cinder-backups'
        s3_access = self.configuration.safe_get('backup_s3_access') or ''
        s3_secret = self.configuration.safe_get('backup_s3_secret') or ''

        LOG.info("Initiating storage-assisted restore for volume %s from S3 (Backup ID: %s)",
                 vol_name, backup_id)

        try:
            task_id = self.client.restore_volume(
                pool_id, vol_name, s3_endpoint, s3_bucket, s3_access, s3_secret, backup_id
            )

            poll_interval = 1.0
            max_poll_interval = 10.0
            while True:
                status_res = self.client.get_backup_status(task_id)
                status = status_res.get('status', 'failed')
                progress = status_res.get('progress', 0.0)
                LOG.info("Restore Task %s: Status: %s, Progress: %d%%",
                         task_id, status, int(progress * 100))

                if status == 'completed':
                    break
                elif status == 'failed':
                    raise exception.VolumeBackendAPIException(
                        data=_("Storage-assisted restore task %s failed.") % task_id
                    )
                time.sleep(poll_interval)
                poll_interval = min(poll_interval * 1.5, max_poll_interval)

            LOG.info("Storage-assisted restore for volume %s completed successfully.", vol_name)
        except Exception as e:
            msg = _("Failed to execute storage-assisted restore for volume %s: %s") % (vol_name, e)
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def get_backup_schedule(self):
        """Retrieve the backup scheduler configuration and status."""
        try:
            return self.client.get_backup_schedule()
        except Exception as e:
            msg = _("Failed to get backup schedule: %s") % e
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

    def set_backup_schedule(self, enabled=None, time_of_day=None,
                            interval_minutes=None, volume_gap_seconds=None,
                            max_backups=None):
        """Set the backup scheduler configuration dynamically."""
        try:
            return self.client.set_backup_schedule(
                enabled=enabled,
                time_of_day=time_of_day,
                interval_minutes=interval_minutes,
                volume_gap_seconds=volume_gap_seconds,
                max_backups=max_backups,
            )
        except Exception as e:
            msg = _("Failed to set backup schedule: %s") % e
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)
