from unittest import mock
from mock_env import (
    mock_cinder,
    mock_requests,
    MockCinderException,
    MockConnectionError,
    MockTimeout,
    MockHTTPError,
    MockRequestException,
)


class LifecycleTestMixin(object):
    def test_create_volume(self):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'
        volume.size = 10  # 10 GB
        volume.volume_type = mock.MagicMock()
        volume.volume_type.extra_specs = {'ruststor:qos_group': 'gold-tier'}

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        self.driver.create_volume(volume)
        
        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes',
            json={
                'pool_id': 1,
                'name': 'volume-fake-uuid',
                'size_gb': 10,
                'qos_group': 'gold-tier'
            },
            timeout=10
        )

    def test_extend_volume(self):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'
        new_size = 20

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        self.driver.extend_volume(volume, new_size)

        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-fake-uuid/extend',
            json={'new_size_gb': 20},
            timeout=10
        )

    def test_delete_volume(self):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.delete.return_value = mock_resp

        self.driver.delete_volume(volume)
        
        mock_requests.delete.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-fake-uuid',
            timeout=10
        )

    def test_initialize_connection(self):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'
        connector = {}

        conn_info = self.driver.initialize_connection(volume, connector)
        
        self.assertEqual('nvmeof', conn_info['driver_volume_type'])
        self.assertEqual('nqn.2026.com.ruststor:volume-fake-uuid', conn_info['data']['target_nqn'])
        self.assertEqual('10.0.0.2:4420', conn_info['data']['target_portal'])
        self.assertEqual(['10.0.0.2:4420', '10.0.0.3:4420'], conn_info['data']['target_portals'])
        self.assertEqual('tcp', conn_info['data']['transport_type'])

    def test_get_volume_stats(self):
        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {
            'success': True,
            'data': {'total_gb': 10000.0, 'free_gb': 9000.0}
        }
        mock_requests.get.return_value = mock_resp

        stats = self.driver.get_volume_stats(refresh=True)
        self.assertEqual('RustStor', stats['volume_backend_name'])
        self.assertEqual('nvmeof', stats['storage_protocol'])
        self.assertEqual(10000.0, stats['total_capacity_gb'])
        self.assertEqual(9000.0, stats['free_capacity_gb'])

        mock_requests.get.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/cluster/stats',
            timeout=10
        )

    def test_retype(self):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'

        new_type = {
            'extra_specs': {'ruststor:qos_group': 'platinum-tier'}
        }
        diff = {}
        host = {'host': 'RustStor'}

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        success, _ = self.driver.retype(None, volume, new_type, diff, host)
        self.assertTrue(success)

        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-fake-uuid/qos',
            json={'qos_group': 'platinum-tier'},
            timeout=10
        )

    @mock.patch('time.sleep', return_value=None)
    def test_migrate_volume(self, mock_sleep):
        volume = mock.MagicMock()
        volume.id = 'fake-uuid'
        volume.provider_location = None

        # Target host is within the same backend but pool_id is 2
        host = {
            'host': 'host@RustStor#2',
            'capabilities': {
                'volume_backend_name': 'RustStor',
                'pool_id': 2
            }
        }

        # Mock responses for all HTTP requests made during migration:
        # 1. create_snapshot
        # 2. clone_volume
        # 3. flatten_volume
        # 4. get_volume_info (returns parent_id = None for immediately flattened)
        # 5. delete_snapshot
        # 6. delete_volume
        mock_resp_ok = mock.MagicMock()
        mock_resp_ok.json.return_value = {'success': True, 'data': {}}
        
        mock_resp_info = mock.MagicMock()
        mock_resp_info.json.return_value = {
            'success': True,
            'data': {
                'id': 'some-id',
                'name': 'volume-fake-uuid-migrating',
                'pool_id': 2,
                'parent_id': None # complete
            }
        }

        # Setup side_effect for requests
        # We need to handle post, delete, and get
        mock_requests.post.return_value = mock_resp_ok
        mock_requests.delete.return_value = mock_resp_ok
        mock_requests.get.return_value = mock_resp_info

        success, model_update = self.driver.migrate_volume(None, volume, host)
        
        self.assertTrue(success)
        self.assertEqual('volume-fake-uuid-migrating', model_update['provider_location'])

        # Verify that all client calls were made
        # 1. create_snapshot
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-fake-uuid',
                'snapshot_name': 'migrate-snap-fake-uuid'
            },
            timeout=10
        )

        # 2. clone_volume
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/2/volume-fake-uuid/snapshots/migrate-snap-fake-uuid/clone',
            json={
                'pool_id': 2,
                'source_volume_name': 'volume-fake-uuid',
                'snapshot_name': 'migrate-snap-fake-uuid',
                'new_volume_name': 'volume-fake-uuid-migrating'
            },
            timeout=10
        )

        # 3. flatten_volume
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/2/volume-fake-uuid-migrating/flatten',
            json=None,
            timeout=10
        )

        # 4. get_volume_info
        mock_requests.get.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/2/volume-fake-uuid-migrating',
            timeout=10
        )

        # 5. delete_snapshot
        mock_requests.delete.assert_any_call(
            'http://127.0.0.1:8080/api/v1/snapshots/1/volume-fake-uuid/migrate-snap-fake-uuid',
            timeout=10
        )

        # 6. delete_volume
        mock_requests.delete.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-fake-uuid',
            timeout=10
        )

    def test_group_snapshot_lifecycle(self):
        # 1. create_group
        group = mock.MagicMock()
        group.id = 'group-uuid'
        res = self.driver.create_group(None, group)
        self.assertEqual('available', res['status'])

        # 2. update_group
        res, add_vols, rem_vols = self.driver.update_group(None, group)
        self.assertEqual('available', res['status'])
        self.assertIsNone(add_vols)
        self.assertIsNone(rem_vols)

        # 3. create_group_snapshot
        group_snapshot = mock.MagicMock()
        group_snapshot.id = 'group-snap-uuid'
        
        snap1 = mock.MagicMock()
        snap1.id = 'snap-1-uuid'
        snap1.volume_id = 'vol-1-uuid'
        
        snap2 = mock.MagicMock()
        snap2.id = 'snap-2-uuid'
        snap2.volume_id = 'vol-2-uuid'
        
        snapshots = [snap1, snap2]

        mock_resp_create = mock.MagicMock()
        mock_resp_create.json.return_value = {
            'success': True,
            'data': ['new-head-1', 'new-head-2']
        }
        mock_requests.post.return_value = mock_resp_create

        res_snap, res_snaps_list = self.driver.create_group_snapshot(None, group_snapshot, snapshots)
        self.assertEqual('available', res_snap['status'])
        self.assertEqual(2, len(res_snaps_list))
        self.assertEqual('snap-1-uuid', res_snaps_list[0]['id'])
        self.assertEqual('available', res_snaps_list[0]['status'])

        mock_requests.post.assert_called_with(
            'http://127.0.0.1:8080/api/v1/group_snapshots',
            json={
                'pool_id': 1,
                'volume_names': ['volume-vol-1-uuid', 'volume-vol-2-uuid'],
                'snapshot_name': 'group-snapshot-group-snap-uuid'
            },
            timeout=10
        )

        # 4. delete_group_snapshot
        mock_resp_del = mock.MagicMock()
        mock_resp_del.json.return_value = {'success': True, 'data': {}}
        mock_requests.delete.return_value = mock_resp_del

        res_del_snap, res_del_snaps_list = self.driver.delete_group_snapshot(None, group_snapshot, snapshots)
        self.assertEqual('deleted', res_del_snap['status'])
        self.assertEqual(2, len(res_del_snaps_list))
        self.assertEqual('snap-1-uuid', res_del_snaps_list[0]['id'])
        self.assertEqual('deleted', res_del_snaps_list[0]['status'])

        mock_requests.delete.assert_called_with(
            'http://127.0.0.1:8080/api/v1/group_snapshots/1/group-snapshot-group-snap-uuid',
            json={
                'volume_names': ['volume-vol-1-uuid', 'volume-vol-2-uuid']
            },
            timeout=10
        )

        # 5. delete_group
        vol1 = mock.MagicMock()
        vol1.id = 'vol-1-uuid'
        res_del_grp, res_del_grp_vols = self.driver.delete_group(None, group, [vol1])
        self.assertEqual('deleted', res_del_grp['status'])
        self.assertEqual('vol-1-uuid', res_del_grp_vols[0]['id'])
        self.assertEqual('deleted', res_del_grp_vols[0]['status'])

    def test_manage_existing_lifecycle(self):
        # 1. manage_existing_get_size
        volume = mock.MagicMock()
        volume.id = 'target-uuid'
        existing_ref = {'source-name': 'my-legacy-vol'}

        mock_resp_info = mock.MagicMock()
        mock_resp_info.json.return_value = {
            'success': True,
            'data': {
                'id': 'some-id',
                'name': 'my-legacy-vol',
                'pool_id': 1,
                'size_bytes': 10 * 1024 * 1024 * 1024 # 10 GB
            }
        }
        mock_requests.get.return_value = mock_resp_info

        size_gb = self.driver.manage_existing_get_size(volume, existing_ref)
        self.assertEqual(10, size_gb)
        mock_requests.get.assert_called_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/my-legacy-vol',
            timeout=10
        )

        # 2. manage_existing
        mock_resp_rename = mock.MagicMock()
        mock_resp_rename.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp_rename

        model_update = self.driver.manage_existing(volume, existing_ref)
        self.assertEqual('volume-target-uuid', model_update['provider_location'])
        mock_requests.post.assert_called_with(
            'http://127.0.0.1:8080/api/v1/volumes/rename',
            json={
                'pool_id': 1,
                'src_name': 'my-legacy-vol',
                'dest_name': 'volume-target-uuid'
            },
            timeout=10
        )

        # 3. unmanage
        self.driver.unmanage(volume) # Should pass with no exceptions

    def test_backup_restore_lifecycle(self):
        # Override safe_get for S3 config
        def my_safe_get(key):
            if key == 'backup_s3_endpoint':
                return 'http://127.0.0.1:9000'
            elif key == 'backup_s3_bucket':
                return 'cinder-backups'
            elif key == 'backup_s3_access':
                return 'admin'
            elif key == 'backup_s3_secret':
                return 'secret123'
            return 'RustStor'
        self.driver.configuration.safe_get.side_effect = my_safe_get

        # Setup mocks
        backup = mock.MagicMock()
        backup.id = 'backup-uuid'
        backup.volume_id = 'source-vol-uuid'

        volume = mock.MagicMock()
        volume.id = 'restore-vol-uuid'

        # 1. Mock backup volume trigger (POST) -> returns task-id
        mock_resp_trigger = mock.MagicMock()
        mock_resp_trigger.json.return_value = {
            'success': True,
            'data': 'backup-task-1234'
        }
        
        # 2. Mock backup progress polling (GET)
        mock_resp_running = mock.MagicMock()
        mock_resp_running.json.return_value = {
            'success': True,
            'data': {'status': 'running', 'progress': 0.5}
        }
        mock_resp_completed = mock.MagicMock()
        mock_resp_completed.json.return_value = {
            'success': True,
            'data': {'status': 'completed', 'progress': 1.0}
        }

        mock_requests.post.return_value = mock_resp_trigger
        mock_requests.get.side_effect = [mock_resp_running, mock_resp_completed]

        # Trigger backup
        self.driver.backup_volume(None, backup, None)

        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-source-vol-uuid/backup',
            json={
                's3_endpoint': 'http://127.0.0.1:9000',
                's3_bucket': 'cinder-backups',
                's3_access_key': 'admin',
                's3_secret_key': 'secret123',
                'backup_id': 'backup-uuid'
            },
            timeout=10
        )

        mock_requests.get.assert_any_call(
            'http://127.0.0.1:8080/api/v1/backup_tasks/backup-task-1234',
            timeout=10
        )

        # Reset mocks for Restore testing
        mock_requests.post.reset_mock()
        mock_requests.get.reset_mock()
        
        mock_resp_restore_trigger = mock.MagicMock()
        mock_resp_restore_trigger.json.return_value = {
            'success': True,
            'data': 'restore-task-5678'
        }
        mock_requests.post.return_value = mock_resp_restore_trigger
        mock_requests.get.side_effect = [mock_resp_completed]

        # Trigger restore
        self.driver.restore_backup(None, backup, volume, None)

        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-restore-vol-uuid/restore',
            json={
                's3_endpoint': 'http://127.0.0.1:9000',
                's3_bucket': 'cinder-backups',
                's3_access_key': 'admin',
                's3_secret_key': 'secret123',
                'backup_id': 'backup-uuid'
            },
            timeout=10
        )

    def test_backup_schedule_lifecycle(self):
        # 1. Test get_backup_schedule
        mock_resp_get = mock.MagicMock()
        mock_resp_get.json.return_value = {
            'success': True,
            'data': {
                'enabled': True,
                'interval_minutes': '60',
                'time_of_day': '',
                'volume_gap_seconds': '15',
                'max_backups': '5',
                'scheduler_status': 'idle',
                'current_volume': '',
                'last_run_time': 'never'
            }
        }
        mock_requests.get.return_value = mock_resp_get

        schedule = self.driver.get_backup_schedule()
        self.assertTrue(schedule['enabled'])
        self.assertEqual('60', schedule['interval_minutes'])
        self.assertEqual('idle', schedule['scheduler_status'])

        mock_requests.get.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/backup/schedule',
            timeout=10
        )

        # 2. Test set_backup_schedule
        mock_requests.reset_mock()
        mock_resp_set = mock.MagicMock()
        mock_resp_set.json.return_value = {
            'success': True,
            'data': None
        }
        mock_requests.post.return_value = mock_resp_set

        res = self.driver.set_backup_schedule(enabled=True, interval_minutes=120, max_backups=5)
        self.assertIsNone(res)

        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/backup/schedule',
            json={
                'enabled': True,
                'interval_minutes': 120,
                'max_backups': 5
            },
            timeout=10
        )

