"""Tests for Lane 1F: Matter Bridge quick setup, HomeKit/Exposure introspection, WS commands, and core enhancements."""
from __future__ import annotations



import asyncio
from dataclasses import dataclass, field
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome import ecosystems as eco_mod
from custom_components.unihome.const import DOMAIN
from custom_components.unihome.core import display as disp
from custom_components.unihome.core import latency_store
from custom_components.unihome.core.cloud import CloudAccountManager
from custom_components.unihome.core.supervisor import CENTRAL_DOWN_GRACE_S, ISSUE_CENTRAL
from custom_components.unihome.ecosystems.matter_bridge import (
    INJECT_BRIDGE_CLIENT,
    MatterBridgeManager,
    _collect_ha_entities,
    async_quick_setup,
)
from unihome.core.types import TransportKind
from unihome.platforms.esphome import EspHomeManager
from unihome.platforms.matter_bridge import MatterBridgeClient

from .conftest import MemStore, light_info
class _Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t
@dataclass
class _StateObj:
    entity_id: str
    state: str = "on"
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]
class _FakeStates:
    def __init__(self) -> None:
        self._items: dict[str, _StateObj] = {}

    def set(self, entity_id: str, state: str = "on", **attrs: Any) -> None:
        self._items[entity_id] = _StateObj(entity_id, state, dict(attrs))

    def get(self, entity_id: str) -> _StateObj | None:
        return self._items.get(entity_id)

    def async_all(self, domain: str | None = None) -> list[_StateObj]:
        return [
            s
            for s in self._items.values()
            if domain is None or s.entity_id.split(".", 1)[0] == domain
        ]
class _FakeResp:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        if self._body is None:
            return ""
        return self._body if isinstance(self._body, str) else json.dumps(self._body)

    async def json(self) -> Any:
        return self._body

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None
class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResp:
        res = self._handler(method, url, kwargs)
        if isinstance(res, Exception):
            raise res
        return res

    def get(self, url: str, **kwargs: Any) -> _FakeResp:
        return self.request("GET", url, **kwargs)
def _install_fake_exposed_entities(hass: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, dict[str, Any]]]:
    """Install an in-memory ``homeassistant.components.homeassistant.exposed_entities`` module."""
    store: dict[str, dict[str, dict[str, Any]]] = {}
    data_key = "homeassistant.exposed_entities"
    hass.data[data_key] = store

    def _async_expose_entity(_hass: Any, assistant: str, entity_id: str, should_expose: bool) -> None:
        store.setdefault(assistant, {})[entity_id] = {"should_expose": bool(should_expose)}

    def _async_should_expose(_hass: Any, assistant: str, entity_id: str) -> bool:
        return bool((store.get(assistant) or {}).get(entity_id, {}).get("should_expose", False))

    def _async_get_assistant_settings(_hass: Any, assistant: str) -> dict[str, dict[str, Any]]:
        return dict(store.get(assistant) or {})

    mod = ModuleType("homeassistant.components.homeassistant.exposed_entities")
    mod.DATA_EXPOSED_ENTITIES = data_key  # type: ignore[attr-defined]
    mod.async_expose_entity = _async_expose_entity  # type: ignore[attr-defined]
    mod.async_should_expose = _async_should_expose  # type: ignore[attr-defined]
    mod.async_get_assistant_settings = _async_get_assistant_settings  # type: ignore[attr-defined]

    ha_pkg = sys.modules.get("homeassistant.components.homeassistant")
    if ha_pkg is None:
        ha_pkg = ModuleType("homeassistant.components.homeassistant")
        monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", ha_pkg)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant.exposed_entities", mod)
    monkeypatch.setattr(ha_pkg, "exposed_entities", mod, raising=False)
    return store
