# third_party/xg3 attribution

Small vendored parts of **AlexxIT/XiaomiGateway3** (MIT License, Copyright (c) 2020 AlexxIT).
The full license text is in [`LICENSE.md`](LICENSE.md).

The files under `upstream/` are copied **unmodified** from the upstream repository. They are
data for UniHome, never imported at runtime (they need zigpy and the XG3 runtime).
`catalog.py` (UniHome code) reads `upstream/core/devices.py` and `upstream/core/converters/const.py` with `ast` and writes the
shipped catalog `unihome/transports/gateway_root/converters/data/xg3_devices.json.gz`
(`.venv/bin/python third_party/xg3/catalog.py`; `--check` reports a stale catalog).
The remaining `upstream/core/converters/*.py` files (`base.py`, `lumi.py`, `mesh.py`, `mibeacon.py`, `zigbee.py`) are offline reference snapshots only and are not used for code generation or runtime execution.

UniHome's interpreters of that catalog
(`unihome/transports/gateway_root/converters/{catalog,semantics,zigbee}.py`, `unihome/ble/catalog.py`)
are original UniHome code written from the documented converter behaviour.
`_supplemental_entries()` (Python) and `supplemental_xg3_entries()` (`rust/unihome_core/build.rs`) are UniHome
data; for the upstream models they list under `upstream`, they replace the upstream entry and merge in the
upstream converters for properties they do not already cover.

| UniHome file | Upstream path | Commit | Date |
| --- | --- | --- | --- |
| `upstream/core/devices.py` | `custom_components/xiaomi_gateway3/core/devices.py` | `9d98b3a4058fcc7fd6f8c53a0ff6be185361e035` | 2026-12-29 |
| `upstream/core/converters/base.py` | `custom_components/xiaomi_gateway3/core/converters/base.py` | same | 2026-12-29 |
| `upstream/core/converters/const.py` | `custom_components/xiaomi_gateway3/core/converters/const.py` | same | 2026-12-29 |
| `upstream/core/converters/lumi.py` | `custom_components/xiaomi_gateway3/core/converters/lumi.py` | same | 2026-12-29 |
| `upstream/core/converters/mesh.py` | `custom_components/xiaomi_gateway3/core/converters/mesh.py` | same | 2026-12-29 |
| `upstream/core/converters/mibeacon.py` | `custom_components/xiaomi_gateway3/core/converters/mibeacon.py` | same | 2026-12-29 |
| `upstream/core/converters/zigbee.py` | `custom_components/xiaomi_gateway3/core/converters/zigbee.py` | same | 2026-12-29 |
| `LICENSE.md` | `LICENSE.md` | same | 2026-12-29 |
| `unihome/.../converters/data/xg3_devices.json.gz` | generated from `devices.py` above | same | 2026-12-29 |
