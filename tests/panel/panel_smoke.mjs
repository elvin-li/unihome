// Node smoke test for the panel: pure helpers + every page renders with fake data.
// Run: node --import ./dom_shim.mjs panel_smoke.mjs <frontend dir>
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";

const dir = process.argv[2];
const P = await import(pathToFileURL(`${dir}/unihome-panel.js`));
const { MDI } = await import(pathToFileURL(`${dir}/mdi-icons.js`));
const { STR, pickLang, strings, LANGS, langLoaded, loadLang, loadAllLangs } = await import(pathToFileURL(`${dir}/i18n.js`));

// perf4: only zh (default) and en (fallback) ship inside i18n.js; every other language is its own file
assert.deepEqual(Object.keys(STR).sort(), ["en", "zh"]);
assert.equal(langLoaded("de"), false);
assert.deepEqual(strings("de"), strings("xx"), "an unloaded language reads as English until it is here");
assert.equal(await loadLang("xx"), null, "unknown code");
const [de1, de2] = await Promise.all([loadLang("de"), loadLang("de")]);
assert.equal(de1, de2, "concurrent loads share one request");
assert.equal(langLoaded("de"), true);
assert.equal(STR.de, de1);
assert.notEqual(strings("de").subtitle, STR.en.subtitle);
delete STR.de; // put it back as it was for the panel-level check below
// the panel waits for its language before the first paint, then paints in it (never a flash of English)
{
  const langs = { ja: "ja", ru: "ru" };
  const raf = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = (f) => { f(); return 1; };
  const lp = new P.UniHomePanel();
  lp._hass = { language: langs.ja, connection: { sendMessagePromise: async () => ({}), subscribeMessage: async () => () => {} } };
  lp._paint();
  assert.equal(lp.shadowRoot.innerHTML, undefined, "nothing is painted before the language file is here");
  await new Promise((r) => setTimeout(r, 200));
  assert.equal(langLoaded("ja"), true);
  assert.ok(lp.shadowRoot.innerHTML.includes(STR.ja.subtitle), "painted in the chosen language once loaded");
  // a language that cannot be fetched falls back to English instead of staying blank
  const bad = new P.UniHomePanel();
  bad._hass = { language: langs.ru, connection: lp._hass.connection };
  bad._langFailed = "ru";
  bad._paint();
  assert.ok(bad.shadowRoot.innerHTML.includes(STR.en.subtitle));
  globalThis.requestAnimationFrame = raf;
}
await loadAllLangs();

// i18n parity
assert.deepEqual(Object.keys(STR.zh).sort(), Object.keys(STR.en).sort(), "zh/en keys differ");
assert.equal(pickLang("auto", "zh-Hans"), "zh");
assert.equal(pickLang("auto", ""), "zh");
assert.equal(pickLang("auto", "en-GB"), "en");
assert.equal(pickLang("auto", "de"), "de");
assert.equal(pickLang("auto", "de-AT"), "de");
assert.equal(pickLang("auto", "pt-BR"), "pt-BR");
assert.equal(pickLang("auto", "pt_br"), "pt-BR");
assert.equal(pickLang("auto", "pt-PT"), "pt");
assert.equal(pickLang("auto", "zh-TW"), "zh-Hant");
assert.equal(pickLang("auto", "zh-Hant"), "zh-Hant");
assert.equal(pickLang("auto", "zh-CN"), "zh");
assert.equal(pickLang("auto", "sv"), "en");
assert.equal(pickLang("ja", "en"), "ja");
assert.equal(pickLang("nonsense", "fr"), "fr");
assert.equal(pickLang("toString", "en"), "en");
assert.deepEqual(LANGS.map((x) => x[0]).sort(), Object.keys(STR).sort(), "picker lists every language");
for (const l of Object.keys(STR)) assert.deepEqual(Object.keys(STR[l]).sort(), Object.keys(STR.en).sort(), `${l} keys differ from en`);
// a missing key falls back to English
const saved = STR.de.refresh; delete STR.de.refresh;
assert.equal(strings("de").refresh, STR.en.refresh);
assert.equal(strings("xx").refresh, STR.en.refresh);
STR.de.refresh = saved;
assert.equal(pickLang("zh", "en"), "zh");

