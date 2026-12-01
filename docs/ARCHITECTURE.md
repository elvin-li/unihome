# UniHome architecture (contract for all lanes)

UniHome is one local-first control stack for MIoT devices. It merges the best
ideas of three upstream projects and our own xiaomihub / esphome-xiaomi-mesh work:

| Source | License | What we take | How |
| --- | --- | --- | --- |
| AlexxIT/XiaomiGateway3 | MIT | rooted-gateway access (telnet/ssh enable, in-gateway MQTT), Zigbee/BLE/Mesh message decoding, MiBeacon parsers | may vendor code into `third_party/xg3/` with MIT notice |
| al-one/hass-xiaomi-miot | Apache-2.0 | MIoT-spec -> entity mapping, miio LAN, cloud HTTP fallback, per-model customizes | may vendor into `third_party/miot/` with NOTICE |
| XiaoMi/ha_xiaomi_home | Xiaomi non-commercial, HA-only | protocol knowledge only: OAuth2 cloud, cloud MQTT, central hub local MIPS (TLS MQTT), spec filters | **clean-room only. Never copy its code or text.** Our code is original. |
| elvin-li/xiaomihub | ours | local standby hub, MQTT bridge (lib/ha_mqtt.py), BLE/Mesh 2.0 gateway, central pack | integrate via MQTT and import adapters |
| elvin-li/esphome-xiaomi-mesh | ours | ESP32 BLE proxy -> Mesh/MiBeacon | adapter in `unihome/ble/` |

Python >= 3.11, asyncio everywhere, stdlib + `cryptography` + `aiohttp` only.
No blocking I/O in the event loop. No threads unless a lane documents why.

## Layers

```
 HA custom_components/unihome   |   unihome.daemon (standalone, MQTT HA discovery)
                     \               /
                      unihome.core.Hub   (device registry, spec engine, entity map)
                              |
                      unihome.router.TransportRouter (lowest latency first, failover)
     /         |            |              |               |             \
 xiaomihub   gateway_root  central_mips   miio_lan     cloud_mqtt     cloud_http
 (local MQTT) (rooted hub)  (hub TLS MQTT) (UDP 54321)  (push)         (fallback)
```

Default priority (lower = tried first), measured latency can reorder within 2x:
`xiaomihub=10, gateway_root=20, central_mips=30, miio_lan=40, cloud_mqtt=60, cloud_http=80`.

## Shared contracts (do not change without the integrator)

* `unihome/core/types.py` - `DeviceInfo`, `PropKey`, `PropValue`, `ActionCall`,
  `Event`, `TransportKind`, `TransportHealth`.
* `unihome/transports/base.py` - `Transport` ABC. Every transport implements it.
* `unihome/core/bus.py` - `EventBus` for push updates (props, events, availability).

## Lane ownership

Each lane owns ONLY its directory plus its tests under `tests/<lane>/`.
Shared files (`pyproject.toml`, `unihome/core/types.py`, `unihome/transports/base.py`,
`unihome/core/bus.py`, this doc, README) are owned by the integrator.
A lane that needs a contract change writes `docs/contract-requests/<lane>.md`.

| Lane | Owns |
| --- | --- |
| core | `unihome/core/` (except the 3 shared files), `tests/core/` |
| miio | `unihome/transports/miio_lan/`, `tests/miio/` |
| cloud | `unihome/transports/cloud/`, `tests/cloud/` |
| central | `unihome/transports/central_mips/`, `tests/central/` |
| gwroot | `unihome/transports/gateway_root/`, `third_party/xg3/`, `tests/gwroot/` |
| xhub | `unihome/transports/xiaomihub/`, `tests/xhub/` |
| router | `unihome/router/`, `tests/router/` |
| ha | `custom_components/unihome/`, `tests/ha/` |
| daemon | `unihome/daemon/`, `unihome/cli/`, `addon/`, `Dockerfile`, `tests/daemon/` |
| ble | `unihome/ble/`, `tests/ble/` |

## Safety rules (hard)

1. The live family network is off limits during development. Never connect to,
   scan, root, or send packets to 192.168.1.0/24, the production hub
   192.168.1.202, or the running xiaomihub. All tests use fakes, loopback and
   recorded fixtures.
2. Rooting a router/gateway is a user action. Code that enables telnet/ssh or
   writes to a device defaults to `dry_run=True` and needs an explicit
   `--i-understand` flag. Never auto-run on startup.
3. The xiaomihub transport must never advertise mDNS or claim primary role. It is
   a client of the local hub, read/write via MQTT only. (Past incident: a local
   hub advertising as primary knocked the production central offline.)
4. No secrets in code, logs or fixtures. Tokens redacted in logs.
5. Write nothing outside the repo. Repo lives on /Volumes/PhotoVault.

## Performance targets

* Local command round trip (xiaomihub / gateway_root / central_mips): p50 < 30 ms.
* miio LAN: one UDP round trip per batched `get_properties` (batch up to 16 props).
* Push first: polling only for devices without push, adaptive interval.
* Idle daemon RSS < 60 MB, zero busy loops.

## Tests

`.venv/bin/python -m pytest -q` from repo root. pytest-asyncio auto mode.
Every lane ships unit tests with fakes; no network.
