# UniHome panel (the one UI)

UniHome has exactly one interface: a sidebar panel inside Home Assistant. It is a
vanilla web component with no build step, in
`custom_components/unihome/frontend/`:

| File | What | Size |
| --- | --- | --- |
| `unihome-panel.js` | the `<unihome-panel>` element, all pages, CSS | ~60 KB |
| `i18n.js` | strings, Chinese first, English second | ~11 KB |
| `mdi-icons.js` | generated subset of Material Design Icons (Apache-2.0, Pictogrammers) | ~22 KB |
| `demo.html` | standalone demo with a mocked `hass` and mocked websocket commands | demo only |

The three modules together stay under 150 KB (checked by `tests/panel`).
Colours come only from HA theme variables (`--primary-color`,
`--card-background-color`, `--primary-text-color`, `--divider-color`,
`--success-color`, ...), so light and dark themes work without extra code.
Icons are inline SVG paths, so the panel does not depend on `<ha-icon>`.

Language: follows `hass.locale.language` (Chinese for `zh*` or when unknown,
English otherwise). The user can override it in Settings -> Panel; the choice is
kept in `localStorage["unihome.lang"]`.

## Pages

* **Overview**: device / online / offline / entity counts, one row per transport
  path (state, RTT, errors, sparkline), the device-weighted p50 latency trend, and
  a bar of how many devices use each path. A banner links to Cloud when not logged in.
* **Devices**: search (name, model, DID, room, IP, path), room filter, online
  filter. Live cards read state from `hass.states[entity_id]` and control through
  normal HA services (`light.turn_on`, `cover.open_cover`, `vacuum.start`,
  `lock.unlock` with a confirm, ...). Each card shows its current path and p50.
  Details show DID, model, protocol, p50/p95, fallbacks, every path with latency,
  and a **Switch path** select (`unihome/path_set`).
* **Hubs & links**: xiaomihub, central hubs, rooted gateways. Read-only status plus
  enable switches (`settings_set`). The rooted-gateway **wizard** is three steps:
  1. detect (`root_detect`, host + optional model),
  2. dry-run plan (`root_plan`), shown step by step with commands, manual steps and warnings,
  3. confirm: the Run button stays disabled until the user types the exact
     `confirm_token` from the plan; only then is `root_execute` sent.
     Plans that are not `auto_runnable` stop at step 2.
* **Cloud account**: status (user, region, device count, last sync), region
  select, QR login (`cloud_login_start` then `cloud_login_poll` every 2 s) and
  OAuth login (opens `url` in a new window) when `methods` includes `oauth`.
* **BLE / Mesh keys**: every `ble`/`mesh` device with key present / missing and
  its source. Keys are never shown. A missing key can be entered (32 hex digits),
  saved through `settings_set` as `options.ble_bindkeys[mac]`.
* **Logs**: level filter, text filter, follow, copy, live lines from the subscription.
* **Settings**: form built from the `schema` that `settings_get` returns, grouped
  by section, reset-to-default per field, one Save bar for all changes.

Navigation uses the route sub-path (`/unihome/devices`), so a page can be linked.
In narrow mode the header shows the HA menu button (`hass-toggle-menu`).

## Registration (lane ha)

```python
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig

await hass.http.async_register_static_paths([
    StaticPathConfig("/unihome_static", str(Path(__file__).parent / "frontend"), True),
])
await panel_custom.async_register_panel(
    hass,
    webcomponent_name="unihome-panel",
    frontend_url_path="unihome",
    sidebar_title="UniHome",
    sidebar_icon="mdi:home-automation",
    module_url="/unihome_static/unihome-panel.js",   # add ?v=<version> to bust caches
    embed_iframe=False,
    require_admin=True,
)
```

The whole `frontend/` folder must be served, because `unihome-panel.js` imports
`./i18n.js` and `./mdi-icons.js`.

## Websocket API the panel uses

All replies are JSON objects. Fields marked `?` may be missing; the panel shows `–`.

### `unihome/status` -> status

