# UniHome Feature Parity Matrix (`v0.1.6`)

UniHome is a local-first, multi-path Home Assistant integration and standalone daemon for Xiaomi / MIoT, Aqara, ESPHome, BLE, and multi-ecosystem devices. This document provides a technical feature parity matrix comparing **UniHome (`v0.1.6`)** against **XiaomiGateway3 (`4.3.0`)**, **hass-xiaomi-miot (`1.1.6`)**, and **ha_xiaomi_home (`v0.5.0`)**.

Legend: **Y** supported, **P** partial, **N** not supported, **-** not applicable.

---

## 1. Architecture & Protocol Summary

| Dimension | XiaomiGateway3 (`4.3.0`) | hass-xiaomi-miot (`1.1.6`) | ha_xiaomi_home (`v0.5.0`) | UniHome (`v0.1.6`) |
| --- | --- | --- | --- | --- |
| Primary control model | Rooted stock gateway internal MQTT | miio LAN UDP polling + MIoT cloud HTTP | Central Hub local TLS MQTT + LAN + Cloud MQTT/HTTP | Multi-path latency-ranked router across 6 transports + direct BLE + platform bridges |
| Local push sources | Rooted gateway MQTT (Zigbee, BLE, Mesh, Matter) | None (polling only) | Central Hub TLS MQTT; optional LAN subscribe | `xiaomihub` link/MQTT, `gateway_root` MQTT, `central_mips` TLS/LAN/SSH, `miio_lan` subscribe, direct BLE/BTHome |
| Automatic path failover | N (single gateway path) | P (manual per-entity flags) | P (central > LAN > cloud, coarse) | Y (`TransportRouter`: local-first invariant, p50 latency ranking, circuit breakers, hedged reads, write failover) |
| Non-idempotent action safety | N | N | N | Y (`AmbiguousTransportError` prevents duplicate `call_action` retries on mid-flight disconnects) |
| HA entity platforms | 11 | 20 | 18 | **25** (`PLATFORMS` in `custom_components/unihome/const.py`) |
| HA services | 0 | 12 | 0 (uses debug `text` entity) | **11** (typed service responses) |
| UI languages | 9 | 17 | 13 | **13** (`de`, `en`, `es`, `fr`, `it`, `ja`, `nl`, `pt`, `pt-BR`, `ru`, `tr`, `zh-Hans`, `zh-Hant`) |
| Customizes & spec overrides | 563 converters + YAML | 579 customizes + GUI/YAML | 156 spec rules + boolean map | **15,185** bundled market models + **499** model customizes + **155** URN spec normalization entries + **244** `miio2miot` maps |
| Sidebar management panel | N | N | N | Y (zero-build web component panel + lazy views for customizes, ecosystems, energy, migration) |
| Headless daemon mode | N | N | N | Y (`unihome/daemon`: MQTT discovery, Prometheus metrics, HTTP API) |

---

## 2. Transports, Latency & Multi-Path Routing

