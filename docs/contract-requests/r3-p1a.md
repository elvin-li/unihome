# Contract requests from lane r3-p1a (XG3 catalog, BLE/Mesh catalogs, device triggers)

No shared contract file was changed. The pieces below are ready on this lane's side; they need a
call site in files other lanes own before users see them.

## 1. gwroot bridge: pass the device model to the converters (`unihome/transports/gateway_root/mqtt_bridge.py`)

* `_handle_zigbee`: look up `self.devices[did].model` and call
  `zigbee_conv.decode_report(payload, res_map=self.config.res_map, model=model)` and
  `zigbee_conv.decode_event(..., model=model)`. Explicit `res_map` still wins.
* `set_props` / `get_props`: `zigbee_conv.encode_set(did, values, model=model)`; `encode_get`
  already writes `res_name` params for synthetic lumi keys.
* `_handle_miio`: `ble_conv.decode_ble_event(payload, model=model)` puts gateway BLE on the
  same virtual BLE spec as the passive BLE adapter (`unihome/ble/objects.py`). This changes the
  (siid, piid) of gateway BLE props; existing tests in `tests/gwroot/test_bridge.py` assert the
  old mapping, so gwroot should switch deliberately.
* Write replies for lumi keys arrive as `params` with `res_name`; with `model` passed they decode
  to the same synthetic keys, so the existing collect-by-key logic works unchanged.

## 2. core Hub: catalog entities when there is no usable spec (`unihome/core/hub.py`)

`Hub.entities(did)` returns `[]` for legacy lumi Zigbee devices (no MIoT spec) and has no
per-model sets for BLE. Proposed fallback order when the spec is missing (or for `protocol`
`zigbee` devices with a `lumi.` model whose catalog entry is lumi-addressed):

1. `unihome.transports.gateway_root.converters.zigbee.entities_for(model)` for Zigbee,
2. `unihome.ble.catalog.entities_for(model, info.protocol)` for `ble` / `mesh`.

Both return `unihome.core.entities.EntityDesc` lists using the existing platforms.

## 3. Synthetic lumi keys

Legacy lumi resources `"a.b.c"` map to `PropKey(siid=0x10000 + a*256 + b, piid=c)`
(`converters/catalog.py: lumi_key / lumi_res_name`). Real MIoT siids are < 256. The router,
the panel and diagnostics should treat siid >= 0x10000 as "lumi resource" (display with
`lumi_res_name`).

## 4. HA strings (`custom_components/unihome/strings.json`, ha lane)

Device triggers work without translations (HA shows the raw type). For nicer labels add
`device_automation.trigger_type` entries for the common catalog types (`single`, `double`,
`hold`, `release`, `flip90`, `flip180`, `tap`, `slide`, `shake`, `rotate`, `vibration`, `tilt`,
`drop`, `motion`, `button_1_single` ...) and `trigger_subtype.action`.
