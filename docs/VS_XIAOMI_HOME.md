# UniHome vs Xiaomi Home (official HA integration), feature by feature

Lane `r3-vsxh`, 2026-12-01. Goal: list every user-visible feature of Xiaomi's official Home
Assistant integration, say where UniHome stands on each, and turn every gap into a backlog item
that makes UniHome clearly better.

| Compared | Version / commit | How it was read |
| --- | --- | --- |
| XiaoMi/ha_xiaomi_home ("xh") | v0.5.0, `75b3acb` (latest `main`) | README, CHANGELOG, translation keys, option keys, constants, last 400 issues (#1196 to #1884) |
| UniHome | `main` at `2d581fd` | `custom_components/unihome/`, `unihome/`, `docs/PARITY.md`, `docs/perf.md`, `docs/review/R1.md` |

**Clean-room note.** xh is under a Xiaomi non-commercial, HA-only license. This file only
describes its behaviour in our own words. No code, comments, strings, data files or file layout
were copied. Protocol facts (ports, mDNS service name, region codes) are facts, not expression.

**Lanes in flight** (judged as "in progress", not done): `wire` (R2, `lane/r2-wire`: every
transport built through `create_transport`, router per-transport priority), `fix2` (R3:
router `pin()`, perf hotspots H1-H6, flaky cloud MQTT test), `p1a` (R3: Zigbee converters,
BLE/Mesh catalogs, HA device triggers).

Verdict: **behind** = xh does it and UniHome does not, or does it worse. **equal** = both do it
about as well (or both lack it). **ahead** = UniHome does it and xh does not, or does it
measurably better. Effort: **S** under a day, **M** a few days, **L** a week or more.

Module names: `ha` = `custom_components/unihome/`, `panel` = `custom_components/unihome/frontend/`,
`cloud` = `unihome/transports/cloud/`, `central` = `unihome/transports/central_mips/`,
`miio` = `unihome/transports/miio_lan/`, `entities` = `unihome/core/entities.py`,
`spec` = `unihome/core/spec.py`, `customizes` = `unihome/core/customizes/`, `router` =
`unihome/router/`, `ble` = `unihome/ble/`, `gwroot` = `unihome/transports/gateway_root/`.

---

## 1. Feature matrix

### 1.1 Account, login and setup

| # | Feature | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A1 | Login method | Browser OAuth 2.0 against Xiaomi's account page. The redirect lands on an HA URL the user types in the flow (default is the `homeassistant.local:8123` style name). No password is stored. | Panel QR login: the user scans a code with the Mi Home app, no password and no redirect URL (`custom_components/unihome/cloud.py`, `unihome/transports/cloud/login.py`, `legacy.py`). OAuth code path exists in `login.py` / `oauth.py` but is not wired (no client id or redirect view, see `docs/contract-requests/hap0.md` item 2). | ahead | Keep QR as the default (it removes the redirect-URL failure class, see pain point 3). Offer the QR inside the config flow too, so the panel is not required for first login. Add OAuth only as a fallback once a registration is available. | ha, cloud | S |
| A2 | Login regions | Six: cn, de (Europe), i2 (India), ru, sg, us. Picked by hand before login. | Same six (`unihome/transports/cloud/regions.py`, `CLOUD_REGIONS` in `custom_components/unihome/const.py`). Picked in panel settings. | equal | After login, check the other regions for homes and tell the user "your devices are in region X" instead of an empty list. | cloud, panel | S |
| A3 | Setup steps to first device | Config flow: start, EULA, region + language + redirect URL + network-check toggle, optional network check, browser OAuth, home selection + area naming rule, optional advanced options, optional device filter. At least 5 screens plus a browser tab. | One config-flow screen (cloud or local only, `config_flow.py`), then one QR scan in the panel. Central hubs found by HA zeroconf are added to the entry automatically. | ahead | Count clicks in a test (target: 3 clicks plus one scan). Put the QR step in the flow (A1). | ha | S |
| A4 | Local-only setup without an account | Not possible. Device list, cert and spec all come from the cloud. | `mode=local` in the config flow. xiaomihub, rooted gateways and BLE work without an account. Central hub needs the cloud once for its cert; miio LAN needs tokens. | ahead | Document what each local path needs once and what it needs never. Test the local-only path end to end. | ha, docs | S |
| A5 | Multiple Xiaomi accounts | Yes. One config entry per account. Devices of several accounts can share an HA area. | No. `single_config_entry` in `manifest.json`, one `CloudAccountManager` per entry. | behind | Several accounts in the one entry, each with its own region and token store. Devices merged by `did` (a device shared into two accounts appears once, best path wins). | ha, cloud, stack | M |
| A6 | Home selection | User ticks which Mi Home homes to import. | All homes of the account are imported (`unihome/transports/cloud/account.py` parses every home). | behind | Home picker in the panel, stored in options, applied live without a restart. | ha, panel | S |
| A7 | Shared devices | Imports devices shared with the account, and (since v0.4.0) devices from third-party clouds linked to Mi Home. | Device list request asks for shared devices (`unihome/transports/cloud/api.py`). Third-party cloud devices not checked. | equal | Test with a fixture that has shared and third-party entries; show their origin in the panel. | cloud | S |
| A8 | Device filters | Include or exclude by room, connection type (Wi-Fi, Zigbee, BLE ...), model and single device, combined with AND or OR. | None at import time. The panel can search and filter the device list for display only (`frontend/unihome-panel.js`). | behind | Same four filters plus "by path" (only local, only via gateway X), with a live preview count before saving. Excluded devices are not polled or subscribed. | ha, panel | M |
| A9 | Room to HA area | Area naming rule: home + room, room only, home only, or none. Applied to every device. | The cloud room becomes the area only when the device has no area yet (`runtime.py` `async_register_device`). A user's manual area is never overwritten. | equal | Keep "never overwrite"; add the home prefix option for multi-home users. | ha | S |
| A10 | Reauth when the login expires | Raises a persistent notification; the user logs in again from the options flow. Issue #1787: re-login can then fail forever. | No HA reauth flow, no notification. The user has to notice and scan the QR again in the panel. | behind | HA `reauth` flow plus a repair issue when the cloud says the session is dead. QR re-login restores every transport without a restart. Cloud-independent paths keep working meanwhile. | ha, cloud | S |
| A11 | EULA and nickname | EULA screen; per-account nickname option. | None. | equal | Not needed; the nickname becomes the account label once A5 exists. | ha | S |
| A12 | Options UI | Long HA options flow (11 options, several sub-steps). | "Configure" points to the panel; every setting has a default and is edited in the panel (`settings.py`, `websocket.py` `settings_get` / `settings_set`). Pins apply live, other keys rebuild the stack. | ahead | Keep. Add a short options flow for the 3 most used settings so users who never open the panel can change them. | ha | S |

### 1.2 Connection paths

| # | Feature | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C1 | Cloud HTTP control | All writes and actions go through the cloud HTTP API when no local path exists. | `unihome/transports/cloud/http_transport.py` (bearer and RC4 styles). The router uses it last. | equal | - | cloud | - |
| C2 | Cloud MQTT push | Subscribes to property, event and online messages per device on Xiaomi's cloud broker. v0.5.0 added TLS hostname checks and dropping of non-UTF-8 messages. | `unihome/transports/cloud/mqtt_transport.py` + `mqtt_client.py` (own MQTT client, token refresh on a rejected connect, size caps from lane sec). Flaky reconnect test being fixed by `fix2`. | equal | Prove hostname verification with a test; publish reconnect count per hour in diagnostics. | cloud (fix2) | S |
| C3 | Central hub discovery | HA zeroconf on `_miot-central._tcp`; only offered for the cn region. | Same service in `manifest.json`; `async_step_zeroconf` adds hosts to the entry (browse only, never advertises). `unihome/transports/central_mips/mdns.py` browses too. Not limited by region. | ahead | Test with a non-cn account whose hub is found locally (works if the cert can be issued). | central, ha | S |
| C4 | Central hub client cert | Creates a key and CSR, has the cloud sign it, stores it, renews three days before expiry. | Key and CSR built during account sync (`unihome/transports/cloud/account.py` `CentralCert`); `certs.py` rereads files on reconnect. No renewal before expiry found. | behind | Renew before expiry and after a TLS auth failure; show cert expiry date (not the cert) in the panel. | cloud, central | S |
| C5 | Central hub device list | Asks the hub for its device list; one timeout can disable the local channel until restart (#1791, #1679 on BE6500 Pro routers). | `central_mips` asks the hub for the list (`protocol.py`), reconnects with 1 to 60 s backoff (`transport.py`). R1 C1 (devices not re-announced after reconnect) was fixed in R2. | ahead | Fault test: device-list timeout, then recovery without restart, then all devices online. | central | S |
| C6 | Local failover | Per device: central hub, then LAN, then cloud. Hub loss is announced with a persistent notification on every short reconnect (#1868). | `unihome/router/router.py`: candidates ranked by measured latency and priority, per-path circuit breaker, hedged second request, failover in the same call (0.20 ms extra, `docs/perf.md` section 2). Per-transport priority in progress (`wire`). | ahead | Show the active path and last failover per device in HA (diagnostic sensor), not only in the panel. | router, ha | S |
| C7 | Several central hubs / hub switching | One hub per home is assumed; switching between hubs errors (#1735). | `central_hosts` is a list; each hub is one router path. | ahead | Test two hubs that both proxy one device; the router must use one and fail over to the other. | central, router | S |
| C8 | Xiaomi LAN control (miio UDP 54321) | Opt-in, user picks network interfaces. Only models on a built-in list (823 models). Probe every 5 to 45 s, keep-alive every 10 to 50 s, optional LAN subscribe. Turned off when a central hub is present. | `unihome/transports/miio_lan/`: tokens from the account sync, 16 properties per packet, adaptive polling, runs alongside the central hub (the router chooses). No model allow-list, no LAN subscribe. | ahead | Add LAN subscribe (push) for devices that accept it so Wi-Fi devices stop depending on polling. Learn LAN support per device by trying, cache the answer. | miio (fix2) | M |
| C9 | Works when the internet is down | Device list and cert need the cloud at start; users report all devices offline without internet even with a hub on the LAN (#1438, #1586, #1482). | Account snapshot is saved in an HA `Store` (`cloud.py`), local transports do not need the cloud at run time. Not proven by a test. | ahead | Test: boot HA with the cloud fake unreachable; central, miio, xiaomihub and BLE devices must come up online and controllable. | ha, stack | S |
| C10 | Network check | Pings configured addresses and URLs every 30 s with a `ping` subprocess; optional dependency check at setup. | TCP probes when the stack starts (`unihome/stack.py` `tcp_probe`); per-path health from real requests (router stats). | ahead | Keep; no subprocess, no periodic ping. | - | - |
| C11 | Control mode | Auto (local when possible) or cloud only. | Each transport kind is auto / on / off (`DEFAULT_OPTIONS["transports"]`), plus a per-device path pin in the panel (`unihome/path_set`; router `pin()` in progress by `fix2`). | ahead | Finish `pin()`; show "pinned" in HA diagnostics. | router (fix2) | S |
| C12 | Rooted stock gateways (mgl03, MGW2, Aqara E1) | Not supported. | `unihome/transports/gateway_root/` with a confirm word before any root step. Converters in progress (`p1a`). | ahead | Finish converters (p1a). | gwroot (p1a) | M |
| C13 | Own hub (xiaomihub) fast link | - | `unihome/transports/xiaomihub/` (binary link first, MQTT fallback). | ahead | - | - | - |
| C14 | Aqara hubs over LAN | Only through the Mi Home cloud. | `unihome/platforms/aqara/` (LAN). | ahead | - | platforms | - |
| C15 | Direct Bluetooth (MiBeacon) | No own radio. BLE devices only through the cloud or a central hub. | `unihome/ble/` (host adapter via bleak, ESPHome proxies, xiaomihub feed, local decrypt). Per-model catalog in progress (`p1a`). | ahead | Finish catalog (p1a). | ble (p1a) | M |
| C16 | BLE Mesh sub-devices | Through the central hub or the cloud; online state only partly right (#1579). | Mesh crypto in `unihome/ble/mesh.py`; device and group catalog in progress (`p1a`). Through central/cloud like xh meanwhile. | equal | Finish catalog; take Mesh online state from the path that last heard the device. | ble (p1a) | M |
| C17 | Zigbee sub-devices | Through the central hub or the cloud; old multimode gateway drops its children (#1312). | Same paths plus gateway push through rooted gateways; converters in progress (`p1a`). | ahead | Finish converters (p1a). | gwroot (p1a) | M |

### 1.3 Spec conversion and entities

| # | Feature | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E1 | Spec to entity engine | Rule tables at device level (13 device types), service level (16) and property level (device class, unit, state class). Leftovers become text, switch, select, number, sensor, button, notify, event. | `unihome/core/entities.py`: about 25 service types to a primary platform, generic leftovers, device class and unit tables, `state_class` for measurements and running totals. | equal | Table-driven tests against the 100 most common models (fixture specs) that assert the entity set; publish the list. | entities | M |
| E2 | Spec patches as data | Shipped data: filter (17 urns), modify (128 urns), add (11 urns), boolean value names, a small unsupported-model list. Users must press "update conversion rules" after editing. | Hand-ported hass-xiaomi-miot customizes (Apache-2.0): 499 model patterns, 79 entity entries, 31 global converters (`unihome/core/customizes/data/miot_customizes.json`, `apply.py`). No own urn-keyed filter / modify / add format. | equal | Own clean-room patch format keyed by urn (filter, change unit / range / value list / access, add missing elements), loaded live, with one regression fixture per fixed issue. | customizes | M |
| E3 | Entity names and languages | Names come from the vendor's translations downloaded per device from the cloud, overridden by a local dictionary (20 urns). 13 languages. | Names are the spec's English `description` (`entities.py`, `entity.py` `_attr_name`). No downloaded translations. | behind | Fetch the spec's translations with the spec and cache them next to it; use HA's language (zh-Hans first). User rename in the panel wins over both. | spec, entities | M |
| E4 | UI languages | 13 (de, en, es, fr, it, ja, nl, pt, pt-BR, ru, tr, zh-Hans, zh-Hant). Only zh-Hans and en reviewed by hand. | 2 (en, zh-Hans) in `translations/` and `frontend/i18n.js`. | behind | Add zh-Hant, ja, de, fr, es, ru, pt-BR, it, nl, pt, tr (13 total), then ko, pl, uk, vi, cs (union with the other upstreams). A test that every key exists in every language. | ha, panel | M |
| E5 | Hide non-standard entities | Option; vendor-namespace elements are not created. | Default on, and those entities are created disabled, so a user can enable one without changing a global option (`entities.py` `hide_non_standard`). | ahead | - | - | - |
| E6 | Binary sensor display | Option: show as text sensor or as binary sensor. | Binary sensor only. | behind | Per-entity choice in the panel (customizes), not a global switch. | customizes, panel | S |
| E7 | Units, precision, steps | Many fixes per release for wrong units, value steps and float precision (#1623, #1485, #1505). | Unit table per device class; ranges read from the spec (`entity.py` `prange`). No `suggested_display_precision`. | equal | Set display precision from the spec step; normalise units (W vs kW, Wh vs kWh); regression fixtures for every unit issue listed in xh's CHANGELOG. | entities | S |
| E8 | Long-term statistics | `state_class` from the property table; v0.5.0 added CO2. | `state_class` measurement / total_increasing (`entities.py` line ~654). | equal | Energy entities for plugs whose spec names cumulative energy oddly; check every energy-capable model in the customizes. | entities, customizes | S |
| E9 | Stable entity ids | unique_id and entity_id changed in v0.5.0 (#1777, #1778) and after HA 2026.2 users lost entities (#1632, #1635, #1687). "Update devices" can change an entity's platform (#1746). | unique_id is `did` + description key (`entity.py`). No migration tests. | equal | Freeze the key format, add a test that fails if any key changes for the fixture models, and a registry migration helper for when it must change. Never move a unique_id to another platform. | ha, entities | S |
| E10 | Unsupported or unrecognised models | Small block list; unknown models can come up as "NA" entities (#1779). | No block list; any spec device gets generic entities. | equal | When a spec fetch fails, still create a device with availability and a diagnostic "spec missing" entity, plus a one-click spec report in diagnostics. | entities, ha | S |
| E11 | Cover tuning | "Dead zone width" option (0 to 5 %) for covers that stop near the end. | None (customizes can reverse a cover). | behind | Per-cover dead zone and reverse in the panel. | customizes, panel | S |
| E12 | Refresh conversion rules | Options step that reloads local rule files. | Spec index expires after 7 days; instances are cached per urn version (`spec.py`). No manual refresh. | behind | "Refresh spec" button per device and for all, in the panel and as a service. | spec, ha | S |

### 1.4 Home Assistant platforms

xh: 18 platforms. UniHome: 20 (`PLATFORMS` in `custom_components/unihome/const.py`).

| # | Platform | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P1 | switch, sensor, binary_sensor, number, select, button | From the property / action tables. | Same (`switch.py`, `sensor.py`, `binary_sensor.py`, `number.py`, `select.py`, `button.py`). | equal | - | - | - |
| P2 | light | On/off, brightness, color temp, color, modes as effects. Users report colour temp failing after HA 2026.1 (#1613). | `light.py` (121 lines). | equal | Fixture tests for CT range in kelvin and RGB-only lights. | ha | S |
| P3 | climate | AC, heater, thermostat, bath heater; frequent complaints about missing power button (#1277) and wrong state on Daikin / Hisense / Hitachi central AC (#1364, #1287, #1391). | `climate.py` (135 lines). | equal | AC fixtures for the reported models; on/off always present when the spec has a switch. | ha, customizes | M |
| P4 | fan | Speed levels, modes, oscillation, direction. Speeds jump to max on some models (#1218, #1219, #1335). | `fan.py`. | equal | Map level lists to percentages without gaps; fixtures for the reported models. | ha | S |
| P5 | cover | Position, open/close/stop, dead zone. | `cover.py`. | equal | See E11. | ha | S |
| P6 | humidifier | Modes mapped to HA modes (v0.5.0). | `humidifier.py`. | equal | - | - | - |
| P7 | vacuum | State, start, stop, return home (falls back to battery start-charge). | `vacuum.py`. | equal | Room cleaning via spec actions where the model offers it. | ha | M |
| P8 | media_player | Speakers, TVs, TV boxes; state often unknown (#1282, #1570, #1566). | `media_player.py`. | equal | Playing state from the spec property, volume and mute; test that a speaker is never "unknown" after the first read. | ha | S |
| P9 | water_heater | Yes. | `water_heater.py`. | equal | - | - | - |
| P10 | event | Spec events. Central hub "virtual events" show a generic name (#1878, #1431) and a future timestamp (#1829). | `event.py`; HA device triggers in progress (`p1a`). | equal | Device triggers (p1a). Name virtual events after the scene or button that fired them, and stamp with receive time. | ha (p1a) | S |
| P11 | notify | Actions with input (speaker play text, execute command). | `notify.py`, built for actions with input (`entities.py`). | equal | - | - | - |
| P12 | text | Only in "action debug" mode, to send an action with parameters. | `text.py` for writable string properties. | equal | - | - | - |
| P13 | lock | No lock platform. Lock state and events come through sensors and events; users cannot get state (#1450, #1213, #1233). | `lock.py`, plus BLE lock events with method and key id (`unihome/ble/`). | ahead | - | - | - |
| P14 | time | None. | `time.py`. | ahead | - | - | - |
| P15 | alarm_control_panel | None. | `alarm_control_panel.py` (arming service). | ahead | - | - | - |
| P16 | device_tracker | Watches as trackers (v0.4.0); location precision complaints (#1478). | None. | behind | `device_tracker` for watches and trackers with GCJ-02 to WGS-84 conversion and an accuracy attribute. | entities, ha | M |
| P17 | update (firmware) | No update entity; firmware version shown in the device page. | No firmware version, no update entity (`runtime.py` `device_info` has no `sw_version`). | behind | `sw_version` from the device list now; read-only `update` entity with the latest version from the cloud later. | ha, cloud | S |
| P18 | camera | None. | None. | equal | Cloud stream address and motion clips (P2). | ha, cloud | L |
| P19 | remote (IR) | None (IR remote models blocked). | None. | equal | IR remote and IR AC/TV (P2). | ha | L |
| P20 | scene | None. Mi Home scenes only show up as central hub virtual events. | No scene platform. `request_api` allows the scene list and run endpoints (`const.py` `CLOUD_API_ALLOW`). | ahead | `scene` entities for Mi Home manual scenes (run through the cloud), refreshed with renew_devices. | ha, cloud | M |

### 1.5 Actions, services and Xiaomi extras

| # | Feature | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1 | HA services | None. "Action debug" adds a text entity per action that takes parameters. | 8 services with responses (`services.py`, `services.yaml`): set_property, get_property, call_action, send_command, request_api (allow-listed), get_token, get_bindkey, renew_devices. | ahead | - | - | - |
| S2 | XiaoAI speakers | Notify entities for "play text" and "execute text" actions. Their state shows unknown (#1293); some speakers lose entities after an update (#1566). | Notify entities from the same spec actions; `call_action` service. No dedicated speaker service. | equal | `intelligent_speaker` service (text, execute or say, silent flag) that picks the right spec action per model. | ha, customizes | S |
| S3 | Mi Home scenes and automations | Not listed or run. | Run through `request_api` only. | ahead | See P20. | ha, cloud | M |
| S4 | Tokens and BLE keys | Not shown. | `get_token` / `get_bindkey` services, masked unless asked; keys page in the panel. | ahead | - | - | - |

### 1.6 Operations: notifications, diagnostics, logs, resources

| # | Feature | How xh does it | UniHome today | Verdict | What UniHome must do to be clearly better | Owner | Effort |
| --- | --- | --- | --- | --- | --- | --- | --- |
| O1 | User notifications | Persistent notifications for login errors, network state, central hub connection state and (opt-in) devices that were added, removed or went offline. Flaps produce repeated notices (#1868). | None in HA. Status and logs are only in the panel. | behind | HA repair issues (not persistent notifications) for: login expired, central hub down for more than 60 s, cert renewal failed. Opt-in device added/removed summary. Each issue clears itself when the cause is gone. | ha | S |
| O2 | Diagnostics download | None. | Entry and device diagnostics with redaction (masked IPs, no secrets) and router per-path stats (`diagnostics.py`). | ahead | Add spec urn, customizes applied, last 50 bus events for the device. | ha | S |
| O3 | Logs | HA logger; sensitive values hidden since v0.4.1. | Panel log page with a 500-line buffer and secret scrubbing (`runtime.py` `scrub`), log level setting. | ahead | - | - | - |
| O4 | Latency visibility | None. | Per-device, per-path p50/p99 in the panel (`runtime.py` `path_metrics`). | ahead | Diagnostic sensor per device (opt-in) with active path and p50. | ha | S |
| O5 | Resource use | Python deps: construct, paho-mqtt, numpy, psutil, cryptography. One thread per paho MQTT connection, a `ping` subprocess every 30 s, LAN probes every 5 to 45 s. | No extra pip requirements (`manifest.json` `requirements: []`). asyncio only. Daemon measured at 41 MB RSS idle, 0.3 loop wakeups/s, about 3 KB per entity (`docs/perf.md` section 4). | ahead | Measure both inside the same HA install (RSS, CPU, wakeups) with 50 and 500 devices and publish the numbers. | perf | S |
| O6 | Latency | Central hub and LAN round trips are network-bound; cloud adds hundreds of ms. Not measured publicly. | Own code adds 0.1 to 0.3 ms per request plus 0.2 ms router overhead; writes wait 5 ms for coalescing (H1, being fixed by `fix2`). | ahead | Finish H1 to H6 (fix2). Real-device comparison on one plug: toggle to state change through xh's hub path vs UniHome's best path. | router (fix2), perf | S |
| O7 | Stale state | Push only for most paths, so a missed push leaves the state wrong until reload. The most common issue class (see section 3). | Push from every source plus a safety poll every 60 s (`runtime.py` `start_polling`, `poll_interval`) and adaptive miio polling. | ahead | Re-read all subscribed properties after any transport reconnect, and re-read a device that has been silent longer than its usual report interval. | ha, router | S |
| O8 | Event replay after reconnect | Router reboot fires button events again and runs automations (#1512). | Not handled explicitly. | behind | Drop events older than the reconnect time or already seen (same did, eiid and timestamp). Test with a replaying fake. | ha, core | S |
| O9 | Update behaviour | HACS or git checkout. Releases have moved unique_ids and entity_ids; rule files need a manual refresh after editing. | Options changes apply without HA restart (stack rebuild, pins live). No HACS metadata yet. | equal | `hacs.json`, a release checklist with the E9 id test, and a changelog. | ha, docs | S |
| O10 | system_health | None. | None. | equal | Add: cloud reachable, paths up, devices online. | ha | S |

---

## 2. Summary counts

Counted over the 75 rows above (section 1.1 to 1.6).

| Verdict | Count |
| --- | --- |
| behind | 14 |
| equal | 30 |
| ahead | 31 |

Rows marked "in progress" by other lanes (C2 flaky test, C8, C11, C12, C15, C16, C17, P10, O6)
are judged on `main` as it is now.

---

## 3. Top 15 user pain points in xh's issues and how UniHome answers each

Taken from the last 400 issues (#1196 to #1884), ranked by how many issues and comments each
theme has. Counts are keyword-based and approximate.

| # | Pain point (example issues) | UniHome answer | Status |
| --- | --- | --- | --- |
| 1 | Device state stops updating until the integration is reloaded (#1446, #1334, #1234, #1373, #1220, #1458, #1379, #1391, #1307, #1456; about 33 issues) | Several push sources per device plus a 60 s safety poll; O7 adds re-read after reconnect and on silence. | partly done; O7 in backlog P0-2 |
| 2 | Entities "no longer provided" after an HA core or integration update (#1632, #1635, #1687, #1746) | unique_id is did + key; E9 freezes the format with a test and never moves an id across platforms. | backlog P0-4 |
| 3 | OAuth login fails, redirect URL tied to `homeassistant.local` (#1769, #1831, #1569, #1718, #1716, #1650, #1275, #1443, #1850) | QR login with the Mi Home app: no redirect URL, no browser tab. | done (A1) |
| 4 | After the token expires, logging in again keeps failing (#1787) | HA reauth flow with QR, local paths keep running meanwhile. | backlog P0-1 |
| 5 | Central hub device-list timeout disables local control until restart (#1791, #1679) | central transport reconnects with backoff; router fails over per call. | done, fault test in P0-8 |
| 6 | Everything offline when the internet is down although the hub is on the LAN (#1438, #1586, #1482) | Saved account snapshot, local transports need no cloud at run time. | needs proof test, P0-8 |
| 7 | Central hub flaps and floods notifications (#1868, #1417, #1203) | No notification per flap; repair issue only after 60 s down (O1); router uses another path meanwhile. | backlog P0-6 |
| 8 | Switching between several hubs or gateways breaks control (#1735, #1312) | Each hub is a router path with its own breaker and latency stats. | done, test in P1-9 |
| 9 | Power and energy readings slow, zero or wrong unit (#1325, #1526, #1243, #1503, #1489) | Customizes poll power properties faster; E7/E8 fix units and energy state class. | backlog P1-6 |
| 10 | Model-specific gaps: missing power button, fan speed jumps, no direction or swing (#1277, #1218, #1219, #1335, #1261, #1386) | 499 customizes model patterns already applied; own urn patch format (E2) so each fix is data plus a fixture. | partly done; P1-3 |
| 11 | Door locks show no state or miss events (#1450, #1213, #1233, #1354, #1846) | Lock platform and direct BLE lock events with method and key id. | done (P13) |
| 12 | Central hub virtual events show a generic name and wrong time (#1878, #1829, #1431) | Name events after their source and use receive time (P10). | backlog P1-7 |
| 13 | Speakers and TVs show "unknown", notify state unknown (#1282, #1293, #1570, #1436, #1566) | media_player state from playing-state; `intelligent_speaker` service (S2). | backlog P1-8 |
| 14 | Unknown models come up as "NA" or fail to import (#1779, #1585, #1591, #1539) | Generic entities for any spec; device still created when spec fetch fails (E10); Aqara sensors through gateways or BLE. | backlog P1-10 |
| 15 | Router redial or reboot leaves Wi-Fi devices stale and replays button events (#1519, #1512) | Re-read after reconnect (O7) and drop replayed events (O8). | backlog P0-3 |

---

## 4. Prioritised backlog

Each item names the owner module and states acceptance criteria a coding lane can test with
loopback fakes only (no real hosts, see `docs/lanes/COMMON.md`).

### P0 (closes a "behind" that users hit, or proves an "ahead" claim)

| ID | Item | Owner | Effort | Acceptance criteria |
| --- | --- | --- | --- | --- |
| P0-1 | HA reauth flow with QR | ha, cloud | S | A cloud call raising the account auth error starts `entry.async_start_reauth`; the reauth step shows the QR; after a successful fake scan every cloud transport resumes without reloading the entry; local transports never stop. Tests in `tests/ha/`. |
| P0-2 | Re-read after reconnect and on silence | ha, router | S | When any transport reports reconnected, every device it serves gets one batched read within 2 s. A device silent for 3x its median report gap (min 5 min) gets one read. No more than 1 extra read per device per minute. Tests with a fake that drops pushes. |
| P0-3 | Drop replayed events | ha, core | S | An event with the same did, siid, eiid and source timestamp as one already delivered, or stamped before the last reconnect of its path, is not fired to HA. Test: fake gateway replays 10 events after reconnect, HA sees 0 new events, a fresh event still fires. |
| P0-4 | Freeze entity ids | ha, entities | S | Fixture specs for at least 30 models produce a stored list of (unique_id, platform); a test fails when any pair changes. A migration helper renames ids in the entity registry when a change is intended. |
| P0-5 | Import filters and home picker | ha, panel | M | Options gain homes, rooms, connection types, models and devices, each include or exclude, with AND/OR. The panel shows the matching count before saving. Excluded devices have no HA device, are not polled and not subscribed. Applied without HA restart. |
| P0-6 | Repair issues, debounced | ha | S | Repair issues for: login expired, central hub unreachable for more than 60 s, cert renewal failed. A hub that comes back within 60 s raises nothing. Each issue deletes itself when the cause clears. zh-Hans and en strings. |
| P0-7 | Firmware version on the device page | ha, cloud | S | `sw_version` set from the account device list (and from the hub or LAN info when that is newer). Test checks the HA device registry entry. |
| P0-8 | Offline boot and hub fault tests | ha, stack, central | S | With the cloud fake unreachable from start: central, miio, xiaomihub and BLE devices come up online and accept a set within 5 s. Central device-list timeout once, then recovery: all devices online again without restart. |
| P0-9 | Central cert renewal | cloud, central | S | Cert renewed when less than 3 days remain or after a TLS auth failure; the transport reconnects with the new cert; expiry date shown in panel status; key and cert never logged (test greps the log). |
| P0-10 | Entity names in the user's language | spec, entities | M | Spec translations fetched and cached with the spec instance. With HA language zh-Hans, entity names for the fixture models are Chinese; English fallback when a key is missing; user rename in HA wins. |

### P1 (feature parity where xh is equal or slightly better, plus visible wins)

| ID | Item | Owner | Effort | Acceptance criteria |
| --- | --- | --- | --- | --- |
| P1-1 | Multiple accounts in one entry | stack, ha, cloud | M | Two fake accounts in different regions; a device shared into both appears once; logging out of one removes only its cloud-only devices. |
| P1-2 | UI languages to 13 | ha, panel | M | `translations/` and `frontend/i18n.js` cover de, en, es, fr, it, ja, nl, pt, pt-BR, ru, tr, zh-Hans, zh-Hant; test checks key parity across files. |
| P1-3 | Own spec patch format | customizes | M | urn-keyed filter / modify / add data file loaded at start and on "refresh spec"; schema validated; one fixture per patched model; applied before customizes. |
| P1-4 | LAN push subscribe | miio | M | Devices that accept LAN subscription push changes without polling; polling stops for them; fallback to polling when the subscription lapses. Loopback fake test. |
| P1-5 | QR login inside the config flow | ha | S | A new user reaches devices in at most 3 clicks plus one scan without opening the panel; flow test counts steps. |
| P1-6 | Energy and units | entities, customizes | S | Display precision from the spec step; W/kW and Wh/kWh normalised; every energy-capable fixture model yields an energy sensor with `total_increasing`. |
| P1-7 | Event naming and timestamps | ha (after p1a) | S | Central hub virtual events carry the source name; the HA event time is the receive time. |
| P1-8 | Speaker service and media state | ha, customizes | S | `intelligent_speaker` service (text, mode, silent) chooses the right action per model; speaker media_player never stays unknown after the first read. |
| P1-9 | Multi-hub routing test | central, router | S | Two central hubs proxy one device; pulling one hub moves the device to the other within one request; panel shows the switch. |
| P1-10 | Spec-missing devices | entities, ha | S | When the spec fetch fails, the HA device still exists with availability and a "spec missing" diagnostic entity; diagnostics include the model and urn for a report. |
| P1-11 | Per-entity display options | customizes, panel | S | Binary sensor as text or boolean, cover dead zone 0 to 5 %, cover reverse; edited in the panel, applied live. |
| P1-12 | Refresh spec | spec, ha | S | Panel button and service re-fetch the spec for one or all devices and rebuild entities without changing unique_ids (P0-4 test still passes). |
| P1-13 | Same-host benchmark vs xh | perf | S | Published table: RSS, CPU per minute, loop wakeups per second with 50 and 500 fake devices in one HA install. Done without running xh code against any real device. |
| P1-14 | device_tracker | entities, ha | M | Watches and trackers create a tracker with converted coordinates and accuracy; conversion tested against known points. |

### P2 (long tail; xh lacks these too, each is a clear "ahead")

| ID | Item | Owner | Effort | Acceptance criteria |
| --- | --- | --- | --- | --- |
| P2-1 | Mi Home scenes as HA scenes | ha, cloud | M | Manual scenes listed per home become `scene` entities; activating one calls the run endpoint; list refreshed by renew_devices. |
| P2-2 | Firmware update entity (read-only) | ha, cloud | M | `update` entity shows installed and latest version; no install action. |
| P2-3 | Cameras | ha, cloud | L | Cloud stream address and motion clip list for supported models. |
| P2-4 | IR remotes | ha | L | `remote` entity with learned codes for IR hubs. |
| P2-5 | system_health | ha | S | Cloud reachable, paths up, devices online counts on the HA system health page. |
| P2-6 | Region hint | cloud, panel | S | After login with no devices, the other regions are checked and the one with homes is suggested. |
| P2-7 | Area naming rule | ha | S | Option: room, home + room, or none; never overwrites a manual area. |
| P2-8 | Path diagnostic sensor | ha | S | Opt-in sensor per device with active path and p50 latency. |

---

## 5. Notes on other docs (for the owners, not changed here)

* `docs/PARITY.md` section 1.3 says xh has "no services, no diagnostics": still true at v0.5.0.
  Its UniHome columns describe `main` at `64f02c8` (before the HA integration merged) and count
  the HA platforms, services, diagnostics and zh-Hans/en strings as missing; they now exist
  (`custom_components/unihome/`). The PARITY owner should refresh those columns.
* `docs/PARITY.md` says xh has no lock platform only implicitly (it lists 18 platforms without
  lock). This file makes it explicit (P13), because locks are a top complaint.
* `docs/PARITY.md` lists xh's LAN profile list as 808 models; the v0.5.0 file has 823.
