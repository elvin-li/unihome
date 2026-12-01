# UniHome feature parity (round R1 audit, drives R2)

Goal: UniHome covers every user-visible feature that XiaomiGateway3 (XG3), hass-xiaomi-miot
(miot) and ha_xiaomi_home (xiaomi_home) offer for bringing Mi Home devices into Home Assistant,
and beats each of them on latency, resource use, setup effort and UI.

Snapshot audited:

| Project | Version / commit | License | How it was read |
| --- | --- | --- | --- |
| AlexxIT/XiaomiGateway3 | 4.3.0, `65f7249` (2026-10-15) | MIT | README, DEVICES.md, code |
| al-one/hass-xiaomi-miot | 1.1.6, `8ac4df7` (2026-11-19) | Apache-2.0 | README, services.yaml, code |
| XiaoMi/ha_xiaomi_home | v0.5.0, `75b3acb` (2026-09-28) | Xiaomi non-commercial, HA only | README, CHANGELOG, translation keys, file layout. **Behaviour only is described here; no code, comments or text were copied.** |
| UniHome | `lane/r5-xd` at R5 (2026-12-01) | ours | all of `unihome/` and `custom_components/unihome/`; full suite green |

Legend for the matrix: **Y** supported, **P** partial, **N** missing, **-** not applicable.
"UniHome today" columns were refreshed in round R5 (lane xd, 2026-12-01) against the code: the HA
integration, panel, customizes port and the R4/R5 parity items are merged and counted. Section
1 and the upstream columns still describe the R1 audit snapshots.

---

## 1. Upstream inventories

### 1.1 XiaomiGateway3 (local push through stock gateways)

* **Gateways (5):** Xiaomi Multimode Gateway (`lumi.gateway.mgl03`, CN/EU), Multimode Gateway 2
  CN (`lumi.gateway.mcn001`) and EU (`lumi.gateway.mgl001`), Aqara Hub E1 CN (`lumi.gateway.aqcn02`)
  and EU (`lumi.gateway.aqcn03`). Firmware matrix: token only on older firmwares, token + key on
  newer mgl03 firmwares (key obtained by a button-click method or UART).
* **Device catalog (DEVICES.md, 563 models):** 104 Xiaomi/Aqara Zigbee, 42 other-brand Zigbee
  (Tuya, Sonoff, IKEA, Philips ...), 126 Xiaomi BLE (MiBeacon), 284 Xiaomi BLE Mesh, 2 Matter
  (only on MGW2 EU fw >= 1.0.7_0019), 5 gateways. Mesh groups are a device type too.
* **How it works:** enables telnet with a miio command, installs the `openmiio_agent` daemon on
  the gateway, reads the gateway's internal MQTT (Zigbee `lumi`/`silabs`, BLE, Mesh, Matter
  topics), reads device lists from the gateway databases. Re-enables itself after a gateway reboot.
* **HA platforms (11):** alarm_control_panel, binary_sensor, button, climate, cover, light,
  number, select, sensor, switch, text. Plus device triggers (per-model button actions) and
  diagnostics (entry + device).
* **Gateway commands (command select):** device info, device update, Zigbee reconfig, delete
  (leave) device, Zigbee pairing, force pairing (no cloud check), parent scan, gateway reboot,
  enable/disable (offline test), run FTP, openmiio restart, firmware lock (mgl03), flash EZSP
  Zigbee firmware (mgl03, stock / custom 6.6.2.0, 6.7.10.0, 7.3.1.0 MultiPAN RCP).
* **Zigbee modes:** Mi Home (default, devices keep working in the app), ZHA or Zigbee2MQTT via
  the EZSP radio exposed on `socket://<gw>:8888`. BLE/Mesh keep working in any mode.
* **Alarm / buzzer:** gateway alarm panel, beeper with duration and volume via `alarm_trigger`.
* **Statistics:** optional per-device `zigbee`/`ble`/`mesh`/`matter` stat sensors (last report,
  message counters, missed messages, parent, link quality, RSSI per gateway) and gateway sensor
  (uptime, free memory, load average, radio channel / TX power, Wi-Fi RSSI, Zigbee error rate).
* **Multiple gateways:** one cloud account, BLE/Mesh heard by every gateway and merged with
  per-gateway RSSI / last-seen; Zigbee bound to one gateway.
