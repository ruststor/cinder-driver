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

"""Connection lifecycle mixin (Native QEMU/Libvirt & NVMe-oF) for RustStor Cinder Driver."""

import logging
import time
from urllib.parse import urlparse

from cinder import exception
from cinder.i18n import _

LOG = logging.getLogger(__name__)


class RustStorConnectionMixin(object):
    """Mixin handling initialize_connection and terminate_connection for Native & NVMe-oF."""

    def _initialize_native_connection(self, volume):
        """Build connection properties for Native QEMU/Libvirt RustStor block driver."""
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)
        raw_mon_ips = getattr(self.configuration, 'ruststor_monitor_ips', None)
        if not isinstance(raw_mon_ips, (list, tuple)):
            if isinstance(raw_mon_ips, str) and raw_mon_ips.strip():
                raw_mon_ips = [s.strip() for s in raw_mon_ips.split(',') if s.strip()]
            else:
                raw_mon_ips = []

        default_port = getattr(self.configuration, 'ruststor_monitor_port', 6001)
        try:
            default_port = int(default_port)
        except (TypeError, ValueError):
            default_port = 6001

        hosts = []
        ports = []
        mon_addrs = []

        for entry in raw_mon_ips:
            entry = str(entry).strip()
            if not entry:
                continue
            if ':' in entry:
                host, port = entry.rsplit(':', 1)
            else:
                host, port = entry, str(default_port)
            hosts.append(host)
            ports.append(str(port))
            mon_addrs.append(f"{host}:{port}")

        if not hosts:
            parsed = urlparse(self.configuration.ruststor_api_url or '')
            fallback_host = parsed.hostname or '127.0.0.1'
            hosts.append(fallback_host)
            ports.append(str(default_port))
            mon_addrs.append(f"{fallback_host}:{default_port}")

        raw_auth = getattr(self.configuration, 'ruststor_auth_enabled', False)
        auth_enabled = bool(raw_auth) if isinstance(raw_auth, bool) else False

        connection_properties = {
            'name': f"{pool_id}/{vol_name}",
            'pool_id': int(pool_id),
            'image': vol_name,
            'hosts': hosts,
            'ports': ports,
            'mon_addrs': ','.join(mon_addrs),
            'cluster_name': 'ruststor',
            'auth_enabled': auth_enabled,
            'volume_id': volume.id,
            'lease_id': f"cinder-{volume.id}",
            'discard': True,
            'multiattach': bool(getattr(volume, 'multiattach', False)),
        }

        if auth_enabled:
            auth_user = getattr(self.configuration, 'ruststor_auth_username', 'cinder')
            sec_type = getattr(self.configuration, 'ruststor_secret_type', 'ceph')
            sec_uuid = getattr(self.configuration, 'ruststor_secret_uuid', '')
            connection_properties['auth_username'] = (
                auth_user if isinstance(auth_user, str) else 'cinder'
            )
            connection_properties['secret_type'] = (
                sec_type if isinstance(sec_type, str) else 'ceph'
            )
            connection_properties['secret_uuid'] = (
                sec_uuid if isinstance(sec_uuid, str) else ''
            )

        qos_specs = self._extract_qos_specs(volume)
        if qos_specs:
            connection_properties['qos_specs'] = qos_specs

        LOG.info("Initialized Native QEMU/Libvirt RustStor connection for volume %s: %s",
                 volume.id, connection_properties)

        return {
            'driver_volume_type': 'ruststor',
            'data': connection_properties,
        }

    def initialize_connection(self, volume, connector):
        """Allow connection to connector and return connection info."""
        protocol_mode = getattr(self.configuration, 'ruststor_protocol_mode', 'nvmeof')
        if isinstance(protocol_mode, str) and protocol_mode.lower() == 'native':
            return self._initialize_native_connection(volume)

        gateway_ips = self.configuration.ruststor_gateway_ips
        nvmeof_port = self.configuration.ruststor_nvmeof_port
        pool_id = self.configuration.ruststor_pool_id
        vol_name = self._get_volume_name(volume)
        nqn = f"nqn.2026.com.ruststor:{vol_name}"

        # R3: Query Monitor for per-volume gateway assignment.
        # This distributes volumes across multiple gateways for scalability.
        # Falls back to static gateway_ips config if R3 is not deployed.
        gw_info = self.client.get_volume_gateway(pool_id, vol_name)
        active_transport = 'tcp'

        if gw_info and gw_info.get('active_ip'):
            active_ip = gw_info['active_ip']
            active_port = gw_info.get('active_port', nvmeof_port)
            standby_ips = gw_info.get('standby_ips', [])
            active_transport = gw_info.get('active_transport', 'tcp')

            target_portal = f"{active_ip}:{active_port}"
            target_portals = [target_portal] + [
                f"{ip}:{active_port}" for ip in standby_ips
            ]
            LOG.info("R3: Volume %s assigned to gateway %s (standby: %s)",
                     vol_name, active_ip, standby_ips)
        elif gateway_ips:
            target_portal = f"{gateway_ips[0]}:{nvmeof_port}"
            target_portals = [f"{ip}:{nvmeof_port}" for ip in gateway_ips]
            LOG.info("Using static gateway config for volume %s", vol_name)
        else:
            msg = _("No gateway available: ruststor_gateway_ips not configured "
                    "and R3 gateway service not responding.")
            LOG.error(msg)
            raise exception.VolumeBackendAPIException(data=msg)

        conf_transport = self.configuration.ruststor_nvmeof_transport
        transport_type = 'tcp'
        if conf_transport == 'auto':
            transport_type = active_transport
        elif conf_transport == 'rdma':
            transport_type = 'rdma'
        else:
            transport_type = 'tcp'

        connection_properties = {
            'target_nqn': nqn,
            'target_portal': target_portal,
            'target_portals': target_portals,
            'transport_type': transport_type,
            'vol_uuid': volume.id,
        }

        qos_specs = self._extract_qos_specs(volume)
        if qos_specs:
            connection_properties['qos_specs'] = qos_specs

        LOG.info("Initialized NVMe-oF connection for volume %s: %s",
                 volume.id, connection_properties)

        return {
            'driver_volume_type': 'nvmeof',
            'data': connection_properties,
        }

    def terminate_connection(self, volume, connector, **kwargs):
        """Disallow connection from connector."""
        protocol_mode = getattr(self.configuration, 'ruststor_protocol_mode', 'nvmeof')
        if isinstance(protocol_mode, str) and protocol_mode.lower() == 'native':
            LOG.info("Terminated native RustStor connection for volume %s", volume.id)
            return

        LOG.info("Terminated connection for volume %s", volume.id)

        if not connector or 'ip' not in connector:
            LOG.info("Connector IP not provided, skipping verification of NVMe session cleanup.")
            return

        import requests
        vol_name = self._get_volume_name(volume)
        pool_id = self.configuration.ruststor_pool_id

        try:
            gateway = self.client.get_volume_gateway(pool_id, vol_name)
            if gateway and gateway.get('active_ip'):
                active_ip = gateway['active_ip']
                initiator_ip = connector['ip']

                verified = False
                for attempt in range(1, 4):
                    try:
                        url = f"http://{active_ip}:8090/sessions"
                        params = {'initiator_ip': initiator_ip}
                        response = requests.get(url, params=params, timeout=5)
                        if response.status_code == 200:
                            data = response.json()
                            active_conn = data.get('active_connections', 0)
                            if active_conn == 0:
                                LOG.info(
                                    "Verified NVMe session successfully cleaned up on gateway for initiator %s.",
                                    initiator_ip,
                                )
                                verified = True
                                break
                            else:
                                LOG.warning(
                                    "NVMe session still active on gateway (attempt %d/3): %d connections remaining.",
                                    attempt, active_conn,
                                )
                        else:
                            LOG.warning("Gateway returned status code %d for session check",
                                        response.status_code)
                    except Exception as e:
                        LOG.warning("Failed to query gateway sessions on attempt %d: %s",
                                    attempt, e)

                    time.sleep(1)

                if not verified:
                    LOG.warning(
                        "WARNING: NVMe session for volume %s on initiator %s is still active on gateway %s. "
                        "Nova or os-brick may have failed to cleanly disconnect the session.",
                        volume.id, initiator_ip, active_ip,
                    )
            else:
                LOG.info("Could not resolve active gateway for volume %s, skipping verification.",
                         volume.id)
        except Exception as e:
            LOG.error("Failed to verify NVMe disconnect status: %s", e)
