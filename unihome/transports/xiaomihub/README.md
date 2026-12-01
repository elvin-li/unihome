# xiaomihub transport (kind XIAOMIHUB, priority 10)

Client of our local xiaomihub. Zero config: `XiaomiHubTransport(bus)` is enough.

## How the hub is found (read-only, passive)
1. HTTP `GET /api/ha-bridge` on `127.0.0.1:18088`, then on the optional `host` hint.
   The answer names the broker the hub publishes to and its topic prefixes.
2. MQTT candidates, in order: that broker, `127.0.0.1:1883`, `127.0.0.1:18883`,
   `host:1883`, `host:18883`. An untrusted candidate is accepted only after a hub
   message shows up (`xiaomihub/bridge/availability` or a discovery config whose
   `device.via_device` is `xiaomihub_bridge`); otherwise the connection is closed.
3. Nothing found: state `searching`, retry with backoff 5 s .. 120 s. Broker refusing
   credentials: state `auth_required` (the panel can ask for username/password).

It never advertises mDNS, never publishes retained data, never claims primary and
never calls the hub's HTTP write routes. Everything it publishes is a command on
`<prefix>/mesh/<node>/set`.

## Topics (from xiaomihub `lib/ha_mqtt.py`)
| topic | direction | payload |
| --- | --- | --- |
| `xiaomihub/bridge/availability` | in | `online` / `offline`, retained |
| `homeassistant/{sensor,binary_sensor,switch}/<nid>/<key>/config` | in | retained discovery JSON |
| `xiaomihub/<nid>/state` | in | JSON: `sX_pY`, `switch`, `event` (`sX_eY`), MiBeacon keys, `rssi` |
| `xiaomihub/mesh/<nid>/set` | out | `{"method":"set_properties"|"action","node_id",...}` |

`nid` = `xh_` + sha1(did)[:10] (one way). Pushes use the real DID once it is known
(`register_dids`, other transports' `DEVICES` events, or the hub's topo graph);
until then `did` is the `xh_...` node id.

MiBeacon measurements have no siid/piid; they are exposed under virtual service
`SENSOR_SIID = 90` (see `protocol.SENSOR_PIIDS`).

## Semantics
* `get_props`: push cache only (the hub has no read request); `-4001` when nothing seen.
* `set_props` / `call_action`: fire-and-forget on the hub side. Code 0 = published.
  `confirm_timeout_s > 0` waits for the matching state push, else code `-4002`.
* `status()` returns a secret-free dict for the panel.
