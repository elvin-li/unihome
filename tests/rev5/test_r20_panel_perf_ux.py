"""Regression tests for R20: first-load gzip budget, panel memoization, and lazy-view UX."""
from __future__ import annotations

import gzip
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
SHIM = ROOT / "tests" / "panel" / "dom_shim.mjs"


def _run_node(script: str) -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "--import", str(SHIM), "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return proc.stdout


def test_r20_first_load_gzip_under_budget() -> None:
    files = ("unihome-panel.js", "i18n.js", "mdi-icons.js")
    total_gz = sum(len(gzip.compress((FE / f).read_bytes(), 9)) for f in files)
    assert total_gz < 52_350, f"First-load PANEL_FILES gzip-9 {total_gz} B >= 52,350 B"


def test_r20_filtered_devices_and_homes_memoization() -> None:
    fe_uri = FE.as_uri()
    out = _run_node(
        f"""
import assert from "node:assert/strict";
const P = await import("{fe_uri}/unihome-panel.js");
const DevView = await import("{fe_uri}/device-view.js");
const p = new P.UniHomePanel();
p._hass = {{
  language: "zh-CN",
  states: {{ "light.a": {{ state: "on", attributes: {{}} }} }},
  connection: {{ sendMessagePromise: async () => ({{}}), subscribeMessage: async () => () => {{}} }},
}};
p._setDevices({{
  devices: [
    {{ did: "d1", name: "Lamp", model: "yeelink.light.a", home: "我的家", room: "客厅", protocol: "wifi", online: true, path: "xiaomihub", entities: [{{ key: "l1", platform: "light", entity_id: "light.a", primary: true }}] }},
    {{ did: "d2", name: "Fan", model: "zhimi.fan.v1", home: "父母家", room: "卧室", protocol: "wifi", online: true, path: "cloud_http", entities: [{{ key: "f1", platform: "fan", entity_id: "fan.b", primary: true }}] }},
  ],
  rooms: ["客厅", "卧室"],
}});

const f1 = p._filteredDevices();
const f2 = p._filteredDevices();
assert.equal(f1, f2, "repeated _filteredDevices() should hit cache");
const h1 = p._homes();
const h2 = p._homes();
assert.equal(h1, h2, "repeated _homes() should hit cache");
assert.deepEqual(h1, ["我的家", "父母家"]);

// Unrelated HA state push must not bust _filteredDevices() or _homes() cache
p._render = () => {{}};
p.hass = {{ ...p._hass, states: {{ "light.a": {{ state: "off", attributes: {{}} }} }} }};
assert.equal(p._filteredDevices(), f1, "hass push should preserve _filteredDevices() memoization");
assert.equal(p._homes(), h1, "hass push should preserve _homes() memoization");

// Filter change produces a different filtered list
p._s.home = "父母家";
const fHome = p._filteredDevices();
assert.notEqual(fHome, f1);
assert.deepEqual(fHome.map((d) => d.did), ["d2"]);
assert.equal(p._filteredDevices(), fHome, "same filter after change should memoize");
p._s.home = "";

// Language change invalidates cache key
p._s.langPref = "en";
const fEn = p._filteredDevices();
assert.notEqual(fEn, f1);

// _onPush("device") invalidates cache
p._onPush({{ event: "device", data: {{ did: "d3", name: "Plug", model: "cuco.plug.v3", home: "新家", room: "书房", online: true, entities: [] }} }});
const hAfterPush = p._homes();
assert.notEqual(hAfterPush, h1);
assert.deepEqual(hAfterPush, ["我的家", "新家", "父母家"]);

// device-view save_general invalidates cache
const beforeSave = p._filteredDevices();
p._s.lazyDraft = {{ device: {{ edit_name: "Living Lamp", edit_room: "阳台" }} }};
await DevView.handleAction({{ fn: "save_general", ds: {{ did: "d1" }}, panel: p, WS: P.WS }});
const afterSave = p._filteredDevices();
assert.notEqual(afterSave, beforeSave, "save_general should invalidate memoized devices");
assert.equal(afterSave.find((d) => d.did === "d1").room, "阳台");

// _setDevices invalidates cache
p._setDevices({{ devices: [{{ did: "d9", name: "Only", model: "x.y", home: "单家", room: "R", online: true, entities: [] }}], rooms: ["R"] }});
assert.deepEqual(p._homes(), ["单家"]);
console.log("MEMO_OK");
"""
    )
    assert "MEMO_OK" in out


