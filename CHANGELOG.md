# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes the section
that matches the tag as the GitHub release notes.

## [0.1.4] - 2026-12-02

### Added

* Bundled the full official `miot-spec.org` released market model catalog (`15,185` models in
  `unihome/core/customizes/data/miot_models.json.gz`, ~143 KB) with zero-network `SpecLoader`
  lookup, indexed search (`unihome/customizes_search`), and full-market model browsing in the
  Customizes panel, plus `scripts/sync_miot_catalog.py`.
* Enabled LAN auto-discovery (`_ip_missing` + `HELLO` subnet broadcast) in `MiioLanTransport` for
  Wi-Fi miIO devices whose cloud snapshot lacks a local IP address.

### Fixed

* Prevented duplicate non-idempotent `call_action` retries across `TransportRouter`, `CentralMipsTransport`,
  and `LinkedXiaomiHubTransport` on mid-flight disconnects by distinguishing pre-send errors from
  post-send `AmbiguousTransportError`.
* Isolated `MODE_LOCAL` setups from auto-importing `xiaomi_home` cloud credentials and explicitly
  disabled `cloud_http` / `cloud_mqtt` transports by default in local-only config entries.
* Fixed non-demo `unihome/daemon/integration.py` `default_stack_factory()` wiring to match real
  `TransportRouter`, `RouterConfig`, `Hub`, `SpecLoader`, and `Providers` signatures.
* Cleared stale `health.last_error` on reconnect in `LinkedXiaomiHubTransport`, `XiaomiHubTransport`,
  and `GatewayRootTransport`, and mapped clean frame-boundary EOF in `LinkClient` to
  `LinkError("peer closed")` instead of spurious `IncompleteReadError`.

### Performance & Resource Optimization

* Replaced `miio_lan` 20 Hz keepalive polling with event-driven `asyncio.Event` (`seen_ev`) wakeups
  and throttled `_seen_uplink` dedup cleanup.
* Enabled TCP `SO_KEEPALIVE` on shared `MqttSession` and `LinkClient` sockets, filtered out synthetic
  non-Xiaomi DIDs (`xh_*`, `gwroot:*`, `aqara:*`, `esphome:*`, `haier:*`) in `CloudMqttTransport`,
  expanded runtime idle cache trimming (`SpecLoader`, `store`, `catalog`, `miio2miot`), added bounded
  concurrent polling (`Semaphore(4)`) with exponential offline backoff, and sped up market catalog
  search to ~4–6 ms via pre-indexed rows and `heapq.nsmallest`.

## [0.1.3] - 2026-12-02

### Added

* Enabled built-in Xiaomi OAuth2 login (`unihome/cloud_oauth_submit`) alongside QR login so
  standalone non-SSH Xiaomi Central Hubs can obtain their signed client certificate
  directly via UniHome without requiring a separate `xiaomi_home` installation.
* Added `unihome/central_host_save` / `unihome/central_host_clear` and panel UI controls to
  specify a non-SSH central hub IP/port when mDNS does not cross subnets or Docker bridges.

### Fixed

* Fixed OpenSSL 3 TOFU pinning for non-CA central hub leaf certificates by switching from
  `CERT_REQUIRED` chain validation (which rejected non-CA server certs with `INVALID_CA`) to
  strict pre-`CONNECT` DER SHA-256 leaf fingerprint verification in `MqttSession`, with
  automatic dual-port fallback (`18883` / `8883`) and SSH-to-mTLS fallback hub preservation.
* Kept sleeping passive `blt.*` BLE sensors on local `xiaomihub` while its bridge is online
  instead of falling back to `cloud_http`.
* Improved `miio_lan` local retention by sending `/24` subnet broadcast `HELLO` probes on
  initial keepalive misses, adding an in-place batch step-down retry (`16 -> 4 -> 1`), and
  expiring temporary `rpc_unsupported` markers so transient devices recover locally.

## [0.1.2] - 2026-12-02

### Fixed

* Prevented central hub MQTT `client_id` collision when `UniHome` runs alongside an
  enabled `xiaomi_home` integration: auto-import now preserves an independent
  `client_id` and requests a separate central certificate, and startup automatically
  rotates any previously imported colliding `client_id` (fixing repeated `mips
  disconnect` / `on mips request timeout` kick-off loops).
