"""Tests for Lane 5 (r15-frontend) panel, WebSocket, and UX fixes."""
from __future__ import annotations

import gzip
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from tests.ha.conftest import harness, hass, spec_loader, ws  # noqa: E402,F401


async def test_ws_sgcc_save_preserves_daily_budget_when_omitted(harness, ws) -> None:
    entry = await harness.setup()
    _, _, r1 = await ws("unihome/sgcc_save", enabled=True, account="acct1", daily_budget=4, fresh_hours=12)
    assert r1["ok"] is True
    assert entry.options["sgcc"]["daily_budget"] == 4
    assert entry.options["sgcc"]["fresh_hours"] == 12

    # Omitting daily_budget must preserve stored 4 rather than resetting to 2.
    _, _, r2 = await ws("unihome/sgcc_save", enabled=True, keep_password=True, fresh_hours=6)
    assert r2["ok"] is True
    assert entry.options["sgcc"]["daily_budget"] == 4
    assert entry.options["sgcc"]["fresh_hours"] == 6

    # Explicit daily_budget still updates it cleanly.
    _, _, r3 = await ws("unihome/sgcc_save", enabled=True, daily_budget=3, fresh_hours=8)
    assert r3["ok"] is True
    assert entry.options["sgcc"]["daily_budget"] == 3


async def test_ws_central_host_save_auto_probes_8883_18883(harness, ws) -> None:
    harness.probe_open = {("10.0.0.55", 8883), ("10.0.0.66", 18883)}
    entry = await harness.setup()

    # Requesting 18883 falls back to 8883 when only 8883 is reachable.
    _, _, r1 = await ws("unihome/central_host_save", host="10.0.0.55", port=18883, name="Box")
    assert r1["ok"] is True
    assert r1["probed_port"] == 8883
    assert entry.options["central_hosts"][-1] == {"host": "10.0.0.55", "port": 8883, "name": "Box", "manual": True}
    assert ("10.0.0.55", 18883) in harness.probes and ("10.0.0.55", 8883) in harness.probes

    # Requesting 8883 falls back to 18883 when only 18883 is reachable.
    _, _, r2 = await ws("unihome/central_host_save", host="10.0.0.66", port=8883, name="Router")
    assert r2["ok"] is True
    assert r2["probed_port"] == 18883
    assert any(h["host"] == "10.0.0.66" and h["port"] == 18883 for h in entry.options["central_hosts"])

    # When neither port is reachable, keep the requested port.
    _, _, r3 = await ws("unihome/central_host_save", host="10.0.0.77", port=18883, name="Offline")
    assert r3["ok"] is True
    assert r3["probed_port"] == 18883
    assert any(h["host"] == "10.0.0.77" and h["port"] == 18883 for h in entry.options["central_hosts"])


def test_xiaoai_commands_wired_in_lockstep() -> None:
    from custom_components.unihome.ws import COMMANDS
    from custom_components.unihome.ws.xiaoai import XIAOAI_COMMANDS
    from tests.panel.test_panel import WS_COMMANDS

    expected = {c._ws_command for c in XIAOAI_COMMANDS}
    assert expected == {
        "unihome/xiaoai_status",
        "unihome/xiaoai_speakers",
        "unihome/xiaoai_settings_set",
        "unihome/xiaoai_speaker_set",
    }
    assert expected <= {c._ws_command for c in COMMANDS}
    assert expected <= WS_COMMANDS

    panel_js = (FE / "unihome-panel.js").read_text(encoding="utf-8")
    ws_block = re.search(r"const WS = \{(.*?)\};", panel_js, re.S).group(1)
    assert expected <= set(re.findall(r'"(unihome/[a-z_]+)"', ws_block))

    demo_html = (FE / "demo.html").read_text(encoding="utf-8")
    for cmd in expected:
        assert f'"{cmd}"' in demo_html