* **Cloud helper entry:** login (6 regions: cn, de, i2, ru, sg, us; captcha and 2FA verify steps)
  only to fetch tokens, names, rooms, BLE bindkeys, old-gateway LAN key; shows them in a table.
* **Config options:** host, token, key, stats (off / sensors / binary sensors), debug logs
  (basic, MQTT, Zigbee). YAML: per-device model override, entity domain change (switch -> light),
  attribute-to-sensor, name / entity_id override, attributes template (Jinja), occupancy timeout
  (simple, fast-back, progressive), invert contact state, default light transition, logger
  (file, rotation, level, format), openmiio options. External converters (user Python files).
* **Action entities:** buttons, cube, vibration, locks emit a short-lived action state with
  attributes; BLE lock events (method, key id, fingerprint).
* **Languages (9):** en, hu, pl, pt-BR, ro, ru, uk, zh-Hans, zh-Hant.
* **Not covered:** Wi-Fi devices, cameras, speakers, cloud-only devices.

### 1.2 hass-xiaomi-miot (spec-driven, Wi-Fi and cloud)

* **Connection modes per account:** automatic (local for models on a built-in list of 1125 LAN-
  capable models, cloud otherwise), local, cloud. Host/token entries for single LAN devices.
  Per-entity overrides: `miot_local`, `miot_cloud`, cloud write only, cloud action only,
  `check_lan`. Polling with `interval_seconds` and `chunk_properties`.
* **Protocols:** miio LAN (UDP 54321) incl. legacy `get_prop` devices translated through a
  miio->miot map (142 models), MIoT cloud HTTP (RC4 signed), Mina API for XiaoAI speakers,
  cloud device data / statistics APIs. No push: state is polled (so instant buttons, motion and
  door events from Zigbee sensors are listed as unsupported).
* **HA platforms (20):** sensor, binary_sensor, switch, number, select, button, text, time,
  light, fan, climate, cover, humidifier, media_player, camera, vacuum, water_heater,
  device_tracker, remote, alarm_control_panel. Plus intents (XiaoAI play text, execute command),
  system_health, two blueprints (camera recording notify).
* **Device classes (README list):** about 80 MIoT device types, from plugs and lights through AC,
  IR remotes, TVs, speakers, cameras, locks, kitchen appliances, vacuums, pet devices, beds,
  watches/bracelets (location), routers, printers.
* **Services (12):** `send_command` (raw miio), `get_properties`, `set_property` (by field name),
  `set_miot_property` (siid/piid), `call_action` (siid/aiid/params), `intelligent_speaker` (TTS or
  execute text, silent), `xiaoai_wakeup`, `get_device_data` (cloud history), `renew_devices`,
  `get_token`, `get_bindkey`, `request_xiaomi_api` (any cloud API). Results returned as service
  responses.
* **Cloud extras:** scene history sensor per home, XiaoAI conversation sensor, cloud power-cost
  statistics (day/month), message-center auth check, camera cloud stream address and motion video
  clips, device tracker with coordinate transform (GCJ-02 -> WGS-84), XiaoAI binding to turn TVs on.
* **Config flow:** account (username/password, 7 regions incl. tw, captcha, verify ticket,
  reauth), homes filter, include/exclude by model or device, connection mode, translate options,
  renew devices, disable message / scene history; host/token flow; **GUI customizing** of any
  entity or model (YAML mode too, reset).
* **Customizes:** 579 per-model entries in `device_customizes.py` (props to sub-entities,
  value ratios, mode maps, reversed covers, chunk sizes, cloud/local forcing ...), plus
  user YAML (`device_customizes`, HA `customize`), `exclude_state_attributes`, YAML reload.
* **Translations:** 17 UI languages (cs, de, el, en, es, fr, hu, it, ko, pl, pt-BR, ru, tr, uk,
  vi, zh-Hans, zh-Hant) and a built-in value dictionary for zh, user-extendable per domain.

### 1.3 ha_xiaomi_home (official, behaviour summary only)

* **Login:** OAuth 2.0 in the browser (no password stored), EULA step, region (cn, de, i2, ru, sg,
  us), integration language, redirect URL, network check (probe addresses, dependency check).
  Multiple accounts, each a hub entry; devices of several accounts can share an area.
* **Device selection:** pick homes, area naming rule (home/room combinations or none), filters
  by room, device type, model and single device with include/exclude and AND/OR logic.
