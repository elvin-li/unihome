"""Regression tests for Release v0.1.25: Issue #62, Issue #63, iOS dialog, and VRF local routing."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from custom_components.unihome.core import display as disp  # noqa: E402
from custom_components.unihome.climate import UniHomeClimate  # noqa: E402
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice  # noqa: E402
from tests.tha2.conftest import make  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.stack import _miio_lan_subdevices  # noqa: E402
from unihome.transports.miio_lan import create_transport  # noqa: E402
from unihome.transports.miio_lan.push import parse_uplink  # noqa: E402


# ------------------------------------------------------------------ 1. Issue #62: climate temp_sensor


def test_climate_display_temp_sensor_validation():
    assert disp.normalize_one("climate", {"temp_sensor": "  Sensor.Bedroom_Temp "}) == {
        "temp_sensor": "sensor.bedroom_temp"
    }
    assert disp.normalize_one("climate", {"temp_sensor": ""}) == {}
    assert disp.effective("climate", None) == {"temp_sensor": ""}
    with pytest.raises(disp.DisplayError):
        disp.normalize_one("climate", {"temp_sensor": "bad entity id"})
    with pytest.raises(disp.DisplayError):
        disp.normalize_one("climate", {"temp_sensor": 123})


async def test_climate_bound_external_temp_sensor_live_and_fallback(monkeypatch):
    # Climate entity representing an IR AC companion without native current_temperature
    ent, rt = make(UniHomeClimate, {"on": (2, 1), "target_temperature": (2, 3)})
    assert ent.native_current_temperature is None

    class _States:
        def __init__(self):
            self.map = {}

        def get(self, eid):
            return self.map.get(eid)

    states = _States()
    unsubs = []
    callbacks = []

    def fake_track(hass, entity_ids, action):
        callbacks.append((tuple(entity_ids), action))

        def _unsub():
            unsubs.append(tuple(entity_ids))

        return _unsub

    monkeypatch.setitem(
        sys.modules,
        "homeassistant.helpers.event",
        SimpleNamespace(async_track_state_change_event=fake_track),
    )
    hass = SimpleNamespace(states=states)
    ent.hass = hass
    ent.async_write_ha_state = MagicMock()

    rt.view = {"temp_sensor": "sensor.bedroom_temp"}
    states.map["sensor.bedroom_temp"] = SimpleNamespace(
        state="23.4",
        attributes={"unit_of_measurement": "°C", "device_class": "temperature"},
    )
    await ent.async_added_to_hass()
    assert ent.native_current_temperature == 23.4
    assert len(callbacks) == 1
    assert callbacks[0][0] == ("sensor.bedroom_temp",)

    # External sensor state change pushes HA state update cleanly
    states.map["sensor.bedroom_temp"] = SimpleNamespace(
        state="77",
        attributes={"unit_of_measurement": "°F"},
    )
    ent._on_bound_temp_change(None)
    ent.async_write_ha_state.assert_called_once()
    assert ent.native_current_temperature == 25.0

    # Unavailable external sensor falls back to built-in role (or None when AC companion lacks one)
    states.map["sensor.bedroom_temp"] = SimpleNamespace(state="unavailable", attributes={})
    assert ent.native_current_temperature is None

    # With built-in sensor present, fallback returns built-in reading
    ent2, rt2 = make(UniHomeClimate, {"current_temperature": (2, 4)})
    rt2.values[(2, 4)] = 21.5
    rt2.view = {"temp_sensor": "sensor.missing_temp"}
    ent2.hass = hass
    assert ent2.native_current_temperature == 21.5

    # Re-sync listener when display options change, and clean up on removal
    rt.view = {"temp_sensor": "sensor.study_temp"}
    ent._on_push("display", None)
    assert ("sensor.bedroom_temp",) in unsubs
    assert callbacks[-1][0] == ("sensor.study_temp",)
    await ent.async_will_remove_from_hass()
    assert ("sensor.study_temp",) in unsubs


# ------------------------------------------------------------------ 2. Issue #63 & iOS dialog


def test_runtime_device_row_exposes_home_when_present():
    from custom_components.unihome.runtime import UniHomeRuntime

    rt = object.__new__(UniHomeRuntime)
    info = DeviceInfo(did="d1", model="xiaomi.light.lamp1", name="Lamp", extra={"home": "父母家"})
    rt.hub = SimpleNamespace(
        device=lambda d: info,
        sources=lambda d: {TransportKind.MIIO_LAN},
    )
    rt.route = lambda d: {"path": "miio_lan", "p50_ms": 5.0}
    rt.path_metrics = lambda d: {}
    rt._router_transports = lambda: []
    rt.stack = SimpleNamespace(router=None)
    rt.pins = {}
    rt.manager = SimpleNamespace(entity_rows=lambda d, _ent_reg=None: [])
    rt._reg_name_and_room = lambda d, i, _dev_reg=None, _area_reg=None: ("Lamp", "客厅")
    rt.available = lambda d: True
    rt.excluded = set()
    rt.hass = SimpleNamespace(config=SimpleNamespace(language="zh"))
    rt._badge_explain = lambda d, r: {}
    rt._bindkey = lambda i, _manual_keys=None: None

    row = rt.device_payload("d1")
    assert row["home"] == "父母家"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_panel_multi_home_separation_and_ios_dialog_fixes():
    panel_js = (ROOT / "custom_components/unihome/frontend/unihome-panel.js").read_text(encoding="utf-8")
    dev_js = (ROOT / "custom_components/unihome/frontend/device-view.js").read_text(encoding="utf-8")

    # iOS WebKit fixes:
    # 1) container-type: inline-size moved off :host onto .uh-shell (sibling of <dialog>)
    host_css = panel_js.split(":host{", 1)[1].split("}", 1)[0]
    assert "container-type" not in host_css
    assert ".uh-shell{container-type:inline-size}" in panel_js
    assert "touch-action:manipulation" in panel_js
    # 2) Text node target normalized in _onClick
    assert "nodeType===3" in panel_js
    # 3) No @starting-style opacity:0 trap on iOS Safari; has :not(:modal) fallback
    assert "@starting-style" not in dev_js
    assert "dialog.dev-dlg[open]:not(:modal)" in dev_js

    # Node behavioral check on multi-home filtering & room separation
    script = f"""
