# unihome daemon (standalone service, no Home Assistant needed)

```
unihome run -c /config/unihome.json        # start (add --demo for in-memory fake devices)
unihome devices | get | set | action | latency   # clients of the daemon's HTTP API
unihome root-plan --host <ip> --model <m>  # prints a dry-run plan, never connects
```

The daemon builds the event bus and hub through a `StackFactory`
(`unihome.daemon.integration.default_stack_factory`), then exposes:

1. **MQTT with Home Assistant discovery.** Own minimal MQTT 3.1.1 client (asyncio, QoS 0/1,
   retain, will, TLS, auto-reconnect). Discovery under `homeassistant/<component>/<node>_<did>/<object>/config`.
   Components: sensor, binary_sensor, switch, light (on/off, brightness, kelvin), number, select, button.
2. **HTTP JSON API** (aiohttp, default `127.0.0.1:8099`, optional bearer token): `/healthz`,
   `/metrics` (Prometheus), `/api/devices`, `/api/props`, `/api/action`, `/api/latency`.
3. **CLI** `unihome` (this package, `unihome.cli.main`).

## MQTT topics (`B` = base_topic, `N` = node_id, `D` = device id with non-`[A-Za-z0-9_-]` replaced by `_`)

| Topic | Direction | Content |
| --- | --- | --- |
| `B/N/status` | out, retained, will | `online` / `offline` |
| `B/N/D/availability` | out, retained | `online` / `offline` (online while any transport reports the device online) |
| `B/N/D/<object>/state` | out, retained | `ON`/`OFF`, number, option label or text |
| `B/N/D/<object>/brightness`, `/color_temp` | out, retained | light extras (device scale, kelvin) |
| `B/N/D/<object>/set` | in | `ON`/`OFF`, number or option label |
| `B/N/D/<object>/brightness/set`, `/color_temp/set` | in | integer |
| `B/N/D/<object>/press` | in | any payload calls the button's action |

Retained command messages are ignored so a stale command never re-fires after a reconnect.
Home Assistant's `homeassistant/status = online` triggers a full republish.

## What the daemon expects from the rest of UniHome

See `interfaces.py`. Required on the hub: `start/stop/list_devices/get_props/set_props/call_action`.
Optional (found with `getattr`): `entities_for(DeviceInfo)` returning `EntitySpec` or dicts of the same
fields (the spec-to-entity map), `health()` returning `TransportHealth` rows, `latency()` returning
`{transport: {...}}`. Config `devices[].entities` overrides `entities_for`.

## Configuration

One JSON file (default `$UNIHOME_CONFIG`, else `/config/unihome.json`, else `./unihome.json`); every key is optional and a
missing file means defaults. `ConfigStore` validates and writes it atomically (mode 0600). Environment overrides file values: `UNIHOME_MQTT_{HOST,PORT,USERNAME,PASSWORD}`,
`UNIHOME_HTTP_{HOST,PORT,TOKEN}`, `UNIHOME_LOG_LEVEL`. Keep secrets in the environment.

## Safety

* `run` never sends anything to a device by itself; transports do, and they are built only from
  the `transports:` section.
* `root-plan` prints text only and opens no socket.
* The HTTP API binds to loopback by default and warns when bound elsewhere without a token.
* Tokens and passwords are redacted from reprs, device JSON and logs.

## Packaging

* `Dockerfile` (repo root): python:3.12-slim, multi-stage, non-root uid 10001, `/config` volume,
  healthcheck on `/healthz`. `docker buildx build --platform linux/amd64,linux/arm64,linux/arm/v7 .`
  armv7 needs `--build-arg PIP_EXTRA_INDEX_URL=https://www.piwheels.org/simple` for `cryptography` wheels.
* `addon/`: Home Assistant add-on (`config.yaml`, `build.yaml`, `run.sh`, `Dockerfile`). It runs on the
  host network, takes MQTT credentials from the Supervisor (or options), keeps the API on 127.0.0.1
  unless `http_token` is set, and keeps the transport list in `/config/unihome.json` (add-on config dir).
  `image:` points at a prebuilt `ghcr.io/elvin-li/unihome-{arch}`; build with `addon/Dockerfile` from the repo root.
  The add-on image runs as root under s6 like other HA add-ons; the standalone image does not.