* **Control paths:** cloud (HTTP commands, cloud MQTT push for property/event/online), local
  through a Xiaomi Central Hub Gateway or a device with a built-in central hub (mainland China,
  found by zeroconf `_miot-central._tcp`, mutual-TLS MQTT, client cert issued by the cloud),
  and optional Xiaomi LAN control for IP devices (choose network interfaces, optional subscribe).
  Control mode auto or cloud only. A central hub on the LAN takes precedence over LAN control.
* **HA platforms (18):** binary_sensor, button, climate, cover, device_tracker, event, fan,
  humidifier, light, media_player (speaker, TV, TV box), notify (actions with input), number,
  select, sensor, switch, text, vacuum, water_heater.
* **Spec mapping:** device-level rules for 13 device types and service-level rules for 16
  service types, plus property rules (sensor device classes, units, state classes). Spec
  patches shipped as data: filters (17 device urns), modifications (128 urns), additions (11),
  vendor translations (20 urns), boolean value names, a LAN profile model list (808 models), and
  an unsupported-model list.
* **Options:** language, nickname, re-select devices, action debug mode (send any action with
  parameters from a text entity), hide non-standard entities, binary display mode (text or
  boolean), devices-changed notification, refresh translation rules, LAN control config,
  network detection, cover dead-zone width.
* **Languages (13):** de, en, es, fr, it, ja, nl, pt, pt-BR, ru, tr, zh-Hans, zh-Hant. Entity
  names follow the vendor's translations downloaded from the cloud.
* **Not covered (by its own FAQ):** plain BLE devices, IR devices, virtual devices. No
  diagnostics download, no services, no cameras, no rooted-gateway path.

---

## 2. Feature matrix

Target modules: `ha` = `custom_components/unihome/`, `panel` = `custom_components/unihome/frontend/`,
`platforms` = `unihome/platforms/`, `customizes` = `unihome/core/customizes/`, other paths as in
`docs/ARCHITECTURE.md`.

### 2.1 Transports and connection modes

| Feature | XG3 | miot | xiaomi_home | UniHome today | Gap | Target module | How UniHome beats it |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Stock-gateway local push (in-gateway MQTT) | Y | N | N | Y `gateway_root` (MQTT bridge, per-model XG3 Zigbee converters, BLE decode) | Matter, openmiio-style heartbeat | `transports/gateway_root`, `platforms` | same push path plus router failover to central/cloud when the gateway drops |
| Enable shell on gateway (telnet) | Y automatic | N | N | P plan + gated execute for MGW1, MGW2, Aqara hub, router hub | no keep-alive re-enable after reboot; key retrieval for newer fw | `transports/gateway_root/root.py` | explicit plan + confirm word (never silent), re-enable only after user consent |
| Central hub local TLS MQTT | N | N | Y (CN) | Y `central_mips` (mDNS browse only, mutual TLS, cert issued at QR login, renewal, one router path per hub) | - | `central_mips`, `cloud/account.py`, `ha` | auto-picked when present, measured latency, never advertises |
| miio LAN UDP | N | Y | P (IP devices) | Y `miio_lan` (batched, adaptive polling, LAN push subscribe, legacy `get_prop` + setters from the miio->miot data) | templated legacy reads/writes (Jinja shapes) not ported | `miio_lan`, `customizes` | one shared socket, 16-prop batches, push sources preferred |
| Cloud HTTP | P (tokens only) | Y | Y | Y `cloud/http_transport` (OAuth + RC4) | - | `cloud` | used only as last resort by the router |
| Cloud MQTT push | N | N | Y | Y `cloud/mqtt_transport` | - | `cloud` | push for cloud-only devices, beats miot polling |
| Local xiaomihub link | N | N | N | Y `xiaomihub` (MQTT) | binary fast link (R1 `link` lane) | `transports/xiaomihub/link` | Unix socket / TCP frames, lowest latency path |
| Direct BLE (MiBeacon) | via gateway | N | N | Y `ble` (bleak, ESPHome proxy, xiaomihub feed) | per-model BLE catalog, bindkey UI | `ble`, `panel` | uses every radio at once, decrypts locally |
| BLE Mesh | via gateway | cloud | via central hub | P `ble/mesh.py` (keys, decrypt, vendor model) | Mesh device catalog (284 in XG3), Mesh groups | `ble`, `platforms` | direct Mesh decode without a gateway |
| Zigbee via ZHA / z2m (EZSP socket) | Y | N | N | N | expose gateway radio (socket 8888) helper | `gateway_root` | P2: document only, ZHA does the rest |
| Matter on MGW2 | Y (2 models) | N | N | N | Matter topic decode | `gateway_root` | P2 |
| Per-device path choice and failover | N (fixed) | P (manual local/cloud flags) | P (auto vs cloud) | Y `router` (latency ranked, breaker, failover) + panel Switch path (pins) | - | `panel`, `ha` | automatic, measured, per device; unique to UniHome |
| Multiple gateways, merged BLE/Mesh | Y | - | - | Y (bus merges by did; one router path per rooted gateway and per central hub) | RSSI per receiver only where the receiver reports it | `core/hub.py`, `ble` | merge across gateways, proxies and hub |
| Multiple Xiaomi accounts | N (one cloud entry) | Y | Y | Y (several accounts in one entry, devices merged by did) | - | `stack.py`, `ha` | one stack, devices merged by did across accounts |