async def test_matter_bridge_collect_filters_areas_detect_and_quick_setup(
    hass: Any,
    harness: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    entry = await harness.setup()
    mgr = MatterBridgeManager(hass, entry.entry_id)

    # Lock removed from default bridge domains (opt-in only).
    assert "lock" not in (await mgr.async_load())["filter"]["domains"]

    area_reg = ar.async_get(hass)
    living_area = area_reg.async_get_or_create("Living Room")

    dev_reg = dr.async_get(hass)
    dev = dev_reg.async_get_or_create(identifiers={(DOMAIN, "1001")}, name="Lamp Dev")
    dev_reg.async_update_device(dev.id, area_id=living_area.id)

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create("light", DOMAIN, "l1", suggested_object_id="living_lamp", device_id=dev.id)
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "s_dis", suggested_object_id="disabled_sw", disabled_by=er.RegistryEntryDisabler.USER
    )
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "s_hid", suggested_object_id="hidden_sw", hidden_by=er.RegistryEntryHider.USER
    )
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "s_cfg", suggested_object_id="cfg_sw", entity_category="config"
    )
    ent_reg.async_get_or_create(
        "sensor", DOMAIN, "s_diag", suggested_object_id="diag_sensor", entity_category="diagnostic"
    )

    states = _FakeStates()
    states.set("light.living_lamp", "on", friendly_name="Living Lamp")
    states.set("switch.disabled_sw", "on", friendly_name="Disabled")
    states.set("switch.hidden_sw", "on", friendly_name="Hidden")
    states.set("switch.cfg_sw", "on", friendly_name="Cfg")
    states.set("sensor.diag_sensor", "42", friendly_name="Diag")
    hass.states = states

    snaps = _collect_ha_entities(hass)
    assert [s.entity_id for s in snaps] == ["light.living_lamp"]
    assert snaps[0].area_id == living_area.id
    assert snaps[0].attributes.get("area_name") == "Living Room"

    # Mock network.async_get_source_ip + Supervisor add-ons (archived t0bst4r warning + maintained fork).
    net_mod = ModuleType("homeassistant.components.network")

    async def _fake_source_ip(_hass: Any) -> str:
        return "192.0.2.50"

    net_mod.async_get_source_ip = _fake_source_ip  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "homeassistant.components.network", net_mod)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "sup-tok")

    created_payloads: list[dict[str, Any]] = []

    def handler(method: str, url: str, kw: dict[str, Any]) -> _FakeResp:
        if url == "http://supervisor/addons":
            return _FakeResp(
                200,
                {
                    "data": {
                        "addons": [
                            {
                                "slug": "t0bst4r_matter_hub",
                                "name": "Matter Hub",
                                "state": "started",
                                "version": "2.0.0",
                                "repository": "https://github.com/t0bst4r/home-assistant-matter-hub",
                                "ingress_url": "/api/hassio_ingress/abc",
                                "ip_address": "172.30.33.8",
                            },
                            {
                                "slug": "riddix_hamh",
                                "name": "HAMH Maintained",
                                "state": "started",
                                "version": "3.4.0",
                                "repository": "https://github.com/riddix/home-assistant-matter-hub",
                                "ingress_url": "/api/hassio_ingress/def",
                                "ip_address": "172.30.33.9",
                            },
                        ]
                    }
                },
            )
        if url.startswith("http://192.0.2.50:8482/api/health"):
            return _FakeResp(200, {"version": "3.4.0", "matter": True})
        if url.startswith("http://192.0.2.50:8482/api/matter/bridges") and method == "GET":
            return _FakeResp(
                200,
                {
                    "bridges": [
                        {
                            "id": "b-live",
                            "name": "UniHome Google Bridge",
                            "port": 5540,
                            "status": "running",
                            "commissioning": {
                                "passcode": 20202021,
                                "discriminator": 3840,
                                "qrPairingCode": "MT:Y.K9042C00KA0648G00",
                            },
                        }
                    ]
                }
                if created_payloads
                else {"bridges": []},
            )
        if url.startswith("http://192.0.2.50:8482/api/matter/bridges") and method == "POST":
            body = json.loads((kw.get("data") or b"{}").decode("utf-8"))
            created_payloads.append(body)
            return _FakeResp(
                200,
                {
                    "id": "b-live",
                    "name": body.get("name", "UniHome Google Bridge"),
                    "port": 5540,
                    "status": "running",
                    "commissioning": {
                        "passcode": 20202021,
                        "discriminator": 3840,
                        "qrPairingCode": "MT:Y.K9042C00KA0648G00",
                    },
                },
            )
        raise OSError("unreachable")

    hass.data["_session"] = _FakeSession(handler)
    det = await mgr.async_detect_servers()
    assert det["lan_ip"] == "192.0.2.50"
    urls = [s["url"] for s in det["servers"]]
    assert "http://localhost:8482" in urls
    assert "http://192.0.2.50:8482" in urls
    assert "http://192.0.2.50:8283" in urls

    addons = {a["slug"]: a for a in det["supervisor_addons"]}
    assert addons["t0bst4r_matter_hub"]["fork_warning"] == "archived_t0bst4r"
    assert addons["t0bst4r_matter_hub"]["version"] == "2.0.0"
    assert addons["t0bst4r_matter_hub"]["ingress_url"] == "/api/hassio_ingress/abc"
    assert addons["riddix_hamh"]["fork_warning"] == ""

    # Quick setup enables, saves, creates live bridge, and returns real QR SVG + manual code.
    res = await async_quick_setup(hass, entry, preset="google_safe", areas=["Living Room"])
    assert res["ok"] is True
    assert res["base_url"] == "http://192.0.2.50:8482"
    assert res["bridge"]["id"] == "b-live"
    assert "<svg " in res["qr_svg"]
    assert res["manual_code_formatted"] == "3497-011-2332"
    assert created_payloads and {"type": "area", "value": living_area.id} in created_payloads[0]["filter"]["include"]
