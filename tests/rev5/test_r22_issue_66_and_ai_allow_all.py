"""Regression tests for GitHub Issue #66 (HA 2026.12 deprecations + PM2.5 units) and AI bulk allow."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.ecosystems.collect import _collect_ha_ecosystem_data  # noqa: E402
from custom_components.unihome.migration.legacy import async_prune_ghost_registry_entries  # noqa: E402
from custom_components.unihome.migration import (  # noqa: E402
    async_apply_migration,
    async_restore_backup,
    async_scan_migration,
)
from custom_components.unihome.runtime import UniHomeRuntime, get_device_by_did  # noqa: E402
from custom_components.unihome.sensor import UniHomeSensor, _normalize_ha_sensor_unit  # noqa: E402
from tests.ai1.conftest import fake_ai, session  # noqa: E402, F401
from tests.ai1.test_ha import KEY, _ai_on, _setup  # noqa: E402
from tests.ha.conftest import (  # noqa: E402, F401
    FakeConnection,
    harness,
    hass,
    light_info,
    plug_info,
    spec_loader,
    ws,
)
from unihome.core.entities import EntityDesc, Platform, PropRef  # noqa: E402
from unihome.core.types import DeviceInfo  # noqa: E402


class _StrictRegistryItems:
    """Simulates HA 2026.12 DeviceRegistryItems / EntityRegistryItems where mapping access fails."""

    def __init__(self, entries: list[Any], key_attr: str) -> None:
        self._entries = entries
        self._key_attr = key_attr

    def __iter__(self):
        return iter(self._entries)

    def _boom(self, op: str) -> Any:
        raise AssertionError(f"Deprecated mapping call .{op}() must not be used")

    def values(self):
        return self._boom("values")

    def keys(self):
        return self._boom("keys")

    def items(self):
        return self._boom("items")

    def get(self, _k: Any, _default: Any = None) -> Any:
        return self._boom("get")

    def __getitem__(self, _k: Any) -> Any:
        return self._boom("__getitem__")

    def __contains__(self, _k: Any) -> bool:
        return self._boom("__contains__")

    def add(self, entry: Any) -> None:
        self._entries.append(entry)

    def remove_by_key(self, key: Any) -> None:
        self._entries[:] = [e for e in self._entries if getattr(e, self._key_attr) != key]


@dataclass
class _StrictDeviceEntry:
    id: str
    identifiers: set[tuple[str, str]]
    config_entry_id: str
    connections: set[tuple[str, str]] = field(default_factory=set)
    area_id: str | None = None
    name: str | None = None
    name_by_user: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    sw_version: str | None = None
    labels: set[str] = field(default_factory=set)
    disabled_by: Any = None
    via_device_id: str | None = None

    @property
    def config_entries(self) -> Any:
        raise AssertionError("Deprecated DeviceEntry.config_entries must not be accessed")


@dataclass
class _StrictEntityEntry:
    entity_id: str
    platform: str
    unique_id: str
    domain: str
    config_entry_id: str | None = None
    device_id: str | None = None
    id: str = ""
    name: str | None = None
    original_name: str | None = None
    icon: str | None = None
    area_id: str | None = None
    disabled_by: Any = None
    hidden_by: Any = None
    aliases: set[str] = field(default_factory=set)
    labels: set[str] = field(default_factory=set)
    options: dict[str, Any] = field(default_factory=dict)


class _StrictDeviceRegistry:
    def __init__(self, entries: list[_StrictDeviceEntry]) -> None:
        self._entries = entries
        self.devices = _StrictRegistryItems(entries, "id")

    def async_get(self, device_id: str) -> _StrictDeviceEntry | None:
        return next((e for e in self._entries if e.id == device_id), None)

    def async_get_device_by_identifier(
        self, identifier: tuple[str, str], config_entry_id: str | None = None
    ) -> _StrictDeviceEntry | None:
        for e in self._entries:
            if identifier in e.identifiers and (config_entry_id is None or e.config_entry_id == config_entry_id):
                return e
        return None

    def async_update_device(self, device_id: str, **kwargs: Any) -> _StrictDeviceEntry | None:
        d = self.async_get(device_id)
        if d is not None:
            for k, v in kwargs.items():
                setattr(d, k, v)
        return d

    def async_remove_device(self, device_id: str) -> None:
        self.devices.remove_by_key(device_id)


class _StrictEntityRegistry:
    def __init__(self, entries: list[_StrictEntityEntry]) -> None:
        self._entries = entries
        self.entities = _StrictRegistryItems(entries, "entity_id")

    def async_get(self, entity_id: str) -> _StrictEntityEntry | None:
        return next((e for e in self._entries if e.entity_id == entity_id), None)

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> str | None:
        for e in self._entries:
            if e.domain == domain and e.platform == platform and e.unique_id == unique_id:
                return e.entity_id
        return None

    def async_update_entity(self, entity_id: str, **kwargs: Any) -> _StrictEntityEntry | None:
        e = self.async_get(entity_id)
        if e is None:
            return None
        new_id = kwargs.pop("new_entity_id", None)
        for k, v in kwargs.items():
            setattr(e, k, v)
        if new_id:
            e.entity_id = new_id
        return e

    def async_update_entity_options(self, entity_id: str, domain: str, options: dict[str, Any] | None) -> None:
        e = self.async_get(entity_id)
        if e is not None:
            if options is None:
                e.options.pop(domain, None)
            else:
                e.options[domain] = dict(options)

    def async_remove(self, entity_id: str) -> None:
        self.entities.remove_by_key(entity_id)


def _install_strict_registries(monkeypatch: pytest.MonkeyPatch, dev_reg: _StrictDeviceRegistry, ent_reg: _StrictEntityRegistry, area_reg: Any) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    monkeypatch.setattr(dr, "async_get", lambda _h: dev_reg)
    monkeypatch.setattr(
        dr,
        "async_entries_for_config_entry",
        lambda reg, eid: [d for d in reg._entries if d.config_entry_id == eid],
        raising=False,
    )
    monkeypatch.setattr(er, "async_get", lambda _h: ent_reg)
    monkeypatch.setattr(
        er,
        "async_entries_for_config_entry",
        lambda reg, eid: [e for e in reg._entries if e.config_entry_id == eid],
        raising=False,
    )
    monkeypatch.setattr(ar, "async_get", lambda _h: area_reg)


@pytest.mark.asyncio
async def test_issue_66_ha_2026_12_strict_registries_no_deprecated_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    d_eco = _StrictDeviceEntry(id="d_esp", identifiers={(DOMAIN, "esphome:esp1")}, config_entry_id="ce_esp", name="ESP Node")
    d_ghost = _StrictDeviceEntry(id="d_ghost", identifiers={(DOMAIN, "1001.s2")}, config_entry_id="ce_uh")
    d_xh = _StrictDeviceEntry(id="d_xh", identifiers={("xiaomi_home", "u1_1001")}, config_entry_id="ce_xh", name="Xiao Lamp", model="yeelink.light.lamp1")
    d_uh = _StrictDeviceEntry(id="d_uh", identifiers={(DOMAIN, "1001")}, config_entry_id="ce_uh", name="Uni Lamp", model="yeelink.light.lamp1")
    dev_reg = _StrictDeviceRegistry([d_eco, d_ghost, d_xh, d_uh])

    e_eco = _StrictEntityEntry(entity_id="sensor.esp_1", platform="esphome", unique_id="esp1_t", domain="sensor", config_entry_id="ce_esp", device_id="d_esp", id="re1")
    e_xh = _StrictEntityEntry(entity_id="light.study_lamp", platform="xiaomi_home", unique_id="xiaomi_home.light_1001_s_2", domain="light", config_entry_id="ce_xh", device_id="d_xh", id="re2")
    e_uh = _StrictEntityEntry(entity_id="light.1001_light_2", platform=DOMAIN, unique_id="1001_light_2", domain="light", config_entry_id="ce_uh", device_id="d_uh", id="re3")
    ent_reg = _StrictEntityRegistry([e_eco, e_xh, e_uh])

    area_reg = SimpleNamespace(async_get_area=lambda aid: None)
    _install_strict_registries(monkeypatch, dev_reg, ent_reg, area_reg)

    entries = [
        SimpleNamespace(entry_id="ce_esp", domain="esphome", title="ESPHome", disabled_by=None, data={}),
        SimpleNamespace(entry_id="ce_xh", domain="xiaomi_home", title="Xiaomi Home", disabled_by=None, data={}),
        SimpleNamespace(entry_id="ce_uh", domain=DOMAIN, title="UniHome", disabled_by=None, data={}),
    ]
    fake_hass = SimpleNamespace(
        data={DOMAIN: {}},
        states=SimpleNamespace(get=lambda _eid: None),
        config=SimpleNamespace(config_dir=str(tmp_path), path=lambda *p: str(tmp_path.joinpath(*p))),
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: [e for e in entries if dom is None or e.domain == dom],
            async_get_entry=lambda cid: next((e for e in entries if e.entry_id == cid), None),
        ),
    )

    # 1. eco_collect with strict 2026.12 registries
    eco = _collect_ha_ecosystem_data(fake_hass, {})
    assert len(eco["groups"]["esphome"]) == 1

    # 2. migrate.async_prune_ghost_registry_entries when async_entries_for_config_entry fallback runs
    from homeassistant.helpers import device_registry as dr

    monkeypatch.delattr(dr, "async_entries_for_config_entry", raising=False)
    rem_devs, _ = await async_prune_ghost_registry_entries(fake_hass, SimpleNamespace(entry_id="ce_uh"))
    assert rem_devs == 1 and dev_reg.async_get("d_ghost") is None

    # 3. migration scan, apply, and restore with strict registries
    plan = await async_scan_migration(fake_hass, sources=["xiaomi_home"])
    assert len(plan["matches"]) >= 1
    res = await async_apply_migration(fake_hass, plan, backup=True, sources=["xiaomi_home"])
    assert res["applied"] is True
    assert e_uh.entity_id == "light.study_lamp"
    assert e_xh.entity_id == "light.study_lamp_migrated_backup"
    rest = await async_restore_backup(fake_hass, res["backup_id"])
    assert "light.study_lamp" in rest["restored_entities"]

    # 4. get_device_by_did & runtime._lookup_ha_device without mapping access
    assert get_device_by_did(dev_reg, "1001", "ce_uh") is d_uh
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = fake_hass
    rt.entry = SimpleNamespace(entry_id="ce_uh")
    rt._did_to_dev_id = None
    rt._reg_idx_src = None
    rt._reg_idx_fp = None
    assert rt._lookup_ha_device(dev_reg, "1001") is d_uh

    # 5. Also verify get_device_by_did fallback loop when async_get_device_by_identifier is absent
    dev_reg_no_ident = SimpleNamespace(devices=dev_reg.devices, async_get=dev_reg.async_get)
    assert get_device_by_did(dev_reg_no_ident, "1001", "ce_uh") is d_uh


def test_issue_66_sensor_pm25_unit_defaults_and_micro_sign_normalization() -> None:
    rt = SimpleNamespace(
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        hub=SimpleNamespace(device=lambda did: DeviceInfo(did=did, model="zhimi.airp.mb5", name="Purifier")),
        device_info=lambda i: {"identifiers": {(DOMAIN, i.did)}},
        display_for=lambda did, key: {},
        last_changed=lambda did, ref: None,
        entity_available=lambda did, ref: True,
        value=lambda did, siid, piid: 18,
    )
    info = DeviceInfo(did="2001", model="zhimi.airp.mb5", name="Purifier")

    # Case 1: PM2.5 sensor whose MIoT spec omitted unit -> gets HA canonical Greek mu unit
    d_missing = EntityDesc(
        platform=Platform.SENSOR,
        key="sensor_3_6",
        name="PM2.5",
        siid=3,
        props={"value": PropRef(3, 6)},
        device_class="pm25",
        unit=None,
    )
    s_missing = UniHomeSensor(rt, info, d_missing)
    assert s_missing.native_unit_of_measurement == "\u03bcg/m³"

    # Case 2: PM2.5 sensor with U+00B5 micro sign from MIoT unit table -> normalized to U+03BC
    d_micro = EntityDesc(
        platform=Platform.SENSOR,
        key="sensor_3_7",
        name="PM2.5 Micro",
        siid=3,
        props={"value": PropRef(3, 7)},
        device_class="pm25",
        unit="\u00b5g/m³",
    )
    s_micro = UniHomeSensor(rt, info, d_micro)
    assert s_micro.native_unit_of_measurement == "\u03bcg/m³"

    # Case 3: TVOC in ppb -> coerced to volatile_organic_compounds_parts so unit/class stay valid
    assert _normalize_ha_sensor_unit("volatile_organic_compounds", "ppb") == (
        "volatile_organic_compounds_parts",
        "ppb",
    )
    d_tvoc = EntityDesc(
        platform=Platform.SENSOR,
        key="sensor_3_8",
        name="TVOC",
        siid=3,
        props={"value": PropRef(3, 8)},
        device_class="volatile_organic_compounds",
        unit="ppb",
    )
    s_tvoc = UniHomeSensor(rt, info, d_tvoc)
    assert s_tvoc.native_unit_of_measurement == "ppb"


@pytest.mark.asyncio
async def test_ai_allow_bulk_select_and_clear_all(harness, session, fake_ai, ws) -> None:  # noqa: F811
    entry, _rt = await _setup(harness, session, fake_ai, ai={**_ai_on(fake_ai), "api_key": KEY, "allowed": []})

    _c, _i, res = await ws("unihome/ai_allow", dids=["1001", "1002", "1001"], allowed=True)
    assert res == {"allowed": ["1001", "1002"]}

    _c, _i, res2 = await ws("unihome/ai_allow", dids=["1001", "1002"], allowed=False)
    assert res2 == {"allowed": []}

    _c, _i, err = await ws("unihome/ai_allow", dids=["1001", "no_such_dev"], allowed=True)
    assert err[0] == "not_found"

    _c, _i, unauth = await ws("unihome/ai_allow", admin=False, dids=["1001"], allowed=True)
    assert unauth[0] == "unauthorized"
    assert entry.options["ai"]["allowed"] == []
