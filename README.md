# RustStor OpenStack Cinder Volume Driver

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-0ea5e9?style=flat-square)](LICENSE)
[![Version](https://img.shields.io/badge/version-v1.2.149-f97316?style=flat-square)](https://github.com/ruststor/ruststor)
[![Website](https://img.shields.io/badge/website-ruststor.com-10b981?style=flat-square)](https://ruststor.com)
[![Unit Tests](https://github.com/ruststor/cinder-driver/actions/workflows/ci.yml/badge.svg)](https://github.com/ruststor/cinder-driver/actions/workflows/ci.yml)

Official OpenStack Cinder Volume Driver for **[RustStor](https://ruststor.com)** — sub-millisecond distributed NVMe block storage written in 100% Rust.

> **Architecture Reference:** See [10-openstack-integration.md](https://github.com/ruststor/ruststor/blob/main/docs/architecture/10-openstack-integration.md) for the full OpenStack data-path, Nova/Libvirt native integration, and DR architecture.

---

## Supported Capabilities

- **Dual Attachment Protocols:**
  - **Native QEMU/Libvirt (`ruststor://`):** Zero-hop in-process `libclient.so` coroutine I/O with monotonic volume lease fencing, Libvirt `<iotune>` QoS specs, and optional Libvirt secret authentication.
  - **NVMe-oF/TCP (Linux ANA Multipath):** Dynamic Active/Standby gateway assignment with automatic multipath failover.
- **Full Volume & Snapshot Lifecycle:** Create, delete, online extend, thin provisioning, clone, snapshot, O(1) destructive revert-to-snapshot, and flatten-on-clone.
- **Zero-Copy Glance Integration:** O(1) `clone_image` from `ruststor://` snapshot URLs and zero-copy `copy_volume_to_image` snapshot registration.
- **Multi-Volume Consistency Groups:** Atomic `create_group_snapshot` and `create_group_from_src`.
- **Storage-Assisted Operations:** Live retype (QoS group, RS64 compression policy, cross-pool migration), `migrate_volume`, `manage_existing` / `unmanage` (volumes & snapshots), and native S3 backup/restore.
- **Cinder Replication v2.1 DR:** Async mirror policy provisioning, `failover_host`, and failback resync/promote backed by RustStor `rs-mirror`.

---

## Installation

Install directly into your OpenStack Cinder virtual environment (or system Python on `cinder-volume` nodes):

```bash
pip install git+https://github.com/ruststor/cinder-driver.git
```

Alternatively, drop the `ruststor/` package directory directly into Cinder's `cinder/volume/drivers/ruststor/` path.

---

## Configuration (`cinder.conf`)

### Option A: Native QEMU/Libvirt Mode (Recommended for Lowest Latency)

```ini
[DEFAULT]
enabled_backends = ruststor-native

[ruststor-native]
volume_driver = ruststor.driver.RustStorDriver
volume_backend_name = RustStor-Native
ruststor_api_url = https://192.0.2.11:8080
ruststor_api_user = cinder
ruststor_api_password = CHANGE_ME
ruststor_pool_id = 1
ruststor_protocol_mode = native
ruststor_monitor_ips = 192.0.2.11:6001,192.0.2.12:6001,192.0.2.13:6001
ruststor_auth_enabled = true
ruststor_auth_username = cinder
ruststor_secret_uuid = 00000000-0000-0000-0000-000000000000
```

### Option B: NVMe-oF/TCP Multipath Mode + Replication v2.1 DR

```ini
[DEFAULT]
enabled_backends = ruststor-nvmeof

[ruststor-nvmeof]
volume_driver = ruststor.driver.RustStorDriver
volume_backend_name = RustStor-NVMeoF
ruststor_api_url = https://192.0.2.11:8080
ruststor_api_user = cinder
ruststor_api_password = CHANGE_ME
ruststor_pool_id = 1
ruststor_protocol_mode = nvmeof
ruststor_gateway_ips = 192.0.2.21,192.0.2.22
ruststor_nvmeof_port = 4420
ruststor_nvmeof_transport = tcp
replication_device = backend_id:dr-site-1,monitor_addr:198.51.100.11:6001,pool_name:dr-pool,rpo_interval_secs:30
```

---

## Running Unit Tests

The mocked unit test suite (`65` test cases) runs standalone with Python's standard library — no live OpenStack or Cinder installation required:

```bash
python3 -m unittest discover -s tests -p "test_ruststor.py" -v
```

---

## Repository Layout

```text
ruststor/
├── driver.py             # Main RustStorDriver entry point (VolumeDriver)
├── client.py             # Resilient REST client with retry/backoff to RustStor API Gateway
├── connection.py         # Native QEMU/Libvirt & NVMe-oF multipath attachment logic
├── image_migration.py    # Glance O(1) fast-clone, retype, storage-assisted migration
├── management_backup.py  # Group snapshots, manage/unmanage, S3 backup, Replication v2.1 DR
└── options.py            # oslo.config driver options
tests/
├── test_ruststor.py      # Standalone mocked unit test runner (65 tests)
├── cases_lifecycle.py    # Volume/snapshot/group/backup lifecycle tests
├── cases_clones_errors.py# Clone, retype, migration, retry & error-handling tests
├── cases_native_glance.py# Native QEMU/Libvirt & Glance O(1) clone tests
└── mock_env.py           # Lightweight Cinder/oslo mock shim
```

---

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