async def test_bridges_introspection_overlaps_actions_and_ws_commands(
    hass: Any,
    harness: Any,
    ws: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    entry = await harness.setup()
    exposed_store = _install_fake_exposed_entities(hass, monkeypatch)

    area_reg = ar.async_get(hass)
    study = area_reg.async_get_or_create("Study")

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create("light", DOMAIN, "l_study", suggested_object_id="study_light").area_id = study.id
    ent_reg.async_get_or_create("lock", DOMAIN, "lk_front", suggested_object_id="front_lock").area_id = study.id
    ent_reg.async_get_or_create(
        "alarm_control_panel", DOMAIN, "alm_home", suggested_object_id="home_alarm"
    )
    ent_reg.async_get_or_create(
        "switch", DOMAIN, "sw_cfg", suggested_object_id="router_cfg", entity_category="config"
    )
    ent_reg.async_get_or_create("camera", DOMAIN, "cam_porch", suggested_object_id="porch_cam")

    states = _FakeStates()
    states.set("light.study_light", "on", friendly_name="Study Light")
    states.set("lock.front_lock", "locked", friendly_name="Front Lock")
    states.set("alarm_control_panel.home_alarm", "armed_away", friendly_name="Home Alarm")
    states.set("switch.router_cfg", "on", friendly_name="Router Config")
    states.set("camera.porch_cam", "streaming", friendly_name="Porch Cam")
    hass.states = states

    # Set up a fake HomeKit Bridge entry with runtime_data.homekit.
    hk_entry = ConfigEntry("homekit", data={"port": 21064}, options={}, title="Apple Bridge")
    hk_entry.state = SimpleNamespace(name="LOADED")
    hk_entry.runtime_data = SimpleNamespace(
        homekit=SimpleNamespace(
            _entry_title="Apple Bridge",
            _homekit_mode="bridge",
            _port=21064,
            bridge=SimpleNamespace(
                accessories={
                    10: SimpleNamespace(entity_id="light.study_light"),
                    11: SimpleNamespace(entity_id="camera.porch_cam"),
                }
            ),
            driver=SimpleNamespace(
                state=SimpleNamespace(paired=False, paired_clients={}, pincode=b"123-45-678"),
                accessory=SimpleNamespace(xhm_uri=lambda: "X-HM://0023ISYWYTEST"),
            ),
        )
    )
    hass.config_entries.entries[hk_entry.entry_id] = hk_entry

    # Enable Matter Bridge covering light.study_light so overlap detector catches it.
    mb_mgr = MatterBridgeManager(hass, entry.entry_id)
    await mb_mgr.async_save_config(
        {"enabled": True, "filter": {"mode": "include", "domains": ["light"], "areas": []}}
    )

    reset_calls: list[dict[str, Any]] = []

    async def _fake_reset(call: Any) -> None:
        reset_calls.append(dict(call.data))

    hass.services.async_register("homekit", "reset_accessory", _fake_reset)

    # 1) unihome/bridge_overview WS command
    _, _, ov = await ws("unihome/bridge_overview")
    assert ov["homekit"]["count"] == 1
    hk_row = ov["homekit"]["bridges"][0]
    assert hk_row["entry_id"] == hk_entry.entry_id
    assert hk_row["paired"] is False
    assert hk_row["accessory_count"] == 2
    assert hk_row["budget_pct"] == 1.3
    assert hk_row["needs_accessory_mode"] == ["camera.porch_cam"]
    assert hk_row["pincode"] == "123-45-678"
    assert hk_row["xhm_uri"] == "X-HM://0023ISYWYTEST"
    assert ov["overlap_count"] == 1
    assert ov["overlaps"][0]["entity_id"] == "light.study_light"
    assert ov["overlaps"][0]["warning"] == "duplicate_apple_home_tile"

    # 2) unihome/homekit_action (setup_sheet + reset_accessory)
    _, _, sheet = await ws("unihome/homekit_action", action="setup_sheet")
    assert sheet["ok"] is True
    assert sheet["rooms"][0]["area_name"] == "Study"
    assert [e["entity_id"] for e in sheet["rooms"][0]["entities"]] == ["light.study_light"]

    _, _, reset_res = await ws(
        "unihome/homekit_action", action="reset_accessory", entity_ids=["light.study_light"]
    )
    assert reset_res == {"ok": True, "action": "reset_accessory", "entity_ids": ["light.study_light"]}
    assert reset_calls == [{"entity_id": ["light.study_light"]}]

    # 3) unihome/expose_apply (never auto-exposes lock/alarm/config)
    _, _, exp_res = await ws("unihome/expose_apply", preset="unihome_primary_safe")
    assert exp_res["ok"] is True
    assert exp_res["exposed"] == ["light.study_light"]
    assert exposed_store["cloud.google_assistant"] == {"light.study_light": {"should_expose": True}}
    assert "lock.front_lock" not in exposed_store["cloud.google_assistant"]
    assert "alarm_control_panel.home_alarm" not in exposed_store["cloud.google_assistant"]
    assert "switch.router_cfg" not in exposed_store["cloud.google_assistant"]

    # Non-admin rejected
    _, _, err = await ws("unihome/bridge_overview", admin=False)
    assert err[0] == "unauthorized"

    # 4) WS ecosystem_action(matter_bridge, quick_setup)
    hass.data[DOMAIN][INJECT_BRIDGE_CLIENT] = lambda cfg: MatterBridgeClient(
        base_url="http://127.0.0.1:8482",
        session=_FakeSession(
            lambda m, u, _kw: (
                _FakeResp(200, {"version": "3.4.0", "matter": True})
                if u.endswith("/api/health")
                else _FakeResp(
                    200,
                    {
                        "bridges": [
                            {
                                "id": "b1",
                                "name": "Bridge",
                                "port": 5540,
                                "commissioning": {
                                    "passcode": 20202021,
                                    "discriminator": 3840,
                                    "qrPairingCode": "MT:Y.K9042C00KA0648G00",
                                },
                            }
                        ]
                    },
                )
            )
        ),
    )
    _, _, qs = await ws("unihome/ecosystem_action", protocol="matter_bridge", action="quick_setup")
    assert qs["ok"] is True and "<svg " in qs["qr_svg"] and qs["manual_code_formatted"] == "3497-011-2332"
async def test_esphome_proxy_and_mesh_ws_actions_defensive_and_redacted(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    entry = await harness.setup()
    rt = entry.runtime_data

    # Proxy CRUD without mesh_pool wired yet (Checkpoint 1 compatibility)
    _, _, add_res = await ws(
        "unihome/esphome_action",
        action="add_proxy",
        proxy_id="proxy-hall",
        host="10.0.0.80",
        port=6053,
        noise_psk="secret-psk-123",
        password="secret-pw-456",
    )
    assert add_res["ok"] is True
    assert add_res["proxy"]["has_noise_psk"] is True
    assert "secret-psk-123" not in json.dumps(add_res)
    assert "secret-pw-456" not in json.dumps(add_res)

    _, _, upd_res = await ws(
        "unihome/esphome_action",
        action="update_proxy",
        proxy_id="proxy-hall",
        friendly_name="Hall Proxy",
        port=6054,
    )
    assert upd_res["proxy"]["name"] == "Hall Proxy" and upd_res["proxy"]["port"] == 6054

    _, _, scan_res = await ws("unihome/esphome_action", action="scan_proxies")
    assert scan_res["ok"] is True and any(p["proxy_id"] == "proxy-hall" for p in scan_res["proxies"])

    # Loopback TCP probe test_proxy
    srv = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        _, _, test_res = await ws("unihome/esphome_action", action="test_proxy", host="127.0.0.1", port=port)
        assert test_res["ok"] is True and test_res["reachable"] is True and test_res["rtt_ms"] >= 0
    finally:
        srv.close()
        await srv.wait_closed()

    # Mesh actions with no pool wired yet return graceful ok=True with reason
    _, _, rot_none = await ws("unihome/esphome_action", action="mesh_rotate_addr")
    assert rot_none["ok"] is True and rot_none["rotated"] is False

    _, _, gatt_none = await ws("unihome/esphome_action", action="mesh_reconnect_gatt")
    assert gatt_none["ok"] is True and gatt_none["reconnected"] is False

    # Now wire a mock mesh_pool + cloud api and re-test
    calls: list[tuple[str, Any]] = []

    class _FakePool:
        proxies = {"proxy-hall": SimpleNamespace(proxy_id="proxy-hall", node_id="proxy-hall", host="10.0.0.80", port=6054, connected=True)}
        active_proxy = "proxy-hall"

        async def sync_keys(self) -> None:
            calls.append(("sync_keys", None))

        async def rotate_src_addr(self) -> dict[str, Any]:
            calls.append(("rotate_src_addr", None))
            return {"src_addr": 0x0105}

        async def reconnect_gatt(self, did: str = "") -> dict[str, Any]:
            calls.append(("reconnect_gatt", did))
            return {"did": did}

    rt.mesh_pool = _FakePool()
    _, _, sync_res = await ws("unihome/esphome_action", action="mesh_sync_keys")
    assert sync_res["ok"] is True and sync_res["pool_synced"] is True
    _, _, rot_res = await ws("unihome/esphome_action", action="mesh_rotate_addr")
    assert rot_res["rotated"] is True and rot_res["src_addr"] == 0x0105
    _, _, gatt_res = await ws("unihome/esphome_action", action="mesh_reconnect_gatt", did="mesh.1")
    assert gatt_res["reconnected"] is True and gatt_res["did"] == "mesh.1"
    assert ("reconnect_gatt", "mesh.1") in calls

    _, _, rm_res = await ws("unihome/esphome_action", action="remove_proxy", proxy_id="proxy-hall")
    assert rm_res["ok"] is True and rm_res["proxies"] == []
async def test_ecosystems_payload_homekit_split_and_mesh_pool(hass: Any, harness: Any) -> None:
    from homeassistant.config_entries import ConfigEntry

    entry = await harness.setup()
    entry.runtime_data.mesh_pool = SimpleNamespace(proxies=["p1"], active_proxy="p1", connected=True)

    hk_ctrl = ConfigEntry("homekit_controller", title="Aqara G2H")
    hk_br = ConfigEntry("homekit", title="HA Bridge")
    hass.config_entries.entries[hk_ctrl.entry_id] = hk_ctrl
    hass.config_entries.entries[hk_br.entry_id] = hk_br

    payload = await eco_mod.async_build_ecosystems_payload(
        hass, EspHomeManager(), options={"esphome": {"enabled": False}}, entry=entry
    )
    hk_proto = payload["protocols"]["homekit"]
    assert [e["domain"] for e in hk_proto["inbound_entries"]] == ["homekit_controller"]
    assert [e["domain"] for e in hk_proto["outbound_entries"]] == ["homekit"]
    assert payload["mesh_pool"]["available"] is True
    assert payload["mesh_pool"]["active_proxy"] == "p1"
    assert "bridges_summary" in payload

    # _tcp_probe wrapper reuses unihome.net.engine.tcp_probe cleanly
    srv = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        ok, rtt, err = await eco_mod._tcp_probe("127.0.0.1", port)
        assert ok is True and rtt >= 0 and err == ""
    finally:
        srv.close()
        await srv.wait_closed()
async def test_cloud_ble_mesh_key_sync_and_display_expose_as_light(hass: Any) -> None:
    class _FakeMeshCloudApi:
        async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
            assert path == "/v2/blemesh/get_dev_mesh_ctl_info"
            return {
                "code": 0,
                "result": {
                    "ctl_info": [
                        {"did": "123456", "net_key": "aa" * 16, "app_key": "bb" * 16, "iv_index": 1}
                    ]
                },
            }

    mem: dict[str, Any] = {}
    acc = CloudAccountManager(hass, store_factory=lambda k: MemStore(mem, k), restore=None)
    acc.api = _FakeMeshCloudApi()
    acc.data = {"region": "cn", "devices": [{"did": "123456", "protocol": "mesh"}], "bindkeys": {}}

    res = await acc.async_sync_ble_mesh_keys()
    assert res == {"ok": True, "count": 1, "dids": ["123456"]}
    assert "aa" * 16 not in json.dumps(res)
    assert acc.ble_mesh_keys()["123456"]["iv_index"] == 1

    # Display expose_as_light flag + switch validation
    assert disp.normalize_one("switch", {"expose_as_light": True}) == {"expose_as_light": True}
    assert disp.normalize_one("switch", {"expose_as_light": False}) == {}
    assert disp.expose_as_light({"expose_as_light": True}) is True
    assert disp.expose_as_light(None) is False
    with pytest.raises(disp.DisplayError):
        disp.normalize_one("switch", {})
    with pytest.raises(disp.DisplayError):
        disp.normalize_one("switch", {"expose_as_light": "yes"})
async def test_latency_store_op_seeds_and_ttl(hass: Any) -> None:
    captured_ops: list[Any] = []
    router = SimpleNamespace(
        export_latency_seeds=lambda: {"1001": {"xiaomihub": 12.0}},
        export_op_latency_seeds=lambda: {"1001": {"xiaomihub": {"read": 10.0, "write": 18.0}}},
        seed_latencies=lambda _s: 0,
        seed_op_latencies=lambda ops: captured_ops.append(ops) or 2,
    )
    saved_n = await latency_store.async_save_seeds(hass, router, saved_at=1000.0)
    assert saved_n == 1
    stored = hass.data["_stores"][latency_store.STORE_KEY]
    assert stored["op_seeds"] == {"1001": {"xiaomihub": {"read": 10.0, "write": 18.0}}}
    assert stored["saved_at"] == 1000.0

    # Within TTL -> loads op seeds
    loaded = await latency_store.async_load_seeds(hass, router, ttl_s=60.0, now=1030.0)
    assert loaded == 2
    assert captured_ops == [{"1001": {"xiaomihub": {"read": 10.0, "write": 18.0}}}]

    # Expired TTL -> ignored
    captured_ops.clear()
    expired = await latency_store.async_load_seeds(hass, router, ttl_s=60.0, now=1200.0)
    assert expired == 0
    assert captured_ops == []

    # Backward-compatible flat seed file without saved_at still loads
    hass.data["_stores"][latency_store.STORE_KEY] = {"seeds": {"1001": {"miio_lan": 5.0}}}
    flat_seen: list[Any] = []
    flat_router = SimpleNamespace(seed_latencies=lambda s: flat_seen.append(s) or 1)
    assert await latency_store.async_load_seeds(hass, flat_router, ttl_s=60.0, now=999999.0) == 1
    assert flat_seen == [{"1001": {"miio_lan": 5.0}}]
async def test_supervisor_central_disconnect_notice_debounced_and_auto_dismissed(
    hass: Any,
    harness: Any,
) -> None:
    harness.store_mem["unihome.cloud_account"] = {
        "region": "cn",
        "devices": [],
        "bindkeys": {},
        "central": {"cn": "c", "cert_pem": "CERT", "key_pem": "KEY", "ca_pem": "CA"},
    }
    harness.account_kw = {"restore": None}
    harness.add(TransportKind.CENTRAL_MIPS, [light_info()])
    entry = await harness.setup(options={"central_hosts": [{"host": "192.0.2.40", "port": 8883}]})
    rt = entry.runtime_data
    t = harness.transports[TransportKind.CENTRAL_MIPS]
    clock = _Clock(0.0)
    rt.supervisor.watch.clock = clock

    clock.t = 0.0
    rt.supervisor._tick()
    t.health.connected = False
    clock.t = 1.0
    rt.supervisor._tick()
    clock.t = CENTRAL_DOWN_GRACE_S - 1.0
    rt.supervisor._tick()
    assert hass.data.get("_notifications", {}) == {}

    clock.t = CENTRAL_DOWN_GRACE_S + 2.0
    rt.supervisor._tick()
    nid = rt.supervisor._central_notice_id()
    assert nid in hass.data.get("_notifications", {})
    assert ISSUE_CENTRAL in rt.supervisor.issues.active

    # Reconnect automatically dismisses both repair issue and persistent notification.
    t.health.connected = True
    clock.t = CENTRAL_DOWN_GRACE_S + 5.0
    rt.supervisor._tick()
    assert nid not in hass.data.get("_notifications", {})
    assert ISSUE_CENTRAL not in rt.supervisor.issues.active


async def test_esphome_panel_device_rows_and_stack_adapter_allow_shared_manager(
    hass: Any,
    harness: Any,
) -> None:
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    from custom_components.unihome.const import DOMAIN
    from custom_components.unihome.core.stack_adapter import to_stack_options
    from unihome.platforms.esphome import EspHomeNodeSpec

    norm = to_stack_options({"esphome": {"enabled": True, "yaml_dir": "/tmp/esphome_yaml"}})
    assert norm["transports"]["esphome_mesh"]["options"]["allow_shared_manager"] is True

    entry = await harness.setup(options={"esphome": {"enabled": True}})
    rt = entry.runtime_data
    rt.esphome.set_specs([
        EspHomeNodeSpec(
            node_id="daikin-bry88ab151k",
            name="daikin-bry88ab151k",
            friendly_name="大金空气检测仪",
            host="10.0.0.51",
            mac="EC:62:60:FF:E2:40",
            project="DAIKIN.BRY88AB151K",
        ),
        EspHomeNodeSpec(
            node_id="desk-plug",
            name="desk-plug",
            friendly_name="书桌插排",
            host="10.0.0.52",
            mac="AA:BB:CC:DD:EE:10",
            project="ESP.Plug",
        ),
    ])

    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    area_reg = ar.async_get(hass)
    area_study = area_reg.async_get_or_create("书房")

    aq_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "esphome:EC:62:60:FF:E2:40")},
        name="大金空气检测仪",
    )
    dev_reg.async_update_device(aq_dev.id, area_id=area_study.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "esphome_aq_co2", device_id=aq_dev.id, suggested_object_id="daikin_co2")
    ent_reg.async_get_or_create("sensor", DOMAIN, "esphome_aq_pm25", device_id=aq_dev.id, suggested_object_id="daikin_pm25")
    ent_reg.async_get_or_create("sensor", DOMAIN, "esphome_aq_tvoc", device_id=aq_dev.id, suggested_object_id="daikin_tvoc")
    ent_reg.async_get_or_create("number", DOMAIN, "esphome_aq_co2_thr", device_id=aq_dev.id, suggested_object_id="co2_threshold")
    states = _FakeStates()
    states.set("sensor.daikin_co2", "650", unit_of_measurement="ppm", device_class="carbon_dioxide", friendly_name="CO2")
    states.set("sensor.daikin_pm25", "18", unit_of_measurement="µg/m³", device_class="pm25", friendly_name="PM2.5")
    states.set("sensor.daikin_tvoc", "120", unit_of_measurement="ppb", device_class="volatile_organic_compounds", friendly_name="TVOC")
    states.set("number.co2_threshold", "1000", min=400, max=5000, step=100, unit_of_measurement="ppm")

    plug_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "esphome:AA:BB:CC:DD:EE:10")},
        name="书桌插排",
    )
    ent_reg.async_get_or_create("switch", DOMAIN, "esphome_plug_relay", device_id=plug_dev.id, suggested_object_id="desk_plug_relay")
    states.set("switch.desk_plug_relay", "on", friendly_name="总开关")
    hass.states = states

    payload = rt.devices_payload()
    by_did = {r["did"]: r for r in payload["devices"]}
    assert "书房" in payload["rooms"]

    aq_row = by_did["esphome:EC:62:60:FF:E2:40"]
    assert aq_row["room"] == "书房"
    assert aq_row["type"] == "sensor" and aq_row["category"] == "air_monitor"
    assert aq_row["protocol"] == "esphome" and aq_row["local"] is True
    assert aq_row["online"] is True
    thr_ent = next(e for e in aq_row["entities"] if e["entity_id"] == "number.co2_threshold")
    assert thr_ent["vrange"] == [400.0, 5000.0, 100.0]

    plug_row = by_did["esphome:AA:BB:CC:DD:EE:10"]
    assert plug_row["type"] == "plug"
    assert any(e["entity_id"] == "switch.desk_plug_relay" and e.get("primary") for e in plug_row["entities"])