// every icon referenced exists
const src = readFileSync(`${dir}/unihome-panel.js`, "utf8");
const devSrc = readFileSync(`${dir}/device-view.js`, "utf8");
const rootSrc = readFileSync(`${dir}/root-view.js`, "utf8");
const used = new Set([...`${src}\n${devSrc}\n${rootSrc}`.matchAll(/icon\(\s*"([a-z0-9-]+)"/g)].map((m) => m[1]));
for (const m of src.matchAll(/\["[a-z]+", "([a-z0-9-]+)"\]/g)) used.add(m[1]);
for (const m of devSrc.matchAll(/^\s*\["(?:control|settings|sensors|link|start|pause|stop|locate|return_to_base)", "([a-z0-9-]+)",/gm)) used.add(m[1]);
for (const map of [P.TYPE_ICONS, P.CLASS_ICONS, P.KIND_ICONS]) for (const v of Object.values(map)) used.add(v);
for (const n of used) assert.ok(MDI[n], `missing mdi icon ${n}`);
// every t.key used exists
for (const m of `${src}\n${rootSrc}`.matchAll(/\bt\.([a-z_0-9]+)/g)) assert.ok(m[1] in STR.zh, `missing string ${m[1]}`);

// helpers
assert.equal(P.deviceType({ model: "lumi.gateway.mgl03", entities: [] }), "gateway");
assert.equal(P.deviceType({ model: "cuco.plug.v3", entities: [{ platform: "switch", primary: true }] }), "plug");
assert.equal(P.deviceType({ model: "x.y.z", entities: [{ platform: "cover", primary: true }] }), "cover");
assert.equal(P.deviceIcon({ model: "a.sensor_ht.b", entities: [{ platform: "sensor", device_class: "humidity", primary: true }] }), "water-percent");
assert.match(P.sparkline([1, 2, 3]), /polyline/);
assert.doesNotMatch(P.sparkline([1]), /polyline/);
assert.match(P.icon("nope"), /<path d="M/);

// render every page with a fake hass
const sent = [];
const sentMsgs = [];
const devices = [
  { did: "1", name: "<b>x</b>", model: "yeelink.light.a", room: "R", protocol: "wifi", online: true, path: "xiaomihub", kind: "xiaomihub", p50_ms: 5, paths: [{ name: "xiaomihub", kind: "xiaomihub", p50_ms: 5 }], fallbacks: ["cloud_http"],
    entities: [{ key: "light_2", platform: "light", name: "L", primary: true, entity_id: "light.a" }, { key: "sensor_3", platform: "sensor", name: "T", entity_id: "sensor.t", unit: "°C" }] },
  { did: "2", name: "BLE", model: "a.sensor_ht.b", protocol: "ble", online: false, mac: "AA:BB:CC:DD:EE:FF", bindkey: "missing", entities: [] },
];
const hass = {
  language: "en", states: { "light.a": { state: "on", attributes: { brightness: 128 } } },
  connection: { sendMessagePromise: async (m) => { sent.push(m.type); sentMsgs.push(m); return {}; }, subscribeMessage: async () => () => {} },
  callService: async () => {},
};
const el = new P.UniHomePanel();
el._hass = hass;
Object.assign(el._s, {
  status: { counts: {}, transports: [{ name: "xiaomihub", kind: "xiaomihub", state: "connected", rtt_ms: 5 }], cloud: { logged_in: false, methods: ["qr", "oauth"] },
    hubs: { xiaomihub: { found: true, host: "10.0.0.5", state: "connected" }, central: [], gateways: [] } },
  hist: { xiaomihub: [4, 5, 6] }, settings: { a: true }, schema: [{ key: "a", type: "bool", default: true, section: "s" }, { key: "b", type: "select", default: "x", options: ["x", "y"] }],
  logs: [{ ts: 1, level: "INFO", logger: "u", msg: "<i>hi</i>" }],
});
el._setDevices({ devices, rooms: ["R"] });
const F0 = { homes: ["H"], rooms: { mode: "include", items: ["R"] }, connection: { mode: "exclude", items: [] }, models: { mode: "exclude", items: [] }, devices: { mode: "exclude", items: ["2"] }, logic: "or" };
el._s.flt = { saved: F0, draft: JSON.parse(JSON.stringify(F0)), preview: { total: 2, included: 1 },
  choices: { homes: [{ value: "H", count: 2 }], rooms: [{ value: "R", count: 1 }], connection: [{ value: "wifi", count: 1 }, { value: "ble", count: 1 }], models: [{ value: "<b>x</b>", count: 1 }], devices: [{ did: "1", name: "<b>x</b>", room: "R" }] } };
const Root = await import(pathToFileURL(`${dir}/root-view.js`));
el._mods = { ...el._mods, root: Root };
for (const page of ["devices", "paths", "import", "hubs", "root", "cloud", "keys", "logs", "settings"]) {
  for (const lang of Object.keys(STR)) {
    el._s.langPref = lang;
    const html = el[`_p_${page}`]();
    assert.ok(html.length > 100, page);
    assert.doesNotMatch(html, /undefined|NaN|\[object /, `${page}/${lang} leaks undefined/NaN`);
    assert.doesNotMatch(html, /<b>x<\/b>|<i>hi<\/i>/, `${page} does not escape`);
  }
}
el._s.langPref = "en";
el._s.expanded.add("1");
assert.match(el._p_paths(), /data-ch="pathset"/);
// simple view: rooms -> cards, live controls only, one badge, no path picker
const simple = el._p_devices();
assert.doesNotMatch(simple, /data-ch="pathset"|data-a="expand"|data-a="spec_refresh"/);
assert.match(simple, /<section class="room"><h2>R</);
assert.match(simple, /class="badge local" title="xiaomihub/);
assert.match(simple, /class="badge none"/);
el._s.devices[0].badge = { locality: "cloud", code: "local_down", why: "<script>x</script> lan timed out", order: ["cloud_http", "xiaomihub"] };
const withWhy = el._p_devices();
assert.match(withWhy, /class="badge cloud" title="xiaomihub: &lt;script&gt;x&lt;\/script&gt; lan timed out\nOrder tried: cloud_http → xiaomihub"/);
el._s.langPref = "zh";
assert.match(el._p_devices(), />云端</);
el._s.devices[0].badge = { locality: "local", code: "pinned", order: [] };
assert.match(el._p_devices(), /title="已手动固定到 本地中枢服务\n尝试顺序: 本地中枢服务 → 米家云端轮询"/);
el._s.langPref = "en";
// routes: new and legacy paths
assert.equal(P.viewFromPath("/devices"), "devices");
assert.equal(P.viewFromPath("/ecosystems"), "ecosystems");
assert.equal(P.viewFromPath("/energy"), "energy");
assert.equal(P.viewFromPath("/advanced/customizes"), "customizes");
assert.equal(P.viewFromPath("/advanced/logs"), "logs");
assert.equal(P.viewFromPath("/advanced"), "paths");
assert.equal(P.viewFromPath("/hubs"), "hubs");
assert.equal(P.viewFromPath("/overview"), "paths");
assert.equal(P.viewFromPath("/nope"), "");
assert.equal(P.localityOf({ path: "cloud_http", kind: "cloud_http" }), "cloud");
assert.equal(P.localityOf({ path: "home_connect", local: false }), "cloud");
assert.equal(P.localityOf({ path: "miio_lan", kind: "miio_lan" }), "local");
assert.equal(P.localityOf({}), "none");
const VuSmoke = await import(pathToFileURL(`${dir}/view-utils.js`));
assert.equal(VuSmoke.fmtMs(0.04), "<0.1");
assert.equal(VuSmoke.fmtMs(null), "–");
// wizard: execute stays disabled until the exact confirm word
el._s.wiz = { step: 3, host: "h", model: "", det: null, plan: { confirm_token: "I-UNDERSTAND", steps: [] }, confirm: "i-understand", result: null };
assert.match(el._p_root(), /data-a="wiz_exec" disabled/);
el._s.wiz.confirm = "I-UNDERSTAND";
assert.doesNotMatch(el._p_root(), /data-a="wiz_exec" disabled/);
await el._act("wiz_exec", { dataset: {} });
assert.deepEqual(sent, ["unihome/root_execute"]);
el._s.wiz.confirm = "nope"; sent.length = 0;
await el._act("wiz_exec", { dataset: {} });
assert.deepEqual(sent, [], "execute must not be sent without the confirm word");
// cloud QR flow renders the image
el._s.wiz = null;
el._s.cloud = { flow_id: "f", method: "qr", url: "https://example.invalid", qr_image_url: "https://example.invalid/qr.png", expires_in: 60, state: "pending", t0: Date.now() };
assert.match(el._p_cloud(), /<img src="https:\/\/example.invalid\/qr.png"/);
// lazy modules: ecosystems-view renders + escapes HTML
const Eco = await import(pathToFileURL(`${dir}/ecosystems-view.js`));
const ecoHtml = Eco.renderEcosystems({
  data: {
    esphome: { yaml_dir: "/srv/esp", idle_ttl_s: 120, persistent: true, versions: { cli_version: "2026.10.1", api_version: "46.6.0" }, nodes: [{ node_id: "n1", name: "n1", friendly_name: "<b>x</b>", host: "10.0.0.5", port: 6053, connected: true, esphome_version: "2026.10.1", yaml_path: "/srv/esp/n1.yaml", metrics: { power: { name: "B1.功率", value: 12.3, unit: "W" } }, switches: [{ name: "A1.开关", state: true }] }] },
    appliances: [{ id: "a1", name: "<b>x</b>", brand: "Haier", manufacturer: "Haier", model: "M1", entity_count: 1, entities: [{ name: "Temp", state: "40", unit: "°C" }] }],
    ble: [{ id: "b1", name: "BTHome Button", brand: "BTHome", manufacturer: "Shelly", model: "SBBT", entity_count: 1, entities: [{ name: "Battery", state: "95", unit: "%" }] }],
    haier_lan: [{ host: "10.0.0.8", port: 56800, mac: "001122334455", model: "LHPA200-1.0HU1", has_key: true }],
    cameras: [{ id: "c1", name: "Cam", brand: "ONVIF", manufacturer: "G2H", model: "G2H", entity_count: 1, entities: [] }],
    counts: { esphome: 1, esphome_connected: 1, appliances: 1, ble: 1, cameras: 1 },
  },
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", espDraft: null, draft: null,
  haierProbe: { reachable: true, model: "LHPA200-1.0HU1" },
});
assert.match(ecoHtml, /1 \/ 1/);
assert.match(ecoHtml, /esp_upgrade_core/);
assert.match(ecoHtml, /esp_ota_update/);
assert.match(ecoHtml, /esp\.enabled/);
assert.match(ecoHtml, /esp\.persistent/);
const ecoDisabledHtml = Eco.renderEcosystems({
  data: {
    esphome: { enabled: false, yaml_dir: "", idle_ttl_s: 120, persistent: true, versions: {}, nodes: [] },
    appliances: [], ble: [], haier_lan: [], cameras: [],
    counts: { esphome: 0, esphome_connected: 0, appliances: 0, ble: 0, cameras: 0 },
  },
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", espDraft: null, draft: null, haierProbe: null,
});
assert.doesNotMatch(ecoDisabledHtml, /esp_upgrade_core/);
assert.match(ecoDisabledHtml, /esp\.enabled/);
assert.match(ecoDisabledHtml, /已关闭/);
assert.doesNotMatch(ecoDisabledHtml, /undefined|NaN|\[object /);
assert.match(ecoHtml, /BTHome Button/);
assert.doesNotMatch(ecoHtml, /<b>x<\/b>/);
assert(!ecoHtml.includes("undefined"), "ecosystems-view must not render literal undefined");
const Eng = await import(pathToFileURL(`${dir}/energy-view.js`));
const engRenderData = {
  enabled: true, account_masked: "***9999", has_password: true, tariff_override: "fj_resident_tou",
  daily_budget: { used: 0, budget: 2, remaining: 2 }, fresh_hours: 8, last_sync_at: 1700000000, last_error: "",
  accounts: [{ tag: "···1234", org_name: "<b>x</b>", balance: 12.34, last_day_usage: 5.2, last_day_date: "2026-12-01",
    month: { tariff: "T", usage: 100, cost: 50, projected_usage: 200, projected_cost: 100, tier_name: "第一档" },
    statistic_usage_id: "sgcc:electricity_usage_1234", statistic_cost_id: "sgcc:electricity_cost_1234" }],
};
const engHtml = Eng.render({
  data: engRenderData,
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: null,
});
assert.match(engHtml, /···1234/);
assert.match(engHtml, /\*\*\*9999/);
assert.match(engHtml, /electricity_usage_1234/);
assert.doesNotMatch(engHtml, /户号 #1/);
assert.doesNotMatch(engHtml, /eng-mask-btn/);
assert.doesNotMatch(engHtml, /<b>x<\/b>/);
const Cus = await import(pathToFileURL(`${dir}/customizes-view.js`));
const cusHtml = Cus.render({
  data: {
    shipped: { model_count: 100 },
    user: { "a.b.c": { exclude_properties: ["x"] } },
    loaded_models: [{ model: "a.b.c", name: "<b>x</b>", count: 2, spec_url: "https://home.miot-spec.com/spec/a.b.c", has_shipped: true, has_user: true }],
  },
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: null,
});
assert.match(cusHtml, /home\.miot-spec\.com\/spec\/a\.b\.c/);
assert.doesNotMatch(cusHtml, /<b>x<\/b>/);
for (const html of [ecoHtml, engHtml, cusHtml]) {
  assert.doesNotMatch(html, /undefined|NaN|\[object /);
  assert.match(html, /class="form-grid"/);
}
// _centralSshCard: mode-card, form-grid, lan_port, zero undefined across all langs
el._s.cssh = null;
el._s.status.hubs.central_ssh = { enabled: true, host: "10.0.0.2", port: 22, lan_port: 18889, user: "root", has_password: true, mode: "lan_direct", plaintext: true };
for (const lang of Object.keys(STR)) {
  el._s.langPref = lang;
  const hubsHtml = el._p_hubs();
  assert.match(hubsHtml, /class="mode-card"/);
  assert.match(hubsHtml, /class="form-grid"/);
  assert.match(hubsHtml, /data-bind="cssh\.lan_port"/);
  assert.match(hubsHtml, /value="18889"/);
  assert.doesNotMatch(hubsHtml, /undefined|NaN|\[object /);
}
el._onChange({ target: { dataset: { bind: "cssh.lan_port" }, value: "19001", type: "text" } });
assert.equal(el._s.cssh.lan_port, 19001);
sentMsgs.length = 0;
await el._act("cssh_save", { dataset: {} });
const saveMsg = sentMsgs.find((m) => m.type === "unihome/central_ssh_save");
assert.ok(saveMsg, "cssh_save sends unihome/central_ssh_save");
assert.equal(saveMsg.lan_port, 19001);
// cssh_probe: sends lan_port and must NOT mutate selected mode
el._s.cssh.mode = "lan_direct";
el._hass = { ...hass, connection: { ...hass.connection, sendMessagePromise: async (m) => { sentMsgs.push(m); return { reachable: true, recommended_mode: "ssh_tunnel" }; } } };
sentMsgs.length = 0;
await el._act("cssh_probe", { dataset: {} });
const probeMsg = sentMsgs.find((m) => m.type === "unihome/central_ssh_probe");
assert.ok(probeMsg && probeMsg.lan_port === 19001, "cssh_probe sends lan_port");
assert.equal(el._s.cssh.mode, "lan_direct", "cssh_probe must not overwrite selected mode");
// single-row compact device cards: inline slider + icon action buttons, zero .ctl row
el._hass = hass;
el._s.devices.push({
  did: "3", name: "Vac", model: "roborock.vacuum.s5", room: "R", protocol: "wifi", online: true, path: "miio_lan", kind: "miio_lan",
  entities: [{ key: "vac", platform: "vacuum", name: "V", primary: true, entity_id: "vacuum.v" }],
});
hass.states["vacuum.v"] = { state: "docked", attributes: { battery_level: 90 } };
const devHtml = el._p_devices();
assert.doesNotMatch(devHtml, /class="ctl"/);
assert.match(devHtml, /class="br"/);
assert.match(devHtml, /class="icb"/);
assert.doesNotMatch(devHtml, /undefined|NaN/);
// migration-view module + _p_migrate route
assert.equal(P.viewFromPath("/migrate"), "migrate");
// device-view module: full App-style device detail + advanced settings dialog
const Dev = await import(pathToFileURL(`${dir}/device-view.js`));
const svcCalls = [];
const moreInfoEvs = [];
const richDev = {
  did: "101", name: "<b>x</b>", model: "yeelink.light.ceiling22", room: "R", protocol: "wifi", online: true,
  path: "xiaomihub", kind: "xiaomihub", p50_ms: 4.5, p95_ms: 9.2, spec_url: "https://home.miot-spec.com/spec/yeelink.light.ceiling22",
  paths: [{ name: "xiaomihub", kind: "xiaomihub", p50_ms: 4.5, history: [4, 5] }], fallbacks: ["cloud_http"],
  entities: [
    { key: "light_2", platform: "light", name: "L", primary: true, entity_id: "light.rich" },
    { key: "switch_3_1", platform: "switch", name: "Power Memory", entity_category: "config", entity_id: "switch.rich_mem", siid: 3, piid: 1 },
    { key: "select_3_2", platform: "select", name: "Flex Mode", entity_category: "config", disabled: true, siid: 3, piid: 2, cur_val: 1, choices: [{ v: 0, l: "Off" }, { v: 1, l: "Auto" }] },
    { key: "sensor_4_1", platform: "sensor", name: "Runtime", entity_category: "diagnostic", entity_id: "sensor.rich_rt", unit: "h", siid: 4, piid: 1 },
  ],
};
hass.states["light.rich"] = { state: "on", attributes: { brightness: 180, color_temp_kelvin: 4000, min_color_temp_kelvin: 2700, max_color_temp_kelvin: 6500, supported_color_modes: ["color_temp", "rgb"], rgb_color: [255, 200, 120], effect_list: ["Day", "Night"], effect: "Day" } };
hass.states["switch.rich_mem"] = { state: "on", attributes: {} };
hass.states["sensor.rich_rt"] = { state: "42", attributes: {} };
el._s.devices.push(richDev);
for (const lang of ["zh", "en"]) {
  for (const tab of ["control", "settings", "sensors", "link"]) {
    const dlgHtml = Dev.renderDeviceDialog({
      dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline,
      localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS,
      lang, tab, draft: {}, busy: new Set(),
    });
    assert.doesNotMatch(dlgHtml, /<b>x<\/b>/);
    assert.doesNotMatch(dlgHtml, /undefined|NaN|\[object /);
  }
}
const ctlDlg = Dev.renderDeviceDialog({ dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.match(ctlDlg, /data-mode="light_kt"/);
assert.match(ctlDlg, /data-mode="light_rgb"/);
assert.match(ctlDlg, /data-mode="light_fx"/);
assert.match(ctlDlg, /mi-scene/);
// a white (color temperature) light: HA still reports rgb_color, converted from the kelvin
const ctDev = { ...richDev, did: "102", model: "lemesh.light.wy0c15", entities: [{ key: "light_2", platform: "light", name: "CT", primary: true, entity_id: "light.ct" }] };
hass.states["light.ct"] = { state: "on", attributes: { brightness: 200, color_mode: "color_temp", color_temp_kelvin: 3000, min_color_temp_kelvin: 2700, max_color_temp_kelvin: 6500, supported_color_modes: ["color_temp"], rgb_color: [255, 177, 110], hs_color: [27.8, 56.9] } };
const ctDlg = Dev.renderDeviceDialog({ dev: ctDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.match(ctDlg, /data-mode="light_kt"/);
assert.doesNotMatch(ctDlg, /data-mode="light_rgb"|light_rgb_preset/, "a white light gets no color controls");
assert.doesNotMatch(ctDlg, /--orb-c:rgb\(/, "the lamp glow follows the kelvin, not HA's rgb_color");
// a dimmable-only light: brightness, no color temperature, no colors
const monoDev = { ...richDev, did: "103", model: "jdjz.light.grf2", entities: [{ key: "light_2", platform: "light", name: "Mono", primary: true, entity_id: "light.mono" }] };
hass.states["light.mono"] = { state: "on", attributes: { brightness: 90, color_mode: "brightness", supported_color_modes: ["brightness"] } };
const monoDlg = Dev.renderDeviceDialog({ dev: monoDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.doesNotMatch(monoDlg, /data-mode="light_rgb"|data-mode="light_kt"/);
const sensDlg = Dev.renderDeviceDialog({ dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
assert.match(sensDlg, /class="ios-group"/);
// multi-gang switch paddles + gateway sub-device list
const gwDev = { did: "gw1", name: "Gateway", model: "lumi.gateway.mgl03", room: "R", protocol: "wifi", online: true, path: "miio_lan", kind: "miio_lan", entities: [] };
const sw2Dev = {
  did: "sw2", name: "DualSwitch", model: "lumi.switch.b2laus01", parent_did: "gw1", room: "R", protocol: "zigbee", online: true, path: "miio_lan", kind: "miio_lan",
  entities: [
    { key: "switch_2", platform: "switch", name: "Left", primary: true, entity_id: "switch.left" },
    { key: "switch_3", platform: "switch", name: "Right", entity_id: "switch.right" },
  ],
};
hass.states["switch.left"] = { state: "on", attributes: {} };
hass.states["switch.right"] = { state: "off", attributes: {} };
el._s.devices.push(gwDev, sw2Dev);
const swDlg = Dev.renderDeviceDialog({ dev: sw2Dev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.match(swDlg, /mi-paddle/);
const gwDlg = Dev.renderDeviceDialog({ dev: gwDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.match(gwDlg, /data-fn="open_did" data-did="sw2"/);
// preview input updates --pct and output
const fakeOut = { textContent: "" };
const fakeRange = { min: "0", max: "100", value: "65", dataset: { unit: "%" }, style: { props: {}, setProperty(k, v) { this.props[k] = v; } }, parentElement: { querySelector: () => fakeOut } };
Dev.onPreviewInput(fakeRange);
assert.equal(fakeRange.style.props["--pct"], "65.0%");
assert.equal(fakeOut.textContent, "65%");
const setDlg = Dev.renderDeviceDialog({ dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "link", draft: {}, busy: new Set() });
assert.match(setDlg, /switch\.rich_mem/);
assert.match(setDlg, /data-mode="miot_prop"/);
assert.match(setDlg, /data-fn="go_customizes"/);
assert.match(el._devCard(richDev), /data-a="dev_open"/);
assert.match(el._devCard(richDev), /data-tab="settings"/);
const oldCallService = el._hass.callService;
const oldDispatch = el.dispatchEvent;
const oldWsConn = el._hass.connection;
const wsRegCalls = [];
el._hass.callService = async (d, s, p) => { svcCalls.push([d, s, p]); return { response: { ok: true } }; };
el.dispatchEvent = (ev) => { moreInfoEvs.push(ev); };
el._hass.connection = {
  ...oldWsConn,
  sendMessagePromise: async (m) => {
    wsRegCalls.push(m);
    if (m.type === "config/device_registry/list") return [{ id: "reg_101", identifiers: [["unihome", "101"]] }];
    if (m.type === "config/area_registry/list") return [{ area_id: "ar_new", name: "StudyNew" }];
    return { ok: true };
  },
};
await Dev.handleChange({ el: { value: "4500" }, ds: { mode: "light_kt", eid: "light.rich" }, panel: el });
await Dev.handleChange({ el: { value: "0" }, ds: { mode: "miot_prop", did: "101", siid: "3", piid: "2", vtype: "number" }, panel: el });
await Dev.handleAction({ fn: "light_scene", ds: { eid: "light.rich", br: "90", k: "4500" }, panel: el });
await Dev.handleAction({ fn: "light_rgb_preset", ds: { eid: "light.rich", rgb: "255,138,76" }, panel: el });
await Dev.handleAction({ fn: "enable_ent", ds: { eid: "switch.rich_mem" }, panel: el });
el._s.lazyDraft = { device: { edit_name: "NewLamp", edit_room: "StudyNew" } };
await Dev.handleAction({ fn: "save_general", ds: { did: "101" }, panel: el });
await Dev.handleAction({ fn: "more_info", ds: { eid: "light.rich" }, panel: el });
assert.deepEqual(svcCalls[0], ["light", "turn_on", { entity_id: "light.rich", color_temp_kelvin: 4500 }]);
assert.deepEqual(svcCalls[1], ["unihome", "set_property", { did: "101", siid: 3, piid: 2, value: 0 }]);
assert.deepEqual(svcCalls[2], ["light", "turn_on", { entity_id: "light.rich", brightness_pct: 90, color_temp_kelvin: 4500 }]);
assert.deepEqual(svcCalls[3], ["light", "turn_on", { entity_id: "light.rich", rgb_color: [255, 138, 76] }]);
assert.ok(wsRegCalls.some((m) => m.type === "config/entity_registry/update" && m.entity_id === "switch.rich_mem" && m.disabled_by === null));
assert.ok(wsRegCalls.some((m) => m.type === "config/device_registry/update" && m.device_id === "reg_101" && m.name_by_user === "NewLamp" && m.area_id === "ar_new"));
assert.equal(moreInfoEvs[0].type, "hass-more-info");
assert.equal(moreInfoEvs[0].detail.entityId, "light.rich");
el._hass.callService = oldCallService;
el.dispatchEvent = oldDispatch;
el._hass.connection = oldWsConn;
const Mig = await import(pathToFileURL(`${dir}/migration-view.js`));
const migHtml = Mig.render({
  data: {
    plan: {
      counts: { source_devices: 10, matched_devices: 10, matched_entities: 24, cross_domain: 1, references_total: 2, references_preserved: 2, references_warn: 0 },
      by_source: { xiaomi_home: { devices: 10, matched_devices: 10, entities: 25, exact_matches: 24, cross_domain: 1, unmatched: 0 } },
      matches: [{ source_entity_id: "light.a", target_entity_id: "light.b", source_platform: "xiaomi_home", match_reason: "prop:2.1" }],
      cross_domain: [],
      references: [],
    },
    backups: [{ backup_id: "mig-1", tag: "<b>x</b>", created_at: "2026-12-03", entity_count: 25, sha256: "abcdef123456", valid: true }],
  },
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: null,
});
assert.match(migHtml, /xiaomi_home/);
assert.doesNotMatch(migHtml, /<b>x<\/b>/);
assert.doesNotMatch(migHtml, /undefined|NaN|\[object /);
el._mods = { ...el._mods, migration: Mig };
el._s.migration = { plan: { counts: {}, by_source: {} }, backups: [] };
assert.match(el._p_migrate(), /xiaomi_home/);
// excluded devices hidden from devices, paths, and ble keys views
el._s.devices.push({
  did: "999", name: "ExcludedLamp", model: "yeelink.light.color1", room: "SecretRoom", protocol: "ble", bindkey: "missing", mac: "AA:BB:CC:DD:EE:FF", online: true, path: "miio_lan", kind: "miio_lan", excluded: true,
  entities: [{ key: "light_2", platform: "light", name: "L", primary: true, entity_id: "light.excluded" }],
});
assert.doesNotMatch(el._p_devices(), /ExcludedLamp/);
assert.doesNotMatch(el._p_paths(), /ExcludedLamp/);
assert.doesNotMatch(el._p_keys(), /ExcludedLamp/);

// lifecycle: disconnectedCallback clears timers & unsubscribes; stale _init on reconnect is ignored
let unsubCount = 0;
let subCount = 0;
let staleUnsubCount = 0;
const panel2 = new P.UniHomePanel();
let resolveFirstStatus;
const slowConn = {
  sendMessagePromise: (m) => {
    if (m.type === "unihome/status") return new Promise((r) => { resolveFirstStatus = r; });
    return Promise.resolve({ devices: [], rooms: [] });
  },
  subscribeMessage: async () => () => { staleUnsubCount += 1; },
};
const fastConn = {
  sendMessagePromise: async (m) => (m.type === "unihome/status"
    ? { counts: {}, transports: [], latency_history: { new_path: [10] }, cloud: {}, hubs: {} }
    : { devices: [], rooms: [] }),
  subscribeMessage: async () => {
    subCount += 1;
    return () => { unsubCount += 1; };
  },
};
panel2._busy.add("wiz");
panel2.hass = { language: "en", states: {}, connection: slowConn };
// Reconnect before first _init resolves -> stale _init must be discarded, _busy cleared
panel2.hass = { language: "en", states: {}, connection: fastConn };
resolveFirstStatus({ counts: {}, transports: [], latency_history: { stale_path: [999] }, cloud: {}, hubs: {} });
await new Promise((r) => setTimeout(r, 20));
assert.equal(panel2._busy.size, 0, "_init clears stale _busy on reconnect");
assert.ok(!("stale_path" in panel2._s.hist), "stale _init must not overwrite hist");
assert.ok("new_path" in panel2._s.hist, "new _init populates hist");
assert.equal(subCount, 1);
panel2._toast("hi");
assert.ok(panel2._toastT);
panel2.disconnectedCallback();
assert.equal(unsubCount, 1, "disconnectedCallback unsubscribes WS");
assert.equal(panel2._toastT, 0, "disconnectedCallback clears toast timer");
panel2.connectedCallback();
await new Promise((r) => setTimeout(r, 20));
assert.equal(subCount, 2, "connectedCallback re-subscribes after detach/reattach");
panel2.disconnectedCallback();
assert.equal(unsubCount, 2);
assert.equal(staleUnsubCount, 0);

// v0.1.12 card audit: linp.sensor_occupy.es2 -> sensor "有人" (not light)
const occDev = {
  did: "occ1", name: "主卧人体存在传感器", model: "linp.sensor_occupy.es2", room: "R", protocol: "mesh", online: true, path: "central_mips", kind: "central_mips",
  entities: [
    { key: "light_4_1", platform: "light", name: "Indicator Light", entity_id: "light.occ_ind" },
    { key: "occupancy", platform: "binary_sensor", device_class: "occupancy", name: "Occupancy Status", primary: true, entity_id: "binary_sensor.occ_es2" },
    { key: "sensor_2_2", platform: "sensor", name: "A1. Firmware", entity_category: "diagnostic", disabled: true, entity_id: "sensor.occ_fw" },
    { key: "sensor_2_3", platform: "sensor", name: "Fault", entity_id: "sensor.occ_fault" },
    { key: "select_3_1", platform: "select", name: "Delay Off", entity_category: "config", disabled: true, siid: 3, piid: 1, cur_val: "2 Minutes", choices: [{ v: "2 Minutes", l: "2 Minutes" }, { v: "5 Minutes", l: "5 Minutes" }] },
  ],
};
hass.states["light.occ_ind"] = { state: "off", attributes: {} };
hass.states["binary_sensor.occ_es2"] = { state: "on", attributes: {} };
hass.states["sensor.occ_fw"] = { state: "1.0.2", attributes: {} };
hass.states["sensor.occ_fault"] = { state: "No Faults", attributes: {} };
el._s.langPref = "zh";
el._s.view = "devices";
assert.equal(P.deviceType(occDev), "binary_sensor");
const occCard = el._devCard(occDev);
assert.match(occCard, /有人/);
const occSensDlg = Dev.renderDeviceDialog({ dev: occDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
assert.match(occSensDlg, /无故障/);
assert.match(occSensDlg, /dev-fold/);
assert.match(occSensDlg, /固件版本/);
const occSetDlg = Dev.renderDeviceDialog({ dev: occDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "settings", draft: {}, busy: new Set() });
assert.match(occSetDlg, /<option value="2 Minutes" selected>2 分钟<\/option>/);
assert.match(occSetDlg, /dev-fold/);
const vacZhDlg = Dev.renderDeviceDialog({ dev: el._s.devices.find((x) => x.did === "3"), panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
assert.match(vacZhDlg, /回充待命/);

// v0.1.12 scroll-jump guard: identical _paint() skips _mount.innerHTML rewrite
let mountWrites = 0;
const origDoc = globalThis.document;
const origWin = globalThis.window;
try {
  globalThis.window = { scrollX: 0, scrollY: 120, scrollTo() {} };
  globalThis.document = {
    createElement: (tag) => {
      let ih = "";
      const node = {
        tagName: tag.toUpperCase(), style: {},
        setAttribute() {}, querySelectorAll: () => [], querySelector: () => null,
        get innerHTML() { return ih; },
        set innerHTML(v) { ih = v; if (tag === "div") mountWrites += 1; },
      };
      return node;
    },
  };
  el.shadowRoot.replaceChildren = () => {};
  el.shadowRoot.querySelector = () => null;
  el._mount = null;
  el._lastHtml = "";
  el._paint();
  assert.equal(mountWrites, 1);
  el._paint();
  assert.equal(mountWrites, 1, "_paint skips identical HTML DOM rewrite");
} finally {
  if (origDoc === undefined) delete globalThis.document; else globalThis.document = origDoc;
  if (origWin === undefined) delete globalThis.window; else globalThis.window = origWin;
}

// r13-panel-ux: _pathLabel zh priority, SSH shortcut zh, scenes strip, favorites, pending ring, localStorage first-paint, fmtUnit
{
  el._s.status.transports = [
    { name: "miio_lan", label: "miio LAN", kind: "miio_lan", state: "connected", rtt_ms: 18 },
    { name: "gateway_root:10.0.0.20", label: "多模网关 (root)", kind: "gateway_root", state: "connected", rtt_ms: 9 },
    { name: "central_mips", label: "米家中枢网关", kind: "central_mips", state: "connected", rtt_ms: 12 },
    { name: "cloud_mqtt", label: "Cloud MQTT", kind: "cloud_mqtt", state: "connected", rtt_ms: 88 },
  ];
  el._s.langPref = "zh";
  assert.equal(el._pathLabel("miio_lan"), "局域网直连");
  assert.equal(el._pathLabel("gateway_root:10.0.0.20"), "多模网关本地 · 10.0.0.20");
  assert.equal(el._pathLabel("miio_lan#2"), "局域网直连 #2");
  assert.equal(el._pathLabel("cloud_mqtt"), "米家云端推送");
  assert.match(el._p_paths(), />中枢直连<\/button>/);
  el._s.langPref = "en";
  assert.equal(el._pathLabel("miio_lan"), "miio LAN");
  assert.match(el._p_paths(), />Hub SSH<\/button>/);

  // scenes chip bar + favorites section + modal topbar fav toggle
  hass.states["scene.demo_home"] = { entity_id: "scene.demo_home", state: "scening", attributes: { friendly_name: "回家模式" } };
  hass.states["scene.demo_sleep"] = { entity_id: "scene.demo_sleep", state: "scening", attributes: { friendly_name: "睡眠关灯" } };
  el._s.langPref = "zh";
  el._s.room = "";
  el._s.q = "";
  const withScenes = el._p_devices();
  assert.match(withScenes, /class="chips scenes"/);
  assert.match(withScenes, /data-a="svc" data-domain="scene" data-svc="turn_on" data-eid="scene\.demo_home"[^>]*>.*回家模式/);
  assert.doesNotMatch(withScenes, /fav-room/);

  // toggle favorite via _act("fav") and verify modal topbar aria-pressed + fav-room section
  const origLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const lsStore = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
      setItem: (k, v) => { lsStore.set(k, String(v)); },
    },
  });
  try {
    const dlgBefore = Dev.renderDeviceDialog({ dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
    assert.match(dlgBefore, /data-a="fav" data-did="101" aria-pressed="false" title="设为常用"/);
    await el._act("fav", { dataset: { did: "101" } });
    assert.equal(el._favs.has("101"), true);
    assert.equal(lsStore.get("uh_favs_v1"), '["101"]');
    const withFavZh = el._p_devices();
    assert.match(withFavZh, /<section class="room fav-room">/);
    assert.match(withFavZh, /常用<span class="pill num">1<\/span>/);
    assert.match(withFavZh, /class="grid gd devs"/);
    el._s.langPref = "en";
    const withFavEn = el._p_devices();
    assert.match(withFavEn, /Favorites<span class="pill num">1<\/span>/);
    const dlgAfter = Dev.renderDeviceDialog({ dev: richDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "control", draft: {}, busy: new Set() });
    assert.match(dlgAfter, /data-a="fav" data-did="101" aria-pressed="true" title="Favorite"/);
    // room filter hides scenes & fav-room
    el._s.room = "R";
    assert.doesNotMatch(el._p_devices(), /fav-room|chips scenes/);
    el._s.room = "";
    await el._act("fav", { dataset: { did: "101" } });
    assert.equal(el._favs.has("101"), false);

    // cached first-paint via uh_devs_v1 before status resolves
    lsStore.set("uh_devs_v1", JSON.stringify({
      devices: [{ did: "c1", name: "CachedLamp", model: "yeelink.light.a", room: "客厅", online: true, path: "xiaomihub", kind: "xiaomihub", entities: [] }],
      rooms: ["客厅"],
    }));
    let releaseInit;
    const cachedPanel = new P.UniHomePanel();
    const origRaf = globalThis.requestAnimationFrame;
    globalThis.requestAnimationFrame = (f) => { f(); return 1; };
    try {
      cachedPanel.hass = {
        language: "zh-Hans", states: {},
        connection: {
          sendMessagePromise: (m) => new Promise((r) => {
            if (m.type === "unihome/devices") releaseInit = r;
            else r({ counts: {}, transports: [], cloud: { logged_in: true }, hubs: {} });
          }),
          subscribeMessage: async () => () => {},
        },
      };
      assert.equal(cachedPanel._s.status, null, "status has not arrived yet");
      assert.match(cachedPanel.shadowRoot.innerHTML, /CachedLamp/, "cached devices paint immediately before WS resolves");
      releaseInit({ devices: [{ did: "c2", name: "FreshLamp", model: "yeelink.light.a", room: "卧室", online: true, path: "xiaomihub", kind: "xiaomihub", entities: [] }], rooms: ["卧室"] });
      await new Promise((r) => setTimeout(r, 20));
      assert.match(lsStore.get("uh_devs_v1"), /FreshLamp/, "fresh devices overwrite uh_devs_v1");
    } finally {
      globalThis.requestAnimationFrame = origRaf;
      cachedPanel.disconnectedCallback();
    }
  } finally {
    if (origLsDesc) Object.defineProperty(globalThis, "localStorage", origLsDesc);
    else delete globalThis.localStorage;
  }

  // optimistic pending ring on _act("svc") + error toast on reject
  let resolveSvc;
  const clsSet = new Set();
  const btnEl = { dataset: { domain: "light", svc: "turn_on", eid: "light.a" }, classList: { add: (c) => clsSet.add(c), remove: (c) => clsSet.delete(c) } };
  const origSvc = el._hass.callService;
  el._hass.callService = () => new Promise((r) => { resolveSvc = r; });
  const pSvc = el._act("svc", btnEl);
  assert.equal(clsSet.has("pend"), true, "adds .pend while service call is in flight");
  resolveSvc();
  await pSvc;
  assert.equal(clsSet.has("pend"), false, "removes .pend once service call resolves");
  el._hass.callService = async () => { throw new Error("boom_svc"); };
  await el._act("svc", btnEl);
  assert.equal(clsSet.has("pend"), false, "removes .pend when service call rejects");
  assert.match(el._s.toast, /boom_svc/);
  el._hass.callService = origSvc;
  el.disconnectedCallback();

  // fmtUnit: 15 min -> 15 分钟 in device-view.js (settings number, sensors tile, diagnostic row, hero metric)
  assert.equal(Dev.fmtUnit("min", true), "分钟");
  assert.equal(Dev.fmtUnit("mins", true), "分钟");
  assert.equal(Dev.fmtUnit("sec", true), "秒");
  assert.equal(Dev.fmtUnit("hr", true), "小时");
  assert.equal(Dev.fmtUnit("d", true), "天");
  assert.equal(Dev.fmtUnit("min", false), "min");
  assert.equal(Dev.fmtScaledValUnit("9904", "s", { device_class: "duration", name: "Uptime 运行时间" }, true).val, "2小时 45分");
  assert.equal(Dev.fmtScaledValUnit("1024", "s", { device_class: "duration", name: "Uptime 运行时间" }, true).val, "17分 4秒");
  assert.deepEqual(Dev.fmtScaledValUnit("117080", "B", { name: "Free Heap 可用内存" }, true), { val: "114.3", unit: "KB" });
  assert.deepEqual(Dev.fmtScaledValUnit("90112", "B", { name: "Max Block 最大连续内存" }, true), { val: "88.0", unit: "KB" });
  assert.deepEqual(Dev.fmtScaledValUnit("95632", "B", { name: "Free DRAM 可用数据内存" }, true), { val: "93.4", unit: "KB" });

  // CO2 warmup label only applies during <300s uptime; >=300s shows CO2 无读数
  const aqEnts = [
    { key: "co2", platform: "sensor", device_class: "carbon_dioxide", name: "CO2", entity_id: "sensor.aq_co2", unit: "ppm" },
    { key: "tvoc", platform: "sensor", device_class: "volatile_organic_compounds_parts", name: "TVOC", entity_id: "sensor.aq_tvoc", unit: "ppb" },
    { key: "uptime", platform: "sensor", device_class: "duration", entity_category: "diagnostic", name: "Uptime 运行时间", entity_id: "sensor.aq_up", unit: "s" },
  ];
  const aqDev = { did: "daikin2", name: "大金空气检测仪 2", model: "DAIKIN.BRY88AB151K", protocol: "esphome", online: true, entities: aqEnts };
  hass.states["sensor.aq_co2"] = { state: "unavailable", attributes: { unit_of_measurement: "ppm" } };
  hass.states["sensor.aq_tvoc"] = { state: "43", attributes: { unit_of_measurement: "ppb" } };
  hass.states["sensor.aq_up"] = { state: "60", attributes: { unit_of_measurement: "s" } };
  const aqWarm = Dev.renderAirQualityStage(aqDev, aqEnts.slice(0, 2), [], [], el, P.STR?.zh || {}, P.esc, P.icon, true);
  assert.match(aqWarm.html, /CO₂ 预热中/);
  hass.states["sensor.aq_up"] = { state: "9904", attributes: { unit_of_measurement: "s" } };
  const aqStalled = Dev.renderAirQualityStage(aqDev, aqEnts.slice(0, 2), [], [], el, P.STR?.zh || {}, P.esc, P.icon, true);
  assert.match(aqStalled.html, /CO₂ 无读数/);
  assert.doesNotMatch(aqStalled.html, /预热中/);
  const delayDev = {
    did: "d_min", name: "DelayLamp", model: "yeelink.light.ceiling22", room: "客厅", protocol: "wifi", online: true, path: "xiaomihub", kind: "xiaomihub",
    entities: [
      { key: "light_2", platform: "light", name: "灯", primary: true, entity_id: "light.d_min" },
      { key: "num_delay", platform: "number", name: "延时关灯", entity_category: "config", entity_id: "number.d_delay", unit: "min" },
      { key: "sens_hold", platform: "sensor", name: "无人持续时间", entity_id: "sensor.d_hold", unit: "min" },
      { key: "diag_up", platform: "sensor", name: "工作时长", entity_category: "diagnostic", entity_id: "sensor.d_up", unit: "min" },
    ],
  };
  hass.states["light.d_min"] = { state: "on", attributes: { brightness: 200 } };
  hass.states["number.d_delay"] = { state: "15", attributes: { min: 0, max: 60, step: 1, unit_of_measurement: "min" } };
  hass.states["sensor.d_hold"] = { state: "15", attributes: { unit_of_measurement: "min" } };
  hass.states["sensor.d_up"] = { state: "15", attributes: { unit_of_measurement: "min" } };
  const delaySetZh = Dev.renderDeviceDialog({ dev: delayDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "settings", draft: {}, busy: new Set() });
  assert.match(delaySetZh, /15 分钟/);
  assert.doesNotMatch(delaySetZh, /15 min/);
  const delayCtlZh = Dev.renderDeviceDialog({ dev: delayDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(delayCtlZh, /15 分钟/);
  const delaySensZh = Dev.renderDeviceDialog({ dev: delayDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(delaySensZh, /15 <small[^>]*>分钟<\/small>/);
  assert.match(delaySensZh, /15 分钟/);
  const delaySetEn = Dev.renderDeviceDialog({ dev: delayDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "settings", draft: {}, busy: new Set() });
  assert.match(delaySetEn, /15 min/);

  // r14-zhonghong-hub-rooms: PATH_ZH.zhonghong, climate off-card subtitle, ZhongHong VRF Gateway card in _p_hubs()
  el._s.langPref = "zh";
  assert.equal(el._pathLabel("zhonghong:10.0.0.9:43708"), "中弘空调网关 · 10.0.0.9:43708");
  const acDev = {
    did: "zh_1_1", name: "餐厅空调", model: "zhonghong.vrf.indoor", room: "餐厅", protocol: "zhonghong",
    online: true, path: "zhonghong:10.0.0.9:43708", kind: "miio_lan",
    entities: [{ key: "climate_2", platform: "climate", name: "餐厅空调", primary: true, entity_id: "climate.zh_1_1" }],
  };
  hass.states["climate.zh_1_1"] = { state: "off", attributes: { temperature: 26, current_temperature: 25 } };
  const acOffCard = el._devCard(acDev);
  assert.match(acOffCard, /<span>空调<\/span><span class="badge local"/);
  assert.doesNotMatch(acOffCard, /26°/);
  hass.states["climate.zh_1_1"] = { state: "cool", attributes: { temperature: 24.4, current_temperature: 26 } };
  const acOnCard = el._devCard(acDev);
  assert.match(acOnCard, /<span>空调 · 24°<\/span><span class="badge local"/);

  // _p_hubs() ZhongHong card: unconfigured -> settings fallback -> connected -> disabled -> zh_save
  el._s.status.hubs = { xiaomihub: { found: true, host: "10.0.0.5", state: "connected" }, central: [], gateways: [] };
  el._s.settings = { zhonghong_enabled: true, zhonghong_host: "", zhonghong_transport: "udp", zhonghong_port: 0, zhonghong_gateway_addr: 0 };
  el._s.zhDraft = null;
  let zhHubHtml = el._p_hubs();
  assert.match(zhHubHtml, /中弘\/中宏中央空调网关/);
  assert.match(zhHubHtml, /未配置/);
  assert.match(zhHubHtml, /UDP :43708/);
  assert.match(zhHubHtml, /placeholder="10\.0\.0\.9"/);

  el._s.settings.zhonghong_enabled = false;
  assert.match(el._p_hubs(), /已禁用/);

  el._s.status.hubs.zhonghong = {
    enabled: true, host: "10.0.0.9", transport: "udp", port: 0, eff_port: 43708, gateway_addr: 0,
    state: "connected", connected: true, rtt_ms: 0.8, units: 6,
  };
  zhHubHtml = el._p_hubs();
  assert.match(zhHubHtml, /已连接/);
  assert.match(zhHubHtml, /0\.8 毫秒/);
  assert.match(zhHubHtml, /6 设备/);
  el._s.langPref = "en";
  assert.match(el._p_hubs(), /ZhongHong VRF Gateway/);

  el._onInput({ target: { dataset: { bind: "zh.host" }, value: " 10.0.0.19 " } });
  el._onChange({ target: { dataset: { bind: "zh.transport" }, value: "tcp" } });
  el._onInput({ target: { dataset: { bind: "zh.port" }, value: "9999" } });
  el._onInput({ target: { dataset: { bind: "zh.gateway_addr" }, value: "1" } });
  assert.match(el._p_hubs(), /TCP :9999/);
  sentMsgs.length = 0;
  await el._act("zh_save", { dataset: {} });
  const zhSaveMsg = sentMsgs.find((m) => m.type === "unihome/settings_set");
  assert.deepEqual(zhSaveMsg.options, {
    zhonghong_enabled: true,
    zhonghong_host: "10.0.0.19",
    zhonghong_transport: "tcp",
    zhonghong_port: 9999,
    zhonghong_gateway_addr: 1,
  });
  assert.ok(sentMsgs.some((m) => m.type === "unihome/settings_get"), "zh_save refreshes settings");
  assert.ok(sentMsgs.some((m) => m.type === "unihome/status"), "zh_save refreshes status");
}

// issue70-part1-2 + direct primary UI: water_heater card/hero, unknown number, inline controls
{
  const whDev = {
    did: "wh1", name: "空气能热水器", model: "haier.water_heater.lhpa200", room: "阳台", protocol: "haier_lan",
    online: true, path: "miio_lan", kind: "miio_lan",
    entities: [
      { key: "water_heater", platform: "water_heater", name: "热水器", primary: true, entity_id: "water_heater.wh1", siid: 2, piid: 1 },
      { key: "work_status", platform: "sensor", name: "工作状态", entity_id: "sensor.wh1_status", siid: 2, piid: 14 },
      { key: "resn_temp", platform: "number", name: "预约温度", entity_category: "config", entity_id: "number.wh1_resn_temp", unit: "°C", vrange: [35, 75, 1] },
    ],
  };
  hass.states["water_heater.wh1"] = {
    state: "eco",
    attributes: {
      current_temperature: 42,
      temperature: 55,
      min_temp: 35,
      max_temp: 75,
      target_temp_step: 1,
      operation_list: ["off", "eco", "smart", "fast_heat", "vacation"],
      supported_features: 3, // TARGET_TEMPERATURE (1) | OPERATION_MODE (2), no ON_OFF (8)
    },
  };
  hass.states["sensor.wh1_status"] = { state: "heating", attributes: {} };
  hass.states["number.wh1_resn_temp"] = { state: "unknown", attributes: { min: 35, max: 75, step: 1, unit_of_measurement: "°C" } };
  el._s.devices.push(whDev);

  // Homepage water_heater card: heating companion status, toggle fallback without ON_OFF, target temp slider
  el._s.langPref = "zh";
  const whCardHeatZh = el._devCard(whDev);
  assert.match(whCardHeatZh, /加热中/);
  assert.match(whCardHeatZh, /data-a="wh_tog" data-mode="off"/);
  assert.match(whCardHeatZh, /value="55" data-ch="wh_temp"/);
  assert.match(whCardHeatZh, /<span class="st">42°<\/span>/);
  assert.match(whCardHeatZh, /title="加热中 55°"/);

  hass.states["sensor.wh1_status"] = { state: "keep_warm", attributes: {} };
  el._s.langPref = "en";
  const whCardWarmEn = el._devCard(whDev);
  assert.match(whCardWarmEn, /Keep Warm/);
  assert.match(whCardWarmEn, /data-a="wh_tog" data-mode="off"/);

  // Homepage toggle fallback calls water_heater.set_operation_mode when ON_OFF feature bit is absent
  const whSvcCalls = [];
  const savedCallSvc = el._hass.callService;
  el._hass.callService = async (d, s, p) => { whSvcCalls.push([d, s, p]); return {}; };
  await el._act("wh_tog", { dataset: { eid: "water_heater.wh1", mode: "eco" } });
  assert.deepEqual(whSvcCalls[0], ["water_heater", "set_operation_mode", { entity_id: "water_heater.wh1", operation_mode: "eco" }]);
  el._hass.callService = savedCallSvc;

  // device-view.js number row displays "未知" / "unknown" instead of "0" when state is "unknown"
  const whSetZh = Dev.renderDeviceDialog({ dev: whDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "settings", draft: {}, busy: new Set() });
  assert.match(whSetZh, /<span class="dev-val num">未知<\/span>/);
  assert.doesNotMatch(whSetZh, /<span class="dev-val num">0(\s*°C)?<\/span>/);
  const whSetEn = Dev.renderDeviceDialog({ dev: whDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "settings", draft: {}, busy: new Set() });
  assert.match(whSetEn, /<span class="dev-val num">unknown<\/span>/i);
  assert.doesNotMatch(whSetEn, /<span class="dev-val num">0(\s*°C)?<\/span>/);

  // water_heater hero UI: current water temp, target temp, -/+, slider, quick presets [40,45,50,55,60], localized mode buttons
  hass.states["sensor.wh1_status"] = { state: "加热", attributes: {} };
  const whHeroZh = Dev.renderDeviceDialog({ dev: whDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(whHeroZh, /当前水温 42°C/);
  assert.match(whHeroZh, /<div class="big">55°C<\/div>/);
  assert.match(whHeroZh, /data-fn="wh_step" data-eid="water_heater\.wh1" data-val="54" aria-label="-"/);
  assert.match(whHeroZh, /data-fn="wh_step" data-eid="water_heater\.wh1" data-val="56" aria-label="\+"/);
  assert.match(whHeroZh, /data-mode="wh_temp" data-eid="water_heater\.wh1"/);
  for (const preset of [40, 45, 50, 55, 60]) {
    assert.match(whHeroZh, new RegExp(`data-fn="wh_step"[^>]*data-val="${preset}"[^>]*>${preset}°C<`));
  }
  assert.match(whHeroZh, /data-fn="wh_mode"[^>]*data-mode="eco"[^>]*>节能</);
  assert.match(whHeroZh, /data-fn="wh_mode"[^>]*data-mode="fast_heat"[^>]*>速热</);
  assert.match(whHeroZh, /data-fn="wh_mode"[^>]*data-mode="smart"[^>]*>智能</);
  assert.match(whHeroZh, /data-fn="wh_mode"[^>]*data-mode="vacation"[^>]*>度假</);

  const whHeroEn = Dev.renderDeviceDialog({ dev: whDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "en", tab: "control", draft: {}, busy: new Set() });
  assert.match(whHeroEn, /Water Temp 42°C/);
  assert.match(whHeroEn, /data-fn="wh_mode"[^>]*data-mode="fast_heat"[^>]*>Fast Heat</);

  // Non-hero inline controls for water_heater, time, and climate + wh_mode_sel / time_val service calls
  const multiDev = {
    did: "multi1", name: "MultiAppliance", model: "haier.combo.v1", room: "客厅", protocol: "wifi",
    online: true, path: "miio_lan", kind: "miio_lan",
    entities: [
      { key: "power", platform: "switch", name: "主开关", primary: true, entity_id: "switch.multi_pwr" },
      { key: "sub_wh", platform: "water_heater", name: "辅热水器", entity_id: "water_heater.sub" },
      { key: "sub_time", platform: "time", name: "定时时钟", entity_id: "time.resn1" },
      { key: "sub_clim", platform: "climate", name: "辅空调", entity_id: "climate.sub" },
    ],
  };
  hass.states["switch.multi_pwr"] = { state: "on", attributes: {} };
  hass.states["water_heater.sub"] = {
    state: "smart",
    attributes: { current_temperature: 40, temperature: 50, min_temp: 35, max_temp: 75, target_temp_step: 1, operation_list: ["off", "smart", "fast_heat"], supported_features: 3 },
  };
  hass.states["time.resn1"] = { state: "07:30:00", attributes: {} };
  hass.states["climate.sub"] = {
    state: "cool",
    attributes: { temperature: 25, min_temp: 16, max_temp: 30, target_temp_step: 1, hvac_modes: ["off", "cool", "heat"] },
  };
  const multiDlg = Dev.renderDeviceDialog({ dev: multiDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(multiDlg, /data-mode="wh_temp" data-eid="water_heater\.sub"/);
  assert.match(multiDlg, /data-mode="wh_mode_sel" data-eid="water_heater\.sub"/);
  assert.match(multiDlg, /type="time" value="07:30"[^>]*data-mode="time_val" data-eid="time\.resn1"/);
  assert.match(multiDlg, /data-mode="clim_temp" data-eid="climate\.sub"/);
  assert.match(multiDlg, /data-mode="clim_mode_sel" data-eid="climate\.sub"/);

  const inlineCalls = [];
  el._hass.callService = async (d, s, p) => { inlineCalls.push([d, s, p]); return {}; };
  await Dev.handleChange({ el: { value: "fast_heat" }, ds: { mode: "wh_mode_sel", eid: "water_heater.sub" }, panel: el });
  await Dev.handleChange({ el: { value: "08:15" }, ds: { mode: "time_val", eid: "time.resn1" }, panel: el });
  await Dev.handleChange({ el: { value: "23" }, ds: { mode: "clim_temp", eid: "climate.sub" }, panel: el });
  await Dev.handleChange({ el: { value: "heat" }, ds: { mode: "clim_mode_sel", eid: "climate.sub" }, panel: el });
  el._hass.callService = savedCallSvc;

  assert.deepEqual(inlineCalls[0], ["water_heater", "set_operation_mode", { entity_id: "water_heater.sub", operation_mode: "fast_heat" }]);
  assert.deepEqual(inlineCalls[1], ["time", "set_value", { entity_id: "time.resn1", time: "08:15:00" }]);
  assert.deepEqual(inlineCalls[2], ["climate", "set_temperature", { entity_id: "climate.sub", temperature: 23 }]);
  assert.deepEqual(inlineCalls[3], ["climate", "set_hvac_mode", { entity_id: "climate.sub", hvac_mode: "heat" }]);

  // Uniform-height water_heater bottom-edge slider (no 2nd row stretch), and hero selects sensor work_status over binary_sensor heating
  assert.match(whCardHeatZh, /class="dev-edge"/);
  assert.doesNotMatch(whCardHeatZh, /class="dev-ctl"/);
  assert.match(whCardHeatZh, /has-edge/);

  // Climate card renders inline single-row -/+ stepper without 2nd row
  const climCardDev = {
    did: "clim_row1", name: "客厅空调", model: "zhonghong.vrf.indoor", room: "客厅", protocol: "lan",
    online: true, path: "miio_lan", kind: "miio_lan",
    entities: [{ key: "clim", platform: "climate", name: "客厅空调", primary: true, entity_id: "climate.lr1" }],
  };
  hass.states["climate.lr1"] = { state: "cool", attributes: { temperature: 25, min_temp: 16, max_temp: 30, target_temp_step: 1 } };
  const climCardHtml = el._devCard(climCardDev);
  assert.match(climCardHtml, /class="clim-inline"/);
  assert.match(climCardHtml, /data-a="clim_step"[^>]*data-val="24"/);
  assert.match(climCardHtml, /data-a="clim_step"[^>]*data-val="26"/);
  assert.doesNotMatch(climCardHtml, /class="dev-ctl"/);

  // Compact passive sensor strip (.sens-strip / .sens-pill) vs 1-click sens_mode toggle back to full cards
  const sensOnlyDev = {
    did: "ble_ht_1", name: "客厅温湿度计", model: "cleargrass.sensor_ht.dk1", room: "传感器室", protocol: "ble",
    online: true, path: "xiaomihub", kind: "xiaomihub",
    entities: [
      { key: "temp", platform: "sensor", name: "温度", device_class: "temperature", unit: "°C", entity_id: "sensor.ht1_t" },
      { key: "bat", platform: "sensor", name: "电量", device_class: "battery", entity_category: "diagnostic", entity_id: "sensor.ht1_bat" },
      { key: "cfg_ofs", platform: "number", name: "温度校准", entity_category: "config", siid: 3, piid: 1, vrange: [-5, 5, 0.5] },
    ],
  };
  hass.states["sensor.ht1_t"] = { state: "24.6", attributes: { unit_of_measurement: "°C", device_class: "temperature" } };
  hass.states["sensor.ht1_bat"] = { state: "95", attributes: { unit_of_measurement: "%" } };
  el._s.devices.push(sensOnlyDev);
  el._invalidateDevs();
  el._s.langPref = "zh";
  const compactPageHtml = el._p_devices();
  assert.match(compactPageHtml, /class="sens-strip"/);
  assert.match(compactPageHtml, /class="sens-pill /);
  assert.match(compactPageHtml, /data-a="dev_open" data-did="ble_ht_1" data-tab="settings"/);
  assert.match(compactPageHtml, /data-a="sens_mode"/);
  await el._act("sens_mode", { dataset: {} });
  assert.equal(el._s.sensCards, true);
  const expandedPageHtml = el._p_devices();
  assert.doesNotMatch(expandedPageHtml, /class="sens-strip"/);
  assert.match(expandedPageHtml, /精简传感器[\s\S]*data-did="ble_ht_1"/);
  await el._act("sens_mode", { dataset: {} });
  assert.equal(el._s.sensCards, false);

  // Passive sensor detail dialog defaults to "sensors" tab, omits empty "control" tab, and provides quick-adjust links
  const sensDlgDefault = Dev.renderDeviceDialog({ dev: sensOnlyDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "", draft: {}, busy: new Set() });
  assert.match(sensDlgDefault, /id="uh-tab-sensors" aria-selected="true"/);
  assert.doesNotMatch(sensDlgDefault, /id="uh-tab-control"/);
  assert.match(sensDlgDefault, /data-fn="tab" data-tab="settings"/);
  assert.match(sensDlgDefault, /data-fn="tab" data-tab="link"/);
  const heroCheckDev = {
    did: "haier_wh_hero", name: "热水器", model: "LHPA200-1.0HU1", room: "阳台", protocol: "haier",
    online: true, path: "haier", kind: "haier",
    entities: [
      { key: "water_heater", platform: "water_heater", name: "热水器", primary: true, entity_id: "water_heater.wh_real", siid: 2, piid: 1 },
      { key: "heating", platform: "binary_sensor", name: "热水器 制热状态", entity_id: "binary_sensor.wh_heat", siid: 2, piid: 8 },
      { key: "work_status", platform: "sensor", name: "热水器 工作状态", entity_id: "sensor.wh_status", siid: 2, piid: 14 },
      { key: "dual_heater", platform: "switch", name: "热水器 双源速热", entity_id: "switch.wh_dual" },
      { key: "dual_heater_lock", platform: "switch", name: "热水器 锁定禁止双源速热", entity_id: "switch.wh_lock" },
      { key: "resn1_running", platform: "switch", name: "热水器 预约1启停", entity_id: "switch.wh_resn1" },
    ],
  };
  hass.states["water_heater.wh_real"] = {
    state: "heat_pump",
    attributes: { current_temperature: 48, temperature: 48, min_temp: 35, max_temp: 75, target_temp_step: 1, operation_list: ["off", "heat_pump", "dual_heat"], supported_features: 11 },
  };
  hass.states["binary_sensor.wh_heat"] = { state: "off", attributes: {} };
  hass.states["sensor.wh_status"] = { state: "保温", attributes: {} };
  hass.states["switch.wh_dual"] = { state: "off", attributes: {} };
  hass.states["switch.wh_lock"] = { state: "on", attributes: {} };
  hass.states["switch.wh_resn1"] = { state: "off", attributes: {} };
  const realHeroHtml = Dev.renderDeviceDialog({ dev: heroCheckDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(realHeroHtml, /保温中/);
  assert.doesNotMatch(realHeroHtml, /当前水温 48°C · 已关闭/);
  assert.match(realHeroHtml, /热泵（普通）/);
  assert.match(realHeroHtml, /双源速热/);
  assert.match(realHeroHtml, /仅热泵节能运行/);
  assert.match(realHeroHtml, /已锁定：自动拦截并关闭双源速热/);
  assert.match(realHeroHtml, /定时与预约/);

  // BLE event ISO-8601 timestamp formatting in sensors tab (no raw UTC string overflow)
  const bleBtnDev = {
    did: "ble_ev_1", name: "厨房开关", model: "linp.switch.sw", room: "厨房", protocol: "ble",
    online: true, path: "central_mips", kind: "central_mips",
    entities: [
      { key: "ev_click", platform: "event", name: "BLE 单击", entity_id: "event.kitchen_click" },
    ],
  };
  hass.states["event.kitchen_click"] = { state: "2026-12-06T05:40:52.110+00:00", attributes: { event_type: "click" } };
  const bleSensorsHtml = Dev.renderDeviceDialog({ dev: bleBtnDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.doesNotMatch(bleSensorsHtml, /2026-12-06T05:40:52\.110\+00:00/);
  assert.match(bleSensorsHtml, /class="bento-tile"/);
  assert.match(bleSensorsHtml, /data-fn="tab" data-tab="link"/);

  // In-flow .dev-more inside .sub (never overlapping .tog), stable sig on p50_ms ticks, >=1% brightness clamp
  const panelSrc = readFileSync(`${dir}/unihome-panel.js`, "utf8");
  assert.doesNotMatch(panelSrc, /\.dev-more\{position:absolute/);
  assert.match(panelSrc, /\*,::before,::after\{box-sizing:border-box\}/);
  assert.match(panelSrc, /\.tog::after,\.sw::before\{[^}]*top:50%[^}]*transform:translateY\(-50%\)\}/);
  const minBrightDev = {
    did: "dim_min_light", name: "主卧背景灯", model: "yeelink.light.strip1", room: "主卧", protocol: "wifi",
    online: true, path: "miio_lan", kind: "miio_lan", p50_ms: 12.3,
    entities: [{ key: "light", platform: "light", name: "主卧背景灯", primary: true, entity_id: "light.bedroom_strip" }],
  };
  hass.states["light.bedroom_strip"] = { state: "on", attributes: { brightness: 1 } };
  const minBrightCard = el._devCard(minBrightDev);
  assert.match(minBrightCard, /灯 · 1%/);
  assert.match(minBrightCard, /<div class="sub">[\s\S]*class="dev-more"[\s\S]*<\/div>/);
  assert.doesNotMatch(minBrightCard, /<button[^>]*class="dev-more"[^>]*>⋯<\/button><\/article>/);
  const leafA = el._devLeaf(minBrightDev);
  const minBrightUpdated = { ...minBrightDev, p50_ms: 24.8 };
  const leafB = el._devLeaf(minBrightUpdated);
  assert.equal(leafA.sig, leafB.sig);
  const mockBadge = { title: "" };
  leafB.apply({ querySelector: (sel) => (sel === ".badge" ? mockBadge : null) });
  assert.match(mockBadge.title, /25 毫秒|25 ms|24\.8/);

  // demo.html mock WS contract for the 6 new bridge/voice commands and rich telemetry/commissioning mocks
  const demoSrc = readFileSync(`${dir}/demo.html`, "utf8");
  assert.equal(demoSrc.includes("fetch("), false, "demo.html must never call fetch(");
  for (const cmd of [
    "unihome/bridge_overview",
    "unihome/homekit_action",
    "unihome/expose_apply",
    "unihome/ai_voice_audit",
    "unihome/ai_voice_fix",
    "unihome/ai_shortcut_recipes",
  ]) {
    assert.ok(demoSrc.includes(`"${cmd}":`), `demo.html missing mock handler for ${cmd}`);
  }
  assert.match(demoSrc, /"unihome\/bridge_overview"[\s\S]*homekit[\s\S]*matter_bridge[\s\S]*exposure[\s\S]*overlaps[\s\S]*available_areas/);
  assert.match(demoSrc, /"unihome\/homekit_action"[\s\S]*reset_accessory[\s\S]*setup_sheet/);
  assert.match(demoSrc, /"unihome\/expose_apply"[\s\S]*unihome_primary_safe/);
  assert.match(demoSrc, /aiVoiceAudit[\s\S]*homekit_budget[\s\S]*alias_fixes/);
  assert.match(demoSrc, /"unihome\/ai_voice_audit":\s*\(\)\s*=>\s*aiVoiceAudit\(\)/);
  assert.match(demoSrc, /"unihome\/ai_voice_fix"[\s\S]*applied:\s*1[\s\S]*audit:/);
  assert.match(demoSrc, /"unihome\/ai_shortcut_recipes"[\s\S]*iphone_assist[\s\S]*homepod_personal_request[\s\S]*homekit_local_yaml/);
  assert.match(demoSrc, /quick_setup[\s\S]*commissioning[\s\S]*qr_svg/);
  assert.match(demoSrc, /scan_proxies[\s\S]*proxies/);
  assert.match(demoSrc, /"unihome\/ai_voice_test"[\s\S]*method:[\s\S]*tts_ms:[\s\S]*play_ms:/);

  // Light Hero must hide diagnostic telemetry (work-time, on-count, MAC remote-list) and idle 0-min countdown
  const lightHeroDev = {
    did: "light_hero_diag_1", name: "吸顶灯", model: "yeelink.light.ceiling1", room: "客厅", protocol: "wifi",
    online: true, path: "miio_lan", kind: "miio_lan",
    entities: [
      { key: "light_2", platform: "light", name: "主灯", primary: true, entity_id: "light.hero_ceil" },
      { key: "sensor_work", platform: "sensor", name: "灯已工作时间", unit: "min", entity_id: "sensor.hero_work" },
      { key: "sensor_cnt", platform: "sensor", name: "开灯次数", entity_id: "sensor.hero_cnt" },
      { key: "sensor_delay", platform: "sensor", name: "延时剩余时间", unit: "min", entity_id: "sensor.hero_delay" },
      { key: "sensor_rem", platform: "sensor", name: "遥控器列表", entity_id: "sensor.hero_rem" },
    ],
  };
  hass.states["light.hero_ceil"] = { state: "on", attributes: { supported_color_modes: ["color_temp"], brightness: 200, color_temp_kelvin: 4000, min_color_temp_kelvin: 2700, max_color_temp_kelvin: 6500 } };
  hass.states["sensor.hero_work"] = { state: "4", attributes: { unit_of_measurement: "minutes" } };
  hass.states["sensor.hero_cnt"] = { state: "1", attributes: {} };
  hass.states["sensor.hero_delay"] = { state: "0", attributes: { unit_of_measurement: "minutes" } };
  hass.states["sensor.hero_rem"] = { state: "AA:BB:CC:DD:EE:FF", attributes: {} };
  const lightCtlIdle = Dev.renderDeviceDialog({ dev: lightHeroDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.doesNotMatch(lightCtlIdle, /mi-metric-strip/);
  assert.doesNotMatch(lightCtlIdle, /灯已工作时间|开灯次数|延时剩余时间|遥控器列表|AA:BB:CC:DD:EE:FF/);
  hass.states["sensor.hero_delay"] = { state: "15", attributes: { unit_of_measurement: "minutes" } };
  const lightCtlActiveDelay = Dev.renderDeviceDialog({ dev: lightHeroDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(lightCtlActiveDelay, /mi-metric-strip[\s\S]*延时剩余时间[\s\S]*15/);
  const lightSensTab = Dev.renderDeviceDialog({ dev: lightHeroDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(lightSensTab, /灯已工作时间[\s\S]*开灯次数[\s\S]*遥控器列表/);

  // Offloaded root-view handleRootAction: key_save, set_default/set_discard, flt_discard, cloud_cancel
  sent.length = 0; sentMsgs.length = 0;
  el._s.keyDraft["11:22:33:44:55:66"] = "00112233445566778899aabbccddeeff";
  el._s.devices.push({ did: "ble_key_1", name: "钥匙测试", model: "a.sensor_ht.b", mac: "11:22:33:44:55:66", bindkey: "missing", entities: [] });
  await el._act("key_save", { dataset: { mac: "11:22:33:44:55:66" } });
  assert.equal(sentMsgs.at(-1).type, "unihome/settings_set");
  assert.equal(sentMsgs.at(-1).options.ble_bindkeys["11:22:33:44:55:66"], "00112233445566778899aabbccddeeff");
  assert.equal(el._s.devices.find((x) => x.did === "ble_key_1").bindkey, "set");
  el._s.draft = {};
  await el._act("set_default", { dataset: { key: "a" } });
  await el._act("set_discard", { dataset: {} });
  assert.deepEqual(el._s.draft, {});
  await el._act("flt_discard", { dataset: {} });
  el._s.cloud = { flow_id: "f2", state: "pending" };
  await el._act("cloud_cancel", { dataset: {} });
  assert.equal(el._s.cloud, null);

  // Peephole (loock.cateye.v02) camera card + Hero in modal sensors tab
  const cateyeDev = {
    did: "cateye_v02_1", name: "入户猫眼", model: "loock.cateye.v02", room: "玄关", protocol: "cloud_mqtt",
    online: true, path: "cloud_mqtt", kind: "cloud_mqtt",
    entities: [
      { key: "doorbell_ring", platform: "event", name: "门铃响铃", entity_id: "event.cateye_ring" },
      { key: "battery_level", platform: "sensor", device_class: "battery", name: "电量", unit: "%", entity_id: "sensor.cateye_bat" },
    ],
  };
  hass.states["event.cateye_ring"] = { state: new Date(Date.now() - 120000).toISOString(), attributes: { event_type: "ring" } };
  hass.states["sensor.cateye_bat"] = { state: "86", attributes: { unit_of_measurement: "%" } };
  assert.equal(P.deviceType(cateyeDev), "camera");
  const cateyeCard = el._devCard(cateyeDev);
  assert.match(cateyeCard, /86%/);
  const cateyeModal = Dev.renderDeviceDialog({ dev: cateyeDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(cateyeModal, /mi-stage[\s\S]*86%/);

  // Presence sensor (linp.sensor_occupy.es2) with binary_text occupancy + lux on card
  const occupyDev = {
    did: "occ_es2_1", name: "书房人在", model: "linp.sensor_occupy.es2", room: "书房", protocol: "mesh",
    online: true, path: "central_mips", kind: "central_mips",
    entities: [
      { key: "has_someone_duration", platform: "sensor", name: "有人持续时间", unit: "min", entity_id: "sensor.occ_dur" },
      { key: "occupancy_status", platform: "sensor", name: "存在状态", entity_id: "sensor.occ_st" },
      { key: "illumination", platform: "sensor", device_class: "illuminance", name: "光照度", unit: "lx", entity_id: "sensor.occ_lux" },
    ],
  };
  hass.states["sensor.occ_dur"] = { state: "5", attributes: { unit_of_measurement: "min" } };
  hass.states["sensor.occ_st"] = { state: "有人", attributes: {} };
  hass.states["sensor.occ_lux"] = { state: "42", attributes: { unit_of_measurement: "lx" } };
  const occCard = el._devCard(occupyDev);
  assert.match(occCard, /有人[\s\S]*42 lx/);
  assert.doesNotMatch(occCard, />5 </);

  // Router (xiaomi.router.rd08) promotes diagnostic KPIs into Bento tiles + strips spec noise in modal
  const routerDev = {
    did: "rtr_rd08_1", name: "客厅主路由", model: "xiaomi.router.rd08", room: "客厅", protocol: "wifi",
    online: true, path: "miio_lan", kind: "miio_lan",
    entities: [
      { key: "connected_devices", platform: "sensor", entity_category: "diagnostic", name: "连接设备 (极客版专用)", entity_id: "sensor.rtr_conns" },
      { key: "download_speed", platform: "sensor", entity_category: "diagnostic", name: "下载速度 字节[0]:速率", unit: "B/s", entity_id: "sensor.rtr_dl" },
    ],
  };
  hass.states["sensor.rtr_conns"] = { state: "18", attributes: {} };
  hass.states["sensor.rtr_dl"] = { state: "2097152", attributes: { unit_of_measurement: "B/s" } };
  const rtrModal = Dev.renderDeviceDialog({ dev: routerDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(rtrModal, /class="bento-tile"[\s\S]*18[\s\S]*台/);
  assert.match(rtrModal, /class="bento-tile"[\s\S]*2\.0[\s\S]*MB\/s/);
  assert.match(rtrModal, /class="bento-lbl"[^>]*>连接设备</);
  assert.match(rtrModal, /class="bento-lbl"[^>]*>下载速度</);

  // Path health hides historical errors once connected, shows errors on disconnected path, translates esphome_mesh
  el._s.langPref = "zh";
  assert.equal(el._pathLabel("esphome_mesh"), "ESPHome 蓝牙 Mesh");
  const savedTrs = el._s.status.transports;
  el._s.status.transports = [
    { name: "central_mips", kind: "central_mips", state: "connected", connected: true, rtt_ms: 2.1, devices: 55, errors: 14, last_error_type: "TimeoutError" },
    { name: "miio_lan", kind: "miio_lan", state: "error", connected: false, rtt_ms: null, devices: 5, errors: 3, last_error_type: "TimeoutError" },
  ];
  const pathsZh = el._p_paths();
  assert.doesNotMatch(pathsZh, /14 错误/);
  assert.match(pathsZh, /3 错误[\s\S]*TimeoutError/);
  el._s.status.transports = savedTrs;
  el._s.langPref = "en";
}

// v0.2.10: Lovelace custom:unihome-panel card registration + one-click default home toggles
{
  const cards = globalThis.window?.customCards || [];
  const cardMeta = cards.find((c) => c.type === "unihome-panel");
  assert.ok(cardMeta && cardMeta.name === "UniHome" && cardMeta.preview === false);
  assert.ok(!cards.some((c) => c.type === "custom:unihome-panel"));

  const cardEl = new P.UniHomePanel();
  cardEl.setConfig({ view: "ecosystems" });
  assert.equal(cardEl._asCard, true);
  assert.equal(cardEl._view, "ecosystems");
  assert.equal(cardEl.getCardSize(), 12);
  assert.deepEqual(cardEl.getGridOptions(), { columns: "full", rows: 8, min_columns: 6 });
  assert.deepEqual(P.UniHomePanel.getStubConfig(), {});

  const userCore = { showAdvanced: true };
  const sysCore = { theme: "auto" };
  const calls = [];
  const origHass = el._hass;
  const origLs = el._s.settings;
  const origSchema = el._s.schema;
  el._hass = {
    ...origHass,
    user: { is_admin: true },
    userData: userCore,
    systemData: sysCore,
    connection: {
      sendMessagePromise: async (m) => {
        calls.push(m);
        if (m.type === "frontend/get_user_data") return { value: { ...userCore } };
        if (m.type === "frontend/get_system_data") return { value: { ...sysCore } };
        if (m.type === "frontend/set_user_data") {
          Object.assign(userCore, m.value);
          if (!("default_panel" in m.value)) delete userCore.default_panel;
          return {};
        }
        if (m.type === "frontend/set_system_data") {
          Object.assign(sysCore, m.value);
          if (!("default_panel" in m.value)) delete sysCore.default_panel;
          return {};
        }
        return {};
      },
      subscribeMessage: async () => () => {},
    },
  };
  el._s.settings = { a: true };
  el._s.schema = [];
  await Root.loadSettings(el);
  for (const lang of ["zh", "zh-Hant", "en"]) {
    el._s.langPref = lang;
    const setHtml = el._p_settings();
    assert.match(setHtml, /data-ch="set_home" data-scope="user"/);
    assert.match(setHtml, /data-ch="set_home" data-scope="system"/);
    assert.match(setHtml, /data-a="set_card_copy"/);
    assert.doesNotMatch(setHtml, /undefined|NaN|\[object /);
  }
  await el._act("set_home", { checked: true, dataset: { scope: "user" } });
  assert.equal(userCore.default_panel, "unihome");
  assert.equal(userCore.showAdvanced, true);
  assert.match(el._p_settings(), /data-ch="set_home" data-scope="user" checked/);
  await el._act("set_home", { checked: false, dataset: { scope: "user" } });
  assert.equal("default_panel" in userCore, false);
  assert.equal(userCore.showAdvanced, true);
  await el._act("set_home", { checked: true, dataset: { scope: "system" } });
  assert.equal(sysCore.default_panel, "unihome");
  assert.equal(sysCore.theme, "auto");
  assert.ok(calls.some((m) => m.type === "frontend/set_user_data" && m.key === "core"));
  assert.ok(calls.some((m) => m.type === "frontend/set_system_data" && m.key === "core"));
  el._hass = origHass;
  el._s.settings = origLs;
  el._s.schema = origSchema;
  el._s.langPref = "en";
}

// v0.2.12 scroll-jitter & subnav regression guards
{
  const panelCssSrc = readFileSync(`${dir}/unihome-panel.js`, "utf8");
  assert.doesNotMatch(panelCssSrc, /\.gd>\.dev\{[^}]*content-visibility:auto/);
  assert.doesNotMatch(panelCssSrc, /section\.room\{[^}]*contain-intrinsic-size:auto 260px/);
  assert.match(panelCssSrc, /nav\.subnav\{z-index:2;/);

  // Router group ptK structure: <details> children match kids count (summary + body)
  const rtrDev = {
    did: "rtr_1", name: "小米路由器", model: "xiaomi.router.ax3000", room: "客厅", protocol: "wifi",
    online: true, path: "cloud_http", entities: [{ key: "cnt", platform: "sensor", entity_id: "sensor.rtr_cnt", primary: true }],
  };
  el._s.devices.push(rtrDev);
  el._invalidateDevs();
  const rtrTree = el._dt();
  const rtrGroup = rtrTree.kids.find((k) => k.k === "rtrs");
  assert.ok(rtrGroup && rtrGroup.kids.length === 2 && rtrGroup.kids[0].k === "sum" && rtrGroup.kids[1].k === "body");

  // Active-scroll background render deferral
  let rafQueue = [];
  const origRaf = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = (fn) => { rafQueue.push(fn); return rafQueue.length; };
  try {
    el._stop();
    el._hitSc({ type: "scroll" });
    el._render();
    assert.equal(el._pendR, 1, "background render must defer while scrolling");
    assert.equal(rafQueue.length, 0);
    el._hitSc({ type: "scrollend" });
    assert.equal(el._pendR, 0, "scrollend flushes pending render");
    assert.equal(rafQueue.length, 1);
  } finally {
    globalThis.requestAnimationFrame = origRaf;
    el._stop();
  }
}

// 20-thread device audit: Feature Settings vs Device Settings, noise isolation, CNY & naming fixes
{
  const auditDev = {
    did: "audit_lamp", name: "客厅吸顶灯", model: "lemesh.light.wy0c15", room: "客厅", protocol: "mesh", online: true,
    path: "central_mips", kind: "central_mips",
    entities: [
      { key: "light_2", platform: "light", name: "light.ke_ting_xi_ding_deng", primary: true, entity_id: "light.ke_ting_xi_ding_deng" },
      { key: "number_3_1", platform: "number", name: "缓亮时长", entity_category: "config", disabled: true, settings_group: "feature", siid: 3, piid: 1, vrange: [0, 60, 1], unit: "s" },
      { key: "switch_3_2", platform: "switch", name: "A1. 默认状态", entity_category: "config", entity_id: "switch.default_state", siid: 3, piid: 2 },
      { key: "switch_4_1", platform: "switch", name: "童锁", disabled: true, entity_id: "switch.child_lock", siid: 4, piid: 1 },
      { key: "button_7_7", platform: "button", name: "重启设备", device_class: "restart", entity_category: "diagnostic", entity_id: "button.reboot" },
      { key: "number_4_9", platform: "number", name: "助眠设置-字节0-持续时间", disabled: true, vrange: [0, 2147483647, 1], siid: 4, piid: 9 },
      { key: "sensor_fee", platform: "sensor", name: "电费余额", entity_id: "sensor.sgcc_bal", unit: "CNY" },
      { key: "sensor_prog", platform: "sensor", name: "节目进度", entity_id: "sensor.hc_prog", unit: "%" },
    ],
  };
  hass.states["light.ke_ting_xi_ding_deng"] = { state: "on", attributes: { brightness: 180, supported_color_modes: ["brightness"] } };
  hass.states["switch.default_state"] = { state: "on", attributes: {} };
  hass.states["switch.child_lock"] = { state: "unavailable", attributes: {} };
  hass.states["sensor.sgcc_bal"] = { state: "188.5", attributes: { unit_of_measurement: "CNY" } };
  hass.states["sensor.hc_prog"] = { state: "50", attributes: { unit_of_measurement: "%" } };

  const cls = Dev.classifyDeviceEntities(auditDev, auditDev.entities, el);
  assert.deepEqual(cls.ctlEnts.map((e) => e.key), ["light_2"]);
  assert.deepEqual(cls.featEnts.map((e) => e.key), ["number_3_1"]);
  assert.deepEqual(cls.devSetEnts.map((e) => e.key), ["switch_3_2", "switch_4_1", "button_7_7"]);
  assert.deepEqual(cls.noiseEnts.map((e) => e.key), ["number_4_9"]);
  assert.deepEqual(cls.sensEnts.map((e) => e.key), ["sensor_fee", "sensor_prog"]);

  const featDlg = Dev.renderDeviceDialog({ dev: auditDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "settings", draft: {}, busy: new Set() });
  assert.match(featDlg, /未启用的功能设置项/);
  assert.match(featDlg, /缓亮时长/);
  assert.doesNotMatch(featDlg, /助眠设置/);

  const devDlg = Dev.renderDeviceDialog({ dev: auditDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "link", draft: {}, busy: new Set() });
  assert.match(devDlg, /硬件与设备设置/);
  assert.match(devDlg, /未启用的设备设置项/);
  assert.match(devDlg, /底层厂商调试项（非必要）/);
  assert.match(devDlg, />默认状态</);
  assert.doesNotMatch(devDlg, />A1\. 默认状态</);
  assert.match(devDlg, />助眠设置</);
  assert.doesNotMatch(devDlg, />助眠设置-字节0/);
  assert.match(devDlg, /data-fn="raw_get"/);

  const sensDlgAudit = Dev.renderDeviceDialog({ dev: auditDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(sensDlgAudit, /188\.5.*元/);
  assert.match(sensDlgAudit, />程序进度</);
  assert.doesNotMatch(sensDlgAudit, />节目进度</);

  // Non-MIoT devices (zhonghong / homeconnect) hide MIoT raw debug panel
  const hcLinkDlg = Dev.renderDeviceDialog({ dev: { ...auditDev, protocol: "homeconnect", entities: [] }, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "link", draft: {}, busy: new Set() });
  assert.doesNotMatch(hcLinkDlg, /data-fn="raw_get"/);

  // Additional Chinese entity & state translations
  const zhPolishDev = {
    did: "zh_polish", name: "测试设备", model: "bosch.dishwasher.sjs4hmb99c", room: "厨房", protocol: "homeconnect",
    online: true, path: "lan",
    entities: [
      { key: "btn_pause", platform: "button", name: "洗碗机 Pause Program", primary: true, entity_id: "button.hc_pause" },
      { key: "bs_light", platform: "binary_sensor", name: "Light", entity_id: "binary_sensor.room_light" },
      { key: "sens_door", platform: "sensor", name: "Door Open", entity_id: "sensor.hc_door" },
      { key: "sens_idle", platform: "sensor", name: "无人时长", entity_id: "sensor.no_motion_dur" },
      { key: "sens_fault", platform: "sensor", name: "Fault", entity_id: "sensor.dehum_fault" },
    ],
  };
  hass.states["sensor.hc_door"] = { state: "False", attributes: {} };
  hass.states["sensor.no_motion_dur"] = { state: "20 Minutes", attributes: {} };
  hass.states["sensor.dehum_fault"] = { state: "No Faults", attributes: {} };
  const zhCtlDlg = Dev.renderDeviceDialog({ dev: zhPolishDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "controls", draft: {}, busy: new Set() });
  assert.match(zhCtlDlg, />暂停程序</);
  const zhSensDlg = Dev.renderDeviceDialog({ dev: zhPolishDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(zhSensDlg, />光照状态</);
  assert.match(zhSensDlg, />关闭</);
  assert.match(zhSensDlg, /20 分钟/);
  assert.match(zhSensDlg, />正常</);

  // Double-unit guard when HA formatEntityState appends '%' on numeric sensor
  const origFmtState = hass.formatEntityState;
  hass.formatEntityState = (_st, raw) => `${raw}%`;
  try {
    const pctDev = {
      did: "pct_dev", name: "净水器", model: "chunmi.waterpuri.600j6", room: "厨房", protocol: "wifi", online: true, path: "miio_lan",
      entities: [{ key: "filter_ppc", platform: "sensor", name: "PPC复合滤芯剩余寿命", unit: "%", entity_id: "sensor.ppc_life" }],
    };
    hass.states["sensor.ppc_life"] = { state: "45", attributes: { unit_of_measurement: "%" } };
    const pctDlg = Dev.renderDeviceDialog({ dev: pctDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
    assert.match(pctDlg, /45.*%/);
    assert.doesNotMatch(pctDlg, /45%\s*%/);
  } finally {
    hass.formatEntityState = origFmtState;
  }

  // Settings & Cloud UI deduplication: redirect buttons + folded zhonghong raw overrides
  el._s.langPref = "zh";
  el._s.schema = [
    { key: "zhonghong_host", type: "str", default: "", section: "zhonghong", section_label: { zh: "中弘/中宏中央空调网关" }, label: { zh: "网关地址" } },
    { key: "xiaomihub_host", type: "str", default: "", section: "hubs", section_label: { zh: "本地中枢" }, label: { zh: "xiaomihub 地址" } },
    { key: "cloud_region", type: "str", default: "cn", section: "cloud", section_label: { zh: "小米云" }, label: { zh: "云端区域" } },
    { key: "ai_enabled", type: "bool", default: false, section: "ai", section_label: { zh: "AI 控制" }, label: { zh: "开启 AI 控制" } },
  ];
  el._s.settings = { zhonghong_host: "", xiaomihub_host: "", cloud_region: "cn", ai_enabled: false };
  el._s.draft = {};
  const settingsHtml = el._p_settings();
  assert.match(settingsHtml, /data-a="nav" data-p="hubs"/);
  assert.match(settingsHtml, /data-a="nav" data-p="ecosystems"/);
  assert.match(settingsHtml, /data-a="nav" data-p="ai"/);
  assert.match(settingsHtml, /data-a="nav" data-p="cloud"/);
  assert.match(settingsHtml, /<details class="sub-card mt8">[\s\S]*data-bind="set\.zhonghong_host"/);

  const cloudHtml = el._p_cloud();
  assert.match(cloudHtml, /其他生态账号与网关入口/);
  assert.match(cloudHtml, /data-p="hubs"/);
  assert.match(cloudHtml, /data-p="ecosystems"/);
  assert.match(cloudHtml, /data-p="energy"/);
  assert.match(cloudHtml, /data-p="ai"/);

  // Horizontal filter strip affordance & desktop mouse-scroll regression checks
  assert.match(src, /animation-timeline:scroll\(self inline\)/);
  assert.match(src, /const sl=el\.scrollLeft\|\|0/);
  assert.match(src, /"wheel",e=>.*scrollLeft\+=e\.deltaY/);
  assert.match(src, /\.chips\.cats\{flex-wrap:wrap;gap:6px;margin-bottom:12px/);
  assert.match(src, /\[\.\.\.cs\]\.sort\(\(a,b\)=>\(a==="other"\)-/);

  // Settings BLE Xiaomi router listen/control section + XSS escaping + action dispatch
  el._s.schema = [
    { key: "ble_enabled", type: "bool", default: true, section: "ble", section_label: { zh: "蓝牙" }, label: { zh: "蓝牙监听" } },
  ];
  el._s.settings = { ble_enabled: true };
  el._s.status.router_ble_proxies = [
    { proxy_id: "router_ble:10.0.0.38", host: "10.0.0.38", port: 22, user: "root", name: "<b>x</b>", room: "走廊", enabled: true, control_enabled: true, connected: true, miio_bt_pid: 456, adv_count: 12, last_rssi: -58, has_password: true },
  ];
  const bleSettingsHtml = el._p_settings();
  assert.match(bleSettingsHtml, /小米从网关蓝牙监听与控制/);
  assert.match(bleSettingsHtml, /共存 miio_bt #456/);
  assert.match(bleSettingsHtml, /控制\/自愈已启/);
  assert.match(bleSettingsHtml, /lazy\.root\.rb_host/);
  assert.match(bleSettingsHtml, /lazy\.root\.rb_control/);
  assert.doesNotMatch(bleSettingsHtml, /<b>x<\/b>|undefined|NaN|\[object /);

  sentMsgs.length = 0;
  await el._act("lazy", { dataset: { mod: "root", fn: "rb_toggle_control", pid: "router_ble:10.0.0.38", host: "10.0.0.38", next: "0" } });
  const ctlCall = sentMsgs.find((m) => m.type === "unihome/esphome_action" && m.action === "save_router_ble");
  assert.ok(ctlCall && ctlCall.control_enabled === false && ctlCall.proxy_id === "router_ble:10.0.0.38");

  // Mi Home Temp/Humidity stage + SVG curve chart, Daikin AQ chart, and AI/Energy/Migration layout cleanup
  const htSens = [
    { key: "temperature", platform: "sensor", name: "温度", device_class: "temperature", unit: "°C", entity_id: "sensor.kids_ht_temp" },
    { key: "humidity", platform: "sensor", name: "湿度", device_class: "humidity", unit: "%", entity_id: "sensor.kids_ht_hum" },
    { key: "battery", platform: "sensor", name: "电量", device_class: "battery", unit: "%", entity_id: "sensor.kids_ht_bat" },
  ];
  const htDev = {
    did: "ht_kids_1", name: "儿童房温湿度计", model: "miaomiaoce.sensor_ht.t2", room: "儿童房",
    protocol: "ble", online: true, path: "ble_mesh", entities: htSens,
  };
  assert.equal(Dev.isTempHumidityDevice(htDev, htSens, false, false), true);
  assert.equal(Dev.isTempHumidityDevice(htDev, htSens, true, false), false);
  assert.equal(Dev.isTempHumidityDevice({ did: "sw_ht", model: "x.switch.v1" }, htSens, false, true), false);

  const nowSec = Date.now() / 1000;
  hass.states["sensor.kids_ht_temp"] = { state: "23.6", attributes: { unit_of_measurement: "°C" }, last_updated: new Date().toISOString() };
  hass.states["sensor.kids_ht_hum"] = { state: "52", attributes: { unit_of_measurement: "%" }, last_updated: new Date().toISOString() };
  hass.states["sensor.kids_ht_bat"] = { state: "88", attributes: { unit_of_measurement: "%" } };

  const origSend = hass.connection.sendMessagePromise;
  hass.connection.sendMessagePromise = async (m) => {
    sentMsgs.push(m);
    if (m.type === "history/history_during_period") {
      return {
        "sensor.kids_ht_temp": [
          { s: "22.8", lu: nowSec - 7200 },
          { s: "23.2", lu: nowSec - 3600 },
          { s: "23.6", lu: nowSec },
        ],
        "sensor.kids_ht_hum": [
          { s: "49", lu: nowSec - 7200 },
          { s: "51", lu: nowSec - 3600 },
          { s: "52", lu: nowSec },
        ],
      };
    }
    return origSend(m);
  };
  try {
    Dev.renderDeviceDialog({ dev: htDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
    await new Promise((r) => setTimeout(r, 20));
    const htHtml = Dev.renderDeviceDialog({ dev: htDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
    assert.match(htHtml, /ht-stage/);
    assert.match(htHtml, /ht-chart-card/);
    assert.match(htHtml, /data-fn="ht_range" data-val="24h"/);
    assert.match(htHtml, /data-fn="ht_range" data-val="7d"/);
    assert.match(htHtml, /data-fn="ht_range" data-val="30d"/);
    assert.match(htHtml, /<svg[^>]+ht-svg[^>]*>[\s\S]*<path d="M /);
    assert.doesNotMatch(htHtml, /undefined|NaN|\[object /);
  } finally {
    hass.connection.sendMessagePromise = origSend;
  }

  // Daikin AQ monitor also includes the temp/humidity chart card
  const aqSens = [
    { key: "co2", platform: "sensor", name: "CO2", device_class: "carbon_dioxide", unit: "ppm", entity_id: "sensor.dk_co2" },
    { key: "pm25", platform: "sensor", name: "PM2.5", device_class: "pm25", unit: "µg/m³", entity_id: "sensor.dk_pm25" },
    { key: "temp", platform: "sensor", name: "温度", device_class: "temperature", unit: "°C", entity_id: "sensor.kids_ht_temp" },
    { key: "hum", platform: "sensor", name: "湿度", device_class: "humidity", unit: "%", entity_id: "sensor.kids_ht_hum" },
  ];
  const aqDev = {
    did: "daikin_aq_1", name: "大金空气检测仪", model: "BRY88AB151K", room: "客厅",
    protocol: "esphome", online: true, path: "esphome", entities: aqSens,
  };
  hass.states["sensor.dk_co2"] = { state: "610", attributes: { unit_of_measurement: "ppm" } };
  hass.states["sensor.dk_pm25"] = { state: "14", attributes: { unit_of_measurement: "µg/m³" } };
  const aqHtml = Dev.renderDeviceDialog({ dev: aqDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(aqHtml, /aq-stage/);
  assert.match(aqHtml, /ht-chart-card/);
  assert.doesNotMatch(aqHtml, /undefined|NaN|\[object /);

  // AI sub-tabs, Energy .eng-accts, Migration .mig-sources
  const { render: renderAi } = await import(pathToFileURL(`${dir}/ai-view.js`));
  const { render: renderEnergy } = await import(pathToFileURL(`${dir}/energy-view.js`));
  const { render: renderMigration } = await import(pathToFileURL(`${dir}/migration-view.js`));
  const aiVoiceHtml = renderAi({ data: { st: { enabled: true, actions_enabled: true, devices: [], presets: [], endpoint: "http://127.0.0.1:11434" }, voice: { voice: { enabled: true, targets: [] }, candidates: { media_players: [] } }, rules: [], audit: [], pending: [], models: [], settings: {} }, busy: new Set(), esc: P.esc, icon: P.icon, draft: { ai_tab: "voice" }, lang: "zh", rooms: [] });
  assert.match(aiVoiceHtml, /data-fn="ai_tab"/);
  assert.match(aiVoiceHtml, /form-grid/);
  assert.doesNotMatch(aiVoiceHtml, /undefined|NaN|\[object /);
  const engHtml = renderEnergy({ data: { accounts: [{ id: "a1", provider: "sgcc", label: "主户", ok: true, daily_budget: { used: 0, budget: 2, remaining: 2 } }] }, busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: {}, states: hass.states, panel: el });
  assert.match(engHtml, /eng-accts/);
  assert.doesNotMatch(engHtml, /undefined|NaN|\[object /);
  const migHtml = renderMigration({ data: { status: { scanned: false }, scan: {}, selected: [], conflicts: {}, backups: [] }, busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: {} });
  assert.match(migHtml, /mig-sources/);
  assert.doesNotMatch(migHtml, /undefined|NaN|\[object /);

  // Temp/Humidity edge cases: dual-invalid no-data state, 72°F comfort conversion, and dual-axis async bounds
  hass.states["sensor.kids_ht_temp"] = { state: "unavailable", attributes: { unit_of_measurement: "°C" } };
  hass.states["sensor.kids_ht_hum"] = { state: "unknown", attributes: { unit_of_measurement: "%" } };
  const htNoData = Dev.renderDeviceDialog({ dev: htDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: {}, busy: new Set() });
  assert.match(htNoData, /暂无数据/);
  assert.doesNotMatch(htNoData, /ht-comfort[^>]*>[\s\S]*舒适/);

  hass.states["sensor.kids_ht_temp"] = { state: "72", attributes: { unit_of_measurement: "°F" } };
  hass.states["sensor.kids_ht_hum"] = { state: "50", attributes: { unit_of_measurement: "%" } };
  const htFahr = Dev.renderDeviceDialog({ dev: htDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: { ht_metric: "temp" }, busy: new Set() });
  assert.match(htFahr, /ht-comfort[\s\S]*舒适/);
  assert.match(htFahr, /pill ok">舒适</);
  assert.doesNotMatch(htFahr, /偏热|过热/);

  const asyncDev = { ...htDev, did: "ht_async_bounds" };
  hass.connection.sendMessagePromise = async (m) => {
    if (m.type === "history/history_during_period") {
      return {
        "sensor.kids_ht_temp": [
          { s: "22.0", lu: nowSec - 7200 },
          { s: "23.0", lu: nowSec - 3600 },
        ],
        "sensor.kids_ht_hum": [
          { s: "45", lu: nowSec - 1800 },
          { s: "55", lu: nowSec },
        ],
      };
    }
    return origSend(m);
  };
  try {
    Dev.renderDeviceDialog({ dev: asyncDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: { ht_metric: "both" }, busy: new Set() });
    await new Promise((r) => setTimeout(r, 20));
    const asyncHtml = Dev.renderDeviceDialog({ dev: asyncDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "sensors", draft: { ht_metric: "both" }, busy: new Set() });
    const svgMatch = asyncHtml.match(/<svg[^>]+class="ht-svg"[\s\S]*?<\/svg>/);
    assert.ok(svgMatch, "expected dual-axis ht-svg");
    const svg = svgMatch[0];
    for (const m of svg.matchAll(/\sd="([^"]+)"/g)) {
      const nums = m[1].match(/-?\d+(?:\.\d+)?/g) || [];
      for (let i = 0; i + 1 < nums.length; i += 2) {
        const x = Number(nums[i]);
        assert.ok(x >= 37.9 && x <= 466.1, `SVG path X coordinate ${x} out of [38, 466] in ${m[1]}`);
      }
    }
    for (const m of svg.matchAll(/\scx="([^"]+)"/g)) {
      const x = Number(m[1]);
      assert.ok(x === 0 || (x >= 37.9 && x <= 466.1), `SVG circle cx ${x} out of [38, 466]`);
    }
  } finally {
    hass.connection.sendMessagePromise = origSend;
  }

  // Figma UI sync: word-boundary entIcon (no chu_fang->fan), 2x2 hero strip, collapsed Energy rate-limit, AI meta-grid
  const spyIcon = (ic, sz = 16, cls = "") => `<svg data-ic="${ic}" data-cls="${cls}" width="${sz}" height="${sz}"></svg>`;
  const stripDev = {
    did: "strip_chu_fang", name: "冰箱洗碗机插线板", model: "esp12e", room: "厨房",
    protocol: "esphome", online: true, path: "esphome",
    entities: [
      { key: "chu_fang_a1_kai_guan", platform: "switch", name: "总电源", entity_id: "switch.chu_fang_a1", primary: true, control: true, cur_val: "on" },
      { key: "chu_fang_b1_gong_lu", platform: "sensor", name: "功率", device_class: "power", unit: "W", cur_val: "8.78" },
      { key: "chu_fang_c1_yong_dian", platform: "sensor", name: "本次用电量", device_class: "energy", unit: "kWh", cur_val: "0.11" },
      { key: "chu_fang_c2_shang_ci", platform: "sensor", name: "上次用电量", device_class: "energy", unit: "kWh", cur_val: "0.0" },
      { key: "chu_fang_c3_jin_ri", platform: "sensor", name: "今日用电量", device_class: "energy", unit: "kWh", cur_val: "2.07" },
    ],
  };
  const stripHtml = Dev.renderDeviceDialog({ dev: stripDev, panel: el, esc: P.esc, icon: spyIcon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "control", draft: {}, busy: new Set() });
  assert.match(stripHtml, /mi-metric-strip cols2/);
  assert.match(stripHtml, /mi-metric pri/);
  assert.doesNotMatch(stripHtml, /data-ic="fan"/);
  assert.match(stripHtml, /data-ic="flash"/);

  const engBudgetHtml = renderEnergy({
    data: {
      accounts: [{ id: "a1", provider: "sgcc", label: "主户", ok: true, daily_budget: { used: 2, budget: 2, remaining: 0 } }],
      daily_budget: { used: 2, budget: 2, remaining: 0 },
      last_error: "daily login budget exhausted (2/2)",
    },
    busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: {}, states: hass.states, panel: el,
  });
  assert.match(engBudgetHtml, /今日登录次数已达上限 \(2\/2\)/);
  assert.doesNotMatch(engBudgetHtml, /<details class="eng-fold" open>/);

  const aiCtrlHtml = renderAi({
    data: {
      st: { enabled: true, actions_enabled: true, endpoint: "http://127.0.0.1:8092/v1", protocol: "openai", model: "gpt6_2_astra", devices: [], presets: [{ id: "custom", base_url: "http://127.0.0.1:8092/v1", name: { zh: "本地" } }] },
      voice: { voice: { enabled: false, targets: [] }, candidates: { media_players: [] } },
      rules: [], audit: [], pending: [], models: ["gpt6_2_astra"], settings: {},
    },
    busy: new Set(), esc: P.esc, icon: P.icon, draft: { ai_tab: "ctrl" }, lang: "zh", rooms: [],
  });
  assert.match(aiCtrlHtml, /ai-meta-grid/);
  assert.match(aiCtrlHtml, /ai-presets/);

  // #106: multi-home Haier AC moves out of "未归属" on room match or explicit home selection
  const origDevs = el._s.devices;
  const origRooms = el._s.rooms;
  const origHomeFilter = el._s.home;
  const origLazyDraft = el._s.lazyDraft;
  const origWs = hass.connection.sendMessagePromise;
  const haierDev = {
    did: "haier:aabbccddeeff",
    name: "海尔空调",
    model: "haier.ac.kfr35",
    protocol: "haier",
    room: null,
    online: true,
    paths: [{ name: "haier", kind: "haier", available: true, p50_ms: 12 }],
    entities: [{ entity_id: "climate.haier_ac", platform: "climate", name: "海尔空调", primary: true, control: true, cur_val: "cool" }],
  };
  el._setDevices({
    devices: [
      { did: "mi_a1", name: "主卧灯", home: "HomeA", room: "MasterBedroom", model: "yeelink.light.v1", protocol: "cloud_http", online: true, paths: [], entities: [] },
      { did: "mi_a2", name: "客厅灯A", home: "HomeA", room: "LivingRoom", model: "yeelink.light.v1", protocol: "cloud_http", online: true, paths: [], entities: [] },
      { did: "mi_b1", name: "客厅灯B", home: "HomeB", room: "LivingRoom", model: "yeelink.light.v1", protocol: "cloud_http", online: true, paths: [], entities: [] },
      haierDev,
    ],
    rooms: ["LivingRoom", "MasterBedroom"],
  });
  el._s.home = "-";
  const haierSetHtml = Dev.renderDeviceDialog({ dev: haierDev, panel: el, esc: P.esc, icon: P.icon, sparkline: P.sparkline, localityOf: P.localityOf, deviceType: P.deviceType, deviceIcon: P.deviceIcon, KIND_ICONS: P.KIND_ICONS, lang: "zh", tab: "link", draft: {}, busy: new Set() });
  assert.match(haierSetHtml, /data-bind="lazy\.device\.edit_home"/);
  const ws106 = [];
  hass.connection.sendMessagePromise = async (m) => {
    ws106.push(m);
    if (m.type === "config/device_registry/list") return [{ id: "reg_haier_1", identifiers: [["unihome", "haier:aabbccddeeff"]] }];
    if (m.type === "config/area_registry/list") return [{ area_id: "ar_master", name: "MasterBedroom" }, { area_id: "ar_living", name: "LivingRoom" }];
    if (m.type === "unihome/device_home_set") return { ok: true, did: m.did, home: m.home || null };
    return { ok: true };
  };
  try {
    el._s.lazyDraft = { device: { edit_name: "海尔空调", edit_room: "MasterBedroom" } };
    await Dev.handleAction({ fn: "save_general", ds: { did: "haier:aabbccddeeff" }, panel: el });
    assert.equal(haierDev.room, "MasterBedroom");
    assert.equal(haierDev.home, "HomeA");
    assert.equal(el._s.home, "HomeA");

    el._s.lazyDraft = { device: { edit_name: "海尔空调", edit_room: "LivingRoom", edit_home: "HomeB" } };
    await Dev.handleAction({ fn: "save_general", ds: { did: "haier:aabbccddeeff" }, panel: el });
    assert.equal(haierDev.room, "LivingRoom");
    assert.equal(haierDev.home, "HomeB");
    assert.ok(ws106.some((m) => m.type === "unihome/device_home_set" && m.did === "haier:aabbccddeeff" && m.home === "HomeB"));
  } finally {
    hass.connection.sendMessagePromise = origWs;
    el._setDevices({ devices: origDevs, rooms: origRooms });
    el._s.home = origHomeFilter;
    el._s.lazyDraft = origLazyDraft;
  }

  // Ecosystems UI polish: backup proxy roles, 2-col ESPHome metrics, single-line proto cards, compact video cards
  const ecoMod = await import(pathToFileURL(`${dir}/ecosystems-view.js`));
  const ecoNodesHtml = ecoMod.renderEcosystems({
    ecoTab: "esphome", lang: "zh", icon: P.icon, esc: P.esc, busy: new Set(), draft: {},
    data: {
      counts: { esphome: 2, esphome_connected: 2 },
      esphome: {
        enabled: true, persistent: true, yaml_dir: "", idle_ttl_s: 120,
        nodes: [
          {
            node_id: "dk3", name: "dk3", friendly_name: "大金空气检测仪 3", host: "10.0.0.40", port: 6053,
            connected: true, bluetooth_proxy_feature_flags: 7, ble_proxy_capable: true,
            supports_mesh_service: true, ble_slots_free: 2, mesh_role: "follower",
            metrics: { co2: { name: "CO₂", value: 971, unit: "ppm" }, aqi: { name: "AQI", value: 9, unit: "" }, tvoc: { name: "TVOC", value: 54, unit: "ppb" }, pm25: { name: "PM2.5", value: 6, unit: "µg/m³" } },
          },
          {
            node_id: "esp_sec", name: "esp_sec", friendly_name: "走廊节点", host: "10.0.0.42", port: 6053,
            connected: true, bluetooth_proxy_feature_flags: 7, ble_proxy_capable: true, ble_slots_free: 3, mesh_role: "secondary",
          },
        ],
      },
      mesh_pool: { available: true, connected: true, proxy_count: 2, proxies: [] },
    },
  });
  assert.match(ecoNodesHtml, /备代理 · 协作/);
  assert.match(ecoNodesHtml, />备代理</);
  assert.match(ecoNodesHtml, /eco-node-metrics/);

  const ecoProtoHtml = ecoMod.renderEcosystems({
    ecoTab: "protocols", lang: "zh", icon: P.icon, esc: P.esc, busy: new Set(), draft: {},
    data: {
      counts: { zigbee: 0, aqara: 1 },
      protocols: {
        zigbee: { id: "zigbee", enabled: true, ha_detected: false, ha_entries: [], config: {}, hints: {}, devices: [], device_count: 0 },
        aqara: { id: "aqara", enabled: true, ha_detected: true, ha_entries: [{ domain: "aqara_gateway", title: "G2H-2" }], config: {}, hints: {}, devices: [{ name: "Hub", brand: "Aqara", entity_count: 1 }], device_count: 1 },
      },
    },
  });
  assert.match(ecoProtoHtml, /eco-proto-card/);
  assert.match(ecoProtoHtml, /eco-hd-ctl/);
  assert.match(ecoProtoHtml, /eco-proto-summary/);

  const ecoVidHtml = ecoMod.renderEcosystems({
    ecoTab: "cameras", lang: "zh", icon: P.icon, esc: P.esc, busy: new Set(), draft: {},
    data: {
      counts: { cameras: 1 },
      video: { enabled: true, engine_running: false, engine_rss_mb: 0, active_streams: 0, p2p: { ready: true }, sources: [] },
      cameras: [{
        entity_id: "camera.cateye", name: "智能猫眼", domain: "unihome", state: "idle", model: "loock.cateye.v02",
        entities: [
          { entity_id: "sensor.cat_bat", domain: "sensor", name: "电池电量", state: "79", unit: "%" },
          { entity_id: "sensor.cat_sens", domain: "sensor", name: "移动侦测侦测灵敏度", state: "中" },
          { entity_id: "sensor.cat_mov", domain: "sensor", name: "移动侦测", state: "on" },
          { entity_id: "sensor.cat_night", domain: "sensor", name: "夜视功能", state: "auto" },
          { entity_id: "sensor.cat_wdr", domain: "sensor", name: "宽动态范围模式", state: "on" },
          { entity_id: "sensor.cat_distort", domain: "sensor", name: "图像畸变矫正", state: "on" },
        ],
      }],
    },
  });
  assert.match(ecoVidHtml, /cam-stat-chips/);
  assert.match(ecoVidHtml, /设备状态与参数 \(6\)/);
  assert.match(ecoVidHtml, /移动侦测灵敏度/);
  assert.doesNotMatch(ecoVidHtml, /移动侦测侦测灵敏度/);
}

console.log("panel smoke ok");
