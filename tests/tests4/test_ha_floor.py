"""Guards for the minimum Home Assistant version (2026.9.0 in hacs.json & README) and native APIs."""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / "unihome"


def _ver(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


# The one place the floor is written in the tests. Raising it means changing hacs.json and README too.
FLOOR = "2026.9.0"


def test_floor_is_the_same_in_hacs_json_and_both_readme_languages() -> None:
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["homeassistant"] == FLOOR
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found = re.findall(r"Home Assistant (\d{4}\.\d+\.\d+)", readme)
    assert len(found) >= 2, "README should state the floor in the Chinese and the English section"
    assert set(found) == {FLOOR}


def test_manifest_and_hacs_do_not_contradict_the_floor() -> None:
    manifest = json.loads((COMPONENT / "manifest.json").read_text(encoding="utf-8"))
    assert "homeassistant" not in manifest  # the floor lives in hacs.json only
    assert _ver(FLOOR) >= _ver("2026.9.0")


def test_native_ha_2026_9_apis_without_legacy_shims() -> None:
    fan_src = (COMPONENT / "fan.py").read_text(encoding="utf-8")
    assert "FanEntityFeature.TURN_ON" in fan_src and "FanEntityFeature.TURN_OFF" in fan_src
    vacuum_src = (COMPONENT / "vacuum.py").read_text(encoding="utf-8")
    assert "VacuumActivity" in vacuum_src and "getattr(ha_vacuum" not in vacuum_src
    alarm_src = (COMPONENT / "alarm_control_panel.py").read_text(encoding="utf-8")
    assert "AlarmControlPanelState" in alarm_src and "_HAS_ALARM_CONTROL_PANEL_STATE" not in alarm_src
    ai_task_src = (COMPONENT / "ai_task.py").read_text(encoding="utf-8")
    assert "from homeassistant.components import ai_task" in ai_task_src


def test_no_event_loop_import_module_outside_preload() -> None:
    offenders: list[str] = []
    for path in sorted(COMPONENT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name == "_preload_sync_resources":
                continue
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "import_module"
                ):
                    offenders.append(f"{path.relative_to(COMPONENT)}:{sub.lineno}")
        # Check module-level / top-level import_module calls too
        for stmt in tree.body:
            if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for sub in ast.walk(stmt):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "import_module"
                    ):
                        offenders.append(f"{path.relative_to(COMPONENT)}:{sub.lineno}")
    assert not offenders, offenders


def _make_fan(monkeypatch: pytest.MonkeyPatch, feature_cls: Any) -> Any:
    from custom_components.unihome import fan as fan_mod

    monkeypatch.setattr(fan_mod, "FanEntityFeature", feature_cls)
    monkeypatch.setattr(fan_mod.UniHomeEntity, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(fan_mod.UniHomeFan, "has", lambda self, role: role == "speed")
    monkeypatch.setattr(fan_mod.UniHomeFan, "vlist", lambda self, role: [])
    monkeypatch.setattr(fan_mod.UniHomeFan, "desc_opts", {"speed_range": [1, 3]})
    ent = fan_mod.UniHomeFan.__new__(fan_mod.UniHomeFan)
    fan_mod.UniHomeFan.__init__(ent, None, None, None)
    return ent


def test_fan_declares_turn_on_off_with_ha_2026_9_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    from homeassistant.components.fan import FanEntityFeature

    fan = _make_fan(monkeypatch, FanEntityFeature)
    f = fan._attr_supported_features
    assert FanEntityFeature.TURN_ON in f and FanEntityFeature.TURN_OFF in f and FanEntityFeature.SET_SPEED in f


ENERGY_ITEM = {
    "mean_type": 0, "name": "n", "source": "sgcc", "statistic_id": "sgcc:x", "unit_class": "energy",
    "unit_of_measurement": "kWh",
    "stats": [{"start": "2026-11-01T00:00:00+08:00", "state": 1, "sum": 2}],
}

MONETARY_ITEM = {
    "mean_type": 0, "name": "cost", "source": "sgcc", "statistic_id": "sgcc:cost", "unit_class": None,
    "unit_of_measurement": "CNY",
    "stats": [{"start": "2026-11-01T00:00:00+08:00", "state": 3.5, "sum": 3.5}],
}


@pytest.mark.parametrize(("item", "expected_unit_class"), [(ENERGY_ITEM, "energy"), (MONETARY_ITEM, None)])
def test_statistics_metadata_uses_native_2026_9_schema(item: dict[str, Any], expected_unit_class: str | None) -> None:
    from homeassistant.components.recorder import statistics as ha_stats
    from homeassistant.components.recorder.models import statistics as ha_stat_models

    try:
        from custom_components.unihome.ecosystems.sgcc_hub import _stat_meta_kwargs
    except ImportError:
        from custom_components.unihome.ecosystems.sgcc_hub import _stat_meta_kwargs

    kw = _stat_meta_kwargs(ha_stats, ha_stat_models, item)
    assert kw == {
        "has_sum": True,
        "mean_type": ha_stats.StatisticMeanType.NONE,
        "name": item["name"],
        "source": "sgcc",
        "statistic_id": item["statistic_id"],
        "unit_class": expected_unit_class,
        "unit_of_measurement": item["unit_of_measurement"],
    }
    assert "has_mean" not in kw
    meta = ha_stat_models.StatisticMetaData(**kw)
    assert meta["mean_type"] == 0 and meta["unit_class"] == expected_unit_class


def test_statistics_publish_end_to_end_native_recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from homeassistant.components.recorder import statistics as ha_stats

    try:
        from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
    except ImportError:
        from custom_components.unihome.ecosystems.sgcc_hub import SgccHub

    pushed: list[Any] = []
    monkeypatch.setattr(ha_stats, "async_add_external_statistics", lambda hass, meta, rows: pushed.append((meta, rows)))
    hub = SgccHub(SimpleNamespace(config=None), SimpleNamespace(option=lambda k: {}), data_dir=tmp_path)
    assert hub._publish_statistics([ENERGY_ITEM, MONETARY_ITEM]) == 2
    assert len(pushed) == 2
    assert pushed[0][0]["unit_class"] == "energy" and pushed[1][0]["unit_class"] is None
    assert pushed[0][1][0]["sum"] == 2.0


def test_no_entity_attr_in_slots() -> None:
    """Entity subclasses must not place HA ``_attr_*`` fields in ``__slots__``."""
    offenders: list[str] = []
    for path in sorted(COMPONENT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "__slots__" for t in stmt.targets
                ):
                    if isinstance(stmt.value, (ast.Tuple, ast.List)):
                        for elt in stmt.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value.startswith("_attr_"):
                                offenders.append(f"{path.relative_to(COMPONENT)}:{node.name}.{elt.value}")
    assert not offenders, offenders


def test_stack_preloads_transport_modules_off_loop() -> None:
    """``unihome.stack`` must pre-import transport modules off-loop before instantiating transports."""
    stack_src = (ROOT / "unihome" / "stack.py").read_text(encoding="utf-8")
    assert "_preload_modules_sync" in stack_src
    assert "asyncio.to_thread(_preload_modules_sync" in stack_src
    assert "await stack._preload_modules(" in stack_src
    assert "await self._preload_modules(" in stack_src