### 2.2 Supported hubs and gateways

| Gateway | XG3 | miot | xiaomi_home | UniHome today | Gap | Target | Beat |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Multimode Gateway (mgl03) | Y | cloud entity | via cloud | Y root plan + bridge + converters + pair/force_pair/parent_scan/remove/reboot + alarm panel & buzzer | firmware lock | `gateway_root`, `platforms` | same + failover |
| Multimode Gateway 2 CN/EU | Y | cloud entity | via cloud | P root plan | Matter, converters | `gateway_root` | same |
| Aqara Hub E1 CN/EU | Y | cloud entity | via cloud | P root plan | converters | `platforms` (Aqara) | same |
| Aqara M1S/M2/M3/G2H/G3 | N | cloud | cloud | N | Aqara platform (R1 `platforms` lane) | `platforms/aqara` | covers hubs XG3 refuses |
| Xiaomi Central Hub Gateway / built-in central | N | N | Y | Y `central_mips` | - | - | same local path, plus fallback |
| Xiaomi router hub (e.g. RD08 class) | N | N | N | P root plan | bridge validation | `gateway_root` | unique |
| Our xiaomihub standby hub | N | N | N | Y | - | `xiaomihub` | unique |

### 2.3 Device coverage

| Feature | XG3 | miot | xiaomi_home | UniHome today | Gap | Target | Beat |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Any MIoT spec device (spec engine) | N | Y | Y | Y `core/spec.py` + `core/entities.py` (23 service -> platform rules, generic leftovers) | device-level rules (13 types in xiaomi_home), property device classes/units | `core/entities.py`, `customizes` | one spec engine for every transport |
| Per-model customizations | 563 converters | 579 entries | 128 modify + 17 filter + 11 add | Y miot's 579 entries ported + own spec patch format (155 urns as facts from xh v0.5.0) | patch editor in the panel | `customizes`, `third_party/miot` | single data file, testable, editable in panel |
| Legacy miio (non-MIoT) devices | N | Y (142 mapped) | N | Y 244 models mapped (data from miot, Apache-2.0); read + simple setters | templated reads/writes, models that need custom read commands | `customizes` | same, but faster LAN batching |
| Xiaomi Zigbee (lumi) | Y 104 | cloud poll | via central/cloud | Y per-model res maps and actions (XG3 catalog, MIT) | - | `gateway_root/converters`, `platforms` | push with spec fallback |
| Other-brand Zigbee | Y 42 | N | N | N | zigbee cluster converters | `platforms` | P2 |
| Xiaomi BLE MiBeacon | Y 126 | cloud | N | Y per-model MiBeacon entity sets (XG3 catalog) | - | `ble`, `customizes` | radio-agnostic, no gateway needed |
| Xiaomi BLE Mesh | Y 284 | cloud | via central | P crypto + Mesh device and group catalog | Mesh control path without a gateway | `ble`, `platforms` | direct |
| BLE locks (events, key ids) | Y | N | N | Y lock platform + method/key id events | - | `ha` | - |
| Cameras | N | Y (cloud stream, motion clips) | N | N | camera entity | `ha`, `cloud` | P2 |
| XiaoAI speakers | N | Y (TTS, execute, wake, conversation) | P (notify entity for spec actions) | P `intelligent_speaker` (play, execute, silent, wake_up) from the spec; notify entities | Mina API fallback, conversation sensor | `ha`, `customizes` | P1 |
| IR remotes | N | Y (remote, IR AC, IR TV) | N (unsupported) | Y `remote` entity (learn, store, delete, send over miio LAN with cloud fallback) | IR AC/TV presets | `ha` | LAN first with cloud fallback |
| Watches / trackers (location) | N | Y | Y | Y device_tracker from latitude/longitude, GCJ-02/BD-09 -> WGS-84 | xiaoxun cloud location API | `ha` | P2 |

