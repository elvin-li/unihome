# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes the section
that matches the tag as the GitHub release notes.

## [0.1.2] - 2026-12-02

### Fixed

* Prevented central hub MQTT `client_id` collision when `UniHome` runs alongside an
  enabled `xiaomi_home` integration: auto-import now preserves an independent
  `client_id` and requests a separate central certificate, and startup automatically
  rotates any previously imported colliding `client_id` (fixing repeated `mips
  disconnect` / `on mips request timeout` kick-off loops).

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
