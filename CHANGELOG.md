# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow
[Semantic Versioning](https://semver.org/). The release workflow publishes the section
that matches the tag as the GitHub release notes.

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