### 2.4 Home Assistant platforms

| Platform | XG3 | miot | xiaomi_home | UniHome today | Gap | Target |
| --- | --- | --- | --- | --- | --- | --- |
| sensor / binary_sensor | Y | Y | Y | Y HA platforms | - | `ha` |
| switch / light | Y | Y | Y | Y HA platforms | - | `ha` |
| number / select / button | Y | Y | Y | Y HA platforms | - | `ha` |
| climate / fan / cover / humidifier | climate, cover | Y | Y | Y HA platforms | - | `ha` |
| vacuum / lock / media_player | lock via sensors | Y | vacuum, media_player | Y HA platforms | - | `ha` |
| event | N (action sensor) | N | Y | Y HA platform | - | `ha` |
| text | Y | Y | Y (action debug) | Y | - | `core/entities.py`, `ha` |
| time | N | Y | N | Y | - | `core/entities.py` |
| water_heater | N | Y | Y | Y | - | `core/entities.py` |
| notify | N | N | Y | Y (actions with string input) | - | `core/entities.py`, `ha` |
| alarm_control_panel | Y (gateway alarm) | Y | N | Y (spec security rule + rooted mgl03 alarm & buzzer) | - | `core/entities.py`, `gateway_root`, `ha` |
| camera | N | Y | N | N | camera | `ha` |
| remote | N | Y | N | Y (`remote.py`: miio IR learn/send, LAN + cloud fallback) | - | `ha` |
| scene | N | N | N | Y (`scene.py`: Mi Home manual cloud scenes) | - | `cloud`, `ha` |
| device_tracker | N | Y | Y | Y | - | `ha` |
| Device triggers | Y | N | N | Y (spec events, Zigbee/BLE/Mesh actions) | - | `ha` |
| Daemon (no HA) via MQTT discovery | N | N | N | Y 7 components | add climate/fan/cover/... | `daemon` |

### 2.5 Services

| Service | XG3 | miot | xiaomi_home | UniHome today | Gap | Target |
| --- | --- | --- | --- | --- | --- | --- |
| send_command (raw miio) | N | Y | N | Y service (admin) | - | `ha` |
| get / set property (siid/piid, by name) | N | Y | N | Y services with responses | by name | `ha` |
| call_action | N | Y | P (action debug text, notify) | Y service with response | - | `ha` |
| request cloud API | N | Y | N | Y service, allow-list (admin) | - | `ha`, `cloud` |
| get_token / get_bindkey | table in config flow | Y | N | Y services (masked unless admin reveal) + panel keys page | - | `panel`, `ha` |
| renew devices | reload | Y | options step | Y service (with response) | panel button | `ha` |
| get_device_data (cloud history) | N | Y | N | N | cloud API | `cloud`, `ha` |
| intelligent_speaker / xiaoai_wakeup | N | Y | P | Y `intelligent_speaker` (play, execute, wake_up) | Mina API fallback | `ha`, `cloud` |
| Gateway commands (pair, force pair, remove, reboot, parent scan, reconfig, FTP) | Y | N | N | Y `gateway_control` service + panel Hubs buttons: pair, pair_stop, force_pair, parent_scan, remove, reboot; dry-run preview by default | reconfig, FTP | `gateway_root`, `panel` |
| Firmware lock / EZSP flash | Y (mgl03) | N | N | N | P2, gated | `gateway_root` |
| Buzzer / alarm trigger | Y | N | N | Y rooted `mgl03` alarm trigger + buzzer switch (`3.p.22`) | custom tone/volume | `gateway_root`, `ha` |
| Mi Home scenes | N | history sensor only | N | Y cloud scene list + HA `scene` entities + run, refreshed on cloud sync | history sensor | `cloud`, `ha` |

### 2.6 Setup and configuration

