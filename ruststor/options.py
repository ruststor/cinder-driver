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

from oslo_config import cfg

ruststor_opts = [
    cfg.StrOpt('ruststor_api_url',
               default='http://127.0.0.1:8080',
               help='URL of the RustStor API Gateway (e.g., https://192.0.2.11:8080).'),
    cfg.StrOpt('ruststor_api_user',
               default='admin',
               help='Username for Basic Auth to the RustStor API Gateway.'),
    cfg.StrOpt('ruststor_api_password',
               default='',
               secret=True,
               help='Password for Basic Auth to the RustStor API Gateway.'),
    cfg.StrOpt('ruststor_pool_id',
               default='1',
               help='The Pool ID in RustStor where volumes will be provisioned.'),
    cfg.ListOpt('ruststor_gateway_ips',
                default=[],
                help='Comma-separated list of RustStor NVMe-oF Gateway IPs '
                     'for multipath connections.'),
    cfg.IntOpt('ruststor_nvmeof_port',
               default=4420,
               help='TCP port used by NVMe-oF Gateways (default: 4420).'),
    cfg.StrOpt('ruststor_nvmeof_transport',
               default='auto',
               choices=['auto', 'tcp', 'rdma'],
               help='Transport type for NVMe-oF (auto, tcp, or rdma).'),
    cfg.StrOpt('ruststor_protocol_mode',
               default='nvmeof',
               choices=['nvmeof', 'native'],
               help='Volume attachment protocol mode: "nvmeof" (NVMe-oF Gateway) '
                    'or "native" (Direct QEMU/Libvirt libruststor block driver).'),
    cfg.ListOpt('ruststor_monitor_ips',
                default=[],
                help='Comma-separated list of RustStor Monitor endpoints '
                     '(host:port or host) for native QEMU/Libvirt connections.'),
    cfg.IntOpt('ruststor_monitor_port',
               default=6001,
               help='Default gRPC port for RustStor Monitors (default: 6001).'),
    cfg.BoolOpt('ruststor_auth_enabled',
                default=False,
                help='Enable Libvirt secret authentication for native QEMU connections.'),
    cfg.StrOpt('ruststor_auth_username',
               default='cinder',
               help='Authentication username for native Libvirt/QEMU connections.'),
    cfg.StrOpt('ruststor_secret_type',
               default='ceph',
               help='Libvirt secret type for native QEMU authentication.'),
    cfg.StrOpt('ruststor_secret_uuid',
               default='',
               help='Libvirt secret UUID on compute nodes for native QEMU authentication.'),
    cfg.ListOpt('replication_device',
                default=[],
                help='Replication target device configuration for Async Mirror DR '
                     '(e.g. backend_id:dr-site,monitor_addr:198.51.100.11:6001,pool_name:dr-pool).'),
]

CONF = cfg.CONF
for _opt in ruststor_opts:
    try:
        CONF.register_opt(_opt)
    except Exception:
        pass

try:
    from cinder.volume import configuration as cinder_conf
    for _opt in ruststor_opts:
        try:
            CONF.register_opt(_opt, group=cinder_conf.SHARED_CONF_GROUP)
        except Exception:
            pass
except Exception:
    pass
