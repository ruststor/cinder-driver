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
import time
import requests

from cinder.i18n import _

LOG = logging.getLogger(__name__)

# Transient exceptions eligible for automatic retry
_RETRYABLE_EXCEPTIONS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)


class RustStorClient(object):
    """REST Client for RustStor SDS API Gateway."""

    # O2: Differentiated timeouts by operation type
    DEFAULT_TIMEOUT = 10
    HEALTH_TIMEOUT = 3
    LONG_TIMEOUT = 30

    # R2: Retry configuration for transient failures
    MAX_RETRIES = 3
    RETRY_BACKOFF_BASE = 1.0   # seconds — first retry after 1s
    RETRY_BACKOFF_MAX = 10.0   # seconds — cap per-retry wait

    def __init__(self, api_url, api_user, api_password):
        self.api_url = api_url.rstrip('/')
        # O1: Use requests.Session for HTTP keep-alive and connection pooling.
        # Previously created a new TCP connection per API call (~5-20ms overhead).
        self.session = requests.Session()
        self.session.auth = (api_user, api_password)

    def _execute_request(self, method, endpoint, payload=None, timeout=None):
        """Execute an HTTP request with automatic retry on transient failures.

        Retries up to MAX_RETRIES times with exponential backoff for
        ConnectionError and Timeout exceptions. Non-retryable errors
        (HTTP 4xx, business-logic errors) fail immediately.
        """
        url = f"{self.api_url}{endpoint}"
        LOG.debug("Executing %s %s with payload: %s", method, url, payload)

        if timeout is None:
            timeout = self.DEFAULT_TIMEOUT

        last_exception = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                response = self._send_request(method, url, payload, timeout)

                response.raise_for_status()
                data = response.json()

                if not data.get('success', False):
                    error_msg = data.get('error', 'Unknown error')
                    raise Exception(error_msg)

                return data.get('data')

            except _RETRYABLE_EXCEPTIONS as e:
                last_exception = e
                if attempt < self.MAX_RETRIES:
                    wait = min(
                        self.RETRY_BACKOFF_BASE * (2 ** (attempt - 1)),
                        self.RETRY_BACKOFF_MAX,
                    )
                    LOG.warning(
                        "Transient error on %s %s (attempt %d/%d): %s. "
                        "Retrying in %.1fs...",
                        method, url, attempt, self.MAX_RETRIES, e, wait,
                    )
                    time.sleep(wait)
                else:
                    LOG.error(
                        "All %d retry attempts exhausted for %s %s: %s",
                        self.MAX_RETRIES, method, url, e,
                    )
            except requests.exceptions.HTTPError as e:
                msg = _("RustStor API Gateway HTTP error: %s") % e
                LOG.error(msg)
                ex = Exception(msg)
                ex.response = e.response
                raise ex

            except requests.exceptions.RequestException as e:
                msg = _("RustStor API Gateway error: %s") % e
                LOG.error(msg)
                raise Exception(msg)

        # All retries exhausted — raise the last transient exception
        msg = _("RustStor API Gateway error after %d retries: %s") % (
            self.MAX_RETRIES, last_exception)
        LOG.error(msg)
        raise Exception(msg)

    def _send_request(self, method, url, payload, timeout):
        """Dispatch the actual HTTP request. Separated for testability."""
        if method.upper() == 'GET':
            return self.session.get(url, timeout=timeout)
        elif method.upper() == 'POST':
            return self.session.post(url, json=payload, timeout=timeout)
        elif method.upper() == 'DELETE':
            if payload is not None:
                return self.session.delete(url, json=payload, timeout=timeout)
            else:
                return self.session.delete(url, timeout=timeout)
        else:
            raise Exception("Unsupported HTTP method: %s" % method)

    def check_cluster_status(self):
        """Verify the monitor connection via the health check API."""
        self._execute_request('GET', '/health', timeout=self.HEALTH_TIMEOUT)
        return True

    def create_volume(self, pool_id, volume_name, size_gb, qos_group="default"):
        """Create a volume."""
        payload = {
            "pool_id": int(pool_id),
            "name": volume_name,
            "size_gb": size_gb,
            "qos_group": qos_group
        }
        self._execute_request('POST', '/api/v1/volumes', payload)
        return True

    def delete_volume(self, pool_id, volume_name):
        """Delete a volume."""
        self._execute_request('DELETE', f'/api/v1/volumes/{pool_id}/{volume_name}')
        return True

    def create_snapshot(self, pool_id, volume_name, snapshot_name):
        """Create a snapshot of a volume."""
        payload = {
            "pool_id": int(pool_id),
            "volume_name": volume_name,
            "snapshot_name": snapshot_name
        }
        self._execute_request('POST', '/api/v1/snapshots', payload)
        return True

    def delete_snapshot(self, pool_id, volume_name, snapshot_name):
        """Delete a snapshot."""
        self._execute_request('DELETE', f'/api/v1/snapshots/{pool_id}/{volume_name}/{snapshot_name}')
        return True

    def rollback_snapshot(self, pool_id, volume_name, snapshot_name):
        """Roll back a volume in-place to an existing snapshot in O(1)."""
        payload = {
            "pool_id": int(pool_id),
            "volume_name": volume_name,
            "snapshot_name": snapshot_name
        }
        self._execute_request('POST', '/api/v1/snapshots/rollback', payload)
        return True

    def extend_volume(self, pool_id, volume_name, new_size_gb):
        """Extend an existing volume."""
        payload = {
            "new_size_gb": new_size_gb
        }
        self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{volume_name}/extend', payload)
        return True

    def clone_volume(self, pool_id, source_volume_name, snapshot_name, new_volume_name):
        """Clone a volume from a snapshot."""
        payload = {
            "pool_id": int(pool_id),
            "source_volume_name": source_volume_name,
            "snapshot_name": snapshot_name,
            "new_volume_name": new_volume_name
        }
        self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{source_volume_name}/snapshots/{snapshot_name}/clone', payload)
        return True

    def get_cluster_stats(self):
        """Get capacity stats from cluster. Return as (total_gb, free_gb)."""
        res = self._execute_request('GET', '/api/v1/cluster/stats')
        if res:
            return float(res.get('total_gb', 0.0)), float(res.get('free_gb', 0.0))
        return 0.0, 0.0

    def update_volume_qos(self, pool_id, volume_name, qos_group):
        """Update QoS group for an existing volume."""
        payload = {
            "qos_group": qos_group
        }
        self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{volume_name}/qos', payload)
        return True

    def set_volume_compression(self, pool_id, volume_name, compression):
        """Set per-volume inline compression policy ('none', 'lz4', 'zstd', 'inherit')."""
        payload = {
            "compression": str(compression)
        }
        self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{volume_name}/compression', payload)
        return True

    def migrate_volume_pool(
        self,
        pool_id,
        volume_name,
        target_pool_id,
        target_volume_name=None,
        delete_source=False,
    ):
        """Online cross-pool volume migration (Replicated <-> Erasure Coded)."""
        payload = {
            "target_pool_id": int(target_pool_id),
            "delete_source": bool(delete_source),
        }
        if target_volume_name:
            payload["target_volume_name"] = str(target_volume_name)
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/migrate',
            payload,
            timeout=self.LONG_TIMEOUT,
        )

    def flatten_volume(self, pool_id, volume_name):
        """Decouple a cloned volume from its parent snapshot (background flatten)."""
        self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{volume_name}/flatten')
        return True

    def get_volume_info(self, pool_id, volume_name):
        """Get volume metadata/details."""
        return self._execute_request('GET', f'/api/v1/volumes/{pool_id}/{volume_name}')

    def list_volumes(self, pool_id):
        """List all volumes in the specified pool."""
        return self._execute_request('GET', f'/api/v1/volumes/{pool_id}') or []

    def list_snapshots(self, pool_id, volume_name):
        """List all snapshots for a volume in the specified pool."""
        return self._execute_request('GET', f'/api/v1/snapshots/{pool_id}/{volume_name}') or []

    def create_group_snapshot(self, pool_id, volume_names, snapshot_name):
        """Create snapshots of a group of volumes simultaneously."""
        payload = {
            "pool_id": int(pool_id),
            "volume_names": volume_names,
            "snapshot_name": snapshot_name
        }
        return self._execute_request('POST', '/api/v1/group_snapshots', payload)

    def delete_group_snapshot(self, pool_id, volume_names, snapshot_name):
        """Delete snapshots of a group of volumes simultaneously."""
        payload = {
            "volume_names": volume_names
        }
        self._execute_request('DELETE', f'/api/v1/group_snapshots/{pool_id}/{snapshot_name}', payload)
        return True

    def rename_volume(self, pool_id, src_name, dest_name):
        """Rename an existing volume."""
        payload = {
            "pool_id": int(pool_id),
            "src_name": src_name,
            "dest_name": dest_name
        }
        self._execute_request('POST', '/api/v1/volumes/rename', payload)
        return True

    def backup_volume(self, pool_id, name, s3_endpoint, s3_bucket, s3_access, s3_secret, backup_id):
        """Backup volume directly from OSD to S3/MinIO."""
        payload = {
            "s3_endpoint": s3_endpoint,
            "s3_bucket": s3_bucket,
            "s3_access_key": s3_access,
            "s3_secret_key": s3_secret,
            "backup_id": backup_id
        }
        return self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{name}/backup', payload)

    def restore_volume(self, pool_id, name, s3_endpoint, s3_bucket, s3_access, s3_secret, backup_id):
        """Restore volume directly from S3/MinIO to OSD."""
        payload = {
            "s3_endpoint": s3_endpoint,
            "s3_bucket": s3_bucket,
            "s3_access_key": s3_access,
            "s3_secret_key": s3_secret,
            "backup_id": backup_id
        }
        return self._execute_request('POST', f'/api/v1/volumes/{pool_id}/{name}/restore', payload)

    def get_backup_status(self, task_id):
        """Check backup/restore progress status."""
        return self._execute_request('GET', f'/api/v1/backup_tasks/{task_id}')

    def get_backup_schedule(self):
        """Retrieve the backup scheduler configuration and status."""
        return self._execute_request('GET', '/api/v1/backup/schedule')

    def set_backup_schedule(self, enabled=None, time_of_day=None, interval_minutes=None, volume_gap_seconds=None, max_backups=None):
        """Set the backup scheduler configuration dynamically."""
        payload = {}
        if enabled is not None:
            payload['enabled'] = enabled
        if time_of_day is not None:
            payload['time_of_day'] = time_of_day
        if interval_minutes is not None:
            payload['interval_minutes'] = interval_minutes
        if volume_gap_seconds is not None:
            payload['volume_gap_seconds'] = volume_gap_seconds
        if max_backups is not None:
            payload['max_backups'] = max_backups
        return self._execute_request('POST', '/api/v1/backup/schedule', payload)

    def get_volume_gateway(self, pool_id, volume_name):
        """R3: Query Monitor for the optimal gateway assignment for a volume.

        Returns dict with 'active_ip', 'active_port', 'standby_ips' or None
        if the gateway assignment feature is not available.
        """
        try:
            return self._execute_request(
                'GET', f'/api/v1/volumes/{pool_id}/{volume_name}/gateway'
            )
        except Exception as e:
            LOG.debug("get_volume_gateway not available (R3 not deployed): %s", e)
            return None

    def get_volume_mirror(self, pool_id, volume_name):
        """Query async volume mirror status and RPO lag."""
        return self._execute_request(
            'GET', f'/api/v1/volumes/{pool_id}/{volume_name}/mirror'
        )

    def enable_volume_mirror(
        self,
        pool_id,
        volume_name,
        remote_monitor_addr,
        remote_pool_name,
        rpo_interval_secs=60,
        role='primary',
        remote_volume_name=None,
    ):
        """Enable snapshot-diff async volume mirroring."""
        payload = {
            'remote_monitor_addr': remote_monitor_addr,
            'remote_pool_name': remote_pool_name,
            'rpo_interval_secs': int(rpo_interval_secs),
            'role': role,
        }
        if remote_volume_name:
            payload['remote_volume_name'] = remote_volume_name
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/enable',
            payload,
        )

    def disable_volume_mirror(self, pool_id, volume_name):
        """Disable async volume mirroring."""
        return self._execute_request(
            'POST', f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/disable', {}
        )

    def sync_volume_mirror(self, pool_id, volume_name):
        """Trigger an immediate delta snapshot sync to the secondary cluster."""
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/sync',
            {},
            timeout=self.LONG_TIMEOUT,
        )

    def promote_volume_mirror(self, pool_id, volume_name, force=False):
        """Promote a secondary volume to primary (with optional force for DR failover)."""
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/promote',
            {'force': bool(force)},
        )

    def demote_volume_mirror(self, pool_id, volume_name):
        """Demote a primary volume to secondary for planned DR migration."""
        return self._execute_request(
            'POST', f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/demote', {}
        )

    def resync_volume_mirror(self, pool_id, volume_name):
        """Heal split-brain and resync volume from remote primary."""
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/resync',
            {},
            timeout=self.LONG_TIMEOUT,
        )

    def drill_volume_mirror(self, pool_id, volume_name, drill_volume_name=None):
        """Execute non-disruptive DR failover drill on secondary pool."""
        payload = {}
        if drill_volume_name:
            payload['drill_volume_name'] = str(drill_volume_name)
        return self._execute_request(
            'POST',
            f'/api/v1/volumes/{pool_id}/{volume_name}/mirror/drill',
            payload,
            timeout=self.LONG_TIMEOUT,
        )