import assert from "node:assert/strict";
const defs = new Map();
globalThis.customElements = {{ get: (k) => defs.get(k), define: (k, v) => defs.set(k, v) }};
const panelUrl = new URL("file://{ROOT}/custom_components/unihome/frontend/unihome-panel.js").href;
await import(panelUrl);
const Ctor = defs.get("unihome-panel");
const p = new Ctor();
p._hass = {{ states: {{}}, locale: {{ language: "zh" }} }};
p._s.langPref = "zh";
p._s.devices = [
  {{ did: "1", name: "主家灯", room: "客厅", home: "我的家", online: true, path: "miio_lan", kind: "miio_lan", entities: [{{ platform: "light", entity_id: "light.a", primary: true }}] }},
  {{ did: "2", name: "父母灯", room: "客厅", home: "父母家", online: true, path: "cloud_http", kind: "cloud_http", entities: [{{ platform: "light", entity_id: "light.b", primary: true }}] }},
];
p._s.rooms = ["客厅"];
let html = p._p_devices();
assert.ok(html.includes("全部家庭"), "shows home chips when >=2 homes");
assert.ok(html.includes("我的家 · 客厅"), "separates identically named rooms by home");
assert.ok(html.includes("父母家 · 客厅"), "separates identically named rooms by home");
p._s.home = "父母家";
html = p._p_devices();
assert.ok(html.includes("父母灯"));
assert.ok(!html.includes("主家灯"));
// Paths view shows home selector when multi-home
const pathHtml = p._pathList();
assert.ok(pathHtml.includes('data-bind="home"'));
// Single home omits home chips cleanly
p._s.home = "";
p._s.devices = [p._s.devices[0]];
assert.ok(!p._p_devices().includes("全部家庭"));
"""
    r = subprocess.run(
        ["node", "--import", str(ROOT / "tests/panel/dom_shim.mjs"), "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr + r.stdout


# ------------------------------------------------------------------ 3. Hassbian #93: VRF gateway subdevice miio_lan proxy


async def test_miio_lan_subdevice_proxy_for_wifi_gateway():
    class VrfGateway(FakeDevice):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.child_props: dict[tuple[str, int, int], Any] = {("vrf_ac_1", 2, 1): True, ("vrf_ac_1", 2, 4): 24.5}

        def handle(self, method: str, params: Any) -> dict:
            if method == "get_properties":
                out = []
                for p in params:
                    key = (str(p.get("did")), p["siid"], p["piid"])
                    if key in self.child_props:
                        out.append({**p, "code": 0, "value": self.child_props[key]})
                    else:
                        out.append({**p, "code": -4004})
                return {"result": out}
            if method == "set_properties":
                out = []
                for p in params:
                    self.child_props[(str(p.get("did")), p["siid"], p["piid"])] = p["value"]
                    out.append({**p, "code": 0})
                return {"result": out}
            if method == "action":
                if str(params.get("did")) == "vrf_bad":
                    return {"error": {"code": -4004, "message": "not found"}}
                return {"result": {"did": params.get("did"), "code": 0, "out": []}}
            return super().handle(method, params)

    gw_fake = await VrfGateway.create(did=800001)
    gw = DeviceInfo(
        did="800001", model="090615.gateway.vrfgw", name="VRV网关",
        ip="127.0.0.1", token=FAKE_TOKEN, protocol="wifi", extra={"miio_port": gw_fake.port},
    )
    ac1 = DeviceInfo(
        did="vrf_ac_1", model="sochuang.aircondition.v1", name="客厅空调",
        parent_did="800001", protocol="subdevice",
    )
    ac_bad = DeviceInfo(
        did="vrf_bad", model="sochuang.aircondition.v1", name="BadChild",
        parent_did="800001", protocol="subdevice",
    )
    mgl = DeviceInfo(
        did="mgl1", model="lumi.gateway.mgl03", name="Multimode",
        ip="127.0.0.1", token=FAKE_TOKEN, protocol="wifi", extra={"miio_port": gw_fake.port},
    )
    mgl_child = DeviceInfo(did="zig1", model="lumi.sensor.v1", parent_did="mgl1", protocol="zigbee")

    # _miio_lan_subdevices includes VRF child and excludes lumi.gateway.* child
    subs = _miio_lan_subdevices([gw, ac1, ac_bad, mgl, mgl_child], [gw, mgl])
    assert [s.did for s in subs] == ["vrf_ac_1", "vrf_bad"]

    bus = EventBus()
    tr = create_transport(TransportKind.MIIO_LAN, bus, {}, SimpleNamespace(
        tokens=SimpleNamespace(devices=lambda: [gw, ac1, ac_bad, mgl, mgl_child])
    ))
    await tr.start()
    try:
        # Normal add_device still rejects parent_did
        assert tr.add_device(ac1) is False
        assert tr.add_subdevice(mgl_child) is False
        assert tr.can_reach("vrf_ac_1") is True

        # get_props / set_props / call_action route through gw with child did
        got = await tr.get_props([PropKey("vrf_ac_1", 2, 1), PropKey("vrf_ac_1", 2, 4)])
        assert [g.value for g in got] == [True, 24.5]
        set_res = await tr.set_props([PropValue(PropKey("vrf_ac_1", 2, 1), False)])
        assert set_res[0].code == 0
        assert gw_fake.child_props[("vrf_ac_1", 2, 1)] is False
        act_res = await tr.call_action(ActionCall("vrf_ac_1", 2, 1, []))
        assert act_res["code"] == 0

        # Gateway-pushed uplink with item did routes to child PropKey
        props, _ = parse_uplink(
            "800001",
            {"method": "properties_changed", "params": [{"did": "vrf_ac_1", "siid": 2, "piid": 4, "value": 22.0}]},
            TransportKind.MIIO_LAN,
        )
        assert len(props) == 1 and props[0].key == PropKey("vrf_ac_1", 2, 4) and props[0].value == 22.0

        # Unsupported child RPC parks ONLY the child and leaves parent healthy
        from unihome.transports.base import NotSupported

        with pytest.raises(NotSupported):
            await tr.get_props([PropKey("vrf_bad", 2, 1)])
        assert tr.can_reach("vrf_bad") is False
        assert tr.can_reach("800001") is True
        assert tr.can_reach("vrf_ac_1") is True
    finally:
        await tr.stop()
        gw_fake.close()
