import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mock_env import mock_requests
from ruststor import driver
from cases_lifecycle import LifecycleTestMixin
from cases_clones_errors import ClonesAndErrorsTestMixin
from cases_native_glance import NativeAndGlanceTestMixin


class TestRustStorDriver(
    LifecycleTestMixin,
    ClonesAndErrorsTestMixin,
    NativeAndGlanceTestMixin,
    unittest.TestCase,
):
    def setUp(self):
        # Reset globally shared mock requests cleanly before each test run
        mock_requests.reset_mock()
        mock_requests.get.side_effect = None
        mock_requests.post.side_effect = None
        mock_requests.delete.side_effect = None
        
        # Set up default returns for mock requests to allow initialization/health checks
        mock_resp_ok = mock.MagicMock()
        mock_resp_ok.json.return_value = {'success': True, 'data': {}}
        mock_requests.post.return_value = mock_resp_ok
        mock_requests.get.return_value = mock_resp_ok
        mock_requests.delete.return_value = mock_resp_ok

        self.driver = driver.RustStorDriver()
        self.driver.configuration.ruststor_api_url = 'http://127.0.0.1:8080'
        self.driver.configuration.ruststor_api_user = 'admin'
        self.driver.configuration.ruststor_api_password = 'secret'
        self.driver.configuration.ruststor_pool_id = '1'
        self.driver.configuration.ruststor_gateway_ips = ['10.0.0.2', '10.0.0.3']
        self.driver.configuration.ruststor_nvmeof_port = '4420'
        self.driver.configuration.reserved_percentage = 0
        self.driver.configuration.safe_get.return_value = 'RustStor'

        self.driver.do_setup(None)

    def test_retype_cross_pool_migrates_and_updates_qos(self):
        vol = mock.MagicMock()
        vol.id = 'retype-xpool-1'
        vol.provider_location = 'volume-retype-xpool-1'

        mock_resp_info = mock.MagicMock()
        mock_resp_info.json.return_value = {'success': True, 'data': {'parent_id': None}}
        mock_requests.get.return_value = mock_resp_info

        new_type = {'extra_specs': {'ruststor:qos_group': 'ultra-nvme'}}
        host = {'host': 'cinder-01@RustStor#2', 'capabilities': {'pool_id': 2}}

        ok, model_update = self.driver.retype(None, vol, new_type, {}, host)
        self.assertTrue(ok)
        self.assertEqual(
            model_update,
            {'provider_location': 'volume-retype-xpool-1-migrating', '_name_id': 'retype-xpool-1'},
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/2/volume-retype-xpool-1-migrating/qos',
            json={'qos_group': 'ultra-nvme'},
            timeout=10,
        )

    def test_create_volume_from_snapshot_with_flatten_on_clone(self):
        snap = mock.MagicMock()
        snap.id = 'snap-flat-1'
        snap.volume_id = 'src-vol-1'
        snap.volume_size = 10
        snap.provider_location = None
        snap.volume = None

        vol = mock.MagicMock()
        vol.id = 'dst-vol-1'
        vol.size = 10
        vol.provider_location = None
        vol.volume_type.extra_specs = {'ruststor:flatten_on_clone': 'true'}

        res = self.driver.create_volume_from_snapshot(vol, snap)
        self.assertEqual(res, {'provider_location': 'volume-dst-vol-1'})
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-dst-vol-1/flatten',
            json=None,
            timeout=10,
        )

    def test_create_group_from_src_group_snapshot_and_source_group(self):
        grp = mock.MagicMock()
        grp.id = 'cg-01'
        gsnap = mock.MagicMock()
        gsnap.id = 'gsnap-01'

        snap1 = mock.MagicMock()
        snap1.id = 's1'
        snap1.volume_id = 'src-v1'
        snap1.volume_size = 10
        snap1.provider_location = None
        snap1.volume = None

        dst1 = mock.MagicMock()
        dst1.id = 'dst-v1'
        dst1.size = 20

        model_upd, vol_upds = self.driver.create_group_from_src(
            None, grp, [dst1], group_snapshot=gsnap, snapshots=[snap1]
        )
        self.assertEqual(model_upd, {'status': 'available'})
        self.assertEqual(
            vol_upds,
            [{'id': 'dst-v1', 'status': 'available', 'provider_location': 'volume-dst-v1'}],
        )

        src_vol = mock.MagicMock()
        src_vol.id = 'src-v2'
        src_vol.size = 10
        src_vol.provider_location = 'volume-src-v2'
        dst2 = mock.MagicMock()
        dst2.id = 'dst-v2'
        dst2.size = 10
        dst2.volume_type.extra_specs = {}

        model_upd2, vol_upds2 = self.driver.create_group_from_src(
            None, grp, [dst2], source_group=grp, source_vols=[src_vol]
        )
        self.assertEqual(model_upd2, {'status': 'available'})
        self.assertEqual(
            vol_upds2,
            [{'id': 'dst-v2', 'status': 'available', 'provider_location': 'volume-dst-v2'}],
        )

    def test_native_connection_includes_lease_id_and_auth_secret(self):
        self.driver.configuration.ruststor_protocol_mode = 'native'
        self.driver.configuration.ruststor_monitor_ips = ['10.0.0.11:6001']
        self.driver.configuration.ruststor_auth_enabled = True
        self.driver.configuration.ruststor_auth_username = 'cinder-prod'
        self.driver.configuration.ruststor_secret_type = 'ceph'
        self.driver.configuration.ruststor_secret_uuid = 'aaaa-bbbb-cccc'

        vol = mock.MagicMock()
        vol.id = 'vol-live-mig-01'
        vol.provider_location = 'volume-vol-live-mig-01'
        vol.multiattach = False
        vol.volume_type = None

        conn = self.driver.initialize_connection(vol, {'host': 'compute-01'})
        data = conn['data']
        self.assertEqual(data['lease_id'], 'cinder-vol-live-mig-01')
        self.assertTrue(data['auth_enabled'])
        self.assertEqual(data['auth_username'], 'cinder-prod')
        self.assertEqual(data['secret_uuid'], 'aaaa-bbbb-cccc')

    def test_consistent_group_snapshot_stat_and_cloned_volume_flatten(self):
        mock_resp_stats = mock.MagicMock()
        mock_resp_stats.json.return_value = {
            'success': True,
            'data': {'total_capacity_bytes': 10 * (1024 ** 3), 'used_capacity_bytes': 2 * (1024 ** 3)},
        }
        mock_requests.get.return_value = mock_resp_stats
        stats = self.driver.get_volume_stats(refresh=True)
        self.assertTrue(stats['consistent_group_snapshot_enabled'])

        src_vol = mock.MagicMock()
        src_vol.id = 'src-clone-flat'
        src_vol.size = 10
        src_vol.provider_location = 'volume-src-clone-flat'

        dst_vol = mock.MagicMock()
        dst_vol.id = 'dst-clone-flat'
        dst_vol.size = 10
        dst_vol.provider_location = None
        dst_vol.volume_type.extra_specs = {'ruststor:flatten_on_clone': 'true'}

        res = self.driver.create_cloned_volume(dst_vol, src_vol)
        self.assertEqual(res, {'provider_location': 'volume-dst-clone-flat'})
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-dst-clone-flat/flatten',
            json=None,
            timeout=10,
        )

    def test_clone_image_flattens_before_deleting_temp_snapshot(self):
        vol = mock.MagicMock()
        vol.id = 'vol-from-cinder-img'
        vol.size = 10
        vol.provider_location = None
        vol.volume_type.extra_specs = {'ruststor:flatten_on_clone': 'true'}

        call_order = []
        self.driver.client = mock.MagicMock()
        self.driver.client.create_snapshot.side_effect = (
            lambda p, v, s: call_order.append(('create_snapshot', p, v, s))
        )
        self.driver.client.clone_volume.side_effect = (
            lambda p, sv, ss, nv: call_order.append(('clone_volume', p, sv, ss, nv))
        )
        self.driver.client.flatten_volume.side_effect = (
            lambda p, nv: call_order.append(('flatten_volume', p, nv))
        )
        self.driver.client.get_volume_info.side_effect = (
            lambda p, nv: (call_order.append(('get_volume_info', p, nv)), {'parent_id': None})[1]
        )
        self.driver.client.delete_snapshot.side_effect = (
            lambda p, v, s: call_order.append(('delete_snapshot', p, v, s))
        )

        image_meta = {
            'id': 'img-cinder-backed',
            'disk_format': 'raw',
            'size': 10 * (1024 ** 3),
        }
        loc, cloned = self.driver.clone_image(
            mock.MagicMock(),
            vol,
            ('cinder://src-img-vol-uuid', None),
            image_meta,
            mock.MagicMock(),
        )
        self.assertTrue(cloned)
        self.assertEqual(loc, {'provider_location': 'volume-vol-from-cinder-img'})
        op_names = [entry[0] for entry in call_order]
        self.assertEqual(
            op_names,
            ['create_snapshot', 'clone_volume', 'flatten_volume', 'get_volume_info', 'delete_snapshot'],
        )

    def test_create_replicated_volume_enables_v20_mirror_and_reports_stats(self):
        self.driver.configuration.replication_device = [
            'backend_id:dr-site-1,monitor_addr:10.20.0.10:6001,pool_name:dr-pool,rpo_interval_secs:30'
        ]
        stats = self.driver.get_volume_stats(refresh=True)
        self.assertTrue(stats['replication_enabled'])
        self.assertEqual(stats['replication_targets'], ['dr-site-1'])

        vol = mock.MagicMock()
        vol.id = 'rep-vol-1'
        vol.size = 20
        vol.volume_type.extra_specs = {'replication_enabled': '<is> True'}

        res = self.driver.create_volume(vol)
        self.assertEqual(
            res,
            {'provider_location': 'volume-rep-vol-1', 'replication_status': 'enabled'},
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-rep-vol-1/mirror/enable',
            json={
                'remote_monitor_addr': '10.20.0.10:6001',
                'remote_pool_name': 'dr-pool',
                'rpo_interval_secs': 30,
                'role': 'primary',
            },
            timeout=10,
        )

    def test_cinder_failover_host_and_failback_resync_promote(self):
        self.driver.configuration.replication_device = [
            {'backend_id': 'dr-site-1', 'monitor_addr': '10.20.0.10:6001', 'pool_name': 'dr-pool'}
        ]
        vol = {'id': 'rep-vol-fo-1', 'provider_location': 'volume-rep-vol-fo-1'}

        target_id, vol_updates = self.driver.failover_host(
            None, [vol], secondary_id='dr-site-1'
        )
        self.assertEqual(target_id, 'dr-site-1')
        self.assertEqual(
            vol_updates,
            [
                {
                    'volume_id': 'rep-vol-fo-1',
                    'updates': {
                        'replication_status': 'failed-over',
                        'provider_location': 'volume-rep-vol-fo-1',
                    },
                }
            ],
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-rep-vol-fo-1/mirror/promote',
            json={'force': True},
            timeout=10,
        )

        # Failback to 'default' triggers resync + promote
        target_id2, vol_updates2 = self.driver.failover_host(
            None, [vol], secondary_id='default'
        )
        self.assertEqual(target_id2, 'default')
        self.assertEqual(vol_updates2[0]['updates']['replication_status'], 'enabled')
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-rep-vol-fo-1/mirror/resync',
            json={},
            timeout=30,
        )

    def test_cinder_retype_updates_compression_and_v20_mirror_policy(self):
        self.driver.configuration.replication_device = [
            {'backend_id': 'dr-site-1', 'monitor_addr': '10.20.0.10:6001', 'pool_name': 'dr-pool', 'rpo_interval_secs': 45}
        ]
        vol = mock.MagicMock()
        vol.id = 'vol-retype-1'
        vol.provider_location = 'volume-vol-retype-1'

        new_type = {
            'extra_specs': {
                'ruststor:qos_group': 'gold-nvme',
                'ruststor:compression': 'zstd',
                'replication_enabled': '<is> True',
            }
        }
        host = {'host': 'cinder@RustStor#1'}
        ok, model_update = self.driver.retype(None, vol, new_type, {}, host)
        self.assertTrue(ok)
        self.assertEqual(model_update, {'replication_status': 'enabled'})
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-vol-retype-1/compression',
            json={'compression': 'zstd'},
            timeout=10,
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-vol-retype-1/mirror/enable',
            json={
                'remote_monitor_addr': '10.20.0.10:6001',
                'remote_pool_name': 'dr-pool',
                'rpo_interval_secs': 45,
                'role': 'primary',
            },
            timeout=10,
        )

        # Retype to disable replication
        disable_type = {'extra_specs': {'replication_enabled': 'False'}}
        ok2, model_update2 = self.driver.retype(None, vol, disable_type, {}, host)
        self.assertTrue(ok2)
        self.assertEqual(model_update2, {'replication_status': 'disabled'})
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-vol-retype-1/mirror/disable',
            json={},
            timeout=10,
        )

    def test_client_drill_volume_mirror_and_migrate_volume_pool(self):
        self.driver.client.drill_volume_mirror(1, 'volume-prod-1', drill_volume_name='vol-drill-q4')
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-prod-1/mirror/drill',
            json={'drill_volume_name': 'vol-drill-q4'},
            timeout=30,
        )

        self.driver.client.migrate_volume_pool(
            1, 'volume-prod-1', 2, target_volume_name='volume-prod-ec42', delete_source=True
        )
        mock_requests.post.assert_any_call(
            'http://127.0.0.1:8080/api/v1/volumes/1/volume-prod-1/migrate',
            json={
                'target_pool_id': 2,
                'target_volume_name': 'volume-prod-ec42',
                'delete_source': True,
            },
            timeout=30,
        )


if __name__ == '__main__':
    unittest.main()
