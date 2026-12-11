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
const idxXuan = dtHtml.indexOf("<h2>玄关");
const idxCi = dtHtml.indexOf("<h2>次卧");
const idxKe = dtHtml.indexOf("<h2>客厅");
assert.ok(idxXuan > 0 && idxCi > idxXuan && idxKe > idxCi, "room sections follow custom ro order");

// 5. renderDevicePrefsDialog (zh & en) + device-view actions/changes + dialog close
const dlgZh = D.renderDevicePrefsDialog({ panel, icon, lang: "zh" });
assert.ok(dlgZh.includes("设备页显示配置"));
assert.ok(dlgZh.includes("全部家庭") && dlgZh.includes("HomeA") && dlgZh.includes("HomeB"));
assert.ok(dlgZh.includes("隐藏灯组内单灯") && dlgZh.includes("只显示灯组"));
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