async def test_esphome_scan_add_remove_node_and_non_ble_proxy_exclusion(
    hass: Any,
    harness: Any,
    ws: Any,
) -> None:
    from unihome.platforms.esphome import EspHomeNodeSpec

    entry = await harness.setup(options={"esphome": {"enabled": True}})
    rt = entry.runtime_data
    rt.esphome.set_specs([
        EspHomeNodeSpec("esp8266-plug", "esp8266-plug", "Plug 8266", "10.0.0.71"),
        EspHomeNodeSpec("daikin-aq", "daikin-aq", "Daikin AQ", "10.0.0.72"),
    ])
    # Mark esp8266-plug without BLE proxy or send_mesh_pdu, daikin-aq with both
    rt.esphome._nodes["esp8266-plug"].device_info = {"bluetooth_proxy_feature_flags": 0}
    rt.esphome._nodes["esp8266-plug"].services = {}
    rt.esphome._nodes["daikin-aq"].device_info = {"bluetooth_proxy_feature_flags": 7}
    rt.esphome._nodes["daikin-aq"].services = {"send_mesh_pdu": object()}
    rt.esphome._nodes["daikin-aq"].supports_mesh_service = True

    _, _, scan_px = await ws("unihome/esphome_action", action="scan_proxies")
    pids = {p["proxy_id"] for p in scan_px["proxies"]}
    assert "daikin-aq" in pids and "esp8266-plug" not in pids

    _, _, scan_n = await ws("unihome/esphome_action", action="scan_nodes")
    assert scan_n["ok"] is True and scan_n["count"] >= 2

    _, _, add_n = await ws(
        "unihome/esphome_action",
        action="add_node",
        host="10.0.0.79",
        port=6053,
        friendly_name="Lab Node",
        noise_psk="super-secret-psk",
    )
    assert add_n["ok"] is True and add_n["node_id"] == "lab-node"
    assert "super-secret-psk" not in json.dumps(add_n["payload"])
    assert any(n["node_id"] == "lab-node" and n.get("removable") is True for n in add_n["payload"]["esphome"]["nodes"])

    _, _, rm_n = await ws("unihome/esphome_action", action="remove_node", node_id="lab-node")
    assert rm_n["ok"] is True
    assert all(n["node_id"] != "lab-node" for n in rm_n["payload"]["esphome"]["nodes"])


