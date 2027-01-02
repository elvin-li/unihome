# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes the section
that matches the tag as the GitHub release notes.

## [Unreleased]

## [1.3.4] - 2027-01-02

### Added & Changed
- **Lightweight AI Agent Phase 1 & Phase 2 (`unihome/ai/agent_core.py`, `smartcore-gemini`, `rust/unihome_core/src/gemini.rs`, `custom_components/unihome/ai/control.py`, `__init__.py`, `ws/ai.py`, `frontend/{ai-view,ai-i18n,unihome-panel}.*`)**: Added clean-room `HouseholdTaskEngine` (multi-rule guard/trigger with asymmetric entry/exit hysteresis, per-device concurrency slots & cached O(1) `watched_scope()` filtering), bounded `ActionLedger` (trigger-event linkage, self-echo skip & anti-fight conflict guard across panel/voice/rule executions), `HomeMemoryStore` (CJK/ASCII relevance scoring, exponential time decay, JSON persistence, live `apply_options` hot-reload & `AiService` prompt context injection), zero-LLM memory fast-path (`记住：…` / `remember: ...` & `忘记：…` / `forget: ...`, including preview mode), on-demand zero-idle `VisionMotionGate` + Smart Crop (`unihome/ai_vision_gate`), PyO3 native bindings (`HomeMemoryStore`, `HouseholdTaskEngine`, `vision_analyze_luma_diff_py`), one-click safe device authorization (`unihome/ai_allow_safe`), 3-step AI Quick Setup (`unihome/ai_quick_setup`, auto-syncing `SmartCoreGeminiManager`), and the `Memory & Guard` (`记忆与守护`) panel sub-tab with visual Guard Task builder/editor, 3 one-click starter templates, enable/disable toggle, and Action Ledger.
- **Upstream Sync (#154)**: Synced `xg3` (`9d98b3a -> 6f7a5ea`) and `miot` (`b7cdd69 -> 10f3979`, vacuum map & room cleaning parity already shipped in `v1.3.3`) in `third_party/UPSTREAMS.json`.
- **Local `xiaomihub` Link-Only Default & Shared `HubPushStateMixin`**: Defaulted local `xiaomihub` transport to UDS/TCP Link-only mode (`mqtt_fallback=False`) without initializing an unused MQTT fallback bus, cached BLE decode helpers, reused monotonic push timestamps, switched cache eviction to O(1) LRU, and extracted `HubPushStateMixin` (`unihome/transports/_hub_state.py`) shared between `CentralMipsTransport` and `LinkedXiaomiHubTransport`.
- **`central_mips` SSH Fast-Link Optimization**: Cached SSH probe results across reconnects and hardened fast-link startup in `unihome/transports/central_mips/{ssh_bridge,transport}.py`.
- **Haier Model-Specific EPP Group Writes**: Wired model-specific EPP group writes into `HaierUssSession` and `HaierLanTransport`.

### Fixed
- **Xiaomi S400 Scale High/Low Impedance Swap (#154)**: Fixed swapped 50 kHz (`impedance_low`, `piid=34`) vs. 250 kHz (`impedance_high`, `piid=33`) decoding in `unihome/core/scale_s400.py` matching `AlexxIT/XiaomiGateway3@6f7a5ea`.
- **8-Hour Full-Sweep Stability & Lifecycle Hardening (Rounds 1–10)**:
  - Fixed runtime shutdown (`await supervisor.async_stop`), stop double-call, `device_hints` compatibility, `miio2miot` / customizes event-loop I/O offloading, and Haier key-rotation wakeup.
  - Hardened background task teardown & unretrieved exception retrieval across AI, entities, video, gateway, platforms, HAP/ESPHome, SGCC, Matter, and omni fallback paths.
  - Enforced request timeouts, non-finite float guards, handshake/JSON/zip-byte bounds, numeric/timestamp/RPC-id parsing guards across 7 platforms (HomeConnect, Cloud, go2rtc, CSG, Aqara, etc.), and BLE/Mesh seed validation.

## [1.3.3] - 2027-01-02

### Added
- **Haier upstream v1.5.0 parity**: digital-model `wire_type` command encoding (`bool`, `bool_string`, `int`, `int_string`, `float`), atomic `onOffStatus` + `operationMode` `BatchCmdReq` merge when powering on from off, and local EPP codecs for Casarte `BCD-645WGCTDM7Y9U1`, Compact-12 AC (`KFR-35G/XAB13TU1`), and `KFR-35G/LAA81U1`.
- **Vacuum map & room cleaning (#148)**: model-independent room cleaning, map-ID safety checks, ImageEntity map display, and stdlib PNG fallback when Pillow is absent.
- **Xiaomi Lock 2 Vein (#147)**: distinguish indoor/outdoor unlock direction on BLE lock events.

### Fixed
- **Haier localKey rotation & OAuth recovery**: auto-fallback token refresh across `app_source`, default migrated OAuth credentials to `oauth`, force token refresh on `localKey` rotation, and deduplicate rotation errors.
- **Full-sweep cancellation-safe cleanup**: hardened `stop`/`close`/cancel teardown across MiIO LAN, Cloud MQTT, ESPHome Mesh, BLE, Aqara, Tuya, Hue, Central MIPS, XiaoMiHub, and Daemon runtime.
- **Device fixes**: pinned `cuco.plug.v3` `electric_power` ratio and mapped `ws_sgcc_sync` `ValueError`.

## [1.3.2] - 2026-12-30

Production hardening release. Full details: `OPTIMIZATION_REPORT.md`.

### Added
- **xg3 upstream sync to `9d98b3a`** (closes #142): 13 new gateway models and new converters. UniHome's own entries take priority and gain upstream converters. Entities renamed upstream are migrated per model, so `entity_id` and history are kept.
- Giot night-light and Aqara DND time-period text entities show `HH:MM-HH:MM` and validate writes.

### Fixed
- **Tuya**: a failed heartbeat now reconnects instead of stopping the supervisor.
- **LAN platforms (Daikin, Midea, Broadlink AUX)**: writes and polls on one device are serialized, so poll replies no longer roll back a write. A write waiting behind a slow poll no longer loses its optimistic value, and no longer waits for other devices' polls.
- **Central hub (`central_mips`)**: SSH fast-link failures fall back to LAN mTLS in the same attempt, with a shared 60→600 s backoff. SSH-only setups without a certificate keep retrying SSH instead of waiting for certificates forever. Repeated hub RPC failures over SSH fall back to mTLS when certificates exist. Demoted Wi-Fi devices come back online on the next push.
- **Cameras**: IPv6-only mDNS adverts count as online; a camera that changes IP is found again by mDNS rescan.
- **Cloud scenes**: uncertain failures are no longer retried, so a scene runs once. Only 401/403/426 trigger a token refresh.
- **Cloud MQTT**: a rejected token is force-refreshed once, then backs off gradually.
- **Haier cloud WS**: WS PING/PONG keeps quiet homes connected; auth failures retry with a long backoff instead of stopping; every reconnect resyncs device state.
- **Aqara LAN**: hub DNS lookup is bounded, setup no longer fails on DNS or device-list errors, and silent sub-devices go offline.
- **Midea HomLux BLE**: devices go online only on real broadcasts and never publish default values; toggle commands fail over to another node when the first one never sent; never-heard units stay controllable.
- **Panasonic**: the fridge `(2,1)` property is no longer mapped to power; dropped ECHONET writes report an error; China cloud command echo no longer bounces back.
- **Others**: ESPHome mesh SEQ loss/corruption recovery, ESPHome bridge sub-device commands carry `device_id`, WiZ idempotent UDP retries, HomeConnect fast reconnect, Broadlink `ac_info` re-probe, Tapo KLAP session reset, Zhonghong first-frame online and merged readback, SGCC history file safety and HA time zone, router WAN backoff, xiaomihub loopback broker address.

## [1.3.1] - 2026-12-28

### Fixed
- **Mijia BLE wireless switch (`xiaomi.remote.mcn002`) double-trigger fix across multi-path & dual-channel setups**:
  - Deduplicated repeated `_async.ble_event` MiBeacon advertising frames sharing the same `(did, frmCnt, eid, edata)` on `gateway_root` (`<= 1024`, `10s` TTL) before decoding while letting rapid intentional repeat presses (`frmCnt + 1`) fire immediately with zero cooldown (`unihome/transports/gateway_root/mqtt_bridge.py`).
  - Separated `gateway_root` event channels (`ble_event` / `miio` / `central`) and pre-registered MIoT-Spec v2 BLE event EIDs (`0x4800..0x7FFF` with bit `0x0200`, e.g. `0x4A0C -> 2.1012`) to stop intra-gateway dual reports and 3rd-channel leaks.
  - Raised `EventGate` cross-path dedup window (`CROSS_PATH_WINDOW_S`) from `1.0s` to `2.5s` to cover ~1.5–2.0s MiBeacon bursts plus Central Hub / Cloud relay skew, tagged instance-level `origin` across `gateway_root`, `central_mips`, `xiaomihub` (Link `siid=0` + `C.EVENT` & MQTT), and `ble_bridged:` relays, canonicalized asymmetric event `args` (`[{"piid": 2, "value": 0}]`, `[{"piid": 2, "value": [0]}]`, `[0]`, and stripped `[]`), and kept Left/Right/Both button clicks distinct (`custom_components/unihome/core/supervisor.py`, `unihome/core/hub.py`, `unihome/transports/{central_mips,xiaomihub}/`).
  - Preserved `event_arg_maps` and compact positional argument expansion so the aggregate `action` event entity resolves `button_1_single` / `button_2_single` / `button_both_single` / `button_1_double` / `button_2_double` / `button_1_hold` / `button_2_hold` cleanly (`unihome/transports/gateway_root/converters/semantics.py`, `unihome/ble/catalog.py`, `custom_components/unihome/event.py`).
- **Central Wi-Fi anti-flapping, singleflight LAN wake, memory trims & leak guards**:
  - Hardened `central_mips` Wi-Fi anti-flapping, singleflight `miio_lan` wake probes, bounded cache trims, and cleanup guards across runtime, panel status, `go2rtc`, `sgcc_hub`, BLE adapter, and `xiaomihub` transport (`b84778f6`).

## [1.3.0] - 2026-12-27

### Added
- **Midea HomLux BLE Local Fan & Fan-Light Control (`midea.fan.homlux_ble`)**:
  - Full local passive advertisement decoding (`0x06A8` manufacturer frames, zero-copy Rust `ble_filter` pre-filter) and 31-byte dual-frame control/termination command encoding across 6 fan speeds, natural wind, forward/reverse direction, 1–6h timer, smart toggle state tracking, brightness, `2700K–6500K` color temperature (`0xFE` boundary guard), and lighting scenes via ESPHome BLE proxies (`unihome/platforms/midea/homlux_ble.py`, `smarthome-core`).
- **Multi-Button BLE Remote Synthesis & Zerone 8-Key Remote (`Fixes #141`, `zerone.remote.lywx8`)**:
  - End-to-end 8-button `event` entity planning (`button_1`..`button_8` with `click`, `double_click`, `long_press`, `long_press_release`), custom uint32 MIoT event/property bitfield decoding (`0x11_AA_BB_00`), Chinese multi-button `value-list` synthesis, and passive MiBeacon v5 shifted EID (`0x4A61`) bridging (`unihome/core/entities.py`, `unihome/ble/objects.py`, `custom_components/unihome/event.py`).
- **Full Offline MIoT Device Catalog Bundle (`15,383` Models, `178` Profiles & `338` BLE Templates)**:
  - Bundled `miot_models.json.gz`, `miot_profiles.json.gz`, and `miot_ble_templates.json.gz` with O(1) shard lookup, offline `SpecLoader` fallback, `segs[5]` vendor URN namespace reconstruction (`urn:<vendor>-spec:...`), and automatic internal register suppression across all 338 BLE/Mesh templates with zero entity explosions (`unihome/core/customizes/{catalog,remote_catalog}.py`, `unihome/core/entities.py`).

### Performance & Architecture
- **Unified Multi-Protocol Anti-Storm Mesh, Fast Mains Sensor Reads & Matter 1.4.2 Low-Power Coordination**:
  - **Bluetooth SIG Mesh Anti-Storm**: Automatic `0x1828` GATT Proxy fixed control-group (`0xFFFC`/`0xFFFD`/`0xFFFE`) blacklist filtering, hop-bounded `reply_ttl_for_rx` (`TTL=2..5`), synchronous multi-proxy Segment-ACK deduplication routed strictly to the single strongest-RSSI proxy (`max_adv_proxies=1`), Rust `NativeEspHomeProxyPool` `-72 dBm` single-proxy airtime pruning, and proximity-adaptive `TTL=0` zero-relay direct TX (`RSSI >= -66 dBm` or direct GATT) with shielded `0.45s -> TTL=4` fallback (`unihome/ble/mesh.py`, `unihome/transports/esphome_mesh/{pool,transport}.py`).
  - **Runtime Spec Power Topology & Matter 1.4.2 ICD / Quieter Reporting**: Spec-driven `is_mains_mesh_spec` unlocks active local reads on mains-powered BLE Mesh sensors while preserving strict sleepy protection, `1.5s` LIT wake-window callbacks, and passive `PROP` cache warming for coin-cell BLE sensors; skips redundant BLE polling when Xiaomi Central Hub `central_mips` live push is active; suppresses sub-`3 dBm` RSSI micro-jitter (`15s` heartbeat) while forwarding discrete sensor/button edges in `0 ms` (`unihome/core/device_classify.py`, `unihome/ble/adapter.py`, `custom_components/unihome/runtime_domains/polling.py`).
  - **Inline Mesh Breaker Protection**: Pure Mesh actuator `>= 1800s` silence floor, `Hub._unsupported_read_keys` memoization for `-4004/-4003/-4005` properties, and automatic GATT Proxy isolation for small-RAM inline breakers (`lemesh.switch.*` et al.) when healthy Mesh nodes are available (`custom_components/unihome/core/supervisor.py`, `unihome/core/hub.py`, `unihome/transports/esphome_mesh/pool.py`).

### Fixed
- **Powered-off Wi-Fi `miio_lan` direct-LAN path retention, Central Hub standby/demotion & wake-on-control**: Fixed an issue where restarting Home Assistant / UniHome while a direct-LAN Wi-Fi appliance (e.g. `xiaomi.fan.p45`) was powered off caused `miio_lan` to disappear from the channel selector (`切换通道`) and locked the device onto an unusable `central_mips` route (`米家中枢网关`). Configured `miio_lan` paths and deferred `pending_pins` now remain visible and selectable in the panel while offline (without borrowing transport-wide EWMA RTT), initial `last_seen == 0.0` keepalive misses no longer impose a 300s `dead_until` lockout on subscribable Wi-Fi devices (retrying on a 15s→300s exponential backoff with `/24` subnet broadcast ARP wake), unconfirmed cloud-seeded `central_mips` entries stay in `is_standby_for` behind live LAN and immediately demote on RPC timeout / `-704042011` / `-704083036` / `-4003` / `-4004`, and `Hub.set` / `Hub.action` / `ws_path_set` issue a bounded UDP wake probe with synchronous `_retry_pin` promotion as soon as the device powers back on.
- **All-Domain Home Assistant 2026 HomeKit Compliance & Permille CCT Lamps**:
  - Upgraded `smartcore-hap` (`090dabe3`) and `SmartCoreOmniManager` to emit strict HA 2026 `color_temp_kelvin`, coalesce `brightness_pct`, strip unsupported `turn_off` attributes (`brightness_pct`/`color_temp_kelvin`/`hs_color`), split multi-characteristic writes into valid HA service calls across `light`, `climate`, `fan`, `cover`, `humidifier`, `valve`, and `water_heater`, allocate monotonic FNV-1a IIDs, prioritize `on=True` before parameter writes, and linearly map `0..1000` permille CCT ranges (`custom_components/unihome/{light.py,bridges/omni_bridge.py}`, `smarthome-core`).
- **XiaomiHub `v0.6.7` Canonical `LINK-03` Fast-Link Handshake & Local Appliance Route Preservation**:
  - Accepted both v2 feature-bound HMAC proofs and production `XiaomiHub v0.6.7` canonical `LINK-03` (`features=0`) handshake proofs in constant time across Rust `smartcore-omni::io_link` and Python `LinkClient` while enforcing `READY[FEATURE_FRAME_AUTH]` against downgrade/tampering, and preserved active local LAN primary route badges (`homeconnect`, `midea`, `gree`, `haier`) when merging external Home Assistant cloud fallback entities (`smarthome-core`, `unihome/transports/xiaomihub/link/client.py`, `custom_components/unihome/ecosystems/appliances.py`).
- **Multi-Evidence Camera Liveness for HomeKit G2H & 2-Session Direct RTSP Cameras**:
  - Recognized Chinese-renamed HomeKit cameras (`_hap._tcp.local.` `ci=17` and `CH-H01`), fused HAP/RTSP TCP reachability with live `homekit_controller`/`onvif` entity states, and preserved online status plus negative-still-cache invalidation on 2-session-capped direct RTSP cameras (`custom_components/unihome/video/{g2h,manager}.py`, `custom_components/unihome/ecosystems/appliances.py`).
- **Native Backoff Finite-Float Guard & Hub Cleanup Integrity**:
  - Guarded PyO3 native backoff calls against `float("inf")` ceilings during `miio_lan` `-9999` retries and ensured `Hub.forget_devices` completes task cancellation and unconfirmed-write cleanup regardless of unsupported-key state (`unihome/net/backoff.py`, `unihome/core/hub.py`).

## [1.2.6] - 2026-12-26

### Performance & Architecture
- **End-to-End Sharded `MiotPropStore` & O(1) `PropDirtyCoalescer` (`smartcore-omni::prop_store`)**:
  - Replaced Python nested property dicts on the MIoT hub hot path with an 8-way FNV-1a sharded typed Rust property store (`NativeMiotPropStore`) featuring float epsilon deadband suppression, per-device revision counters, monotonic timestamps, `get_scalar()` / `device_len()`, and direct `Hub._on_prop()` live push ingestion, paired with an O(1) `NativePropDirtyCoalescer` micro-batcher and duplicate-hash elimination in `SmartCoreOmniManager` (`unihome/core/hub.py`, `custom_components/unihome/runtime_domains/catalog_filters.py`, `custom_components/unihome/bridges/omni_bridge.py`).
- **Full Paginated OAuth & Legacy Xiaomi Cloud GIL-Free Byte-Stream Pipeline (`protocols-core::cloud_inventory`)**:
  - Added `parse_cloud_device_list_json_py`, `parse_cloud_device_list_page_json`, and `parse_cloud_prop_rows_json_py` in `smarthome-core` (`45264d1e`) and wired `OAuthApi._device_list_pages()`, `LegacyApi._fetch_home_tuples()` / `device_list()` / `devices_by_dids()`, and `CloudApi.prop_get()` directly from UTF-8 JSON bytes with `py.allow_threads`, millisecond `updateTime` normalization, and C-regex HTTP RTT error gating (`unihome/transports/cloud/{api,oauth,legacy}.py`).
- **Rooted Gateway `:1883` Tokio-Thread Property Deduplication & Stateless Zigbee Exemptions (`smartcore-omni::io_mqtt`)**:
  - Extended `IoHub` with `MqttPropDiffMode::GatewayRoot` so steady-state Zigbee/MIoT `zigbee/send` `report` heartbeats are deduplicated inside the Rust Tokio MQTT I/O thread before acquiring the Python GIL, while exempting stateless Aqara vibration tilt (`0.2.85`), Magic Cube rotation (`0.3.85`), pairing lifecycle (`8.0.208*`, `8.0.21*`), and `lumi.magnet.ac01` action frames and invalidating whole-device Lumi slots on cross-transport updates (`unihome/transports/gateway_root/mqtt_bridge.py`).
- **Shared Cross-Repo `EspHomeProxyPoolCore`, Sub-Device `EsphomeEntityStateGate` & Zero-JSON `BatchStaggerQueue`**:
  - Unified multi-proxy RSSI EWMA time-decay (`set_rssi_snapshot`), deterministic circuit-breaker tiering (`Closed > HalfOpen > Open`), GATT session ranking, and targeted ADV-TX proxy selection into `smarthome-core` (`mesh-core::proxy_pool`), keyed `EsphomeEntityStateGate` by `(msg_type, device_id, key)` with outbound command invalidation (`protocols-core::esphome_proto`), and added `BatchStaggerQueue.coalesce_batch_py()` + incremental `devices_delta` panel pushes (`unihome/transports/esphome_mesh/pool.py`, `unihome/platforms/esphome/native_client.py`, `custom_components/unihome/runtime.py`).
- **Single-Pass Image Header + SHA-256 Scanner, Native `PollSchedulerCore`, Zero-`deepcopy` Curator & `jsonwire` Convergence**:
  - Down-sunk PNG/WebP/JPEG SOF dimension extraction + SHA-256 hashing (`parse_image_dimensions_and_sha256_py` in `spatial/vacuum_map.py`), 1-microsecond `NativePollScheduler` (`core/supervisor.py`), reflected `crc16_ansi_py` (`platforms/_lan_common.py`), light-group capability bucketing (`bucket_light_group_turn_on_py` in `core/light_groups.py`), targeted Curator slice reads, `O(1)` tokenized optimizer entity-reference scans (`system_optimizer.py`), read-only `Hub.sources_view()`, and codebase-wide `unihome.net.jsonwire` convergence.

### Fixed
- **BLE Zero-Length Button Event TLVs & Hybrid Action Deduplication (`Fixes #140`)**:
  - Allowed MiBeacon v2/v3/v4/v5 zero-payload button and status event TLVs (`0x560C`/`0x560D`/`0x560E`, `0x4A13`, `0x5661`, `len=0`) while truncating trailing `00 00 00` padding across `smarthome-core`, `unihome_core`, and Python `BleAdapter` / `mibeacon.py`.
  - Updated `Hub._bridge_ble_button_event` to decode MIoT `[{"piid", "value"}]` event argument lists and bridge `(6, 1)` / `(6, 2)` virtual button events onto MIoT spec switch events (such as `siid=5, eiid=1012..1014` on `linp.sensor_ht.ks2bb`, `pdid=21003`) while tagging bridged origin metadata so hybrid catalog+MIoT `action` entities and device triggers never fire twice (`unihome/core/hub.py`, `custom_components/unihome/event.py`).
- **ESPHome Power-Strip Toggle Reliability, Late-MAC Dedup & OTA Key Rebinding**:
  - Protected explicit local YAML node IPs from being overwritten by disabled official Home Assistant `esphome` entries, added live YAML `mtime` hot-refresh and on-demand command reconnect during persistent backoff, preserved single entity instances across late MAC resolution and dynamic 32-bit OTA key re-enumeration, restored panel online availability detection across shared/on-demand managers, pushed live panel rows on entity suffix reclaim (`*_2` -> base ID), and added frontend entity-ID auto-healing (`custom_components/unihome/bridges/esphome.py`, `unihome/platforms/esphome/manager.py`, `frontend/{unihome-panel,device-view-actions}.js`).
- **Cloud, BLE Mesh & Unconfirmed Local Hub Stale-Device Hygiene**:
  - Pruned stale `bindkeys`, `ble_mesh_keys`, and unconfirmed `xiaomihub` cached subdevices absent from authoritative Xiaomi Cloud device inventories while preserving live local-traffic-confirmed devices, locked `Cargo.lock` git provenance for deterministic `--locked` multi-arch CI builds, and guarded pure-Python test runs when `.abi3.so` binaries are absent (`custom_components/unihome/{runtime.py,core/cloud.py}`, `rust/unihome_core/Cargo.lock`).

## [1.2.5] - 2026-12-25

### Fixed
- **Cloud MQTT Subscription Scope Isolation & Account Lifecycle Sync (`Fixes #139`)**:
  - Restricted `CloudMqttTransport._on_bus_devices()` so non-cloud discovery events (`central_mips`, `xiaomihub`, `gateway_root`, `esphome_mesh`, `ble`, and `miio_lan` when cloud scope is active) never expand `_known_dids` or trigger `_schedule_watch` for local-only DIDs outside the logged-in Xiaomi Cloud account, preventing broker `SUBACK` rejections (`unihome/transports/cloud/mqtt_transport.py`).
  - Added `CloudMqttTransport.sync_cloud_devices()` and `CloudHttpTransport.sync_account_devices()` wired into `Stack.apply_account()`, and extended `runtime._detach_cloud_sources()` to actively pop unbound cloud DIDs from `cloud_http` and `unwatch()` them on `cloud_mqtt` — cleanly handling devices discovered locally before cloud binding, shared cloud + central hub devices, and devices unbound from Xiaomi Cloud while remaining active on a local hub (`unihome/transports/cloud/{mqtt_transport,http_transport}.py`, `unihome/stack.py`, `custom_components/unihome/runtime.py`).
- **Automatic Deduplication of Dual-Mode ESPHome + Mijia BLE/Cloud Shadow Devices**:
  - Derived ESP32 universal Bluetooth MACs (`Wi-Fi MAC + 2`) alongside explicit `bluetooth_mac_address` and official Home Assistant ESPHome registry connections so dual-mode ESPHome nodes also bound to Mijia (`blt.*` / `ble_*` shadow entries) are automatically suppressed across panel cards, entity creation, passive BLE tracking, and unknown BLE candidate discovery, while inheriting room assignments and cleaning up pre-existing duplicate shadow HA devices/entities (`custom_components/unihome/{_util,runtime}.py`, `runtime_domains/{ble_mesh,catalog_filters,panel_status}.py`, `bridges/esphome.py`, `unihome/platforms/esphome/manager.py`).

## [1.2.4] - 2026-12-25

### Fixed
- **Local Hub Scope & Boot-Order Protection During Cloud Deleted-Device Sync (`Fixes #138`)**:
  - Preserved devices actively backed by local non-cloud transports (`central_mips`, `xiaomihub`, `gateway_root`, `miio_lan`, `esphome_mesh`, `ble`) during `async_reconcile_cloud_deleted_devices()` and `async_sync_cloud_removed_devices()` when the logged-in Xiaomi Cloud account's device list does not cover the local hub's device scope (`custom_components/unihome/runtime.py`, `unihome/core/hub.py`).
  - Awaited `DeviceNotices.async_ensure_loaded()` prior to cloud deletion reconciliation and applied a bounded startup protection window (`180 s` until known local transports report their initial non-empty device lists) so startup discovery ordering never moves `central_mips` entities into Home Assistant `deleted_entities` (`custom_components/unihome/core/device_notices.py`, `runtime.py`).
  - Cleared stale `_cloud_deleted_dids` entries upon valid local transport re-discovery in `async_add_device()` so affected devices automatically re-register and restore their original `entity_id` and `unique_id` from Home Assistant's `deleted_entities`, while continuing to prune genuinely retired pure-cloud devices (`custom_components/unihome/runtime_domains/catalog_filters.py`, `tests/ha/test_cloud_room_sync.py`).
- **CI Lint & Contract Alignment**: Added missing module-level `time` / `asyncio` imports in `unihome/net/io_hub.py` and `unihome/platforms/homeconnect/cloud.py` (`F821`), preserved golden `_LOCKING` / `_UNLOCKING` tuple constants in `unihome/ai/plan.py` while keeping Chinese lock/unlock safety matching via `_LOCKING_ALL` / `_UNLOCKING_ALL`, and restored immediate eviction-stop (`break`) on MP4 unlink errors in `custom_components/unihome/video/archive.py`.

## [1.2.3] - 2026-12-25

### Performance & Security
- **Shared Rust Core Hot-Path & Safety Hardening (`smarthome-core`)**:
  - **8-Way FNV-1a Sharded `CatalogEngine` Cache**: Split `CatalogEngine` single-mutex LRU into 8 FNV-1a shards and isolated the memory budget into `3/4` spec entry cache + `1/4` decompressed UHCB block cache to eliminate multi-thread contention during burst device setup.
  - **Zero-Allocation Protocol Fast Paths & Decompression Bounds**: Added a `64 KiB` (`GzDecoder::take(65_537)`) decompression bomb cap, `declared < 10` header length underflow guard, and precomputed static `EPP_GET_ALL_WIRE` in `protocols-core::haier`; switched `homeconnect` Base64 key decoding to a zero-heap 128-byte stack buffer; accelerated `miio_session::strip_json_trailing_commas` via byte-jumping spans; and added zero-parse `prop_diff::json_val_matches_raw_fast` scalar comparison.
  - **Coalesced I/O Wakeups, Adaptive TS Remux & HTTP Caps**: Added `AtomicBool` pending coalescing on `WakeupFd` (`smartcore-omni`), replaced the hardcoded 30fps (`3000`-tick) fallback in `media-core::ts_remux` with adaptive `last_dts_step` (`450..=18_000` 90kHz ticks for 15/20/25/30fps cameras), and enforced a `16 MiB` `MAX_HTTP_BODY_BYTES` guard on `smartcore-gemini`.
- **PyO3 Native Bridge & CI Build Acceleration (`rust/unihome_core`, `.github/workflows/build-native-core.yml`)**:
  - Released the Python GIL unconditionally (`py.allow_threads`) inside `haier_parse_localkey_response` during gzip/zlib inflate, rejected `PyBool` coercion in `extract_float_strict` / `dict_get_float_opt!`, interned 12 hot MIoT dictionary keys via `pyo3::intern!`, and enabled `Swatinem/rust-cache@v2` across native CI builds.

### Fixed
- **Router Write-Ordering Guard, Monotonic Budgets & Multi-Platform Hardening**:
  - Armed `TransportRouter` `_WriteGuard` (`cuts`) on mid-flight `AmbiguousTransportError` failovers alongside timeouts while preserving idempotent `set_props` failover, tracked chained write timeouts against a monotonic deadline budget, and stabilized power-on-first property ordering (`unihome/router/domains/{dispatch,ordering}.py`).
  - Pruned completed background task references in `Hub` (`unihome/core/hub.py`), rejected non-finite `NaN`/`Inf` values in `unihome/core/values.py` and `custom_components/unihome/ws/spatial.py`, guarded closed event loops in `unihome/net/io_hub.py`, added jittered exponential backoff in `miio_lan/polling.py`, enforced `hmac.compare_digest` OAuth state verification & bounded error body reads in `transports/cloud/{oauth,http_transport}.py`, validated inner response MACs & socket teardown in `platforms/gree/transport.py`, enforced monotonic cumulative `kWh` clamping & `NaN` filtering in `platforms/sgcc/statistics.py`, validated PKCE verifier entropy & `429 Retry-After` in `platforms/homeconnect/cloud.py`, enforced SSRF scheme/loopback validation in `video/go2rtc.py` and `resolve().is_relative_to(...)` path containment in `video/archive.py`, and bounded AI plan step counts/timeouts/entity domains in `unihome/ai/{plan,executor}.py`.

## [1.2.2] - 2026-12-25

### Performance & Architecture
- **Multi-Ecosystem Protocol & Media Rust Kernel Sinking (`smarthome-core@59c31318`)**:
  - Consolidated the complete Haier protocol stack into `protocols-core::haier` (`38` native functions covering uSS v2 TCP `56800` framing/handshake/`LocalKeyRotated`, Biz AES-128-CBC+MD5 & EPP/CAE stuffing, LHPA200/AC codecs, `UDISCOVERY_UWT` UDP `7083`, China uSDK gateway auth & gzip/plain `devLocalkey` extraction, uHome `0xAA55` CRC-16/AES-128-CBC anti-downgrade codec, and Haier SmartHome Cloud SHA-256 request signing: `0.56 µs/op` uSS AC + CAE, `0.83 µs/op` uHome AES+CRC).
  - Sunk ZhongHong VRF Modbus-like gateway framing & 16-unit batch decoding (`11.41 µs/batch`, `0.71 µs/unit` with `0x12 0x34` heartbeat vs. `gw=0x12 FN_FAN` disambiguation), TP-Link Kasa XOR framing & Tapo KLAP v2 SHA-256/AES-128-CBC session cipher (`2.51 µs/op` enc+dec), Midea `0xAA` UART CRC-8 + `0xAC`/`0xCC` HVAC codecs (`0.57 µs/op`), and Home Connect local running-IV AES-256-CBC + chained directional (`E`/`C`) 16-byte HMAC-SHA256 cipher (`2.35 µs/op`) into `smarthome-core` and `unihome_core`.
  - Added single-pass `mesh-core::passive_ble` (MiBeacon, BTHome v1/v2, ATC, pvvx), streaming AES-128-CBC HLS `.ts` decryption & H.264/HEVC `+faststart` MP4 remuxing (`media-core::hls_archive`, `parse_h265_sps_dims`), 64-bit sequence Tokio `io_miio` UDP reactor, `.rodata` zero-regex `catalog-engine::entity_accel`, and `spatial-core::vacuum_map` RLE/gzip raster decoding.
- **Cohesive Module Consolidation & `_split_loader` Retirement**:
  - Restored all `310` artificially split Rust (`part_*.rs`) and Python (`_part_*.py`, `_*SplitMixin*`, `_settings_labels_a/b.py`) fragments back into natural domain-cohesive modules and permanently retired `_split_loader.py` runtime `compile()`/`exec()` injection.
  - Restored native Python `ABCMeta` `@abstractmethod` enforcement across abstract base classes, removed all blanket `# ruff: noqa` header masks with zero static lint warnings, and reduced the packaged HACS release archive to `507` files.

### Fixed
- **Zhimeng Human Presence Sensor (`zywjw.sensor_occupy.c01`, FW `2.1.2_0035`, BLE Mesh 2.0 `0000C824`) Stuck at `Unknown`**:
  - Exempted mains-powered `sensor_occupy` models (`is_mains_occupancy_model`) from `is_sleepy_or_passive_device` even when the MIoT spec exposes an auxiliary `motion-sensor` service (`siid=3`), restoring boot `_initial_refresh` and `5 s` `_fast_occupancy_plan` polling.
  - Added `zywjw.sensor_occupy.c01` (`执梦人体存在传感器`, `kind="mesh"`) to `product_names.json.gz`, `.rodata` `build.rs`, and `gateway_root` converter catalog.
  - Enabled `CloudApi.prop_get` `datasource=2` shadow-cache fallback for mains occupancy sensors when `datasource=1` returns BLE Mesh gateway RPC errors (`-704083036`), while keeping mains smart plugs (`giot.plug.*`) strict on offline codes.
  - Added `Hub._backfill_occupancy_from_duration_prop` so firmware `2.1.2_0035` periodic `2.8 no-one-duration > 0` / `2.7 has-someone-duration > 0` notifications automatically synthesize uncached or stale `2.1 occupancy-status` (`0` / `1`) and zero the opposite duration counter.

## [1.2.1] - 2026-12-24

### Performance & Architecture
- **Shared Rust Core Hot-Path & Zero-Allocation Optimizations (`smarthome-core@a981335`)**:
  - Eliminated heap allocations and double-hashing across `smartcore-omni`, `mesh-proto`, `mesh-core`, and `protocols-core`: single-hash `BleMeshEngine::check_frame_with_hash` / `commit_frame_hash` dedup, zero-copy `decode_mqtt_publish_payload` / `unpack_mips_payload` slice decoders, stack-allocated varint framing in `unihome_link::encode_frame`, in-place `OmniSwitchboard` / `OmniStateEngine` updates with `u8` suppression bitmasks and split borrows, borrowed `Arc<str>` keys in `LinkPropDiff`, `FxHashMap` in `EventGateCore`, stack MAC formatting in `bthome` / `runtime_core`, and `SigLightExtra` single-pass BLE Mesh SIG transition metadata on `MutationValue::SigLight`.
  - Measured ARMv8 micro-benchmark gains vs. baseline: `frontend.view-utils.safeImgSrc` **6.23M → 8.82M ops/s** (`+41.6%`), `unihome_core.link_wrap_auth_frame` **370k → 628k ops/s** (`+69.7%`), `unihome_core.link_unwrap_auth_frame` **400k → 624k ops/s** (`+55.9%`), `Hub._on_prop` **1.87M → 1.99M ops/s**, and `bthome_parse_service_data` **1.65M ops/s** (`606.8 ns/op`).
- **Frontend Module Hygiene & Render Performance (`custom_components/unihome/frontend/`)**:
  - Pruned **1,275** unused leftover named imports across 24 split ES modules and eliminated **all 11/11** circular import cycles (`ecosystems-view*` and `device-view-hero.js ↔ device-view.js` → **0 cycles** across all 63 frontend JS modules).
  - Made `root-view.js` `renderSettings()` lazily render only the active pane (keeping all wrapper elements intact), consolidated duplicate passes in `renderImport()` / `renderKeys()`, skipped unconditional `buildUnifiedCameras(data)` on non-camera tabs, and added sidebar section caching + `syncStudioToolBar()` + connected canvas ref caching in `spatial-view-canvas.js` (also handling non-6-digit hex/CSS zone colors safely).
- **Fast WebRTC Camera Startup (`custom_components/unihome/video/`, `frontend/view-webrtc.js`, `frontend/device-view-hero.js`)**:
  - Filtered default public STUN servers out of `go2rtc` `WebRTCOffer` payloads (`_filter_go2rtc_ice_servers`) and LAN browser `RTCPeerConnection` configs (`_sanitizeLanRtcConfig`) while preserving TURN/TURNS relays, eliminating `3.5–5.0 s` Pion `stunGatherTimeout` SDP answer stalls behind proxy/TUN or Mainland China networks.
  - Added `StillImageCache.cancel_inflight_only()` on `async_resolve_live_stream` and omitted uncached live `<video poster>` URLs so clicking Play immediately aborts competing cold RTSP/ffmpeg snapshots while keeping already-cached still frames intact.
  - Upgraded the legacy default `go2rtc` supervisor keepalive from `45 s` to `300 s`, batched `go2rtc`/`ffmpeg` binary lookup into a single executor call, extended RTSP SDP codec (`6 h` SWR), G2H RAM-RTSP ready (`30 m` + `0.25 s` cold polling), and G2H Pro dynamic URL (`1 h` SWR) caches with post-scan background prewarming and tracked `_bg_refresh_tasks` teardown, shortened Xiaomi P2P wake polling (`0.35 s`) and post-wake settle (`0.12 s`), skipped `camera/webrtc/get_client_config` WS round-trips for `xiaomi_p2p_webrtc`, and triggered immediate playback on `onloadedmetadata`.

### Fixed & Security
- **Zero-Blocking `_split_loader` Bytecode Prewarming & `core_missing` Safety (`#135`, `custom_components/unihome/_split_loader.py`, `unihome/_split_loader.py`, `custom_components/unihome/__init__.py`)**:
  - Prewarmed all `228/228` split bytecode `CodeType` objects (`115` HA integration + `113` core `unihome` parts in `~4.7 ms`) off the event loop inside HA's `import_executor` and `_preload_entry_imports()` (alongside lazy entity/gateway converter parent modules), indexed `_CODE_CACHE` by both `abspath` and `realpath` with zero-syscall `_resolve_part_path`, offloaded any unexpected event-loop cold cache miss onto a daemon worker thread (`0` `open()` / `os.stat()` syscalls on the event loop), and gated eager `.services` / `.ws` imports behind `_core_ok = ensure_core_importable()` so source-only installs without `_lib/` still load `config_flow` cleanly and abort with `core_missing`.
- **Temperature/Humidity Sensor Classification (`#136`, `frontend/device-view-i18n.js`, `frontend/device-view-charts.js`)**:
  - Prioritized explicit `device_class` (`temperature` / `humidity` / `battery`) and excluded `entity_id` from keyword matching in `_aqKind()` so devices whose generated `entity_id` contains the device name (e.g. `miaomiaoce.sensor_ht.t8` `temperature_and_humidity_monitor_*`) never misclassify the battery sensor as temperature.
- **Full-Stack Swarm Security, PyO3 & Parser Hardening (`Waves 1–9`)**:
  - Hardened 81+ backend, PyO3 (`unihome_core` GIL releases, strict `i64`/`PyBool` invariants, clone reduction), HA `2026.9+` (`vol.In([True])` in `rmm_schemas.py`, `BinarySensorDeviceClass.SAFETY`), frontend, and packaging findings; guarded malformed IPv6 `Origin` headers with `403` in `unihome/daemon/http_api.py`; updated `asyncio.iscoroutinefunction` to `inspect.iscoroutinefunction` for Python 3.14 compatibility.
  - Added 84,000+ deterministic `xorshift64` PRNG & differential equivalence fuzz iterations (plus hypothesis-free `tests/tfuzz/conftest.py` fallback and 15 new local fuzz tests in `tests/tfuzz/test_wave6_deterministic_fuzz.py`), fixing 6 real bugs in `smarthome-core`: short `0x55AA` Tuya frame, 10th-byte ESPHome `u64` varint overflow, H.264 SPS scaling list `rem_euclid(256)`, `1e308` NaN geometry area bypass, `switchboard::canonicalize_value` `2^63` IEEE-754 float saturation, and UTF-8 preservation + CTL/semicolon sanitization in Xiaomi QR cookie headers.

## [1.2.0] - 2026-12-23

### Added
- **Robot Vacuum SLAM One-Click Floorplan Import & Spatial Studio Upgrade (`custom_components/unihome/spatial/vacuum_map.py`, `ws/spatial.py`, `frontend/spatial-view*.js`, `frontend/unihome-spatial-card.js`)**:
  - Automatically discovers Home Assistant & UniHome SLAM robot vacuums and paired map `camera.*` / `image.*` entities across Xiaomi Map Extractor, Dreame, Roborock, and Valetudo, fetches live PNG/JPG/WebP floorplan images into `/unihome_static/floorplans/*` with strict header dimension parsing and slug traversal protection, solves full 2D affine/similarity LiDAR-to-pixel physical scale (including 90°/180°/270° rotated SLAM maps), auto-matches segmented rooms to Home Assistant Areas (binding door sensors & occupancy radars), and pins the vacuum/charger dock on the canvas.
  - Added XiaoAI Speaker (`xiaomi.wifispeaker.l05c` / `l05b`) `play_text` & `execute_text_directive` Home Assistant `text` entities alongside MiNA `mibrain` `nlp_execute` (`{"tts": ..., "nlp": 1, "nlp_text": ...}`) and seamless OAuth/MIoT `cloud_http` action fallback in `unihome.intelligent_speaker`.
- **AI Multi-Device Plan Scaling (`#134`, `unihome/ai/{plan,executor,service,client}.py`, `custom_components/unihome/const.py`)**:
  - Raised the default whole-plan action limit `MAX_ACTIONS` from `10` to `64` (matching the default 60-device AI catalog budget so whole-home scenes fit in a single plan while preserving per-device action caps, duplicate filtering, and risk/lock safety gates), raised `Executor` default `RATE_PER_MIN` from `20` to `128` so multi-device plans are not mid-batch throttled, raised Anthropic's unset `max_tokens` fallback from `1024` to `4096`, and added optional `unihome.ai.plan_max_actions` (`1..500`) YAML override support.

### Fixed & Performance
- **XiaoAI Speaker (`xiaomi.wifispeaker.l05c`) MiNA & Multi-Path Availability Hardening (`unihome/core/{codes,hub}.py`, `transports/miio_lan/transport.py`, `transports/central_mips/transport.py`, `bridges/xiaoai.py`)**:
  - Classified Xiaomi Cloud `-704220008` / `-704040003` / `-704220035` (`Invalid IID`) as `CLOUD_UNSUPPORTED_CODES` (`NotSupported` rather than `TransportError`) so unimplemented speaker properties never trip the `cloud_http` circuit breaker or mark the speaker offline, excluded broken phantom `clock` & `play_loop_mode` MIoT IIDs on `l05c`/`l05b` (with MiNA loop-mode fallback), parked `miio_lan` `rpc_unsupported` for 30 minutes on `-32601` speakers while keeping LAN UDP `HELLO` liveness active and self-healing false write-offline states, skipped cloud-MiBrain text actions on `central_mips` in `0 ms`, and added singleflight 401 `PassTokenExchange` refresh & `XiaoAiManager.async_load` locking.
- **Round-3 Full-Stack Swarm Security, Concurrency & Hot-Path Hardening (`smarthome-core@36c6a58`)**:
  - **Rust Media, mDNS, Matter TLV & Tokio I/O Hub Hardening**: Added checked Exp-Golomb SPS math and 8 MiB PES / 512 KiB ADTS caps in `ts_remux`, strictly decreasing mDNS pointer-hop guards & checked `u16` length encoding, `checked_add` TLV bounds in `smartcore-matter`, heap-allocated 8 KiB WebSocket/MQTT stream buffers, and zero-alloc flat `IoHubEvent` fan-out.
  - **Router, BLE, MQTT & LAN Concurrency / Hot-Path Fixes**: Added `O(1)` `_stall_healthy` tracking & `_stall_min_expiry` reset in `TransportRouter`, zero-alloc `_EMPTY_WINDOW` on `PathStats(fast_window=0)`, `O(1)` `_did_counts` reference counting in `BleAdapter`, cross-slice `dup_fd` cleanup in `RouterBleProxyClient._stream_hci`, `MqttClient` post-connect restore survival, per-device `poll_lock` + unpolled `None`-poisoning prevention in `BaseLanPlatformTransport` & `ZhongHongTransport`, `HaierUssSession` `_hb_lock`, `HomeConnectLanClient.close()` pending-future wakeups, bounded `TaiseiaClient` / Panasonic / Daikin HTTP reads, `169.254.0.0/16` link-local metadata SSRF blocking in `normalize_base_url`, and thread-safe `_split_loader` `.pyc` temp writes with automated AST `F821` verification across all split modules.
  - **Spatial Studio, WebSocket & Release Minifier Hardening**: Enforced strict XML allowlist sanitization on uploaded SVG floorplans (blocking `<script>`, `<foreignObject>`, XXE, and `on*` handlers) plus non-symlink static serving, admin enforcement on `unihome/spatial_status`, secret scrubbing across spatial/gateway WS errors, 60Hz-safe 90ms trail-decay scheduling in `<unihome-spatial-card>`, and CSS `calc/min/max/clamp` binary `+` whitespace preservation in `build_release_zip.py`.
- **Round-2 Full-Stack Swarm Security, FFI & Hot-Path Optimizations (`smarthome-core@2805b68`)**:
  - **PEP-552 `.pyc` Split-Loader Cache (`_split_loader.py`)**: Compiled and cached source-hash-checked `.pyc` bytecode across split modules, cutting cold integration import latency by **18.7x** (`739.94 ms -> 39.50 ms`).
  - **`O(1)` Hub & Router Secondary Indexes (`unihome/core/hub.py`, `router/domains/{diagnostics,health_stats}.py`)**: Added `_unconfirmed_by_did` secondary index on `Hub` (`unconfirmed_write_keys` **83.2x** faster; `forget_devices` **52.8x** faster), replaced `O(N)` `min()` scan with `O(1)` FIFO `next(iter(...))` eviction in `RouterDiagnosticsMixin._note_confirmed`, and batched `RouterHealthStatsMixin._bump`.
  - **Native Rust & Frontend/Entity Hardening**: Hardened RTSP `?flag&token=...` URL redaction, `CircuitBreakerCore` `NaN` sanitization, `O(N^2)` incremental spatial radar clustering + flat-buffer Hungarian tracker (`78.84 µs/tick`), fail-closed `ws_spatial_history(clear=True)` admin enforcement, `NaN`/`Inf` validation on `UniHomeRemote`, optimistic TTL/offline expiry on `UniHomeSelect`, concurrent `go2rtc` snapshot singleflight coalescing, and **zero CSS `:has()`** across all frontend ES modules for legacy WebView compatibility.

## [1.1.1] - 2026-12-23

### Added
- **Spatial Radar Engine & Unified Floorplan Studio (`spatial-core` in `smarthome-core`)**: Added multi-floor floorplan manager (`/unihome_static/floorplans/*`, drag-and-drop PNG/JPG/WebP/SVG upload, two-point wall ruler scale solver, auto-generated HA Area blueprint SVG, and smart-device pins), 2D/3D Constant-Velocity Kalman + One-Euro + Kuhn-Munkres (Hungarian) multi-target tracker, anisotropic 3+ spot least-squares pose calibration, physical door-coupled `Entrance` (0ms birth) & furniture `Stationary Hold` fast-release state machine, 1D MiBeacon `0x484E` / LD2410 annular sector fusion, 3D Fall Guardian with offline `Unavailable` protection, ESPHome `ld2450` 23-vertex polygon & `0x00C2` BLE hardware zone inverse compiler, 48h zero-Recorder deadband trajectory replay, zero-idle dual-engine `<unihome-spatial-card>`, and full `radar_map_manager` (`rmm/stream`, `rmm/history`, services, `<radar-map-card>`) drop-in compatibility.
- **Upstream Protocol & Catalog Enhancements**: Added BTHome v2 `0x62`–`0x67` sensor objects and `0xF0`–`0xF2` metadata framing; added `dooya.motor.1545mc` (`30198`), `xiaomi.switch.w2b` (`28245` / `XMS01BXS`), `xiaomi.switch.w3` (`21608` / `XMS01CXS`), and `madv.cateye.mi3sg`; added token-only miIO LAN handshake `hdr_did` write/action fallback.

### Fixed
- **CI Test & Packaging Hardening**: Mapped native Tokio `LINK-01` frame-auth/codec failures to `CodecError`; guarded `_spec_loader` optional keyword forwarding; preserved split-loader parent typing imports during release zip pruning; guarded `LinkClient.invalidate_prop` calls against non-`LinkClient` mocks; resolved stale split-coordinate ghosting and LD2410 `_moving_distance` / `_detection_distance` discovery.

## [1.1.0] - 2026-12-23

### Added
- **Wave-5 Native Rust Data-Plane & Structural Consolidation**: Sank `xiaomihub` `LINK-01` full-duplex stream & 60s `FT_PROPS` state deduplication into Tokio `SmartCoreIoHub`; compiled `miio2miot` rule/template engine in Rust `CatalogEngine` with live `<config>/unihome_miio2miot.json` & UI `customizes` `miio_specs` hot-overrides plus built-in `xjx.toilet.relax` `flush-on` (`action.2.101`, #133); wired `NativeMqttSessionState`, single-pass Rust `zigbee_lumi` JSON/resource parser & `NativeZigbeeTelemetryGate`; accelerated `/unihome` panel device classification & group tallying in Rust (`classify_and_tally_device_py`); added pure-Rust zero-transcode MPEG-TS to `+faststart` MP4 event clip remuxing (`ts_remux`); and extracted shared `_split_loader.py` across 117 split modules.
- **Wave-4 Native Rust Protocol & Routing State Machines (`smarthome-core@2ad2a31`)**:
  - Exposed stateful `NativeMiioSession` (`miio_session.rs`), `NativeMqttSessionState` + OASIS §4.7 `mqtt_topic_matches_py` (`mqtt_state.rs`), and `NativeRouteOrderEngine` + `rank_route_candidates_py` (`route_arbiter.rs`) in `unihome_core` across all 6 native `.abi3.so` targets.
- **Local `xiaomihub` Central Hub Live Presence (`LINK-01` `hub_did`)**:
  - `LinkedXiaomiHubTransport` now ingests `hub_did`, `hub_model`, `hub_mac`, `hub_name`, `hub_room`, and `hub_role` from `xiaomihub` `FT_SUB`, registers the local central hub as a push-only `local_hub` device, overrides stale Xiaomi Cloud `isOnline=false` when `xiaomihub` runs in passive local `secondary` mode, and badges the card as `本地中枢 • 本地` (`Local Hub • Local`).
- **Full `<= 800`-Line Modular Architecture**:
  - Modularized 100% of first-party Rust (`.rs`), Python (`.py`), and 60 ES module frontend (`frontend/*.js`) source files to `<= 800` lines, unified `ManagedBridge` (`bridges/base.py`) & `EcosystemAdapter` (`ecosystems/base.py`) ABCs, and switched `_bootstrap.py` to a scoped PEP 451 `MetaPathFinder` (`_VendoredUnihomeFinder`) with zero global `sys.path` pollution.

### Fixed
- **Multimode Gateway (`lumi.gateway.mgl03`) Post-Power-Outage Telnet & MQTT Auto-Recovery (`Issue #132`)**:
  - Replaced legacy `set_ip_info ["PUT=telnetd"]` unlock fallback with XiaomiGateway3-compatible JSON `{"ssid": "\"\"", "pswd": "1; passwd -d $USER; riu_w 101e 53 3012 || echo enable > /sys/class/tty/tty/enable; telnetd"}` plus `miio_system_command_password(did, mac, miot_key)` `system_command` fallback.
  - Probed TCP `:23` after settle even when `mgl03` returns miIO `-9999 user ack timeout` after forking `telnetd`, preserved `mac` & `extra` (`miot_key`) on recovery `DeviceInfo`, reset power-outage `TimeoutError` backoff upon first `ConnectionRefusedError`, and capped `MqttBridge._reconnect` retry interval to `<= 15s` when `auto_recover_mqtt` is enabled so UniHome never stalls on `连接中`.
- **Local Link RTT & 802.11 DTIM Sleep-Wake De-biasing (`ESPHome Mesh`, `BLE`, `miIO LAN`, `Haier LAN`)**:
  - Separated ESPHome proxy TCP link heartbeat RTT (`best_proxy_rtt_ms()`, ~3–12 ms) from downstream 2.4 GHz BLE Mesh multi-hop air-interface ACK latency (`avg_ack_ms`, ~200–500 ms), added continuous 20 s Tokio native API ping RTT sampling during active BLE streaming with immediate warm follow-up ping on `>= 35 ms` 802.11 DTIM wake spikes, and timed the awake `MSG_DEVICE_INFO_REQ` handshake frame so `esphome_mesh` and `ble` never freeze on cold-boot wake latency.
  - Added warm follow-up probe replacement for cold `> 40 ms` `_hello` 802.11 DTIM wake seeds in `MiioLanTransport`, immediate warm heartbeat de-biasing + `TCP_NODELAY` + 9600-baud E++ MCU serial turnaround isolation in `HaierLanTransport` / `HaierUssSession`, and `>= 80 ms` stale-seed rejection for `esphome_mesh` and `haier:` in `latency_store.py`.

## [1.0.3] - 2026-12-22

### Added
- **New Entity Platforms & Proactive Diagnostics (`siren`, `valve`, `update`, `proactive_diagnostics`)**:
  - Added Home Assistant `siren` (duration/tone/volume gateway & alarm sirens), `valve` (motorized water/gas valves with position/opening state), and `update` (MIoT & gateway firmware OTA entities with progress tracking) platforms across all 13 UI locales.
  - Added `unihome/proactive_diagnostics` WebSocket endpoint powered by native Rust `smarthome-core` (`5dc5c0c`): `< 8 °C` CR2032 coin-cell cold-sag compensation (`evaluate_coin_cell_health_py`), BLE proxy blindspot detection (`detect_ble_blindspots_py`), filter/brush/RO consumable life forecasting (`evaluate_consumable_life_py`), and TOU valley-tariff window scheduling (`recommend_valley_window_py`).
  - Added zero-config local `xiaomihub` `LINK-01` auto-discovery (`~/Services/xiaomihub/data/local/unihome-link.json`) and Gemini Home AI `dry_run` preview with 15-second `undo` state rollback.
- **Modular `/unihome` Panel Upgrade (`device-topology.js`, `device-drawer.js`, `ecosystem-wizard.js`)**:
  - Split and upgraded the ESM panel with a 4-tier live SVG transport topology map & per-device 4-hop mini-topology, dual-mode widened device inspector (600px centered frosted-glass card default + 1-click 560px right side drawer with unblurred main view) & extracted Light-Group manager, multi-step LAN ecosystem wizard & proactive health dashboard, 149/150 HomeKit shard capacity bar, 120-row progressive viewport windowing, and Safari `< 17.4` wall-panel compatibility (`groupBy` / non-mutating `.sort()`).

### Fixed & Changed
- **Native Rust `unihome_core` & Security Hardening (`smarthome-core@5dc5c0c`)**:
  - Eliminated all production `.lock().unwrap()` calls across `unihome_core` (`unwrap_or_else(|e| e.into_inner())`), switched `BytesLike` to zero-copy `Vec<u8>` ownership, and accelerated batch BLE/catalog marshaling with `PyList::new_bound` + `pyo3::intern!`.
  - Enforced Matter Passcode weak/test value rejection (`is_weak_or_test_passcode`) & CSPRNG commissioning credential generation, HomeKit HAP 149-accessory automatic sub-bridge sharding & dynamic ephemeral port readback (`bound_port()`), Haier U+ OAuth query-string log scrubbing (`scrub_haier_url`), fsync-durable curator store persistence, bounded `OrderedDict` LRU dedup in `UniHomeHub`, monotonic TTL login-session cleanup, and async lifecycle locks in `UniHomeSupervisor` & `driver_registry`.

## [1.0.2] - 2026-12-22

### Fixed
- **Rooted Gateway MQTT Auto-Recovery (`Issue #130`, Real-Hardware Hardening)**:
  - Detect and launch `/data/openmiio_agent` when stock `/bin/mosquitto` runs bound to `127.0.0.1:1883` after power loss on `lumi.gateway.mgl03` / `mcn001` / `mgl001` (re-patching `/tmp/mosquitto` to `0.0.0.0:1883` and restoring BLE/Mesh/Z3 MQTT bridging instead of aborting as `service_running_port_unreachable`).
  - Add default `"admin"` password fallback to `TelnetShell.connect()` on `mgl03`, `SshShell` -> `TelnetShell` fallback on `multimode_gw2` (`mcn001`/`mgl001`), IPv4-mapped IPv6 (`::ffff:127.0.0.1`) loopback detection, stripped-BusyBox TCP reachability fallback, and `"status": "idle"` schema consistency on `GatewayRootTransport.recovery_snapshot()`.
- **BLE SIG Mesh Lightness Stability**: Suppress spurious non-transition `1..100` `0x824E`/`0x8260` broadcasts on confirmed 16-bit (`> 100`) lights across `BleAdapter`, `EsphomeMeshTransport`, and `smarthome-core` (`b9fbe36`), while preserving `0..100` percentage scaling for `wy0*` OEM lights.

## [1.0.1] - 2026-12-22

### Added

- **Optional Rooted-Gateway Local MQTT Auto-Recovery (Issue #130, `unihome/transports/gateway_root/{root.py,mqtt_bridge.py,__init__.py}`, `custom_components/unihome/`)**:
  - Added per-gateway opt-in `auto_recover_mqtt` toggle (default `false`, live-applied without stack reload) and one-click `recover_mqtt` action on the Hubs & Gateways page via `unihome/gateway_control` (`set_auto_recover_mqtt` / `recover_mqtt`).
  - After boot/runtime `ConnectionRefusedError` persists past the startup grace window (`recover_boot_grace_s=20s`, `recover_min_failures=3`), `RootManager.recover_mqtt_service()` reuses the guarded `mosquitto` startup command (`pidof`/`pgrep` check) to inspect listening sockets and running processes first—starting `mosquitto` only when confirmed stopped, reopening Telnet/SSH via local miIO UDP when a valid token is available, and never duplicating or killing an already-running process.
  - Enforces bounded retry attempts (`recover_max_attempts=3`) and cooldown (`recover_cooldown_s=300s`), immediately reconnects and restores device subscriptions/availability without reloading UniHome once port `1883` recovers, and surfaces secret-free status, failure reasons, and manual recovery hints (e.g. `permission_denied`, `shell_unreachable`, `service_running_port_unreachable`, `exhausted`) in the Hubs UI.

## [1.0.0] - 2026-12-21

### Added

- **Complete Shared Rust Kernel Unification (`rust/unihome_core` on `smarthome-core` `ff718d4ad062`)**:
  - **Zero-Regex Native Redaction, Masking & Numeral Normalization (`custom_components/unihome/core/redact.py`, `runtime.py`, `unihome/ai/fast.py`)**: Migrated log/diagnostic credential scrubbing (`scrub_log_line`: PEM blocks, URL passwords, OAuth query/fragment tokens, Bearer headers, key-value secrets, and 24+ char hex material), IPv4 and RFC 5952 `/64` IPv6 masking (`mask_ip`), DID/UID middle masking (`mask_middle`), firmware version tuple extraction (`parse_version_key`), and Chinese numeral parsing (`parse_zh_int`, `replace_zh_numerals`) to single-pass zero-regex Rust.
  - **Compiled O(1) Device Filter Engine & MIoT Coercion (`custom_components/unihome/core/filters.py`, `unihome/core/values.py`)**: Added `CompiledDeviceFilter` in Rust for `O(1)` hash-set evaluation across `homes`, `devices`, `rooms`, `connection`, and wildcard `models` include/exclude rules, plus zero-exception `parse_miot_bool_str` and `coerce_miot_number`.
  - **Full Native MiBeacon Object & Smart Lock Decoder (`unihome/ble/objects.py`)**: Migrated MiBeacon `0x0003`..`0x6003` EID payload decoding—including environmental telemetry, millimeter-wave radar `0x484E`, occupancy durations, multi-button events, and MIoT v2 / 4cs / Loock smart lock actions, anomalies, and door states—to pure Rust (`decode_mibeacon_object_py`).
  - **Native Circuit Breaker, Backoff, Wire JSON & LAN Appliance Codecs (`unihome/router/breaker.py`, `unihome/net/backoff.py`, `unihome/net/jsonwire.py`, `unihome/platforms/panasonic/{echonet,taiseia}.py`, `unihome/platforms/daikin/protocol.py`)**: Migrated per-path `CircuitBreakerCore` state transitions, capped exponential backoff math, single-buffer `serde_json` wire codecs (`json_dumps_compact_opt`, `json_dumps_bytes_opt`, `json_loads_any`), Panasonic ECHONET Lite & TaiSEIA 101 binary/hex frame codecs, Daikin `key=val` LAN response parser, `LINK-01` HMAC-SHA256 authenticated gateway link framing, and zero-alloc device classification (`device_classify.py`) to `unihome_core`.
- **SSD / Flash Disk-Wear & Recorder Pressure Reduction (`entity.py`, `sensor.py`, `scene.py`, `bridges/esphome.py`, `video/go2rtc.py`)**:
  - Replaced fragile manual attribute copying with an MRO-safe `__init_subclass__` merger for `_unrecorded_attributes` across all Home Assistant entity subclasses so high-churn diagnostic metadata never bloats SQLite/PostgreSQL `state_attributes`.
  - Wired Rust 60s 4-way set-associative `TelemetryGate` deadband filtering on sub-threshold RSSI/LQI/diagnostic sensor jitter and `atomic_write_if_changed` / `fast_content_fingerprint` content gating before disk config writes.

### Changed

- **Top-Level Domain Architecture Decomposition (`runtime.py`, `router.py`, `cloud.py`)**:
  - Decomposed 8,984-line `custom_components/unihome/runtime.py` into a 2,509-line lifecycle core + 5 cohesive `runtime_domains/` mixins (`polling` with `O(1)` `_vrf_group_cache`, `ble_mesh`, `catalog_filters`, `panel_status`, `registry`).
  - Decomposed 4,282-line `unihome/router/router.py` into an 809-line core + 4 zero-overhead `__globals__`-rebound `unihome/router/domains/` mixins (`health_stats`, `ordering`, `dispatch`, `diagnostics`).
  - Decomposed 3,508-line `custom_components/unihome/core/cloud.py` into a 1,610-line persistence/session core + 3 `cloud_domains/` mixins (`room_metadata`, `keys_sync`, `auth_oauth`).
- **UniHome Frontend Panel Visual & UX Overhaul (`custom_components/unihome/frontend/unihome-panel.js`)**:
  - Merged desktop `<header>` and primary `<nav>` (`@media (min-width: 860px)`) into a unified 52px sticky glassmorphic topbar, reclaiming 49px of vertical viewport space while preserving full DOM compatibility and responsive mobile/sidebar layouts.
  - Unified `binary_sensor` (`感应器`) and `sensor` (`传感器`) into a single `传感器` category filter chip, removed forced two-row `.chips.cats{flex-wrap:balance}` wrapping, and ordered category chips by control priority (`$R`) instead of ASCII alphabetical order.
  - Guarded appliance classification, icons, and card subtitles against smart plugs/strips named after appliances (e.g. `冰箱洗碗机插座`, `冰箱洗碗机插线板` render `插座` + `power-socket-eu` instead of `洗碗机` + `washing-machine`), collapsed hidden `.speclnk` width when unhovered so short subtitles never truncate to `洗...`, unified active card border/glow/icon/toggle domain accent variables (`.hk-sw`, `.hk-sens`, `.dev.lit`, `.dev .tog.on`), and widened Link Health `.row .name` (`min-width: 156px`).

## [0.6.22] - 2026-12-21

### Added

- **Rust Native Kernel Hot-Path Expansion (`rust/unihome_core`, `smarthome-core` `aa205d8`)**:
  - **BTHome v1/v2 Native Codec & AES-128-CCM Decryptor (`unihome/ble/bthome.py`)**: Migrated BTHome `0x181C`/`0x181E`/`0xFCD2` service-data decoding (57 numeric specs, 28 binary specs, button/dimmer events, text/raw objects, IEEE-754 `f16`/`f32` finiteness checks) and RFC 3610 AES-128-CCM decryption to pure Rust (`bthome_parse_service_data`).
  - **BLE Mesh Adaptive Health & Quantile Engine (`unihome/transports/esphome_mesh/health.py`)**: Added stack-allocated `[f64; 16]` ring-buffer quantile/packet-loss primitives (`mesh_health_compute_silence_timeout`, `mesh_health_compute_probe_timeout`) and `MeshHealthEngine` in Rust.
  - **Single-Pass Room Light Group Aggregator (`custom_components/unihome/core/light_groups.py`)**: Migrated multi-entity room light group state aggregation (`available`, `any`/`all` `is_on`, `round_ties_even` brightness/color temperature/RGB, active color mode, effect) to single-pass Rust `aggregate_light_group_py` with per-cycle snapshot caching.
  - **Zero-GIL Crypto, BLE Provisioning, Proximity & Tariff Primitives**: Enabled and wired Rust fast paths for `aes_cbc_encrypt`/`aes_cbc_decrypt` (Haier uHome TCP 56800 & Xiaomi SmartCamera HLS archive clip decryption), `tplink_klap_encrypt`/`tplink_klap_decrypt` (TP-Link Tapo KLAP v2), binary `sm4_ecb_encrypt_bytes`/`sm4_ecb_decrypt_bytes` (SGCC 95598), `0xFE95` BLE Mesh secure provisioning RDT/auth/HKDF (`mesh_provision.py`), BLE proximity room normalization (`proximity_room.py`), and tiered electricity tariff billing (`compute_month_bill_py`), eliminating top-level Python `cryptography` imports across protocol hot paths.
- **UPnP / IGD Router WAN Panel Card (`custom_components/unihome/frontend/ecosystems-view.js`, `ws/ecosystems.py`, `ecosystems/payload.py`)**: Wired backend UPnP/IGD WAN telemetry into the Ecosystems view with one-click entity adoption, enable/disable toggle, router host override, external IP, and live link status.
- **Switch-as-X In-Place Light Migration Card (`custom_components/unihome/frontend/migration-view.js`)**: Wired `unihome/migrate_switch_as_x_preview` and `unihome/migrate_switch_as_x_apply` into the Advanced -> Migration panel to convert `switch_as_x` wrappers to native `light.*` entities while preserving entity IDs and automations.

### Fixed

- **Aqara G2H / G2H Pro Wi-Fi Camera False-Offline Fix (`custom_components/unihome/video/g2h.py`, `video/manager.py`)**: Treated TCP `RST` (`ConnectionRefusedError`), active mDNS presence, and non-unavailable sibling HA entities on the same MAC as proof of Wi-Fi host liveness when Telnet `:23` / RAM RTSP `:554` is not yet unlocked (`G2H (待开启 Telnet)`), keeping powered-on Wi-Fi cameras online while preserving offline detection on genuine TCP timeouts.
- **HomeKit Bridge Paired Status Detection (`custom_components/unihome/ecosystems/bridges.py`, `ws/ecosystems.py`)**: Checked `hass.data["homekit"]` alongside `entry.runtime_data`, `driver.state.paired_clients`/`client_properties`, off-loop `.storage/homekit.<entry_id>.state` cache, and active SmartCore Rust HAP takeovers so paired HomeKit bridges no longer misreport as `Unpaired`.
- **Link Health Cloud Deduplication & Live Proxy/Cloud/BLE RTT (`custom_components/unihome/core/cloud.py`, `runtime.py`, `frontend/unihome-panel.js`, `unihome/transports/cloud/http_transport.py`, `esphome_mesh/api.py`, `esphome_mesh/pool.py`)**: Merged duplicate `cloud_mqtt` / `cloud_http` Link Health rows into a single `米家云端` (`Xiaomi Cloud`) row, forwarded `on_http_rtt` on slotted `LiveCloudApi`, exposed live Rust `io_hub.esphome_rtt_ms` on `EspHomeApiClient.rtt_ms`, and populated live RTT for `esphome_mesh` and `ble` rows.
- **Dual-Plane SmartCore Matter 1.3 Operational mDNS (`custom_components/unihome/bridges/smartcore_matter.py`)**: Separated `_matterc._udp.local.` commissionable discovery from persistent `<CompressedFabricID>-<NodeID>._matter._tcp.local.` operational mDNS records (with `0x`-prefixed hex `node_id` parsing and a 0.5s commissioning watcher), preventing Apple Home / Google Home / Alexa fabrics from losing reachability after commissioning closes.
- **BLE Mesh Unverified Probe Rotation, Backoff & Offline Convergence (`unihome/transports/esphome_mesh/health.py`)**: Rotated unverified `(siid, piid)` probe candidates on timeout, applied exponential retry backoff (`retry_backoff_base_s * 2**(attempt-1)`), and transitioned unresponsive unverified devices to `OFFLINE` after `unverified_offline_timeout_s` total radio silence.
- **Config Flow Cleanup Task Strong Reference (`custom_components/unihome/config_flow.py`)**: Retained background cleanup tasks in `_CLEANUP_TASKS` with `add_done_callback(_CLEANUP_TASKS.discard)` to prevent premature GC cancellation.
- **UniHome Frontend Panel UX & Localization Fixes (`custom_components/unihome/frontend/unihome-panel.js`, `ecosystems-view.js`, `smartcore-view.js`)**: Fixed appliance card subtitle short-circuiting (`洗碗机` / `净水器`), suppressed misleading `· 本地` badges and local/cloud header pill counts on offline devices, clamped sub-`0.05 W` negative standby ADC jitter (`-0.04 W` -> `0 W`), displayed `number`/`select` state values in room header pills, added intra-panel `history.pushState`/`popstate` browser Back/Forward navigation, fixed `zh-Hant` detection order, and added CSA Test VID `0xFFF1` pairing notes.

## [0.6.21] - 2026-12-21

### Fixed

- **Recorder Write-Amplification Deadband (`custom_components/unihome/sensor.py`, `custom_components/unihome/bridges/esphome.py`)**: Added a 60s per-device-class jitter deadband (`temperature: 0.15°C`, `humidity: 0.5%`, `CO₂/TVOC: 15`) for `MEASUREMENT` sensors on both `UniHomeSensor` (even when `precision` is set) and `UniHomeEspSensor` (with 15s coalescing for jitter-sensitive air/climate sensors), suppressing 5s oscillation noise while preserving immediate availability changes and sustained drift writes after 60s.
- **Video IR LED Sync Exception Guard (`custom_components/unihome/switch.py`)**: Caught connection/timeout errors in `UniHomeVideoIrLedSwitch.async_sync_state` so unreachable G2H telnet sockets no longer emit unhandled `Task exception was never retrieved` tracebacks.
- **Dynamic ESPHome First-Enable Reload (`custom_components/unihome/__init__.py`)**: Forced a config entry reload in `_can_apply_options_live` when `esphome.enabled` transitions from `false` to `true` before platform adders were registered, ensuring entities are created immediately without manual reload.
- **OpenAI Default TTS Model (`custom_components/unihome/ai/control.py`, `custom_components/unihome/frontend/ai-view.js`)**: Defaulted blank TTS model to `gpt-realtime-2.1-mini` for `api.openai.com` endpoints (ahead of the 2027-01-06 shutdown of `tts-1` and `gpt-4o-mini-tts`) while keeping `tts-1` compatibility for third-party REST endpoints.

### Added

- **Multi-Metric Air Quality History Charts (`custom_components/unihome/frontend/device-view.js`)**: Added `CO₂`, `PM2.5`, `TVOC`, `PM10`, `Temp`, `Humidity`, and dual-axis `T+H` tabs to the `air_monitor` device dialog chart card with 24h / 7d / 30d history loading.

## [0.6.20] - 2026-12-21

### Fixed

- **Wi-Fi Zero-Wake Availability (Plan A)** (`unihome/core/hub.py`, `tests/core/test_sleepy_and_multi_source_availability.py`): Suppress unilateral `miio_lan` false-offline without probing/waking when `central_mips` or `cloud_mqtt` is connected & online (or the device is sleepy/battery-only), keeping strict no-cache `cloud_http` probing only for legacy QR-only mains devices.
- **Multi-Gateway & 7-Category Offline Hardening** (`unihome/transports/central_mips/transport.py`, `unihome/transports/xiaomihub/transport.py`, `unihome/transports/xiaomihub/link/transport.py`, `unihome/transports/gateway_root/mqtt_bridge.py`, `unihome/transports/esphome_mesh/health.py`, `tests/gwroot/test_rtt_and_partial.py`, `tests/ble/test_esphome_mesh_health.py`): Prevent local hubs from vetoing `blt.*`, `proxy.*`, absent/roamed DIDs, foreign unheard Mesh subdevices, or sleepy devices; classify `MAINS_OCCUPANCY_MODELS` (e.g., `rhj.sensor_occupy.l730a`, `linp.sensor_occupy.es4b`) as `PowerSource.MAINS`.
- **Linp & `blt.*` Local Link, Event Bridging & Recovery Fixes** (`custom_components/unihome/runtime.py`, `custom_components/unihome/event.py`, `unihome/core/hub.py`, `unihome/ble/objects.py`, `unihome/transports/cloud/http_transport.py`, `unihome/transports/cloud/mqtt_transport.py`, `unihome/transports/central_mips/transport.py`, `unihome/transports/xiaomihub/link/transport.py`):
  - Recognize `central_mips` push-only local links (`pushAvailable=True, specV2Access=False`) in route state, panel badges, `_sleepy_blt_effective_srcs()`, and `_has_local_reach()`.
  - Bridge local BLE / XiaomiHub virtual button events (`(6, 1)`) to MIoT Spec switch events (`click` / `double-click` / `long-press`) and add `"long"` alias handling in `event.py`.
  - Bridge `es4b` / `es5b` `0x5413` (`(4, 12)`) virtual occupancy readings to `customized-property-2` and add `0x5C01` (temperature), `0x5C02` (humidity), and `0x561C` (device reset) MiBeacon decoders.
  - Recover initially-offline `blt.*` / `proxy.*` devices immediately on live `cloud_mqtt`, `central_mips`, and `xiaomihub/link` traffic.
  - Prevent Xiaomi Cloud stale `isOnline=false` false-offlines on quiet event/presence `blt.*` devices (`linp.sensor_ht.ks1bp`, `linp.sensor_occupy.*`, `rhj.sensor_occupy.l730a`, `lumi.motion.bmgl01`, etc.) while preserving dead-battery offline detection on periodic thermometers, contact, flood, smoke, and nightlight sensors.
  - Clean parenthetical Chinese MIoT label notes before trailing comma stripping in `spec_i18n.py` (fixing unclosed `(` on `linp-es2` `有人无人(...)` labels), and add `distance` sensor class/unit mappings with `"m"` fallback for unitless `body-distance` (`linp-hb01` `prop 3.3`).

## [0.6.19] - 2026-12-21

### Fixed

- **Cloud HTTP Transport Safe Teardown on Re-login** (`custom_components/unihome/core/cloud.py`, `unihome/transports/cloud/http_transport.py`, `tests/rev5/test_r15_cloud_certs.py`): Added explicit `open()` and `close()` methods on `LiveCloudApi` (safe no-op when `api is None`) and guarded `CloudHttpTransport.stop()` with `callable` + `try...finally` so re-login / session teardown no longer raises `AttributeError` and always resets health state to `"idle"`.
- **Central MIPS Multi-Hub Per-Endpoint Cert Pinning & SSL Diagnostics** (`unihome/account_providers.py`, `unihome/transports/central_mips/mqtt.py`, `unihome/transports/central_mips/transport.py`, `tests/central/test_leaf_pinning.py`): Added `PinningCertProvider.get_certs_for_hub(host, port)` with per-hub pin lookup (preventing a single-hub leaf cert from hijacking other hubs while preserving fail-closed `CertPinMismatchError`) and surfaced `host:port` + concise `ssl.SSLError` / `SSLCertVerificationError` reasons in connection failure logs.
- **Gateway Root Startup Diagnostics & Authoritative Offline Flag** (`unihome/transports/gateway_root/mqtt_bridge.py`, `tests/gwroot/test_rtt_and_partial.py`): Logged target `host:port` and exception type on `GatewayRootTransport.start()` failures and added `is_device_offline_authoritative()` aligned with broker connection state.
- **miIO LAN ARP-Expiry False-Offline Cross-Path Verification & Self-Healing Wake** (`unihome/core/hub.py`, `unihome/transports/cloud/api.py`, `unihome/transports/cloud/http_transport.py`, `unihome/transports/miio_lan/transport.py`, `tests/core/test_sleepy_and_multi_source_availability.py`): Added strict no-cache live cloud probing (`CloudApi.prop_get(..., allow_cache_fallback=False)` / `CloudHttpTransport.probe_device_live()`), on-demand LAN wake re-probing (`MiioLanTransport.probe_device_now()`), and a `Hub._set_avail()` cross-path verification gate so unilateral `miio_lan` local ARP/UDP drops on Wi-Fi devices with connected `cloud_http`/`central_mips` paths verify liveness and wake sleeping radios before emitting offline.

## [0.6.18] - 2026-12-20

### Added

- **XiaomiHub Link Frame-Auth Negotiation (`LINK-01`)** (`unihome/transports/xiaomihub/link/client.py`, `tests/link/test_client.py`):
  - Added `FEATURE_FRAME_AUTH`, `MAC_DIR_C2S`, `MAC_DIR_S2C`, `derive_session_mac_keys`, `wrap_auth_frame`, and `unwrap_auth_frame` matching XiaomiHub `lib/unihome_link.py` wire format (`len_uvarint + dir(1B) + seq(8B BE) + inner + hmac_sha256(32B)`).
  - Extended `server_proof` / `client_proof` with optional `features: int = 0` (exact legacy HMAC when `0`; big-endian uint32 feature suffix when non-zero) and updated `LinkClient` to advertise `FEATURE_FRAME_AUTH` when keyed, enforce feature-bound proofs and `READY` flag matching (rejecting downgrades and tampered MACs), and wrap/unwrap post-READY frames with monotonically increasing per-direction sequences starting at 1 while remaining seamlessly compatible with legacy 5-element / zero-feature servers.

### Fixed

- **ESPHome External YAML Directory, Removable YAML Nodes & Bridge Cleanup** (`custom_components/unihome/bridges/esphome.py`, `custom_components/unihome/ecosystems/payload.py`, `custom_components/unihome/ws/ecosystems.py`, `unihome/platforms/esphome/manager.py`, `tests/ha/test_audit_S5b.py`, `tests/ha/test_bridges_homekit_google_v2.py`): Allowed saved external `yaml_dir`, marked YAML-only nodes removable with `ignored_nodes` persistence, and added `EspHomeHaBridge.cleanup_removed_node()` and panel push updates.
- **SIG Mesh Light HSL Lightness Extremes (`UH-01`)** (`unihome/ble/mesh.py`, `tests/ble/test_mesh.py`): Passed raw `li` directly to `hsl16_to_rgb24(hue, sat, li)` so lightness `0` decodes to black (`0x000000`) and `65535` decodes to white (`0xFFFFFF`).
- **miIO LAN ARP-Expiry False-Offline Prevention** (`unihome/transports/miio_lan/transport.py`, `tests/miio/test_lan_discovery_and_perf.py`): Added rate-limited directed `/24` broadcast `MDID` wake probes for previously seen private-IPv4 devices on late `_keepalive()` attempts and first `_request()` timeouts, restored offline devices immediately on any valid 32-byte reply in `_on_datagram()`, and added a 5 s grace window after `rediscover_stale()` so plain `HELLO` replies do not increment `plain_hellos` on wildcard-push devices.

## [0.6.17] - 2026-12-20

### Added

- **Mi Home Deleted-Device Sync & Authoritative Cloud Reconciliation** (`custom_components/unihome/core/cloud.py`, `runtime.py`, `tests/ha/test_cloud_room_sync.py`):
  - Detected `removed_dids` during incremental cloud refreshes (with empty-response protection so a transient empty list when `old_dids >= 2` never wipes devices) and pruned stale `room_overrides` entries.
  - Recorded pending `removed_dids` via `consume_removed_dids()` on same-user `_finalize_login()` and `async_renew()`.
  - Added `_is_xiaomi_cloud_did()`, `_authoritative_cloud_dids()`, `async_sync_cloud_removed_devices()`, and `async_reconcile_cloud_deleted_devices()` to prune Xiaomi Cloud DIDs (numeric, `blt.`, `ir.`) missing from the cloud snapshot from HA entities, `device_registry`, router, and `hub._devices` while keeping virtual (`group.*`, `router_wan_*`), non-Xiaomi (`esphome:*`, `aqara:*`, etc.), and newly paired devices untouched.
  - Maintained `_cloud_deleted_dids` in `async_add_device()` so local hub caches cannot re-add deleted Mi Home devices until they reappear in the Xiaomi Cloud snapshot; wired into `async_add_all()`, `_run_cloud_room_sync()`, `async_discover_and_join_ble_mesh()`, and `async_cloud_resumed()`.

### Changed

- **Optional AI Catalog Character Budget Upper Bound (`#129`)** (`custom_components/unihome/const.py`, `docs/INSTALL.md`, `tests/ha/test_yaml_advanced_options.py`): Raised the optional `unihome.ai.catalog_max_chars` YAML upper bound from `500,000` to `1,000,000` (default remains `24,000`).
- **OpenAI Realtime WebSocket TTS (`#122` follow-up, `6e294868`)** (`unihome/ai/speech.py`, `unihome/ai/presets.py`, `tests/ai1/test_client.py`, `tests/rev5/test_r38_ai_multiprotocol_and_speech.py`): Implemented Realtime WebSocket TTS (`wss://.../realtime` streaming 24 kHz PCM16 wrapped as WAV) for `gpt-realtime*` models, updated the OpenAI preset `default_tts_model` from `gpt-4o-mini-tts` to `gpt-realtime-2.1-mini` with Realtime-supported voices, and kept `POST /v1/audio/speech` for non-realtime models.

### Fixed

- **Switch Flex-Mode Blind-Write & Double-Write Guard (`6e294868`)** (`custom_components/unihome/runtime.py`, `tests/ha/test_platforms_r2.py`): Read the live property via `hub.get_props` before writing when cache is cold (skipping writes on read error or when already set), deduplicated concurrent calls per device via `_flex_inflight`, prevented per-device flex writes during bulk startup via `_bulk_adding`, and lowered write concurrency from `4` to `2`.
- **Cross-Path Fresh-Online Probe Guard (`6e294868`)** (`unihome/stack.py`, `unihome/transports/esphome_mesh/transport.py`, `tests/ble/test_esphome_mesh_health.py`): Added `set_fresh_online_checker()` and wired `Stack._is_device_fresh_online_elsewhere()` (45s window across connected `CENTRAL_MIPS`, `XIAOMIHUB`, `GATEWAY_ROOT`, and `MIIO_LAN` transports) to suppress redundant active BLE Mesh probes.

## [0.6.16] - 2026-12-20

### Added

- **EN/ZH SVG Architecture Diagrams (`8021a6c7`)**: Added `docs/architecture.svg` and `docs/architecture_zh.svg` and embedded them in `README.md` and `docs/ARCHITECTURE.md`.
- **Native Smart Kettle `water_heater` Driver (`#125`, `ed2878d6`)**: Added `UniHomeKettleWaterHeater` for MIoT `kettle` services (e.g. `yunmi.kettle.v19`) without claiming generic sensor/number/switch/select/button properties, sending atomic keep-warm/boil `set_properties` batches (capped at 8h / 480 min) and backing `turn_off` with `stop-work` (`tests/ha/test_kettle_water_heater.py`).
- **Light Mode Translations & Color Temp Subtitle (`#126`, `8d741146`)**: Localized light `mode` effect labels via `spec_i18n` (`role_value_labels`) with built-in `zh-Hans`/`zh-Hant` fallbacks (raw English descriptions remain accepted in `async_turn_on(effect=...)`), and added color temperature (`K`) next to brightness on light card subtitles.
- **Optional `unihome:` YAML Overrides & Opt-in Feature Flags (`#127`, `8d741146`)**: Added allowlisted top-level `unihome:` YAML `CONFIG_SCHEMA` overlaid at runtime without persisting to `.storage`, supporting configurable AI catalog budgets (`catalog_max_devices`, `catalog_max_chars`, `catalog_max_chars_per_device`, `catalog_max_props_per_device`, `catalog_sensors_first`) and opt-in `features` flags (`primary_labels`, `fridge_card`, `ai_direct_label`, `feature_settings_as_config`, all default `false`; `ai_direct` never bypasses the hard lock-unlock prohibition). Documented in `docs/INSTALL.md`.

### Fixed

- **Panel `water_heater` Primary Classification (`#128`, `8d741146`)**: Kept devices whose primary entity is `water_heater` (e.g. `yunmi.kettle.v19`) classified as `water_heater` instead of falling into `other` via the appliance regex.

- **1440-Minute Duration Properties (`#123`, `ed2878d6`)**: Treated `minutes` properties with `max == 1440` (such as `keep-warm-time`) as durations (`number` entities) instead of `time` entities, and returned `None` from `parse_time()` for `< 0` or `>= 1440` instead of wrapping to `00:00`.
- **Skip HA-Owned LAN Midea Devices (`#124`, `ed2878d6`)**: Skipped discovered Midea LAN devices already owned by active (non-disabled) `midea_ac_lan` / `midea_ac` Home Assistant entries and pruned matching entries from stored `midea.devices` options (including single-device lists).
- **AI Provider Presets & OpenAI Newer-Model Parameters (`#122`, `ed2878d6`)**: Updated Anthropic preset `default_model` to `claude-sonnet-5-5` and OpenAI preset to `gpt-6-luna` / `gpt-4o-mini-tts`; switched `o1`/`o3`/`o4`/`gpt-5`/`gpt-6` chat requests to `max_completion_tokens` and omitted `temperature` unless explicitly `1.0`.
- **Synology VMM x86_64 `SIGILL` Crash on Python 3.14 (`#121`, `ed2878d6`)**: Replaced all 10 `hashlib.blake2b` calls across `custom_components/unihome/` and `unihome/` (including `core/cloud.py:_snapshot_sig`) with OpenSSL-backed `hashlib.sha256` to avoid HACL* `_blake2` SIMD `Illegal instruction` crashes on virtualized x86_64 CPUs.

- **Audit Fixes `UH-01..07`, Optimizer Guide Navigation & Mi Home Room Sync (`51099610`)**:
  - `UH-01..03` (`unihome/transports/xiaomihub/link/transport.py`, `tests/link/test_audit_uh01_03.py`): Cleared stale cache on snapshot updates, served virtual properties from cache, and prevented confirmed write timeouts from falling back to MQTT.
  - `UH-04..07` (`unihome/platforms/esphome/native_client.py`, `unihome/transports/esphome_mesh/{health,pool,transport}.py`, `tests/ble/test_esphome_mesh_health.py`): Advanced backoff on offline non-failure probes and marked metadata dirty when ingesting metadata updates.
  - **System Optimizer Guide Navigation** (`custom_components/unihome/ecosystems/system_optimizer.py`, `frontend/migration-view.js`, `frontend/root-view.js`, `tests/ha/test_system_optimizer.py`): Aligned takeover-plan navigation targets with their guides and subtabs.
  - **Mi Home Room Sync** (`custom_components/unihome/core/cloud.py`, `runtime.py`, `tests/ha/test_cloud_room_sync.py`): Reported updated rooms during incremental refresh and synced cloud rooms to matching or empty HA areas while preserving manual HA area overrides unless forced.
- **Round 2 Security & Protocol Audit Fixes — XiaomiHub `UHX-01..06` (`tests/link/test_audit_uhx01_06.py`)**:
  - `UHX-01` (`unihome/transports/xiaomihub/link/{client,transport}.py`): Skipped non-loopback link endpoints without a shared key, rejected non-loopback `LinkClient.connect()` without a key, and required server proof verification on non-loopback links even if `auth_required=False`.
  - `UHX-02` (`unihome/transports/xiaomihub/discovery.py`, `transport.py`): Marked `/api/ha-bridge` HTTP-learned candidates untrusted (`trusted=False`, `from_http=True`), rejected TLS downgrades, and avoided sending credentials to HTTP-learned brokers or bypassing probe evidence.
  - `UHX-03` (`unihome/transports/xiaomihub/transport.py`): Reconnected on any `/api/ha-bridge` route change and ignored TLS downgrades during HTTP refresh.
  - `UHX-04` (`unihome/transports/xiaomihub/config.py`): Validated finite/positive timing fields (including `discovery_settle_s`), enforced `http_refresh_s >= 1.0`, and rejected non-finite/negative/bool `confirm_timeout_s`.
  - `UHX-05` (`unihome/transports/xiaomihub/protocol.py`, `transport.py`): Added `ERR_BUSY = -4006` and capped concurrent confirmed writes per property key at `_MAX_INFLIGHT_PER_KEY = 8`, returning busy instead of timing out.
  - `UHX-06` (`unihome/transports/xiaomihub/protocol.py`, `transport.py`): Rejected oversized state documents (`MAX_STATE_KEYS = 256`, `MAX_STATE_PROPS = 128`) and enforced per-node (`_MAX_PROPS_PER_NODE = 256`) and global (`_MAX_PROPS_GLOBAL = 16384`) LRU caps on cached state properties.
- **Round 2 Security & Protocol Audit Fixes — BLE / ESPHome `UHB-01..05` (`tests/ble/test_audit_uhb01_04.py`, `tests/platforms/test_esphome_config_manager.py`)**:
  - `UHB-01` (`unihome/ble/bthome.py`): Rejected BTHome v2 frames with reserved device-info bit 1 set and used the advertising MAC instead of an embedded MAC.
  - `UHB-02` (`unihome/ble/adapter.py`): Deduplicated plaintext trigger-based BTHome frames without packet IDs with a bounded fingerprint ring (`_MAX_BTHOME_PLAIN_FPS = 32`).
  - `UHB-03` (`unihome/ble/mesh.py`, `unihome/transports/esphome_mesh/pool.py`): Cached and re-emitted completed RX block ACKs and requeued pending segment ACKs on TX failure.
  - `UHB-04` (`unihome/transports/esphome_mesh/api.py`): Raised `ValueError` on invalid field numbers, unsupported wire types, or truncated fields in `pb_iter_views()`, and avoided resolving/overwriting GATT connection-free state from truncated responses.
  - `UHB-05` (`unihome/platforms/esphome/config_manager.py`): Enforced restrictive file permissions (`0o600`, preserving stricter modes such as `0o400`) via exclusive `O_NOFOLLOW` temp file creation, `fchmod`, and `fsync` before atomic `os.replace()`.

## [0.6.15] - 2026-12-20

### Fixed

- **Sleepy Wi-Fi & Multi-Source False-Offline Prevention (`7b0d232`)**: Added `is_sleepy_device_info()` / `is_sleepy_wifi_device_info()` classification in `unihome/core/device_classify.py`; excluded sleepy devices from `miio_lan` candidates and suppressed `AvailEvent(False)` broadcasts on never-seen LAN devices (`last_seen == 0.0`); added `datasource=2` cloud cache fallback for sleepy devices on `DEVICE_OFFLINE_CODES` / `DeviceOffline` and stopped `CloudHttpTransport.get_props()` from marking sleepy devices offline; added offline authoritativeness checks in `CentralMipsTransport` and `CloudMqttTransport` (tracking explicit vs disconnect offline and live traffic); and ignored non-authoritative/disconnected offline votes in `Hub._set_avail()` when another source reports online.
- **Dual-Mode Wi-Fi/BLE Lamps & `EspHomeMeshTransport` Unreachable Pollution**: Added `is_device_offline_authoritative()` to `EspHomeMeshTransport` (authoritative only with an active proxy/TX path, `can_reach(did)`, and confirmed unreachable/reset state); filtered `d.pri_address > 0` in `_device_infos()`, `_on_gatt_disconnected()`, and `stop()`; stopped `_ingest_key_provider()` from registering `pri_address == 0` / no-`dev_key` devices solely by MAC; checked `pid in ("0", "8")` with `ip` before `:0000C8xx` URN matching in `infer_device_protocol()` and expanded `WIFI_OVERRIDE_MODELS` with `jdjz.light.grf2` and `xiaomi.light.lamp34`; and added `is_device_offline_authoritative()` to `XiaomiHubTransport`, `LinkedXiaomiHubTransport`, and `MiioLanTransport`.
- **Video Clip Archive `authSig` IP-Ban Prevention**: Aligned `UniHomeVideoClipView` (`custom_components/unihome/video/archive.py`) with Home Assistant Core's `CameraView`/`ImageView` pattern (`requires_auth = False` with explicit `KEY_AUTHENTICATED` check returning `403 Forbidden` for expired/missing `?authSig=` without an `Authorization` header while preserving `401 Unauthorized` for invalid Bearer headers so expired browser thumbnails/reloads never trigger HA `ip_ban`); and added JWT `exp` freshness helpers (`clipAuthSigExpMs`, `isClipUrlFresh`, `areClipUrlsFresh`) across `frontend/view-utils.js`, `device-view.js`, and `ecosystems-view.js` to silently refresh stale/expired clip links instead of rendering expired URLs into `<img>`/`<video>` elements.

## [0.6.14] - 2026-12-19

### Added & Fixed

- **Offline Detection & Cloud-Only BLE Initial Read**: Removed the forced `blt.*` online exemption in `custom_components/unihome/runtime.py` so dead-battery BLE sensors properly show `unavailable`; generalized `Hub._set_avail()` `is_device_confirmed_online(did)` checks across all registered origins and added live-traffic confirmation (`PROPS`/`EVENT`/`AVAIL`/read/write `code == 0`) to `LinkedXiaomiHubTransport` so stale `devInfo.db` snapshots cannot override `cloud_http`/`central_mips` offline states; stopped `central_mips` seed from fabricating `online=True`; added `DEVICE_OFFLINE_CODES` availability sync and a 15-minute periodic `list_devices()` refresh to `CloudHttpTransport`; and allowed cloud-only `blt.*` thermometers to fall through `cloud_mqtt` wide-push into `sleepy_pollable` 600 s cloud cache reads on fresh installs (without waking battery devices).
- **Vacuum Cloud Map Snapshots (`#3101`)**: Added `CloudApi.get_interim_file_url` (`/v2/home/get_interim_file_url_pro`), `custom_components/unihome/core/vacuum_map.py` (strict FDS HTTPS URL/expiry validation, cookie-free bounded download, zlib/base64 JSON decode, 401/403 re-sign once, backoff & `Retry-After` handling), and `UniHomeVacuum` `interim_file` snapshot polling (active only during `cleaning`/`returning`; `map_data` added to `_unrecorded_attributes`).
- **Customizes Schema Expansion & Upstream Sync (`#119`)**: Added native support in `unihome/core/customizes/apply.py` and HA platforms for `swing_property` (`Platform.CLIMATE`), `without_mode_off` (`Platform.HUMIDIFIER`), `vacuum_map_*` (`Platform.VACUUM`), and `action_params` (`Platform.BUTTON`, supporting scalars, lists, explicit `""`, and Jinja templates). Added `zhimi.humidifier.ca6` (with `without_mode_off: true`), `xiaomi.vacuum.ov42gl` (`button_actions` & `last_clean_time` timestamp), and `zhimi.heater.nb1` (`swing_property: "heater.mode"`) to `miot_customizes.json`, and bumped `third_party/UPSTREAMS.json` `miot.synced_sha` to `b7cdd69`.
- **Hardcoding Cleanup & Hygiene Guards**: Consolidated cross-module model/prefix classification into pure-stdlib `unihome/core/device_classify.py`, derived `_BRAND_TRANSPORT_PREFIXES` directly from `DRIVER_REGISTRY`, deduplicated 16 core and HA integration modules (retaining private compatibility aliases), and added `tests/core/test_hardcoding_hygiene.py`.

### Fixed

- **Cloud & BLE Availability / Lifecycle Stability**: Fixed `CloudHttpTransport.stop()` leaking `_refresh_task` when cancelled mid-stop; published `DevicesEvent` with `origin=self` from `list_devices()`, marked missing DIDs offline, and ignored `None` `device_list` results; restored `blt.*` availability when `BleAdapter` decodes live advertisements; published offline `AvailEvent` on `CloudMqttTransport` disconnect and `stop()`; restricted OAuth `AuthError` mapping to real auth/grant rejections so transient `CloudError`s remain retryable; and fixed `TransportRouter.start()` to clear `_stopped` and re-subscribe after `stop()`.
- **Runtime Setup, Reload & Event-Loop Hygiene**: Re-raised `asyncio.CancelledError` / non-`Exception` errors in `_async_ensure_seeds()`; serialized `async_unload_entry` with `_reload_lock` and guarded `_apply_live_options` against stopped/replaced runtimes; stopped/closed partially built stacks on setup failure before `UniHomeRuntime` construction; pre-imported `homeassistant.components.assist_pipeline` during setup via `async_import_module`; subscribed `runtime.start()` to `hub.on_spec` to add entities after delayed spec resolution; avoided marking sleepy devices `_refreshed` when skipped due to unavailable cloud HTTP; and pruned `_last_write_seq`/`_last_device_ts` in `Hub.forget_device()`.
- **Video Supervisor & Archive Cancellation Safety**: Held `_start_lock` across the entire `Go2RtcSupervisor.ensure_started()` check/start path and acquired stream refs before `ensure_started()` in `async_get_snapshot()`; removed synchronous `shutil.rmtree` fallback on the event loop in `VideoClipArchive` clip cleanup, propagated `asyncio.CancelledError` in `_async_bg_sync`, and offloaded `resolve_archive_dir()` in `_async_initial_sync`.
- **Packaging, Addon Version & Lint**: Removed top-level `unihome` imports from `ecosystems/aqara.py` so source copies without `_lib` import `config_flow` cleanly; aligned `addon/config.yaml` version to `0.6.14`; and fixed lint issues in `tests/core/test_vacuum_map.py` and `tests/link/test_transport.py`.
- **Thermometer Battery UI & BLE→MIoT Sensor Property Bridging**: Kept `batEnt` visible in the thermometer entity grid below the chart and rendered a clickable `more_info` battery pill (with `–` fallback when offline/unavailable) in `device-view.js`; added missing `ATTR_KEYS` aliases (`battery_level`, `co_two`, `no_motion_duration`, `no-one-duration`, `has-someone-duration`) in `unihome/ble/catalog.py`; and expanded `Hub`'s BLE-virtual→MIoT spec bridging (`battery` fallback + `soil_moisture`, `conductivity`, `formaldehyde`, `co2`, `pressure`, `pm25`, `pm10`, `voltage`, `battery_low`, `gas`, `consumable`, `occupancy_distance_m`).
- **Offline Confirmation TTL & `DevicesEvent` Origin Consistency**: Passed `origin=self` on `DEVICES` events in `miio_lan/transport.py` and `xiaomihub/transport.py` (preventing un-clearable bare-source `online=True` entries in `Hub._set_avail`), added 30-minute TTL live-traffic confirmation (`is_device_confirmed_online()`) to `BleAdapter`, `LinkedXiaomiHubTransport`, and `CentralMipsTransport` (re-evaluating expired TTLs on repeated offline reports in `Hub._set_avail`), stopped cached `get_props` reads (`cloud_http`, `xiaomihub`, `central_mips`) from restoring offline devices back online, preserved MIoT `code=1` (async accepted) in `CloudApi.prop_set()`, revoked hub online confirmations immediately on `set_props` timeout/offline codes, and marked devices offline immediately in `Hub.set_props()` on `DeviceOffline` or 2 consecutive `TransportError` write failures.

## [0.6.13] - 2026-12-19

### Added & Fixed

- **Panel & Video UI (`c5bd1d2`)**: Honored HA entity registry disabled state across 5 device-view/backend sites, added a direct G2H IR LED toggle (`g2h_ir_toggle`) without requiring disabled-entity folds, and fixed dual-axis temperature/humidity chart units, summary metrics, and single-point rendering.
- **SmartCoreIoHub, MQTT & Video Audit Fixes (`1b64a8e`, `smarthome-core@8acc0ca`)**: Isolated the reliable `io_hub` event queue from ESPHome control eviction, merged coalesced `OmniSwitchboard` parameters safely, hardened MQTT `ping_limit` wakeups and `DISCONNECT` flushing, fixed `OmniBridge` stop/rebind lifecycle and `pinned_mtls` TLS 1.3 cert-refusal attribution, fixed `CloudMqttTransport.watch` race, and isolated `g2h.py` suppress blocks.
- **Round 5 P3, Codex Recheck & Round 7 Fixes (`bf84864`, `ba8d986`, `smarthome-core@052c122ec460`)**: Fixed `PropDiffCache` stats, cloud MQTT root error handling, BLE discovery UUIDs, `tls-psk` zeroize/Lucky13/unconditional `dummy.finalize()`/strict-ECDHE & clippy `.get()`, HAP config bump timing, overlapping write cache ordering (`SUPERSEDED_WRITE_ORIGIN` + `_last_device_ts`/`write_seq`), cloud MQTT intent-versioned watch/unwatch & reconnect refusal catch-up, IR learning retry persistence (`_rev`/`_persisted_rev`), Mesh metadata semantic validation, `OmniBridge` empty-`did` fast-path resolution, `LightGroupManager` `st is None` backoff & direct `filter_supported_color_modes`, `runtime.py` VRF precheck/poll `_heavy_read_at` stamping, `video/archive.py` directory switch/evicted incomplete/late backfill + bounded/empty segment guards + `_io_lock` + `_ClipDeletedError` + cancel-safe cleanup, `esphome_mesh` bare `TimeoutError` message, `sig_lightness_to_miot` `pct_scale` floor (`max(1, ...)`), `ws/*` `scrub` redaction, HomeConnect TLS-PSK fallback narrowing, stripped local paths from native `.so` (`--remap-path-prefix` order), normalized `.json.gz` gzip OS header byte (`0xFF`), removed remaining pre-2026.9 CC shims, fixed `_native_close_exc("io_hub closed")`, defaulted the temperature/humidity chart to dual-axis (`both`) when both sensors exist, and aligned `tests/rev5/` + stubs with top-level HA imports.
- **Video Archive Candidate Discovery & HomeConnect TLS-PSK Fallback (`e7cf6f3`)**: Fixed `is_xiaomi_archive_candidate()` to inspect `SpecService.name` and `SpecService.urn.raw` (including `p2p-stream`) instead of the nonexistent `.type` attribute, allowed Xiaomi cloud-backed `blt.` DIDs (e.g., BLE+Wi-Fi video smart locks like `loock.lock.fcl201`) when backed by `cloud_http`/`cloud_mqtt`, added Debug logging to `VideoClipArchive.async_sync()`, and fell back to `aiohttp` on HomeConnect TLS-PSK handshake EOF under Python 3.13 / OpenSSL 3 while keeping fast-fail on PSK auth errors.

## [0.6.12] - 2026-12-19

### Fixed

- **VRF Pilot Polling, Scheduler & Cancellation (`55cc766`, `a0ef851`)**: Added per-property backoff (`-4004` `300s..3600s`, exponential for other errors), generation-tracked `forget(did)` cancellation, and per-key monotonic write-confirm merge in `VrfPilotTracker`; independent monotonic deadlines (`full_due`/`occ_due`/`vrf_due`) and `poll_only_if_no_local` filtering in `runtime.py`; isolated per-device VRF read child tasks with 15 s timeout preserving outer unload cancellation; and `ReadScheduler.forget()` queue purging + generation checks in `core/supervisor.py`.
- **Cloud MQTT SUBACK Restore & Unwatch Cleanup (`55cc766`)**: Populated `MqttClient.last_restore_results` across reconnects/failed restores, tracked `_confirmed_topics`, `_refused_retry_at` (`60s`), and bounded `_unwatched_dids` (`4096`) in `CloudMqttTransport`, released partial-watch topics cleanly on `unwatch`/`set_excluded`, invalidated `PropDiffCache` / native prop diff state, and blocked in-flight messages for unwatched DIDs without breaking parent→child forwarding.
- **Client-Filled Write ACK Origin & Race/Persistence Hardening (`55cc766`, `a0ef851`)**: Tagged client-filled write ACKs with `CLIENT_FILLED_ORIGIN` across `router.py`, `miio_lan/transport.py`, and `cloud/api.py` so `Hub.set_props` preserves concurrent mid-write pushes (`cur.ts >= t0`); added `expected_version` / `_STALE_SNAPSHOT` guards in `core/cloud.py`; raised ESPHome Mesh metadata cap to 4 MiB with fail-closed corrupt/oversize write protection (`state.py`) and cleared `_heard_dids`/`_heard_prop_dids` on `stop()`; waited for all dispatched light-group branches before clearing `_group_cmd_inflight` (`core/light_groups.py`); verified post-save signature retry in `core/mesh_self_heal.py`; preserved `_account_data_changed` across failed saves in `ecosystems/sgcc_hub.py`; staged `IrCodeStore` mutations with `copy.deepcopy` until `async_save` succeeds (`remote.py`); and scoped video archive `_seen`/`_deleted_fids` by `(sanitize_did(did), fid)` with on-disk presence checks, pending follow-up syncs, and pruned `_last_clip_by_did` refresh (`video/archive.py`).
- **3-Tuple Device Registry & Test Hygiene**: Added `xm_qr_start` 3-tuple `identifiers`/`connections` regression test (`tests/video/test_video_audit_regressions.py`), wrapped the 6 remaining CLI-only unpack sites in `unihome/cli/migrate_match.py` and `unihome/cli/migrate_model.py` with `str_pairs` (with regression test), and warmed up the lazy `SmartCoreIoHub` Tokio runtime once before `cancel_sweep` in `tests/events1/test_cloud_lifecycle.py` to avoid one-time cold-start FD baseline deltas.
- **Temperature/Humidity Chart Polish & Lock Hero Guard (`device-view.js`)**: Added `.ht-svg [hidden]{display:none !important}` and cleared `dot1`/`dot2` visibility when scrub series values are `null` (fixing the stray top-left `(0, 0)` blue dot and persistent crosshair on `pointerleave`), rendered a single centered X-axis tick with a dashed guide line and single-point caption when only one history sample exists, and excluded `isLockDev` devices without a bound camera from rendering a thermometer hero/chart card when unused MiBeacon temperature/humidity entities are present. Also updated `tests/xb/test_filters.py` `AsyncMock` SUBACK stubs to `return_value=None`.

## [0.6.11] - 2026-12-19

### Added & Changed

- **SmartCoreIoHub Native Transport Offload (Part I.2)**: Routed `cloud_mqtt`, `central_mips` (plain and leaf-pinned mTLS, keeping CA-chain verification on OpenSSL), `zhonghong` UDP/TCP (with Rust-side idle poll deduplication), and `homeconnect` LAN WebSocket (plain and TLS-PSK with ECDHE-PSK and bounded aiohttp fallback) through the lazy Rust `SmartCoreIoHub` (`smarthome-core@d706d0b7654e`), with zero new external crates and per-transport escape hatches via `UNIHOME_DISABLE_IO_HUB_TRANSPORTS`.
- **SmartCoreIoHub BLE/RTT/Stagger & Bridge-Only Filtering**: Wired Rust-hosted ESPHome/HCI-tap BLE fan-in, RTT/stagger optimizations, optional `bridge_only` entity filtering (`Switchboard`), and System Optimizer live transport counters (`mqtt_conns`, `tcp_conns`, `udp_conns`, `ws_conns`) into the panel (`frontend/migration-view.js`, `frontend/root-view.js`).

### Fixed

- **Cloud-Only `blt.*` Sensor Periodic Polling (#120)**: Extended `_sleepy_wifi_cloud_pollable()` so `blt.*` devices whose sole source is `cloud_http` (`srcs == {"cloud_http"}`), with a loaded spec, no mains actuator service (`_MAINS_ACTUATOR_SERVICES` such as `yeelink.light.nl1`), no `unreadable` hint, and at least one readable property outside `device-information`, participate in the 600s batched sleepy cloud poll in both startup `_initial_refresh` and periodic `async_poll_once`, while keeping local-source `blt.*` devices and active verified `cloud_mqtt` push devices skipped.
- **SmartCoreIoHub MQTT & Event-Loop Hardening**: Added disjoint Rust/Python QoS 2 packet-ID ownership tracking to prevent `DUP=1` retransmission split-brain, preserved `CONNACK` frames coalesced with trailing oversized packets and same-batch early closes, forwarded pre-`CONNACK` non-`CONNACK` packets directly, flushed queued `DISCONNECT` frames on graceful cancel, aligned `central_mips` prop-diff topic prefixes (`appMsg/notify/iot/`), preserved terminal `TapClosed`/`Disconnected` BLE event ordering, normalized bracketed IPv6 hosts across TCP/UDP/WS/MQTT, mapped native `send_mqtt` `RuntimeError` disconnects cleanly to `ConnectionResetError`, and tightened `pinned_mtls` fallback to TLS incompatibilities (with TLS 1.3 pre-`CONNACK` `InvalidData` tagging).
- **Codex Stability & UI Audit Fixes**: Fixed removed-device command purge, Hub control timeout state revert and mismatch confirmation loop, monotonic state timestamps, bounded command queue backpressure, rerouted stagger transport updates, atomic video cleanup / lazy clip listing, and light-group UI navigation.
- **Sleepy `blt.*` Fallback & `esphome_mesh` Push-Only Reconciliation**: Added `is_push_only_read` / `has_push` / `has_verified_push` tracking on `xiaomihub` transports with `_sleepy_blt_effective_srcs` filtering in `runtime.py`, and added passive/conflicted `is_push_only_read` plus 300s per-key expiry reconciliation (`_heard_prop_key_ts`) on `EspHomeMeshTransport` so Linptech occupancy (`(2, 1)`) is not silenced by unrelated `3:24`/`2:4` broadcasts.
- **3-Tuple Device Identifier Unpack (`iter_pairs`)**: Updated 9 device registry `identifiers`/`connections` iteration sites (including camera/P2P scan) to safely handle 3-tuples such as HA's HomeKit bridge entry.
- **Event Enum Labels (`loock.lock.t1pro` & MIoT Events)**: Enriched `event_attributes` with `list_description` enum labels from the device spec (`arg_1_label` / `operation_method` / `method`).
- **Pilot `090615.aircondition.ktp` VRF Per-Property Local Polling & Write Confirm**: Added `custom_components/unihome/core/vrf_poll.py` and `runtime.py` pilot support for `proxy.*` `090615.aircondition.ktp` subdevices (11s core group keeping `(2, 1)` power and `(2, 2)` mode together, slow-group retention for remaining readable properties including `(2, 3)` fault and `(4, 2)` roomtemp with same-cycle merge, per-parent stagger and single-inflight ordering, exponential backoff, direct local reads without `cloud_http` fallback, changed-only HA notifications, and 3s/8s read-only post-write confirmation with cleanup on match/new write/unload), plus bounded `has_pushed_key` tracking in `MiioLanTransport`.
- **Cloud MQTT `state/#` Skip for `proxy.` / `blt.`**: Omitted `device/{did}/state/#` subscriptions for `proxy.` and `blt.` DIDs, tracked `>= 0x80` SUBACK refusals in bounded memory without marking partially refused devices watched, and exposed read-only `cloud_mqtt` / `vrf_pilot_poll` counters in diagnostics.
- **OmniBridge Fast-Path & Video Archive Summary Fixes**: Validated `Hub.set_props` results with `PropKey` + `is_write_ok` in `_try_hub_fast_path`, fixed `_readback_prop_bg` to call `Hub.get_props([PropKey(...)])` with `DEBUG` logging, hardened `_resolve_ent_desc` against same-length in-place replacement/rename/reload/removal, and pushed `did_filter` down into `_scan_clips_sync` inside `_storage_probe_sync`.
- **CI Stability**: Added `UNIHOME_DISABLE_IO_HUB=1` in `test_homeconnect_lan.py`, broadened transient disconnect handling in `test_mqtt_fuzz.py`, and set `timeout-minutes: 30` in `tests.yml` and `release.yml`.

## [0.6.10] - 2026-12-18

### Added

- **Optional Xiaomi Cloud Event Clip Local Archive & Media Source**: Added opt-in local archiving (`enabled: false` by default) for Xiaomi SmartCamera / doorbell / cateye cloud event clips (`custom_components/unihome/video/archive.py`, `video/xiaomi.py`, `video/manager.py`, `video/go2rtc.py`, `const.py`, `runtime.py`). Fetches `/common/app/get/eventlist` and `/common/app/m3u8`, decrypts AES-128-CBC HLS segments (ephemeral key + PKCS7 unpad), remuxes losslessly via `ffmpeg -c copy -movflags +faststart`, and stores `<did>/<YYYYMMDD_HHMMSS>_<fileId>.mp4` with optional paired `.jpg` thumbnails and `.json` metadata. Exposes authenticated HTTP `Range` playback (`/api/unihome/video/clip/...` via signed URLs, without exposing cloud tokens), a lazy-loaded HA `2026.9+` `media_source` (`custom_components/unihome/media_source.py`), `last_clip_time` / `last_clip_type` / `last_clip_media_source_id` camera attributes (`camera.py`), and the `unihome_video_clip_saved` event. Includes customizable `storage_dir` (blank defaults to HA `media/unihome_clips`; rejects system, home, config root, `.storage`, and symlink paths), explicit `selection_mode` (`all` / `selected`), per-device retention `device_overrides` (`max_mb`, `max_days`, `max_files`) with multi-pass oldest-first pruning, startup `last_clip_*` hydration and `EntityManager` entity lookup, WS actions (`archive_save`, `archive_device_save`, `archive_sync`, `archive_list`, `archive_delete` with `filter_did`), a 2-tab archive management drawer + per-camera archive cards (`frontend/ecosystems-view.js`), and inline per-camera/cateye/doorbell event clip cards + conditional `Local Archive` controls (`frontend/device-view.js`, `view-utils.js`), with unit and UI contract tests (`tests/video/test_video_archive.py`, `tests/panel/test_panel.py`).

### Fixed

- **Debug Logging Visibility**: Declared `"loggers": ["unihome"]` in `manifest.json` so Home Assistant's UI "Enable debug logging" enables `DEBUG` on the bundled `unihome` core package alongside `custom_components.unihome`, preserved already-verbose debug loggers across setup reloads (`preserve_more_verbose=True`), and added guarded `DEBUG` traces for `hub` (`_on_prop` / `get_props` / `set_props`), `cloud_mqtt`, `esphome_mesh`, and `runtime` property updates.
- **ESPHome Mesh Occupancy Sync & Proxy Conflict Failover**: Added per-key `has_pushed_key(did, siid, piid)` tracking and `has_unconflicted_proxy` detection on `EspHomeMeshTransport` / `EspHomeProxyPool` so unpushed occupancy properties (e.g. `linp.sensor_occupy.*`) are not masked by unrelated illuminance pushes or polled replies, sleepy cache entries older than `60s` expire, and all-conflicted ESPHome proxies fail over to `cloud_http` instead of hanging or freezing stale state. *(Note: standalone `esphome-xiaomi-mesh` and UniHome's built-in `ESPHome Mesh` must not share the same ESP32 BLE proxy simultaneously due to ESPHome's single BLE advertisement subscriber slot.)*
- **Cloud & Haier RTT Latency Spike Dampening**: Added `clamp_rtt_spike` (`unihome/net/engine.py`) and filtered `path_statistics` calls, non-zero responses, `DeviceOffline` errors, and `DEVICE_OFFLINE_CODES` rows out of cloud EWMA RTT updates while clamping isolated spikes (`unihome/transports/cloud/api.py`, `http_transport.py`). Guarded `HaierUssSession.probe_heartbeat` against recording RTT after failed `4D01` probes or idle Wi-Fi PSM wakeup heartbeats and clamped spikes in `HaierLanTransport._on_session_rtt` (`unihome/platforms/haier/uss.py`, `transport.py`), preventing artificial link-health latency inflation.
- **KPI Tile Overflow & Camera Archive Discoverability**: Prevented text overflow on `.tile` KPI cards (`custom_components/unihome/frontend/unihome-panel.js`, `migration-view.js`) by adding flex-shrink bounds (`flex: 1 1 0; min-inline-size: 0`), container-query fluid `clamp(...cqi...)` typography, `white-space: normal; overflow-wrap: break-word` (overriding `.num`'s `nowrap`), symmetric `4 → 2 → 1` `@container` breakpoints (`760px` / `390px`) via `.mig-page .opt-kpis`, and dedicated non-`.num` `.opt-n-sm` sizing for the allocator card (`malloc / darwin`, `pymalloc / jemalloc`). Added one-click camera/archive shortcuts (`openCameraArchive` in `view-utils.js`) from `Settings → General & Panel`, `Settings → AI & Advanced → Common Management Shortcuts` (`root-view.js`), and camera/cateye/doorbell device modals (`device-view.js`), highlighted the active `Local Archive` toggle (`ecosystems-view.js`), and added regression coverage (`tests/panel/test_panel.py`).

## [0.6.9] - 2026-12-18

### Changed

- **Bundled MIoT Catalog Sync (`miot-catalog@996ec56`)**: Updated `unihome/core/customizes/data/miot_models.json.gz` from `15,185` to `15,309` released models (`+124` added, `34` updated) and added missing entries (`lumi.curtain.v1` ZH/EN, `yeelink.light.ceiling22` EN) to `product_names.json.gz` (`1,009` ZH / `538` EN).

### Fixed

- **SIG Mesh `0..100` Percentage-Scale Lightness Compatibility**: Added `0..100` `0x824C`/`0x824D`/`0x824E`/`0x825F`/`0x8260` encoding and decoding for the 4 confirmed `wy0*` OEM models (`lemesh.light.wy0c09`, `lemesh.light.wy0c15`, `lemesh.light.wy0d02`, `trzn.light.wy0a01`) across `unihome/ble/mesh.py`, `unihome/ble/adapter.py`, and `unihome/transports/esphome_mesh/transport.py` (preventing brightness from clamping to `1%` after ~6 s on 16-bit writes), while keeping `light_hsl` (`0x8277`/`0x8278`) and `uint16` `1..65535` bulbs unchanged and using safe `getattr(dev, "model", "")` lookups for duck-typed specs.

## [0.6.8] - 2026-12-18

### Changed

- **Zero-Alloc Rust HCI Tap & Stack `AdFlags` (`smarthome-core@e8d8b65a`)**: Added `RawHciAdv` and `HciTapDecoder::for_each_adv_report` in `mesh-core` to walk `UH` frames and `0x02`/`0x0D` advertising reports in place without per-frame `Vec<u8>` clones; switched `AdFlags.mesh_hashes` in `smartcore-omni` `io_hub` to inline stack `[u64; 4]` storage; coalesced periodic Secure Network Beacons (`0x2B` type `0x01`) while keeping unprovisioned beacons (`0x00`) immediate; expanded the HCI tap read buffer from 4 KiB to 16 KiB.
- **Router BLE Stream Batching & Deduplication**: Updated `_ROUTER_STREAM_LUA` (strict Lua 5.1) with monotonic `clock_gettime`/`gettimeofday` fallback, 80 ms / 1,360-byte write coalescing via `table.concat` (urgent Mesh/PB-ADV/unprovisioned frames still flush immediately), and bounded RSSI-excluding deduplication (`1200 ms` regular, `1000 ms` urgent), cutting live router `:18890` RX traffic by ~65%.
- **On-Demand Router WAN UPnP SOAP Polling**: Skipped the 3 `WANCommonInterfaceConfig` SOAP calls (`GetCommonLinkProperties`, `GetTotalBytesReceived`, `GetTotalBytesSent`) in `RouterWanCoordinator` when both byte-counter sensors exist and are disabled (re-enabling automatically resumes them), and honored `options.router_wan.location` alongside `location_url`.
- **Docs & Optimizer Guidance**: Reordered `README.md` with the English section first for international users, and updated `system_optimizer.py` `voice_pipeline_slim` guidance to reflect HA `2026.12+` `helpers/service.py` `_base_components()` eager loading (and note that `camera/img_util.py` pulls `numpy` via `turbojpeg`).

### Fixed

- **Router `lan_direct` Daemon PID Tracking & Orphan Cleanup**: Fixed a BusyBox `ash` subshell bug in `_build_ensure_direct_sh` where `echo $$ > "$DPIDF"` recorded the parent shell PID instead of the background `lua --tcp` daemon PID (causing `bind: Address in use` and silent fallback to `ssh_tunnel` on restart/upgrade). Now records `$!` from the parent shell and sweeps orphaned `--tcp` listeners verified via `/proc/<pid>/cmdline` during both startup and `_ROUTER_RESTORE_SH`.

## [0.6.7] - 2026-12-18

### Added

- **HomeKit Opt-In Per-Room Sub-Bridges**: Added toggleable per-room HAP sub-bridge mode (`set_room_bridges`, `sync_room_bridges`, `remove_bridge`) and UI controls in `smartcore-view.js` (default OFF so existing single-bridge setups stay intact, with non-destructive primary pause and lossless switch-back).
- **Router BLE `lan_direct` TCP Stream Mode**: Added optional token-authenticated TCP stream transport (`mode="lan_direct"`, default `lan_port=18890`) to `unihome/ble/router_ssh_proxy.py` and WS schemas with automatic fallback to `ssh_tunnel` when unavailable, eliminating persistent host `ssh` child processes.

### Fixed

- **HomeKit Takeover AID/IID Preservation & Live Config Sync (`smarthome-core@bbeae9db`)**:
  - Resolved HA `<platform>.<domain>.<unique_id>` (plus `expose_as_light` `unihome.switch.<uid>` aliases) to `entity_id -> aid` during `async_takeover` (`custom_components/unihome/bridges/hap_storage.py`), pinned `AccessoryInformation (3E)` to `iid=1` when unassigned without clobbering imported `3E_` allocations, and applied `entity_config` (`type: outlet` / custom `name`) in `smartcore-hap`.
  - Synced HomeKit Curator `async_apply_homekit` / `async_rollback_homekit` updates directly into live `SmartCoreHapManager` (`filter` & `entity_config`), stopped `async_create_bridge` from overwriting an active primary bridge, and loaded newer `.storage/unihome.smartcore_hap_state.*.json` before stale `import_state` on restarts.
- **Voice Platform Optimization Guidance**: Updated `system_optimizer.py` `voice_pipeline_slim` guidance to note HA `2026.12+` `bootstrap.py` `DEFAULT_INTEGRATIONS` exclusion.

## [0.6.6] - 2026-12-18

### Fixed

- **Router SSH BLE Proxy Dropbear Compatibility (`855bb2c`)**: Upload the router stream Lua script via `sh -s` stdin on `STREAM_NOT_READY` and push initial tracked MACs over live stdin (`M <csv>\n`), shrinking the SSH `exec` command line from `8,054` to `659` bytes under Dropbear `v2017.75`'s `9000`-byte `MAX_CMD_LEN`; increased the Lua `in_buf` cap to `262144` and added a separator in `ecosystems-view.js`.
- **Single Shared `smartcore-omni-rt` Tokio Thread**: Eagerly bind `SmartCoreOmniManager.switchboard` before `rt.start()` / `stack.start()` when HAP, Matter, or Gemini is enabled so `SmartCoreIoHub` shares its Tokio runtime instead of spawning a duplicate `smartcore-omni-rt` thread (`custom_components/unihome/__init__.py`).
- **`bridge_only` Original `entity_id` & Metadata Preservation**: Resolve existing `entity_registry` `entity_id` (plus `name`, `area_id`, `aliases`, `labels`, and disabled/hidden/category filtering) for `bridge_only` devices before falling back to `unihome_bo_*`, preserving HomeKit/Matter `include_entities` allowlists and `aid` stability (`custom_components/unihome/bridges/omni_bridge.py`).

## [0.6.5] - 2026-12-17

### Added

- **SmartCore Tokio `io-hub`, `bridge_only` Mode & UI Rework**: Added Rust/Python Tokio `io-hub` (`rust/unihome_core/src/io_hub.rs`, `unihome/net/io_hub.py`), `bridge_only` entity offload mode, universal auto-takeover, reorganized settings tabs, and the device dialog race fix (`4b5d93a`).
- **Xiaomi Body Composition Scale S400 (`11.1022`, `#116`)**: Added `unihome/core/scale_s400.py` decoder and wired it into `unihome/core/entities.py` and `unihome/core/hub.py`.
- **Real HA Import Smoke & Packaging Manifest**: Added `tests/ha/test_real_ha_import_smoke.py` (verifying full-module imports and 0 `@final` overrides against Home Assistant `2026.12`), `MANIFEST.in`, and regression tests covering all three audit rounds.

### Fixed & Improved

- **Rust Kernel (`smarthome-core@a3050f35b5e3`)**: Bumped `smarthome-core` dependencies to `a3050f35b5e39bc8053a0b194f1159c482675e47` (Round 3 & Round 4 fixes across `mesh-core`, `mesh-proto`, `media-core`, `protocols-core`, `smartcore-gemini`, `smartcore-omni`, `smartcore-hap`, and `smartcore-matter`) and wired case-insensitive Gemini filtering, BLE discovery-ad policy (`set_allow_discovery_ads`), and `HapBridgeServer` `0o600` state persistence / mDNS `sf` dirty re-advertisement in `rust/unihome_core` and HA bridges.
- **Four-Round Audit Remediation (Round 1–3: 402 Findings; Round 4: 32 Findings) & `jsonwire` `orjson` Fix**:
  - Resolved security, stability, concurrency, protocol, CI/Docker, frontend XSS/scheme hardening (`customizes-view.js`, `energy-view.js`, `ws/common.py`, `ws/ecosystems.py`), bounded backoff retry in `core/light_groups.py`, OAuth `reauth_oauth` step split (`core/reauth.py`, all 13 locales), S400 `options['precision']` (`scale_s400.py` / `entities.py`), Haier primary `:on:` switch & `BOOLEAN` model mapping (`haier/profiles.py`), `siid == 0` snapshot replay guard, `varint` 64-bit overflow check, and `jsonwire` stdlib fallback when `allow_nan` is enabled under `orjson`.
  - Round 1 (`230/231` fixed; only `R1[212]` frontend large-file split remains deferred), Round 2 (`63/63` fixed), Round 3 (`103` fixed, `5` already fixed), and Round 4 (`30` code/UI/Rust/test items + `2` release metadata/deploy steps).
- **Sleepy Wi-Fi Cat-Eye Lock Polling (`#117`)**: Adjusted `cloud_http` polling for sleepy Wi-Fi devices such as `loock.cateye.v01` to `600` seconds in `custom_components/unihome/runtime.py`.
- **Haier Dishwasher Toggle & Translations**: Updated frontend primary toggle selection (`unihome-panel.js`, `device-view.js`) and `unihome/platforms/haier/profiles.py` to prefer the controllable power `switch` over a read-only status `sensor`; updated `strings.json` and translations (including `reauth_confirm.data.code_or_url`).
- **Home Assistant `2026.12` Compatibility**: Aligned `EntityRegistry` `aliases` to `list`, sync `@callback` `ConfigFlow.async_remove()`, `ConversationInput` required fields, `CameraWebRTCProvider` inheritance, and `hass is None` guards in `custom_components/unihome/sensor.py` (`UniHomeSensor` / `UniHomeLinkStat`).

## [0.6.4] - 2026-12-17

### Fixed

- **HA `2026.9–2026.10` Climate & Water Heater Compatibility**:
  - Restored `set_temperature_unit` and `alias_legacy_temperature_props` in [custom_components/unihome/_platform_helpers.py](custom_components/unihome/_platform_helpers.py) and wired them back into [entity.py](custom_components/unihome/entity.py), [climate.py](custom_components/unihome/climate.py), [water_heater.py](custom_components/unihome/water_heater.py), and [bridges/esphome.py](custom_components/unihome/bridges/esphome.py). Because `native_*` temperature APIs on `ClimateEntity` and `WaterHeaterEntity` were introduced in Home Assistant `2026.11`, removing these helpers in `v0.6.2` caused climate and water heater entities to fail registration on HA `2026.9–2026.10` (while staying strictly on `native_*` with zero deprecation warnings on HA `2026.11+`).
  - Restored dual-version (`<2026.11` and `2026.11+`) regression coverage in [tests/rev5/test_r41_hassbian_140_esphome_fixes.py](tests/rev5/test_r41_hassbian_140_esphome_fixes.py).
- **Always Build Offline Universal `unihome.zip` in Release Workflow**:
  - Removed the unconfigured `publish-pypi` job and `--slim-universal` / `PYPI_PUBLISHED` branching from [.github/workflows/release.yml](.github/workflows/release.yml) so `unihome.zip` always bundles all 6 `_native/*.abi3.so` binaries without referencing an unpublished `unihome-core` PyPI wheel (per-arch offline zips and wheel assets remain attached).

## [0.6.3] - 2026-12-17

### Fixed

- **SIG Mesh `1..65535` Lightness Scaling (`yeelink.light.mbulb3`)**:
  - Added unified `sig_lightness_scale` / `sig_lightness_to_miot` / `miot_to_sig_lightness` helpers in [unihome/ble/mesh.py](unihome/ble/mesh.py) and propagated `prop_ranges` through [unihome/stack.py](unihome/stack.py), [unihome/ble/adapter.py](unihome/ble/adapter.py), [unihome/transports/esphome_mesh/state.py](unihome/transports/esphome_mesh/state.py), and [unihome/transports/esphome_mesh/transport.py](unihome/transports/esphome_mesh/transport.py).
  - Prevented SIG `0x824E`/`0x8260`/`0x8278` lightness RX/TX paths from forcing `0..100` percentage scaling or downgrading learned `(2, 2)` rules to `uint8` on `1..65535` `uint16` bulbs, fixing brightness dropping to `1%` and low-brightness writes (`1..100`) being mis-scaled, while self-healing previously persisted `uint8` `824E` rules on spec sync.
- **Restored Useful Sensor `device_class` & `state_class`**:
  - Restored `device_class="battery"` + `state_class="measurement"` for `ble-battery-level`, `state_class="measurement"` for water purifier TDS (`tds-in`, `tds-out`, `tds`) and `filter-life-level`, and `temperature` / `volume_storage` + `state_class="measurement"` for Haier heat-pump water heater sensors (`ambient-temp`, `tank-temp`, `coil-temp`, `odd-hot-water`), while continuing to exclude internal chip/MCU temperatures and fault/status/duration sensors from long-term statistics.

## [0.6.2] - 2026-12-16

### Added

- **Universal HAOS / Container / Native System Optimizer**:
  - Added lazy-loaded [ecosystems/system_optimizer.py](custom_components/unihome/ecosystems/system_optimizer.py), [ws/optimizer.py](custom_components/unihome/ws/optimizer.py), `unihome.optimize_memory` service, and a System Diagnostics & HAOS Slimming console tab inside the Migration view.
  - Auto-detects runtime environment & OS memory allocator (`libjemalloc.so.2` `mallctl arena.4096.purge/decay` on HAOS Alpine, `malloc_trim(0)` on glibc, `malloc_zone_pressure_relief` on macOS) and runs periodic trims via zero-coroutine `asyncio.TimerHandle`.
  - Audits redundant/idle/protected integrations (preserving anything referenced in YAML, Lovelace `/hacsfiles/`, or Assist pipelines), detects ignored `esphome` mDNS `aioesphomeapi` drag, and safely purges orphaned `deleted_entities` / `deleted_devices` registry entries.
- **SGCC / CSG Yesterday Electricity Cost (`#111`)**: Added `last_day_cost` sensor (`sgcc_last_day_cost`) and energy view chip using CSG daily actual `charge` when present or calibrated ladder tariff estimates (`last_day_cost_estimated`).

### Fixed & Improved

- **Xiaomi Gateway Virtual-Service Entities (`#115`)**: Allowed `virtual-service` events and actions on gateway devices (`xiaomi.gateway.*` / `urn=gateway`, e.g., `xiaomi.gateway.hub1`) while keeping `generic_prop` and router noise filtered.
- **Rust Convergence (`smarthome-core@0479a34`) & PyO3 Efficiency**:
  - Wired 4-level `RouteLatencyTable`, raw-byte `PropDiffCache`, `TuyaStreamCodec`, SM4-ECB (`energy-core`), `MeshRuntimeCore` persistent MAC tracking, zero-JSON `OmniSwitchboard` with non-blocking Unix `wakeup_fd`, and full-roster `sync_from_switchboard` across SmartCore HAP & Matter bridges.
  - Kept Matter CASE session resumption tickets purely in memory and offloaded `FabricTable::save` via `spawn_blocking` to eliminate flash wear.
- **Memory, Flash Wear & Stability**:
  - Full `__slots__`, shared `_EMPTY_REFS` / `_unrecorded_attributes` union, numeric `MEASUREMENT` coalescing, skipped in-memory retention of disabled `EntityDesc`s, lazy-loaded WebSocket commands, `_io.py` & `.storage` dirty-write guards, and disabled vendor aux auto-promotion.
  - Fixed `CloudHttpTransport` / `OAuthClient.close_session()` shielded teardown (preventing `aiohttp 3.14` resolver FD leaks on mid-stop cancellation), `ZhongHongClient` concurrent `cancel_tasks`, `SharedProxyAdapter` GATT notify wiring & reconnect generation guards, `_HubStateView` tuple-key compatibility, `StillImageCache` dynamic budget, `EspHomeHaBridge.build_device_info` metadata invalidation, and frontend Logs/QR/WebRTC/Energy lifecycle bugs.

## [0.6.1] - 2026-12-16

### Added

- **P0/P1 Rust Convergence (`smarthome-core@af1695470b53`)**:
  - **macOS Native BLE Scanner (`mesh-core/macos-ble`)**: Moved BLE CoreBluetooth frame correlation and parsing into Rust (`NativeMacosBleSource`), removing the runtime dependency on HA `bluetooth` / `habluetooth` / `bleak` / PyObjC.
  - **Pure-Rust ESPHome API Client (`protocols-core/esphome-api`)**: Added `EspHomeNativeClient` over `EsphomeStreamCodec`, removing runtime imports of `aioesphomeapi`, `bleak_esphome`, and `google.protobuf`.
  - **Bosch Home Connect Dishwasher Parity**: Added `IntensivZone`, `ExtraDry`, `HygienePlus`, `StartInRelative`, `program-finish-time`, active program, and remote-control/connectivity sensors alongside dynamic `start_program` options.
  - **Native `switch` Display as `light` & `switch_as_x` Migrator**: Added per-switch `expose_as_light` rendering on `UniHomeLight` and `unihome/migrate_switch_as_x` in-place migration preserving entity IDs and light groups.
  - **MiWiFi / UPnP IGD WAN Monitor (`protocols-core/upnp-igd`)**: Added `RouterWanCoordinator` (`router_wan`) and `unihome/router_wan_adopt` entity adoption to replace HA `upnp` / `ssdp` for router WAN status and external IP.
  - **Media-Core Video Convergence (`media-core`)**: Moved RTSP request/response auth, Aqara G2H patch verification, WebRTC ICE/SDP filtering, and camera X25519 key agreement into Rust.

### Fixed & Improved

- **`090615.aircondition.*` HVAC Mode Switch `AttributeError` (`UniHomeEntity.info`, Hassbian `#345`)**: Exposed zero-slot `@property def info` on `UniHomeEntity` so `UniHomeClimate._needs_mode_commit_temp` resolves model metadata cleanly.
- **Linptech `linp.sensor_occupy` Local Push Freeze & `-93` Duration Collision (Hassbian `#345`)**: Added cross-transport `PropDiffCache` invalidation across gateway MQTT, BLE Mesh, and cloud HTTP, bypassed push dedup for presence entities, and relocated BLE virtual property `siid=90` IDs from `10..14` to `20..24` so gateway RSSI no longer collides with `no-one-duration`.
- **ESPHome BLE Mesh RTT Accuracy**: Stopped recording asynchronous unconfirmed `set_props` / `call_action` `ack_timeout_s` waits (`3005 ms`) into `health.rtt_ms_ewma`, added `best_proxy_rtt_ms()` on `EspHomeProxyPool` delegating live proxy TCP ping RTT from `SharedProxyAdapter`, and used it as fallback in `health_rows`.
- **Cloud HTTP Concurrent Batch Polling & Per-Request RTT**: Parallelized multi-chunk `CloudApi.prop_get()` batches (concurrency 4), moved `CloudHttpTransport._timed()` measurement inside the semaphore lock, and reported per-HTTP-request RTT from `CloudApi._call_with_refresh` instead of multi-chunk wall-clock totals.
- **Router WAN Platform Setup Arguments**: Fixed `RouterWanSensor` and `RouterWanBinarySensor` instantiation arguments in `sensor.py` and `binary_sensor.py` when `router_wan.enabled` is `True`.
- **Home Connect `DoorState` Polarity**: Corrected `DOOR_OPEN` state mapping for Home Connect dishwashers.

## [0.6.0] - 2026-12-16

### Added

- **SmartCore Omni-Gateway (`smartcore-omni`, `smartcore-hap`, `smartcore-matter`, `smartcore-gemini` via `elvin-li/smarthome-core@8a2c5ad`)**:
  - **Native Rust HomeKit Bridge (`smartcore-hap`)**: Pure-Rust HAP R2 accessory server (`SRP-6a`, `Ed25519`, `X25519`, ChaCha20-Poly1305 AEAD, TLV8, `EVENT/1.0` 20ms batching) with deterministic `aid`/`iid` persistence and one-click zero-re-pairing takeover/rollback from Home Assistant `homekit` or Homebridge `persist/` storage using dynamic `hass.config.path(".storage", ...)` resolution.
  - **Native Rust Matter 1.3 Dynamic Bridge (`smartcore-matter`)**: Pure-Rust Matter Aggregator (`0x000E`) + Bridged Node (`0x0013`) engine on dual-stack UDP `:5540` with SPAKE2+ `PASE` / Sigma `CASE` / AES-128-CCM / Multi-Admin (up to 5 Fabrics) / QR SVG + 11-digit manual code / `MT:` Base38 setup payload, Matter 1.3 `_matterc._udp.local.` subtypes (`_L<disc>._sub`, `_S<short>._sub`, `_CM._sub`, `DT=14`, `PH=33`), and built-in **`home-assistant-matter-hub` (HAMH) storage scanner & migrator** + UDP `:5540` conflict guard.
  - **Native Rust Gemini Home Semantic Hub (`smartcore-gemini`)**: Zero-GIL compact home state graph (`88.34%` context compression in benchmark), `< 1ms` local deterministic fast-intent bypass (`216.6 µs` avg), native `rustls` Gemini tool-calling client, and `SmartCore Gemini Home` Home Assistant `conversation` entity across all 13 locales.
  - **Unified `OmniSwitchboard` & Modular Cargo Feature Pruning**: Cross-ecosystem loop suppression (`origin_source_tag`), `SO_REUSEPORT` mDNS coexistence, per-module Cargo feature gating in `rust/unihome_core` (shrinking `darwin_arm64.abi3.so` by `9%` to `3.89 MiB`), and SmartCore Console management tab (`smartcore-view.js`).
- **Zero-Tokio `smarthome-core` Wave 4 Accelerators**:
  - `parse_ble_ad_ltv`, `parse_hci_le_adv_reports`, and `HciTapDecoder` (`mesh-core/hci-tap`) wired into `unihome/ble/ad.py` and `unihome/ble/router_ssh_proxy.py`.
  - `MeshPduCodec` (`mesh-core/mesh-pdu`) with pre-expanded hardware AES ciphers wired into `MeshDecoder`, `encrypt_network_pdu`, `decrypt_network_pdu`, `encrypt_access`, and `decrypt_access`.
  - `link_encode_frame` and `LinkFrameDecoder` (`protocols-core/wire-link`) wired into `unihome/transports/xiaomihub/link/codec.py`.
  - Single-buffer `MqttStreamDecoder::feed_bytes_with_opts` (zero `raw_remaining` copy on PUBLISH) and `PropDiffCache.check_and_update_py` FNV-1a 64-bit scalar hash wired across `central_mips`, `gateway_root`, and `cloud_mqtt`.
  - Indexed `xg3_devices.json.gz` and `miot_customizes` into UHCB compile-time `.rodata` with bounded LRU lookups and zero-clone `_LayeredCustomizes`.

### Fixed & Improved

- **`090615.aircondition.*` VRF Sequential Mode Switch & Commit Flush (Hassbian `#342`)**: Write `on` and `mode` in separate single-property writes for `090615.aircondition.*` (or `mode_commit_temp` customizes) and perform a best-effort follow-up `target_temperature` commit write when switching modes cleanly without duplicating writes inside `async_set_temperature`.
- **P0 Shutdown, Frontend & BLE Mesh Lifecycle**:
  - Registered `EVENT_HOMEASSISTANT_STOP` runtime shutdown in `__init__.py` and serialized idempotent `UniHomeRuntime.async_stop()` cancelling background tasks immediately after `supervisor.stop()`.
  - Cancelled in-flight cloud `inflight_inc` & `_bindkey` tasks on close/cancellation and bounded `Router.stop()` pending flush wait with guaranteed transport stops.
  - Constructed `stack.ble` before `stack._build_all()` and added `set_adapter()` on `EspHomeMeshTransport` & `EspHomeProxyPool` cleanly unsubscribing prior adapter listeners.
  - Fixed `unihome-panel.js` entity cache/diff/hass guards, `smartcore-view.js` SVG `<img src="data:image/svg+xml...">` rendering, ShadowRoot `<dialog>` handling, WAI-ARIA `tablist` navigation, `view-utils.js` `RTCPeerConnection` error handling, and `customizes-view.js` JSON object validation.
- **P1 Event-Loop Hygiene, Trigger Gating & Protocol Throughput**:
  - Offloaded peer CA checks, storage file I/O (`bridges/_common.py`), platform import materialization, and `integration_version()` off the event loop; eliminated sync `lexists`/`exists` checks in `esphome_mesh` flush & `go2rtc`; set `_loaded = True` on missing mesh sequence file; checked entry match in `panasonic_manager()` and cleaned manager buckets on unload.
  - Gated `async_dispatcher_send` push signals on active device triggers (`_trigger_dids`), bounded `mesh_self_heal._last_beacon_ts` & `last_seen`, added `hub.forget_device()`, redacted SmartCore pairing QR/setup codes & local paths in `diagnostics.py`, and switched Tuya/TP-Link/Haier/Yeelight/Aqara/Hue codecs to `unihome.net.jsonwire`.

## [0.5.2] - 2026-12-16

### Added

- **XiaoAI `unihome.xiaoai_speak` Service & MiNA `text_to_speech` Fallback (`#113`)**: Added `unihome.xiaoai_speak` service plus automatic MiNA `text_to_speech` priority/fallback for `xiaomi.wifispeaker.oh2p` / `oh2` across `notify` (`play-text`), `intelligent_speaker`, XiaoAI bridge, and voice assistant output without unmuting.
- **Synchronous Zero-Tokio Rust Stream Kernels (`unihome_core` Stages 1–3)**: Added `EsphomeStreamCodec` (Noise `NNpsk0`/varint), `MqttStreamDecoder` (3.1.1/5.0), `mips_pack`/`mips_unpack`, `PropDiffCache` dirty-checked heartbeat filter, and `RouteLatencyTable` zero-GC quantile ring buffer.

### Fixed & Improved

- **Bath-Heater `climate` Classification & Light-Group Protection (`#113`)**: Classified bath-heater devices (`raile.bhf_light.sdjyby`, `bath-heater`, `bhf_light`) as `climate` across backend & UI and protected them from light-group member hiding.
- **`smarthome-core@d78bd7a` Audit Hardening**: Added idempotent `BleMeshEngine.register_mibeacon_key`, incremental `BleAdapter` key sync/unregister, unified `CatalogEngine` entry+block memory budget & lock-free scan, and O(N) runtime routing.

## [0.5.1] - 2026-12-15

### Added

- **Panasonic Multi-Region Integration (`unihome/platforms/panasonic/`)**: Added Mainland China SmartApp Cloud (`app.psmartcloud.com`) and Overseas local LAN control (ECHONET Lite UDP `3610` + TaiSEIA 101 TCP `57223`) with matching Ecosystems UI configuration.
- **SGCC Native Android App 3.2.5 SMS Channel (`unihome/platforms/sgcc/app_client.py`)**: Added native `csc-service.sgcc.com.cn:28630` protocol with SM2/SM4 transport, 6-digit user SMS OTP login (`c1/f01` -> `c2/f02`), 15-day token lifecycle, full account/balance/monthly/daily TOU data, `unihome/sgcc_sms_send` & `unihome/sgcc_sms_login` WebSocket APIs, and Energy panel controls.
- **Per-Architecture PyPI `abi3` Wheels & Slim Marketplace Bundle Mode**: Added `scripts/build_native_wheel.py` (`unihome-core`), `--slim-universal` / `--wheel-req` modes in `scripts/build_release_zip.py`, and PyPI OIDC Trusted Publishing with automatic universal fallback in `release.yml`.

### Fixed & Improved

- **SGCC Web Login Resilience**: Classified `RK1003` / `RK007` / `RK008` human-intervention states cleanly, extended token reuse window to 14 days, and added browser session cookie import.
- **Modular `smarthome-core@c42dd0e` Feature-Gating & Midea V3 Fix**: Trimmed unused Rust dependencies (`Cargo.lock` `82 -> 69` crates, Darwin `.abi3.so` `-24%`, zero Tokio/mio/rand), and fixed Midea V3 `0x8370` handshake (`ptype == 0x1`) declared payload-length slicing in `protocols-core`.
- **Test & Fuzz Hardening**: Updated Hypothesis `test_spec_fuzz.py` for contracted `KeyError` on missing value-list descriptions and updated `test_r32_v0138_no_blocking_product_names.py` to verify both `.rodata` zero-I/O lookup and executor-offloaded `gzip.open` fallback.

## [0.5.0] - 2026-12-15

### Added

- **All-in Rust Native Core (`unihome_core` `abi3-py312` + `elvin-li/smarthome-core@f04b78029ab3`)**: Unified Rust microkernel across BLE / MiBeacon / SIG Mesh (`BleMeshEngine` with O(1) dedup, RSSI EMA + 5 dB hysteresis, device pinning, single-pass AES-CCM/CMAC/ECB/KDF, zero-copy MiBeacon), multi-brand LAN protocol cryptography (`MiioCrypto`, Cloud RC4, Tuya, Midea, Gree, Broadlink, ZhongHong, Haier uSS, Aqara, TP-Link), media/video framing (`AnnexBFramer`, SIMD H.264/H.265 NALU splitting, RTP packetization, Xiaomi smart camera decryption), and SGCC/CSG SM3/SM4 + tiered billing, with ARMv8 hardware AES/SHA2 acceleration (**4.96x** `miio` crypto / **2.76x** BLE storm / **4.12x** Annex-B speedup, **-46.6%** Darwin `.abi3.so` size to `1.45 MB`). Prebuilt stripped multi-arch `.abi3.so` binaries (`linux_x86_64_musl`, `linux_aarch64_musl`, `linux_armv7l_musl`, `linux_x86_64_gnu`, `linux_aarch64_gnu`, `darwin_arm64`) are bundled inside `unihome.zip` with zero added PyPI requirements.
- **Compile-Time `.rodata` Catalog Engine (`UHCB v2 Block-64`) & `elvin-li/miot-catalog` Remote Shards**: Embedded 17,261 catalog entries (`325 KB` UHCB v2 `zlib-rs` compressed archive in `.rodata`, `5.69x` smaller than `1.85 MB` v1) via `CatalogEngine` + bounded LRU `SpecStore` (reducing 50-device steady-state spec heap by **98.2%**, `4874.08 KB -> 87.60 KB`), O(1) runtime property lookup indexing, plus non-blocking Compact v2 256-way remote shard fallback (`unihome/core/customizes/remote_catalog.py`).
- **Lazy Drivers, Recorder Diet & Performance Diagnostics**: Added on-demand `driver_registry.py` (18 drivers), lazy `sgcc`/`video` runtime subsystems, debounced post-setup cache trim, `UniHomeEntity._unrecorded_attributes`, `unihome/device_extended_detail` WebSocket API + panel integration, and live `performance` telemetry in Home Assistant Diagnostics.
- **Pin Existing HA Entities on Devices Page & Honest Cover Controls (#112)**: Added a「+ 添加实体」picker and `unihome/ha_entity_card_save` / `unihome/ha_entity_card_delete` WebSocket APIs to pin existing Home Assistant entities (including YAML/MQTT `cover` entities without a `device_id`) directly onto the UniHome Devices page without creating duplicate HA entities or HomeKit bridge entries; cover cards and detail dialogs now filter actions by `supported_features` and display `未确认` / `估算` honestly when feedback is unavailable or `assumed_state=true`.

### Fixed & Hardened

- **Mains Radar (`linp.sensor_occupy.hb01`) Local-First Read & LAN HTTP Clipboard Copy (Hassbian #330)**: Prioritized local transports (`esphome_mesh` and `gateway_root` active Mesh reads) before `cloud_http` fallback on `-4001` cache misses, preserved partially succeeded keys during multi-property `esphome_mesh` batch reads, mounted the `copyText` fallback `<textarea>` inside open `<dialog>` modals (with `window.prompt` last resort) so LAN HTTP「复制诊断摘要」never copies empty text, and enriched summary metadata with URN, firmware version, protocol, and route latencies.
- **Haier SmartHome Cloud Login Timeout & Token Source Hardening (Hassbian #331)**: Added bounded TCP/TLS connect timeouts and automatic retry (`Connection: close` on retry) with host-specific proxy/bypass hints in `HaierCloudClient`, decoupled `ws_haier_probe(action="login")` token login from post-login device/key sync timeouts (adding a 15s enrichment cap in `async_sync_devices`), added optional `client_id` input and proper `app`/`wxapp`/`oauth` selector options in the Ecosystems panel, and auto-fell back across `wxapp`/`app` when refreshing `refresh_token`.
- **Native Core Hardening & Multi-Arch CI Pipeline**: Switched `unihome_core` release builds to `panic = "unwind"`, enforced `ensure_ascii=True` parity in `jsonwire` when `orjson` is present, verified P0/P1 cross-repo audit gates across Python 3.12 & 3.14, and added automated 6-target CI builds (`cargo-zigbuild`) with Alpine 3.20 musl + GNU smoke verification.

## [0.4.11] - 2026-12-15

### Added

- **Model-Aware MiBeacon Lock, Linptech & Battery Decoders**: Added model-aware `decode_object(..., model=...)` dispatch supporting MIoT locks (`0x4A14`/`0x4E14`, `0x4A07`/`0x4E07`, `0x4C15`/`0x5015`, `0x5606`/`0x5A06`/`0x5E06`), Linptech `0x4835` / `0x484F`–`0x4852` / `0x4A1C` / `0x5661`, extended battery & low-battery EIDs, `battery_low`/`lock_position`/`lock_error` in `default_ble_lock_entities()`, and enhanced `gateway_root` `BLELockAction`/`BLELockError` converters.

### Fixed

- **Cloud BLE Mesh Key Sync & QR / STS / Reauth Flow**:
  - Classified BLE Mesh 2.0 (`pid=21`) devices alongside `pid=16`, unwrapped nested `primary_netkey`/`ctl_appkey`/`dev_key`/`net_keys`/`app_keys`, hex key IDs, `iv_index`, and family-only `__family__` keys with self-healing for pre-existing dict-wrapped records, and surfaced actionable UI status (`oauth_requires_qr` / `no_mesh_keys`) without falsely revoking OAuth sessions.
  - Hardened `make_qr_fetcher` with standard `User-Agent` and bounded Xiaomi HTTPS 3xx follow (preserving `allow_redirects=False` and rejecting off-domain targets); validated `lp`/STS redirect hosts in `LegacyAuth`, handled `serviceToken`/`yetAnotherServiceToken` across STS hops (skipping `EXPIRED`/`deleted` and preferring `.api.io.mi.com`), sent `cUserId` in `LegacyApi._post_to`, surfaced `notificationUrl` 2FA / terminal QR error codes / HTTP 4xx immediately while retrying `ServerDisconnectedError` & `502`/`503`/`504`, and aborted remaining concurrent `ble_bindkey` calls upon `401`/`403`/`404`.
- **Shenzhen CSG Tariff & Live Daily-Charge Alignment (#111)**: Separated `csg_09` (Shenzhen) from `csg_03`, added Shenzhen resident summer/winter presets (`0.6628` / `0.7128` / `0.9628` CNY/kWh), anchored live `current_ladder` & daily charges from `charge/queryDayElectricChargeByMPoint`, gated `fit_base_offset()` to non-TOU tariffs, and updated Energy panel selector presets.
- **ESPHome Native API & Proxy Pool Stability**: Fixed `ExecuteServiceArgument` protobuf field numbers (`bool=1`, `legacy_int=2` + `int_=5` zigzag `sint32`, `float=3` fixed32, `string=4`), matched short `2902`/`0x2902` CCCD UUIDs in `GattCharacteristic.cccd_handle`, converted `_pending_one` to FIFO queues while failing superseded connect/GATT Futures, and avoided proxy disconnects in `EspHomeProxyPool.set_proxies` when only metadata (`room`/`mac`) changes.

## [0.4.10] - 2026-12-15

### Fixed

- **Mesh SEQ Fail-Closed Reservation & Corruption Protection (`MeshStateStore` & `EspHomeMeshTransport`)**: Enforced durable block persistence (`reserve_seq` / `ensure_seq_reserved`) prior to issuing any sequence numbers in that range, kept in-memory issuance inside pre-reserved segments with background refill at low watermark (`SEQ_REFILL_WATERMARK`) to avoid per-frame fsync wear, paused allocation with explicit `seq_unavailable_reason` when exhausted & persistence fails, and ensured corrupted critical SEQ files fail closed without being masked or overwritten to `65` by readable `.meta.json` while preserving first-time init and legacy v1 single-file migration.
- **ESPHome Proxy Runner Generation Guard (`EspHomeProxyPool`)**: Assigned monotonic generation tokens across proxy configs, runner tasks, clients, and `ActiveGattSession` records so delayed cleanup of a retired runner can never pop a replacement client or tear down a newer session, while equivalent configs continue reusing the active runner task.
- **Light Group Member DID Binding, Capability Reset & Partial-Update Semantics (`GroupMemberStore`, `LightGroupManager`, `ws/panel.py`)**: Bound `member_did_map` explicitly per `entity_id` (checking runtime manager and HA registries instead of guessing from compressed `member_dids`), preserved learned capabilities across transient unavailability for the same DID while clearing stale capabilities, effects, and pending commands immediately upon device DID replacement, and preserved existing `all_mode=true` when omitted during partial `unihome/light_group_save` updates.

## [0.4.9] - 2026-12-15

### Added

- **Shared Protocol Core & Golden Vectors (`unihome/ble/protocol_core.py`)**: Extracted byte-identical SIG Mesh KDF/SAR/address/MIoT/HSL and MiBeacon primitives shared across UniHome, ESPHome Xiaomi Mesh, and XiaomiHub with cross-repo `xiaomi_protocol_vectors.json` parity tests.
- **Four-Plane Device & Light-Group State Architecture**: Added `unihome/core/device_state.py` (`DeviceIdentity`, `DeviceCapabilities`, `DeviceAvailability`, `DeviceControlAuthority`) and `custom_components/unihome/core/light_group_state.py` (`GroupMemberStore`) so mesh joins, group config edits while offline, and primary/backup transport failovers never overwrite identity, downgrade capabilities, or revoke control authority.

### Changed

- **Flash-Wear Reduction (`MeshStateStore` & `LatencyStore`)**: Split critical SEQ/IV journal writes (`mesh.json`) from 60s-coalesced non-fsynced proxy health seeds, RSSI/RTT stats, learned rules, and runtime telemetry (`mesh.meta.json`); added optional `min_interval_s` write throttling to `LatencyStore.async_save_seeds`.
- **Local MIPS Catch-Up Polling (`Hub.select_catchup_keys`)**: Devices backed by local XiaomiHub Link / Central MIPS property pushes now skip redundant full-device catch-up polls and selectively poll only stale, post-offline recovery, or write-unconfirmed properties.

### Fixed

- **Mesh SEQ Persistence Write-Barrier**: Fixed `MeshStateStore` advancing `_reserved_seq` / `_persisted_seq` / `_persisted_iv` in memory when an atomic `fsync=True` disk write failed, and ensured `flush()` / `next_seq()` reliably retries unpersisted watermarks on recovery.

## [0.4.8] - 2026-12-15

### Added

- **Post-Boot `ESPHOME_MESH` Dynamic Activation & Readiness Status (Hassbian #319)**: Added `UniHomeRuntime.async_ensure_esphome_mesh_ready()`, `Stack.rescan()` format backfill and BT proxy replay (`HaBluetoothSource.replay_mesh_proxies()`), and ESPHome Mesh readiness indicators (`keys_ready`, `channel`, `0x1828` candidates) with actionable `mesh_sync_keys` feedback in the Ecosystems panel.
- **Post-Login BLE Mesh Key Auto-Sync**: Best-effort sync of `/v2/blemesh/*` device keys during QR / legacy login finalization (`CloudAccountManager._finalize_login`) before config entry setup so newly logged-in accounts start with Mesh keys ready.

### Fixed

- **ESPHome BLE Mesh Proxy Alias Resolution & On-Demand GATT (Hassbian #319)**: Preserved `address_type` in `HaBluetoothSource` and proxy BT/Wi-Fi (`+2`) MAC aliases across `EspHomeProxyPool`, `stack_adapter`, and HA `esphome` entries; allowed `subscription_conflict` proxies with free GATT slots or `supports_adv_tx` to stay eligible for cluster election; added on-demand GATT session connect in `send_mesh_pdus_detailed()`, passive `iv_index` recovery (including initial recovery above 42), `DEVICES`/`AVAILABILITY` event publishing on `sync_keys()`, and `google_assistant` in `manifest.json` `after_dependencies` for `hassfest`.

## [0.4.7] - 2026-12-14

### Added

- **Fast Occupancy Polling Lane (`FAST_OCCUPANCY_POLL_S = 5.0`)**: Added a dedicated 5-second fast sync lane in `UniHomeRuntime` exclusively for unpushed mains-powered occupancy sensors (e.g., `linp.sensor_occupy.hb01`), polling only the primary occupancy property (`(2, 1)`), strictly excluding battery/sleepy sensors, and automatically yielding back to normal cadence as soon as any push transport (`cloud_mqtt`, `gateway_root`, or `esphome_mesh`) delivers live updates.

### Fixed

- **Rooted Gateway Active Mesh Read & Top-Level `did` Decoding (Hassbian #315)**: Enabled bounded active MIoT `get_properties` queries over `miio/command` on `gateway_root` for mains-powered BLE Mesh devices (when pinned, sole-path, or on cloud fallback) with a 1.0s polled cache TTL, 120s silent-gateway cooldown without RTT poisoning, and top-level `data["did"]` fallback across `mgl03.py` decoders.
- **Multi-Ecosystem Smart Curator UI Polish**: Refined `ecosystems-view.js` with a compact 2-column unassigned room grid, corrected `名称/区域错位` backend key bindings (`assigned_area_name` / `name_mentions_area_name` / `name_mentions_area_id`), uniform HA room card heights, bounded Step 1 Setup Sheet list, and fixed-layout Step 2 entity table eliminating horizontal overflow.

## [0.4.6] - 2026-12-14

### Added

- **Refactored Multi-Ecosystem Smart Curator UI & Independent Room Systems (`HomeKit` / `Google · Gemini Home` / `Matter`)**: Redesigned the Curator card into 4 top-level tabs (`HA 房间底座`, `Apple HomeKit`, `Google · Gemini Home`, `Matter Bridge`) with independent per-ecosystem room mapping fields (`homekit_room_lang`, `matter_room_lang`, `google_room_lang`), scoped room-mapping saves (`scope`) so editing one ecosystem never overwrites another, one-click batch HA area assignment (`batch_assign`), Apple Home Setup Sheet preview & clipboard copy, and expanded cross-ecosystem device mapping rules (`mapping_rules.py`), HA room management (`room_manage`), and ESPHome `cmpower` outlet classification.

### Fixed

- **Curator Panel Stepper Overlap & CSS Bleed**: Scoped top-level navigation sticky rules in `unihome-panel.js` to `.uh-shell>nav` and replaced the inner `<nav>` stepper inside `ecosystems-view.js` with a clean `role="tablist"` tab bar and 3-column workflow substeps, eliminating sticky overlap/clipping over KPI badges and excess whitespace.
- **BLE Mesh Occupancy Real-Time Sync (`linp.sensor_occupy.hb01` / Hassbian #311)**: Added per-key push tracking (`has_pushed_key` / `is_push_only_read`) on `gateway_root` and `cloud_mqtt`, bypassed `_cloud_miss` throttling on unpushed keys in `TransportRouter`, polled unpushed keys in `async_poll_once`, and ensured `_get_property` notifies HA entities when live state updates arrive.
- **Post-v0.3.6 Login / Reload Freeze Hardening (Hassbian #313)**: Offloaded `miot-spec` index JSON decode/compaction via `asyncio.to_thread`, enforced a bounded `bindkey_budget_s` in `CloudAccount.sync_account`, added Linux/BlueZ passive BLE fallback with a 10s start timeout, bounded `UniHomeRuntime.async_stop`, guarded `_on_auth_ok` against re-entrant reloads, used `async_locked_reload` in `_renew_devices`, added a fast HA `DeviceRegistry` lookup path in `_util.get_device_by_did`, and switched `_snapshot_sig` to `orjson`.

## [0.4.5] - 2026-12-14

### Added

- **Multi-Ecosystem Smart Curator & Room Mapping (`HomeKit` / `Google · Gemini Home` / `Matter`)**: Added Layer 1 entity classification & `device_class` normalization (including safe `outlet` mapping for appliance power switches), Layer 2 device clustering with dry-run preview and non-destructive apply, unified bilingual room mapping table, and selectable light-group retention toggle.
- **One-Click ESPHome BLE Mesh Proxy Enable**: Added the `enable_proxy` WebSocket action and UI button in the ESPHome BLE Mesh Proxy Pool, automatically inheriting `noise_psk`/`password` secrets from Home Assistant's official ESPHome config entries and activating the pool without manual credential re-entry.

### Fixed

- **`yeelink.bhf_light.v13` spec resolution & Wi-Fi state sync**: Honored `miot_customizes` `miot_type` overrides (`yeelink-v13:1`) in `SpecLoader`, waited briefly at boot for local `miio_lan` initialization before stale cloud fallback, kept polling fallback active until a verified live push (`has_verified_push`) arrives on `miio_lan` or `cloud_mqtt`, and decoded top-level JSON list/scalar payloads on `cloud_mqtt` `properties_changed` / `event_occured` topics.
- **BLE Mesh occupancy (`linp.sensor_occupy`) & model-less MiBeacon v5 decoding**: Stopped UniHome's own `miio/command_ack` and RPC-result `miio/report` replies in `gateway_root/mqtt_bridge.py` from prematurely shutting down polling fallback, and added fallback MiBeacon v5 object decoding in `gateway_root/converters/ble.py` when model metadata is missing.
- **Panel Logs tab empty display**: Emitted uppercase severity levels in `LogBuffer`, added case-insensitive level filtering in the panel frontend, and synced both `unihome` and `custom_components.unihome` logger levels during setup and live option updates.
- **ESPHome BLE Mesh Proxy Pool status & coexistence**: Fixed dict-row proxy serialization in `_collect_proxies`, derived pool connected badge from live proxy connections, and preserved user-enabled proxies in `stack_adapter` when Home Assistant's official ESPHome integration is active.

## [0.4.4] - 2026-12-14

### Fixed
- **BLE Mesh Occupancy Sensor Real-Time Sync & Cloud Fallback (`linp.sensor_occupy.hb01` / ES1ZB, `gateway_root`, `router`, `runtime`, `esphome_mesh`)**:
  - Implement per-device `has_push(did)` on `GatewayRootTransport` backed by live `prop_pushed` state (keepalive/unheard BLE Mesh frames no longer suppress periodic `cloud_http` polling), guard `async_poll_once()` and `TransportRouter.has_recent_push()` when a device is pinned to cloud or `gateway_root` is demoted/breaker-open, stop serving stale expired BLE Mesh cache values on `gateway_root.get_props()` so reads fall through cleanly, and skip the 5-minute `_cloud_miss` throttle when an active per-device push source has not pushed yet.
  - Accept single-dict `params` on `properties_changed`, accept non-`lumi.*` result rows on `miio/command_ack` (while continuing to drop foreign Zigbee `lumi.*` default polls), coerce integer `did` in `_async.ble_event`, tag `_decode_virtual` updates with `origin="ble_virtual"` compatible with `TransportRouter._seen_push`, avoid false offline flips for unheard unparented BLE Mesh devices in `MqttBridge._on_lost()`, and restore gateway-owned BLE Mesh devices on `_reconnect()`.
  - Exempt mains-powered USB BLE Mesh radar models (`linp.sensor_occupy.hb01`, `yeelink.sensor_occupy.a`, `ainice.sensor_occupy.rd`) from the sleepy-sensor read block in `EspHomeMeshTransport` (keeping battery sensors sleepy), decode 7-byte `OP_MIOT_STATUS`/`OP_MIOT_INDICATION` frames, infer float/bool/string types from `miot_type` when `fmt` is absent, cache passive `miot_status` updates, and fix `Stack._format_map_from_spec` so `DeviceSpec` formats backfill onto `ESPHOME_MESH` devices and `BleAdapter` nodes.
  - Tolerate scalar topic-scoped `params` in `CloudMqttTransport._prop()`, and recognize cloud-synced `ble_mesh_keys` in `CloudAccountManager.bindkey_source()` so BLE Mesh devices no longer show `蓝牙密钥: 缺失`.

## [0.4.3] - 2026-12-14

### Added
- **Device Card Status & Activity Log (`custom_components/unihome/frontend/device-view.js`)**: Show live actual switch/operating states (on/off, brightness/color temp, climate/water-heater modes, cover position, lock state, light-group member states, and `<time>` last-changed timestamps) at the top of the `Status & Logs` (`状态与日志`) tab, add last-changed timestamps to `binary_sensor` tiles, and add a lazy-loaded HA Recorder activity log timeline (`logbook/get_events` with `history/history_during_period` fallback, `24h`/`7d` range switch, manual refresh, trigger source attribution, and expandable list).

### Fixed
- **Linptech ES2/ES3 & MiBeacon v5 Occupancy Real-Time Sync (`unihome/ble/objects.py`, `catalog.py`, `adapter.py`, `core/hub.py`, `transports/xiaomihub/link/transport.py`)**: Add MiBeacon v5 occupancy object decoders (`0x101B` motion-off, `0x484F`/`0x4852` no-one duration with occupancy self-heal, `0x4850`/`0x4851` has-someone duration with occupancy self-heal, `0x5412` close-range presence bool + bitmask) and `no_one_minutes`/`has_someone_minutes`/`occupancy_close_range_mask` virtual properties; tag passive BLE virtual updates with `origin="ble_virtual"` and normalize ESPHome proxy passive BLE source to `TransportKind.BLE` so `UniHomeHub` bridges virtual BLE updates without cross-origin dedup poisoning; auto-refresh stale/missing bindkeys and `ble_*` DIDs in `BleAdapter`; decode raw `siid == 0` MiBeacon EID hex payloads in `xiaomihub` link transport; convert seconds↔minutes on duration bridging, sort virtual replays so bitmask values win over collapsed booleans, and gate `customized-property-1` bridging to occupancy specs.
- **Duplicate BLE Catalog Entity Cleanup (`custom_components/unihome/entity.py`)**: Deduplicate BLE catalog overlay entity descriptions in `_raw_descriptions` when their `(siid, piid)` already exists in the MIoT spec (either already claimed by a MIoT description or having empty `access`, such as GATT-only `3.1 led`).

## [0.4.2] - 2026-12-13

### Added
- **Built-in AI Steward System Prompt Viewer (`ai-view.js`, `unihome/ai/steward.py`)**: Add a collapsible viewer for the built-in AI Steward system prompt inside the AI Rules & Audit tab (omitted from diagnostics exports).
- **One-Click XiaoAI HA Dashboard TTS YAML (`device-view.js`)**: Add a `Copy HA Dashboard YAML` (`复制 HA 仪表盘 YAML`) button in the XiaoAI speaker control panel generating a native zero-polling `input_text` + `script` + Lovelace card configuration for `unihome.intelligent_speaker`.

### Fixed
- **Xiaomi Multimode Gateway (`gateway_root`) Startup Ping-RTT Race (`unihome/transports/gateway_root/mqtt_bridge.py`)**: Complete a short-timeout warm broker ping (`on_pre_connected`) before signaling ready so initial child-device reads have a valid `link_ms` cap, add cold-start high-latency fast recovery plus isolated spike dampening in `_on_ping_rtt`, retry failed initial pings on short `(0.5s, 1.5s, 3.0s)` backoff, and record clamped `op_rtt` on mesh-group fallback and `call_action`.
- **Direct RTSP/ONVIF Camera Offline Accuracy & DHCP Sync (`custom_components/unihome/video/manager.py`)**: Mark direct RTSP/ONVIF cameras offline in real time when live stream or still probes fail (preserving the 60s negative still cache), allow throttled background recovery when reachable again, and reconcile MAC-verified DHCP IP changes across all direct camera kinds.
- **AI Steward Heater & Essential-Load Safety Guard (`unihome/ai/catalog.py`, `steward.py`, `service.py`, `custom_components/unihome/ai/control.py`)**: Infer `heater`, `valve`, and `lock` risk classes from smart switch/plug device names (e.g., `加热器开关`, `取暖器插座`) and enforce panel confirmation in Steward mode for thermal or continuous essential loads (`冰箱`, `鱼缸`, `路由器`, `光猫`, `NAS`, etc.).

## [0.4.1] - 2026-12-13

### Fixed
- **OpenWrt / Dropbear SSH Router BLE Proxy (`ble/router_ssh_proxy.py`)**: Keep the SSH `exec` command under `4 KB` (`_build_stream_sh()`) instead of sending the `16.5 KB` combined tap script over the SSH command line (which exceeded Dropbear's `16 KiB` command limit and closed the connection immediately on RN01/RP03), restore automatic `needs_legacy_rsa` (`ssh-rsa`) negotiation during `_run_once()`, stream `_build_ensure_tap_sh()` safely via `sh -s` stdin on `TAP_NOT_READY`, and bump `TAP_VERSION` to `"2"` with single-line `TAP_READY` banner handshaking.

## [0.4.0] - 2026-12-13

### Performance
- **Fast Light-Group Sibling Sync (`core/light_groups.py`, `light.py`)**: Replace fixed `0.85s` joint-sync debounce with source-aware adaptive debounce (`0.03s` for HA origin, `0.12s` for local non-mesh, `0.20s` + capped flex-switch EWMA window for mesh/cloud), prevent attribute-only events from resetting an armed debounce timer, add rapid double-toggle `_sync_reschedule`, reorder `"on": True` first in multi-attribute `turn_on`, cache union capabilities monotonically to eliminate startup entity registry writes, and skip redundant member state scans during armed non-edge coalesce windows.
- **BLE Mesh, Router SSH Proxy & MiioLAN Hot Paths (`ble/`, `esphome_mesh/`, `miio_lan/`, `net/mqtt.py`, `router/`)**: Fix 24-bit `next_seq` unsigned underflow, pipeline `set_props`, bound concurrent `get_props` (`_GET_CONCURRENCY=3`) while protecting sleepy Mesh sensors from unsolicited RF GETs, apply `0ms` co-TX grace, per-proxy TX locks, passive `BleakSource` scanning, single-SSH Lua ring-capped router BT proxy streaming, `MqttSession` deliver-before-ACK with zero-delay fast writes, and 2-level priority semaphores without `high_prio` call-signature breakage.
- **Zero Extra Wakeups, Disk Wear & HA Recorder Churn (`core/supervisor.py`, `core/mesh_self_heal.py`, `core/cloud.py`, `core/spec.py`, `sensor.py`, `platforms/`, `video/`)**: Mark `CloudMqttTransport` push-capable, block wake-polling of sleepy BLE/`blt.` devices and Z-locks (while preserving powered-gateway shadow RAM checks), debounce self-heal Store writes via blake2b signature dedup and backoff schedules, cap translation cache (`64`) and direct still cache (`12 MiB`), coalesce fast-changing numeric/link sensors (`5s` / `60s`), remove deprecated HA fan flags, and adopt HA 2026.9+ native APIs.
- **Frontend UI & Packaging (`frontend/*`, `scripts/build_release_zip.py`)**: Add fast dialog-only renders (`_renderDlg`) preserving scroll and IME/focus state, gate chip scroll reads, `content-visibility: auto` on room sections, inject view CSS once via `ensureStyle`, remove dead i18n keys/styles, and trim redundant release assets while retaining `brand/icon.svg`.

### Fixed
- **Cross-Repo Hardening (`zhonghong v0.1.11` & `xiaomihub v0.5.1` Absorption)**: Consume 5-byte `count=0` empty ZhongHong status replies without byte drops, harden UDP/TCP teardown (`_UdpProto` transport token guard, `writer.is_closing()`, atomic zip writes via `.tmp` + `os.replace`), reject oversized MIPS `ret_topic` frames before slicing, clear `_net_dedup` on Mesh IV-index bumps, and decode raw ESPHome BLE advertisements in a single LTV pass.

## [0.3.9] - 2026-12-13

### Added
- **Direct Settings Access & Return Bar for Light Group Members (`frontend/device-view.js`, `tests/panel/panel_smoke.mjs`)**: Add a per-member `Settings` (`设置`) entry inside light-group member lists and the member-management picker (including cross-room/out-of-filter selected members) so grouped lights remain directly configurable even when hidden in HA, paired with a responsive `Back to Light Group` / `Back to Group Manager` return bar that preserves unsaved light-group drafts without cross-contamination and handles missing/inaccessible members gracefully.

### Fixed
- **WebRTC Multi-Viewer Lifecycle & Per-Stream Teardown Deduplication (`video/go2rtc.py`)**: Track concurrent in-flight offers per stream and reuse per-stream lifecycle cleanup across early-abort and failure paths so a second viewer aborting during resolve/startup never stops an active or concurrently negotiating viewer's camera stream, while the last viewer failing in `ensure_started` / setup still releases the battery camera; deduplicate `async_delete_stream` and `_on_close` per stream generation across `async_close_all_sessions`, same-tick multi-close, and staggered WebSocket closes without swallowing cleanup errors, and scrub `go2rtc` stderr/error URLs.
- **Video Unload Writeback Guards & Stale In-Flight Still Isolation (`video/manager.py`)**: Guard manual `async_scan`, background host-port rechecks, shared port probes, and G2H RAM-RTSP auto-heal with stop/epoch checks so in-flight tasks resuming after `async_stop` never write back into caches, options, or HA registries; invalidate and generation-tag in-flight direct camera still fetches on `save_source`, `delete_source`, `refresh_still`, `apply_options`, and `async_stop` so late frames from a previous source path cannot poison the new source cache.
- **Bounded Direct Still Byte Budget & RTSP Codec Cache Pruning (`video/manager.py`)**: Enforce a total `12 MiB` byte budget (`12` entries, `65s` TTL) on `_direct_still_cache` — cutting worst-case memory from `48 MiB` (`12 × 4 MiB`) to `12 MiB` while keeping 12-camera `512 KiB–1 MiB` TTL rotations cache-hit without thrashing — with consistent byte accounting across insert, replace, expiry, LRU eviction, invalidation, and stop (returning valid oversized frames directly without caching), and convert `_rtsp_codecs_cache` / `_aqara_pro_urls_cache` to bounded LRU caches that actively prune expired entries and scrub credentials from cache keys.
- **Cloud Snapshot Persistence Deduplication & Retry Accounting (`core/cloud.py`)**: Skip arming redundant delayed snapshot writes when content matches `_saved_sig`, keep `_dirty_snapshot` armed and log warnings when coalesced `async_save` raises so `async_flush_snapshot` / `async_close` retries flushing, and avoid prematurely marking `_saved_sig` as confirmed persisted inside `_materialize_delayed_save` (noting HA `Store` handles `WriteError` internally during background writes).

### Performance
- **Host-Targeted & Batched Video Panel Row Updates (`video/manager.py`)**: Filter `collect_panel_device_rows` by affected `hosts` (preserving multi-channel cameras on the same host), batch port changes in `async_scan` and `async_build_panel_summary` into a single panel row build per batch instead of rebuilding all rows per host (`O(N²)` -> `O(N)`), and skip row reconstruction when no panel subscribers are active (only evicting stale `_bridged_ha_cache` entries).

## [0.3.8] - 2026-12-13

### Added
- **Light Group Joint On/Off Sync (`sync_on_off`) & HA Group-Only Exposure (`hide_members`) (`core/light_groups.py`, `ws/panel.py`, `frontend/device-view.js`)**: Automatically detect and reconcile split on/off member states caused by flex-switch (`灵动开关`) bounces after a `0.85s` debounce using group command target / majority / prior-consensus tie-breaking (ignoring offline members and capping at 2 retries + `15s` cooldown), and optionally hide group members (plus dedicated single-lamp sibling entities) via `RegistryEntryHider.INTEGRATION` + `exposed_entities` unexposure while preserving ungrouped multi-gang switch channels, `RegistryEntryHider.USER`, and active member controllability.

### Fixed
- **Light Group Editor, Runtime Lifecycle & Reload Serialization (`__init__.py`, `runtime.py`, `entity.py`, `core/cloud.py`, `core/supervisor.py`, `ws/common.py`, `ws/cloud.py`)**: Fix in-place device-dialog draft initialization for existing `group.uh_*` light groups, return `Task` from `UniHomeRuntime._spawn` so `ReadScheduler` tracks workers and cancels cleanly, flush armed `async_delay_save` snapshots in `CloudAccountManager.async_close`, unify `get_device_by_did` across HA `2026.9+` registries, preserve merged HA appliance fallback paths on 250ms route delta pushes, and serialize config-entry reloads under `_reload_lock` with `applied_mode` checks.
- **BLE Mesh GATT, SIG Lighting & Router Proxy Fixes (`unihome/ble/mesh.py`, `adapter.py`, `router_ssh_proxy.py`, `transports/esphome_mesh/pool.py`, `transport.py`)**: Resolve `0x2902` CCCD handles from descriptors for `SharedProxyAdapter`, decode and correlate SIG Mesh `lightness` / `ctl` / `ctl_temp` transition targets, re-subscribe `_mesh_unsub` and `_unsub_mesh_learn` across restarts, switch `BleAdapter._proxy_obs` to true LRU while isolating relayed/random `0x2A` MACs, pass `relevant_only=True` on pool listeners, and drain `_stop_tasks` in `RouterBleProxyManager`.
- **Ecosystems, LAN Protocols, Video & Release Minifier (`ecosystems/lan_brands.py`, `haier_cloud.py`, `ws/ecosystems.py`, `video/go2rtc.py`, `video/manager.py`, `platforms/haier/transport.py`, `gree/`, `esphome/updater.py`, `frontend/`, `scripts/build_release_zip.py`)**: Accept `"ip"` in Midea/Tuya discovery and `cipher_ver` in Gree discovery, enable local TCP-56800 `uhome_json` writes for non-`LHPA200` Haier models with cloud fallback, add `GreeLanClient._connect_lock` and multi-unit offline guards, tear down active WebRTC sessions on video stop/hibernate and pre-offer UI cancellation, validate/redact Haier WS & ESPHome OTA hosts/secrets, fix `renderMeshPoolCard` `isZh` `ReferenceError` and HA `data-theme` sync, and upgrade `build_release_zip.py` to recursive template-literal scanning.

### Performance
- **Lazy Cold-Start, Scoped Registry Indexing & Zero-Copy HCI Prefiltering (`runtime.py`, `video/`, `core/cloud.py`, `core/mesh_self_heal.py`, `ecosystems/sgcc_hub.py`, `esphome/manager.py`, `router_ssh_proxy.py`, `frontend/unihome-panel.js`)**: Defer heavy imports (`aiohttp`, `webrtc_models`, `cryptography`, `aioesphomeapi`, `router_ssh_proxy`, `ble.adapter`, `mesh_provision`, `sgcc`) and background video/Zeroconf scans until needed, scope `_on_ha_reg_updated` with `O(1)` `_get_external_reg_index`, prefilter HCI AD payloads via zero-copy `memoryview`, parallelize Haier/Gree startup, and memoize hot panel lookups.

## [0.3.7] - 2026-12-13

### Added
- **Local Light Group Manager & Room Presets (`core/light_groups.py`, `light.py`, `ws/panel.py`, `frontend/device-view.js`, `unihome-panel.js`)**: Create, edit, and control local HA light groups combining `light.*` and light-type `switch.*` entities directly in the panel, with room preset inference, capability/parameter bucketing in `async_turn_on`, strict 2–64 member validation, and direct/transitive cycle detection.
- **Multi-Home `Home - Room` Assignment & Scoped Room Ordering (#107, #108) (`frontend/device-view.js`, `frontend/unihome-panel.js`)**: Add a `家庭 - 所在房间` (`Home - Room`) selector and `<datalist>` entries in Device Settings (plus direct `Home - Room` parsing on save so duplicate room names like `客厅` across homes assign both HA area and Home without leaving devices in `未归属`), and scope Devices View Preferences -> Room Order (`家庭 - 房间`) and `_rmCmp` per `(home, room)` pair.
- **Proactive Aqara G2H RAM-RTSP Power-Cycle Auto-Heal (`video/manager.py`)**: Automatically re-patch opted-in G2H cameras (`auto_ram_rtsp=True`) in the background when Telnet `:23` is reachable but `:554` closed after a camera power loss/reboot, ready before WebRTC playback is requested.

### Fixed
- **WebRTC Clash Verge TUN / Fake-IP / Proxy Immunity & Cold-Start Resilience (`video/go2rtc.py`, `frontend/view-utils.js`)**: Detect physical LAN IPv4s and bind an explicit WebRTC port with `udp4`/`tcp4` filters, filter Fake-IP (`198.18.0.0/15`), `fdfe:dcba:9876::/48`, `169.254.*`, `fe80:*`, and `utun*`/`tun*` ICE candidates while prioritizing `127.0.0.1` + primary LAN candidates, strip proxy env vars (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, `NO_PROXY="*"`) when spawning `go2rtc`, widen WebRTC cold-start connect timeout to `25s` with 1 automatic transparent retry, and use `bus.async_listen` in `Go2RtcSupervisor.attach_stop_listener` to eliminate `Unable to remove unknown job listener` shutdown errors.
- **G2H Discovery Deduplication, Smartcamera Encrypted Stills & Bounded HTTP Streams (`video/g2h.py`, `video/manager.py`, `video/xiaomi.py`, `unihome/net/engine.py`)**: Deduplicate G2H camera discovery across mDNS/config entries, decrypt encrypted Xiaomi smartcamera event stills, add camera image proxy authentication, and read full bounded `aiohttp` response streams without chunk truncation.
- **Cloud Session Epoch Barriers & On-Demand BLE Bindkey Sync (`core/cloud.py`, `__init__.py`, `unihome/transports/cloud/account.py`)**: Guard incremental cloud refreshes against concurrent `renew`/`logout`/account-switch/unload barriers with singleflight coalescing, and skip redundant `ble_bindkey` RPCs when target DIDs already have keys.

### Performance
- **Batch Member Home Resolution, State Coalescing, Probe Singleflight & Identity Indexes (`runtime.py`, `core/light_groups.py`, `core/supervisor.py`, `video/manager.py`, `video/xiaomi.py`)**: Add `resolve_devices_home_batch` with HA custom area priority (avoiding full-Hub scans on light-group saves and multi-row `_flush_panel` pushes), coalesce multi-member light-group bursts with single-pass state snapshots while preserving instant switch edges, serialize `ReadScheduler` to one wake timer with urgent priority, defer cloud snapshot signatures via `async_record_device_rooms`, add a lazy external HA device-registry identity index, and deduplicate concurrent video host-port probes (`16` concurrency cap + short-TTL background refresh) and Xiaomi cloud event stills.

## [0.3.6] - 2026-12-12

### Added
- **BLE Mesh 1.0 Direct Provisioning & Router SSH BLE Proxy (`unihome/ble/mesh_provision.py`, `router_ssh_proxy.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`, `root-view.js`)**: Add direct BLE Mesh 1.0 device provisioning with split device (`0x04`) / server (`0x08`) signature directions, Xiaomi router SSH BLE listener/control integration (preserving the official Mi Home sub-gateway), and integrated router root tooling.
- **Explicit Home Assignment & Auto-Inference for Multi-Ecosystem Devices (#106) (`const.py`, `runtime.py`, `ws/panel.py`, `frontend/device-view.js`, `unihome-panel.js`)**: Persist per-device home overrides (`device_homes` live option + `unihome/device_home_set`), automatically infer `home` from unambiguous room names or single-home setups for Haier and all non-Xiaomi / bridged HA / ESPHome devices, add a Home selector (`所属家庭`) in Device Settings, and clear stale `未归属` filter state when moved.

### Fixed
- **BLE Mesh Self-Healing, Cloud Room Restoration & Multi-Home Proximity (`core/mesh_self_heal.py`, `core/cloud.py`, `core/proximity_room.py`, `runtime.py`, `unihome/ble/sources.py`, `adapter.py`, `mibeacon.py`)**: Restore Xiaomi Cloud room via `/homeroom/bind_device_to_room` with read-back verification and strict same-account ownership validation; preserve pending self-heal records across registered beacons until live verification clears transport reset; serialize per-MAC restoration with bounded partial-metadata retries; freeze pending snapshots without post-reset `room_id` backfill; replace raw credential JSON snapshots with salted `b2b:` digests ignoring `iv_index`; add CoreBluetooth `1827` filter support; cache & coalesce cloud room maps per account/region and guard multi-home room ambiguity.
- **ESPHome Entity & Area Safety (#105) (`bridges/esphome.py`, `unihome/platforms/esphome/manager.py`, `transports/esphome_mesh/pool.py`)**: Preserve `disabled_by_default` entities on sync, alias `ble_discover`, unify firmware update `unique_id`, guard removed/disabled entity state writes, and scope `adopt_official_esphome_area` strictly to the current config entry and official `esphome` domain.
- **SGCC Long-History Deduplication & Device Chart / Icon Fixes (`ecosystems/sgcc_hub.py`, `frontend/device-view.js`)**: Deduplicate >450-day SGCC energy imports using monthly `blake2b` segment digests while preserving historical corrections; fix no-data comfort state, °F-to-°C thresholds, and dual-axis combined time bounds in temp/humidity charts; fix `chu_fang` matching the `fan` icon regex.
- **Panel UI, Proxy Role Badges & Ecosystems Card Layout Polish (`ecosystems/payload.py`, `frontend/ecosystems-view.js`, `device-view.js`, `energy-view.js`, `ai-view.js`, `root-view.js`, `unihome-panel.js`)**: Trigger fresh BLE Mesh cluster election and resolve ESPHome proxy roles (`主代理` / `备代理` / `备代理 · 协作`) across `node_id`, `host`, and name; align Multi-Protocol, ESPHome, and Video card grids to equal row heights with non-wrapping headers, flush bottom drawers/buttons, 2-column metric tiles on dense ESPHome nodes, compact camera stat chips + parameter drawers, deduplicated Chinese entity labels, 2×2 device hero metric tiles, balanced category chips, collapsible energy settings, and consistent light/dark design tokens.

### Performance & Tests
- **Indexed Self-Heal Snapshot Refresh & Scale Stub Fixes (`core/mesh_self_heal.py`, `bench/scale.py`, `tests/ha/stubs/`)**: Index known DIDs for `O(N)` snapshot refresh across large BLE Mesh fleets and align `bench/scale.py` `async_get_device(..., connections=None)` signature.

## [0.3.5] - 2026-12-11

### Added
- **Daikin Air Quality Visual Panel (`frontend/device-view.js`)**: Added a dedicated multi-metric air quality stage with 4-zone health spectrum bars, multi-unit TVOC normalization (`ppb` / `µg/m³` / `mg/m³`), CO₂ warm-up badge, and LED/PM quick controls.
- **Lightweight Zero-Daemon ESPHome YAML Config Manager (`unihome/platforms/esphome/config_manager.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`)**: Browse, create from 3 starter templates (`esp32_ble_mesh`, `esp32_sensor`, `esp8266_switch`), edit with atomic writes, validate via `esphome config` with secret redaction, and protect `secrets.yaml` / path traversal / symlinks.
- **Unified ESPHome & BLE Mesh Proxy Management (`bridges/esphome.py`, `ecosystems/payload.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`, `runtime.py`)**: Expose managed ESPHome nodes on the main Devices page, unify module scan/add/remove and the BLE Mesh proxy pool under the ESPHome tab, add live WS `action="refresh"` version/entity/connection reload, and surface curated air-quality metrics alongside concise single-action `打开`/`关闭` power buttons on node cards.

### Fixed
- **Haier Casarte Dishwasher `CYZW2267YYU1` (#104) (`unihome/platforms/haier/profiles.py`, `core/cloud.py`, `ecosystems/haier_cloud.py`)**: Classify `CYZW2267YYU1` as `dishwasher`, support the `dishWashProg` selector, and normalize stale cached titles.
- **Zimi Plug (`zimi.plug.zncz01`) Power-Protection Threshold (`unihome/core/entities.py`, `custom_components/unihome/number.py`)**: Decode Q16.16 fixed-point `siid=7, piid=2` (`1/65536` scale, `0–2500 W`, `1 W` step, integer rounding).
- **ESPHome BLE Proxy, OTA Reconnect & CLI Upgrade (`unihome/platforms/esphome/updater.py`, `manager.py`, `unihome/transports/esphome_mesh/pool.py`, `core/stack_adapter.py`, `frontend/ecosystems-view.js`)**: Filter non-BLE ESP8266 nodes from the BLE Mesh proxy pool, render `0x2A ADV-TX` badge green when `supports_adv_tx` is active, absorb OTA reconnect & BLE Mesh key sync fixes, pre-import `esphome_mesh` off the event loop (zero `import_module` blocking warnings), and prefer active-venv `esphome` CLI with `--prefer-binary` and `--no-build-isolation` retry fallback.
- **Panel UI & XiaoAI Guidance (`frontend/device-view.js`, `unihome-panel.js`, `ai-view.js`)**: Fix Devices config modal scrolling, refine Devices filter-bar layout, and add QR `passToken` login guidance on `xiaoai_no_session`.

### Performance & Packaging
- **Frontend & Core Footprint Optimization (`frontend/*`, `unihome/*`, `custom_components/unihome/*`, `scripts/build_release_zip.py`)**: Reduce the core first-load JS gzip-9 bundle to `51,908 B`, fix parenthesized `AnnAssign` annotation stripping and Python 3.12+ f-string brace compaction in `build_release_zip.py`, add AST-verified trailing-comma pruning, and minify CSS/HTML templates containing interpolations or `<pre>`/`<textarea>` blocks so `unihome.zip` remains below the `1.70 MB` release budget.

## [0.3.4] - 2026-12-11

### Added
- **Devices Page View Preferences (#104)**: Added a「配置」/「Config」button on the Devices toolbar opening a browser-persisted (`localStorage` key `uh_dev_cfg_v1`) preferences modal:
  - **Default Home (`默认显示家庭`)**: Auto-selects the preferred home on load for multi-home accounts (with automatic fallback if the saved home no longer exists).
  - **Light Group Display (`灯组与单灯显示`)**: Switch between `全部灯光` (All lights), `隐藏灯组内单灯` (Hide single lights belonging to `group_members` or sharing a room with a light group), and `只显示灯组` (Light groups only); preserved light group member metadata in `cloud` / `runtime` device payloads.
  - **Hide Switch Devices (`隐藏开关`)**: Option to hide switch cards in the main room list while keeping the explicit `switch` category chip functional.
  - **Custom Room Ordering (`房间排序`)**: Interactive room ordering (`置顶` / `↑` / `↓` / reset) applied consistently to room sections and room filter chips, keeping unassigned devices last.

### Changed
- **ESPHome BLE Mesh Cluster, Multi-GATT & Co-TX (`v0.11.1`–`v0.12.5`)**:
  - Absorbed deterministic multi-proxy cluster leader (`primary` / `secondary`) election, HA `esphome` advertising service role tracking, multi-GATT failover & standby promotion, RSSI-ranked ADV co-TX, proximity room topo cache (`cached_topo_key`), Mesh 2.0 / SIG Light HSL 16-bit color control, and command confirmation accounting.
- **ESPHome BLE Mesh & HA Security/Memory/Reliability Audit Hardening (`v0.12.6`)**:
  - `unihome/transports/esphome_mesh/api.py`: Added `ble_connected_addrs` live connection tracking, `_peer_disconnecting` disconnect race guard, safe callback suppression, and same-task self-deadlock guard in `_close_impl()` / `close()`.
  - `unihome/transports/esphome_mesh/pool.py`: Added stale-client callback isolation across raw ADV / GATT notify / disconnect events, bounded LRU `_health_seeds` cache (`_MAX_HEALTH_SEEDS`), cleanup of removed proxies from candidate/backoff/RSSI/affinity/health-seed maps, healthy GATT-only owner preservation across ADV-TX selection, roam failover standby promotion, and `CancelledError` cleanup in `_dispatch_adv_tx`.
  - `unihome/ble/`: Enforced segment size bound in `ProxyAssembler.feed`, evicted unkeyed passive BLE entries before keyed devices under memory pressure, clamped SEQ startup stride / prevented SEQ wrap reuse on the same IV Index, removed spurious IV-update state flip, hardened loop-read with `O_CLOEXEC` and `_matches_existing_nofollow`, switched miIO self-heal UDP probe to connected sockets, guarded proximity RSSI against `NaN`/`Inf`, and refreshed monotonic clocks per device in `async_check_and_heal`.

### Fixed
- **State Grid (SGCC) Bad-Password Cache (#103)**:
  - Risk-control / SMS / captcha / lock prompts no longer poison the local bad-password cache (`badDigestMark`), re-saving credentials via `unihome/sgcc_save` clears any cached bad-password state, and clicking Sync automatically saves unsaved credential edits before syncing.

## [0.3.3] - 2026-12-11

### Fixed
- **`go2rtc` Stream Registration (`HTTP 400: config file disabled`) (`custom_components/unihome/video/go2rtc.py`, `tests/video/test_video_subsystem.py`)**: Launch supervised `go2rtc` with a private `0o600` temporary YAML config file (`go2rtc.yaml`, placed in `/dev/shm` on Linux) instead of inline JSON so `PUT /api/streams` (single and multi-source) and `DELETE /api/streams` succeed across `go2rtc` 1.9.x, unlink `go2rtc.yaml` during idle hibernation so stream credentials do not linger, and add unit plus real-binary regression tests.

## [0.3.2] - 2026-12-11

### Performance & Memory
- **20-Slice Full-Codebase Optimization (`unihome/core/`, `unihome/net/engine.py`, `unihome/platforms/_lan_common.py`, `custom_components/unihome/_util.py`, `frontend/view-utils.js`)**: Consolidate shared I/O, type/value coercion, network engine, LAN transport, HA helper, and frontend utilities across 20 subsystems.
- **XG3 Catalog & Runtime Footprint (`unihome/transports/gateway_root/converters/catalog.py`, `custom_components/unihome/runtime.py`, `bridges/xiaoai.py`, `core/stack_adapter.py`)**: Reduce XG3 catalog memory footprint by `49.3%` (`1538.6 KiB -> 779.7 KiB`), keep `AiManager` lazy (`_AI_UNSET` sentinel + `attached_ai`) and `xiaoai` boot attach lazy when disabled (`lazy_when_disabled=True`), trim cached product names to active devices only, short-circuit panel push formatting when there are zero subscribers, and use a `sys.modules` lazy-export fast path with off-loop submodule preloading.
- **Release Packaging Compaction (`scripts/build_release_zip.py`)**: Fix token compaction edge cases for backslash line continuations and PEP 701 f-string braces so compact packaging succeeds cleanly across all modules.

### Disk-Wear Reduction
- **Deduplicated & Coalesced Persistence (`unihome/core/_io.py`, `custom_components/unihome/core/cloud.py`, `core/latency_store.py`, SGCC/Haier/LAN-brand/token stores, `sensor.py`, `central_mips`)**: Short-circuit byte-identical file writes in `_io.py`, deduplicate cloud snapshots by `blake2b` digest with `async_delay_save` batching, skip negligible latency-seed churn via a `±0.5 ms / 10%` epsilon guard, batch SGCC/Haier/LAN-brand/token writes, coalesce `2.0 s` numeric sensor updates (with post-rounding dedup) and `5.0 s` link-stat writes (flushing offline/online transitions immediately), set `_unrecorded_attributes` on high-churn entities, and prefer `/dev/shm` for transient central MIPS cert files.

### Fixed
- **Bosch / Siemens Home Connect LAN Resolution & Dedup (`unihome/platforms/homeconnect/`, `custom_components/unihome/ecosystems/lan_brands.py`)**: Use `ThreadedResolver` for `.local` hosts, surface concise connection errors, deduplicate `ha_id`/`device_id`/`mac` preferring concrete IPv4 over `.local`, and sanitize stored LAN brands via `sanitize_stored_lan_brands` on startup.
- **HA `2026.12` Entity Slots & Event-Loop Safety (`custom_components/unihome/*.py`, `unihome/platforms/haier/uss.py`, `unihome/platforms/_lan_common.py`, `tests/tests4/test_ha_floor.py`)**: Remove `_attr_*` from HA entity `__slots__` across 28 entity classes (preventing `AttributeError` on class defaults) guarded by `test_no_entity_attr_in_slots`, offload cold Haier TLS `load_verify_locations` via `asyncio.to_thread`, eliminate event-loop `importlib.import_module` blocking warnings, and drop the deprecated `aiohttp` `enable_cleanup_closed` argument.

## [0.3.1] - 2026-12-10

### Added
- **BLE Mesh Factory-Reset Self-Healing (`custom_components/unihome/core/mesh_self_heal.py`, `unihome/ble/adapter.py`, `runtime.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`, `root-view.js`)**:
  - Automatically detect unprovisioned reset beacons (`0xFE95`, `0x1827`, AD `0x2B`) and run a 90 s gateway watchdog polling `miIO.miot_scan_device` (`connect_type=16`) on LAN Xiaomi BLE Mesh gateways (BE6500 Pro / Multimode / Central Hub).
  - Automatically re-bind accidentally factory-reset known switches/breakers via `miIO.miot_bind_device` through the strongest-RSSI gateway into the user's Xiaomi Account, incrementally refresh BLE Mesh keys, preserve HA device/entity IDs and room assignments, push restored nicknames, and restore flex-switch (`flex-switch` / `inteligent-switch`) & `default-power-on-state` settings.
- **BLE & BLE Mesh Auto-Discovery & Nearest-Room Hot-Join (`ble_auto_discover_join`, `auto_assign_ble_mesh_room`)**: Surface unprovisioned/unknown BLE/Mesh candidates from proxies and gateways, hot-join new devices into HA, and assign rooms by strongest proxy RSSI or nearby gateway subdevices.
- **EZVIZ / Hikvision / Dahua LAN RTSP->WebRTC & Xiaomi Video Password/2FA Login (`custom_components/unihome/video/manager.py`, `video/xiaomi.py`)**: Add NVR/camera RTSP presets with automatic H.265 sub-stream WebRTC fallback, plus isolated Xiaomi Video password & SMS/Email 2FA sign-in and background QR long-polling.

### Fixed
- **Sleeping Xiaomi P2P Cateye & G2H Wakeup Resilience (`custom_components/unihome/video/xiaomi.py`, `video/manager.py`)**: Wake sleeping battery cateyes/doorbells via cloud `/home/rpc/{did}` + `/miotspec/action` and retry transient `/v2/device/miss_get_vendor` RPC errors (`-2`/`-3`/`-5`/`-9999`), retry G2H/G2H Pro TCP `:23`/`:554` probes across Wi-Fi DTIM sleep windows, and isolate LAN video candidate deduplication.
- **Panel UI & WebRTC Dialog Stability (`custom_components/unihome/frontend/view-utils.js`, `unihome-panel.js`, `device-view.js`, `ecosystems-view.js`)**: Fix Safari 17.4+ stretched `.sw` toggle switches by removing the native `switch` attribute in `swRow`, prevent anchor color override on `.btn.pri` (`:is(a:not(.btn),...)`), align `.dlg-sub` header pills and badges vertically, and stop stale dialog WebRTC error callbacks from overwriting another camera after switching devices.

## [0.3.0] - 2026-12-10

### Added
- **Zero-Idle-Overhead Lossless WebRTC Video Subsystem (`custom_components/unihome/video/`, `camera.py`, `switch.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`, `frontend/device-view.js`)**:
  - Add an on-demand `go2rtc` supervisor that hibernates automatically after 60 s of inactivity (`0` background CPU, RAM, and file-descriptor overhead when unwatched) with a built-in `aiohttp` WebSocket signaling fallback when `go2rtc_client` is absent, plus non-blocking `async_has_ffmpeg()` detection.
  - Add **Aqara Camera Hub G2H** (`lumi.camera.gwagl02`) non-persistent `/tmp/camera` bind-mount RAM RTSP (`:8554` main 1080p & sub 360p streams + AAC) preserving flash partitions, native HomeKit, and HKSV, together with a zero-polling 940 nm IR night-vision LED switch entity (`UniHomeG2hIrSwitch`, `gpio62`/`gpio78`) and camera-stage preset button.
  - Add **Aqara G2H Pro / G3** Telnet `:8554` stream auto-discovery, sleep-friendly zero-wake **Xiaomi P2P** smart lock & cateye on-demand streaming with an isolated QR session store, and zero-`ffmpeg` H.265/H.264 + PCMA/AAC WebRTC passthrough for **ONVIF**, generic **RTSP**, and **TP-Link Tapo** cameras.
  - Disambiguate multiple NVR streams on the same host by port and path, probe configured custom RTSP ports accurately, support multi-lens sub-stream `<video>` switching, automatically tear down idle WebRTC sessions on camera switches, and preserve entity/device registry entries and custom rooms when disabling video sources.

### Fixed
- **Dual Multimode Gateway (`gateway_root`) Standby Status Parity & Non-Disruptive Verification (`custom_components/unihome/runtime.py`, `unihome/transports/gateway_root/root.py`)**: Align standby status reporting on secondary `gateway_root` rows with `central_mips` so standby rows display `standby` with cleared spurious error badges when sibling gateways already cover all subdevices locally (while surfacing errors if exclusive child subdevices lose local reachability), and keep `:1883` attach verification read-only (`netstat -ltn | grep ':1883'`).
- **Xiaomi Cloud Non-Reload Reauth Hot-Swap (`custom_components/unihome/core/cloud.py`, `unihome/transports/cloud/mqtt_transport.py`, `unihome/stack.py`)**: Hot-swap or retire running `CloudMqttTransport` OAuth handles during `Stack.apply_account()` and ignore stale `LiveCloudApi` `AuthError` callbacks from superseded in-flight requests so re-authentication never re-triggers repeat expiry alarms.
- **Bosch / Siemens Home Connect SingleKey Authorization & Profile Import (`custom_components/unihome/ecosystems/lan_brands.py`, `ws/ecosystems.py`, `frontend/ecosystems-view.js`)**: Return both `authorize_url` and `url` fields from `hc_oauth_start`, pre-open the SingleKey authorization popup synchronously on click with a direct clickable link banner/button, and accept both raw JSON / Base64 `content` and `content_b64` in `hc_import_profile`.
- **Media Secret Redaction & Video Session Cleanup (`custom_components/unihome/video/go2rtc.py`, `video/xiaomi.py`)**: Redact query-string credentials (`private_key`, `client_private`, `sign`, `token`, `password`, `sid`) in `scrub_media_url`, clean up in-flight `go2rtc` stream references when previews close mid-handshake, pace trickle ICE candidates cleanly after `HAWebRTCAnswer`, and honor full 240 s Xiaomi QR login deadlines across short polls.

### Performance & Packaging
- **Background Async XG3 Catalog Preload & HA `2026.9+` Typing (`unihome/transports/gateway_root/converters/catalog.py`, `custom_components/unihome/__init__.py`, `entity.py`, `core/stack_adapter.py`)**: Preload `devices.json.gz` off the event loop with thread-safe initialization during integration setup and entity lookup, and type integration entrypoints with `ConfigEntry[UniHomeRuntime]`.
- **Release Packaging Compaction (`scripts/build_release_zip.py`)**: Add AST-verified `AnnAssign` type-annotation stripping (preserving dataclass/`TypedDict`/`NamedTuple`/`Protocol` schemas) and parenthesized continuation compaction so `unihome.zip` remains below the 1.65 MB HACS budget.

## [0.2.15] - 2026-12-09

### Added
- **Bosch / Home Connect Cloud Fallback & Extra Entity Merge (`custom_components/unihome/ecosystems/appliances.py`, `runtime.py`, `ws/panel.py`, `frontend/device-view.js`)**: Automatically merge matched external Home Assistant appliance paths (such as HA `home_connect` cloud) into native LAN devices (`paths` with `routable=False`, `fallbacks`, `route_badge`, `status.transports`), dedup overlapping controls semantically, append cloud-only entities (`extra_dry`, `hygiene_plus`, `intensiv_zone`, `start_in_relative`, `remote_start`, `remote_control`, `program_finish_time`), and prevent pinning HA-managed fallback paths in `ws_path_set`.

### Fixed
- **Dual Multimode Gateway (`gateway_root`) BLE Mesh Standby & Automatic Failover (`unihome/transports/gateway_root/`, `unihome/router/router.py`, `unihome/stack.py`, `custom_components/unihome/`)**: Link sibling rooted gateways via `set_peers()`, allow standby gateways to expose cross-parent BLE Mesh subdevices as lower-ranked `local_standby` backup paths for immediate local failover when the active gateway disconnects or returns `-30013` (`CODE_MESH_OFFLINE`), isolate `MqttBridge.on_prop` and `PropValue`/`Event.origin` across gateways, avoid fake `0.2 ms` standby RTT or reconnect hijacking, report `connecting` + error count/detail when `:1883` fails at boot or reconnect, persist `did`/`mac` during root/attach, and seed single-home BLE/Mesh devices resiliently across DHCP changes.
- **Safety, Deduplication & Correctness Across Core & Platforms**: Prevent `ACT_PAUSE_PROGRAM` in `HomeConnectConverter` from falling back to ChildLock UID `524` when unmapped; exclude non-Xiaomi LAN DIDs in `CloudMqttTransport`; iterate `spec.iter_properties()` in `_format_map_from_spec`; finalize `build_entities_for_model()` output consistently; enforce bounds on `HaierUssSession` China key lookup and `HueBridgeClient` SSE buffers; and guard `_native_strong_ha_id()` against MAC-formatted strings.

### Performance & Memory
- **Macro Architecture Optimization (0.2 Final)**: Shared LAN SSL/mDNS/protocol helpers in `_lan_common.py`, persistent HTTP session reuse for Tapo/Shelly, deferred cold imports across platforms/transports/migrations/AI/ESPHome bridge, lazy locale tables in `spec_i18n.py`, optional router metric windows in `unihome/router/metrics.py`, idle cache eviction (`_bridged_ha_cache`, `product_names`, `customizes`), `__slots__` across hot runtime/client classes, 2× BLE proxy loopback elimination in `EspHomeProxyPool`, lazy-view render & CSS deduplication in `frontend/*.js`, and AST-verified release zip annotation stripping (`< 1.62 MB`).

## [0.2.14] - 2026-12-09

### Added
- **Auto-Enable Flex Mode on Relay/Wall Switches (`auto_enable_switch_flex_mode`)**: Optional Entities setting that automatically switches all supported relay breakers and wall switches (including newly added devices) to flex mode across boolean `flex-switch`, enumerated `inteligent-switch`/`flex-switch`, and multi-mode `mode` specs.

### Fixed
- **Sleep & Power-Save-Friendly LAN Connections (`unihome/platforms/_lan_common.py`, `homeconnect/`, `miio_lan/`, `tuya/`, `haier/`)**: Add idle-adaptive polling backoff (`4 s -> 60 s`) in `BaseLanPlatformTransport` when device states remain unchanged with instant reset on commands or state changes; raise Home Connect LAN background check interval to `120 s`, skip keepalive `PING` when recent push/RX traffic occurred, enable `SO_KEEPALIVE`, and use single-frame `warm_probe=False` checks without overwriting awake RTT EWMA with Wi-Fi PSM wakeup spikes; skip redundant second steady-state DTIM wakeups in `miio_lan` keepalives, skip redundant Tuya `HEART_BEAT` frames after recent traffic, and deduplicate Haier TCP 56800 `INFO_HEARTBEAT` probes to ~1/min while preserving the hardware 17s `4D01` watchdog.
- **Bosch / Siemens Home Connect LAN Wakeup-Spike & Reconnect Recovery (`unihome/platforms/homeconnect/client.py`)**: Enable `TCP_NODELAY=1`, measure idle intervals with `_last_rx_mono`, and support explicit warm probes on diagnostic pings (`min(rtt1, rtt2)` skipping Wi-Fi PSM wakeup spikes `~340–387 ms -> ~5.9 ms`). Clear `_sid`, `_last_msg_id`, and `service_versions` in `close()`, keep `version=1` on `/ci/services` and peer version on `RESPONSE` frames in `_send_raw_msg()`, and enforce `config.timeout` around `ws_connect` so dropped appliance sessions auto-reconnect cleanly instead of failing with `404`.
- **Full Device Catalog Audit, Enabled-Hidden Useful Entities & Settings Tab Separation (`unihome/core/entities.py`, `custom_components/unihome/entity.py`, `custom_components/unihome/ecosystems/appliances.py`, `custom_components/unihome/frontend/device-view.js`)**: Automatically enable useful non-noise vendor settings and sensors as `entity_registry_visible_default=False` (reconciling integration-disabled registry entries to enabled + hidden without adding visual clutter) while keeping bitmask/byte/debug noise disabled; separate device dialog controls into Feature Settings vs. Device Settings (`settings_group`); isolate vendor bitmask/register noise (`hidden_noise_disabled`); keep writable duration properties (`delay-time`, `left-time`, `working-time`, etc.) on `Number` rather than `Time`; hide MIoT raw debug controls on non-MIoT protocols; and prevent double `%` rendering (`45% %`) when HA `formatEntityState` appends units to numeric values.
- **Chinese Entity Labels, Options, Units & Spec Cleanup (`unihome/core/customizes/names.py`, `custom_components/unihome/entity.py`, `custom_components/unihome/frontend/device-view.js`, `view-utils.js`)**: Strip redundant MIoT engineering prefixes (`A1.`, `M5.`, `BLE专用开关传感器`, `推送&自动化`, `自定义功能`, etc.) and bitmask/enum notes, translate residual English entity names/actions/states (`Pause Program`, `Door Open`, `No Faults`, `20 Minutes`, `yeelight-scene`, `remote_add`, `CNY -> 元`, `节目进度 -> 程序进度`), and add clean router byte-rate units.
- **Consolidated Account & Gateway Settings Navigation (`custom_components/unihome/frontend/root-view.js`, `ecosystems-view.js`)**: Add canonical navigation buttons and fold advanced overrides inside Settings for sections owned by dedicated views (`zhonghong` -> `Hubs & Gateways`, `hubs` -> `Hubs & Gateways` / `Ecosystems`, `ai` -> `AI`, `cloud` -> `Cloud Account`), add a unified multi-ecosystem account & gateway directory on the Cloud page, and cross-link Home Connect OAuth/import with `LAN Direct`.

## [0.2.13] - 2026-12-09

### Fixed
- **Central Hub (`central_mips`) Fast-Link Resilience & Stuck-Connecting Guard**: Skip unnecessary TLS certificate fetches during plaintext `lan_direct` connects when `client_id` is configured, honor `probe.lan_direct_open` and extend the direct TCP probe timeout to `1.5 s` during startup load, catch transient `RuntimeError` socket/kqueue errors in `tcp_probe` and `MqttClient.connect`, always launch the reconnect supervisor in `start()`, keep `_supervise()` alive across unexpected errors, and reset `"connecting"` back to `"idle"` on failed attempts.
- **Home Connect Concurrent Reconnect Lock, Multi-Unit Dedup Isolation & Room Inheritance**: Serialize `HomeConnectLanClient.connect()` with a per-client `asyncio.Lock` and handshake-readiness check (`_ready`) so concurrent polls and writes share one WebSocket instead of opening parallel sockets; guard VIB/model matching in `appliances.py` and `runtime.py` against conflicting appliance/MAC identities and non-unique 1:N VIB collisions so same-model Bosch appliances stay distinct with independent rooms and names; preserve alias keys (`device_id`/`ha_id`, `model`/`vib`, `brand`/`brand_name`, `type`/`appliance_type`), register per-device URNs & specs, backfill `/iz/info` `haId`/`vib`, migrate legacy MAC-keyed `homeconnect:` devices and entities in-place without `_2` duplicates, and handle 3-tuple HA device `identifiers`/`connections` safely (`unihome/platforms/homeconnect/`, `custom_components/unihome/runtime.py`, `custom_components/unihome/ecosystems/appliances.py`).
- **ZhongHong Dropped Bus-List Recovery (`unihome/platforms/zhonghong/transport.py`)**: Track pending discovery addresses and missed `ST_BUS` cycles across `ST_ALL` status frames without short-circuiting cached payloads, resetting query cooldown automatically so newly added indoor units recover within two subsequent status polls after a dropped `ST_BUS` reply.
- **Unified Wire Latency Across Transports, Router & Frontend**: Measure real wire RTT via `pop_op_rtt_ms` across Home Connect, ZhongHong, Haier, XiaomiHub Link, and LAN transports, skip in-memory push-cache read samples in `TransportRouter`, reject stale sub-0.35 ms network cache seeds in `latency_store`, honor `local: false` cloud locality badges, and hide unmeasured `0.0 ms` / `– ms` latency suffixes in panel cards and pills.
- **Ecosystem Card Layout & Multi-Device Chinese Option Localization**: Fix `<select>` border/text clipping on appliance cards and device dialogs, replace power-button labels on non-power switches with `.tog` toggle switches, strip HA underscored and dot-separated enum prefixes (`dishcare_dishwasher_program_*`, `Dishcare.Dishwasher.Program.*`, `BSH.Common.Program.Favorite.*`), enrich external HA entity options with HA entity translations (`_async_enrich_ha_translations` / `hass.formatEntityState`), add comprehensive Chinese dictionaries for light scenes/effects, dehumidifier/humidifier modes, vacuum fan speeds, and MIoT selects, and add appliance service/element Chinese fallbacks in `spec_i18n.py`.

### Performance
- **Release Packaging Compaction (`scripts/build_release_zip.py`)**: Add AST-verified continuation-line leading-space compaction in `strip_python()`, keeping `unihome.zip` well under the 1.65 MB HACS release budget while keeping first-load core frontend gzip size at `52,848 B` (`< 52,850 B`).

## [0.2.12] - 2026-12-09

### Fixed
- **Release CSS Minifier Nested `calc(...)` Preservation (`scripts/build_release_zip.py`)**: Balanced parenthesis parsing in `_minify_css` preserves nested `var(--header-height, 50px)` and `env(safe-area-inset-*, 0px)` expressions inside `calc(...)` without inserting spaces into custom-property hyphens, fixing `nav.subnav` sticky offset overlap; `strip_python` also converts AST UTF-8 byte offsets to character offsets when stripping non-ASCII docstrings.
- **Bosch / Siemens Home Connect EI v2 Handshake, Link RTT & XML Namespace Support (`unihome/platforms/homeconnect/`)**: Align initial `/ci/services` request `msgID` with the appliance `edMsgID` (`1008 Header Error` fix), reply `200 RESPONSE` to `/ei/` keepalives, measure true link latency via RFC 6455 WebSocket `PING/PONG` (replacing multi-second cold-handshake timing and skipping redundant `/ci/info`, `/ni/info`, and `/ro/allDescriptionChanges` round-trips), disable total session timeout on long-lived push WebSockets, clean up sessions on `BaseException`, strip `xmlns` namespaces in `FeatureMapping.xml` / `DeviceDescription.xml` parsers, populate authentic BSH PDC 6.0 Dishcare `DEFAULT_BSH_FEATURES` UIDs, harden `HomeConnectConverter` numeric/boolean parsing, and add localized Bosch dishwasher program labels.
- **20-Lane Audit Hardening Across HA Lifecycle, Core, BLE, Transports & Platforms**: Remove `ai_task` `find_spec` shim and unload forwarded platforms / stop AI on partial `async_setup_entry` failure; remove `asyncio.shield` waiter leak, coalesce rapid log push bursts, keep `"event"`/`"cloud_stat"` on lightweight state-only panel pushes, and clean up dropped-device stat/timer state in `runtime.py`; enforce deterministic sorting and live `configured` status recomputation across `ecosystems/`; harden WebSocket error handling in `ws/ecosystems.py` and `ws/ai.py`; fix `CircuitBreaker.force_open` lazy expiry check, `SpecStore` in-flight invalidation, `Customizes` corrupt-cache resilience, MiBeacon v4/v5 multi-proxy duplicate rejection during reboot recovery & BTHome embedded MAC lookup, SIG Mesh unsegmented `aszmic` guard, and connection/task cleanup races across ESPHome Mesh, miIO LAN, Central MIPS, XiaomiHub Link, GatewayRoot, Cloud MQTT/QR, Midea, Tuya, Gree, Haier, Yeelight, TP-Link KLAP, CSG, WiZ, Hue CLIP v2 SSE, Shelly, Matter Bridge, and Aqara discovery.

### Performance
- **Smooth Panel Scrolling & Layout Containment (`custom_components/unihome/frontend/`)**: Reuse persistent `<main>` shell DOM across view updates, defer background state re-renders during active scrolling (`scroll`/`wheel`/`touchmove`/`scrollend`), replace mismatched fixed `content-visibility: auto` intrinsic heights and per-card container queries with `contain: layout style` / `contain: layout style paint` and viewport media breakpoints, pause `.logs` auto-follow when scrolled up, persist lazy `<details>` fold states, and keep the first-load core bundle under budget (`52,831 B` gzip-9).

## [0.2.11] - 2026-12-09

### Added
- **5 New Native Pure-Python Local LAN Brands (14 `BUILTIN_PLATFORMS` total)**:
  - **TP-Link Kasa & Tapo (`unihome/platforms/tplink/`)**: Added Kasa TCP/UDP `9999` XOR-`0xAB` protocol, Tapo KLAP v2 SHA-256 + AES-128-CBC local session client, energy meter (`emeter`), and smart plug/bulb controls.
  - **Shelly Gen1 / Gen2 / Gen3 (`unihome/platforms/shelly/`)**: Added `_shelly._tcp.local.` mDNS discovery, Gen2/Gen3 JSON-RPC (`/rpc` with SHA-256 Digest auth), and Gen1 REST client.
  - **Yeelight LAN (`unihome/platforms/yeelight/`)**: Added SSDP (`239.255.255.250:1982`) discovery, TCP `55443` JSON-RPC client, and live `props` push notifications.
  - **WiZ Connected (`unihome/platforms/wiz/`)**: Added UDP `38899` local discovery/control (`getSystemConfig`, `getPilot`, `setPilot`), scenes, and color/CCT support.
  - **Philips Hue Bridge (`unihome/platforms/hue/`)**: Added `_hue._tcp.local.` mDNS discovery, CLIP v2 & v1 client with CIE XY <-> RGB conversion, `/eventstream/clip/v2` SSE live push, and one-click `hue_pair` link-button UI pairing.
- **Multi-Brand Passive BLE Sensors (`unihome/ble/passive.py`) & HA Entity Profiles**:
  - Added pure-Python passive BLE decoders and automatic HA entity descriptions for **Qingping (`0xFDCD`)**, **ATC1441 & PVVX (`0x181A`)**, **SwitchBot (`0xFD3D` / manufacturer `0x0969` Meter / Pro CO2 / Contact / Motion / Water Leak / Bot)**, and **BTHome v1/v2**, plus ESPHome legacy msg 67 manufacturer data parsing and extended virtual BLE properties (`pressure`, `pm25`, `pm10`, `voltage`).
- **SIG Mesh `Light HSL` Color Support (`esphome-xiaomi-mesh v0.11.0` parity)**:
  - Added `SIG_MODEL_LIGHT_HSL_SERVER` (`0x1307`/`0x130A`/`0x130B`), `OP_LIGHT_HSL_GET/SET/SET_UNACK/STATUS` (`0x826D`/`0x8276`/`0x8277`/`0x8278`), 16-bit HSL <-> RGB conversion, `sig_hsl` group multicast, `rgb_light` quantization ACK tolerance, and `math.isfinite` float safety guards.

### Performance & Refactoring
- **20-Lane Codebase Optimization & Cross-Ecosystem Parity**:
  - Consolidated shared LAN helpers (`unihome/platforms/_lan_common.py`) and transport state helpers (`unihome/transports/_common.py`), removed redundant/dead code, aligned present-tense documentation, and compacted the frontend core bundle (`52,314 B` gzip-9).
  - Absorbed precompiled SIG Mesh/Noise structs (`2.43 us/pdu` `decrypt_network_pdu`), ZhongHong zero-copy `FrameReader.feed` (`zhonghong-local v0.1.10`), Haier uSS v2 codec/auth fast paths (`haier v1.4.2`), XiaomiHub link pre-allocated list decoding & `O_NOFOLLOW` atomic JSON I/O (`xiaomihub v0.4.4`), and AST-verified `if TYPE_CHECKING:` + indentation compaction in `build_release_zip.py` (`unihome.zip` `1.64 MB`).

## [0.2.10] - 2026-12-08

### Added
- **One-Click HA Default Home Page Toggle (`UniHome → Advanced → Settings`)**: Added current-user (`frontend/set_user_data`) and admin system-wide (`frontend/set_system_data`) `default_panel: "unihome"` toggle switches in Panel Settings so HA `2025.12+` / `2026.9+` users can set or revert UniHome as their default startup page across web and Companion Apps with one click without opening browser DevTools.
- **Native Lovelace Custom Card (`custom:unihome-panel`)**: Registered `unihome-panel.js` globally via `frontend.add_extra_js_url` (with hot-upgrade & unload cleanup), added `window.customCards` Card Picker metadata, and implemented `setConfig`, `getCardSize`, `getGridOptions`, `getStubConfig`, and embedded `:host([card])` layout styling so `UniHome` can be selected directly in Home Assistant's visual Card Picker for Panel or Sections dashboards.
- **Native Bosch / Siemens Home Connect LAN Direct (`unihome/platforms/homeconnect/`)**: Added pure-Python `_homeconnect._tcp.local.` mDNS discovery, TLS-PSK (`:443`) + AES-256-CBC/HMAC-SHA256 (`:80`) `/homeconnect` WebSocket client (`HomeConnectLanClient`), SingleKey ID OAuth PKCE (`CN` `api.home-connect.cn` / `EU` / `NA`) & `.zip`/`.json` Profile key importer, `HomeConnectTransport` LAN platform, and multi-brand pairing UI.
- **Unified Smart Appliance Bridging & Ecosystem Optimization (`custom_components/unihome/ecosystems/appliances.py`)**:
  - Smart priority entity sorting (`operation_state`, `active_program`/`selected_program`, `program_progress`, `finish_time` ahead of diagnostic flags; `button` controls never demoted for `"unknown"` state), localized BSH/SmartThings/ThinQ/Miele/Midea/Gree/Haier state & program labels, UTC-to-local finish countdown formatting (`fmtIsoFinishTime`), hero summary cards with `.eco-meter` progress bars, inline `button.press` & `select.select_option` controls, and expanded `ECOSYSTEM_DOMAINS` (`smartthinq_sensors`, `lg_thinq`, `miele`, `roborock`, `dreame_vacuum`, `ecovacs`, `webostv`, `samsungtv`, `braviatv`, etc.).
  - Bridged external HA appliances/media/vacuums directly into the main `设备` tab (`collect_bridged_ha_devices`) with O(1) config-entry fast path (zero registry scans when unused) and automatic native LAN deduplication.
- **All-Platform LAN Readback & `esphome-xiaomi-mesh v0.9.6`–`v0.10.2` Parity**:
  - Added coalesced `0.8s` post-write readback timers and adaptive offline poll backoff (`fail_streak`, `next_poll_at`) to `BaseLanPlatformTransport`.
  - Integrated `is_placeholder_bindkey` guard (`00..00`/`ff..ff`) across MiBeacon decryption, `CloudApi.ble_bindkey`, `AccountSync` `pdid > 1` retry, and HA cloud key cache; added MiBeacon v5 HT/door/motion/button EIDs (`0x4801`, `0x4802`, `0x4808`, `0x4C08`, `0x4805`, `0x5003`, `0x4806`, `0x487B`, `0x4804`, `0x480C`, `0x4A0F`, `0x4A1A`, `0x483C`, `0x5412`, `0x560C..0x560E`); added `OP_ONOFF_STATUS` fade transition target state (`target_on`), `mesh_values_match`, and `EspHomeMeshTransport` post-command ACK verification, auto-retry & fallback GET state reconciliation.

## [0.2.9] - 2026-12-08

### Fixed
- **Issue [#92](https://github.com/elvin-li/unihome/issues/92) (`xiaomi.light.bar2` & `cuco.plug.cp1md`)**:
  - Corrected `xiaomi.light.bar2` Wi-Fi classification and cached snapshot healing so local Wi-Fi lighting devices are not misrouted or stuck on stale snapshots.
  - Added per-model `chunk_properties: 1` sequential single-property miIO LAN reads for `cuco.plug.cp1md` with automatic invalid-JSON fast stepdown.
- **Sidebar Panel Hot-Upgrade Static Routing (`custom_components/unihome/panel.py`)**:
  - Track registered versioned static prefixes per `ver` and reset cached version/asset hashes on panel unload so in-place HACS/Marketplace upgrades and config-entry reloads register `/unihome_static/<new-ver>` instead of serving a 404 until full Home Assistant restart.
- **Cross-Ecosystem Parity & Stability**:
  - **`xiaomihub v0.4.3`**: Added `unihome_link` `4 MiB` / `256K` limits and contiguous `SET` coalescing, `0x95 0x01` binary MiBeacon UDP datagrams, macOS CoreBluetooth native heap leak fix, Central MIPS `rank_hubs` failover, symlink-safe `atomic_write_json`, and thread-safe `JsonFileTokenStore`.
  - **`esphome-xiaomi-mesh v0.9.4`–`v0.9.5`**: Added full Mi Cloud BLE Mesh key resolution & `EspHomeMeshTransport` wiring, `dst=0x0001` `0xCE -> 0xCF` indication ACK, BLE door lock catalog/default entities + polarity fixes, zero-alloc BLE ad pre-filter, pre-decrypt counter deduplication, event-driven GATT loop & off-loop `MeshStateStore`, and `0.01W` `"comment"` power scaling.
  - **`zhonghong-local v0.1.8`–`v0.1.9`**: Added `ONLINE_OFF` / `ST_BUS` gating, Keil-EWEB `query_all` anti-starvation, `0ms` TCP EOF handling, and gateway-agnostic 5-byte echo ACK support.
  - **`haier v1.4.1`**: Added unexpired token resilience, WebSocket delta filter, water heater `3s` `heatingMode` delay, and dual-vent sync.
  - **`aqara_gateway`**: Added `5s` Telnet connect timeout, rooted camera / M1S / M2 / M3 / P3 support, and `origin=self` event emission.
  - **Tuya & Midea**: Added `0ms` Tuya TCP EOF/resync handling and fixed Midea split-magic frame boundary parsing.

### Performance & Scalability
- **HA Recorder SQLite Churn Reduction (`_unrecorded_attributes`)**: Excluded high-churn and static diagnostic/metadata attributes (`monthly_history`, `monthly_usage`, `monthly_cost`, `prices`, `statistic_usage_id`, `statistic_cost_id`, `synced_at`, `full_value`, `model`, `urn`, `reason`, `hint`, `host`, `port`, `stored_devices`, `stored_commands`, `scene_id`, `home_id`) from Home Assistant Recorder history via `_unrecorded_attributes` on `UniHomeSgccSensor`, `UniHomeSensor`, `UniHomeSpecMissing`, `UniHomeEspSensor`, `UniHomeGatewayConnectivity`, `UniHomeRemote`, and `UniHomeScene`.

## [0.2.8] - 2026-12-08

### Fixed
- **Router Read-Coalescing Cancellation Race (`unihome/router/router.py`)**: Keyed `_read_waiters` by `asyncio.Task` instead of property tuple `(did, siid, piid)` so an overlapping wave after a device push cannot corrupt or prematurely cancel another waiter's flight counter.
- **ESPHome Single BLE-Proxy Slot Contention**: Marked active HA-official `esphome` nodes (`official_active=True` when `disabled_by is None`) so `EspHomeManager` skips duplicate persistent `:6053` connections and `SubscribeBluetoothLEAdvertisementsRequest` on owned nodes while continuing to forward `HaBluetoothSource` `0x1828` proxy ads into `EspHomeProxyPool` without recursion.
- **ZhongHong VRF (`v0.1.9` parity)**: Added `ST_BUS` gating against HAIF-Hi32 phantom units, strict `ONLINE_OFF` / `>0x03` online checks, `3.0s` default `probe_interval`, `READ_CHUNK = 1024` + drained buffer shrinkage, `query_all()`/`query_bus()` client helpers, UDP `0/1/2` gateway fallback, and `(0.7, 2.2)` post-write readback.
- **Haier uSS (`v1.4.1` parity & `digitalModel` live upgrade)**: Added `hmac.compare_digest` + `memoryview.release()` in `biz_decrypt`, `<128` `_mqtt_encode_len` fast path, `IP Address` SAN certificate matching, and `had_silent_retry` offline state notification guard; added `HaierAccountManager.async_preload_profiles()`, external `.storage/haier/device_<id>.json` schema import, same-URN `SpecLoader` overwrite (`_prime_spec(..., overwrite=True)`), and live entity rebuild on `digitalModel` schema upgrades (`C1 HD10LZ6CLU1` & non-LHPA200 Haier/Casarte appliances).
- **Xiaomi BLE Mesh (`v0.9.3`–`v0.9.5` parity & `0.01W` scaling)**: Added 11-byte `miot_payload_t` typed `0x038F` SET encoding, `0xCE`/`0xCF` indication decode & ACK generation, raw `0x2A` PDU deduplication prior to AES decryption in `MeshDecoder`, and automatic `0.01W` `value_ratio` + `precision=2` scaling for centiwatt integer `electric-power` sensors.

### Performance & Scalability
- **Cloud-Only Scan `O(k)` Index (`custom_components/unihome/core/supervisor.py`)**: `has_only_cloud_state()` now scans `hub._did_values[did]` directly instead of scanning all properties across all devices.
- **Single-Pass Expired Spec Index Cache (`unihome/core/spec.py`)**: Expired `index.json` is parsed once per sweep and reused across `urn_for_model()` calls and `_ensure_index()`.
- **Incremental Panel Push & Entity Value Fast-Path (`custom_components/unihome/{entity.py,runtime.py}`, `frontend/unihome-panel.js`)**: Separated slim state/route delta pushes (`device_state_payload`) from structural invalidation and avoided clearing panel device caches on unchanged-shape updates (`_sameEnts`).
- **MQTT Daemon Incremental Route Sync (`unihome/daemon/bridge.py`)**: Indexed `_did_state_keys` / `_did_cmd_topics` for `O(k)` route cleanup and skipped unchanged devices during `sync()`.
- **Bounded Concurrent LAN Polling & Parallel Transport Startup (`unihome/platforms/_lan_common.py`, `unihome/stack.py`)**: Added `poll_concurrency = 4` and concurrent `StackBuilder._build_all` probing while preserving `TransportKind` ordering.
- **Delta Energy Statistics Publishing (`custom_components/unihome/ecosystems/sgcc_hub.py`)**: Filtered unchanged historical SGCC statistics points after computing cumulative sums.
- **ESPHome API & macOS Bleak Hot-Paths (`unihome/transports/esphome_mesh/api.py`, `unihome/ble/sources.py`)**: Returned zero-copy `memoryview` slices for Noise packets, shrunk drained >64 KiB `StreamReader._buffer` buffers, switched packet sends to `writelines()`, inlined `<0x80` varint parsing on raw BLE adv bursts, and wrapped macOS CoreBluetooth callbacks in `objc.autorelease_pool()`.

## [0.2.7] - 2026-12-08

### Performance & Size
- **Runtime Memory Sharing & Idle Cache Trimming**:
  - Added copy-on-write skipping in `unihome/core/spec_i18n.py::localize` so unchanged `EntityDesc` instances avoid cloning objects and `options` dicts unnecessarily.
  - Shared frozen `EntityDesc` templates (with `MappingProxyType`, a shared `_EMPTY_MAP`, and in-flight task coalescing via `_model_desc_inflight`) across sibling devices of the same `(spec, overrides, model)` in `EntityManager._descriptions`, while keeping `split_names` and `display` overrides copy-on-write per device.
  - Shared immutable panel row templates (`_shared_row_tpls`) across sibling devices in `EntityManager.entity_rows()`, and added `EntityManager.trim_caches(panel_active=...)` wired into `_trim_memory`, `async_refresh_spec`, `async_apply_customizes`, and `async_stop` to release transient model templates and idle row template caches when no panel is open.
- **Lossless v2 Catalogs & Pooled Converters**:
  - Updated `third_party/xg3/catalog.py` and `unihome/transports/gateway_root/converters/catalog.py` to pool deduplicated `Conv` definitions across all 437 profiles (`xg3_devices.json.gz` reduced from `43.3 KB` to `39.2 KB`) with repeated category string interning and `MappingProxyType` / `_EMPTY_MAP` fields.
  - Packed `product_names.json.gz` (`20.8 KB`) with prefix-grouped v2 schema.
- **Frontend & Release Bundle Footprint (`unihome.zip`: `1.52 MB`, `4.99 MB` unpacked)**:
  - Updated `scripts/build_release_zip.py` with positional-array locale packing (`pack_locale_module`) decoded lazily by `i18n.js` / `ai-i18n.js`, broader CSS/HTML template literal minification (`_minify_html_tpl`, `*CSS`/`*STYLES`), ASI-safe newline compaction, and SVG minification.

## [0.2.6] - 2026-12-08

### Fixed
- **Bath Heater Pro (`yeelink.bhf_light.v13`) Boot Race & Unmapped HVACMode ([#86](https://github.com/elvin-li/unihome/issues/86))**:
  - Added bounded local-boot readiness coordination (`_await_local_boot_ready` + immediate wakeup from `_on_avail(..., True)`) so `_initial_refresh` waits briefly (up to `2.5s`) when local `miio_lan`/`central_mips`/`gateway_root` paths are still completing their initial handshake/connect instead of racing onto stale `datasource=1` cloud cache at `t=0s`, while cloud-only devices continue with `0ms` delay.
  - Prevented `UniHomeClimate.hvac_mode` from falling back to an active `HVACMode` (such as `DRY`) when a bath-heater (`HVACMode.OFF` in `_mode_map`, no `on` property) reports `None` or an unmapped mode value (e.g. `5 = Other`).

### Performance & Size
- **Release Package Compression (`-18.9%` zip size: `1.91 MB -> 1.55 MB`; `-16.6%` / `-1.00 MB` unpacked footprint: `6.05 MB -> 5.04 MB`)**:
  - Updated `scripts/build_release_zip.py` to exclude HA-unused standalone modules (`_lib/unihome/daemon/`, `_lib/unihome/cli/main.py`, `_lib/unihome/cli/__main__.py`), convert shipped customize tables (`miot_customizes.json`, `miio2miot.json`, `spec_patches.json`) to `.json.gz` inside `_lib/`, compact all remaining `.json` files, safely minify `frontend/*.js` and embedded CSS/HTML templates, strip standalone docstrings and comments in `.py` files, and build with deflate level 9 / `ZIP_STORED` for already-compressed files.
  - Added transparent `.json.gz` loading in `unihome/core/customizes/{store,miio2miot,spec_patch}.py` and compacted `miot_models.json.gz` with a lossless grouped schema (`-47.5%`).
  - Quantized `brand/*.png` with 256-color palette PNG optimization (`-70%`) and parallelized startup preload tasks (`_spec_loader`, `load_product_names`, `haier` profile preload) in `async_setup_entry`.
  - Extended `_trim_all_caches` to clear `gateway_root.converters.catalog` and `store._LAYERED`.

## [0.2.5] - 2026-12-07

### Fixed
- **HomeKit Accessory Mode Card Banner ([#82](https://github.com/elvin-li/unihome/issues/82))**: Show a green `"已使用独立配件模式"` / `"Accessory Mode active"` confirmation banner when a HomeKit Bridge entry is already running in `accessory` mode, reserving the yellow `"Needs Accessory Mode"` banner strictly for `bridge` mode entries, while keeping the paired/unpaired status badge independent.
- **Mesh Light Group Local Control via `lumi.gateway.mgl03` ([#85](https://github.com/elvin-li/unihome/issues/85))**: Avoid blindly seeding cloud-only `group.*` virtual groups (such as `mijia.light.group3`) into `gateway_root`, mark unheard `group.*` devices without local member DIDs unreachable on `gateway_root`, add `-4001`/`-4003` to `_GROUP_FALLBACK_CODES`, and fail fast when `miio/command_ack` omits write targets from `result` so `TransportRouter` automatically falls back to `cloud_http` instead of failing silently.
- **Bath Heater Pro (`yeelink.bhf_light.v13`) Startup State Accuracy ([#86](https://github.com/elvin-li/unihome/issues/86))**: Reverted the `v0.2.3` `datasource=2` stale-`updateTime` overwrite in `CloudApi.prop_get` so `datasource=1` `code=0` values are never overwritten by stale/divergent `datasource=2` responses, and excluded the write-only `yl_bath_heater` (`siid=4`, `light-delayoff`) service on `yeelink.bhf_light.v13` to match `v10`/`v11`.

## [0.2.4] - 2026-12-07

### Added & Fixed
- **Multi-Account `xiaomi_home` Picker & Multi-Home Onboarding Filter**:
  - Added `discover_all_xiaomi_home_storage` / `async_discover_all_from_ha` and a `cloud_xh_pick` config-flow step when multiple `xiaomi_home` accounts exist or coexist with an active `xiaomi_home` entry, letting users pick which account to import or scan a separate QR code for isolated OAuth `refresh_token` rotation.
  - Added `cloud_homes` step for multi-home or large (`>80` devices) installations so users can filter homes before initial entity creation.
  - Added `unihome/cloud_logout`, `unihome/cloud_xh_accounts`, and `unihome/cloud_import_xh` WebSocket commands + one-click sign-out / account switcher in the UniHome panel Cloud tab.
- **Paced Non-Blocking Startup for Large Homes (`async_add_all`)**:
  - Skipped excluded devices upfront, processed devices in paced batches (`batch_size=24`, `concurrency=6`) with event-loop yields, and offloaded devices beyond the first 48 (`background_threshold=64`) to a clean background task so large 790-device / 4,900-entity setups never block `async_setup_entry` or overflow HA's WebSocket queue.
- **Standalone Central Hub (`ZSWG01CM`) mTLS Fallback & Cert-CN Alignment**:
  - Aligned MQTT `client_id` selection against the SHA-1 hash embedded in the MIoT client cert CN, raised initial `proxy/getDevList` probe window up to `8.0s`, and kept verified mTLS links alive using cloud-seeded MIoT devices + background `getDevList` retry when a standalone hub ignores `proxy/getDevList`.
- **Multi-Mode Local Wi-Fi `~150ms` Latency Elimination**:
  - Prevented `gateway_root._resolve_gateway_seed` from hijacking standalone Wi-Fi devices with `parent_did == gw_did` onto 2-hop `miio/command` instead of direct `miio_lan`.
  - Added warm follow-up probing past DTIM sleep threshold in `miio_lan._hello`, ping-RTT clamping for `gateway_root` indirect op RTTs, ping-preserving `_note_rtt` in `xiaomihub`, and stricter `>= 80ms` stale LAN latency seed rejection.
- **Appliances Card Bosch (`Home Connect`) & Samsung (`SmartThings`) Clarity**:
  - Added HA `appliance_sources` status detection and one-click Home Connect / SmartThings HA integration setup links directly inside the Appliances ecosystem card.

## [0.2.3] - 2026-12-07

### Fixed
- **Bath Heater Startup False-ON (`yeelink.bhf_light.v13`)**:
  - Guarded `UniHomeClimate.hvac_mode` against falling back to an active `HVACMode` when `on` is absent and `mode` is still uninitialized (`None`), and made `safe_bool` return `None` for unrecognized status strings.
  - Refreshed stale Wi-Fi cloud shadow cache rows (`updateTime > 60s`) via live `datasource=2` reads during `CloudApi.prop_get`.
  - Allowed local direct transports (`miio_lan`, `central_mips`, `gateway_root`, `xiaomihub`) coming online right after a cloud bootstrap read to bypass `READ_MIN_GAP_S` once so authoritative LAN state immediately overwrites stale cloud state.
- **Haier & Casarte Non-`LHPA200` Model Detection & Persistence (`C1 HD10LZ6CLU1`)**:
  - Added model-family category inference (`infer_haier_category_from_model` / `fallback_profile_for_model`) so non-`LHPA200` models like Casarte washer-dryers (`C1 HD10LZ6CLU1`) immediately use a `washer` profile & URN at boot instead of defaulting to `LHPA200` water-heater entities.
  - Persisted fetched cloud `digitalModel` schemas in `HaierAccountManager._store` and preloaded them before transport startup, while fetching `digitalModel` before WSS gateway assignment in `HaierCloudWsSession._connect_once`.

## [0.2.2] - 2026-12-07

### Added
- **Zero-Dependency Native Multi-Brand LAN Direct Stack (`unihome/platforms/{gree,midea,daikin,broadlink,tuya}`, `unihome/platforms/_lan_common.py`)**:
  - **Gree (`UDP 7000`)**: V1 AES-ECB & V2 AES-GCM ciphers, automatic commercial ducted/wired-panel column fallback (`SetDeciTem`, `StTem`, `InTem`), `TemSen` `+40` auto-calibration, `subCnt`/`sub` multi-unit discovery, `4s` polling, and `0.4s` post-write state readback so manual wall-panel changes sync right back to HA.
  - **Midea (`UDP 6445/20086`, `TCP 6444`)**: V2 (`0x5A5A`) and V3 (`0x8370`) native protocols supporting residential AC (`0xAC`) and commercial VRF panels (`0xCC` legacy `0xC3` & `0xFE` 171PNL01 TLV).
  - **Daikin (`UDP 30050`, `HTTP/HTTPS`)**: BRP069 / BRP072 / BRP072C & SkyFi Airbase local HTTP control with 6-field sibling state preservation.
  - **AUX / Broadlink (`UDP 80`)**: `0xBEAF` AES-CBC LAN direct for `0x4E2A` AUX HVAC and Broadlink SP2/SP3/SP4/MP1 outlets.
  - **Tuya Local (`UDP 6666/6667`, `TCP 6668`)**: Pure Python/cryptography v3.1, v3.3, v3.4, and v3.5 GCM protocol support for switches, climates, and covers.
- **Multi-Brand LAN Direct Hub & Active Aqara Whois (`custom_components/unihome/ecosystems/lan_brands.py`, `ecosystems-view.js`)**:
  - Active Lumi UDP `4321` `{"cmd":"whois"}` discovery, concurrent multi-brand LAN scanning, one-click connection for zero-key devices, secret-safe HA config entry credential import (`gree`, `midea_ac_lan`, `daikin`, `broadlink`, `localtuya`, `tuya_local`), and full frontend CRUD/probe management.

### Changed
- **Multi-Ecosystem Integration Branding**:
  - Updated integration title, HACS metadata, config flow, README, `info.md`, and all 13 panel UI languages to **UniHome — Local Multi-Ecosystem Smart Home / 全屋多生态本地统一控制**.

### Fixed
- **VRF Child AC `~490 ms` Latency (`latency_store.py`, `cloud/api.py`, `miio_lan/transport.py`, `central_mips/transport.py`)**:
  - Purged stale `miio_lan` / `central_mips` latency seeds `>= 200.0 ms`, prevented `pid=17` devices without `blt.`/`0000C8xx` signatures from being misclassified as `mesh`, expanded child gateway detection to `aqara.gateway.`/`xiaomi.gateway.`/`xiaomi.router.`, tracked child `uplink_seen` push frames immediately after startup/registration, fed keepalive RTT into the EWMA, and isolated child RS-485 bus poll RTTs from parent controller RTT in `CentralMipsTransport`.

## [0.2.1] - 2026-12-07

### Added
- **Sibling Repository Improvements Absorbed**:
  - **ZhongHong Local (`v0.1.4`)**: FIFO deque command ACK queue with tuple keys, TCP socket write lock, heartbeat head disambiguation (`0x12 0x34`), `UnitFault` (`ST_FAULT`) decoding, and lazy package exports.
  - **ESPHome Xiaomi Mesh (`v0.9.0`)**: Multi-proxy pool tuning, supervisor conflict detection, and complete 13-language service/issue localization.
  - **XiaomiHub (`v0.3.3`)**: Signed 64-bit TLV integer decode checks, chunked zero-copy `LinkClient` frame decoding for broadcast batches, and clean `BYE` failover to MQTT without false errors.
  - **Haier (`v1.4.0` + local uSS)**: Electric storage water heater parity (`scourTargetTemp` / `heatingMode` power-on sequencing), `gk0gxp009` matching, and `running_mode` (`EPP 0x5D04`) encoding.
- **MIoT App Parity, Registry Hygiene & Frontend Card Polish**:
  - Expanded app-parity entity descriptions, `clean_spec_label` normalization, `CONFIG_SCHEMA`, and safe superseded entity-registry orphan pruning (`entity.py`).
  - Offloaded secondary root actions into `root-view.js` while keeping first-load `PANEL_FILES` under budget (`149,039 B` raw / `52,522 B` gzip-9), adding doorbell/cateye camera & battery cards, occupancy sensor/lux pairing, scaled router throughput tiles, and `overscroll-behavior: contain` on device modals aligned with Modern Web Guidance.

### Changed
- **Link Health Error Accounting (`central_mips`, `cloud/mqtt_transport`, `unihome-panel.js`)**:
  - Deduplicated multi-property batch timeout counting in `CentralMipsTransport`, excluded routine broker session rotations from error totals in `CloudMqttTransport`, localized `esphome_mesh` as `ESPHome 蓝牙 Mesh`, and kept healthy connected rows free of inline historical error noise.
- **Router, Bus & Codec Fast Paths (`unihome/router/`, `unihome/core/`, `unihome/net/`)**:
  - Accelerated sorted candidate caching, metric window percentiles (`b < a` NaN-safe ordering), and zero-copy codec/wire helpers (`bench.gate`: `44 ok, 0 failed`).

### Fixed
- **Missing Core Config Flow Guard (`__init__.py`, `const.py`, `config_flow.py`)**:
  - Kept `UniHomeRuntime` and `CLOUD_REGIONS` resilient when `_lib/unihome` is absent (such as raw GitHub source archive installs) so Setup aborts cleanly with the localized `core_missing` guidance instead of raising `Invalid handler specified`.
- **Wi-Fi DTIM / Slow UART MIoT Latency (`unihome/transports/miio_lan/transport.py`)**:
  - Added `pop_op_rtt_ms` isolation for keepalive-backed devices, scaled Attempt 0 adaptive and DTIM idle timeouts past `250 ms` for UART devices (such as `dooya.curtain.m1`), and shared an answer future across idempotent retries so late replies resolve immediately.
- **Haier / Casarte Appliance Model & Category Resolution (`unihome/platforms/haier/`, `core/stack_adapter.py`, `entity.py`)**:
  - Parsed `productNameT`, `productCodeT`, and `deviceType` from Haier cloud `deviceinfos` instead of defaulting unknown models to `LHPA200-1.0HU1`, and added digital-model schema self-healing and stale entity cleanup so washers/dryers/fridges map directly to their native category URNs.

## [0.2.0] - 2026-12-07

### Added
- **ESPHome BLE Mesh v0.7 / v0.8 Integration Sync (`unihome/transports/esphome_mesh/`, `unihome/ble/`)**:
  - Added ESPHome BLE scanner state & `state_and_mode` feature flag support, server keepalive ping tuning, subscription watchdog self-heal, and clean disconnect cleanup.
  - Added `ConnectionBackoff`, `ProxyCircuitBreaker` / `ProxyHealth` snapshots, LRU GATT handle cache, stale `0x3E` connection-handle recovery, segment ACK scheduling, group unacknowledged multicast TX (`0xC000..0xFEFF`), top-2 ADV-TX proxy selection, and curtain `C5`/`uint8` rule support.
  - Added MiBeacon object decoders for `0x484E`, `0x5413`, `0x4C1D`, `0x1019` (`door_left_open`), plus extended button rotate/hold and CO2/occupancy zone properties.
- **HomePod / Siri / Assist & Ecosystem Bridges (`ai/voice.py`, `ai/voice_audit.py`, `ecosystems/bridges.py`, `ecosystems/matter_bridge.py`)**:
  - Streamlined Assist voice pipeline setup, one-click HomePod / Nest quick-add, voice readiness audits, and HomeKit / Matter Bridge inspection & onboarding.

### Changed
- **Router, Codecs & Crypto Performance (`unihome/router/`, `unihome/ble/`, `unihome/net/`)**:
  - Accelerated multi-path router candidate scoring and concurrent read/write scheduling (`bench.gate`: `44 ok / 0 failed`, `router.concurrent_get_per_s` up from `4,752` to `17,990/s`, `scale.500.rss_idle_mb` down from `76.2 MB` to `51 MB`).
  - Optimized MiBeacon v5, BTHome v2, and BLE Mesh decryption paths alongside 4-proxy 64-bit sliding replay deduplication (`100.0%` best-proxy accuracy, `0` false drops).
- **App-Parity Entities, Card Polish & UI Craftsmanship (`unihome/core/entities.py`, `device-view.js`, `unihome-panel.js`)**:
  - Expanded Mi Home / Haier app-parity entity descriptions (`water_heater`, `vacuum`, `lock`, `light`, sensors) while keeping first-load `PANEL_FILES` strictly within bundle limits (`150,966 B` raw / `52,812 B` gzip-9), aligning dialogs and accessibility states with Modern Web Guidance, and keeping all 13 HA service translation files in sync.
  - Updated `manifest.json` `after_dependencies` with `homekit` and `network`.

### Fixed
- **Light Hero Diagnostic Filtering (`device-view.js`, `entities.py`)**:
  - Filtered noisy diagnostic counters, idle `0 min` delay countdowns, and bound-remote MAC addresses out of Light Hero pills into the Diagnostics tab, while keeping background WebSocket status/device pushes active when dialogs are open.
- **Central Hub RTT Spike Guard, ESPHome Reconnect & HA Event Loop Hygiene**:
  - Added single-sample ping RTT spike damping in `CentralMipsTransport._on_ping_rtt` so transient CPU spikes do not skew smoothed link latency.
  - Handled `_populate_runtime` connection errors cleanly inside `EspHomeManager._on_connect` without leaking background task exceptions.
  - Unconditionally pre-warmed the XG3 Zigbee catalog off the HA event loop in `_preload_sync_resources`.

## [0.1.46] - 2026-12-06

### Fixed
- **Gateway Root (`gateway_root`) 3000 ms Latency Spike (`mqtt.py`, `mqtt_bridge.py`)**:
  - Wired local MQTT broker `PINGREQ/PINGRESP` RTT (`on_ping` / `ping()`) into `GatewayRootTransport.health.rtt_ms_ewma`, replacing initial op-seeded estimates so slow Zigbee reads no longer drag healthy broker link latency to 3s.
  - Fixed `pending_miio_targets` for `PropKey` reads and resolved `miio/command_ack` partial/error replies immediately instead of blocking for the full `get_timeout` (`3.0s`).
  - Added bounded `partial_grace` (`0.25s`) after first arrival on multi-key Zigbee reads, recorded true first-reply arrival RTT (`hit_ts - t0`) rather than timeout elapsed time, and expanded sleepy Zigbee detection (`lumi.remote`, `lumi.sen_ill`, `lumi.vibration`, `lumi.ctrl_86sw*`, `lumi.86sw*`, `lumi.button.*`, `lumi.knob.*`, `lumi.airrtc.*`).
- **Panel Card Polish & Switch Knob Alignment (`unihome-panel.js`)**:
  - Moved `.dev-more` in-flow inside `.dev .t .sub` so hover quick-settings buttons never overlap toggle switches or card controls, and added `@media (hover: none)` touch visibility.
  - Eliminated hover and background-update card jitter by using compositor-only `transform: scaleY(...)` on `.dev-edge-trk`, unifying `.dev` / `.dev.has-edge` padding, caching primitive path labels in `_devLeaf`, and updating `.badge.title` in-place via `ptKy` + `l.apply`.
  - Extended `box-sizing: border-box` to `::before`/`::after` and centered `.tog::after` and `.sw::before` switch knobs via `top: 50%; transform: translateY(-50%)`, and clamped active dimmable light readouts to `>= 1%`.
- **Energy View & Docs (`energy-view.js`, `docs/ui/`)**:
  - Restored normal display of utility account tails, provider names, and statistic IDs in the Energy page (removing the default-ON in-app privacy mask while retaining flat card styles), and hardened opaque redactions in README documentation screenshots.

## [0.1.45] - 2026-12-06

### Added
- **Haier All-Appliances & Dual-Heater Lock (`profiles.py`, `uss.py`, `haier/transport.py`, `haier_cloud.py`, `stack_adapter.py`)**:
  - Aligned `LHPA200-1.0HU1` operation modes to real hardware capabilities (`off`, `heat_pump`, `dual_heat`) synced across LAN uSS v2 and Cloud WSS.
  - Added persisted `dual_heater_lock` ("锁定禁止双源速热") switch with outbound write blocking and a 5s debounced inbound auto-off watchdog.
  - Extended dynamic MIoT URN synthesis & digital-model mapping across Haier appliance categories (`climate`, electric/gas/heat-pump `water_heater`, `cover`, `washer`, `dryer`, `dishwasher`, `fridge`, `humidifier`/`dehumidifier`, `fan`, `air_purifier`, and `range_hood`).
- **Energy Privacy Mask (`energy-view.js`)**:
  - Added a default-ON one-click Privacy Mask toggle (`uh_energy_mask`) hiding masked account tails, utility organization names, card titles (`户号 #1..#N`), and energy statistic entity digit sequences.
- **Compact Sensor Status Strip & Quick Adjust (`unihome-panel.js`, `device-view.js`)**:
  - Grouped passive sensor/binary_sensor/event devices into a compact horizontal status strip (`.sens-strip` / `.sens-pill`) with active/alert highlighting, a direct `Settings` gear button, and a persisted `Cards` / `Compact` (`展开卡片` / `精简传感器`) toggle.
  - Updated pure sensor detail dialogs to open directly on the `Status & Logs` tab with one-click shortcuts to `Function Settings` and `General & Net`.
- **Local Gateway Device Support (`converters/semantics.py`, `converters/catalog.py`)**:
  - Expanded Zigbee and BLE device catalog entries and normalized multi-scale battery voltage decoders (`V` / `dV` / `mV`).

### Changed
- **Flat Uniform Cards & Core Bundle Split (`unihome-panel.js`, `root-view.js`, lazy views)**:
  - Flattened cards and lazy views to hairline borders and uniform `68px` single-row height using bottom-edge interactive sliders (`.dev-edge`) on dimmable lights & water heaters and single-row inline steppers (`.clim-inline`) on climate cards.
  - Offloaded secondary pages (`import`, `settings`, `keys`, `cloud`) into `root-view.js`, keeping core `PANEL_FILES` well inside bundle budgets (`148,863 B` raw / `52,081 B` gz9).
- **Codebase Cleanup & Present-Tense Docs**:
  - Consolidated duplicated helper utilities across backend/frontend modules and updated comments for clarity and consistency.

### Fixed
- **`miio_lan` Latency & Push Reliability (`miio_lan/transport.py`, `stack_adapter.py`)**:
  - Tracked per-device RTT with median (p50) transport aggregation so sleeping appliances do not skew overall LAN latency, and added a single awake follow-up 32-byte probe (`40ms` threshold) inside the already-awake radio window (zero extra Wi-Fi wakeups).
  - Refreshed `hdr_did`, `dev_stamp`, `stamp_base`, and `last_hello` from valid decrypted replies & uplinks (`HELLO_MAX_AGE = 300s`), isolated slow-UART `rpc_rtt_ms_ewma` for safe adaptive attempt-0 timeouts, implemented 32-byte `ping()`, enabled `max_inflight=2` pipelined chunk reads in HA options, and replaced permanent `sub_unsupported` lockout on transient `miIO.sub` timeouts with a 60s retry cooldown.
- **Haier uSS v2 Watchdog & Connection Stability (`uss.py`, `haier/transport.py`)**:
  - Lowered default keepalive interval to `9.0s` with cycle-time compensation and `SO_KEEPALIVE` (`configure_tcp_socket`) to stay ahead of the 17s `INFO_BIZ` hardware watchdog, and added fast `0.2s` silent reconnect on routine transient peer TCP recycles.
- **Gateway & Entity Throttling (`entity.py`, `shell.py`, `root.py`, `mqtt_bridge.py`, `runtime.py`)**:
  - Added `0.5s` trailing-edge coalescing for high-frequency numeric sensor state writes while keeping instant writes for controls, binary sensors, events, and availability changes.
  - Hardened custom Telnet login prompts, duplicate daemon launch guards, and BLE Mesh group `-30013` per-member fallback with empty `template_id` guards, and removed legacy `via_device` shims.
- **Panel UI Fixes (`device-view.js`, `view-utils.js`, `ecosystems-view.js`)**:
  - Formatted ISO-8601 BLE event timestamps in `Status & Logs`, removed duplicate water heater card temperature readouts, and matched `sensor` work-status entities for the water heater detail hero.

## [0.1.44] - 2026-12-06

### Fixed
- **Issue #70 — Water Heater Controls & Registry-Enabled Entity Sync**:
  - Added first-class `water_heater` device cards and detail hero controls (target temperature slider, step `-`/`+`, quick `40/45/50/55/60°C` presets, localized operation mode pills/selectors) with inline `renderControlRow` controls on primary views (no secondary-menu fallback).
  - Updated `EntityManager` (`entity.py`) and `runtime.py` so entities enabled in the HA entity registry (`disabled_by is None`) override spec `disabled` defaults, immediately trigger property polling/refresh on enablement (`entity_registry_updated`), and display localized `Unknown`/`未知` instead of `0` when a `number` entity's state is `unknown`.
- **Haier uSS v2 Digital Model & Transport Resilience**:
  - Added full 31-attribute `LHPA200_PROFILE` support plus `stop_alarm` action mapping for Haier electric water heaters.
  - Added `HaierCloudWsSession` and LAN-first / WSS-fallback routing, immediate reconnect on `hot_update_key` refresh, cleared stale error counters upon `up=True`, and replaced legacy `aiohttp` WS timeout kwargs causing `ClientWSTimeout` warnings.
- **Home Assistant `2026.9+` Compliance & Transport/Entity Reliability**:
  - Resolved blocking `import_module` inside the event loop, `mqtt` transport descriptor cleanup (`fileno` guard), MIoT spec/customize edge cases, platform entity edge cases, and diagnostic redaction coverage.

### Changed
- Raised minimum supported Home Assistant version to **`2026.9.0`** across `hacs.json` and `README.md`, adopted `2026.9+` native APIs directly, and removed pre-`2026.9` compatibility shims.
- Reorganized internal integration modules into cohesive subpackages (`ai`, `bridges`, `core`, `ecosystems`, `migration`, `ws`) and moved logs UI styles/rendering into `root-view.js` to keep core frontend bundle size well below budget.

## [0.1.43] - 2026-12-06

### Fixed & Added

* **ESPHome Native Tombstone Handover & Repeated Disable/Enable/Disable Fix (`esphome_bridge.py`)**:
  - Replaced `*_esphome_backup` entity renaming with HA Core's native `async_remove()` (`deleted_entities`) handover when taking over disabled official ESPHome entities, preserving continuous Recorder history and eliminating `Cannot migrate history ... because the new entity_id is already in use` warnings.
  - Cleared per-node in-memory bridge entity caches (`_entities_by_node`, `_entities_by_key`, `_update_entities`, `_added_uids`) and `hass.states` during `_cleanup_stale_duplicate_entities()`, ensuring repeated official ESPHome `disable -> re-enable -> disable` cycles always recreate and seamlessly re-adopt exact original entity IDs without `_2` suffixes.
* **ESPHome `climate`, `cover`, `fan`, `lock`, `text`, and `water_heater` Entity Bridges (`esphome_bridge.py`, `manager.py`, platform setups)**:
  - Added full ESPHome Native API entity bridging for `ClimateInfo`/`ClimateState` (including custom `external_components` `climate:` platforms such as `noritz_waterheater`), `CoverInfo`, `FanInfo`, `LockInfo`, `TextInfo`, and `WaterHeaterInfo`, with `esphome=True` enabled across all corresponding HA platform setups.

## [0.1.42] - 2026-12-06

### Fixed

* **Haier uSS v2 Persistent Connection & Push-First Routing (`uss.py`, `transport.py`, `zhonghong/transport.py`, `aqara/lan.py`, `runtime.py`, `latency_store.py`)**:
  - Added `HaierUssSession` maintaining a persistent TCP `56800` socket (`TCP_NODELAY=1`) with immediate post-handshake `0x06 6D01` push subscriptions, periodic `4D01` keepalive (`12s`, beating the device's `17s` `INFO_BIZ` idle watchdog), and lightweight `INFO_HEARTBEAT` (`0xEA64` / `0xEA65`) LAN RTT probes.
  - Upgraded `HaierLanTransport` to push-first (`supports_push=True` / `has_push()`, cached sub-millisecond reads, single-hop persistent writes with optimistic confirmation/refusal rollback) and removed double TCP sessions on fallback `uss` writes.
  - Fixed `UniHomeRuntime.async_poll_once()` so push-capable `MIIO_LAN` transports (ZhongHong/Aqara) no longer mask sibling non-push `MIIO_LAN` devices, added `has_push()` to ZhongHong and Aqara LAN transports, and pruned stale `>= 500ms` persisted Haier latency seeds on startup.

## [0.1.41] - 2026-12-06

### Fixed & Updated

* **Haier uSS Passive-First Fast Reads & Platform Path Health Labels (`uss.py`, `transport.py`, `runtime.py`, `unihome-panel.js`)**:
  - Updated `uss_read_status()` to accept the appliance's immediate post-handshake `0x06` `6D01` status push right away (falling back to active `4D01` query only after `0.5s` if silent) and smoothed `HaierLanTransport` RTT EWMA (`alpha=0.3`), dropping warm LAN latency from `~1.8s` to `~200ms`.
  - Added `instance_id` labeling (`haier`, `zhonghong`, `aqara`) in `UniHomeRuntime.transport_rows()` and localized `_pathLabel()` so the overview card renders `海尔本地直连`, `中弘空调网关`, and `绿米局域网` clearly alongside Xiaomi transports.
* **Documentation & Real Redacted Screenshots (`README.md`, `info.md`, `docs/ui/*.png`)**:
  - Rewrote bilingual Chinese/English GitHub documentation with up-to-date feature coverage and real Home Assistant panel screenshots with sensitive account/network identifiers redacted.

## [0.1.40] - 2026-12-06

### Added & Changed

* **Haier Local LAN Direct Control via uSS v2 (`unihome/platforms/haier/uss.py`, `profiles.py`, `transport.py`)**:
  - Implemented real Haier uSS v2 (`TCP 56800`: `0xEA60` handshake + AES-128-CBC biz-data framing with `MD5(localKey)` + EPP `0xFFFF` stuffing/checksums), `UDISCOVERY_UWT` (`UDP 7083`), and Mainland China uSDK `devLocalkey` MQTT/TLS client (`gw.haier.net`, `39.107.46.61:56262`).
  - Added hardware-verified `6D01` telemetry decoding (`current_temp`, `target_temp`, `odd_hot_water`, `ambient_temp`, `energy_kwh`, `power_w`, `heating`, `defrost`, `dual_heater`, `work_status`, `mode`, `power`) and `5Dxx` single-attribute control (`5D00`/`5D01`/`5D04`/`5D05`) for `LHPA200-1.0HU1`, alongside auto-detection preserving backward compatibility with `uhome_json`.
* **Code Cleanup, Deduplication, Bundle Compression & Runtime Optimization**:
  - Compressed `xg3_devices.json` (`445 KB`) to `xg3_devices.json.gz` (`43.3 KB`, `-90.3%`) and minified bundled customize/spec JSON tables (`-59.4%` total data footprint).
  - Deduplicated shared helpers and eliminated dead code/unused imports across core, router, transports, HA integration backend (`make_platform_setup`, shared WS/esphome/cloud/notify helpers, zero-alloc single-entity `_notify` fast path), and frontend JS views (`esc` helper consolidation, hoisted `Set`s, cached layout refs, core gzip-9 kept at `52,783 B`).
  - Standardized all repository comments and docstrings to concise present-tense descriptions and passed all lint, pytest, and `bench.gate` checks.

## [0.1.39] - 2026-12-06

### Fixed & Improved

* **Grid Energy Panel Card Layout & Progressive Disclosure (`custom_components/unihome/frontend/energy-view.js`)**:
  - Fixed CSS grid column overlap and horizontal card overflow on time-of-use price rows (`峰/平/谷/尖`) by locking `.kv-rows .kv` to `grid-template-columns: auto minmax(0,1fr)` with `overflow: hidden` on cards and rendering TOU prices in a balanced 2-column `.eng-tou-grid` pill layout.
  - Collapsed static per-account metadata (utility org, tariff plan, tier/TOU rate table, linked HA sensor chips, and long HA Energy statistic IDs) and the synced 95598/CSG account & tariff configuration form behind native `<details class="eng-fold">` sections while keeping real-time usage/cost KPIs, balance, latest day, monthly projection, and `Sync now` immediately visible (auto-expanding config when empty, editing, or on error).

## [0.1.38] - 2026-12-06

### Fixed

* **Non-blocking Bundled Product-Name Cache (`catalog.py`, `product_names.py`, `runtime.py`, `__init__.py`, `stack_adapter.py`)**:
  - Kept bundled product names loaded across idle `_trim_all_caches()` / `clear_market_index_cache()` cycles instead of calling `clear_product_names_cache()` and forcing subsequent synchronous `@callback` WebSocket handlers (`unihome/devices`, `unihome/filters_get`) to re-open `product_names.json.gz` on Home Assistant's event loop (`Detected blocking call to open ... product_names.json.gz`, Hassbian `#133`).
  - Added `allow_io` / `is_product_names_cached()` guards and background executor preload fallback in `UniHomeRuntime` and `async_setup_entry` (`_util.run_blocking`) so compressed product-name I/O never executes on the event loop thread.

## [0.1.37] - 2026-12-06

### Fixed

* **ESPHome Seamless Entity ID Takeover (`custom_components/unihome/esphome_bridge.py`)**:
  - Deferred UniHome ESPHome entity creation until a newly disabled official `esphome` ConfigEntry finishes unloading (`loaded` / `unload_in_progress` -> `not_loaded` in `ConfigEntries.async_set_disabled_by`) instead of colliding synchronously mid-unload and creating `*_2` entities (Hassbian `#131`).
  - Recognized inactive official `esphome` entities whose `config_entry_id` is disabled even before `entity_registry` propagates `disabled_by = CONFIG_ENTRY`, added separator-free node name matching (e.g. `"Noritz Controller"` -> `noritzcontroller`), `device_info` slug / direct `object_id` & `update` firmware entity adoption, and post-add `async_added_to_hass()` / async retry reclamation for any transient `*_2` suffix collisions.

## [0.1.36] - 2026-12-06

### Fixed & Improved (Multi-Lane Simulated Hardware & Protocol Audit)

* **GatewayRoot, Zigbee & Multimode Gateway 2 (`unihome/transports/gateway_root/`)**:
  - Added decoding for `_sync.ble_mesh_keep_alive`, `_sync.ble_keep_alive`, and `_sync.ble_mesh_offline` on `miio/report` & `central/report` (`mqtt_bridge.py`) so idle BLE Mesh subdevices enter `bridge.heard` at startup for local `can_reach(did)` routing and update `rssi`, while offline devices discard `heard`.
  - Added `central/report` subscription/routing and broader gateway model recognition (`is_gateway_model()` in `converters/mgl03.py` for `lumi.gateway.*`, `xiaomi.gateway.*`, `aqara.hub.*`, plus `gateway.mgl001` -> `multimode_gw2` in `root.py`).
  - Expanded bidirectional `zigbee_lumi` <-> MIoT-Spec-V2 bridging (`converters/zigbee.py`, `mqtt_bridge.py`) verified against `miot-spec.org` specs: `lumi.sensor_ht*` / `lumi.weather*` (including `0.3.85` hPa -> Pa scaling and exact `"lumi.weather"` sleepy classification), `lumi.sensor_wleak*` (`3.1.85` + dry-deduped events), `lumi.sensor_smoke*` / `lumi.sensor_natgas*`, multi-button/Opple wireless switches (`_wireless_switch_siid_map`), and legacy curtains (`lumi.curtain*` `1.1.85` position + `14.2.85` motor polarity + `14.4.85` status).
* **LAN Hubs & Legacy Protocols (`miio_lan`, `miio2miot`, `central_mips`, `aqara`, `haier`, `xiaoai`)**:
  - Completed `miio2miot.py` `set_template` and `action.<siid>.<aiid>` mappings (`MiioActionRule`) for legacy Yeelight, Zhimi, Philips, Chuangmi, Viomi, Chunmi, and Roborock models; updated `miio_lan/transport.py` to detect `-32601`/`-9999`/`-10000` and missing/nested error `result` responses so legacy devices fall back reliably to `get_prop`/legacy setters/actions over LAN; hardened `push.py` strict ints and `polling.py` unwatch races.
  - Updated standalone `xiaomi.gateway.hub1` / `central_mips` (`protocol.py`, `transport.py`, `ssh_bridge.py`) to accept both `event_occured` and `event_occurred`, 2-segment topics, JSON-RPC wrapped `result`/`devList`, nested error codes, SSH timeout -> mTLS fallback, and `uh-askpass-*` temp-file cleanup on cancellation.
  - Fixed Aqara LAN stale pre-write cache echoes & invalid password handling (`lan.py`, `discovery.py`, `custom_components/unihome/aqara.py`), Haier LAN coalesced `_recv_buf` frame parsing & write error checks (`haier/transport.py`), and XiaoAI/Mina `ubus` bool/string JSON error checking & session cleanup (`voice/mina.py`, `voice/xiaoai_bridge.py`, `custom_components/unihome/xiaoai_bridge.py`).
* **MIoT Entity Builder & 18 HA Entity Platforms (`core/{entities,values}.py`, `converters.py`, `custom_components/unihome/*.py`)**:
  - Hardened `values.py` (`OverflowError` on huge ints, `step > 0` check, `safe_float()`, `safe_bool()`), and fixed real-spec bugs across `cover` (exact `motor-control`, `*Jog` exclusion, fan head exclusion, read-only `current-position`), `climate` (bath heater `Idle`/`Off`/`Stop` HVAC off synthesis & numeric `fan-level` release), `fan` (numeric `fan-level` speed promotion & `step=0`/float string safety), `light` (percentage color-temp vs Kelvin/mireds & `#RRGGBB`/`bool` RGB guards), `vacuum` (`Back Sweeping` vs standalone `Back`, `Off`/`Go Home`, writable `status`, mode suction speed), `humidifier`, `water_heater`, `lock`, `media_player`, `camera`, `number`, `switch`, `sensor`, and `alarm_control_panel`.
* **Router, Cloud, BLE & ESPHome (`router/`, `transports/cloud/`, `ble/`, `platforms/esphome/`, `transports/xiaomihub/`)**:
  - Updated `TransportRouter._action_error_code()` (`router.py`) to inspect inner dict/list error codes (like `-10006`) even when outer `code` is `0`/`1`.
  - Hardened `CloudApi` / `CloudMqttTransport` (`action()` list unwrap, stringified/ms IDs & `updateTime`, suffix-less `properties_changed` & list events, `fold_split_devices` key normalization).
  - Fixed `cgllc.motion.cgpr1` (`2691`) hex battery parsing & `BLEMathConv` rounding (`ble/catalog.py`), `0x0010`/`0x3003` toothbrush actions & finite float checks (`ble/objects.py`), and battery-swap `frmCnt=0/1` recovery (`ble/adapter.py`).
  - Fixed `EspHomeManager` late `set_ble_adv_callback`, missing RSSI/address fields, and reconnect unsubscribe leaks, `EspHomeHaBridge` duplicate entity prevention, and `XiaomiHubTransport._run()` / `LinkedXiaomiHubTransport._fb_avail()` disconnects.

## [0.1.35] - 2026-12-05

### Added

* **Localized product names (`产品名`) across Import Filters, Device Info, and Customizes catalog**:
  - Added bundled compressed product-name catalog (`unihome/core/customizes/data/product_names.json.gz`, synced via `scripts/sync_product_names.py`) covering 1,000+ Xiaomi/MIoT models, Xiaomi Gateway 3 models, and built-in ecosystems (`zhonghong.vrf.*`, `sgcc.*`, `csg.*`), plus on-demand Mi Home Baike caching (`unihome/core/customizes/product_names.py`, `runtime.py`).
  - `Advanced → Import Filters → Models` (`filters.py`, `ws_panel.py`, `unihome-panel.js`) now displays human-readable product names with automatic suffix disambiguation (`Name (suffix)`) and hover tooltips showing raw technical model IDs, while preserving model IDs as filter storage keys.
  - Updated `Customizes` loaded/market search (`catalog.py`, `ws_panel.py`), `BLE/Mesh Keys` (`unihome-panel.js`), `Device Info` (`device-view.js`, `device_payload.model_name`), and HA `DeviceInfo.model` to surface product names cleanly.

### Improved & Fixed

* **Zigbee door/window sensor 1-hour (`SILENCE_NO_HISTORY_S = 3600s`) stability follow-up**:
  - Clarified and verified that the `0.1.32` 1-hour closed->open flip was triggered by `ReadScheduler.check_silence()` (`SILENCE_NO_HISTORY_S = 3600s` when `< 3` push events had been recorded) falling through `-4001` into `0.1.32`'s unscoped `lumi.*` `(2, 1)` cloud `updateTime > 90s` bug (resolved since `v0.1.33`/`v0.1.34`).
  - Also bridged hourly `zigbee/send` `8.0.2008` battery voltage reports (`-> (3, 1)`) for MIoT-enabled `lumi.sensor_magnet*` / `lumi.magnet.*` sensors in `MqttBridge._handle_zigbee_item` (`mqtt_bridge.py`) and added explicit 3,600s silence + hourly `cmd="heartbeat"` regression coverage (`test_r29_v0135_product_names_and_magnet_1h.py`).

## [0.1.34] - 2026-12-05

### Fixed

* **Legacy Lumi Zigbee outlet/switch local control on rooted `mgl03` gateways (Hassbian `#126` follow-up)**:
  - Added bidirectional MIoT-Spec-V2 ↔ legacy Lumi resource bridging in `unihome/transports/gateway_root/converters/zigbee.py` (`lumi_miot_prop_map()`, `decode_miot_lumi_val()`, `encode_set()`, `encode_get()`) and `MqttBridge._handle_zigbee_item` (`mqtt_bridge.py`) covering `lumi.plug*`, `lumi.ctrl_86plug*`, `lumi.ctrl_neutral*`, `lumi.ctrl_ln*`, `lumi.switch.b1*/b2*/l3*/n3*`, `lumi.relay.c2acn01`, and `lumi.light.*`: writes/reads to MIoT keys such as `(2, 1)` switch, `(2, 3)` default power-on state, `(3, 1)` indicator LED / channel 2, and detached switch modes translate cleanly to `zigbee/recv` `params` (`4.1.85`, `8.0.2030`, `8.0.2032`, `4.10.85`, etc.), while inbound `zigbee/send` reports (`0.12.85` W, `4.1.85`, `8.0.2030`) update MIoT props directly.
  - Added local `GatewayRootTransport.call_action` `toggle` handling (`aiid=1`) for bridged `zigbee_lumi` outlets/switches so `开关状态切换` works locally over `gateway_root` instead of timing out.
  - Backfilled resolved `spec.type` URNs from `Hub.on_spec` onto `GatewayRootTransport.bridge.devices` in `unihome/stack.py` (`_on_hub_spec`), ensuring legacy devices whose `/home/device_list` entry lacked a `urn` (such as `lumi.sensor_magnet.*` and `lumi.plug.v1`) always activate local MIoT ↔ Lumi bridging.

## [0.1.33] - 2026-12-05

### Fixed

* **Zigbee door/window sensors falsely flipping to "open" after ~5 minutes (Hassbian `#126`)**:
  - **Cloud `prop_get` PIR workaround scoping (`cloud/{api,http_transport,legacy,oauth}.py`)**: Added `is_lumi_motion_model()` and `CloudApi.register_device_models()` so the `ha_xiaomi_home #1167` stuck-True `siid=2, piid=1` `updateTime > 90s` reset only targets actual PIR motion sensors (`lumi.sensor_motion*` / `lumi.motion.*`, excluding mmWave presence `lumi.motion.ac01`). Previously it matched every `lumi.*` DID, so when `v0.1.30`'s `gateway_root` `-4001` cloud fallthrough read a closed door/window sensor (`contact-state = True`) during the 5-minute silence check, it was flipped to `False` (Open) — and likewise risked corrupting `siid=2, piid=1` on Zigbee switches, plugs, leak, smoke, and gas sensors.
  - **Local `gateway_root` gating & push bridging (`mqtt_bridge.py`)**: Tracked in-flight UniHome `miio/command` request IDs in `MqttBridge.pending_miio_ids` so foreign `miio/command_ack` internal `basic_app` poll replies (`result: [{"value": 0}]`) for sleepy `lumi.*` Zigbee devices are ignored; ignored non-`properties_changed` RPC `result` payloads for `lumi.*` on `miio/report`; bridged legacy `lumi.sensor_magnet*` / `lumi.magnet.*` `zigbee/send` `3.1.85` reports (`0` closed / `1` open) to MIoT `(2, 1)` (`True` closed / `False` open) when a MIoT URN is present; expanded `_is_sleepy_zigbee()` (`lumi.sen_ill.*`, `lumi.flood.*`, `lumi.airmonitor.*`, `lumi.lock.*`, `lumi.smoke.*`, `lumi.natgas.*`, `lumi.cube.*`); and added `DEBUG` `gateway_root rx [topic] ...` packet logging.
* **IEEE-754 float32 sensor noise (`24.700001 °C` -> `24.7 °C`)**:
  - Added `_clean_sensor_float()` in `sensor.py` (covering both live updates and restored states) and float32 display cleanup (`fmtF` / `fmtState`) in `unihome-panel.js` & `device-view.js`, while preserving small cumulative energy increments (`kWh`).
* **Xiaomi router entity cleanup & UI placement (`xiaomi.router.*`)**:
  - Skipped `virtual-service` and verbose `connected-device-list` / `connect-device-ids` / `device-inactive-config` properties in `unihome/core/entities.py`, defaulted router indicator lights & noisy roam events to disabled and diagnostic stats to `diagnostic`, and pruned removed legacy entities (and disabled legacy indicator/event entries) in `EntityManager` (`entity.py`).
  - Reclassified router models as `category: "gateway"` (`runtime.py`), moved routers out of room device grids into a collapsible `网络与路由` / `Routers` group on the Devices tab (`unihome-panel.js`), and added a `路由器节点` card under `Advanced → Hubs`.

## [0.1.32] - 2026-12-05

### Fixed

* **Standby secondary Xiaomi central hub router red error noise (Hassbian `#119`)**:
  - `config_flow.py` (`_is_standby_central_discovery`, `_central_from_discovery`, `async_step_zeroconf`) and `stack_adapter.py` (`DiscoveredCentralHubs`) now skip secondary/standby `_miot-central._tcp` router announcements (`ROLE_BACKUP` / `not prof.usable`) and prune stale non-manual standby hosts so secondary mesh routers (such as dual BE6500 Pro AP nodes) no longer accumulate failed `:18883` connections.
  - `runtime.py:transport_rows()` classifies an idle `0`-device secondary `central_mips` link as `"standby"` (clearing transient `ConnectionRefusedError` red error counters) whenever another `central_mips` primary hub is actively connected, while keeping real errors visible if no primary hub is up.
  - `unihome-panel.js` renders `"standby"` badges cleanly (`备机待命` / `備機待命` / `Standby`) without red error text, hides raw internal `central_mips#2` labels in favour of the hub IP, and syncs `i18n-zh-Hant.js` `keys_hint` for gateway-decrypted BLE Mesh devices.

## [0.1.31] - 2026-12-05

### Fixed

* **ESPHome disabled / parked `*_esphome_backup` `entity_id` reclaim (Hassbian `#118`)**:
  - Added startup/pre-connect `EspHomeHaBridge.reclaim_suffixed_entities()` plus safe `_2` fallback reclaim when the base `entity_id` is either free or held by a disabled/already-parked official `esphome` entry, while protecting distinct multi-node UniHome entities sharing a base name.
  - Fixed `_clean_hex_mac()` returning partial non-MAC hex substrings (such as `"noritzcontroller"` -> `"ce"`), added `.local`/`.lan` host stripping and `Name (slug)` entry title matching across `eco_payload.py` / `esphome_bridge.py`, and decoupled `new_entity_id` renames from metadata validation errors.
* **BLE Mesh (`linp.sensor_occupy.hb01`) `gateway_root` `3,000 ms` latency & Keys UX (Hassbian `#118`)**:
  - Wired `xg3_devices` converter catalog lookup into `GatewayRootTransport._is_mesh_subdevice()`, `_is_ble()`, and `gateway_root/__init__.py:_is_mesh_or_ble_device()` so Mesh subdevices missing `:0000C8xx` URNs still take the sub-ms push-cache path without waiting on `miio/command` timeouts.
  - Added `infer_device_protocol()` in `cloud/api.py` and re-inferred empty `protocol` fields in `CloudAccountManager.devices()` for saved cloud snapshots, automatically stripping stale `gateway_root >= 2500 ms` timeout seeds in `latency_store.py`.
  - Clarified in `Advanced → Keys` (`i18n.js` / `unihome-panel.js`) that gateway-paired BLE Mesh devices are decrypted automatically by the gateway and only passive direct BLE broadcast sensors require manual/cloud `bindkey`s.

### Performance & Resource Optimizations

* **Frontend incremental card & section reuse (`unihome-panel.js`, `mdi-icons.js`)**: Memoized per-device card leaves, room grouping, scene discovery, and untouched room `<section>` subtrees; dropped 500-device single-push and HA state-change repaints from `500` cards to `1` card (`0.77 ms` push / `0.22 ms` HA state), stripped oversized `choices`/`vrange` caches from `localStorage` persistence, and trimmed core gzip-9 bundle size to `52,265 B`.
* **HA setup, ecosystems & runtime (`runtime.py`, `entity.py`, `cloud.py`, `eco_collect.py`, `updater.py`)**: Deferred ESPHome CLI version checks off the blocking startup path (`async_setup_entry`), increased ESPHome version cache TTL to `1800 s`, added static `EntityManager._row_tpl_cache`, fused `eco_collect` device registry scans into a single pass, and avoided loading `ble.adapter` during `KeyProvider` creation.
* **Core, router, daemon & transports (`hub.py`, `router.py`, `apply.py`, `catalog.py`, `daemon/app.py`, `daemon/bridge.py`, `mqtt.py`, `ble/__init__.py`)**: Added O(1) `Hub.children()` index, cached router `pop_op_rtt_ms` and stats-quad lookups, unhedged closure-free `_route()` fast path, PEP 562 lazy imports across `unihome.ble`, `gateway_root`, and `unihome.daemon.app`, precomputed daemon MQTT state topics, zero MQTT keepalive wakeups when `keepalive <= 0`, and bitmask ranking in market catalog search.

## [0.1.30] - 2026-12-05

### Fixed

* **ESPHome disabled `entity_id` inheritance (HA 2026.12 v3 unique IDs & Unicode names)**:
  - `sync_esphome_specs()` now extracts node MAC addresses from official `esphome` config entries (`unique_id` / `device_registry`), and `EspHomeHaBridge` matches HA 2026.12 slash-separated v3 `unique_id` (`{mac}/{device_id}/{kind}/{name}`), v1/v2 dash IDs, and UTF-8 / Chinese entity names (`_norm_esp_name`).
  - When UniHome entities already existed under a suffixed `_2` `entity_id` before disabling the official `esphome` entry (including live entry-disable events), UniHome now parks the disabled official entity onto `*_esphome_backup` and renames the UniHome entity in-place back to the original `entity_id`.
* **Rooted multimode gateway (`gateway_root`) 3,000 ms latency & cross-hub Mesh claim**:
  - `MqttBridge` now subscribes to `miio/command_ack` so `mgl03` `set_properties` acknowledgements resolve immediately without leaking `None` values onto `PROP`.
  - Push-only `ble`, `ble_mesh` subdevices, and sleepy Zigbee sensors on `gateway_root` are served directly from the local push cache (`0.2 ms` `pop_op_rtt_ms`, returning `-4001` on miss so `TransportRouter` falls through cleanly instead of blocking `get_timeout = 3.0 s` and recording a 3,001 ms local read).
  - Cross-parent BLE Mesh devices (`parent_did != gateway_did`) are no longer claimed by `gateway_root.can_reach()` until the rooted gateway actually receives an MQTT report for them.
* **Mobile webview layout (`unihome-panel.js` & `device-view.js`)**:
  - **Advanced → BLE / Mesh Keys**: Bindkey input + Save button now wrap onto a clean full-width row beneath device metadata on narrow viewports with zero text overlap.
  - **Advanced → Paths (`每台设备的链路`)**: Expanded/collapsed device rows now keep full-width device names on line 1 and wrap the active path pill + local/cloud badge neatly onto line 2 without crushing names to 1 character.
  - Hid inline sparklines on `< 640px` / `< 600px` mobile rows (`链路健康` and device detail `通用与网络` path rows) while keeping the core frontend bundle gzip-9 well below 52.9 KB.

## [0.1.29] - 2026-12-05

### Fixed

* **Mi Cloud energy statistics stayed `unknown` (#68)**: `_schedule_memory_trim()` no longer cancels the pending `/v2/user/statistics` poll timer, so `power_cost_today` / `power_cost_month` on `chuangmi.plug.212a01` and `lumi.acpartner.mcn02` populate after startup and keep refreshing every 15 minutes.
* **`chuangmi.plug.212a01` energy rounded to 0 and not refreshed (#69)**:
  - Cumulative energy (`5.1`) now keeps 6 decimals (`raw × 6 / 1,000,000`), so small readings such as `0.0006 kWh` are no longer rounded to `0`.
  - Background polling now re-reads cumulative-energy (`power-consumption`) properties whose cached value has not been refreshed by a push or read within the poll interval, even when the device's other properties are still pushing; it reuses the existing poll interval, concurrency limit and failure backoff.
  - Values read by background polling now notify the matching HA entities, so they update without waiting for a push.

## [0.1.28] - 2026-12-05

### Fixed & Added

* **Home Assistant 2026.12 Deprecation Warnings & PM2.5 Native Unit (#66 & Hassbian #110)**:
  - Replaced deprecated `dev_reg.devices.values()` / `ent_reg.entities.values()` mapping lookups and `DeviceEntry.config_entries` accesses across `eco_collect.py`, `migrate.py`, `migration.py`, `runtime.py`, and `esphome_bridge.py` with modern HA registry iterators and `config_entry_id` helpers.
  - Added `_normalize_ha_sensor_unit()` in `sensor.py` so `pm25` (including Zhimi/Mijia air purifiers and hoods with missing/legacy unit strings) and other typed sensors normalize `'µ'` to `'μg/m³'` and populate valid canonical HA units cleanly.
* **Xiaomi Gateway 3 / Miot Migration Parity (#67)**:
  - **Wireless Switch Click (`lumi.sensor_switch.v2`)**: Mapped legacy Zigbee `13.1.85` button actions (`single` / `double` / `hold`) and `miio/report` `event.click` / `event.double_click` / `event.long_click_press` to MIoT `(2, 1)` / `(2, 2)` / `(2, 3)` with 1s cross-channel deduplication in `MqttBridge._emit_event()` so each physical press triggers the HA `click` event entity cleanly without duplicates.
  - **Zigbee Battery Entities (`lumi.sensor_motion.v2`, `lumi.sensor_switch.v2`, `lumi.sensor_cube.aqgl01`, `lumi.weather.v1`)**: Fallback to `zigbee.entities_for()` when URN/spec is missing and append missing `battery` (`8.0.2008` `BatVoltConv` %) entities even when MIoT specs omit battery properties.
  - **Plug & AC Partner Metering (`chuangmi.plug.212a01`, `lumi.acpartner.mcn02`)**: Fixed double-scaling in `customizes/apply.py` when `spec_patches.json` transforms already normalize cumulative energy (`5.1`), kept `0.01` watt scaling on `electric_power` (`5.6`), and added Mi Cloud `/v2/user/statistics` support (`UniHomeCloudStatSensor`) exposing `power_cost_today` and `power_cost_month`.
  - **Gateway Online Diagnostic & Alarm Trigger (`lumi.gateway.mgl03`)**: Added live `gateway_mqtt` `connectivity` diagnostic binary sensor (`UniHomeGatewayConnectivity`) driven by `MqttBridge` connection state events, and wired `(3, 22)` trigger support into `mgl03` `alarm_control_panel` (`supported_features = 15`) with `Hub.set_props` validation passthrough.
* **Official ESPHome Migration Inheritance, BLE Proxy & BLE Mesh Local Routing**:
  - **ESPHome Entity ID Inheritance & Float32 Rounding (`esphome_bridge.py`, `ecosystems-view.js`)**: Automatically adopts disabled official `esphome` entity IDs (backing up the disabled IDs to `*_esphome_backup` and restoring them if official `esphome` is re-enabled), preserving names, icons, areas, aliases, and labels; rounds IEEE-754 `float32` sensor noise cleanly in both backend (`accuracy_decimals`) and frontend (`fmtEcoState()`).
  - **BLE Plant Sensors (`hhcc.plantmonitor.v1`) & Linptech BLE Mesh Presence (`linp.sensor_occupy.hb01`)**: `HaBluetoothSource.start()` replays cached `FE95`/`BTHOME` advertisements at boot and `runtime.py` prioritizes local `ble` paths over cloud; `gateway_root` seeds home-scoped BLE Mesh devices across multi-gateway homes and decodes `miio/report` `event_occured` / `event_occurred` frames.
* **State Grid (SGCC) Provincial Annual Tiered + TOU Tariffs & 24-Month History (`tariff.py`, `sgcc_hub.py`, `sgcc_sensor.py`, `energy-view.js`)**:
  - Added annual & monthly tiered + peak/valley/tip TOU tariff presets covering major provinces (Zhejiang, Jiangsu, Shanghai, Beijing, Shandong, Anhui, Hubei, Hunan, Sichuan, Hebei, Henan, Fujian, Guangdong) with automatic `province`/`org_name` matching and annual cumulative usage tracking.
  - Extended bill sync to fetch up to 2 years of history and exposed `monthly_history`, `monthly_usage`, `monthly_cost`, `year_usage`, `annual_tier`, and tier TOU prices on SGCC sensor attributes.
* **Mobile WebKit Wrapping/Overflow Fixes, iOS Safe Area & R22/R23 Performance Polish (`unihome-panel.js`, `ecosystems-view.js`, `energy-view.js`, `migration-view.js`, `ai-view.js`, `customizes-view.js`)**:
  - Fixed iOS `safe-area-inset-top` header overlap, stretched `.field` toggle switches, and mobile wrapping/horizontal overflow across all 18 panel views and subtabs (including single-column mobile Energy/Appliances/ESPHome/Migration cards, non-wrapping `.kv` labels, and action buttons).
  - Applied R22/R23 runtime, transport, AI/daemon, and frontend optimizations across the stack (core frontend bundle stays `< 52.9 KB` gzip-9), plus AI bulk allow/clear controls (`allow_all` / `allow_none`).

## [0.1.27] - 2026-12-05

### Fixed & Added

* **Optional Top Navigation Tab Hiding (`const.py`, `settings.py`, `settings_labels.py`, `ws_panel.py`, `runtime.py`, `unihome-panel.js`)**:
  - Added live **Panel navigation** toggles (`hide_energy_tab`, `hide_ecosystems_tab`, `hide_migrate_tab`, `hide_ai_tab`) under **Advanced → Settings** (in all 13 UI languages) so users who prefer a pure Mi Home or minimalist interface can hide unused top tabs (`能源` / `生态` / `迁移` / `AI`) without restarting UniHome, synced across desktop and mobile.
  - Guarded core `devices` and `advanced` navigation tabs so they always remain accessible and automatically redirected back to `devices` if the active view is hidden.
* **Migration Assistant Repeated-Click & Post-Restart Idempotency (`migrate_model.py`, `migrate_plan.py`, `migrate_match.py`, `migrate_offline.py`, `migration.py`, `ws_migration.py`, `migration-view.js`)**:
  - Fixed a bug where clicking **Apply Migration** multiple times (including across scans/HA restarts) could re-match already parked `*_migrated_backup` source entities and repeatedly stack `_migrated_backup` suffixes onto entity IDs.
  - Added `strip_migrated_backup_suffix` / `is_parked_backup_entity_id`, skipped already-parked backup entities during scan matching and apply handovers (while preserving existing `_migrated_backup` targets without adding further suffixes), normalized `next_parked_entity_id`, added a per-instance `asyncio.Lock` rejecting concurrent duplicate applies (`busy`), disabled the **Apply** button when no pending handovers remain, and added delete confirmation before removing rollback backups.

## [0.1.26] - 2026-12-04

### Fixed & Added

* **China Southern Power Grid (南方电网 / CSG) Support (#65) (`sgcc/csg_client.py`, `tariff.py`, `sgcc_hub.py`, `sgcc_sensor.py`, `ws_ecosystems.py`, `energy-view.js`)**:
  - Added full pure-HTTP China Southern Power Grid (`95598.csg.cn`) support covering **广东、广西、云南、贵州、海南、深圳**, with App/WeChat/Alipay QR scan login, SMS verification login, or direct `x-auth-token` session sync.
  - Added Guangdong seasonal tiered electricity tariffs (`gd_resident_summer` May–Oct, `gd_resident_winter` Nov–Apr), native HA Energy external statistics, and 6 native `Southern Power Grid (...)` HA sensors.
* **Gateway 3 Empty-URN `lumi.sensor_motion.v2` Motion Mapping (#64) (`gateway_root/mqtt_bridge.py`)**:
  - Mapped `3.1.85=1` / `0.3.85` / `8.0.2008` reports on identified `lumi.sensor_motion.v2` devices to standard MIoT occupancy properties and motion events even when `dev.urn` is empty, while keeping all other models unchanged.
* **iPhone Home Assistant App Blank Device Sheet Fix & Mobile/Desktop UI Beautification (`unihome-panel.js`, `device-view.js`)**:
  - Replaced iOS `WKWebView` modal top-layer `<dialog>.showModal()` with a fixed non-modal bottom sheet (`ios-sheet`) paired with a clickable `.dlg-scrim`, `flex: 1 1 auto` layout containers, explicit `85dvh` height, solid background/text fallbacks, disabled `backdrop-filter`/opacity-zero keyframe transitions on narrow screens, and forced synchronous layout paint so tapping any device in the iOS Home Assistant app renders reliably at any scroll depth.
  - Refreshed panel aesthetics with a translucent frosted-glass header/nav bar and an effortless mobile layout (single-row swipeable locality/room chips and clean 2-column device tiles with instant top-right controls), while fixing a row CSS border reset rule.
  - Memoized `_filteredDevices()` and `_homes()`, added the external room sensor pill and redacted diagnostic summary copy button to `device-view.js`, and wired clickable State Grid (SGCC) entity chips in `energy-view.js` to HA `hass-more-info`.
* **ESPHome Disabled-Entry Live Takeover, Live Entity Fallback & Stale Duplicate Cleanup (`eco_payload.py`, `esphome_bridge.py`, `platforms/esphome/manager.py`)**:
  - Kept disabled official `esphome` config entries in `sync_esphome_specs()` and subscribed to `SIGNAL_CONFIG_ENTRY_CHANGED` so disabling an official ESPHome entry triggers immediate UniHome persistent connection and entity registration without duplicate `source == "ignore"` entries.
  - Added `live_entities` streaming values to `EspHomeManager.snapshot_node()`, prioritized available official HA entities over stale `unavailable` UniHome devices in `build_ecosystems_payload()`, fell back to `live_entities` when HA states are unavailable, and pruned stale duplicate UniHome `esphome:{MAC}:*` registry entries when active official `esphome` owns the node.
* **Home Assistant `camera` Platform (`camera.py`, `const.py`, `core/entities.py`)**:
  - Added `Platform.CAMERA` / `camera.py` (25th HA platform), exposing MIoT camera stream/motion metadata without breaking golden `unique_id`s.
* **Daemon MQTT Discovery Parity (`unihome/daemon/bridge.py`)**:
  - Extended standalone daemon HA MQTT Discovery and round-trip state/command handling to `climate`, `fan`, `cover`, and `vacuum`.
* **Core & Router Hot-Path Speedups (`router/router.py`, `core/hub.py`, `core/spec.py`)**:
  - Cut per-call candidate selection cost (`router.candidates_us_6`) by ~4.9× and accelerated daemon startup and 50-device readiness.

## [0.1.25] - 2026-12-04

### Fixed & Added

* **External Room Temperature Sensor Binding for `climate` Entities (#62) (`display.py`, `climate.py`, `device-view.js`, `unihome-panel.js`)**:
  - Added per-entity `temp_sensor` display option on `climate` entities (`Display & Sensor Tuning`), allowing IR air-conditioner companions and thermostats without native indoor sensors to bind any Home Assistant `sensor.*` temperature entity as `current_temperature` (with live state tracking, automatic °C/°F conversion, and graceful fallback when unavailable or unbound).
* **Multi-Home Device Separation & Filtering (#63) (`runtime.py`, `unihome-panel.js`, `device-view.js`)**:
  - Exposed Mi Home `home` on panel device rows and Device Info dialogs; added multi-home filter chips (with scoped room/category/status counts), `Home · Room` section headers when viewing all homes so identically named rooms in separate homes stay distinct, and a home selector in the Paths view.
* **iOS Home Assistant App Device Dialog Tap & Modal Fix (`unihome-panel.js`, `device-view.js`)**:
  - Moved `container-type: inline-size` from `:host` onto `.uh-shell` so iOS Safari/WKWebView layout containment no longer traps top-layer `<dialog.dev-dlg>` rendering, normalized `Text` node click targets, added `touch-action: manipulation`, replaced `@starting-style` `opacity: 0` with keyframe entry animation, and added `.setAttribute("open", "")` / `:not(:modal)` fallbacks.
* **Local `miio_lan` Proxy Routing for Wi-Fi MIoT Gateway Sub-devices (`miio_lan/transport.py`, `miio_lan/push.py`, `miio_lan/__init__.py`, `stack.py`)**:
  - Added sub-device proxy registration (`add_subdevice`) for child devices under Wi-Fi MIoT gateways/controllers (e.g. VRF/central AC controllers such as `090615.gateway.vrfgw`), forwarding `get_properties`, `set_properties`, `action`, and `properties_changed` uplinks over local LAN via the parent gateway using the child `did` while isolating unsupported-child errors without affecting `lumi.gateway.*` or `xiaomi.router.*` gateways.

## [0.1.24] - 2026-12-04

### Fixed & Added

* **HA 2026.12 `DeviceInfo` Dataclass Deprecation Fixes (#61) (`runtime.py`, `scene.py`)**:
  - Updated `UniHomeRuntime._supports_via_device_id()` to inspect `dataclasses.is_dataclass` / `dataclasses.fields` before checking `__optional_keys__` or `__required_keys__`.
  - Replaced `dict(self.device_info(...))` unpacking in `async_register_device()` with `_device_info_kwargs()`, and switched `UniHomeScene._attr_device_info` to `DeviceInfo(...)`.
* **Native Home Assistant Sensors for State Grid / SGCC (`sgcc_sensor.py`, `sgcc_hub.py`, `sensor.py`)**:
  - Exposed 6 regular `sensor.*` entities per SGCC account (`balance`, `last_day_usage`, `month_usage`, `month_cost`, `month_estimate`, `tier`) under a dedicated `State Grid` HA device alongside HA Energy external statistics, refreshing automatically on manual or scheduled syncs.
* **ESPHome Duplicate-Entity Prevention (`esphome_bridge.py`)**:
  - Skipped creating duplicate UniHome ESPHome entities when the matched official Home Assistant `esphome` config entry is enabled (automatically taking over entity registration once the official entry is disabled or migrated, unless `esphome.duplicate_active` is explicitly enabled).
* **Panel Link Health Error Display (`unihome-panel.js`)**:
  - Calmed recovered links (`connected: true`): historical error counts remain visible in muted text with a full hover `title` tooltip instead of keeping loud inline red `gaierror` / `ClientConnectorDNSError` labels after reconnection.

## [0.1.23] - 2026-12-04

### Fixed

* **Cloud MQTT (`cloud_mqtt`) Coexistence & `rc=0x8e` Session Takeover Self-Healing (`cloud.py`, `cloud/__init__.py`, `mqtt_transport.py`)**:
  - Derived a dedicated per-install `mqtt_client_uuid` in `CloudAccountManager.cloud()` and forwarded it to `CloudMqttTransport` so `cloud_mqtt` no longer reuses an imported `xiaomi_home` `OAuthClient.device_id` (preventing mutual `0x8e` kick-off loops when coexisting with official `xiaomi_home`, while leaving `OAuthClient.device_id` intact for token refreshes).
  - Automatically rotated `CloudMqttTransport.client_uuid` / `client.client_id` upon MQTT v5 `DISCONNECT rc=0x8e` (`Session taken over`) so cloned setups recover cleanly on the next reconnect.

## [0.1.22] - 2026-12-04

### Fixed

* **Legacy Cloud Snapshot Folding & Per-Key Multi-Gang Switch Naming (`cloud.py`, `entity.py`, `api.py`)**:
  - Persisted folded Mi Home multi-gang key labels (`split_names`) in `snapshot_to_dict()` / `CloudAccountManager.devices()` and applied `fold_split_devices()` directly when restoring older `.storage/unihome.cloud_account` snapshots so `<did>.sN` and `miwifi.*` ghost rows disappear immediately on upgrade without requiring a manual cloud re-sync.
  - Guarded `CloudAccountManager.key_entries()` and `tokens()` against `<did>.sN` / `miwifi.*` rows (`is_ghost_cloud_did()`) so virtual split rows sharing the parent's MAC never overwrite the parent's BLE bindkey.
  - Mapped folded `split_names` onto multi-gang primary `switch` / `light` entities (matching Mi Home's per-button names automatically while preserving entity `unique_id`s).
* **Automatic Startup Pruning of Legacy Ghost Registry Entries (`migrate.py`, `__init__.py`)**:
  - Added `async_prune_ghost_registry_entries()` during integration setup to automatically remove historical `<did>.sN` and `miwifi.*` devices and orphaned entities from Home Assistant's device and entity registries on upgrade.
* **OpenSSL CA Fallback Hardening (`certs.py`)**:
  - Broadened `is_ca_cert()` to invoke OpenSSL CA-store verification whenever `cryptography.x509.load_pem_x509_certificate()` raises any parsing error on quirky Xiaomi root CA blocks (while still skipping parsed certificates that explicitly lack `BasicConstraints`).

## [0.1.21] - 2026-12-04

### Fixed

* **Xiaomi Central Hub CA Bundle & TLS Verification (`certs.py`, `account_providers.py`, `import_xh.py`)**:
  - Recognized `Mijia Root` and `MIOT CENTRAL GATEWAY` SHA-256 digests and added an OpenSSL `cert_store_stats()` fallback in `is_ca_cert()` so `Mijia Root`'s trailing ASN.1 `NULL` bytes no longer misclassify it as a leaf TOFU pin, retaining the full 2-cert CA bundle and matching `8883`/`18883` pins cleanly.
* **Cloud Sync, OAuth2 Flow Resilience & MQTTv5 (`api.py`, `oauth.py`, `legacy.py`, `account.py`, `cloud.py`, `mqtt_client.py`, `mqtt_transport.py`, `import_xh.py`, `login_flow.py`, `reauth.py`, `config_flow.py`)**:
  - Folded virtual `<did>.s<siid>` split devices into `split_names`, filtered `miwifi.*`, merged `share_home_list` + `get_dev_room_page` pagination + `home.dids`, added additive QR <-> OAuth same-user merge (`bindkeys`, `scenes`, `ip`/`mac`), guarded OAuth webhook/state mismatches without destroying pending flows, and enabled Cloud MQTT v5 with `on_auth_error` reauth triggers.
* **Local Transports & Transports Discovery (`stack.py`, `stack_adapter.py`, `central_mips/`, `gateway_root/`, `miio_lan/`, `ble/`, `xiaomihub/`)**:
  - Admitted token-only numeric-DID Wi-Fi devices (`ip=None`) for UDP 54321 discovery, upgraded `miio_lan` header/reply parsing to full 64-bit `>Q` DIDs, lowered default RPC batch to `10` with guarded fallback, and staggered `AdaptivePoller` / `ReadScheduler` bursts.
  - Fixed inverted `gateway_root` Zigbee topics (`zigbee/send` inbound / `zigbee/recv` outbound), multi-device Lumi heartbeats, `8.0.2102` offline status, Lumi mired/RGB encoding, and `.v1`/`.aq1` catalog aliases.
  - Wired `HaBluetoothSource` + `esphome` BLE advertisement callback, published `LinkedXiaomiHubTransport` initial snapshot props, deduplicated central hubs per host (`8883` vs `18883`), persisted connected fallback port, and surfaced uncertified discovered hubs as `waiting_certs`.
* **Router, Core & Ecosystems (`router.py`, `hub.py`, `spec.py`, `values.py`, `haier/`, `zhonghong/`, `aqara/`, `esphome/`, `sgcc_hub.py`, `ai_control.py`, `rules.py`, `ecosystems.py`, `diagnostics.py`, `daemon/mqtt.py`)**:
  - Keyed router push freshness per `(transport, did)` via `has_push(did)` (preventing 600s polling freezes), prevented permanent local-vs-local latency locks, scoped per-device stall cleanup, and reduced `metrics()` to single-pass `O(T*D)`.
  - Synthesized MIoT specs for Haier LAN devices, added ZhongHong TCP `0/1` gateway fallback + signed int8 negative room temps, fixed `sgcc_hub.py` statistic IDs, fixed ESPHome orphan duplicate devices, preserved pending AI rules on startup, and eliminated event-loop blocking I/O (`_shipped`/`miio2miot` retention, `xg3_catalog` preload, executor/TLS fixes).
* **Home Assistant Platforms, Base Classes & Lifecycle (`__init__.py`, `runtime.py`, `entity.py`, platforms, `migration.py`, `xiaoai_bridge.py`, `device_notices.py`)**:
  - Added `< 2026.8` `via_device` fallback + late parent-child linking, `clamp=True` step/int snapping for sliders (`light`, `water_heater`, `fan`), non-silent errors on read-only `lock`, full `miot_customizes` (`reverse_state`, `value_ratio`, `icon`, `button_actions` params, cover transforms), `migration.py` `_runtime_hints`, `UniHomeLinkStat` state-churn elimination, and `xiaoai_bridge` + WS command wiring.
* **Frontend Panel, WebSocket API & Compaction (`unihome-panel.js`, `i18n.js`, `mdi-icons.js`, `device-view.js`, `ecosystems-view.js`, `energy-view.js`, `websocket.py`, `ws_*.py`)**:
  - Fixed Hubs `"off"` tri-state toggles, preserved Device Dialog focus & CJK IME `isComposing` input, added `8883`/`18883` dual-port auto-probing in `ws_central_host_save`, corrected `xiaomihub` `"idle"` state, dynamically scoped import filters by Home, added OAuth cert guidance banner, and compacted the panel bundle to `< 156 KB` raw.

## [0.1.20] - 2026-12-04

### Fixed

* **Xiaomi OAuth2 `get_token` Error `96002: invalid request` & Auto-Webhook Callback (`oauth.py`, `login.py`, `cloud.py`, `ws_cloud.py`, `unihome-panel.js`)**:
  - Aligned `OAuthClient` and `LoginManager` strictly with Xiaomi's Home Assistant OAuth2 proxy contract (`ha.api.io.mi.com/app/v2/ha/oauth/get_token`): `ha.<32-hex>` `device_id`, device-bound `sha1("d=" + device_id)` `state`, integer `client_id` serialization, `http://homeassistant.local:8123/api/webhook/<id>` `redirect_uri`, and omitting `device_id` on `refresh_token` grants.
  - Registered an automatic Home Assistant GET webhook at `/api/webhook/<id>` during OAuth2 login so browsers that resolve `homeassistant.local:8123` complete authorization automatically without manual URL copy-pasting, while preserving the exact `?code=...` callback URL in the address bar when `homeassistant.local` is unreachable.

## [0.1.19] - 2026-12-04

### Fixed

* **Router Central Hub (BE6500Pro) Intermediate-CA TLS Verification (`certs.py`, `account_providers.py`, `central_mips/transport.py`)**:
  - Enabled `ssl.VERIFY_X509_PARTIAL_CHAIN` when verifying pinned CA certificates so router central hubs (such as Xiaomi BE6500Pro on Python 3.13/3.14) whose stored TOFU pin is an intermediate CA no longer fail with `SSLCertVerificationError`.
  - Updated `fetch_peer_ca` on Python 3.13+ (`get_unverified_chain`) to pin the exact leaf certificate whenever the hub omits `Mijia Root`, and deduplicated repeated `SSH fast-link failed` warnings on stock non-SSH routers.
* **Binary Sensor Class Defaults (`binary_sensor.py`)**: Added class-level defaults for `_motion_timeout` and `_clear_handle` on `UniHomeBinarySensor` so `__new__`-based restore tests pass cleanly in release CI.

## [0.1.18] - 2026-12-04

### Fixed

* **`UniHomeBinarySensor._on_push` Signature (`binary_sensor.py`)**: Aligned `UniHomeBinarySensor._on_push(kind, payload)` with `UniHomeEntity._on_push(kind, payload)` so live BLE/MIoT binary-sensor property pushes dispatch without `TypeError`.

## [0.1.17] - 2026-12-04

### Added

* **ZhongHong VRF Gateway Management Card & Automatic Room Mapping** (`unihome-panel.js`, `aqara.py`, `zhonghong/`):
  - Dedicated **中弘/中宏中央空调网关** card in **Hubs (`网关与中枢`)** with inline IP, UDP (`:43708`) / TCP (`:9999`), port, gateway address, enable toggle, live connection status, RTT (`ms`), and indoor unit count, plus `PATH_ZH` Chinese path labels (`中弘空调网关`).
  - Automatic room inference (`餐厅空调` -> `餐厅`, `主卧空调` -> `主卧`, etc.), entity `area_id` inheritance onto HA `device_registry`, and `manufacturer="ZhongHong"` metadata.
* **Panel Lazy-View Visual Polish & Full Chinese Localization** (`device-view.js`, `ecosystems-view.js`, `energy-view.js`, `ai-view.js`, `migration-view.js`, `customizes-view.js`):
  - Segmented Chinese pills for all 9 VRF/AC fan speeds (`自动`/`微风`/`低风`/`中低`/`中风`/`中高`/`高风`/`静音`/`强力`), HVAC/preset/swing modes, fault sensor status badges (`正常` / `故障`), crisp off-state climate card subtitles, `zh-Hans`/`zh-Hant` AI view resolution, `tabular-nums`, and dark-mode `oklab` surface contrast.

### Fixed

* **Lumi Motion Sensor (`lumi.sensor_motion.v2`) Local Routing, Auto-Reset & Cloud `updateTime` Guard (`#57`)**:
  - `gateway_root` now automatically seeds gateway + `parent_did` Zigbee child devices from the cloud device list, matches `.v1`/`.v2` Lumi sub-models in the XG3 catalog, and bridges legacy `3.1.85` / `0.3.85` / `8.0.2008` frames onto MIoT-Spec-V2 properties and `motion-detected` events.
  - Added `90s` motion auto-reset timers on Lumi PIR `UniHomeBinarySensor` entities and filtered stale Xiaomi Cloud `/miotspec/prop/get` `true` values (`ha_xiaomi_home #1167`) using `updateTime`.
* **HA 2027.8 Device Registry Compatibility (`#51`)**: Replaced deprecated `device_registry.async_get_device` calls with `async_get_device_by_identifier` scoped by `config_entry_id` (with backward-compatible fallback on HA 2024.7–2026.10).
* **Central Hub Certificate Preservation Across QR Login & Primary Error Reporting**:
  - Completing a QR (`legacy`) cloud login now preserves an existing OAuth `central_cert` (such as one imported from `xiaomi_home`) for the same Xiaomi `user_id` instead of overwriting it with `None`, and fallback port `18883` `ConnectionRefusedError` no longer masks primary port `8883` errors.
* **Transport, AI, WebSocket & Diagnostics Hardening**: Closed session/task leaks in `LoginManager`, `MiioLanTransport` DHCP re-homing, and `XiaomiHub` cancelled writes; hardened mDNS RR bounds, BLE `NaN`/empty-edata decoding, AI undo retries, WebSocket port/int validation, and diagnostics `<ip>:<port>` / `pass_token` redaction.

### Performance & Refactoring

* **O(1) Registry Index & Hot-Path Speedups** (`runtime.py`, `hub.py`, `router.py`, `entity.py`): `500`-device `devices_payload()` **3.92x faster** (`80.9 -> 20.7 ms`), `rooms()` **20.5x faster**, startup CPU **-54.3%**, unchanged property push fanout **3.31x faster**, and `TransportRouter.get_props` **1.7x faster**.
* **Systemic Codebase Deduplication**: Consolidated shared HA entity platform descriptors (`_platform_helpers.py`), ecosystem probe/config helpers, CLI/migration snapshot serializers, and MQTT v5 helpers (**-51.2%** duplicated lines across refactored modules).

## [0.1.16] - 2026-12-04

### Fixed

* **HACS Upgrade Bootstrap Isolation (`_bootstrap.py`)**: Always prioritize the bundled `custom_components/unihome/_lib` package at `sys.path[0]` and evict stale pre-loaded `unihome.*` modules so upgrading over an earlier `site-packages` / `/config/deps` install never raises `ModuleNotFoundError: No module named 'unihome.core.codes'`.
* **Docker Bridge / Cross-VLAN Central Hub Discovery & Port Auto-Fallback (`stack.py`, `central_mips/transport.py`)**: Automatically probe candidate Xiaomi Central Hub / Router LAN IPs (`:8883` and `:18883`) from the cloud device list when mDNS (`_miot-central._tcp`) multicast is unavailable, and always cross-try `8883` <-> `18883` even when a manual hub port was saved.
* **Switch State Persistence Across HA Restarts (`switch.py`, `entity.py`)**: Added `RestoreEntity` fallback to `UniHomeSwitch` so legacy/sleepy Zigbee 1.2 wall switches retain their last known `on`/`off` state immediately after a Home Assistant restart instead of showing `unknown` until the next physical toggle or report.

## [0.1.15] - 2026-12-04

### Added

* **Instant Panel First-Paint, Favorites & HA Scenes Strip** (`unihome-panel.js`, `device-view.js`):
  - Cached device-snapshot bootstrap (`uh_devs_v1`) renders the last known device grid immediately while the live WebSocket fetch completes in the background.
  - Pinned **Favorites** (`常用` / `Favorites`, `uh_favs_v1`) section at the top of the Devices view with a one-tap toggle in the device dialog header, horizontal Home Assistant `scene.*` quick-activate chips, optimistic `.pend` control feedback rings, and full Chinese path/unit localization (`PATH_ZH`, `直连`, `fmtUnit`).
* **Router Warm-Start Latency Seeds & Heavy-Property Throttling** (`router.py`, `latency_store.py`, `runtime.py`):
  - Persists healthy per-device/transport `p50` latency seeds in Home Assistant `.storage` (`unihome.latency_seeds`) so optimal local paths win immediately after an HA restart without cold-start re-probing.
  - Throttles heavy router (`xiaomi.router.*` keys `(2, 20)` / `(2, 24)`) and cached `diagnostic` `text` refreshes (`HEAVY_PROP_TTL_S = 300s`) during periodic polling.
* **BLE Object Properties (`piid >= 1000`), Standard Button Triggers & Voice Readiness Audit** (`services.py`, `device_trigger.py`, `voice_audit.py`, `diagnostics.py`):
  - Widened `unihome.get_property` / `set_property` `piid` validation to `1..65535` with automatic passive-BLE (`blt.*` / `piid >= 1000`) cache fallback instead of timing out on sleeping sensors.
  - Added canonical Home Assistant `button_short_press`, `button_double_press`, and `button_long_press` device automation triggers alongside MIoT spec event names.
  - Added `audit_voice_readiness` diagnostics to flag duplicate room+name pairs, placeholder names, room-prefixed names, generic multi-gang names, and HomeKit 150-accessory bridge budgets.
* **ZhongHong VRF AC Driver, Spoken Voice Replies & XiaoAI Bridge** (`platforms/zhonghong/`, `ai/voice.py`, `ai/xiaoai_bridge.py`):
  - Clean-room local UDP (`:43708`) and TCP (`:9999`) ZhongHong VRF gateway driver exposing Home Assistant `climate` and fault `sensor` entities per indoor unit with gateway auto-detection and 100 ms write pacing.
  - Spoken Assist pipeline answers on HomePod, Nest, and XiaoAI speakers with a non-LLM local fast path, plus an opt-in XiaoAI cloud-record bridge to UniHome AI.
* **Official Token Live Probe CLI** (`scripts/live_probe.py`):
  - Read-only diagnostic CLI (`summary`, `latency`, `cards`, `prop`) using official Home Assistant Long-Lived Access Tokens over REST/WebSocket.

### Performance & Stability

* **Push-First Hub State, Event-Driven Health & Cancellation Safety**:
  - Push-first `central_mips` state tracking with adaptive polling, event-driven transport health callbacks (`supervisor` idle wake-ups `1.25 -> 0.25/s`), and clean resource teardown when startup or reload is cancelled mid-connect across all transports.
  - Panel translation caching (`500`-device push `140 -> 3.4 ms`) and per-card DOM patching verified in headless Chrome with zero scroll drift across mid-page (`120` cards) and device-settings modal push storms.
  - Modularized `migrate_cmd`, `websocket`, and `ecosystems` into focused submodules while keeping legacy import paths intact.

## [0.1.14] - 2026-12-03

### Added

* **AI control, off by default** (`unihome/ai/`, `ai_control.py`, `websocket_ai.py`, panel `ai-view.js`):
  - Works with any OpenAI-compatible endpoint. Auto-detect browses loopback only (`127.0.0.1:8092/v1`, then `:11434/v1`, then `:1234/v1`); optional masked API key; model picked from `/v1/models`.
  - New **AI** page in the panel: describe what you want, preview the planned steps, then run them; confirm or reject risky steps; audit list with undo; plain-word rules that the model compiles into local rules you approve, which then run locally with loop guards; an optional steward mode; per-device "allow AI control" switches grouped by room. 13 languages.
  - HA conversation agent "UniHome AI" (added only once AI is on) and service `unihome.ai_command` (admin only, `dry_run`).
  - Safety: AI never unlocks a lock; locks, door/window/garage openers, valves, heaters, cooking appliances, alarm panels and cameras run only after a confirm in the panel; unknown fields, raw commands, reset/reboot actions and out-of-range values are rejected; keys and prompts are never logged.

### Security

* The `lan_direct` SSH relay on the central hub only accepts the SSH client's own address (it was reachable from the whole LAN).
* BTHome devices with a bindkey and Haier devices with a key drop plaintext frames, so nearby senders cannot fake their events.
* SSH fast-link host keys are kept in `<config>/.storage`; the SSH password is no longer in the `ssh` process environment; `ssh-rsa` is used only as a fallback for old hubs.
* Backups are restored and exported from HA by id only; `import_xh` validates the account id and imports certificate and key only as a pair; diagnostics redact more key names and passwords inside URLs.

### Fixed

* **Path Health**: a cloud "device offline" answer no longer counts as a path error or opens the device's circuit; cloud reads are batched per refresh with kept connections; a device that local paths reach asks the cloud at most once per 5 minutes; offline devices back off in the poll loop; cloud push shows "connecting" and always reconnects; hub ping time no longer includes our own queueing. Error types and reasons show in Path Health; nothing new is written to the HA log.
* White (color temperature) and dimmable lights no longer get color controls in the device dialog.
* Rolling back a migration no longer stops half way in real HA; State Grid syncs after an HA restart instead of waiting a full interval; a cancelled hub connect no longer leaves its SSH process running.
* Errors in lazily loaded panel pages show as a message instead of being lost.
* Works on the declared HA floor 2024.7 (fan flags, recorder statistics metadata).

### Performance

* Faster entity setup (one plan per spec shape, shared device info, cached name matching) and a router latency window kept in order instead of re-sorted per read.
* The panel loads UI languages, the root wizard and the AI page only when used; ESPHome OTA no longer blocks the event loop.

### Tests

* CI is green again (timing-dependent tests fixed); 93-100 % coverage on the modules added in 0.1.4-0.1.13; 3068 tests.

## [0.1.13] - 2026-12-03

### Fixed

* **Accurate `central_mips` Per-RPC Latency, Sleepy-BLE Timeout Guard & Push-Path Ranking (`central_mips/transport.py`, `router.py`, `runtime.py`)**:
  - Raised `TransportError` when `get_props` receives hub timeout codes across all requested keys (`-10006` / `-704042011` / `-704083036`) instead of recording 6s+ timeouts on sleeping BLE remotes as healthy latency, and tightened passive BLE (`blt.*` / `piid >= 1000`) read timeout to `1.2s`.
  - Measured per-RPC MQTT wire RTT inside `_request()` and exposed `pop_op_rtt_ms(did)` so `Router._attempt` records real single-call device RTT (~4–12 ms for Mesh switches/sensors, ~60–130 ms for routers) instead of summing serialized multi-property read batches + semaphore queue time.
  - Tuned `CentralMipsTransport` concurrency (`_inflight = Semaphore(16)` preserved in `_connect_once`, `_read_inflight = Semaphore(3)`, `runtime._init_sem = Semaphore(4)`) and deferred initial `B.DEVICES` announcements until `self.state = "connected"` and `_sync_subscriptions()` finish.
  - Prevented a slower `local_pushy` path (`central_mips`) from overtaking a `> 2x` faster healthy `local_usable` path (`xiaomihub`).
* **Localized Router Badge Explanations (`badge.py`, `runtime.py`)**:
  - Extracted localized `text_zh` / `text_en` from `Router.explain()` `reason` dicts in `normalize_explain()` / `route_badge()` instead of stringifying raw Python dicts.

## [0.1.12] - 2026-12-03

### Fixed & Improved

* **Low-Latency `central_mips` Device Refresh (`hub.py`, `runtime.py`, `central_mips/transport.py`)**:
  - Filtered `Hub.refresh()` property reads via `UniHomeRuntime._active_refresh_keys()` to skip HA-disabled entities/remote vendor registers instead of saturating per-device `_did_locks` with 20–40 unused registers.
  - Switched `Hub.refresh()` key batches to sequential execution and tuned `CentralMipsTransport` concurrency (`_inflight = Semaphore(16)`, `_read_inflight = Semaphore(6)`), eliminating artificial multi-second queueing delays during startup/reconnect refreshes.
* **Zero Scroll-Jump Panel & Dialog Rendering (`unihome-panel.js`)**:
  - Added `_lastHtml` equality short-circuiting across `_paint()` and `_paintDlg()`, ignored background `latency`/`status` pushes when already viewing populated `devices`, preserved `window` + scrollable ancestor `scrollTop` and `.dlg-body` / `.dev-tabs` scroll offsets across updates, removed `content-visibility:auto` height jumps on `.dev`, and switched focus restoration to `{ preventScroll: true }`.
* **Live 78-Card Type & State Polish (`unihome-panel.js`)**:
  - Fixed primary classification and compact card readouts across occupancy sensors (`有人`/`无人`), contact/leak/smoke sensors, routers (`路由器 · 台`), night lights (illuminance preference), multi-gang hallway switches, paired temp/humidity badges, and remote switch battery percentages.
* **Comprehensive Chinese Localization & Clutter Folding (`unihome-panel.js`, `device-view.js`, `customizes-view.js`, `migration-view.js`)**:
  - Localized transport path names (`米家中枢网关`, `本地中枢服务`, `局域网直连`, `米家云端推送`, `米家云端轮询`, `蓝牙直连`, `多模网关本地`), cloud regions, connection protocols, common entity names/states/select options (`无故障`, `回充待命`, `2 分钟`, `固件版本`, etc. while keeping raw `<option value>` keys intact), `customizes` badges (`内置规则`/`已定制`), and `migration` badges (`预演结果`).
  - Folded HA-disabled entities inside `<details class="dev-fold">` in `device-view.js` to keep active controls, settings, and live sensors clean and scannable.

## [0.1.11] - 2026-12-03

### Improved

* **Mi Home App–Benchmarked Device UI & Exquisite Craftsmanship (`device-view.js`, `unihome-panel.js`, `runtime.py`)**:
  - **Refined Dashboard Cards**: Replaced the bordered card gear circle with a whisper-quiet hover/focus `⋯` action button on clean cards while keeping whole-card tap-to-open and right-side quick controls intact.
  - **Category-Aware Mi Home Hero Stages**:
    - Lights feature a dynamic glowing orb synced to power/Kelvin/RGB, 4 Mi Home light scene cards (`日光` / `温馨` / `阅读` / `夜灯`), thick 34px tactile pill sliders with 60fps live fill progress, Kelvin spectrum track, 7 mood color swatches + custom color wheel, and dynamic effects.
    - Climate, fan, and humidifier devices display large tabular target dials with circular steppers and localized HVAC mode chips (`制冷`/`制热`/`除湿`/`送风`/`自动`); curtains animate dual-panel opening percentage visually with `0/25/50/100%` quick presets.
    - Multi-gang wall switches (`2–4` switches) render as tactile vertical Mi Home switch paddles; single switches, locks, vacuums, and plugs surface live sibling sensor metrics (`W`/`kWh`/`°C`/`%`); gateways and child devices link bidirectionally with one-tap navigation.
  - **General Settings (`通用设置`) & Full HA Registry Integration (`runtime.py`, `device-view.js`)**:
    - Edit device display name and room assignment directly inside the modal via HA's device & area registries (`runtime.py` syncs user-customized names & areas into `unihome/devices`), plus one-click **Enable in HA** (`config/entity_registry/update`) for disabled entities.
  - **Inset-Grouped Settings & Bento Sensor Grid**: Replaced cluttered rows with iOS/Mi Home–style grouped sections (`ios-group`), semantic tinted squircle icons, a 2-column Bento dashboard for live sensors, visual route topology (`device → path → HA`), `@starting-style` modal motion, and `8px` blurred backdrop.

## [0.1.10] - 2026-12-03

### Added

* **App-Style Device Detail & Advanced Settings Modal (`device-view.js`, `unihome-panel.js`, `entity.py`, `panel.py`)**:
  - Clicking any device card on the **Devices** tab (or its dedicated settings icon button, or from **Advanced → Paths**) now opens a persistent top-layer modal `<dialog>` (`closedby="any"` + cross-browser backdrop/Escape light-dismiss) with four tabs:
    - **Controls**: Interactive controls across Home Assistant domains, including light brightness, Kelvin color-temperature slider + presets (`2700K`/`4000K`/`5700K`), RGB color picker, light effects, climate HVAC/temp/fan/swing/preset controls, cover position/tilt, fan speed/oscillation, humidifier, vacuum commands & fan speed, lock/switch/select/number/button/text, and XiaoAI speaker TTS & command execution (`unihome.intelligent_speaker`), plus quick jump to native `hass-more-info`.
    - **Advanced Settings**: Interactive controls for all `entity_category: config` entities (power-on state, indicator LED, child lock, delay-off, sensitivity, etc.), including direct MIoT `set_property`/`call_action` fallback for HA-disabled entities when `siid`/`piid`/`aiid` metadata is present, plus display/sensor tuning (`unihome/display_set`), per-device spec refresh (`unihome/spec_refresh`), model customizes shortcut, and raw MIoT property/action debugger.
    - **Status & Diagnostics**: Live sensor, binary sensor, event, and diagnostic entity readouts with one-click HA history modal trigger.
    - **Link & Info**: Per-path latency sparklines, manual path pinning (`unihome/path_set`), DID copy, model `home.miot-spec.com` link, URN, firmware, protocol, IP/MAC, and BLE bindkey status.
  - Kept the rich modal implementation lazy-loaded in `device-view.js` (registered in `panel.py:_ASSET_FILES`) so core `PANEL_FILES` remains under 250 KiB (`255,408` bytes).

## [0.1.9] - 2026-12-03

### Fixed & Optimized

* **Automatic Cloud Standby & Fallback Restoration (`__init__.py`, `stack_adapter.py`, `websocket.py`, `cloud.py`)**:
  - Restored automatic `cloud_mqtt` and `cloud_http` standby connections whenever cloud transports are set to `"auto"` (`None`) or `"on"` (`True`) and a saved UniHome cloud session exists, ensuring local link outages fail over seamlessly to Xiaomi Cloud instead of losing device connectivity; explicit `"off"` (`enabled: False` on both) continues to isolate local-only entries.
  - Completing QR or OAuth cloud login in the UniHome Panel now promotes `entry.data["mode"]` from `local` to `cloud`, resets `MODE_LOCAL` transport disables back to `"auto"`, and reloads the stack cleanly; fixed concurrent `async_login_poll` / `async_oauth_submit` sync races.
* **Shared Utilities & Code Deduplication (`_util.py`, `entity.py`, `transports/_common.py`, `net/engine.py`, `cli/migrate_backup.py`)**:
  - Extracted shared HA integration helpers (`custom_components/unihome/_util.py`), 8 shared entity/platform setup & state helpers across `entity.py` and 14 HA platform modules, shared transport exclusion/health/socket/chunking helpers (`unihome/transports/_common.py`, `unihome/net/engine.py`, `unihome/net/backoff.py`), and shared CLI backup/table/JSON helpers (`unihome/cli/_common.py`, `unihome/cli/migrate_backup.py`).
* **Universal Transport Exclusion & Failover Hardening (`router.py`, `transports/`, `platforms/`)**:
  - Extended `set_excluded(excluded)` across `XiaomiHubTransport`, `LinkedXiaomiHubTransport`, `GatewayRootTransport`, `MqttBridge`, and `CloudHttpTransport` so all 6 transports consistently skip excluded DIDs.
  - Allowed `Router._explore()` to probe `HALF_OPEN` faster local paths so recovered local hubs automatically reclaim primary routing, fixed hedge pre-start cancellation slot release, bounded tracked router DIDs (`max_tracked_devices = 8192`) with LRU eviction, and deduplicated concurrent 401 OAuth/legacy token refreshes under lock.
* **CPU, Memory & Resource Leak Reduction (`runtime.py`, `bus.py`, `spec.py`, `frontend/`, `platforms/`, `daemon/`)**:
  - Replaced repeated `copy.deepcopy` in `merged_options` / `UniHomeRuntime.option()` with `fast_copy` + identity-guarded caching, switched `EventBus._subs` to copy-on-write tuples for zero-allocation `publish()`, pruned per-DID runtime/listener state on `async_drop_device()`, bounded BLE/spec caches, closed raw UDP/TCP/Telnet sockets & subprocesses on all error/cancel paths across transports and platforms, and cleared pending frontend timers/rAFs on disconnect.

## [0.1.8] - 2026-12-03

### Fixed

* **Complete Import-Filter Exclusion Across UI Counts, Views & Transport Subscriptions (`runtime.py`, `unihome-panel.js`, `transports/`)**:
  - Excluded devices (`self.excluded`) are now omitted from runtime `counts()` (top KPI device/online/offline counts), per-transport `transport_rows()` device counts, and active `rooms()`, so `73 / 76` included devices accurately display as `73` everywhere.
  - `async_apply_filters()` now pushes refreshed `"status"` (`counts`, `transports`, `hubs`, `excluded`) alongside `"devices"`, and `flt_save` immediately re-fetches both `status` and `devices`.
  - Filtered out `d.excluded` devices in `unihome-panel.js` across the Devices, Paths/Routes, Latency History, and BLE/Mesh Keys pages while keeping `excluded: true` flagged in raw `unihome/devices` API responses.
  - Added `set_excluded(excluded)` across `CentralMipsTransport`, `CloudMqttTransport`, and `MiioLanTransport` so excluded DIDs are actively unsubscribed from MQTT topics and skipped in LAN push keepalive probes, and re-subscribed immediately if re-included later.

## [0.1.7] - 2026-12-03

### Fixed & Hardened

* **Idempotent Migration, Third-Party Conflict Protection & Non-Blocking I/O (`migration.py`, `migrate_cmd.py`, `migration-view.js`)**:
  - Identity-first lookup by `(platform, unique_id)` and registry ID across online HA and offline CLI; re-applying the same plan is a safe idempotent no-op instead of disabling UniHome entities, stale source selections return `stale_plan`, and restoring or applying over third-party entities returns structured conflicts without touching third-party state.
  - Full split-YAML (`!include*`, `packages/`, `automations/`, `scripts/`, `scenes/`) and Lovelace scanner detecting text `entity_id`, 32-hex entity `id`, and source `device_id` references with option-aware `preserved` / `needs_manual_update` / `unscanned` classification.
  - Offloaded YAML scanning and backup `fsync` I/O onto HA executor threads while keeping registry snapshots on the event loop; UI clears stale plans on source switch and auto-refreshes after apply/restore.
* **Non-Idempotent Action Safety, Value-Matched Write Confirmations & Multi-Hub Isolation (`router.py`, `xiaomihub/transport.py`, `central_mips`, `mqtt_bridge.py`, `miio_lan`, `bus.py`, `hub.py`)**:
  - Post-send action ACK timeouts and ambiguous codes (`-10006`, `-4020`, `-704220043`, `-704030013`, `-704040002`, `-705201013`) raise `AmbiguousTransportError` and stop redundant backup retries, while unsupported/pre-send errors still fail over.
  - `XiaomiHubTransport` matches MQTT confirmation reports per waiter by expected value (with strict bool-vs-int rules and spec step rounding) and returns `WRITE_ACCEPTED` (`1`) when confirmation timeout is disabled; `Hub.set_props` respects fresher concurrent push updates.
  - `AvailEvent` and `DevicesEvent` carry per-instance `.origin` so one offline `central_mips` or `gateway_root` hub isolates only its own circuit breaker while sibling hubs continue routing cleanly.
* **Per-Hub Certificate Pinning, Service RBAC & Local-Mode Cloud Quarantine (`stack.py`, `account_providers.py`, `services.py`, `cloud.py`, `__init__.py`, `runtime.py`)**:
  - Multi-hub `central_mips` setups create per-hub `PinningCertProvider` instances, persist `"central_pins"` cleanly in HA entry options (`LIVE_KEYS`), detect leaf SHA-256 changes (`CertPinMismatchError`), and support explicit `retrust` via `unihome/central_host_clear`.
  - Entity-scoped HA authorization checks (`read` / `control`) enforced before device routing in `services.py` (`set_property`, `get_property`, `call_action`, `intelligent_speaker`), preserving system/automation contexts.
  - Quarantined cloud HTTP/MQTT sessions when upgrading legacy `MODE_LOCAL` entries while preserving local tokens, BLE bindkeys, and central certificates.
  - Fixed active device removal check (`rt.hub.devices`), customizes rule deletion live rebuild, and platform unload rollback guard.
* **HA 2024.7 Compatibility, Daemon Reliability, ZIP Licensing & Entity-Indexed Cameras (`alarm_control_panel.py`, `daemon/`, `cli/main.py`, `build_release_zip.py`, `ecosystems.py`, `ecosystems-view.js`)**:
  - Added HA `< 2024.11` `AlarmControlPanelState` fallback; daemon MQTT reconnect now refreshes all known devices, requeues failed publish batches, and honors `code == 1` (`WRITE_ACCEPTED`) consistently across MQTT bridge, HTTP API, and CLI.
  - Bundled `LICENSE` and `third_party/{miot,xg3}/{LICENSE*,NOTICE*}` inside `unihome.zip`; upgraded camera discovery to index enabled `camera.*` lenses and gateway subdevices with click-to-stream native HA player (`hass-more-info`) and HomeKit/G2H/go2rtc setup notes.

## [0.1.6] - 2026-12-03

### Added

* **Seamless Migration & Rollback Assistant ("切换助理")**: Scan existing `xiaomi_home`, `xiaomi_miot`,
  `xiaomi_miio`, `xiaomi_ble`, `aqara_gateway`, and `xiaomi_gateway3` setups, match entities by
  DID/BLE ID/MAC/MIoT spec, preview automation/script/scene/Lovelace impact (with Dry-Run),
  preserve original `entity_id`s and metadata (areas, labels, aliases, names, icons, options),
  and create SHA-256 verified backups with one-click lossless rollback. Exposed across the new
  **Migrate** sidebar tab (`migration-view.js`), WebSocket APIs (`unihome/migration_*`), HA
  services (`unihome.migrate_takeover`, `unihome.migrate_restore`), and standalone offline CLI
  (`unihome migrate scan|backup|apply|restore|backups`).
* **HA Feature Parity & Diagnostics**: Integrated `homeassistant.components.diagnostics.async_redact_data`
  into `diagnostics.py` with expanded secret redaction and router/spec diagnostics; extended
  `device_trigger.py` to support edge-triggered binary sensor & lock transitions alongside MIoT
  events; added canonical spec normalization tooling and updated parity documentation (`docs/PARITY.md`,
  `docs/VS_XIAOMI_HOME.md`).
* **Compact Single-Row Device Tiles & Visual Refresh**: Compact `~66px` device cards with inline
  brightness sliders and quick icon controls (`unihome-panel.js`), updated UI screenshots
  (`docs/ui/*.png`), and extended `scripts/ui_shots.py` with Chrome `--headless=new` fallback.

### Changed & Fixed

* **Multi-Path Parallel Selection & Write Hardening**: Automatic transport failover on read-only/unreachable
  MIoT error codes (`-4003`, `-4004`, `-32601`, `-4001`, `-10006`, `-704042011`, `-704083036`, `-704001`)
  and `call_action` error responses across `router.py`, `mqtt_bridge.py`, and `miio_lan`; in-flight
  identical `set_props` write deduplication/coalescing and optional confirmed-state no-op guard;
  smart `_explore()` skipping when primary local push paths achieve low p50 latency (`<= 15ms`);
  complete `forget_device(did)` memory/timer cleanup on device removal; and bounded latency window
  metrics.

## [0.1.5] - 2026-12-02

### Added

* Zero-overhead Multi-Ecosystem Protocol Hub in the Ecosystems panel covering Thread/OTBR, Zigbee
  (`ZHA` / `Zigbee2MQTT` / `deCONZ`), Aqara (`aqara_gateway` + native LAN/rooted hubs), Matter,
  HomeKit, BLE (`BTHome` / `SwitchBot` / `Govee` / `Inkbird`), and Local LAN IoT (`MQTT` / `Hue` /
  `Shelly` / `WLED` / `Tuya` / `KNX` / `Modbus`), with `unihome/ecosystem_action` on-demand probes,
  stack-free live config updates (`LIVE_KEYS["ecosystems"]`), and zero idle sockets or polling loops.
* Smart polling suppression (`poll_only_if_no_local` option and fresh `last_seen` suppression in
  `runtime.py`) plus stale device removal (`async_remove_config_entry_device`).

### Fixed

* Local Mesh control failover across `LinkedXiaomiHubTransport` and `CentralMipsTransport`: reject
  or fail over on read-only (`-4003` / `-4004`, `-704042011`, `-704083036`) and hub-timeout (`-10006`)
  write responses instead of blackholing commands, ensuring automatic local fallback to the primary
  Xiaomi central hub or LAN.
* Home Assistant 2026.11+ compatibility and zero event-loop blocking I/O (`#41`): migrated
  `UniHomeClimate` and `UniHomeWaterHeater` to `native_current_temperature` /
  `native_target_temperature` / `native_temperature_unit` (with `< 2026.11` fallback), migrated
  child device registration from deprecated `via_device` to `via_device_id`, and ensured shipped
  `miot_customizes.json`, `miot_models.json.gz`, `miio2miot.json`, and `manifest.json` reloads
  always run off the event loop even after idle memory trimming.
* Fixed read-only central SSH probe (`unihome/central_ssh_probe`) to detect active `lan_direct`
  endpoints even when `socat` is absent on the router and preserve the user's selected connection
  mode without overwriting it in the UI.
* Enforced local-first latency routing invariants in `TransportRouter` and added long-offline
  exponential backoff caps and log rate-limiting in `CentralMipsTransport` and `GatewayRootTransport`.
* Ensured Home Assistant stub `conftest.py` availability in `tests/platforms/` regardless of pytest
  test collection ordering.

### Changed

* Redesigned the UniHome Devices grid into uniform single-row compact HomeKit tiles (`~66px` height)
  with circular category-tinted iconography (`illuminance`, `moisture`, `presence`, ceiling/strip/floor
  lighting, router, pump, cooker), inline brightness sliders, compact circular action controls,
  smart room sorting, and 13-language wireless switch/button translations.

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
