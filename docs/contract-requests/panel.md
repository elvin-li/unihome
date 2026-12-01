# Contract requests from lane `panel` (for lane ha / integrator)

1. **New websocket command `unihome/path_set {did, path | null}` -> `{did, path}`.**
   The panel's per-device "Switch path" needs it. `path` is a router path name
   (`Router.name_of`); `null` returns the device to automatic choice. The router
   currently has no pin API, so this also needs a small router addition
   (e.g. `TransportRouter.pin(did, name | None)` that puts that path first in
   `candidates(did)` while it is healthy) and `pinned` in each device payload.
   Until then the panel shows the select and the command can return an error;
   the panel shows the error as a toast.

2. **Payload shapes** for the ten listed commands and the subscription are
   written in `docs/ui.md` ("Websocket API the panel uses"). They reuse
   `Router.snapshot()`, `EntityDesc`, `LoginStart` / `LoginStatus` and the
   `gateway_root.panel` dicts unchanged. Please implement them as written or
   tell lane panel what differs.

3. **Per-entity `entity_id`** in `unihome/devices`, so cards read live state from
   `hass.states` and control through normal HA services. No extra control
   commands are needed.

4. **Static path** `/unihome_static` serving the whole `frontend/` folder (the
   panel imports `./i18n.js` and `./mdi-icons.js`); registration snippet in
   `docs/ui.md`.

5. **Settings schema**: `settings_get` returns `schema` (field list with defaults
   and zh/en labels) next to `options`; manual BLE keys are stored as
   `options.ble_bindkeys = {mac: hex}` and must never be echoed back in
   `unihome/devices` (only `bindkey: "set" | "missing"`).

6. `root_execute` must re-check the confirm word server side.
