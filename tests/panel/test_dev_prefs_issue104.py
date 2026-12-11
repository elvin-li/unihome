"""Tests for Issue #104 (Devices view preferences) and root-view action offload."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
SHIM = Path(__file__).resolve().parent / "dom_shim.mjs"

JS_TEST = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const feDir = process.argv[1];

const memStore = new Map();
globalThis.localStorage = {
  getItem: (k) => (memStore.has(k) ? memStore.get(k) : null),
  setItem: (k, v) => { memStore.set(k, String(v)); },
  removeItem: (k) => { memStore.delete(k); },
  clear: () => { memStore.clear(); },
};

const P = await import(pathToFileURL(`${feDir}/unihome-panel.js`));
const D = await import(pathToFileURL(`${feDir}/device-view.js`));
const R = await import(pathToFileURL(`${feDir}/root-view.js`));
const { esc } = await import(pathToFileURL(`${feDir}/view-utils.js`));
const icon = (n, sz = 18) => `<svg data-i="${n}" data-sz="${sz}"></svg>`;

const fakeDevs = [
  { did: "lg1", name: "客厅主灯组", home: "HomeA", room: "客厅", model: "xiaomi.light.group", protocol: "mesh_group", group_members: ["l1"], category: "light", online: true, entities: [{ entity_id: "light.lg1", platform: "light", primary: true }] },
  { did: "l1", name: "客厅筒灯1", home: "HomeA", room: "客厅", model: "yeelink.light.spot", category: "light", online: true, entities: [{ entity_id: "light.l1", platform: "light", primary: true }] },
  { did: "l2", name: "客厅灯带", home: "HomeA", room: "客厅", model: "yeelink.light.strip", category: "light", online: true, entities: [{ entity_id: "light.l2", platform: "light", primary: true }] },
  { did: "l3", name: "次卧吸顶灯", home: "HomeA", room: "次卧", model: "yeelink.light.ceiling", category: "light", online: true, entities: [{ entity_id: "light.l3", platform: "light", primary: true }] },
  { did: "sw1", name: "玄关双开", home: "HomeA", room: "玄关", model: "lumi.switch.b2na", category: "switch", online: true, entities: [{ entity_id: "switch.sw1", platform: "switch", primary: true }] },
  { did: "ac1", name: "主卧空调", home: "HomeB", room: "主卧", model: "lumi.aircondition.acn05", category: "climate", online: true, entities: [{ entity_id: "climate.ac1", platform: "climate", primary: true }] },
];

// 1. Default home persistence & stale home fallback
globalThis.localStorage.setItem("uh_dev_cfg_v1", JSON.stringify({ dh: "HomeA", lg: 0, hs: 0, ro: ["玄关", "次卧", "客厅"] }));
const panel = new P.UniHomePanel();
panel._hass = { language: "zh-Hans", connection: { sendMessagePromise: async () => ({}), subscribeMessage: async () => () => {} } };
panel._s.page = "devices";
panel._s.status = {};
assert.equal(panel._dp.dh, "HomeA");
assert.equal(panel._s.home, "HomeA");
panel._setDevices({ devices: fakeDevs, rooms: ["客厅", "次卧", "玄关", "主卧"] });
assert.equal(panel._s.home, "HomeA", "valid default home stays active");

// Stale default home falls back to ""
globalThis.localStorage.setItem("uh_dev_cfg_v1", JSON.stringify({ dh: "NonExistentHome", lg: 0, hs: 0, ro: [] }));
const stalePanel = new P.UniHomePanel();
stalePanel._hass = panel._hass;
stalePanel._s.page = "devices";
assert.equal(stalePanel._s.home, "NonExistentHome");
stalePanel._setDevices({ devices: fakeDevs, rooms: ["客厅", "次卧", "玄关", "主卧"] });
assert.equal(stalePanel._s.home, "", "stale dh clears to all homes when loaded homes exist");

// 2. Light group display modes (lg=0, 1, 2)
const ids = (arr) => arr.map((x) => x.did).sort();
assert.deepEqual(ids(panel._filteredDevices()), ["l1", "l2", "l3", "lg1", "sw1"]);

panel._setDevPrefs({ lg: 1 });
assert.deepEqual(ids(panel._filteredDevices()), ["l3", "lg1", "sw1"], "lg=1 hides grouped & same-room lights while keeping ungrouped room light");

panel._setDevPrefs({ lg: 2 });
assert.deepEqual(ids(panel._filteredDevices()), ["lg1", "sw1"], "lg=2 shows light groups only among lights");

// 3. Hide switches (hs=1), while category switch filter still shows them
panel._setDevPrefs({ lg: 0, hs: 1 });
assert.deepEqual(ids(panel._filteredDevices()), ["l1", "l2", "l3", "lg1"], "hs=1 hides switch devices in default view");
panel._s.cat = "switch";
assert.deepEqual(ids(panel._filteredDevices()), ["sw1"], "explicit switch category filter overrides hs=1");
panel._s.cat = "";

// 4. Custom room ordering & rendered chips/sections + Config button
panel._setDevPrefs({ hs: 0, ro: ["玄关", "次卧", "客厅"] });
assert.equal(panel._rmCmp("玄关", "客厅") < 0, true);
assert.equal(panel._rmCmp("", "玄关") > 0, true, "unassigned room always sorts last");
const dtHtml = panel._dt().h;
assert.ok(dtHtml.includes('data-a="dev_cfg"'), "Devices toolbar renders Config button");
assert.ok(dtHtml.includes('class="loc-seg"'), "Devices status pills use segmented track");
assert.ok(dtHtml.includes('class="chips rooms rtabs"'), "Rooms use underline tab rail");
assert.ok(dtHtml.includes('class="chips cats"'), "Categories use icon-tagged chip rail");
const idxXuan = dtHtml.indexOf("<h2>玄关");
const idxCi = dtHtml.indexOf("<h2>次卧");
const idxKe = dtHtml.indexOf("<h2>客厅");
assert.ok(idxXuan > 0 && idxCi > idxXuan && idxKe > idxCi, "room sections follow custom ro order");

// 5. renderDevicePrefsDialog (zh & en) + scroll CSS + device-view actions/changes + dialog close
assert.ok(D.STYLES.includes(".dlg-body{flex:1 1 auto;min-height:0;overflow-y:auto") && D.STYLES.includes("display:flex;flex-direction:column"));
assert.ok(D.STYLES.includes(".dlg-body>*{flex:none}") && D.STYLES.includes(".dlg-foot{"));
const dlgZh = D.renderDevicePrefsDialog({ panel, icon, lang: "zh" });
assert.ok(dlgZh.includes("设备页显示配置"));
assert.ok(dlgZh.includes("全部家庭") && dlgZh.includes("HomeA") && dlgZh.includes("HomeB"));
assert.ok(dlgZh.includes("隐藏灯组内单灯") && dlgZh.includes("只显示灯组"));
assert.ok(dlgZh.includes('class="ios-group prefs-rooms"') && dlgZh.includes('class="dlg-foot"'));
assert.ok(dlgZh.indexOf('class="dlg-foot"') > dlgZh.indexOf('class="ios-group prefs-rooms"'));
const dlgEn = D.renderDevicePrefsDialog({ panel, icon, lang: "en" });
assert.ok(dlgEn.includes("Devices View Preferences") && dlgEn.includes("Hide Switch Devices"));

let rendered = 0;
let toasted = "";
panel._render = () => { rendered++; };
panel._toast = (m) => { toasted = m; };
panel._s.devCfg = 1;

await D.handleAction({ fn: "prefs_lg", ds: { val: "2" }, panel });
assert.equal(panel._dp.lg, 2);
await D.handleChange({ el: { value: "HomeB" }, ds: { mode: "prefs_home" }, panel });
assert.equal(panel._dp.dh, "HomeB");
assert.equal(panel._s.home, "HomeB");
await D.handleChange({ el: { checked: true }, ds: { mode: "prefs_hs" }, panel });
assert.equal(panel._dp.hs, 1);
await D.handleAction({ fn: "prefs_room_move", ds: { room: "客厅", dir: "top" }, panel });
assert.equal(panel._dp.ro[0], "客厅");
await D.handleAction({ fn: "prefs_room_move", ds: { room: "客厅", dir: "down" }, panel });
assert.equal(panel._dp.ro[1], "客厅");
await D.handleAction({ fn: "prefs_room_move", ds: { room: "客厅", dir: "up" }, panel });
assert.equal(panel._dp.ro[0], "客厅");
await D.handleAction({ fn: "prefs_room_reset", ds: {}, panel });
assert.deepEqual(panel._dp.ro, []);
await D.handleAction({ fn: "prefs_reset_all", ds: {}, panel });
assert.deepEqual(panel._dp, { dh: "", lg: 0, hs: 0, ro: [] });
assert.equal(panel._s.home, "");
assert.ok(rendered >= 7 && toasted);
const persisted = JSON.parse(globalThis.localStorage.getItem("uh_dev_cfg_v1"));
assert.deepEqual(persisted, { dh: "", lg: 0, hs: 0, ro: [] });

// initDialog close clears devCfg
const evs = {};
const fakeDlg = { addEventListener: (k, fn) => { evs[k] = fn; }, classList: { remove() {} }, replaceChildren() {} };
D.initDialog(fakeDlg, panel);
panel._s.devCfg = 1;
evs.close();
assert.equal(panel._s.devCfg, 0);

// 6. Offloaded root-view handleRootAction cases (chost_save resets port to 18883, etc.)
const wsCalls = [];
const mockPanel = {
  _s: {
    chost: { host: "10.0.0.5", port: 18889 },
    settings: { zhonghong_enabled: true },
    zhDraft: { host: "10.0.0.8" },
    cssh: null,
  },
  _zh: false,
  t: { saved: "Saved" },
  _ws: async (tp, ex) => { wsCalls.push([tp, ex]); return tp === "unihome/settings_set" ? { options: { ...mockPanel._s.settings, ...(ex.options || {}) } } : { ok: true }; },
  _withBusy: async (_k, fn) => fn(),
  _toast: () => {},
  _lp: async () => {},
  _ec: () => ({ host: "10.0.0.1", port: 22, user: "root", password: "", has_password: true, lan_port: 18889, mode: "ssh_tunnel", plaintext: true }),
  _csh: (v) => v || { host: "10.0.0.1" },
  _zhCfg: () => ({ en: true, host: "10.0.0.8", tr: "tcp", port: 9999, gw: 1 }),
  _go: () => {},
  _render: () => {},
  _nw: () => ({ step: 1, host: "", model: "" }),
  _clr: () => {},
  _pc: () => {},
};
const WS = {
  SETTINGS_SET: "unihome/settings_set",
  CENTRAL_SSH_SAVE: "unihome/central_ssh_save",
  CENTRAL_HOST_SAVE: "unihome/central_host_save",
  CENTRAL_HOST_CLEAR: "unihome/central_host_clear",
};
const csshArgs = (c) => ({ host: c.host, port: c.port, lan_port: Number(c.lan_port || 18889) });
const eq = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const clone = (x) => structuredClone(x);

await R.handleRootAction({ a: "chost_save", ds: {}, panel: mockPanel, WS, eq, clone, csshArgs });
assert.deepEqual(mockPanel._s.chost, { host: "", port: 18883 });
await R.handleRootAction({ a: "chost_clear", ds: { host: "10.0.0.5" }, panel: mockPanel, WS, eq, clone, csshArgs });
await R.handleRootAction({ a: "cssh_save", ds: {}, panel: mockPanel, WS, eq, clone, csshArgs });
await R.handleRootAction({ a: "zh_save", ds: {}, panel: mockPanel, WS, eq, clone, csshArgs });
await R.handleRootAction({ a: "set_toggle", ds: { key: "zhonghong_enabled" }, panel: mockPanel, WS, eq, clone, csshArgs });
assert.equal(wsCalls[0][0], WS.CENTRAL_HOST_SAVE);
assert.equal(wsCalls[1][0], WS.CENTRAL_HOST_CLEAR);
assert.equal(wsCalls[2][0], WS.CENTRAL_SSH_SAVE);
assert.equal(wsCalls[3][0], WS.SETTINGS_SET);
assert.equal(wsCalls[4][1].options.zhonghong_enabled, false);

// Daikin Air Quality Monitor dedicated visual panel + MDI icon validity + TVOC multi-unit normalization
const Eco = await import(pathToFileURL(`${feDir}/ecosystems-view.js`));
const Ai = await import(pathToFileURL(`${feDir}/ai-view.js`));
const { MDI } = await import(pathToFileURL(`${feDir}/mdi-icons.js`));
const usedIcons = new Set();
const trackIcon = (n, sz = 18) => { usedIcons.add(n); return icon(n, sz); };

const aqDev = {
  did: "esphome:EC:62:60:FF:E2:40",
  name: "大金空气检测仪",
  room: "客厅",
  model: "DAIKIN.BRY88AB151K",
  protocol: "esphome",
  category: "air_monitor",
  online: true,
  path: "esphome",
  entities: [
    { key: "co2", entity_id: "sensor.dk_co2", platform: "sensor", name: "CO2", device_class: "carbon_dioxide", unit: "ppm", primary: true },
    { key: "pm25", entity_id: "sensor.dk_pm25", platform: "sensor", name: "PM2.5", device_class: "pm25", unit: "µg/m³" },
    { key: "tvoc", entity_id: "sensor.dk_tvoc", platform: "sensor", name: "TVOC", unit: "µg/m³" },
    { key: "temp", entity_id: "sensor.dk_temp", platform: "sensor", name: "Temperature 温度", unit: "°C" },
    { key: "hum", entity_id: "sensor.dk_hum", platform: "sensor", name: "Humidity 湿度", unit: "%" },
    { key: "pm_model", entity_id: "sensor.dk_model", platform: "sensor", name: "PM Model", cur_val: "PM2005" },
    { key: "led", entity_id: "switch.dk_led", platform: "switch", name: "LED 指示灯" },
    { key: "sample", entity_id: "button.dk_sample", platform: "button", name: "Sample PM Now 立即采样" },
    { key: "co2_thr", entity_id: "number.dk_co2_thr", platform: "number", name: "CO2 Threshold 告警阈值", entity_category: "config", unit: "ppm", vrange: [400, 5000, 100] },
  ],
};
const aqPanel = {
  _devs: [aqDev],
  _s: { rooms: ["客厅"] },
  _favs: new Set(),
  _entState: (e) => {
    const map = {
      "sensor.dk_co2": { state: "1250", attributes: { unit_of_measurement: "ppm" } },
      "sensor.dk_pm25": { state: "12", attributes: { unit_of_measurement: "µg/m³" } },
      "sensor.dk_tvoc": { state: "700", attributes: { unit_of_measurement: "µg/m³" } }, // ~304 ppb -> high, not >600 poor!
      "sensor.dk_temp": { state: "23.5", attributes: { unit_of_measurement: "°C" } },
      "sensor.dk_hum": { state: "48", attributes: { unit_of_measurement: "%" } },
      "sensor.dk_model": { state: "PM2005", attributes: {} },
      "switch.dk_led": { state: "on", attributes: {} },
      "number.dk_co2_thr": { state: "1000", attributes: { unit_of_measurement: "ppm" } },
    };
    return map[e.entity_id] || { state: "unknown", attributes: {} };
  },
};
assert.equal(D.isAirQualityMonitor(aqDev, aqDev.entities), true);
const aqDlg = D.renderDeviceDialog({ dev: aqDev, panel: aqPanel, esc, icon: trackIcon, lang: "zh", draft: {}, busy: new Set() });
assert.ok(aqDlg.includes("aq-stage") && aqDlg.includes("aq-grid") && aqDlg.includes("aq-bar"));
assert.ok(aqDlg.includes("阈值 1000 ppm"));
assert.ok(aqDlg.includes("建议开窗通风"));
assert.ok(aqDlg.includes("700") && aqDlg.includes("µg/m³"));
// All icons rendered in aqDlg must exist in MDI
for (const ic of usedIcons) assert.ok(ic in MDI, `Missing MDI icon: ${ic}`);

// Unified ESPHome tab renders scan/add node UI and BLE Mesh proxy pool with green 0x2A ADV-TX
const ecoHtml = Eco.renderEcosystems({
  ecoTab: "esphome",
  lang: "zh",
  icon: trackIcon,
  esc,
  data: {
    counts: { esphome: 1, esphome_connected: 1 },
    esphome: {
      enabled: true, persistent: true, yaml_dir: "/esphome", idle_ttl_s: 120,
      nodes: [{ node_id: "daikin-bry88ab151k", name: "daikin-bry88ab151k", friendly_name: "大金空气检测仪", host: "10.0.0.88", port: 6053, connected: true, bluetooth_proxy_feature_flags: 7, ble_proxy_capable: true, supports_mesh_service: true, ble_slots_free: 2, mesh_role: "primary", removable: true }],
    },
    mesh_pool: {
      connected: true, proxy_count: 1, active_proxy: "daikin-bry88ab151k",
      proxies: [{ proxy_id: "daikin-bry88ab151k", node_id: "daikin-bry88ab151k", name: "大金空气检测仪", host: "10.0.0.88", port: 6053, connected: true, supports_adv_tx: true, connections_free: 2, role: "primary" }],
    },
  },
});
assert.ok(ecoHtml.includes("esp_scan_nodes") && ecoHtml.includes("esp_add_node") && ecoHtml.includes("esp_remove_node"));
assert.ok(ecoHtml.includes("mp_card_title") === false && ecoHtml.includes("0x2A ADV-TX") && ecoHtml.includes('<span class="pill ok">0x2A ADV-TX</span>'));

// AI view XiaoAI no-session guidance banner
const aiHtml = Ai.render({
  lang: "zh",
  icon: trackIcon,
  esc,
  busy: new Set(),
  draft: {},
  data: { st: { enabled: true, devices: [] }, xa: { session_ok: false, settings: { enabled: false, triggers: ["管家"] } }, xaSpeakers: [], xaErr: "xiaoai_no_session" },
});
assert.ok(aiHtml.includes("passToken") && aiHtml.includes("扫码"));
for (const ic of usedIcons) assert.ok(ic in MDI, `Missing MDI icon: ${ic}`);
console.log("issue104_ok");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_issue104_device_prefs_and_root_actions():
    res = subprocess.run(
        ["node", "--import", str(SHIM), "-e", JS_TEST, str(FE)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "issue104_ok" in res.stdout