async def test_esphome_yaml_only_node_removable_and_unignored(
    hass: Any,
    harness: Any,
    ws: Any,
    tmp_path: Path,
) -> None:
    cfg_dir = tmp_path / "ha_cfg"
    esp_dir = cfg_dir / "esphome"
    esp_dir.mkdir(parents=True)
    yaml_file = esp_dir / "ghost-plug.yaml"
    yaml_file.write_text(
        "esphome:\n  name: ghost-plug\n  friendly_name: Ghost Plug\n\n"
        "wifi:\n  manual_ip:\n    static_ip: 10.0.0.91\n",
        encoding="utf-8",
    )
    hass.config.config_dir = str(cfg_dir)

    entry = await harness.setup(options={"esphome": {"enabled": True, "yaml_dir": str(esp_dir)}})
    _, _, eco = await ws("unihome/ecosystems")
    ghost = next((n for n in eco["esphome"]["nodes"] if n["node_id"] == "ghost-plug"), None)
    assert ghost is not None and ghost.get("removable") is True

    _, _, rm = await ws("unihome/esphome_action", action="remove_node", node_id="ghost-plug")
    assert rm["ok"] is True
    assert all(n["node_id"] != "ghost-plug" for n in rm["payload"]["esphome"]["nodes"])
    assert yaml_file.exists()
    assert "ghost-plug" in (entry.options.get("esphome", {}).get("ignored_nodes") or [])

    # Stays hidden after refresh
    _, _, ref = await ws("unihome/esphome_action", action="refresh")
    assert all(n["node_id"] != "ghost-plug" for n in ref["payload"]["esphome"]["nodes"])

    # Re-adding via add_node un-ignores it
    _, _, add = await ws(
        "unihome/esphome_action",
        action="add_node",
        node_id="ghost-plug",
        host="10.0.0.91",
        port=6053,
        friendly_name="Ghost Plug",
    )
    assert add["ok"] is True
    assert any(n["node_id"] == "ghost-plug" for n in add["payload"]["esphome"]["nodes"])
    assert "ghost-plug" not in (entry.options.get("esphome", {}).get("ignored_nodes") or [])