```json
{
  "version": "0.1.0",
  "counts": {"devices": 15, "online": 13, "offline": 2, "entities": 18},
  "transports": [
    {"name": "xiaomihub", "label": "xiaomihub", "kind": "xiaomihub",
     "state": "connected", "connected": true, "rtt_ms": 6.2, "errors": 0,
     "last_error": "", "devices": 4}
  ],
  "latency_history": {"xiaomihub": [6.1, 5.9, 6.4]},
  "cloud": {"logged_in": true, "user": "masked name", "region": "cn",
            "devices": 15, "last_sync": 1764560000, "methods": ["qr", "oauth"]},
  "hubs": {
    "xiaomihub": {"found": true, "name": "xiaomihub", "host": "10.0.0.5",
                  "state": "connected", "rtt_ms": 6.2, "devices": 4},
    "central": [{"did": "...", "name": "...", "host": "...", "state": "connected", "rtt_ms": 18, "devices": 2}],
    "gateways": [{"host": "...", "name": "...", "model": "lumi.gateway.mcn001",
                  "rooted": true, "state": "connected", "devices": 4}]
  }
}
```

`name` is the router path name (`Router.name_of`), `kind` a `TransportKind` value,
`state` a `TransportHealth.state` value. `latency_history` holds up to 60 recent
p50 samples per path, oldest first. `last_sync` is unix seconds.

### `unihome/devices` -> `{devices: [...], rooms: [...]}`

```json
{
  "did": "100002", "name": "客厅空调", "model": "xiaomi.aircondition.mt0",
  "room": "客厅", "protocol": "wifi", "online": true, "ip?": "10.0.0.41", "mac?": "...",
  "type?": "climate",
  "path": "central_mips", "kind": "central_mips", "p50_ms": 17.9, "p95_ms": 34,
  "circuit": "closed", "fallbacks": ["miio_lan", "cloud_http"], "pinned": null,
  "paths": [{"name": "central_mips", "kind": "central_mips", "p50_ms": 17.9,
             "available": true, "history?": [18.1, 17.5]}],
  "bindkey?": "set", "bindkey_source?": "cloud",
  "entities": [{"key": "climate_2", "platform": "climate", "name": "空调",
                "primary": true, "entity_id": "climate.living_ac",
                "device_class": null, "unit": null}]
}
```

`path/kind/p50_ms/p95_ms/circuit/fallbacks` are `Router.snapshot()[did]`.
`entities` are the core `EntityDesc` list plus the HA `entity_id`. Never send
tokens or keys: `bindkey` is only `"set"` or `"missing"`. `type` is optional; the
panel derives it from the model and primary platform.

### Cloud login

* `unihome/cloud_login_start {method: "qr"|"oauth", region}` ->
  `{flow_id, method, url, qr_image_url, expires_in}` (`LoginStart`).
* `unihome/cloud_login_poll {flow_id}` -> `{flow_id, method, state, error}` with
  `state` in `pending | done | error | expired` (`LoginStatus`). On `done` the
  integration syncs devices, rooms, tokens, bindkeys and the central cert, then
  pushes `cloud` and `devices` events.

### Rooted gateway wizard

These pass straight through to `unihome.transports.gateway_root.panel`:

* `unihome/root_detect {host, model?}` -> `detect(host, model=...)`.
* `unihome/root_plan {host, profile}` -> `plan(host, profile)` (`profile` is the detect dict).
* `unihome/root_execute {plan, confirm}` -> `execute(plan, confirm)`. The
  integration must re-check `confirm` itself; the panel's disabled button is only UX.

### Settings and logs

* `unihome/settings_get` -> `{options: {...}, schema: [field]}` where a field is
  `{key, type: "bool"|"int"|"float"|"str"|"select", default, section, section_label?: {zh, en},
  label?: {zh, en}, help?: {zh, en}, options?: [value | {value, label}], min?, max?, placeholder?, secret?}`.
* `unihome/settings_set {options: {key: value}}` -> `{options}` (merged, validated, saved in the entry options).
* `unihome/logs {limit}` -> `{lines: [{ts, level, logger, msg}]}`, newest last, secrets redacted.