def test_r20_climate_external_temp_badge_and_copy_summary() -> None:
    fe_uri = FE.as_uri()
    out = _run_node(
        f"""
import assert from "node:assert/strict";
const P = await import("{fe_uri}/unihome-panel.js");
const DevView = await import("{fe_uri}/device-view.js");

const acBound = {{
  did: "ac1",
  name: "客厅空调",
  model: "xiaomi.aircondition.mt0",
  home: "我的家",
  room: "客厅",
  protocol: "wifi",
  online: true,
  path: "central_mips",
  p50_ms: 17.9,
  p95_ms: 34.0,
  ip: "10.0.0.50",
  mac: "AA:BB:CC:DD:EE:FF",
  paths: [{{ name: "central_mips", kind: "central_mips", p50_ms: 17.9 }}],
  entities: [{{
    key: "climate_1",
    platform: "climate",
    name: "空调",
    primary: true,
    entity_id: "climate.ac1",
    display: {{ temp_sensor: "sensor.living_temp" }},
  }}],
}};
const acPlain = {{
  ...acBound,
  did: "ac2",
  entities: [{{ key: "climate_2", platform: "climate", name: "空调", primary: true, entity_id: "climate.ac2" }}],
}};

const toasts = [];
let copiedText = "";
Object.defineProperty(globalThis, "navigator", {{
  value: {{ clipboard: {{ writeText: async (txt) => {{ copiedText = txt; }} }} }},
  configurable: true,
}});
const panel = {{
  _hass: {{
    states: {{
      "climate.ac1": {{ state: "cool", attributes: {{ temperature: 24, current_temperature: 25.1, hvac_modes: ["off", "cool", "heat"] }} }},
      "climate.ac2": {{ state: "cool", attributes: {{ temperature: 24, current_temperature: 26.0, hvac_modes: ["off", "cool", "heat"] }} }},
    }},
  }},
  _s: {{ rooms: ["客厅"], status: {{ transports: [] }}, lazyDraft: {{}} }},
  _favs: new Set(),
  _effLang: () => "zh",
  _toast: (m) => toasts.push(m),
}};

const htmlZh = DevView.renderDeviceDialog({{
  dev: acBound, panel, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
  localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon,
  KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {{}}, busy: new Set(),
}});
assert.match(htmlZh, /外置室温/);

const htmlZhLink = DevView.renderDeviceDialog({{
  dev: acBound, panel, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
  localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon,
  KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "link", draft: {{}}, busy: new Set(),
}});
assert.match(htmlZhLink, /复制诊断摘要/);

const htmlEn = DevView.renderDeviceDialog({{
  dev: acBound, panel, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
  localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon,
  KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "control", draft: {{}}, busy: new Set(),
}});
assert.match(htmlEn, /External sensor/);
const htmlEnLink = DevView.renderDeviceDialog({{
  dev: acBound, panel, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
  localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon,
  KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "link", draft: {{}}, busy: new Set(),
}});
assert.match(htmlEnLink, /Copy summary/);

// Unbound climate device does NOT show external sensor badge
const htmlPlain = DevView.renderDeviceDialog({{
  dev: acPlain, panel, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
  localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon,
  KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {{}}, busy: new Set(),
}});
assert.doesNotMatch(htmlPlain, /外置室温|External sensor/);

// Extract data-txt of Copy summary button and verify redaction + copy_txt handler
const m = htmlZhLink.match(/data-fn="copy_txt" data-txt="([^"]+)"[^>]*>[^<]*<svg[^>]*>.*?<\\/svg>复制诊断摘要/);
assert.ok(m, "Copy summary button with data-txt must exist");
const decoded = m[1].replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&#39;/g, "'");
const parsed = JSON.parse(decoded);
assert.deepEqual(parsed, {{
  name: "客厅空调",
  did: "ac1",
  model: "xiaomi.aircondition.mt0",
  path: "central_mips",
  p50_ms: 17.9,
  home: "我的家",
  room: "客厅",
}});
assert.equal("ip" in parsed, false);
assert.equal("mac" in parsed, false);
assert.doesNotMatch(decoded, /10\\.0\\.0\\.50|AA:BB:CC:DD:EE:FF/);

await DevView.handleAction({{ fn: "copy_txt", ds: {{ txt: decoded }}, panel, WS: P.WS }});
assert.equal(copiedText, decoded);
assert.equal(toasts.length, 1);
console.log("DEV_UX_OK");
"""
    )
    assert "DEV_UX_OK" in out


