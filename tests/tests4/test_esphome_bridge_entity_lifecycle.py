"""Regression tests for ESPHome bridge entity lifecycle, update unique_id parity, and state guards."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.unihome.bridges import esphome as eb  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402

MAC = "AA:BB:CC:DD:EE:01"


class _FakeManager:
    def __init__(self) -> None:
        self.states: dict[int, Any] = {}
        self.infos: dict[int, Any] = {}
        self.connected = True
        self.spec = SimpleNamespace(
            node_id="n1",
            name="n1",
            friendly_name="Node 1",
            mac=MAC,
            host="10.0.0.9",
            yaml_path="/c/n1.yaml",
            project="proj",
            ha_entry_id="",
        )
        self.dinfo: dict[str, Any] = {"mac_address": MAC, "esphome_version": "2026.11.3"}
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
        return {"connected": self.connected, "mac": MAC}

    def is_node_connected(self, nid: str) -> bool:
        return self.connected


def _setup_bridge(hass: HomeAssistant, mgr: _FakeManager) -> tuple[EspHomeHaBridge, Any, dict[str, list]]:
    entry = SimpleNamespace(entry_id="ce_unihome_test")
    rt = SimpleNamespace(esphome=mgr, hass=hass, entry=entry, option=lambda _k: None)
    bridge = EspHomeHaBridge(rt)
    added: dict[str, list] = {}
    ent_reg = er.async_get(hass)

    def make_adder(domain: str):
        def _adder(ents: list[Any]) -> None:
            added.setdefault(domain, []).extend(ents)
            for ent in ents:
                reg = ent_reg.async_get_or_create(
                    domain,
                    "unihome",
                    ent.unique_id,
                    config_entry=entry,
                    suggested_object_id=getattr(ent, "_attr_suggested_object_id", None) or "obj",
                )
                ent.hass = hass
                ent.entity_id = reg.entity_id
                ent.registry_entry = reg

        return _adder

    for dom in ("sensor", "update"):
        bridge.register_platform(dom, make_adder(dom))
    return bridge, entry, added


async def test_update_entity_not_self_disabled_and_missing_entity_readded() -> None:
    hass = HomeAssistant()
    mgr = _FakeManager()
    mgr.infos = {
        1: type("SensorInfo", (), {"key": 1, "name": "CO2", "object_id": "co2"})(),
        2: type("SensorInfo", (), {"key": 2, "name": "CH2O", "object_id": "ch2o"})(),
    }
    bridge, _entry, added = _setup_bridge(hass, mgr)
    ent_reg = er.async_get(hass)

    assert len(added["update"]) == 1
    upd = added["update"][0]
    assert upd.unique_id == eb.esphome_unique_id(MAC, "update", "firmware")

    # Full sync with both sensors active must NOT self-disable the update entity.
    bridge.sync_node_entities("n1")
    upd_reg = ent_reg.async_get(upd.entity_id)
    assert upd_reg is not None and upd_reg.disabled_by is None
    assert bridge._update_entities.get("n1") is upd

    # Remove key 2 (CH2O) from node infos: must disable CH2O in registry AND detach live entity.
    ch2o_ent = bridge._entities_by_key[("n1", 2)]
    writes: list[int] = []
    ch2o_ent.async_write_ha_state = lambda: writes.append(1)  # type: ignore[method-assign]
    del mgr.infos[2]
    bridge.sync_node_entities("n1")

    ch2o_reg = ent_reg.async_get(ch2o_ent.entity_id)
    assert ch2o_reg is not None and ch2o_reg.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert ("n1", 2) not in bridge._entities_by_key
    assert ch2o_ent not in bridge._entities_by_node.get("n1", [])
    assert ch2o_ent._removed is True

    # Even if notify_state() or state frame fires on the detached wrapper, it must not write state.
    mgr.states[2] = SimpleNamespace(state=12.0, missing_state=False)
    ch2o_ent.notify_state()
    mgr.state_cb("n1", 2, mgr.states[2])
    assert writes == []

    # Re-introduce key 2: pre-add pass clears disabled_by and re-creates/re-adds the entity cleanly.
    mgr.infos[2] = type("SensorInfo", (), {"key": 2, "name": "CH2O", "object_id": "ch2o"})()
    added_count = bridge.sync_node_entities("n1")
    assert added_count == 1
    assert ch2o_reg.disabled_by is None
    new_ent = bridge._entities_by_key[("n1", 2)]
    assert new_ent is not ch2o_ent
    assert new_ent._removed is False


async def test_removed_and_disabled_guards_block_state_writes() -> None:
    hass = HomeAssistant()
    mgr = _FakeManager()
    mgr.infos = {1: type("SensorInfo", (), {"key": 1, "name": "Temp", "object_id": "temp"})()}
    bridge, _entry, _added = _setup_bridge(hass, mgr)

    ent = bridge._entities_by_key[("n1", 1)]
    writes: list[int] = []
    ent.async_write_ha_state = lambda: writes.append(1)  # type: ignore[method-assign]

    # Registry disabled entry prevents writes even before removal hook runs.
    ent.registry_entry.disabled_by = er.RegistryEntryDisabler.USER
    mgr.states[1] = SimpleNamespace(state=24.0, missing_state=False)
    ent.notify_state()
    assert writes == []

    # Clear disabled_by -> writes resume, then async_will_remove_from_hass blocks and detaches.
    ent.registry_entry.disabled_by = None
    ent.notify_state()
    assert writes == [1]

    await ent.async_will_remove_from_hass()
    assert ("n1", 1) not in bridge._entities_by_key
    assert ent not in bridge._entities_by_node.get("n1", [])
    mgr.states[1] = SimpleNamespace(state=25.0, missing_state=False)
    ent.notify_state()
    assert writes == [1]

    # Re-adding via async_added_to_hass clears _removed.
    await ent.async_added_to_hass()
    assert ent._removed is False


@pytest.mark.parametrize("method_name", ["notify_state"])
async def test_update_entity_removed_guard(method_name: str) -> None:
    hass = HomeAssistant()
    mgr = _FakeManager()
    bridge = EspHomeHaBridge(SimpleNamespace(esphome=mgr, hass=hass, entry=SimpleNamespace(entry_id="ce"), option=lambda _k: None))
    upd = eb.UniHomeEspUpdate(bridge, "n1", MAC)
    upd.hass = hass
    writes: list[int] = []
    upd.async_write_ha_state = lambda: writes.append(1)  # type: ignore[method-assign]
    getattr(upd, method_name)()
    assert writes == [1]
    upd._removed = True
    mgr.dinfo["esphome_version"] = "2026.12.0"
    getattr(upd, method_name)()
    assert writes == [1]


async def test_disabled_by_default_and_user_disabled_not_re_enabled_or_churned() -> None:
    hass = HomeAssistant()
    mgr = _FakeManager()
    mgr.infos = {
        1: type("SensorInfo", (), {"key": 1, "name": "Temp", "object_id": "temp", "disabled_by_default": False})(),
        2: type("SensorInfo", (), {"key": 2, "name": "Free Heap", "object_id": "free_heap", "disabled_by_default": True})(),
    }
    entry = SimpleNamespace(entry_id="ce_unihome_test")
    rt = SimpleNamespace(esphome=mgr, hass=hass, entry=entry, option=lambda _k: None)
    bridge = EspHomeHaBridge(rt)
    added: dict[str, list] = {}
    ent_reg = er.async_get(hass)

    def make_adder(domain: str):
        def _adder(ents: list[Any]) -> None:
            added.setdefault(domain, []).extend(ents)
            for ent in ents:
                dis_def = not getattr(ent, "_attr_entity_registry_enabled_default", True)
                reg = ent_reg.async_get_or_create(
                    domain,
                    "unihome",
                    ent.unique_id,
                    config_entry=entry,
                    suggested_object_id=getattr(ent, "_attr_suggested_object_id", None) or "obj",
                    disabled_by=er.RegistryEntryDisabler.INTEGRATION if dis_def else None,
                )
                ent.entity_id = reg.entity_id
                ent.registry_entry = reg
                if dis_def:
                    ent.add_to_platform_abort()
                else:
                    ent.hass = hass

        return _adder

    for dom in ("sensor", "update"):
        bridge.register_platform(dom, make_adder(dom))

    assert len(added["sensor"]) == 2
    heap_uid = eb.esphome_unique_id(MAC, "sensor", "Free Heap")
    heap_reg = ent_reg.async_get(ent_reg.async_get_entity_id("sensor", "unihome", heap_uid))
    assert heap_reg is not None and heap_reg.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert ("n1", 2) not in bridge._entities_by_key

    # Reconnect sync MUST keep disabled_by_default entity disabled and NOT re-create it.
    added_before = len(added["sensor"])
    assert bridge.sync_node_entities("n1") == 0
    assert heap_reg.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert len(added["sensor"]) == added_before
    assert ("n1", 2) not in bridge._entities_by_key

    # User manually disables key 1 (Temp) -> must not churn/re-add until user re-enables.
    temp_ent = bridge._entities_by_key[("n1", 1)]
    temp_reg = temp_ent.registry_entry
    await temp_ent.async_will_remove_from_hass()
    temp_reg.disabled_by = er.RegistryEntryDisabler.USER
    assert bridge.sync_node_entities("n1") == 0
    assert len(added["sensor"]) == added_before

    # User re-enables key 1 -> next sync creates & adds it cleanly.
    temp_reg.disabled_by = None
    assert bridge.sync_node_entities("n1") == 1
    assert len(added["sensor"]) == added_before + 1
    assert ("n1", 1) in bridge._entities_by_key


def test_ws_esphome_action_accepts_ble_discover_alias() -> None:
    from custom_components.unihome.ws import ecosystems as ws_eco

    assert "ble_discover" in ws_eco._ESPHOME_PROXY_MESH_ACTIONS
    assert "ble_discover_join" in ws_eco._ESPHOME_PROXY_MESH_ACTIONS
    schema = ws_eco.ws_esphome_action._ws_schema  # type: ignore[attr-defined]
    if isinstance(schema, dict):
        import voluptuous as vol

        schema = vol.Schema(schema)
    assert schema({"type": "unihome/esphome_action", "action": "ble_discover"})["action"] == "ble_discover"
    assert schema({"type": "unihome/esphome_action", "action": "ble_discover_join"})["action"] == "ble_discover_join"


async def test_ota_key_rebind_updates_live_entities_and_clears_stale_raw_states() -> None:
    """OTA firmware upgrade changing 32-bit ESPHome entity keys rebinds HA entities in place."""
    from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec

    # 1. Verify EspHomeManager._populate_runtime purges stale pre-OTA raw_states and _state_gate.
    real_mgr = EspHomeManager()
    real_mgr.set_specs(
        [
            EspHomeNodeSpec(
                node_id="cmpower-205",
                name="cmpower-205",
                friendly_name="厨余垃圾清理器开关",
                host="192.168.1.121",
                mac=MAC,
            )
        ]
    )
    rt_node = real_mgr._nodes["cmpower-205"]
    rt_node.raw_states[101] = SimpleNamespace(key=101, state=True)
    cleared_gates: list[int] = []

    class _FakeClient:
        services: dict[str, Any] = {}
        _state_gate = SimpleNamespace(clear=lambda: cleared_gates.append(1))

        async def device_info(self) -> Any:
            return SimpleNamespace(mac_address=MAC, esphome_version="2026.12.2")

        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            return [type("SwitchInfo", (), {"key": 102, "name": "A1.开关", "object_id": "a1_switch"})()], []

        def subscribe_states(self, cb: Any) -> Any:
            cb(SimpleNamespace(key=102, state=False))
            return lambda: None

    await real_mgr._populate_runtime("cmpower-205", rt_node, _FakeClient())
    assert 101 not in rt_node.raw_states
    assert rt_node.raw_states[102].state is False
    assert cleared_gates == [1]

    # 2. Verify EspHomeHaBridge.sync_node_entities rebinds _key and _entities_by_key across OTA.
    hass = HomeAssistant()
    mgr = _FakeManager()
    sent_switches: list[tuple[str, int, bool]] = []

    async def _send_switch(nid: str, key: int, state: bool) -> None:
        sent_switches.append((nid, key, state))

    mgr.send_switch = _send_switch  # type: ignore[attr-defined]
    mgr.infos = {
        101: type("SwitchInfo", (), {"key": 101, "name": "A1.开关", "object_id": "a1_switch"})(),
        201: type("SensorInfo", (), {"key": 201, "name": "M9.运行时间", "object_id": "m9_uptime"})(),
    }
    mgr.states = {
        101: SimpleNamespace(key=101, state=True),
        201: SimpleNamespace(key=201, state=466500.0, missing_state=False),
    }

    entry = SimpleNamespace(entry_id="ce_unihome_ota")
    rt = SimpleNamespace(esphome=mgr, hass=hass, entry=entry, option=lambda _k: None)
    bridge = EspHomeHaBridge(rt)
    added: dict[str, list[Any]] = {}
    ent_reg = er.async_get(hass)

    def make_adder(domain: str):
        def _adder(ents: list[Any]) -> None:
            added.setdefault(domain, []).extend(ents)
            for ent in ents:
                reg = ent_reg.async_get_or_create(
                    domain,
                    "unihome",
                    ent.unique_id,
                    config_entry=entry,
                    suggested_object_id=getattr(ent, "_attr_suggested_object_id", None) or "obj",
                )
                ent.hass = hass
                ent.entity_id = reg.entity_id
                ent.registry_entry = reg

        return _adder

    for dom in ("switch", "sensor", "update"):
        bridge.register_platform(dom, make_adder(dom))

    sw_ent = bridge._entities_by_key[("n1", 101)]
    sens_ent = bridge._entities_by_key[("n1", 201)]
    assert sw_ent.is_on is True
    assert sens_ent.native_value == 466500.0

    sw_writes: list[bool | None] = []
    sens_writes: list[Any] = []
    sw_ent.async_write_ha_state = lambda: sw_writes.append(sw_ent.is_on)  # type: ignore[method-assign]
    sens_ent.async_write_ha_state = lambda: sens_writes.append(sens_ent.native_value)  # type: ignore[method-assign]

    # Simulate ESPHome 2026.12.2 OTA reconnect with new 32-bit keys 102 & 202 for identical unique_ids.
    mgr.dinfo["esphome_version"] = "2026.12.2"
    mgr.infos = {
        102: type("SwitchInfo", (), {"key": 102, "name": "A1.开关", "object_id": "a1_switch"})(),
        202: type("SensorInfo", (), {"key": 202, "name": "M9.运行时间", "object_id": "m9_uptime"})(),
    }
    mgr.states = {
        102: SimpleNamespace(key=102, state=False),
        202: SimpleNamespace(key=202, state=28500.0, missing_state=False),
    }

    assert bridge.sync_node_entities("n1") == 0
    assert len(added["switch"]) == 1
    assert len(added["sensor"]) == 1
    assert ("n1", 101) not in bridge._entities_by_key
    assert ("n1", 201) not in bridge._entities_by_key
    assert bridge._entities_by_key[("n1", 102)] is sw_ent
    assert bridge._entities_by_key[("n1", 202)] is sens_ent
    assert sw_ent._key == 102
    assert sens_ent._key == 202
    assert sw_ent.is_on is False
    assert sens_ent.native_value == 28500.0

    # Live state push on new key 102 and switch actuation MUST use rebound key 102.
    mgr.states[102] = SimpleNamespace(key=102, state=True)
    mgr.state_cb("n1", 102, mgr.states[102])
    assert sw_writes[-1] is True

    await sw_ent.async_turn_off()
    assert sent_switches == [("n1", 102, False)]






@pytest.mark.asyncio
async def test_disabled_official_entry_preserves_yaml_host_and_reclaim_pushes_panel(tmp_path) -> None:
    """Disabled official HA esphome entries must not clobber explicit YAML IPs, MAC beats swapped host, and suffix reclaim pushes panel rows."""
    import os
    from custom_components.unihome.ecosystems.payload import sync_esphome_specs
    from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec, _SimpleReconnectLoop

    yp = tmp_path / "cmpower-w2.yaml"
    yp.write_text(
        "esphome:\n  name: study-printer\n  friendly_name: 书房打印机插线板\nwifi:\n  use_address: 192.168.1.195\n",
        encoding="utf-8",
    )
    yaml_spec = EspHomeNodeSpec(
        node_id="study-printer",
        name="study-printer",
        friendly_name="书房打印机插线板",
        host="192.168.1.195",
        mac="AA:BB:CC:11:22:95",
        yaml_path=str(yp),
    )
    other_spec = EspHomeNodeSpec(
        node_id="3d-printer-strip",
        name="3d-printer-strip",
        friendly_name="3D打印机插线板",
        host="192.168.1.175",
        mac="AA:BB:CC:11:22:48",
        yaml_path=str(tmp_path / "3d.yaml"),
    )
    # Disabled entry has study-printer's MAC, a custom title, and an old IP matching 3d-printer-strip:
    # MAC identity must match study-printer and must NOT overwrite 192.168.1.195 with 192.168.1.175.
    disabled_entry = SimpleNamespace(
        entry_id="off_disabled_1",
        domain="esphome",
        title="Old Custom Name",
        unique_id="aa:bb:cc:11:22:95",
        disabled_by="user",
        source="user",
        data={"host": "192.168.1.175", "port": 6053, "device_name": ""},
    )
    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda domain=None: [disabled_entry] if domain == "esphome" else []
        )
    )
    mgr = EspHomeManager(persistent=False)
    synced = {s.node_id: s for s in sync_esphome_specs(fake_hass, mgr, yaml_specs=[yaml_spec, other_spec], options={})}
    assert synced["study-printer"].host == "192.168.1.195"
    assert synced["study-printer"].ha_entry_id == "off_disabled_1"
    assert synced["3d-printer-strip"].ha_entry_id == ""

    # Editing YAML IP on disk hot-refreshes runtime spec.
    yp.write_text(
        "esphome:\n  name: study-printer\n  friendly_name: 书房打印机插线板\nwifi:\n  use_address: 192.168.1.196\n",
        encoding="utf-8",
    )
    st = yp.stat()
    os.utime(yp, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    rt_node = mgr._nodes["study-printer"]
    assert mgr._refresh_yaml_spec(rt_node) is True
    assert rt_node.spec.host == "192.168.1.196"

    # Persistent node sitting disconnected in _SimpleReconnectLoop backoff reconnects on demand for a command.
    toggled: list[tuple[int, bool]] = []

    class _FakeCli:
        def __init__(self, spec: EspHomeNodeSpec) -> None:
            self.host = spec.host
            self.port = spec.port
            self.connected = False
            self._connection: Any = None
            self._on_disconnect: Any = None

        async def connect(self, login: bool = True) -> None:
            del login
            self.connected = True
            self._connection = object()

        async def disconnect(self) -> None:
            self.connected = False
            self._connection = None

        async def device_info(self) -> Any:
            return SimpleNamespace(name="study-printer", friendly_name="书房打印机插线板", mac_address="AA:BB:CC:11:22:95")

        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            return ([], [])

        def subscribe_states(self, _cb: Any) -> Any:
            return lambda: None

        def switch_command(self, key: int, state: bool) -> None:
            toggled.append((key, state))

    pmgr = EspHomeManager(persistent=True, client_factory=_FakeCli, reconnect_retry_s=30.0)
    pmgr.set_specs([synced["study-printer"]])
    prt = pmgr._nodes["study-printer"]
    idle_cli = _FakeCli(prt.spec)
    prt.client = idle_cli
    prt.connected = False
    prt.reconnect_logic = _SimpleReconnectLoop(
        client=idle_cli,
        on_connect=lambda: None,
        on_disconnect=lambda _e: None,
        retry_delay_s=30.0,
    )
    await pmgr.send_switch("study-printer", 11, False)
    assert toggled == [(11, False)]
    await pmgr.async_close()