### `unihome/path_set {did, path | null}` -> `{did, path}`

Pins a device to one path, `null` returns it to automatic choice. Requested in
`docs/contract-requests/panel.md`.

### Import filters (backlog P0-5)

Stored in the entry options as `filters` (no options flow; only the **Import** page edits them).
`filters = {homes: [name], rooms|connection|models|devices: {mode: "include"|"exclude", items: [str]}, logic: "or"|"and"}`.

* `unihome/filters_get` -> `{filters, choices: {homes, rooms, connection, models: [{value, count}], devices: [{did, name, model, room, home, connection}]}, preview}`.
* `unihome/filters_preview {filters}` -> `{total, included, excluded, included_dids}`; saves nothing.
* `unihome/filters_set {filters}` -> `{filters, preview}`. Applied live: newly excluded devices lose their
  HA device and entities, newly included ones are added, no reload. Excluded devices are not polled and
  get no entity updates. `unihome/devices` rows carry `excluded`, `unihome/status` carries `excluded` (count).

### Refresh spec and display options (P1-12, P1-11)

* `unihome/spec_refresh {did?}` -> `{devices, entities, failed: [did], specs}`. Re-fetches spec and
  translations for one device or all, rebuilds entities; unique ids do not change. Also the
  `unihome.refresh_spec` service (admins).
* `unihome/display_set {did, key, options}` -> `{did, key, display}`. Binary sensors:
  `{binary: "bool"|"text"|"both"}` (text adds a sensor `<unique_id>_text`); covers:
  `{dead_zone: 0..5, reverse: bool}`. Stored as entry option `display`, applied live. Entity rows in
  `unihome/devices` carry `display` with the effective values.

### `unihome/subscribe` (subscription)

Each message is `{event, data}`:

| event | data |
| --- | --- |
| `status` | partial status object (merged) |
| `latency` | `{path, p50_ms}` appended to the sparkline |
| `device` | partial device by `did`, or `{did, removed: true}` |
| `devices` | full `{devices, rooms}` |
| `log` | one log line |
| `cloud` | the `cloud` object |

## Brand

`custom_components/unihome/brand/`: `icon.svg` and `logo.svg` (original artwork,
a house whose paths meet in one hub node, teal-to-indigo, no lettering in the
icon), `icon.png` 256, `icon@2x.png` 512, `logo.png` 640x200, `logo@2x.png`.
`device_icons.json` is the mdi icon per device type, device class and transport
kind (generated from the panel's maps) for the ha lane's entity icons.

## Demo and screenshots

```sh
cd custom_components/unihome/frontend
python3 -m http.server 18934 --bind 127.0.0.1
# open http://127.0.0.1:18934/demo.html
```

Query options: `page=overview|devices|hubs|cloud|keys|logs|settings`,
`theme=dark`, `lang=en`, `narrow=1`, `frame=390` (phone width), `expand=<did>`,
`wizard=1..4`, `cloud=0`, `cloudflow=hold`, `shot=1` (no live updates).
All demo data is fake; nothing leaves the page.

Screenshots in `docs/ui/`:

| | |
| --- | --- |
| ![overview](ui/overview.png) | ![devices](ui/devices.png) |
| ![devices dark en](ui/devices-dark-en.png) | ![hubs](ui/hubs.png) |
| ![wizard plan](ui/wizard-plan.png) | ![wizard run](ui/wizard-run-en.png) |
| ![cloud qr](ui/cloud-qr.png) | ![keys](ui/keys.png) |
| ![logs](ui/logs-dark.png) | ![settings](ui/settings.png) |
| ![mobile](ui/mobile-dark.png) | |

## Tests

`.venv/bin/python -m pytest -q tests/panel`: size budget, imports, the
websocket command set matches this doc and the demo mock, theme-only colours,
no private LAN or token-like strings, brand PNG sizes, icon map, JS syntax, and a
Node smoke test that renders every page in both languages, checks escaping, and
checks that `root_execute` is never sent without the exact confirm word.