* Allowed `CloudAccountManager.central_cert()` to pass empty `ca_pem` through to
  `PinningCertProvider` so standalone Xiaomi Central Hubs without `mihome_ca.cert` can
  auto-pin via TOFU instead of staying in `waiting_certs`.
* Fixed root wizard `miiocli miotdevice` CLI options (`--ip` / `--token`) and executed
  miIO raw commands natively via UniHome's built-in UDP `54321` protocol inside
  `LocalExecRunner` (removing the external `miiocli` CLI requirement on HAOS/Docker/ARM).
* Detected already-open `:1883` internal MQTT on previously rooted gateways (such as
  XiaomiGateway3) in `root_detect` and added one-click `unihome/root_attach` direct
  onboarding.

## [0.1.1] - 2026-12-02

### Fixed

* Parsed MQTT v5 `CONNACK` `Receive Maximum` (`0x21`) in `unihome.net.mqtt`, added
  in-flight QoS 1/2 publish throttling with automatic backoff/retry on `rc=0x97`
  (`Quota exceeded`), and enforced unified concurrency limits across all
  `central_mips` requests (eliminating `publish refused rc=0x97`).
* Bundled the pure-Python `unihome` core package inside `unihome.zip` under
  `_lib/unihome/` with `_bootstrap.py`, removing external GitHub pip download
  failures during HACS / manual installs on restricted networks or ARM boxes.
* Guarded `ImportError` and `xiaomi_home` credential auto-import exceptions in
  `login_flow.py` / `cloud.py` so setup fails cleanly or falls back to QR login
  instead of raising `Unknown error occurred`.

## [0.1.0] - 2026-12-02

First public version.

### Added

* Home Assistant integration (`custom_components/unihome`) with a config flow (cloud plus
  local, or local only), zeroconf discovery of central hubs, diagnostics, device triggers,
  services, reauth and 13 languages.
* One sidebar panel (no build step, HA theme variables, Chinese first): overview,
  devices, hubs and links, cloud account with QR login, BLE / Mesh keys, multi-ecosystem
  management, energy view, logs, settings.
* Transport router that picks the lowest-latency healthy path per device and fails over:
  xiaomihub link, rooted gateway, central hub local LAN / TLS link, miio LAN (with LAN
  push), BLE / Mesh, cloud MQTT and cloud HTTP, plus Aqara.
* Unified connection engine (`unihome/net/engine.py`) with direct LAN central hub link
  (bypassing SSH when LAN port is enabled), native Roborock S5 miIO LAN driver with DHCP
  IP self-healing, and native BTHome v1/v2 + ESPHome BLE proxy decoding.
* Persistent ESPHome node manager & Home Assistant entity bridge with online OTA firmware
  updates, Homebrew/PEP-668 core upgrades, and an explicit enable/disable toggle
  (`esphome.enabled`) for lightweight ARM boxes or standalone ESPHome setups.
* Cloud account: QR login, home and room sync (rooms become HA areas), multi-account,
  central hub certificate with renewal and a persistent client id.
* Entity platforms: alarm control panel, binary sensor, button, climate, cover, event,
  fan, humidifier, light, lock, media player, notify, number, select, sensor, switch,
  text, time, vacuum, water heater, plus device display and speaker helpers.
* Zigbee, BLE and Mesh converters and catalogs; spec filters.
* Rooted-gateway wizard: dry-run plan first, runs only after the confirm word is typed.
* Standalone daemon with MQTT discovery, Docker image and Home Assistant add-on.
* Benchmarks (`bench/`) and results in `docs/perf.md`; parity and comparison reports in
  `docs/PARITY.md` and `docs/VS_XIAOMI_HOME.md`.
* Packaging: `hacs.json`, `info.md`, zh and en README, ruff and pytest CI on Python 3.12
  and 3.13, hassfest and HACS validation, tag-triggered release zip.

### Fixed

* Transparent `-4001` (`ERR_NO_VALUE`) fallthrough from push-cache transports (`xiaomihub`)
  to local LAN hubs (`central_mips`) without tripping circuit breakers.
* Startup device-list retry for `cloud_http` and startup refresh retry on availability
  transitions.
* Stale-hash frontend module recovery and safe 3-tuple device registry identifier
  handling.

### Security

* Tokens and keys are masked in logs; BLE keys are never shown in the panel.
* UniHome never advertises itself as a hub.