def test_r20_energy_view_ha_sensor_chips_and_more_info() -> None:
    fe_uri = FE.as_uri()
    out = _run_node(
        f"""
import assert from "node:assert/strict";
const P = await import("{fe_uri}/unihome-panel.js");
const Eng = await import("{fe_uri}/energy-view.js");

const haStates = {{
  "sensor.state_grid_3501001_balance": {{ state: "128.45", attributes: {{ unit_of_measurement: "CNY" }} }},
  "sensor.state_grid_3501001_last_day_usage": {{ state: "11.2", attributes: {{ unit_of_measurement: "kWh" }} }},
  "sensor.sgcc_3501001_month_usage": {{ state: "312.5", attributes: {{ unit_of_measurement: "kWh" }} }},
  "sensor.sgcc_3501001_month_cost": {{ state: "184.2", attributes: {{ unit_of_measurement: "CNY" }} }},
  "sensor.sgcc_3501001_month_estimate": {{ state: "245.0", attributes: {{ unit_of_measurement: "CNY" }} }},
  "sensor.sgcc_3501001_tier": {{ state: "Tier 1", attributes: {{}} }},
  "sensor.unrelated_kitchen_balance": {{ state: "99", attributes: {{}} }},
}};
const data = {{
  enabled: true,
  fresh_hours: 8,
  daily_budget: {{ remaining: 2, budget: 2 }},
  accounts: [
    {{
      tag: "3501001",
      org_name: "State Grid",
      balance: 128.45,
      last_day_usage: 11.2,
      last_day_date: "2026-12-03",
      month: {{ usage: 312.5, cost: 184.2, projected_usage: 410, projected_cost: 245, tier_name: "Tier 1", tariff: "resident_tou" }},
    }},
    {{
      tag: "9999002",
      org_name: "State Grid",
      balance: 50.0,
      month: {{ usage: 40, cost: 22 }},
    }},
  ],
}};

const html = Eng.render({{
  data,
  busy: new Set(),
  esc: P.esc,
  icon: P.icon,
  lang: "en",
  draft: {{}},
  panel: {{ _hass: {{ states: haStates }} }},
}});

for (const eid of [
  "sensor.state_grid_3501001_balance",
  "sensor.state_grid_3501001_last_day_usage",
  "sensor.sgcc_3501001_month_usage",
  "sensor.sgcc_3501001_month_cost",
  "sensor.sgcc_3501001_month_estimate",
  "sensor.sgcc_3501001_tier",
]) {{
  assert.ok(html.includes(`data-fn="more_info" data-eid="${{eid}}"`), `missing chip for ${{eid}}`);
}}
assert.ok(!html.includes("sensor.unrelated_kitchen_balance"), "unrelated sensor must not match");
// Second account without matching sensors should not get account 1's sensors
assert.equal(html.split('data-eid="sensor.state_grid_3501001_balance"').length - 1, 1);

const events = [];
const fakePanel = {{
  _s: {{}},
  dispatchEvent: (ev) => {{ events.push(ev); return true; }},
}};
await Eng.handleAction({{ fn: "more_info", ds: {{ eid: "sensor.sgcc_3501001_month_usage" }}, panel: fakePanel, WS: P.WS }});
assert.equal(events.length, 1);
assert.equal(events[0].type, "hass-more-info");
assert.equal(events[0].detail.entityId, "sensor.sgcc_3501001_month_usage");
assert.equal(events[0].bubbles, true);
assert.equal(events[0].composed, true);
console.log("ENERGY_UX_OK");
"""
    )
    assert "ENERGY_UX_OK" in out


def test_r20_demo_html_multi_home_and_temp_sensor() -> None:
    demo = (FE / "demo.html").read_text(encoding="utf-8")
    assert "我的家" in demo
    assert "父母家" in demo
    assert "temp_sensor:" in demo
    assert "sensor.demo_living_temp" in demo
    assert 'cnt("home")' in demo
