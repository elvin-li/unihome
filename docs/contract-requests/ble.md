# Contract requests from lane `ble`

1. `TransportKind` has no BLE member. BLE props and events are published with
   `source=None` (xiaomihub-sourced ones carry `TransportKind.XIAOMIHUB`).
   Request: either allow `source=None` as "local radio" in the router, or add `TransportKind.BLE`.
2. `bus.AVAILABILITY` requires a `TransportKind` source, so the adapter publishes no
   availability for BLE devices. Passive sensors have no online state; the daemon may
   derive staleness from the last `PropValue.ts`.
3. Key provider hook (zero config). The daemon should construct
   `unihome.ble.CachedKeyProvider`, fill it from the cloud account sync with
   `BleKeyInfo(mac, bindkey, did, model, name, hub_did)` and call
   `BleAdapter.forget_cache()` after each `replace()`. Mesh keys (net key, app key,
   device keys, iv index, node addresses) are handed over the same way via
   `BleAdapter.set_mesh(MeshDecoder, [MeshNode])`.
4. Settings: `unihome.ble.BleSettings` (all defaults). The daemon stores it in its single
   settings file under a `ble` key and passes `BleSettings.from_dict(...)`. No BLE-only UI.