| Feature | XiaomiGateway3 | hass-xiaomi-miot | ha_xiaomi_home | UniHome (`v0.1.6`) | UniHome Implementation |
| --- | --- | --- | --- | --- | --- |
| Local `xiaomihub` fast link | N | N | N | Y (binary TCP/Unix link + MQTT fallback) | `unihome/transports/xiaomihub/` |
| Rooted gateway local push | Y (`openmiio_agent`) | N | N | Y (explicit confirm-gated wizard, `lumi`/BLE/Mesh converters, `:1883` attach) | `unihome/transports/gateway_root/` |
| Central Hub local TLS MQTT | N | N | Y (CN region only) | Y (all regions, TOFU leaf-cert pinning, `18883`/`8883` dual-port, multi-hub failover) | `unihome/transports/central_mips/` |
| Central Hub SSH / LAN direct fast-link | N | N | N | Y (read-only SSH probe, `lan_direct` detection, SSH-to-mTLS fallback) | `unihome/net/engine.py`, `central_mips/` |
| miIO LAN UDP (`54321`) | N | Y (142 legacy maps) | P (823-model allowlist) | Y (16-prop batching, step-down retry, empty-IP `HELLO` broadcast discovery, LAN push, 244 legacy maps) | `unihome/transports/miio_lan/` |
| Cloud MQTT push | N | N | Y | Y (MQTT v5 `Receive Maximum` flow control, synthetic DID filtering, auto token refresh) | `unihome/transports/cloud/mqtt_transport.py` |
| Cloud HTTP API | P (tokens/metadata only) | Y | Y | Y (OAuth2 + RC4, last-resort fallback only) | `unihome/transports/cloud/http_transport.py` |
| Direct BLE (MiBeacon & BTHome v1/v2) | Via gateway | N | N | Y (host `bleak`, ESPHome BLE proxies, `xiaomihub` BLE feed, local decrypt) | `unihome/ble/` |
| BLE Mesh local takeover | Via gateway | Cloud | Via central hub | Y (crypto, device/group catalog, local link/central Mesh failover) | `unihome/ble/mesh.py`, `central_mips/` |
| Local-first routing invariant | - | - | P | Y (cloud never overtakes healthy local paths on latency or push freshness) | `unihome/router/router.py` |
| Per-device path pinning | N | P (YAML/options) | N | Y (live panel pin/unpin without reload, pending pin auto-apply) | `runtime.py`, `router.py` |
| Silent write / blackhole protection | N | N | N | Y (MIoT error codes `-4003`, `-4004`, `-32601`, `-4001`, `-10006`, `-704042011`, `-704083036` fail over cleanly) | `router.py`, `gateway_root/`, `miio_lan/` |
| In-flight write coalescing & dedup | N | N | N | Y (deduplicates identical rapid `set_props` payloads, keeps latest value on change) | `unihome/router/router.py` |
| Smart polling suppression | - | N | - | Y (`poll_only_if_no_local`, fresh `last_seen` suppression, exponential offline backoff, `Semaphore(4)`) | `custom_components/unihome/runtime.py` |
| Code-path round-trip overhead (loopback) | - | - | - | `0.10–0.21 ms` p50 per transport, `~0.20 ms` router overhead, `0.04–0.09 ms` push-to-bus | `bench/`, `docs/perf.md` |

---

## 3. Home Assistant Platforms (`25` in UniHome)

| Platform | XiaomiGateway3 | hass-xiaomi-miot | ha_xiaomi_home | UniHome (`v0.1.6`) |
| --- | --- | --- | --- | --- |
| `sensor` / `binary_sensor` | Y | Y | Y | Y |
| `switch` / `light` | Y | Y | Y | Y |
| `number` / `select` / `button` | Y | Y | Y | Y |
| `climate` / `fan` / `cover` | `climate`, `cover` | Y | Y | Y (incl. HA 2026.11+ `native_*` temperature APIs) |
| `humidifier` / `vacuum` / `water_heater` | N | Y | Y | Y |
| `media_player` | N | Y | Y | Y (non-unknown playing-state + `intelligent_speaker`) |
| `event` | N (short-lived action sensor) | N | Y | Y (MIoT spec events + Zigbee/BLE/Mesh actions, receive timestamps) |
| `notify` | N | N | Y | Y (actions with string arguments) |
| `text` | Y | Y | P (action debug mode) | Y |
| `time` | N | Y | N | Y |
| `lock` | P (via sensors) | Y | N (sensors/events only) | Y (`lock` platform + BLE lock method/key events) |
| `alarm_control_panel` | Y (gateway alarm) | Y | N | Y (spec security rules + rooted gateway alarm/buzzer) |
| `device_tracker` | N | Y | Y | Y (GCJ-02 / BD-09 to WGS-84 coordinate conversion) |
| `scene` | N | P (history sensor) | N | Y (Mi Home manual cloud scenes synced and executable) |
| `remote` | N | Y | N | Y (miIO IR learn/store/delete/send, LAN + cloud fallback) |
| `update` | N | N | N | Y (ESPHome node OTA + core update entities) |
| `camera` | N | Y | N | Y (`camera.py` stream & motion capabilities) |

---

## 4. Entities, Spec Normalization & Localization

