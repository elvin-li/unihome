"""P0-4: (unique_id, platform) of every entity of 32 fixture models is frozen.

A failure here means an upgrade would orphan users' entities (new entity_id, lost history,
broken automations). If the change is intended, add a row to
``custom_components/unihome/migrate.py:UNIQUE_ID_RENAMES`` and regenerate the golden file with
``UNIHOME_GOLDEN_WRITE=1 .venv/bin/python -m pytest -q tests/xa/test_golden_ids.py``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from unihome.core.types import DeviceInfo, TransportKind

from custom_components.unihome.migration.legacy import async_migrate_unique_ids, renamed_unique_id
from .conftest import DOMAIN
from .specs import GOLDEN

GOLDEN_FILE = Path(__file__).parent / "fixtures" / "entity_ids.json"


def golden_devices() -> list[DeviceInfo]:
    return [DeviceInfo(did=f"9{i:03d}", model=m, name=m, urn=GOLDEN[m]["type"], protocol="wifi")
            for i, m in enumerate(sorted(GOLDEN), 1)]


async def test_entity_ids_are_frozen(hass, harness):
    assert len(GOLDEN) >= 30
    for model, doc in GOLDEN.items():
        harness.spec_loader.add(doc, model=model)
    harness.add(TransportKind.XIAOMIHUB, golden_devices())
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    got = sorted([e.unique_id, e.entity_id.split(".", 1)[0]]
                 for e in hass.config_entries.entities[entry.entry_id])
    models = {d.did: d.model for d in golden_devices()}
    doc = {"note": "unique_id, platform per fixture model; see test_golden_ids.py before editing",
           "models": len(GOLDEN), "entities": [[uid, plat, models[uid.split("_", 1)[0]]] for uid, plat in got]}
    if os.environ.get("UNIHOME_GOLDEN_WRITE") == "1":
        rows = ",\n".join("  " + json.dumps(r) for r in doc["entities"])
        GOLDEN_FILE.write_text(f'{{"note": {json.dumps(doc["note"])},\n "models": {doc["models"]},\n'
                               f' "entities": [\n{rows}\n ]}}\n', encoding="utf-8")
    want = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    assert {d.split("_", 1)[0] for d, _ in got} == set(models), "every model yields an entity"
    missing = [e for e in want["entities"] if e not in doc["entities"]]
    added = [e for e in doc["entities"] if e not in want["entities"]]
    assert not missing and not added, f"unique ids changed: missing={missing} added={added}"


def test_renamed_unique_id():
    renames = (("sensor", "sensor_3_1", "sensor_power"),)
    assert renamed_unique_id("9001_sensor_3_1", "sensor", renames) == "9001_sensor_power"
    assert renamed_unique_id("9001_sensor_3_1", "switch", renames) is None
    assert renamed_unique_id("9001_sensor_3_11", "sensor", renames) is None
    assert renamed_unique_id("sensor_3_1", "sensor", (("sensor", "sensor_3_1", "x"),)) is None


async def test_migration_moves_registry_entries(hass):
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import entity_registry as er

    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, unique_id=DOMAIN)
    reg = er.async_get(hass)
    a = reg.async_get_or_create("sensor", DOMAIN, "9001_sensor_3_1", config_entry=entry,
                                suggested_object_id="kettle_power")
    reg.async_get_or_create("sensor", DOMAIN, "9002_sensor_3_1", config_entry=entry)
    reg.async_get_or_create("sensor", DOMAIN, "9002_sensor_power", config_entry=entry)   # taken
    other = reg.async_get_or_create("sensor", "other", "9003_sensor_3_1", config_entry=entry)
    n = await async_migrate_unique_ids(hass, entry, (("sensor", "sensor_3_1", "sensor_power"),))
    assert n == 1
    assert a.unique_id == "9001_sensor_power" and a.entity_id == "sensor.kettle_power"
    assert reg.async_get_entity_id("sensor", DOMAIN, "9002_sensor_3_1") is not None
    assert other.unique_id == "9003_sensor_3_1"
    assert await async_migrate_unique_ids(hass, entry, ()) == 0
