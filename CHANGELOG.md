# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes the section
that matches the tag as the GitHub release notes.

## [0.1.0] - unreleased

First public version.

### Added

* Home Assistant integration (`custom_components/unihome`) with a config flow (cloud plus
  local, or local only), zeroconf discovery of central hubs, diagnostics, device triggers,
  services, reauth and 13 languages.
* One sidebar panel (no build step, HA theme variables, Chinese first): overview,
  devices, hubs and links, cloud account with QR login, BLE / Mesh keys, logs, settings.
* Transport router that picks the lowest-latency healthy path per device and fails over:
  xiaomihub link, rooted gateway, central hub local TLS link, miio LAN (with LAN push),
  BLE / Mesh, cloud MQTT and cloud HTTP, plus Aqara.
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

### Security

* Tokens and keys are masked in logs; BLE keys are never shown in the panel.
* UniHome never advertises itself as a hub.
