"""Regression tests for device category audit, UI alignment, and core P0/P1/P2 stability fixes."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome import runtime as _rt_mod  # noqa: E402
from custom_components.unihome.bridges.esphome import (  # noqa: E402
    _FIRMWARE_UID_NAME,
    EspHomeHaBridge,
    UniHomeEspSwitch,
    UniHomeEspUpdate,
    esphome_unique_id,
)
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.device_trigger import async_attach_trigger  # noqa: E402
from custom_components.unihome.ecosystems.appliances import _infer_bridged_category  # noqa: E402
from custom_components.unihome.runtime import UniHomeRuntime, _infer_device_category  # noqa: E402
from custom_components.unihome.video.go2rtc import Go2RtcSupervisor  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er  # noqa: E402
from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: E402
from tests.ha.conftest import harness, hass  # noqa: E402, F401
from unihome.core.bus import AvailEvent, EventBus  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import TransportKind  # noqa: E402
from unihome.net.mqtt import MqttClient  # noqa: E402
from unihome.router.breaker import BreakerState  # noqa: E402
from unihome.router.router import TransportRouter  # noqa: E402
from unihome.transports.esphome_mesh.state import SEQ_BLOCK_RESERVE, MeshStateStore  # noqa: E402


def test_indicator_light_and_config_entities_are_demoted_from_primary() -> None:
    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:outlet:0000A002:chuangmi-v1:1",
            "description": "Smart Power Strip",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:chuangmi-v1:1",
                    "description": "Switch",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:chuangmi-v1:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:indicator-light:00007803:chuangmi-v1:1",
                    "description": "Indicator Light",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:chuangmi-v1:1",
                            "description": "On",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
                {
                    "iid": 4,
                    "type": "urn:miot-spec-v2:service:physical-controls-locked:00007807:chuangmi-v1:1",
                    "description": "Physical Control Locked",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:physical-controls-locked:0000001D:chuangmi-v1:1",
                            "description": "Physical Control Locked",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                },
            ],
        }
    )
    descs = build_entities(spec)
    by_siid = {d.siid: d for d in descs}
    assert by_siid[2].primary is True
    assert by_siid[3].options.get("entity_category") == "config"
    assert by_siid[4].options.get("entity_category") == "config"

    # Panel runtime helper classifies the device as plug, not light, even when indicator-light appears first.
    ent_rows = [
        {
            "platform": d.platform.value,
            "primary": d.primary,
            "entity_category": d.options.get("entity_category"),
            "disabled": False,
            "device_class": "outlet" if d.siid == 2 else None,
        }
        for d in (by_siid[3], by_siid[4], by_siid[2])
    ]
    assert _infer_device_category("chuangmi.plug.212a01", spec.urn.raw, ent_rows) == "plug"


def test_bridged_and_esphome_power_strip_not_misclassified_as_light(hass) -> None:
    ents = [
        {"domain": "light", "key": "status_led", "name": "Status LED 指示灯", "entity_category": "config"},
        {"domain": "switch", "key": "relay_1", "name": "3D打印机电源"},
    ]
    assert _infer_bridged_category("3D打印机插线板", "cmcc.power.strip", ents) == "plug"

    class _FakeMgr:
        def __init__(self) -> None:
            self._specs = {
                "3d-printer-strip": SimpleNamespace(
                    node_id="3d-printer-strip",
                    name="3d-printer-strip",
                    friendly_name="3D打印机插线板",
                    mac="AA:BB:CC:DD:EE:01",
                    host="10.20.30.50",
                    port=6053,
                    connected=True,
                ),
                "daikin-aq": SimpleNamespace(
                    node_id="daikin-aq",
                    name="daikin-bry88ab151k",
                    friendly_name="大金空气检测仪",
                    mac="AA:BB:CC:DD:EE:02",
                    host="10.20.30.51",
                    port=6053,
                    connected=True,
                ),
            }
            self._infos = {
                "3d-printer-strip": {
                    1: SimpleNamespace(key=1, name="Relay 1", object_id="relay_1", entity_category=0, device_class="", disabled_by_default=False, state_type="switch"),
                    2: SimpleNamespace(key=2, name="Status LED", object_id="status_led", entity_category=1, device_class="", disabled_by_default=False, state_type="light"),
                },
                "daikin-aq": {
                    1: SimpleNamespace(key=1, name="CO2", object_id="co2", entity_category=0, device_class="carbon_dioxide", disabled_by_default=False, state_type="sensor"),
                },
            }

        def node_ids(self) -> list[str]:
            return list(self._specs)

        def get_spec(self, nid: str) -> Any:
            return self._specs.get(nid)

        def device_info(self, nid: str) -> dict[str, Any]:
            spec = self._specs[nid]
            return {"friendly_name": spec.friendly_name, "model": nid, "esphome_version": "2026.11.0"}

        def raw_infos(self, nid: str) -> dict[int, Any]:
            return self._infos.get(nid, {})

        def raw_states(self, nid: str) -> dict[int, Any]:
            return {}

        def add_node_listener(self, _cb: Any) -> Any:
            return lambda: None

        def add_state_listener(self, _cb: Any) -> Any:
            return lambda: None

        def is_connected(self, nid: str) -> bool:
            return True

    # Construct bridge cleanly using stub classes on live entities list.
    mgr = _FakeMgr()
    rt = SimpleNamespace(hass=hass, entry=SimpleNamespace(entry_id="ce_esp"), esphome=mgr)
    bridge = EspHomeHaBridge(rt)
    relay_ent = SimpleNamespace(
        entity_id="switch.3d_printer_relay_1",
        platform_name="switch",
        _attr_suggested_object_id="relay_1",
        name="Relay 1",
        state="on",
        available=True,
        entity_category=None,
        enabled=True,
        extra_state_attributes={},
    )
    led_ent = SimpleNamespace(
        entity_id="light.3d_printer_status_led",
        platform_name="light",
        _attr_suggested_object_id="status_led",
        name="Status LED 指示灯",
        state="on",
        available=True,
        entity_category=None,
        enabled=True,
        extra_state_attributes={},
    )
    bridge._entities_by_node["3d-printer-strip"] = [led_ent, relay_ent]
    rows = {r["did"]: r for r in bridge.collect_panel_device_rows()}
    strip_row = rows["esphome:AA:BB:CC:DD:EE:01"]
    assert strip_row["category"] in ("plug", "switch")
    prim_ents = [e for e in strip_row["entities"] if e.get("primary")]
    assert prim_ents and prim_ents[0]["entity_id"] == "switch.3d_printer_relay_1"
    aq_row = rows["esphome:AA:BB:CC:DD:EE:02"]
    assert aq_row["category"] == "air_monitor"


@pytest.mark.asyncio
async def test_esphome_entity_removal_hiding_and_firmware_uid(hass) -> None:
    mac = "AA:BB:CC:DD:EE:11"
    spec = SimpleNamespace(
        node_id="esp_node",
        name="esp-node",
        friendly_name="ESP Node",
        mac=mac,
        host="10.20.30.60",
        port=6053,
        connected=True,
    )
    info = SimpleNamespace(
        key=7,
        name="Main Relay",
        object_id="main_relay",
        icon="",
        entity_category=0,
        disabled_by_default=False,
        entity_type="switch",
        device_class="",
    )
    state_obj = SimpleNamespace(state=True, missing_state=False)

    class _Mgr:
        def node_ids(self) -> list[str]:
            return ["esp_node"]

        def get_spec(self, _nid: str) -> Any:
            return spec

        def is_connected(self, _nid: str) -> bool:
            return True

        def raw_infos(self, _nid: str) -> dict[int, Any]:
            return {7: info}

        def raw_states(self, _nid: str) -> dict[int, Any]:
            return {7: state_obj}

        def device_info(self, _nid: str) -> dict[str, Any]:
            return {"friendly_name": "ESP Node", "model": "esp32", "esphome_version": "2026.11.0"}

        def add_node_listener(self, _cb: Any) -> Any:
            return lambda: None

        def add_state_listener(self, _cb: Any) -> Any:
            return lambda: None

    entry = SimpleNamespace(entry_id="ce_esp_life")
    rt = SimpleNamespace(hass=hass, entry=entry, esphome=_Mgr())
    bridge = EspHomeHaBridge(rt)
    upd = UniHomeEspUpdate(bridge, "esp_node", mac)
    assert upd.unique_id == esphome_unique_id(mac, "update", _FIRMWARE_UID_NAME)
    assert _FIRMWARE_UID_NAME == "firmware"

    ent = UniHomeEspSwitch(bridge, "esp_node", mac, info, "switch")
    ent.hass = hass
    ent.entity_id = "switch.esp_main_relay"
    ent.registry_entry = er.RegistryEntry(ent.entity_id, ent.unique_id, DOMAIN, entry.entry_id)
    bridge.register_platform("switch", lambda _e: None)
    bridge.register_platform("update", lambda _e: None)
    bridge._entities_by_key[("esp_node", 7)] = ent
    bridge._entities_by_node["esp_node"] = [ent]
    bridge._update_entities["esp_node"] = upd

    # Pre-create stale entity + disabled firmware entity in registry.
    ent_reg = er.async_get(hass)
    stale_reg = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        esphome_unique_id(mac, "sensor", "Old Removed Sensor"),
        config_entry=entry,
    )
    fw_reg = ent_reg.async_get_or_create(
        "update",
        DOMAIN,
        esphome_unique_id(mac, "update", _FIRMWARE_UID_NAME),
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )

    bridge.sync_node_entities("esp_node")
    assert stale_reg.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert fw_reg.disabled_by is None

    # Writing state stops cleanly once removed or aborted.
    writes = 0
    orig_write = ent.async_write_ha_state

    def _counting_write() -> None:
        nonlocal writes
        writes += 1
        orig_write()

    ent.async_write_ha_state = _counting_write
    await ent.async_added_to_hass()
    ent.notify_state()
    assert writes == 1
    ent.enabled = False
    state_obj.state = False
    ent.notify_state()
    assert writes == 1
    ent.enabled = True
    ent.add_to_platform_abort()
    state_obj.state = True
    ent.notify_state()
    assert writes == 1


def test_frontend_toggle_css_and_category_chip_helpers() -> None:
    panel_js = (_ROOT / "custom_components" / "unihome" / "frontend" / "unihome-panel.js").read_text(encoding="utf-8")
    root_js = (_ROOT / "custom_components" / "unihome" / "frontend" / "root-view.js").read_text(encoding="utf-8")
    assert ".sub-card-body input:not([type=checkbox])" in panel_js
    assert "$C(" in panel_js
    assert 'role="switch"' in root_js
    assert ".set input[type=checkbox]" in root_js


@pytest.mark.asyncio
async def test_go2rtc_on_stop_clears_unsub_and_idle_cleanup_uses_lock(hass) -> None:
    proc = Go2RtcSupervisor(hass, binary_path="/bin/echo", ffmpeg_path="/bin/echo")
    unsub_calls = 0

    def _listen(_ev: str, cb: Any) -> Any:
        proc._stop_cb = cb

        def _unsub() -> None:
            nonlocal unsub_calls
            unsub_calls += 1

        return _unsub

    hass.bus = SimpleNamespace(async_listen_once=_listen)
    proc.attach_stop_listener()
    assert callable(proc._stop_unsub)
    await proc._stop_cb(None)
    assert unsub_calls == 0
    assert proc._stop_unsub is None
    assert proc._start_lock.locked() is False


@pytest.mark.asyncio
async def test_device_trigger_survives_runtime_reload_via_dispatcher(hass) -> None:
    did = "1001"
    dev_reg = dr.async_get(hass)
    entry = SimpleNamespace(domain=DOMAIN, entry_id="ce1", runtime_data=None)
    ha_dev = dev_reg.async_get_or_create(config_entry_id="ce1", identifiers={(DOMAIN, did)}, name="Motion")

    desc = EntityDesc(
        platform=Platform.BINARY_SENSOR,
        key="motion_2_1",
        name="Motion",
        siid=2,
        props={"value": PropRef(2, 1)},
        options={"device_class": "motion"},
    )
    desc_with_dc = SimpleNamespace(
        platform=desc.platform,
        key=desc.key,
        name=desc.name,
        siid=desc.siid,
        props=desc.props,
        device_class="motion",
        options=desc.options,
    )
    fires: list[dict[str, Any]] = []
    cur_state = {"val": False}

    def _make_rt(val_fn: Any) -> Any:
        return SimpleNamespace(
            _stopped=False,
            hub=SimpleNamespace(spec_for=lambda _d: None, ensure_spec=None, device=lambda _d: object()),
            manager=SimpleNamespace(descs={did: [desc_with_dc]}),
            value=val_fn,
            subscribe=lambda *_a, **_kw: (lambda: None),
        )

    rt1 = _make_rt(lambda _d, _s, _p: cur_state["val"])
    entry.runtime_data = rt1
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = rt1
    hass.config_entries.async_entries = lambda domain=None: [entry] if domain in (None, DOMAIN) else []

    async def _action(variables: dict[str, Any], _ctx: Any = None) -> None:
        fires.append(variables)

    unsub = await async_attach_trigger(
        hass,
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": ha_dev.id,
            "type": "detected",
            "subtype": "motion_2_1",
        },
        _action,
        {"idx": 0},
    )
    # Replace runtime as happens during integration reload, with new state reader.
    cur_state2 = {"val": True}
    rt2 = _make_rt(lambda _d, _s, _p: cur_state2["val"])
    entry.runtime_data = rt2
    hass.data[DOMAIN][entry.entry_id] = rt2

    try:
        async_dispatcher_send(hass, f"{DOMAIN}_push_{did}", "prop", (2, 1))
        await hass.async_block_till_done()
    finally:
        unsub()
    assert len(fires) == 1
    assert fires[0]["trigger"]["did"] == did


@pytest.mark.asyncio
async def test_mqtt_immediate_session_close_and_mesh_state_store_reserve(tmp_path) -> None:
    store = MeshStateStore(tmp_path / "mesh.json", auto_load=False)
    assert SEQ_BLOCK_RESERVE == 256
    assert "_loaded" in MeshStateStore.__slots__
    assert "_reserved_seq" in MeshStateStore.__slots__
    assert store._loaded is False
    seq0 = store.next_seq(1)
    assert seq0 == 1
    assert store._reserved_seq == store.seq + SEQ_BLOCK_RESERVE

    # Verify MqttClient._serve exits immediately when session disconnects before await lost.
    client = MqttClient("127.0.0.1", 1883, client_id="c1")
    closed_calls = 0

    class _EarlyCloseSession:
        connected = False
        close_reason = RuntimeError("early kick")
        on_close = None

        async def close(self, *, send_disconnect: bool = False) -> None:
            nonlocal closed_calls
            closed_calls += 1

    client.session = _EarlyCloseSession()
    client.ready_after_restore = False
    err = await asyncio.wait_for(client._serve(), timeout=1.0)
    assert isinstance(err, RuntimeError)
    assert closed_calls == 1


@pytest.mark.asyncio
async def test_router_availability_index_and_runtime_stop_seed_error(hass, monkeypatch) -> None:
    bus = EventBus()
    tr = SimpleNamespace(kind=TransportKind.MIIO_LAN, health=SimpleNamespace(instance_id="miio:1"))
    router = TransportRouter([tr], bus)
    did = "did_breaker"
    br = router._breaker(tr, did)
    assert did in router._breakers_by_did
    br.force_open()
    assert br.state is BreakerState.OPEN
    router._on_availability(AvailEvent(did, True, TransportKind.MIIO_LAN))
    assert br.state is BreakerState.CLOSED

    # Runtime stop still stops stack even if async_save_seeds raises.
    stopped_flag = False

    async def _boom_save(_hass: Any, _router: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(_rt_mod, "async_save_seeds", _boom_save)

    class _FakeStack:
        router = object()

        async def stop(self) -> None:
            nonlocal stopped_flag
            stopped_flag = True

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = None
    rt.stack = _FakeStack()
    rt.account = None
    rt.supervisor = SimpleNamespace(stop=lambda: None, issues=SimpleNamespace(clear_all=lambda: None))
    rt._unsubs = []
    rt.logs = logging.NullHandler()
    rt.logs.listeners = []
    rt._flush_handle = None
    rt._sample_handle = None
    rt._poll_task = None
    rt._poll_backoff = {}
    rt._dirty = set()
    rt.esphome = SimpleNamespace(async_close=lambda: asyncio.sleep(0))
    rt.sgcc = SimpleNamespace(async_close=lambda: asyncio.sleep(0))
    rt.notices = SimpleNamespace(async_stop=lambda: asyncio.sleep(0))
    rt.video = None
    rt._esphome_bridge = None
    rt._tasks = set()
    rt._panel_subs = []
    rt._listeners = []
    rt._props = {}
    rt._last_written_at = {}
    await rt.async_stop()
    assert stopped_flag is True