async def test_esphome_remove_and_yaml_delete_push_panel_and_cleanup_bridge(
    hass: Any,
    harness: Any,
    ws: Any,
    tmp_path: Path,
) -> None:
    cfg_dir = tmp_path / "ha_cfg"
    esp_dir = cfg_dir / "esphome"
    esp_dir.mkdir(parents=True)
    (esp_dir / "ghost-plug.yaml").write_text(
        "esphome:\n  name: ghost-plug\n  friendly_name: Ghost Plug\n\n"
        "wifi:\n  manual_ip:\n    static_ip: 10.0.0.91\n",
        encoding="utf-8",
    )
    (esp_dir / "del-plug.yaml").write_text(
        "esphome:\n  name: del-plug\n  friendly_name: Del Plug\n\n"
        "wifi:\n  manual_ip:\n    static_ip: 10.0.0.92\n",
        encoding="utf-8",
    )
    hass.config.config_dir = str(cfg_dir)

    entry = await harness.setup(options={"esphome": {"enabled": True, "yaml_dir": str(esp_dir)}})
    rt = entry.runtime_data
    events: list[dict[str, Any]] = []
    unsub = rt.panel_subscribe(events.append)
    try:
        # Simulate bridged in-memory entities for both nodes
        bridge = rt.esphome_bridge
        bridge._entities_by_node["ghost-plug"] = [
            SimpleNamespace(unique_id="esphome:ghost-plug:sensor:p", entity_id="sensor.ghost_p", hass=None)
        ]
        bridge._entities_by_key[("ghost-plug", 1)] = bridge._entities_by_node["ghost-plug"][0]
        bridge._added_uids.add("esphome:ghost-plug:sensor:p")
        bridge._entities_by_node["del-plug"] = [
            SimpleNamespace(unique_id="esphome:del-plug:sensor:p", entity_id="sensor.del_p", hass=None)
        ]
        bridge._entities_by_key[("del-plug", 1)] = bridge._entities_by_node["del-plug"][0]
        bridge._added_uids.add("esphome:del-plug:sensor:p")

        # Register HA registry entries owned by UniHome for del-plug
        from homeassistant.helpers import device_registry as dr, entity_registry as er

        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
        dev = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, "esphome:del-plug")},
            name="Del Plug",
        )
        dev.sw_version = ""
        ent_reg.async_get_or_create(
            "sensor",
            DOMAIN,
            "esphome:del-plug:sensor:p",
            config_entry=entry,
            device_id=dev.id,
        )

        # 1. remove_node cleans up bridge entities and pushes devices + status
        events.clear()
        _, _, rm = await ws("unihome/esphome_action", action="remove_node", node_id="ghost-plug")
        assert rm["ok"] is True
        assert "ghost-plug" not in bridge._entities_by_node
        assert ("ghost-plug", 1) not in bridge._entities_by_key
        assert "esphome:ghost-plug:sensor:p" not in bridge._added_uids
        ev_names = [e["event"] for e in events]
        assert "devices" in ev_names and "status" in ev_names
        dev_ev = next(e for e in events if e["event"] == "devices")
        assert all(d.get("did") != "esphome:ghost-plug" for d in dev_ev["data"]["devices"])

        # 2. yaml_delete cleans up bridge + HA registry entries and pushes devices + status
        events.clear()
        _, _, ydel = await ws("unihome/esphome_action", action="yaml_delete", filename="del-plug.yaml")
        assert ydel["ok"] is True
        assert "del-plug" not in bridge._entities_by_node
        assert ent_reg.async_get_entity_id("sensor", DOMAIN, "esphome:del-plug:sensor:p") is None
        assert dev_reg.async_get_device(identifiers={(DOMAIN, "esphome:del-plug")}) is None
        ev_names2 = [e["event"] for e in events]
        assert "devices" in ev_names2 and "status" in ev_names2
        dev_ev2 = next(e for e in events if e["event"] == "devices")
        assert all(d.get("did") != "esphome:del-plug" for d in dev_ev2["data"]["devices"])
    finally:
        unsub()