def test_activate_cloud_after_login_prefers_account_region() -> None:
    from custom_components.unihome.ws.common import _activate_cloud_after_login

    updates: list[dict] = []

    class _Entries:
        @staticmethod
        def async_update_entry(entry, **kw):
            updates.append(kw)
            if "data" in kw:
                entry.data = kw["data"]
            if "options" in kw:
                entry.options = kw["options"]

    hass = SimpleNamespace(
        config_entries=_Entries(),
        async_create_task=lambda coro: coro.close() if hasattr(coro, "close") else None,
    )
    entry = SimpleNamespace(entry_id="e1", data={"mode": "local"}, options={})
    rt = SimpleNamespace(
        entry=entry,
        account=SimpleNamespace(data={"region": "de"}),
        pending_region="sg",
        applied_options={},
        reload_scheduled=False,
        panel_push=lambda *_a, **_k: None,
        cloud_payload=lambda: {"logged_in": True},
    )
    _activate_cloud_after_login(hass, rt)
    assert updates[-1]["options"]["cloud_region"] == "de"

    rt.account = SimpleNamespace(data={})
    entry.options = {}
    _activate_cloud_after_login(hass, rt)
    assert updates[-1]["options"]["cloud_region"] == "sg"


def test_bundle_raw_and_gzip_within_targets() -> None:
    raw = sum((FE / n).stat().st_size for n in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    gz = sum(len(gzip.compress((FE / n).read_bytes(), 9)) for n in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    assert raw < 160_000, f"raw={raw}"
    assert gz < 52_900, f"gz={gz}"


def test_frontend_ui_ime_coercion_and_dom_behaviors() -> None:
    script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const feDir = process.argv[1];

class FakeEl {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.classList = { add() {}, remove() {} };
    this.style = {};
    this.value = "";
    this.checked = false;
    this.open = false;
    this.hidden = false;
    this.textContent = "";
    this._innerHTML = "";
    this.selectionStart = 0;
    this.selectionEnd = 0;
    this.focused = false;
    this._root = null;
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k]; }
  replaceChildren(...nodes) { this.children = nodes; for (const n of nodes) n._parent = this; }
  set innerHTML(v) { this._innerHTML = String(v); }
  get innerHTML() { return this._innerHTML; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  contains(other) { return other === this || this.children.includes(other); }
  focus() { if (this._root) this._root.activeElement = this; this.focused = true; }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

const listeners = {};
globalThis.document = {
  createElement(tag) { return new FakeEl(tag); },
};
globalThis.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = {
      activeElement: null,
      _children: [],
      addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
      replaceChildren(...nodes) { this._children = nodes; for (const n of nodes) n._root = this; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    };
    return this.shadowRoot;
  }
  dispatchEvent() {}
};

const { UniHomePanel } = await import(pathToFileURL(`${feDir}/unihome-panel.js`).href);
const rootMod = await import(pathToFileURL(`${feDir}/root-view.js`).href);
const devMod = await import(pathToFileURL(`${feDir}/device-view.js`).href);
const energyMod = await import(pathToFileURL(`${feDir}/energy-view.js`).href);
const ecoMod = await import(pathToFileURL(`${feDir}/ecosystems-view.js`).href);

const wsCalls = [];
const panel = new UniHomePanel();
panel._hass = {
  locale: { language: "zh-Hans" },
  states: {},
  connection: {
    sendMessagePromise: async (msg) => {
      wsCalls.push(msg);
      if (msg.type === "unihome/settings_set") return { options: { ...panel._s.settings, ...msg.options } };
      if (msg.type === "unihome/settings_get") return { options: panel._s.settings, schema: panel._s.schema };
      if (msg.type === "unihome/status") return panel._s.status;
      return {};
    },
  },
};
panel._s.settings = { xiaomihub_enabled: "off", central_enabled: "off", zhonghong_enabled: true, xiaomihub_host: "10.0.0.2" };
panel._s.schema = [
  { key: "xiaomihub_enabled", type: "select", default: "auto" },
  { key: "central_enabled", type: "select", default: "auto" },
  { key: "zhonghong_enabled", type: "bool", default: true },
  { key: "poll_interval", type: "int", default: 30 },
  { key: "gain", type: "float", default: 1.5 },
];
panel._s.status = {
  cloud: { logged_in: true, methods: ["qr", "oauth"], region: "cn" },
  hubs: {
    xiaomihub: { found: false, host: "" },
    central: [{ name: "Hub", host: "10.0.0.5", state: "waiting_certs", channel: "mtls" }],
    central_hosts: [{ host: "10.0.0.5", port: 18883 }],
    zhonghong: { enabled: true, host: "10.0.0.9" },
  },
};

// 1. Hubs tri-state toggles + xiaomihub "idle" fallback + waiting_certs OAuth hint + chost helper
const hubsHtml = panel._p_hubs();
assert.ok(hubsHtml.includes('data-key="xiaomihub_enabled"') && hubsHtml.includes('aria-pressed="false"'));
assert.ok(!hubsHtml.includes("searching"), "xiaomihub fallback should be idle, not searching");
assert.ok(hubsHtml.includes('data-a="nav" data-p="cloud"') && hubsHtml.includes("OAuth"));
assert.ok(hubsHtml.includes('data-enter="chost_save"') && hubsHtml.includes("8883") && hubsHtml.includes("18883"));

const lastSet = () => wsCalls.filter((c) => c.type === "unihome/settings_set").at(-1);
await panel._act("set_toggle", { dataset: { key: "xiaomihub_enabled" } });
assert.equal(lastSet().options.xiaomihub_enabled, "auto");
await panel._act("set_toggle", { dataset: { key: "xiaomihub_enabled" } });
assert.equal(lastSet().options.xiaomihub_enabled, "off");
await panel._act("set_toggle", { dataset: { key: "zhonghong_enabled" } });
assert.equal(lastSet().options.zhonghong_enabled, false);

// 2. _stateLabel localization & escaping
assert.ok(panel._stateLabel("waiting_certs").includes("等待证书"));
assert.ok(panel._stateLabel("no_hub").includes("未发现中枢"));
assert.ok(panel._stateLabel("cert_rejected").includes("证书被拒绝"));
assert.equal(panel._stateLabel('<img src=x>'), "&lt;img src=x&gt;");

// 3. IME compositionend listener + isComposing guard + float/int input non-coercion + f.default fallback
assert.ok((listeners.compositionend || []).length >= 1);
panel._s.q = "init";
panel._onInput({ target: { dataset: { bind: "q" }, value: "pin" }, isComposing: true });
assert.equal(panel._s.q, "init");

let renders = 0;
panel._render = () => { renders++; };
panel._onInput({ target: { type: "number", dataset: { bind: "set.gain" }, value: "1." }, isComposing: false });
assert.equal(renders, 0);
assert.equal(panel._s.draft.gain, undefined);
panel._onChange({ target: { type: "number", dataset: { bind: "set.gain" }, value: "" } });
assert.equal(panel._s.draft.gain, 1.5);
panel._onChange({ target: { type: "number", dataset: { bind: "set.poll_interval" }, value: "" } });
assert.equal(panel._s.draft.poll_interval, 30);

// Digit sanitization for cssh.port, cssh.lan_port, chost.port
const portEl = { type: "text", dataset: { bind: "cssh.lan_port" }, value: "18a88b9" };
panel._onInput({ target: portEl, isComposing: false });
assert.equal(portEl.value, "18889");
assert.equal(panel._s.cssh.lan_port, "18889");
const cportEl = { type: "text", dataset: { bind: "chost.port" }, value: "8x8y8z3" };
panel._onInput({ target: cportEl, isComposing: false });
assert.equal(cportEl.value, "8883");

// 4. Persistent .toast sibling + dev_ctl rejection toast
panel._paint();
assert.ok(panel._toastEl && panel._toastEl !== panel._mount);
const prevMountHtml = panel._mount.innerHTML;
panel._toast("hello");
assert.equal(panel._toastEl.textContent, "hello");
assert.equal(panel._toastEl.hidden, false);
assert.equal(panel._mount.innerHTML, prevMountHtml);

panel._mods = {
  root: rootMod,
  device: {
    handleChange: async () => { throw new Error("boom-ctl"); },
    renderDeviceDialog: () => '<input data-bind="dev.name" value="abc">',
  },
};
await panel._onChange({ target: { dataset: { ch: "dev_ctl" } } });
assert.ok(panel._toastEl.textContent.includes("boom-ctl"));

// 5. _paintDlg focus & selection preservation + disconnectedCallback cleanup
const focusInput = new FakeEl("input");
focusInput.dataset.bind = "dev.name";
focusInput._root = panel.shadowRoot;
focusInput.selectionStart = 1;
focusInput.selectionEnd = 2;
panel.shadowRoot.activeElement = focusInput;

const restoredInput = new FakeEl("input");
restoredInput.dataset.bind = "dev.name";
restoredInput._root = panel.shadowRoot;

panel._s.devices = [{ did: "d1", name: "Lamp", room: "Study", entities: [] }];
panel._s.devDid = "d1";
panel._dlg.querySelectorAll = (sel) => sel === "[data-bind]" ? [restoredInput] : [];
panel._dlg.contains = (el) => el === focusInput;
panel._paintDlg();
assert.equal(restoredInput.focused, true);
assert.equal(restoredInput.selectionStart, 1);
assert.equal(restoredInput.selectionEnd, 2);

panel.disconnectedCallback();
assert.equal(panel._s.devDid, "");
assert.equal(panel._dlg.open, false);

// 6. Single-device push updates rooms
panel._onPush({ event: "device", data: { did: "d2", name: "Fan", room: "Bedroom", entities: [] } });
assert.deepEqual(panel._s.rooms, ["Bedroom", "Study"]);

// 7. _p_import home scoping, preserved ticked items, [home] label + _p_cloud shortcut
panel._s.flt = {
  saved: {},
  draft: {
    homes: ["HomeA"],
    logic: "or",
    rooms: { mode: "exclude", items: ["OldRoom"] },
    models: { mode: "exclude", items: [] },
    connection: { mode: "exclude", items: [] },
    devices: { mode: "exclude", items: ["d_old"] },
  },
  choices: {
    homes: [{ value: "HomeA", count: 1 }, { value: "HomeB", count: 1 }],
    devices: [
      { did: "d_a", name: "LightA", room: "Living", model: "m.a", connection: "local", home: "HomeA" },
      { did: "d_b", name: "LightB", room: "Kitchen", model: "m.b", connection: "cloud", home: "HomeB" },
      { did: "d_old", name: "LightOld", room: "Attic", model: "m.old", connection: "cloud", home: "HomeB" },
    ],
  },
  preview: {},
};
const impHtml = panel._p_import();
assert.ok(impHtml.includes("LightA · Living [HomeA]"));
assert.ok(!impHtml.includes("LightB"));
assert.ok(impHtml.includes("LightOld · Attic [HomeB]"));
assert.ok(impHtml.includes("OldRoom (0)"));
assert.ok(!impHtml.includes("Kitchen ("));
const cloudHtml = panel._p_cloud();
assert.ok(cloudHtml.includes('data-a="nav" data-p="import"'));

// 8. device-view escaping, energy-view/ecosystems-view/panel parseInt fallbacks
const escFn = (s) => String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
const baseOpts = {
  icon: () => "", sparkline: () => "", localityOf: () => "local", deviceType: () => "light", deviceIcon: () => "lightbulb",
  KIND_ICONS: {}, lang: "zh-Hans", tab: "", draft: {}, busy: new Set(), esc: escFn,
};
const devHtml = devMod.renderDeviceDialog({
  ...baseOpts,
  dev: { did: "d1", name: "Lamp", model: "x", online: true, path: "cloud", entities: [{ entity_id: "light.1", platform: "light", key: "light" }] },
  panel: { _entState: () => ({ state: "on", attributes: { supported_color_modes: ["rgb"], color_mode: "rgb", rgb_color: ["255\" onload=\"x", 0, 12] } }), _pathLabel: (x) => x },
});
assert.ok(!devHtml.includes('onload="x'));
assert.ok(devHtml.includes('value="#00000c"'));
const devHtmlClamp = devMod.renderDeviceDialog({
  ...baseOpts,
  dev: { did: "d1", name: "Lamp", model: "x", online: true, path: "cloud", entities: [{ entity_id: "light.1", platform: "light", key: "light" }] },
  panel: { _entState: () => ({ state: "on", attributes: { supported_color_modes: ["rgb"], color_mode: "rgb", rgb_color: [300, -5, 12] } }), _pathLabel: (x) => x },
});
assert.ok(devHtmlClamp.includes('rgb(255,0,12)') && devHtmlClamp.includes('value="#ff000c"'));

const coverHtml = devMod.renderDeviceDialog({
  ...baseOpts,
  dev: { did: "d2", name: "Blind", model: "x", online: true, path: "cloud", entities: [{ entity_id: "cover.1", platform: "cover", key: "cover" }] },
  panel: { _entState: () => ({ state: "open", attributes: { current_tilt_position: "150" } }), _pathLabel: (x) => x },
});
assert.ok(coverHtml.includes('data-mode="cover_tilt"') && coverHtml.includes('value="100"'));

const vacHtml = devMod.renderDeviceDialog({
  ...baseOpts,
  dev: { did: "d3", name: "Vac", model: "x", online: true, path: "cloud", entities: [{ entity_id: "vacuum.1", platform: "vacuum", key: "vacuum" }] },
  panel: { _entState: () => ({ state: "docked", attributes: { battery_level: "<bad>" } }), _pathLabel: (x) => x },
});
assert.ok(!vacHtml.includes("<bad>"));
assert.ok(vacHtml.includes("&lt;bad&gt;"));

await energyMod.handleAction({
  fn: "save",
  panel: { _ws: async (_t, p) => { wsCalls.push(p); return {}; }, _toast() {}, _render() {}, _loadPage() {}, t: { saved: "ok" }, _s: { energy: { fresh_hours: 10 }, lazyDraft: { energy: { fresh_hours: "0" } } } },
  WS: { SGCC_SAVE: "sgcc_save" },
});
assert.equal(wsCalls.at(-1).fresh_hours, 8);

await ecoMod.handleAction({
  fn: "proto_save",
  ds: { proto: "lan_iot" },
  panel: { _ws: async (_t, p) => { wsCalls.push(p); return { protocols: {} }; }, _toast() {}, _render() {}, _loadPage() {}, _busy: new Set(), t: { saved: "ok" }, _s: { eco: { protocols: { lan_iot: {} } }, lazyDraft: { ecosystems: { lan_mqtt_port: "abc" } } } },
  WS: { ECOSYSTEM_ACTION: "eco" },
});
assert.equal(wsCalls.at(-1).config.mqtt_port, 1883);

await ecoMod.handleAction({
  fn: "haier_save",
  ds: {},
  panel: { _ws: async (_t, p) => { wsCalls.push(p); return {}; }, _toast() {}, _render() {}, _loadPage() {}, _busy: new Set(), t: { saved: "ok" }, _s: { eco: { haier_lan: [] }, lazyDraft: { ecosystems: { h_host: "10.0.0.10", h_port: "" } } } },
  WS: { HAIER_SAVE: "haier_save" },
});
assert.equal(wsCalls.at(-1).port, 56800);

panel._s.espDraft = { idle_ttl_s: "0" };
await panel._act("esp_save", { dataset: {} });
assert.equal(wsCalls.at(-1).idle_ttl_s, 120);

panel._s.zhDraft = { port: "bad", gateway_addr: "0" };
const zh = panel._zhCfg();
assert.equal(zh.port, 0);
assert.equal(zh.gw, 0);
"""
    subprocess.run(
        ["node", "--import", str(ROOT / "tests" / "panel" / "dom_shim.mjs"), "--input-type=module", "-e", script, str(FE)],
        check=True,
        text=True,
    )
