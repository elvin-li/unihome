"""Regression tests for Release v0.1.26: ESPHome live fallback/cleanup & iOS WebKit sheet/UI."""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.ecosystems.config import PROTOCOL_IDS  # noqa: E402
from custom_components.unihome.ecosystems.payload import build_ecosystems_payload  # noqa: E402
from custom_components.unihome.bridges.esphome import EspHomeHaBridge  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from tests.ha.conftest import hass  # noqa: E402,F401
from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec  # noqa: E402


# ------------------------------------------------------------------ 1. ESPHome live_entities & fallback


def test_esphome_snapshot_populates_live_entities_and_filters_missing() -> None:
    mgr = EspHomeManager()
    spec = EspHomeNodeSpec(node_id="noritz", name="noritz", friendly_name="Noritz", host="10.10.10.131")
    mgr.set_specs([spec])
    rt = mgr._nodes["noritz"]
    rt.connected = True
    rt.entities = {
        1: {"key": 1, "name": "Temperature", "object_id": "temperature", "kind": "SensorInfo", "unit": "°C", "accuracy_decimals": 1},
        2: {"key": 2, "name": "Pump", "object_id": "pump", "kind": "BinarySensorInfo", "unit": "", "accuracy_decimals": None},
        3: {"key": 3, "name": "Missing", "object_id": "missing", "kind": "SensorInfo", "unit": "%", "accuracy_decimals": 0},
        4: {"key": 4, "name": "NaN Sensor", "object_id": "nan", "kind": "SensorInfo", "unit": "", "accuracy_decimals": None},
        5: {"key": 5, "name": "IP Address", "object_id": "ip", "kind": "TextSensorInfo", "unit": "", "accuracy_decimals": None},
    }
    rt.raw_states = {3: SimpleNamespace(missing_state=True, state=42)}
    rt.states = {1: 42.34, 2: True, 3: 42, 4: math.nan, 5: "10.10.10.131"}

    snap = mgr.snapshot_node("noritz")
    assert snap["metrics"] == {}
    assert snap["switches"] == []
    assert snap["live_entities"] == [
        {"name": "Temperature", "state": "42.3", "unit": "°C", "kind": "SensorInfo"},
        {"name": "Pump", "state": "on", "unit": "", "kind": "BinarySensorInfo"},
        {"name": "IP Address", "state": "10.10.10.131", "unit": "", "kind": "TextSensorInfo"},
    ]


def test_build_ecosystems_payload_prefers_available_ha_then_live_entities(monkeypatch) -> None:
    fake_groups = {
        "esphome": [
            # Listed first: live official esphome device
            {
                "id": "dev_off",
                "name": "linpbell",
                "mac": "AA:BB:CC:DD:EE:01",
                "entity_count": 2,
                "entities": [
                    {"entity_id": "sensor.linp_wifi", "name": "WiFi", "state": "-55", "unit": "dBm"},
                    {"entity_id": "binary_sensor.bell", "name": "Bell", "state": "off", "unit": ""},
                ],
            },
            # Listed second: stale duplicate UniHome device with unavailable states
            {
                "id": "dev_stale",
                "name": "linpbell",
                "mac": "AA:BB:CC:DD:EE:01",
                "entity_count": 2,
                "entities": [
                    {"entity_id": "sensor.uh_wifi", "name": "WiFi", "state": "unavailable", "unit": "dBm"},
                    {"entity_id": "binary_sensor.uh_bell", "name": "Bell", "state": "unavailable", "unit": ""},
                ],
            },
            # Another device whose HA entities are all unavailable
            {
                "id": "dev_noritz",
                "name": "noritzcontroller",
                "mac": "AA:BB:CC:DD:EE:02",
                "entity_count": 1,
                "entities": [
                    {"entity_id": "sensor.noritz_t", "name": "Temperature", "state": "unavailable", "unit": "°C"},
                ],
            },
        ],
        "ble": [],
        "appliances": [],
        "cameras": [],
    }
    monkeypatch.setattr(
        "custom_components.unihome.ecosystems.payload._collect_ha_ecosystem_data",
        lambda _h, _c: {
            "groups": fake_groups,
            "ha_entries": {p: [] for p in PROTOCOL_IDS},
            "proto_devices": {p: [] for p in PROTOCOL_IDS},
            "hints": {p: {} for p in PROTOCOL_IDS},
        },
    )

    class _FakeMgr:
        persistent = True
        idle_ttl_s = 120.0

        def set_specs(self, _specs: list[Any]) -> None:
            return None

        def snapshot_all(self) -> list[dict[str, Any]]:
            return [
                {
                    "node_id": "linpbell",
                    "name": "linpbell",
                    "friendly_name": "linpbell",
                    "mac": "AA:BB:CC:DD:EE:01",
                    "connected": True,
                    "entity_count": 2,
                    "live_entities": [{"name": "WiFi", "state": "-55", "unit": "dBm"}],
                },
                {
                    "node_id": "noritz",
                    "name": "noritzcontroller",
                    "friendly_name": "noritzcontroller",
                    "mac": "AA:BB:CC:DD:EE:02",
                    "connected": True,
                    "entity_count": 27,
                    "live_entities": [{"name": "Temperature", "state": "45.0", "unit": "°C"}],
                },
            ]

    hass_stub = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda _dom="esphome": [
                SimpleNamespace(
                    entry_id="e1",
                    source="user",
                    disabled_by=None,
                    title="linpbell",
                    data={"host": "10.10.10.216", "port": 6053},
                ),
                SimpleNamespace(
                    entry_id="e2",
                    source="user",
                    disabled_by=SimpleNamespace(value="user"),
                    title="noritzcontroller",
                    data={"host": "10.10.10.131", "port": 6053},
                ),
            ]
        )
    )
    payload = build_ecosystems_payload(hass_stub, _FakeMgr(), options={"esphome": {"enabled": True}})  # type: ignore[arg-type]
    by_id = {n["node_id"]: n for n in payload["esphome"]["nodes"]}

    # linpbell picks official live HA entities over later stale unavailable ones
    assert by_id["linpbell"]["ha_entities"][0]["state"] == "-55"
    # noritz falls back to live_entities because HA entities are unavailable
    assert by_id["noritz"]["ha_entities"] == [{"name": "Temperature", "state": "45.0", "unit": "°C"}]
    assert by_id["noritz"]["ha_entity_count"] == 27


