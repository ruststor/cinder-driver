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


class ClonesAndErrorsTestMixin(object):
    def test_create_volume_returns_provider_location(self):
        """Verify create_volume returns provider_location for subsequent operations."""
        volume = mock.MagicMock()
        volume.id = 'prov-loc-uuid'
        volume.size = 5
        volume.volume_type = None

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        result = self.driver.create_volume(volume)

        self.assertIsNotNone(result)
        self.assertEqual('volume-prov-loc-uuid', result['provider_location'])

    def test_create_volume_default_qos(self):
        """Verify create_volume uses 'default' QoS when volume_type has no extra_specs."""
        volume = mock.MagicMock()
        volume.id = 'default-qos-uuid'
        volume.size = 1
        volume.volume_type = None

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        self.driver.create_volume(volume)

        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes',
            json={
                'pool_id': 1,
                'name': 'volume-default-qos-uuid',
                'size_gb': 1,
                'qos_group': 'default'
            },
            timeout=10
        )

    def test_snapshot_lifecycle(self):
        """End-to-end: create_snapshot -> delete_snapshot (standalone)."""
        snapshot = mock.MagicMock()
        snapshot.id = 'snap-uuid-123'
        snapshot.volume_id = 'vol-uuid-456'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        # Create snapshot
        self.driver.create_snapshot(snapshot)
        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-vol-uuid-456',
                'snapshot_name': 'snapshot-snap-uuid-123'
            },
            timeout=10
        )

        # Delete snapshot
        mock_requests.reset_mock()
        mock_resp_del = mock.MagicMock()
        mock_resp_del.json.return_value = {'success': True, 'data': {}}
        mock_requests.delete.return_value = mock_resp_del

        self.driver.delete_snapshot(snapshot)
        mock_requests.delete.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/snapshots/1/volume-vol-uuid-456/snapshot-snap-uuid-123',
            timeout=10
        )

    def test_create_volume_from_snapshot(self):
        """End-to-end: clone volume from snapshot."""
        snapshot = mock.MagicMock()
        snapshot.id = 'snap-clone-uuid'
        snapshot.volume_id = 'src-vol-uuid'
        snapshot.volume_size = 5

        new_volume = mock.MagicMock()
        new_volume.id = 'cloned-vol-uuid'
        new_volume.size = 5  # Same size as snapshot

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        self.driver.create_volume_from_snapshot(new_volume, snapshot)

        # Verify clone API call
        mock_requests.post.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-src-vol-uuid/snapshots/snapshot-snap-clone-uuid/clone',
            json={
                'pool_id': 1,
                'source_volume_name': 'volume-src-vol-uuid',
                'snapshot_name': 'snapshot-snap-clone-uuid',
                'new_volume_name': 'volume-cloned-vol-uuid'
            },
            timeout=10
        )

    def test_create_volume_from_snapshot_with_extend(self):
        """O4: Clone from snapshot and auto-extend when requested size > snapshot size."""
        snapshot = mock.MagicMock()
        snapshot.id = 'snap-extend-uuid'
        snapshot.volume_id = 'src-vol-uuid'
        snapshot.volume_size = 5

        new_volume = mock.MagicMock()
        new_volume.id = 'extended-vol-uuid'
        new_volume.size = 10  # Larger than snapshot

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp

        self.driver.create_volume_from_snapshot(new_volume, snapshot)

        # Should have 2 POST calls: clone + extend
        self.assertEqual(2, mock_requests.post.call_count)

        # Verify extend was called with new_size=10
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-extended-vol-uuid/extend',
            json={'new_size_gb': 10},
            timeout=10
        )

    def test_create_cloned_volume(self):
        """End-to-end: clone volume via temp snapshot -> clone -> delete temp snap."""
        src_volume = mock.MagicMock()
        src_volume.id = 'source-uuid'
        src_volume.size = 5

        new_volume = mock.MagicMock()
        new_volume.id = 'clone-uuid'
        new_volume.size = 5

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp
        mock_requests.delete.return_value = mock_resp

        self.driver.create_cloned_volume(new_volume, src_volume)

        # 1. Create temp snapshot
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/snapshots',
            json={
                'pool_id': 1,
                'volume_name': 'volume-source-uuid',
                'snapshot_name': 'temp-snap-clone-uuid'
            },
            timeout=10
        )

        # 2. Clone from temp snapshot
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-source-uuid/snapshots/temp-snap-clone-uuid/clone',
            json={
                'pool_id': 1,
                'source_volume_name': 'volume-source-uuid',
                'snapshot_name': 'temp-snap-clone-uuid',
                'new_volume_name': 'volume-clone-uuid'
            },
            timeout=10
        )

        # 3. Delete temp snapshot
        mock_requests.delete.assert_called_once_with(
            'http://127.0.0.1:8080/api/v1/snapshots/1/volume-source-uuid/temp-snap-clone-uuid',
            timeout=10
        )

    def test_create_cloned_volume_with_extend(self):
        """O4: Clone volume and auto-extend when target size > source size."""
        src_volume = mock.MagicMock()
        src_volume.id = 'source-uuid'
        src_volume.size = 5

        new_volume = mock.MagicMock()
        new_volume.id = 'bigger-clone-uuid'
        new_volume.size = 20  # Larger than source

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp
        mock_requests.delete.return_value = mock_resp

        self.driver.create_cloned_volume(new_volume, src_volume)

        # Verify extend was called
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-bigger-clone-uuid/extend',
            json={'new_size_gb': 20},
            timeout=10
        )

    def test_initialize_connection_dynamic_gateway(self):
        """R3: Dynamic gateway assignment from Monitor (not static fallback)."""
        volume = mock.MagicMock()
        volume.id = 'dyn-gw-uuid'

        # Mock get_volume_gateway to return dynamic assignment
        mock_resp_gw = mock.MagicMock()
        mock_resp_gw.json.return_value = {
            'success': True,
            'data': {
                'active_ip': '192.168.1.10',
                'active_port': 4420,
                'standby_ips': ['192.168.1.11'],
                'active_transport': 'rdma'
            }
        }
        mock_requests.get.return_value = mock_resp_gw

        self.driver.configuration.ruststor_nvmeof_transport = 'auto'
        conn_info = self.driver.initialize_connection(volume, {})

        self.assertEqual('nvmeof', conn_info['driver_volume_type'])
        self.assertEqual('192.168.1.10:4420', conn_info['data']['target_portal'])
        self.assertEqual(['192.168.1.10:4420', '192.168.1.11:4420'], conn_info['data']['target_portals'])
        # 'auto' transport should pick the gateway's reported transport
        self.assertEqual('rdma', conn_info['data']['transport_type'])

    def test_initialize_connection_no_gateway_raises(self):
        """Verify error when no gateway IPs configured and R3 not available."""
        volume = mock.MagicMock()
        volume.id = 'no-gw-uuid'

        # R3 not available (returns None)
        mock_resp = mock.MagicMock()
        mock_resp.json.side_effect = Exception("R3 not deployed")
        mock_requests.get.return_value = mock_resp

        self.driver.configuration.ruststor_gateway_ips = []

        with self.assertRaises(MockCinderException):
            self.driver.initialize_connection(volume, {})

    def test_terminate_connection_no_connector(self):
        """terminate_connection should gracefully handle missing connector."""
        volume = mock.MagicMock()
        volume.id = 'term-uuid'

        # Should not raise
        self.driver.terminate_connection(volume, None)
        self.driver.terminate_connection(volume, {})

    def test_delete_volume_not_found_idempotent(self):
        """Idempotent delete: 'not found' errors should be silently ignored."""
        volume = mock.MagicMock()
        volume.id = 'deleted-uuid'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': False, 'error': 'Volume not found'}
        mock_resp.raise_for_status.return_value = None
        mock_requests.delete.return_value = mock_resp

        # Should NOT raise — "not found" is acceptable on delete
        self.driver.delete_volume(volume)

    def test_delete_snapshot_not_found_idempotent(self):
        """Idempotent delete: 'not found' errors on snapshot should be ignored."""
        snapshot = mock.MagicMock()
        snapshot.id = 'deleted-snap-uuid'
        snapshot.volume_id = 'some-vol-uuid'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': False, 'error': 'Snapshot not found'}
        mock_resp.raise_for_status.return_value = None
        mock_requests.delete.return_value = mock_resp

        # Should NOT raise
        self.driver.delete_snapshot(snapshot)

    def test_retype_cross_backend_rejected(self):
        """Retype to a different backend should return False for host-assisted migration."""
        volume = mock.MagicMock()
        volume.id = 'retype-uuid'

        new_type = {'extra_specs': {'ruststor:qos_group': 'gold'}}
        host = {'host': 'compute01@CephBackend#pool0'}

        success, _ = self.driver.retype(None, volume, new_type, {}, host)
        self.assertFalse(success)

    def test_migrate_volume_same_pool_noop(self):
        """Migration within the same pool should be a no-op."""
        volume = mock.MagicMock()
        volume.id = 'noop-uuid'

        host = {
            'host': 'host@RustStor#1',
            'capabilities': {
                'volume_backend_name': 'RustStor',
                'pool_id': 1  # Same as configured pool_id
            }
        }

        success, model_update = self.driver.migrate_volume(None, volume, host)
        self.assertTrue(success)
        self.assertIsNone(model_update)

    def test_migrate_volume_different_backend_fallback(self):
        """Migration to a different backend should fall back to host-assisted."""
        volume = mock.MagicMock()
        volume.id = 'cross-backend-uuid'

        host = {
            'host': 'host@CephStorage',
            'capabilities': {'volume_backend_name': 'CephStorage'}
        }

        success, model_update = self.driver.migrate_volume(None, volume, host)
        self.assertFalse(success)
        self.assertIsNone(model_update)

    def test_get_volume_name_provider_location(self):
        """_get_volume_name should prefer provider_location over volume-id."""
        volume = mock.MagicMock()
        volume.id = 'uuid-123'
        volume.provider_location = 'volume-uuid-123-migrating'

        name = self.driver._get_volume_name(volume)
        self.assertEqual('volume-uuid-123-migrating', name)

    def test_get_volume_name_fallback_to_id(self):
        """_get_volume_name should fall back to volume-<id> when no provider_location."""
        volume = mock.MagicMock()
        volume.id = 'uuid-456'
        volume.provider_location = None

        name = self.driver._get_volume_name(volume)
        self.assertEqual('volume-uuid-456', name)

    def test_get_volume_name_dict_input(self):
        """_get_volume_name should handle dict volumes (used in some Cinder flows)."""
        vol_dict = {'id': 'dict-uuid', 'provider_location': 'custom-name'}
        name = self.driver._get_volume_name(vol_dict)
        self.assertEqual('custom-name', name)

        vol_dict_no_loc = {'id': 'dict-uuid-2'}
        name2 = self.driver._get_volume_name(vol_dict_no_loc)
        self.assertEqual('volume-dict-uuid-2', name2)

    def test_get_volume_name_none_input(self):
        """_get_volume_name should return None for None input."""
        self.assertIsNone(self.driver._get_volume_name(None))

    def test_parse_backend_name(self):
        """_parse_backend_name should correctly parse OpenStack host formats."""
        # Standard format: hostname@backend#pool
        self.assertEqual('RustStor', driver.RustStorDriver._parse_backend_name(
            {'host': 'compute01@RustStor#pool1'}
        ))

        # No pool
        self.assertEqual('RustStor', driver.RustStorDriver._parse_backend_name(
            {'host': 'compute01@RustStor'}
        ))

        # No @ sign
        self.assertEqual('compute01', driver.RustStorDriver._parse_backend_name(
            {'host': 'compute01'}
        ))

        # None input
        self.assertIsNone(driver.RustStorDriver._parse_backend_name(None))

    def test_manage_existing_no_source_name(self):
        """manage_existing should raise when 'source-name' is missing."""
        volume = mock.MagicMock()
        volume.id = 'manage-uuid'

        with self.assertRaises(Exception):
            self.driver.manage_existing(volume, {})

    def test_manage_existing_get_size_rounds_up(self):
        """manage_existing_get_size should round up sub-GB volumes to 1 GB."""
        volume = mock.MagicMock()
        volume.id = 'tiny-uuid'

        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {
            'success': True,
            'data': {
                'size_bytes': 500 * 1024 * 1024  # 500 MB
            }
        }
        mock_requests.get.return_value = mock_resp

        size_gb = self.driver.manage_existing_get_size(volume, {'source-name': 'tiny-vol'})
        self.assertEqual(1, size_gb)

    @mock.patch('time.sleep', return_value=None)
    def test_client_retry_on_connection_error(self, mock_sleep):
        """R2: Client should retry on transient ConnectionError."""
        # First 2 calls fail with ConnectionError, 3rd succeeds
        mock_resp_ok = mock.MagicMock()
        mock_resp_ok.json.return_value = {'success': True, 'data': {}}

        call_count = [0]
        def side_effect(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] <= 2:
                raise MockConnectionError("Connection refused")
            return mock_resp_ok

        mock_requests.get.side_effect = side_effect

        # check_cluster_status uses GET /health
        result = self.driver.client.check_cluster_status()
        self.assertTrue(result)
        self.assertEqual(3, call_count[0])

    @mock.patch('time.sleep', return_value=None)
    def test_client_retry_exhausted(self, mock_sleep):
        """R2: Client should raise after MAX_RETRIES exhausted."""
        mock_requests.get.side_effect = MockConnectionError("Connection refused")

        with self.assertRaises(Exception) as ctx:
            self.driver.client.check_cluster_status()
        self.assertIn('retries', str(ctx.exception).lower())

    def test_check_for_setup_error_healthy(self):
        """check_for_setup_error should pass when cluster is healthy."""
        mock_resp = mock.MagicMock()
        mock_resp.json.return_value = {'success': True, 'data': {}}
        mock_requests.get.return_value = mock_resp

        # Should not raise
        self.driver.check_for_setup_error()

    @mock.patch('time.sleep', return_value=None)
    def test_check_for_setup_error_unhealthy(self, mock_sleep):
        """check_for_setup_error should raise when cluster is unreachable."""
        mock_requests.get.side_effect = MockConnectionError("Connection refused")

        with self.assertRaises(MockCinderException):
            self.driver.check_for_setup_error()

    def test_do_setup_no_api_url(self):
        """do_setup should raise when ruststor_api_url is not configured."""
        drv = driver.RustStorDriver()
        drv.configuration.ruststor_api_url = ''
        drv.configuration.ruststor_api_user = 'admin'
        drv.configuration.ruststor_api_password = 'secret'

        with self.assertRaises(Exception):
            drv.do_setup(None)

    def test_unmanage_is_noop(self):
        """unmanage should be a no-op (volume remains on backend)."""
        volume = mock.MagicMock()
        volume.id = 'unmanage-uuid'

        # Should not raise and not call any API
        mock_requests.reset_mock()
        self.driver.unmanage(volume)
        mock_requests.post.assert_not_called()
        mock_requests.delete.assert_not_called()

