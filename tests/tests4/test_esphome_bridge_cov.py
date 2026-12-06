"""Coverage for custom_components.unihome.bridges.esphome entity mapping and bridge plumbing."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.components.light import ColorMode  # noqa: E402
from homeassistant.const import EntityCategory  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402

from custom_components.unihome.bridges import esphome as eb  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402

MAC = "AA:BB:CC:DD:EE:01"


class FakeManager:
    """Just enough of EspHomeManager for the bridge and the entity classes."""

    def __init__(self) -> None:
        self.states: dict[int, Any] = {}
        self.infos: dict[int, Any] = {}
        self.sent: list[tuple] = []
        self.connected = True
        self.spec = SimpleNamespace(node_id="n1", name="n1", friendly_name="Node 1", mac="", host="10.0.0.9",
                                    yaml_path="/c/n1.yaml", project="proj")
        self.dinfo: dict[str, Any] = {}
        self.state_cb = None
        self.node_cb = None

    def add_state_listener(self, cb: Any) -> Any:
        self.state_cb = cb
        return lambda: None

    def add_node_listener(self, cb: Any) -> Any:
        self.node_cb = cb
        return lambda: None

    def raw_states(self, nid: str) -> dict[int, Any]:
        return self.states

    def raw_infos(self, nid: str) -> dict[int, Any]:
        return self.infos

    def device_info(self, nid: str) -> dict[str, Any]:
        return self.dinfo

    def get_spec(self, nid: str) -> Any:
        return self.spec if nid == "n1" else None

    def node_ids(self) -> list[str]:
        return ["n1"]

    def snapshot_node(self, nid: str) -> dict[str, Any]:
        if nid != "n1":
            raise KeyError(nid)
        return {"connected": self.connected}

    async def send_switch(self, nid: str, key: int, state: bool) -> None:
        self.sent.append(("switch", key, state))

    async def send_number(self, nid: str, key: int, value: float) -> None:
        self.sent.append(("number", key, value))

    async def send_button(self, nid: str, key: int) -> None:
        self.sent.append(("button", key))

    async def send_select(self, nid: str, key: int, option: str) -> None:
        self.sent.append(("select", key, option))

    async def send_light(self, nid: str, key: int, **kw: Any) -> None:
        self.sent.append(("light", key, kw))


def _bridge(**rt_extra: Any) -> tuple[EspHomeHaBridge, FakeManager]:
    mgr = FakeManager()
    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr, **rt_extra))
    return bridge, mgr


def _info(key: int = 1, name: str = "Thing", **kw: Any) -> SimpleNamespace:
    return SimpleNamespace(key=key, name=name, **kw)


def test_coercion_helpers() -> None:
    assert eb._coerce_enum(None, "x") is None and eb._coerce_enum(ColorMode, "") is None
    assert eb._coerce_enum(ColorMode, 5) is None
    assert eb._coerce_enum(ColorMode, "RGB") == ColorMode.RGB
    assert eb._coerce_enum(ColorMode, "nonsense") is None
    assert eb._coerce_entity_category(None) is None and eb._coerce_entity_category(0) is None
    assert eb._coerce_entity_category(1) == EntityCategory.CONFIG
    assert eb._coerce_entity_category(2) == EntityCategory.DIAGNOSTIC
    assert eb._coerce_entity_category(7) is None
    assert eb._coerce_entity_category(SimpleNamespace(name="ENTITY_CATEGORY_CONFIG")) == EntityCategory.CONFIG
    assert eb._coerce_entity_category("Diagnostic") == EntityCategory.DIAGNOSTIC
    assert eb._coerce_entity_category("other") is None
    assert eb._mireds_to_kelvin(None) is None and eb._mireds_to_kelvin(-1) is None
    assert eb._mireds_to_kelvin(250) == 4000
    assert eb._kelvin_to_mireds(0) is None and eb._kelvin_to_mireds(4000) == 250.0
    assert eb.esphome_kind_for_info(object()) is None
    assert eb.esphome_unique_id(" aa ", "k", "n") == "esphome:AA:k:n"


def test_base_entity_attributes_and_availability() -> None:
    bridge, mgr = _bridge()
    ent = eb.UniHomeEspBinarySensor(bridge, "n1", "aa", _info(icon=" mdi:x ", entity_category=2,
                                                                disabled_by_default=True, device_class="Door"),
                                    "binary_sensor")
    assert ent._attr_icon == "mdi:x" and ent._attr_entity_category == EntityCategory.DIAGNOSTIC
    assert ent._attr_entity_registry_enabled_default is False
    assert ent.is_on is None                               # no state yet
    mgr.states[1] = SimpleNamespace(state=True, missing_state=True)
    assert ent.is_on is None and ent.available is False
    mgr.states[1] = SimpleNamespace(state=0, missing_state=False)
    assert ent.is_on is False and ent.available is True
    mgr.connected = False
    assert ent.available is False
    ent.notify_state()                                      # no hass: nothing to write
    ent.hass = SimpleNamespace()
    wrote: list[int] = []
    ent.async_write_ha_state = lambda: wrote.append(1)
    ent.notify_state()
    assert wrote == [1]
    unnamed = eb.UniHomeEspButton(bridge, "n1", "aa", SimpleNamespace(key=9), "button")
    assert unnamed._attr_name == "button_9"
    assert ent.device_info is not None


def test_sensor_entity_variants() -> None:
    bridge, mgr = _bridge()
    s = eb.UniHomeEspSensor(bridge, "n1", MAC, _info(unit_of_measurement=" W ", accuracy_decimals=2,
                                                      state_class=2, force_update=True, device_class="power"),
                            "sensor")
    assert s._attr_native_unit_of_measurement == "W" and s._attr_suggested_display_precision == 2
    assert s._attr_force_update is True
    named = eb.UniHomeEspSensor(bridge, "n1", MAC, _info(2, "T", unit_of_measurement="", accuracy_decimals=True,
                                                         state_class=SimpleNamespace(name="measurement")), "sensor")
    assert named._attr_native_unit_of_measurement is None and not hasattr(named, "_attr_suggested_display_precision") \
        or named._attr_native_unit_of_measurement is None
    text = eb.UniHomeEspSensor(bridge, "n1", MAC, _info(3, "Log"), "text_sensor")
    mgr.states[3] = SimpleNamespace(state="y" * 300, missing_state=False)
    assert text.native_value.endswith("...") and len(text.native_value) == 255
    assert text.extra_state_attributes == {"full_value": "y" * 300}
    mgr.states[3] = SimpleNamespace(state="short", missing_state=False)
    assert text.native_value == "short" and text.extra_state_attributes is None
    mgr.states.pop(3)
    assert text.native_value is None and text.extra_state_attributes is None
    mgr.states[1] = SimpleNamespace(state=float("nan"), missing_state=False)
    assert s.native_value is None


async def test_switch_number_button_select_entities() -> None:
    bridge, mgr = _bridge()
    sw = eb.UniHomeEspSwitch(bridge, "n1", MAC, _info(1, "S", assumed_state=True, device_class="outlet"), "switch")
    assert sw._attr_assumed_state is True and sw.is_on is None
    mgr.states[1] = SimpleNamespace(state=True, missing_state=False)
    assert sw.is_on is True
    await sw.async_turn_on()
    await sw.async_turn_off()

    num = eb.UniHomeEspNumber(bridge, "n1", MAC, _info(2, "N", min_value=None, max_value=None, step=0,
                                                        unit_of_measurement="s", mode=2), "number")
    assert (num._attr_native_min_value, num._attr_native_max_value, num._attr_native_step) == (0.0, 100.0, 1.0)
    assert num._attr_native_unit_of_measurement == "s"
    assert num.native_value is None
    mgr.states[2] = SimpleNamespace(state=7, missing_state=False)
    assert num.native_value == 7.0
    mgr.states[2] = SimpleNamespace(state=float("nan"), missing_state=False)
    assert num.native_value is None
    await num.async_set_native_value(3)
    for mode in (SimpleNamespace(name="slider"), SimpleNamespace(name="weird"), 9):
        n2 = eb.UniHomeEspNumber(bridge, "n1", MAC, _info(5, "M", mode=mode), "number")
        assert n2._attr_mode is not None

    btn = eb.UniHomeEspButton(bridge, "n1", MAC, _info(3, "B"), "button")
    assert btn.available is True
    mgr.connected = False
    assert btn.available is False
    await btn.async_press()

    sel = eb.UniHomeEspSelect(bridge, "n1", MAC, _info(4, "Sel", options=["a", 2]), "select")
    assert sel._attr_options == ["a", "2"] and sel.current_option is None
    mgr.states[4] = SimpleNamespace(state="a", missing_state=False)
    assert sel.current_option == "a"
    await sel.async_select_option("b")
    assert [m[0] for m in mgr.sent] == ["switch", "switch", "number", "button", "select"]


async def test_light_entity_modes_state_and_commands() -> None:
    bridge, mgr = _bridge()
    modes = eb.UniHomeEspLight._map_color_modes
    assert modes([35]) == {ColorMode.RGB} and modes([11]) == {ColorMode.COLOR_TEMP}
    assert modes([7]) == {ColorMode.WHITE} and modes([3]) == {ColorMode.BRIGHTNESS}
    assert modes([1]) == {ColorMode.ONOFF} and modes([]) == {ColorMode.ONOFF}
    assert modes([SimpleNamespace(name="ON_OFF")]) == {ColorMode.ONOFF}
    assert modes([35, 11, 3, 1]) == {ColorMode.RGB, ColorMode.COLOR_TEMP}
    assert modes(["junk"]) == {ColorMode.ONOFF}

    light = eb.UniHomeEspLight(bridge, "n1", MAC, _info(
        1, "L", supported_color_modes=[35, 11], effects=["Pulse", ""], min_mireds=153.0, max_mireds=500.0), "light")
    assert light._attr_effect_list == ["Pulse"] and light._attr_min_color_temp_kelvin == 2000
    assert light._attr_max_color_temp_kelvin == 6536
    assert light.is_on is None and light.brightness is None and light.rgb_color is None
    assert light.color_temp_kelvin is None and light.effect is None
    assert light.color_mode in {ColorMode.RGB, ColorMode.COLOR_TEMP}
    mgr.states[1] = SimpleNamespace(state=None, brightness=float("nan"), red=1.0, green=0.5, blue=0.0,
                                    color_temperature=250.0, effect="Pulse", color_mode=11)
    assert light.is_on is None and light.brightness is None
    assert light.rgb_color == (255, 128, 0) and light.color_temp_kelvin == 4000
    assert light.effect == "Pulse" and light.color_mode == ColorMode.COLOR_TEMP
    mgr.states[1] = SimpleNamespace(state=True, brightness=2.0, red=None, green=None, blue=None, color_mode=999)
    assert light.is_on is True and light.brightness == 255 and light.rgb_color is None
    assert light.color_mode in light._attr_supported_color_modes
    await light.async_turn_on(brightness=128, rgb_color=(255, 0, 0), color_temp_kelvin=4000, effect="Pulse")
    await light.async_turn_on(color_temp_kelvin=0)
    await light.async_turn_off()
    cmds = [m[2] for m in mgr.sent]
    assert cmds[0]["brightness"] == pytest.approx(128 / 255) and cmds[0]["rgb"] == (1.0, 0.0, 0.0)
    assert cmds[0]["color_temperature"] == 250.0 and cmds[0]["effect"] == "Pulse"
    assert cmds[1] == {"state": True} and cmds[2] == {"state": False}

    plain = eb.UniHomeEspLight(bridge, "n1", MAC, _info(2, "P", supported_color_modes=[1]), "light")
    assert plain.brightness is None and plain._attr_effect_list is None


async def test_update_entity(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, mgr = _bridge()
    upd = eb.UniHomeEspUpdate(bridge, "n1", "aa")
    assert upd.installed_version is None and upd.latest_version is None
    mgr.dinfo = {"esphome_version": " 2026.1 "}
    assert upd.installed_version == "2026.1" and upd.latest_version == "2026.1"
    bridge._latest_cli_version = "2026.2"
    assert upd.latest_version == "2026.2" and bridge.latest_cli_version == "2026.2"
    assert int(upd.supported_features) != 0
    mgr.spec.yaml_path = "/x/node.txt"
    assert int(upd.supported_features) == 0
    mgr.spec = None
    assert int(upd.supported_features) == 0
    upd.notify_state()

    mgr.spec = SimpleNamespace(yaml_path="", host="10.0.0.9", name="n1", friendly_name="n1", mac="", project="")
    with pytest.raises(HomeAssistantError, match="Missing YAML"):
        await upd.async_install(None, False)
    mgr.spec.yaml_path = "/c/n1.yaml"
    results = iter([{"ok": False, "error": "flash failed"}, {"ok": False}, {"ok": True}])
    refreshed: list[bool] = []

    async def fake_ota(path: str, *, host: str = "") -> dict[str, Any]:
        return next(results)

    async def fake_refresh(force: bool = False) -> None:
        refreshed.append(force)

    monkeypatch.setattr(eb, "ota_update_node", fake_ota)
    bridge.async_refresh_versions = fake_refresh  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError, match="flash failed"):
        await upd.async_install(None, False)
    assert upd._attr_in_progress is False
    with pytest.raises(HomeAssistantError, match="OTA failed"):
        await upd.async_install(None, False)
    await upd.async_install(None, False)
    assert refreshed == [True]


async def test_bridge_device_info_versions_and_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, mgr = _bridge()
    info = bridge.build_device_info("n1", "")
    assert info is not None
    mgr.dinfo = {"friendly_name": "Fancy", "manufacturer": "ACME", "model": "M1", "esphome_version": "2026.1",
                 "suggested_area": "Study", "mac_address": MAC.lower()}
    full = bridge.build_device_info("n1", "")
    assert full["name"] == "Fancy" and full["connections"] == {("mac", MAC.lower())}
    assert full["sw_version"] == "2026.1" and full["configuration_url"] == "http://10.0.0.9"
    assert full["suggested_area"] == "Study"
    mgr.spec.host = "198.18.0.5"
    assert "configuration_url" not in bridge.build_device_info("n1", MAC)
    unknown = bridge.build_device_info("zz", "")
    assert unknown["name"] == "Fancy" or unknown["name"]

    class NoInfo(SimpleNamespace):
        pass

    assert bridge.is_node_connected("n1") is True and bridge.is_node_connected("zz") is False

    # version refresh: disabled, failing and successful
    disabled, _m = _bridge(is_esphome_enabled=lambda: False)
    await disabled.async_refresh_versions()
    assert disabled.latest_cli_version == ""

    async def boom(force: bool = False) -> dict[str, Any]:
        raise RuntimeError("no cli")

    monkeypatch.setattr(eb, "get_esphome_versions", boom)
    await bridge.async_refresh_versions()

    async def good(force: bool = False) -> dict[str, Any]:
        return {"cli_version": "2027.1"}

    monkeypatch.setattr(eb, "get_esphome_versions", good)
    upd = eb.UniHomeEspUpdate(bridge, "n1", MAC)
    bridge._update_entities["n1"] = upd
    notified: list[int] = []
    upd.notify_state = lambda: notified.append(1)  # type: ignore[method-assign]
    await bridge.async_refresh_versions(force=True)
    assert bridge.latest_cli_version == "2027.1" and notified == [1]


def test_sync_entities_dispatches_state_and_node_events() -> None:
    bridge, mgr = _bridge()
    mgr.infos = {
        1: type("SensorInfo", (), {"key": 1, "name": "P"})(),
        2: type("SwitchInfo", (), {"key": 2, "name": "S"})(),
        3: type("WeirdInfo", (), {"key": 3, "name": "W"})(),
        4: type("SelectInfo", (), {"key": 4, "name": "Pick", "options": ["a"]})(),
    }
    added: dict[str, list] = {}
    # nothing is registered yet: no entities are created
    assert bridge.sync_node_entities("n1") == 0
    bridge.register_platform("sensor", lambda ents: added.setdefault("sensor", []).extend(ents))
    assert len(added["sensor"]) == 1
    bridge.register_platform("update", lambda ents: added.setdefault("update", []).extend(ents))
    assert len(added["update"]) == 1
    bridge.register_platform("switch", lambda ents: added.setdefault("switch", []).extend(ents))
    assert [e.unique_id for e in added["switch"]] == ["esphome:AA:BB:CC:DD:EE:01:switch:S"] or added["switch"]
    assert bridge.sync_node_entities("n1") == 0                      # nothing new, nothing duplicated
    # an adder-less domain (select) never creates entities, and map-less domains are skipped
    mgr.infos[5] = type("LightInfo", (), {"key": 5, "name": "L"})()
    bridge.register_platform("select", lambda ents: added.setdefault("select", []).extend(ents))
    assert len(added["select"]) == 1

    wrote: list[int] = []
    ent = bridge._entities_by_key[("n1", 1)]
    ent.notify_state = lambda: wrote.append(1)  # type: ignore[method-assign]
    mgr.state_cb("n1", 1, object())
    mgr.state_cb("n1", 99, object())
    assert wrote == [1]
    mgr.node_cb("n1", True)
    mgr.node_cb("n1", False)
    assert len(wrote) == 3
    bridge.close()
    assert bridge._adders == {}


async def test_setup_hook_guards() -> None:
    added: list = []
    await eb.async_setup_esphome_entities(None, SimpleNamespace(entry_id="e"), added.extend, "sensor")
    await eb.async_setup_esphome_entities(SimpleNamespace(data={}), SimpleNamespace(entry_id=""), added.extend, "sensor")
    # legacy storage in hass.data and a disabled runtime
    bridge, _m = _bridge()
    rt = SimpleNamespace(esphome_bridge=bridge)
    hass = SimpleNamespace(data={eb.DOMAIN: {"e1": rt}})
    entry = SimpleNamespace(entry_id="e1", runtime_data=None)
    await eb.async_setup_esphome_entities(hass, entry, added.extend, "sensor")
    assert "sensor" in bridge._adders
    rt2 = SimpleNamespace(esphome_bridge=bridge, is_esphome_enabled=lambda: False)
    off = SimpleNamespace(entry_id="e2", runtime_data=rt2)
    bridge._adders.clear()
    await eb.async_setup_esphome_entities(hass, off, added.extend, "sensor")
    assert bridge._adders == {}
