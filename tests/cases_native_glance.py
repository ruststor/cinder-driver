from unittest import mock
from ruststor import driver
from mock_env import (
    mock_cinder,
    mock_requests,
    MockCinderException,
    MockConnectionError,
    MockTimeout,
    MockHTTPError,
    MockRequestException,
)


class NativeAndGlanceTestMixin(object):
    def test_get_volume_stats_native_mode(self):
        """get_volume_stats should report storage_protocol='ruststor' in native mode."""
        self.driver.configuration.ruststor_protocol_mode = 'native'
        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {
            'success': True,
            'data': {'total_gb': 1000, 'free_gb': 800}
        }
        mock_requests.get.return_value = mock_resp

        stats = self.driver.get_volume_stats()
        self.assertEqual(stats['storage_protocol'], 'ruststor')

    def test_initialize_connection_native_mode(self):
        """initialize_connection in native mode should return ruststor network disk properties."""
        self.driver.configuration.ruststor_protocol_mode = 'native'
        self.driver.configuration.ruststor_monitor_ips = [
            '10.0.0.11:6001',
            '10.0.0.12',
            '10.0.0.13:6002',
        ]
        self.driver.configuration.ruststor_monitor_port = 6001

        volume = mock.MagicMock()
        volume.id = 'native-vol-123'
        volume.provider_location = None

        conn = self.driver.initialize_connection(volume, {'ip': '10.0.0.50'})
        self.assertEqual(conn['driver_volume_type'], 'ruststor')
        data = conn['data']
        self.assertEqual(data['name'], '1/volume-native-vol-123')
        self.assertEqual(data['pool_id'], 1)
        self.assertEqual(data['image'], 'volume-native-vol-123')
        self.assertEqual(data['hosts'], ['10.0.0.11', '10.0.0.12', '10.0.0.13'])
        self.assertEqual(data['ports'], ['6001', '6001', '6002'])
        self.assertEqual(
            data['mon_addrs'],
            '10.0.0.11:6001,10.0.0.12:6001,10.0.0.13:6002',
        )
        self.assertEqual(data['volume_id'], 'native-vol-123')

    def test_initialize_connection_native_mode_fallback_api_host(self):
        """initialize_connection in native mode falls back to API URL host when monitor_ips is empty."""
        self.driver.configuration.ruststor_protocol_mode = 'native'
        self.driver.configuration.ruststor_monitor_ips = []
        self.driver.configuration.ruststor_monitor_port = 6001
        self.driver.configuration.ruststor_api_url = 'http://192.168.10.5:8080'

        volume = mock.MagicMock()
        volume.id = 'fallback-vol'
        volume.provider_location = 'custom-vol-name'

        conn = self.driver.initialize_connection(volume, {})
        self.assertEqual(conn['driver_volume_type'], 'ruststor')
        self.assertEqual(conn['data']['name'], '1/custom-vol-name')
        self.assertEqual(conn['data']['hosts'], ['192.168.10.5'])
        self.assertEqual(conn['data']['ports'], ['6001'])
        self.assertEqual(conn['data']['mon_addrs'], '192.168.10.5:6001')

    def test_terminate_connection_native_mode_noop(self):
        """terminate_connection in native mode should not query NVMe-oF gateway sessions."""
        self.driver.configuration.ruststor_protocol_mode = 'native'
        volume = mock.MagicMock()
        volume.id = 'native-term-vol'

        mock_requests.reset_mock()
        self.driver.terminate_connection(volume, {'ip': '10.0.0.50'})
        mock_requests.get.assert_not_called()

    def test_clone_image_from_ruststor_snapshot_url(self):
        """clone_image should perform O(1) clone when Glance location has a ruststor:// snapshot URL."""
        volume = mock.MagicMock()
        volume.id = 'boot-vol-123'
        volume.size = 20

        image_location = ('ruststor://10.0.0.11:6001/1/glance-img-ubuntu/snap-base', None)
        image_meta = {
            'id': 'img-ubuntu-2404',
            'size': 2 * 1024 * 1024 * 1024,  # 2 GiB
            'disk_format': 'raw',
        }

        mock_requests.reset_mock()
        model_update, cloned = self.driver.clone_image(
            None, volume, image_location, image_meta, None
        )
        self.assertTrue(cloned)
        self.assertEqual(model_update, {'provider_location': 'volume-boot-vol-123'})

        # Should clone directly from snap-base and extend to 20 GB
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/glance-img-ubuntu/snapshots/snap-base/clone',
            json={
                'pool_id': 1,
                'source_volume_name': 'glance-img-ubuntu',
                'snapshot_name': 'snap-base',
                'new_volume_name': 'volume-boot-vol-123',
            },
            timeout=10,
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-boot-vol-123/extend',
            json={'new_size_gb': 20},
            timeout=10,
        )

    def test_clone_image_from_cinder_volume_url(self):
        """clone_image should create temp snapshot, clone, and delete temp snapshot for cinder:// URLs."""
        volume = mock.MagicMock()
        volume.id = 'vm-root-456'
        volume.size = 10

        image_location = (None, [{'url': 'cinder://img-vol-999'}])
        image_meta = {
            'id': 'img-999',
            'size': 10 * 1024 * 1024 * 1024,  # 10 GiB (matches volume.size)
            'disk_format': 'raw',
        }

        mock_requests.reset_mock()
        model_update, cloned = self.driver.clone_image(
            None, volume, image_location, image_meta, None
        )
        self.assertTrue(cloned)
        self.assertEqual(model_update, {'provider_location': 'volume-vm-root-456'})

        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-img-vol-999',
                'snapshot_name': 'glance-snap-vm-root-456',
            },
            timeout=10,
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-img-vol-999/snapshots/glance-snap-vm-root-456/clone',
            json={
                'pool_id': 1,
                'source_volume_name': 'volume-img-vol-999',
                'snapshot_name': 'glance-snap-vm-root-456',
                'new_volume_name': 'volume-vm-root-456',
            },
            timeout=10,
        )
        mock_requests.delete.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/snapshots/1/volume-img-vol-999/glance-snap-vm-root-456',
            timeout=10,
        )

    def test_clone_image_non_raw_or_external_url_fallback(self):
        """clone_image should return (None, False) for qcow2 images or non-RustStor URLs."""
        volume = mock.MagicMock()
        volume.id = 'fallback-img-vol'
        volume.size = 10

        # Case 1: qcow2 format must fall back to Cinder image conversion
        model_update, cloned = self.driver.clone_image(
            None,
            volume,
            ('ruststor://1/glance-img/snap-1', None),
            {'id': 'img-qcow2', 'disk_format': 'qcow2'},
            None,
        )
        self.assertFalse(cloned)
        self.assertIsNone(model_update)

        # Case 2: External HTTP/Swift Glance store must fall back
        model_update2, cloned2 = self.driver.clone_image(
            None,
            volume,
            ('http://glance-store:9292/images/123', None),
            {'id': 'img-http', 'disk_format': 'raw'},
            None,
        )
        self.assertFalse(cloned2)
        self.assertIsNone(model_update2)

    def test_initialize_native_connection_with_qos_specs(self):
        """initialize_connection in native mode should extract Libvirt <iotune> qos_specs."""
        self.driver.configuration.ruststor_protocol_mode = 'native'
        self.driver.configuration.ruststor_monitor_ips = ['10.0.0.11:6001']

        volume = mock.MagicMock()
        volume.id = 'db-vol-qos'
        volume.provider_location = 'volume-db-vol-qos'
        volume.volume_type = mock.MagicMock()
        volume.volume_type.extra_specs = {
            'ruststor:qos_group': 'gold-db',
            'qos:read_iops_sec': '50000',
            'qos:write_iops_sec': '25000',
            'total_bytes_sec': '1073741824',
        }
        volume.volume_type.qos_specs = {
            'specs': {
                'read_iops_sec_max': '60000',
            }
        }

        conn = self.driver.initialize_connection(volume, {'ip': '10.0.0.25'})
        self.assertEqual(conn['driver_volume_type'], 'ruststor')
        self.assertIn('qos_specs', conn['data'])
        self.assertEqual(conn['data']['qos_specs'], {
            'read_iops_sec': '50000',
            'write_iops_sec': '25000',
            'total_bytes_sec': '1073741824',
            'read_iops_sec_max': '60000',
        })

    def test_volume_stats_reports_online_extend_and_thin_provisioning(self):
        """get_volume_stats should report online_extend_support and thin_provisioning_support."""
        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {
            'success': True,
            'data': {
                'total_bytes': 10 * 1024 ** 4,
                'used_bytes': 2 * 1024 ** 4,
            }
        }
        mock_resp.raise_for_status.return_value = None
        mock_requests.get.return_value = mock_resp

        stats = self.driver.get_volume_stats(refresh=True)
        self.assertTrue(stats['online_extend_support'])
        self.assertTrue(stats['thin_provisioning_support'])
        self.assertTrue(stats['clone_across_pools'])
        self.assertTrue(stats['revert_to_snapshot_support'])

    def test_revert_to_snapshot_and_auto_extend(self):
        """revert_to_snapshot should invoke O(1) rollback API and re-extend if volume grew."""
        volume = mock.MagicMock()
        volume.id = 'vol-revert-1'
        volume.provider_location = 'volume-vol-revert-1'
        volume.size = 50

        snapshot = mock.MagicMock()
        snapshot.id = 'snap-revert-1'
        snapshot.volume_id = 'vol-revert-1'
        snapshot.volume_size = 20

        mock_requests.reset_mock()
        self.driver.revert_to_snapshot('ctx', volume, snapshot)

        self.assertEqual(mock_requests.post.call_count, 2)
        first_call = mock_requests.post.call_args_list[0]
        self.assertEqual(
            first_call[0][0],
            'http://127.0.0.1:8080/api/v1/snapshots/rollback',
        )
        self.assertEqual(
            first_call[1]['json'],
            {
                'pool_id': 1,
                'volume_name': 'volume-vol-revert-1',
                'snapshot_name': 'snapshot-snap-revert-1',
            },
        )
        second_call = mock_requests.post.call_args_list[1]
        self.assertEqual(
            second_call[0][0],
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-vol-revert-1/extend',
        )
        self.assertEqual(second_call[1]['json'], {'new_size_gb': 50})

    def test_copy_volume_to_image_zero_copy_snapshot_registration(self):
        """copy_volume_to_image should create an O(1) snapshot and register ruststor:// location for raw/bare images."""
        volume = mock.MagicMock()
        volume.id = 'template-vol-777'
        volume.provider_location = 'volume-template-vol-777'

        image_service = mock.MagicMock()
        image_meta = {
            'id': 'glance-img-888',
            'disk_format': 'raw',
            'container_format': 'bare',
        }

        mock_requests.reset_mock()
        self.driver.copy_volume_to_image('ctx', volume, image_service, image_meta)

        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-template-vol-777',
                'snapshot_name': 'glance-image-glance-img-888',
            },
            timeout=10,
        )
        image_service.add_location.assert_called_once_with(
            'ctx',
            'glance-img-888',
            'ruststor://1/volume-template-vol-777/glance-image-glance-img-888',
            {'store': 'ruststor', 'pool_id': '1'},
        )
        image_service.update.assert_called_once_with(
            'ctx',
            'glance-img-888',
            {
                'properties': {
                    'ruststor_pool_id': '1',
                    'ruststor_volume_name': 'volume-template-vol-777',
                    'ruststor_snapshot_name': 'glance-image-glance-img-888',
                }
            },
        )

    def test_manage_existing_snapshot_and_manageable_listings(self):
        """Verify manage_existing_snapshot, get_manageable_volumes, and get_manageable_snapshots."""
        snap = mock.MagicMock()
        snap.id = 'snap-999'
        snap.volume_id = 'vol-999'
        snap.volume = None

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {
            'success': True,
            'data': ['snap-pre-upgrade', 'snap-post-upgrade'],
        }
        mock_resp.raise_for_status.return_value = None
        mock_requests.get.return_value = mock_resp

        res = self.driver.manage_existing_snapshot(snap, {'source-name': 'snap-pre-upgrade'})
        self.assertEqual(res, {'provider_location': 'snap-pre-upgrade'})

        # Verify get_manageable_volumes and get_manageable_snapshots
        mock_vols_resp = mock.MagicMock()
        mock_vols_resp.json.return_value = {
            'success': True,
            'data': [
                {
                    'id': 'v1-uuid',
                    'name': 'volume-managed-1',
                    'size_bytes': 20 * (1024 ** 3),
                    'is_snapshot': False,
                    'is_ghost': False,
                },
                {
                    'id': 'v2-uuid',
                    'name': 'unmanaged-db-vol',
                    'size_bytes': 100 * (1024 ** 3),
                    'is_snapshot': False,
                    'is_ghost': False,
                },
                {
                    'id': 's1-uuid',
                    'name': 'unmanaged-db-vol@snap-daily-1',
                    'size_bytes': 100 * (1024 ** 3),
                    'is_snapshot': True,
                    'is_ghost': False,
                },
            ],
        }
        mock_vols_resp.raise_for_status.return_value = None
        mock_requests.get.return_value = mock_vols_resp

        manageable_vols = self.driver.get_manageable_volumes(
            [{'id': 'managed-1', 'provider_location': 'volume-managed-1'}],
            None, 100, 0, [], [],
        )
        self.assertEqual(len(manageable_vols), 2)
        self.assertFalse(manageable_vols[0]['safe_to_manage'])
        self.assertTrue(manageable_vols[1]['safe_to_manage'])
        self.assertEqual(manageable_vols[1]['reference'], {'source-name': 'unmanaged-db-vol'})
        self.assertEqual(manageable_vols[1]['size'], 100)

        manageable_snaps = self.driver.get_manageable_snapshots([], None, 100, 0, [], [])
        self.assertEqual(len(manageable_snaps), 1)
        self.assertTrue(manageable_snaps[0]['safe_to_manage'])
        self.assertEqual(manageable_snaps[0]['reference'], {'source-name': 'snap-daily-1'})
        self.assertEqual(
            manageable_snaps[0]['source_reference'],
            {'source-name': 'unmanaged-db-vol'},
        )

    def test_clone_and_snapshot_with_managed_provider_location(self):
        """Verify clone, snapshot, and revert honor custom provider_location on managed/migrated volumes."""
        src_vol = mock.MagicMock()
        src_vol.id = 'orig-id'
        src_vol.size = 20
        src_vol.provider_location = 'volume-orig-id-migrating'

        dst_vol = mock.MagicMock()
        dst_vol.id = 'clone-id'
        dst_vol.size = 20
        dst_vol.provider_location = None

        ret_clone = self.driver.create_cloned_volume(dst_vol, src_vol)
        self.assertEqual(ret_clone, {'provider_location': 'volume-clone-id'})
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-orig-id-migrating',
                'snapshot_name': 'temp-snap-clone-id',
            },
            timeout=10,
        )

        mock_requests.reset_mock()
        snap = mock.MagicMock()
        snap.id = 'snap-cinder-uuid'
        snap.volume_id = 'orig-id'
        snap.volume_size = 20
        snap.provider_location = 'snap-legacy-prod-1'
        snap.volume = src_vol

        ret_from_snap = self.driver.create_volume_from_snapshot(dst_vol, snap)
        self.assertEqual(ret_from_snap, {'provider_location': 'volume-clone-id'})
        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-orig-id-migrating/snapshots/snap-legacy-prod-1/clone',
            json={
                'pool_id': 1,
                'source_volume_name': 'volume-orig-id-migrating',
                'snapshot_name': 'snap-legacy-prod-1',
                'new_volume_name': 'volume-clone-id',
            },
            timeout=10,
        )

    def test_update_migrated_volume_available_and_in_use(self):
        orig_vol = mock.MagicMock()
        orig_vol.id = 'orig-vol-1'
        orig_vol.provider_location = 'volume-orig-vol-1'

        new_vol = mock.MagicMock()
        new_vol.id = 'temp-vol-2'
        new_vol._name_id = None
        new_vol.provider_location = 'volume-temp-vol-2'

        res_avail = self.driver.update_migrated_volume(
            None, orig_vol, new_vol, 'available'
        )
        self.assertEqual(
            res_avail,
            {'_name_id': None, 'provider_location': 'volume-orig-vol-1'},
        )
        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/rename',
            json={
                'pool_id': 1,
                'src_name': 'volume-temp-vol-2',
                'dest_name': 'volume-orig-vol-1',
            },
            timeout=10,
        )

        mock_requests.reset_mock()
        res_in_use = self.driver.update_migrated_volume(
            None, orig_vol, new_vol, 'in-use'
        )
        self.assertEqual(
            res_in_use,
            {'_name_id': 'temp-vol-2', 'provider_location': 'volume-temp-vol-2'},
        )
        mock_requests.post.assert_not_called()

    def test_create_volume_api_failure(self):
        """create_volume should raise VolumeBackendAPIException on API failure."""
        volume = mock.MagicMock()
        volume.id = 'fail-uuid'
        volume.size = 1
        volume.volume_type = None

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': False, 'error': 'Pool full'}
        mock_resp.raise_for_status.return_value = None
        mock_requests.post.return_value = mock_resp

        with self.assertRaises(MockCinderException):
            self.driver.create_volume(volume)

    def test_extend_volume_api_failure(self):
        """extend_volume should raise VolumeBackendAPIException on API failure."""
        volume = mock.MagicMock()
        volume.id = 'ext-fail-uuid'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': False, 'error': 'Volume not found'}
        mock_resp.raise_for_status.return_value = None
        mock_requests.post.return_value = mock_resp

        with self.assertRaises(MockCinderException):
            self.driver.extend_volume(volume, 20)