| Feature | XiaomiGateway3 | hass-xiaomi-miot | ha_xiaomi_home | UniHome (`v0.1.6`) |
| --- | --- | --- | --- | --- |
| Bundled offline market catalog | 563 models | 1,125 LAN models | 823 LAN models | **15,185** released `miot-spec-v2` models (`miot_models.json.gz`), ~4–6 ms search |
| Unified spec normalization table | Converters | `device_customizes.py` (579) | `spec_filter` / `spec_modify` / `spec_add` | `spec_patches.json` (**155** URN entries: 17 drop, 11 add, 89 modify, 39 aliases; schema-validated, zero `eval`) + **499** `miot_customizes` |
| User spec overrides reload | Reload integration | YAML / UI customize | Manual options refresh | `unihome.refresh_spec` service + panel button (re-reads `unihome_spec_patches.json` without HA restart) |
| Non-standard entity handling | N | Include/exclude | Global hide toggle | Disabled by default (`hide_non_standard`), per-entity enable without global reset |
| Per-entity display tuning | YAML | UI/YAML | Global binary mode & cover dead-zone | Live panel overrides: binary mode (`bool`/`text`/`both`), cover reverse & dead-zone (`0–5%`) |
| Spec-missing device resilience | N | Often `NA` / skipped | Often fails/skips | Keeps HA device + availability + diagnostic `spec_missing` entity + `spec_error` in diagnostics |
| Stable `unique_id` & registry migration | Y | P | Breaking changes in v0.5.0 | Frozen golden ID suite + `migrate.py` registry helper |
| Vendor spec translations | N | Built-in zh dict | Cloud `multiLanguage` | Per-instance cloud `multiLanguage` cached locally with English fallback + 13 UI languages |

---

## 5. Diagnostics, Device Triggers, Migration & Ecosystem Features

| Feature | XiaomiGateway3 | hass-xiaomi-miot | ha_xiaomi_home | UniHome (`v0.1.6`) |
| --- | --- | --- | --- | --- |
| HA integration & device diagnostics (`diagnostics.py`) | Y | N | N | Y (`async_redact_data`, IP/MAC masking, log scrubbing, router metrics, `spec_error`, `spec_patches` summary, `customizes` match report) |
| HA device automation triggers (`device_trigger.py`) | Y (button actions) | N | N | Y (MIoT spec events, Zigbee/BLE/Mesh actions, binary/lock state transitions; fires even when entity is disabled) |
| `system_health` integration | N | Y | N | Y (cloud status, active paths, online devices, entity count) |
| Debounced repair issues | N | N | N (persistent notification flaps) | Y (login expired, central hub down >60s, cert renewal failed; auto-clears) |
| Standalone local-only setup | Y (host/token) | Y (host/token) | N | Y (`MODE_LOCAL` isolated from cloud auto-import and cloud transports) |
| Cloud account per entry | N (1 cloud entry) | 1 per account | 1 per account | 1 active cloud account per entry with one-click account switching (`切换账号`) |
| Independent `xiaomi_home` storage discovery | N | N | - | Y (`import_xh.py`: SHA-256 verified token & cert discovery with independent `client_id` rotation) |
| Seamless Migration & Rollback Assistant | N | N | N | Y (`migration.py`, `migration-view.js`, `unihome migrate` CLI: scan 6 source integrations, SHA-256 backups, lossless one-click rollback) |
| Multi-Ecosystem Protocol Hub | N | N | N | Y (`ecosystems.py`, `ecosystems-view.js`: Thread/OTBR, Zigbee, Aqara, Matter, HomeKit, BLE, LAN IoT) |
| Persistent ESPHome node bridge & OTA | N | N | N | Y (`esphome_bridge.py`: persistent connections, 8 entity domains, OTA & core updates) |
| Energy & State Grid (SGCC / 95598) | N | Cloud power-cost stats | N | Y (`sgcc_hub.py`, `energy-view.js`: pure-HTTP sync, tiered tariffs, HA Energy statistics calibration, daily quota guard) |
| Rooted gateway & Aqara LAN tools | Y (`openmiio`) | N | N | Y (confirm-gated `gateway_control` service + panel buttons + native Aqara LAN + Haier bridge) |

---

## 6. Remaining Long-Tail Backlog

1. **Additional UI languages**: expanding from 13 toward the 21-language union (`cs`, `el`, `hu`, `ko`, `pl`, `ro`, `uk`, `vi`).
2. **Gateway EZSP radio socket & Matter on MGW2**: optional advanced gateway radio exposure and Matter topic decoding.
3. *(Done in `v0.1.26`)*: **Camera platform** (`camera.py`, 25th HA platform) & **Daemon MQTT discovery parity** (`climate`, `fan`, `cover`, `vacuum`).