| Feature | XG3 | miot | xiaomi_home | UniHome today | Gap | Target | Beat |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Login method | password (+captcha, 2FA) | password (+captcha, ticket, reauth) | OAuth2 browser | Y QR in the config flow and the panel, OAuth2, reauth with QR | - | `ha`, `panel` | scan a QR, no password typed |
| Regions | 6 | 7 (tw) | 6 | 6 (`cloud/regions.py`) | add `tw` if API supports it | `cloud` | - |
| Local-only setup (no account) | host + token | host + token | N | Y config-flow "local" (hubs detected) | - | `ha` | zero fields when a local hub is found |
| Number of entries needed | 2 (cloud + each gateway) | 1 per account or device | 1 per account | 1 | - | `ha` | one entry, links auto-configured |
| Home / room / model / device filters | N | Y | Y (AND/OR) | Y include/exclude, AND/OR, live, panel Import page | - | `ha`, `panel` | live filter in panel |
| Rooms -> HA areas | N | N | Y (naming rule) | Y (room -> area, manual area kept) | naming rule option (P2-7) | `ha` | rooms from account or hub, no extra step |
| Device-changed notification | N | N | Y | Y debounced HA persistent notification + `unihome_device_added`/`unihome_device_removed` bus events | - | `ha` | - |
| GUI customizing | N | Y | P (few toggles) | P per-entity display options in the panel | per-device overrides editor | `panel`, `customizes` | P1 |
| YAML device overrides | Y | Y | N | N | accept same options as data | `customizes` | - |
| Hide non-standard entities / attribute filter | N | Y | Y | Y option (default on) | - | `ha` | default lean entity set |
| Polling interval / chunk size | N | Y | N | Y adaptive polling, batch 16 | expose override | `miio_lan` | adaptive by default |
| Occupancy timeout, invert contact, default transition | Y | P | P (cover dead zone) | P invert / binary as text, cover dead zone and reverse | occupancy timeout, default transition | `customizes` | - |
| Network check | docs only | N | Y | P probes in stack | panel health page | `panel` | live path health |

### 2.7 Diagnostics and observability

| Feature | XG3 | miot | xiaomi_home | UniHome today | Gap | Target | Beat |
| --- | --- | --- | --- | --- | --- | --- | --- |
| HA diagnostics download | Y | N | N | Y entry + device, redacted, router metrics, spec_error | - | `ha` | include router metrics per path |
| system_health | N | Y | N | Y cloud, paths up, devices online | - | `ha` | - |
| Per-device link stats (last seen, RSSI, missed msgs) | Y | N | N | Y opt-in diagnostic sensors: last seen, path, p50, failed requests, RSSI where reported | - | `ha`, `panel` | latency p50/p99 per path |
| Gateway health (uptime, mem, load) | Y | N | N | N | from rooted gateway | `gateway_root` | P2 |
| Debug log categories | Y (basic/mqtt/zigbee, file) | logger | logger | Python logging + in-panel log viewer (secrets scrubbed) | - | `panel` | in-panel logs, secrets redacted |
| Prometheus metrics / HTTP API | N | N | N | Y daemon | - | `daemon` | unique |

### 2.8 Languages

| | XG3 | miot | xiaomi_home | UniHome today | Gap | Target |
| --- | --- | --- | --- | --- | --- | --- |
| UI languages | 9 | 17 | 13 | 13 (de, en, es, fr, it, ja, nl, pt, pt-BR, ru, tr, zh-Hans, zh-Hant) for HA strings and the panel | remaining 8 of the 21-code union | `ha`, `panel` |
| Spec value translation | N | zh dictionary | vendor translations from cloud | Y vendor multiLanguage per instance, cached with the spec | - | `core/spec.py` |

Union of codes: cs, de, el, en, es, fr, hu, it, ja, ko, nl, pl, pt, pt-BR, ro, ru, tr, uk, vi,
zh-Hans, zh-Hant.

---

## 3. Where each upstream is weak (what UniHome must win on)

* **XG3:** only five stock gateways; Wi-Fi devices unsupported; two config entries; YAML for most
  customizing; telnet is enabled silently and re-enabled on every reboot. UniHome: same push
  path, more hubs, spec-driven Wi-Fi devices, one entry, root only after confirmation.
* **miot:** polling only (button, motion and door events are lost), cloud for most devices,
  heavy per-entity attributes, customizing scattered across YAML and options. UniHome: push
  first (gateway, central, cloud MQTT, BLE), polling only where nothing pushes.
