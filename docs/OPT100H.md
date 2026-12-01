# UniHome 100h build + optimisation loop

Started 2026-12-01 ~12:40 CST. User: 「MQTT这些要用户没有感知的直接配置好。整个界面、图标、功能、性能，全面100小时完善优化，超级多线程不要停」

## Rules for every round
* Product = HA custom integration `custom_components/unihome` (HACS), full stack in HA,
  one sidebar panel, one-step config flow (see docs/lanes/UI_CONFIG.md).
* The link to local hubs is invisible to the user and need NOT be MQTT. User (12:45):
  「也不一定用mqtt,就是延迟最小,最节约资源的方式」. Pick per link the lowest-latency,
  lowest-resource channel, automatically, no user field:
  1. Same host: Unix domain socket or loopback, persistent stream, length-prefixed binary
     or compact JSON lines, push both ways, no broker in between.
  2. LAN: one persistent TCP (or UDP for fire-and-forget) connection straight to the hub,
     no broker hop; keepalive only when idle.
  3. MQTT only as a fallback when the hub offers nothing else (existing xiaomihub bridge or
     HA's own MQTT entry, reused, never a new broker).
  xiaomihub gets a small native "unihome link" endpoint (in the xiaomihub repo, later round,
  user-approved deploy only) so UniHome can skip MQTT. Measure: p50/p99 latency, CPU, RSS per channel.
  Enabling anything on xiaomihub is ONE button in the panel, never silent.
* Safety: no packet to 192.168.1.0/24, 192.168.1.202 or the live xiaomihub during dev.
  Root/device writes default dry-run. Never advertise mDNS. Never push main of other repos.
* Lanes run in worktrees under /Volumes/PhotoVault/ai-offload/unihome-lanes/<lane>,
  branch lane/<lane>, merged into main by the conductor only when the full suite is green.
* Throttling: if lanes die from throttling, next wave uses fewer lanes (min 2), or do it inline.
  Opus for judgement/non-trivial code, Sonnet for routine code, Haiku for mechanical.
* Never delete earlier rounds' rows below; append.

## Backlog (conductor picks top items each round)
| # | Item | Owner lane | State |
| --- | --- | --- | --- |
| B1 | Fix gwroot 3 failing tests, finish rooted gateway (WIP 7c6bab4) | gwroot | todo |
| B2 | Finish `unihome/stack.py` build_stack + daemon tests (WIP e5a3155) | stack | todo |
| B3 | Merge HA lane; wire stack into HA integration | ha | running |
| B4 | Invisible auto link: fastest, lightest channel per hub (UDS > direct TCP/UDP > MQTT fallback) + benchmarks | link | todo |
| B5 | Contract: TransportKind.BLE, Transport.ping(), TransportHealth.state, AccountSnapshot in types | integrator | todo |
| B6 | Hub accepts router partial failures (code -1), Hub re-publishes entity-level updates | core | todo |
| B7 | Cloud account sync -> tokens, bindkeys, central cert, rooms->areas, all automatic | wiring | todo |
| B8 | Panel UI polish: design system, dark/light via HA theme vars, device cards, live latency chart, zh/en | panel | todo |
| B9 | Icons: integration brand icon/logo (SVG -> png 256/512 for HA brands), per-device-type mdi mapping | brand | todo |
| B10 | Performance: p50 latency benchmarks per transport, startup time, RSS, zero polling for push devices | perf | todo |
| B11 | Entity coverage: port model customizations from hass-xiaomi-miot (Apache-2.0) for top 200 models | entities | todo |
| B12 | XG3 parity: zigbee/ble/mesh converter coverage vs XiaomiGateway3 device list | gwroot | todo |
| B13 | Security review: secrets redaction, root wizard confirm, no mDNS advertise, TLS verify | review | todo |
| B14 | HACS packaging: hacs.json, manifest, translations, README zh/en, CI workflow, ruff | release | todo |
| B15 | End-to-end test: fake devices on every transport -> HA entities -> panel commands | e2e | todo |
| B16 | Create private repo elvin-li/unihome and push main | release | done R0 (user asked to push now) |
| B17 | Upstream sync: scripts/upstream_sync.py + daily CI issue; vendor updates for XG3/miot, clean-room notes for xiaomi_home | sync | done R0 (base) |
| B18 | Platform plugin API: `unihome/platforms/<name>/` = transports + device catalog, so new ecosystems plug in without touching core | platforms | todo |
| B19 | Aqara: local Aqara hubs (M1S/M2/M3/E1, LAN API + rooted mosquitto like XG3), Aqara cloud fallback | aqara | todo |
| B20 | More ecosystems via the plugin API: Matter (via HA matter server), Tuya local, Yeelight LAN, Zigbee2MQTT/ZHA import, ESPHome BLE proxy | platforms | todo |

## Round log
| Round | Time | Lanes | Result |
| --- | --- | --- | --- |
| R0 | 12:40 | core miio cloud central gwroot xhub router ha daemon ble | 7 merged (279 tests); gwroot/daemon throttled (WIP committed); ha running |
