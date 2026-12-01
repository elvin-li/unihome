# third_party/miot attribution

Data derived from **al-one/hass-xiaomi-miot** (Apache License 2.0, copyright its contributors).
The full license text is in `LICENSE` next to this file.

| UniHome file | Upstream path | Commit | Change |
| --- | --- | --- | --- |
| `unihome/core/customizes/data/miot_customizes.json` | `custom_components/xiaomi_miot/core/device_customizes.py` | `8ac4df7005aefb6a92ae5f66f53fa56e2e548c16` | Converted to JSON by `unihome.core.customizes.importer` (AST parse only, nothing executed). Keys normalised (comma lists to arrays, typo keys to canonical names); converter classes kept by name. |
| `unihome/core/customizes/data/miio2miot.json` | `custom_components/xiaomi_miot/core/miio2miot_specs.py` | `8ac4df7005aefb6a92ae5f66f53fa56e2e548c16` | Converted to JSON by `scripts/port_miot_miio2miot.py` (AST parse only, nothing executed); callbacks kept as `{"__code__": ...}` text and ignored. Read by `unihome/core/customizes/miio2miot.py` (original code). |

The matching and conversion code in `unihome/core/customizes/` is original UniHome code.

To refresh: `python -m unihome.core.customizes.importer <device_customizes.py> --sha <commit>`,
then update the commit above and `third_party/UPSTREAMS.json`.