* **xiaomi_home:** local only with a Central Hub Gateway (CN) or LAN for IP devices; no BLE, no IR,
  no rooted gateways, no services, no diagnostics. UniHome: every local path, automatic choice,
  services and diagnostics.
* **All three:** no per-device latency view, no automatic failover between paths, no panel.

---

## 4. Prioritised gap backlog for R2

### P0 (parity blockers, needed for a usable product)

1. **HA integration end to end** (`ha`): one config entry, QR/OAuth login or local only, every
   core platform (switch, light, climate, fan, cover, humidifier, vacuum, lock, media_player,
   sensor, binary_sensor, number, select, button, event), live bus updates, rooms -> areas,
   multiple gateways in one entry.
2. **Services** (`ha`): `send_command`, `get_property`, `set_property`, `call_action`,
   `request_api` (allow-listed paths), `get_token` / `get_bindkey` (masked unless asked),
   `renew_devices`; all return service responses.
3. **Per-model customizes data** (`customizes`, R1 `entities` lane): miot's 579 entries ported
   with NOTICE, plus our own clean-room spec patch format (filter / modify / add) so broken specs
   can be fixed as data.
4. **Spec mapping completeness** (`core/entities.py`): add rules for water_heater, text, time,
   notify (actions with input, e.g. speaker play-text), alarm_control_panel, device classes,
   units and state classes for common properties, hide non-standard entities by default.
5. **Gateway Zigbee converters** (`gateway_root/converters`, `platforms`): per-model `res_name`
   maps and button/cube/vibration action decoding for the most common Xiaomi/Aqara Zigbee
   devices (start from the XG3 Xiaomi Zigbee list, MIT, vendored under `third_party/xg3/`).
6. **Diagnostics with redaction** (`ha`): entry and device downloads with router per-path stats.
7. **Panel essentials** (`panel`): devices, path health, cloud login, root wizard, BLE keys.
8. **zh-Hans and en strings** for config flow, options, services and entities.

### P1 (match the best upstream feature by feature)

1. **BLE and Mesh catalogs** (`ble`, `customizes`): per-model MiBeacon entity sets (XG3 126) and
   Mesh devices and groups (XG3 284), bindkeys from account sync shown in the panel.
2. **Gateway control** (`gateway_root`, `panel`): Zigbee pairing, force pairing, remove device,
   reboot, parent scan, reconfig, buzzer and alarm panel; each with a dry-run preview.
3. **Device triggers** from spec events and BLE/Zigbee actions (`ha`).
4. **Filters** (`ha`, `panel`): homes, rooms, device types, models, single devices.
5. **XiaoAI speaker helpers** (`ha`, `cloud`): TTS, execute text, wake-up, via spec actions first,
   Mina API as fallback.
6. **Multiple accounts** in one stack (`stack.py`, `ha`).
7. **Link statistics entities** (`ha`): last seen, RSSI per receiver, missed messages, latency.
8. **miio->miot maps for legacy devices** (`customizes`, from miot's 142 models, Apache-2.0).
9. **Vendor spec translations** fetched with the spec (`core/spec.py`), more UI languages toward
   the 21-code union.
10. **Entity option set** (`customizes`): occupancy timeout, invert contact, default transition,
    cover reverse / dead zone, domain override (switch -> light), name override; editable in panel.
11. **Aqara hubs** (`platforms/aqara`, R1 `platforms` lane) beyond XG3's list.
12. **system_health** and a devices-changed notification (`ha`).

### P2 (long tail)

1. Cameras (cloud stream address, motion clips) (`ha`, `cloud`).
2. IR remotes and IR AC/TV (`ha`).
3. Device trackers for watches with coordinate transform (`ha`).
4. Mi Home scenes: list, run, history sensor (`cloud`, `ha`).
5. Cloud statistics (power cost) and device data history (`cloud`, `ha`).
6. Other-brand Zigbee converters on the gateway (`platforms`).
7. Matter devices through MGW2 (`gateway_root`).
8. Gateway health sensors (uptime, memory, load, radio) (`gateway_root`).
9. ZHA / z2m EZSP socket helper, firmware lock and EZSP flash; gated behind the root confirm
   word, never automatic (`gateway_root`).
10. Daemon MQTT discovery for climate, fan, cover, vacuum and the rest (`daemon`).