def test_esphome_bridge_cleans_stale_duplicate_unihome_entities(hass, monkeypatch) -> None:
    mac = "AA:BB:CC:DD:EE:33"
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    stale_dev = dev_reg.async_get_or_create(
        config_entry_id="uh_entry",
        identifiers={(DOMAIN, f"esphome:{mac}")},
        name="linpbell",
    )
    stale_ent = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"esphome:{mac}:sensor:WiFi",
        config_entry=SimpleNamespace(entry_id="uh_entry"),
        device_id=stale_dev.id,
    )
    official_ent = ent_reg.async_get_or_create(
        "sensor",
        "esphome",
        f"official_{mac}_wifi",
        config_entry=SimpleNamespace(entry_id="esp_official_1"),
    )

    mgr = EspHomeManager()
    spec = EspHomeNodeSpec(
        node_id="linpbell",
        name="linpbell",
        friendly_name="linpbell",
        host="10.10.10.216",
        mac=mac,
        ha_entry_id="esp_official_1",
    )
    mgr.set_specs([spec])
    monkeypatch.setattr(
        hass.config_entries,
        "async_get_entry",
        lambda eid: SimpleNamespace(entry_id=eid, disabled_by=None, source="user")
        if eid == "esp_official_1"
        else None,
    )
    monkeypatch.setattr(hass.config_entries, "async_entries", lambda _d=None: [])

    rt = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(entry_id="uh_entry"),
        esphome=mgr,
        option=lambda _k: {},
    )
    bridge = EspHomeHaBridge(rt)
    added = bridge.sync_node_entities("linpbell")
    assert added == 0
    assert ent_reg.async_get(stale_ent.entity_id) is None
    assert ent_reg.async_get(official_ent.entity_id) is not None
    assert dev_reg.async_get(stale_dev.id) is None
    bridge.close()


# ------------------------------------------------------------------ 2. iOS WKWebView sheet & mobile CSS


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ios_non_modal_sheet_scrim_and_mobile_beauty_css() -> None:
    fe = ROOT / "custom_components" / "unihome" / "frontend"
    panel_js = (fe / "unihome-panel.js").read_text(encoding="utf-8")
    root_js = (fe / "root-view.js").read_text(encoding="utf-8")
    dev_js = (fe / "device-view.js").read_text(encoding="utf-8")

    # .row and .set first-of-type rules reset only border-top, without width:20px bleed
    assert ".kv-rows .kv:first-child,.row:first-of-type{border-top:0}" in panel_js
    assert ".set:first-of-type{border-top:0}" in root_js
    assert ".kv-rows .kv:first-child,.row:first-of-type,.set input[type=checkbox]" not in panel_js

    # Mobile & desktop clean beautification CSS checks
    assert ".gd{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}" in panel_js
    assert re.search(
        r"\.loc-pills,[^\{]*\.chips\.rooms,[^\{]*\.chips\.scenes\{flex-wrap:nowrap;overflow-x:auto;-webkit-overflow-scrolling:touch",
        panel_js,
    )
    assert ".dlg-scrim{position:fixed;inset:0;z-index:9998" in dev_js
    assert "dialog.dev-dlg.ios-sheet[open]{position:fixed;top:auto;left:0;right:0;bottom:0;z-index:9999" in dev_js
    assert "flex:1 1 auto;min-height:0" in dev_js
    assert "backdrop-filter:none;-webkit-backdrop-filter:none" in dev_js

    script = f"""
import assert from "node:assert/strict";
const setNav = (v) => Object.defineProperty(globalThis, "navigator", {{ value: v, configurable: true }});
setNav({{ userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148", platform: "iPhone", maxTouchPoints: 5 }});
const makeEl = () => {{
  const attrs = new Map();
  const cls = new Set();
  return {{
    tagName: "DIV",
    style: {{}},
    dataset: {{}},
    hidden: false,
    open: false,
    innerHTML: "",
    children: [],
    className: "",
    classList: {{
      add: (c) => cls.add(c),
      remove: (c) => cls.delete(c),
      contains: (c) => cls.has(c),
    }},
    setAttribute: (k, v) => {{ attrs.set(k, v); if (k === "open") thisOpen(true); }},
    getAttribute: (k) => attrs.get(k),
    hasAttribute: (k) => attrs.has(k),
    removeAttribute: (k) => {{ attrs.delete(k); if (k === "open") thisOpen(false); }},
    querySelector: () => null,
    replaceChildren: () => {{}},
    addEventListener: () => {{}},
    contains: () => false,
    showModal() {{ throw new Error("iOS MUST NOT call showModal"); }},
    close() {{ attrs.delete("open"); }},
  }};
  function thisOpen(v) {{}}
}};
globalThis.document = {{
  createElement: () => {{
    const attrs = new Map();
    const cls = new Set();
    const el = {{
      style: {{}},
      dataset: {{}},
      hidden: false,
      get open() {{ return attrs.has("open"); }},
      innerHTML: "",
      classList: {{ add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c) }},
      setAttribute: (k, v) => attrs.set(k, v),
      hasAttribute: (k) => attrs.has(k),
      removeAttribute: (k) => attrs.delete(k),
      querySelector: () => null,
      addEventListener: () => {{}},
      contains: () => false,
      showModal() {{ el._showModalCalled = true; }},
      close() {{ attrs.delete("open"); }},
    }};
    return el;
  }},
}};
const P = await import("{fe.as_uri()}/unihome-panel.js");
const Dev = await import("{fe.as_uri()}/device-view.js");
const p = new P.UniHomePanel();
p.shadowRoot.appendChild = () => {{}};
p._hass = {{ language: "zh-CN", states: {{ "light.a": {{ state: "on", attributes: {{}} }} }}, connection: {{ sendMessagePromise: async () => ({{}}), subscribeMessage: async () => () => {{}} }} }};
p._scrim = document.createElement("div");
p._scrim.hidden = true;
p._dlg = document.createElement("dialog");
p._mods = {{ device: Dev }};
p._s.devices = [{{ did: "d1", name: "Lamp", model: "yeelink.light.a", room: "客厅", protocol: "wifi", online: true, path: "xiaomihub", entities: [{{ platform: "light", entity_id: "light.a", primary: true }}] }}];
p._s.devDid = "d1";

p._paintDlg();
assert.equal(p._isIOS(), true);
assert.equal(p._dlg._showModalCalled, undefined, "iOS must bypass showModal()");
assert.equal(p._dlg.classList.contains("ios-sheet"), true);
assert.equal(p._dlg.hasAttribute("open"), true);
assert.equal(p._scrim.hidden, false);
assert.ok(p._dlg.innerHTML.includes("Lamp"));

p._closeDlg(true);
assert.equal(p._dlg.classList.contains("ios-sheet"), false);
assert.equal(p._dlg.hasAttribute("open"), false);
assert.equal(p._scrim.hidden, true);

// Desktop browser still uses showModal()
setNav({{ userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/130.0.0.0", platform: "MacIntel", maxTouchPoints: 0 }});
assert.equal(p._isIOS(), false);
p._paintDlg();
assert.equal(p._dlg._showModalCalled, true, "Desktop must call showModal()");
assert.equal(p._dlg.classList.contains("ios-sheet"), false);
assert.equal(p._scrim.hidden, true);
console.log("IOS_SHEET_OK");
"""
    shim = ROOT / "tests" / "panel" / "dom_shim.mjs"
    proc = subprocess.run(
        ["node", "--import", str(shim), "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"{proc.stderr}\n{proc.stdout}"
    assert "IOS_SHEET_OK" in proc.stdout
