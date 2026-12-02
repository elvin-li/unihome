// Node smoke test for the panel: pure helpers + every page renders with fake data.
// Run: node --import ./dom_shim.mjs panel_smoke.mjs <frontend dir>
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";

const dir = process.argv[2];
const P = await import(pathToFileURL(`${dir}/unihome-panel.js`));
const { MDI } = await import(pathToFileURL(`${dir}/mdi-icons.js`));
const { STR, pickLang, strings, LANGS } = await import(pathToFileURL(`${dir}/i18n.js`));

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
const used = new Set([...src.matchAll(/icon\(\s*"([a-z0-9-]+)"/g)].map((m) => m[1]));
for (const m of src.matchAll(/\["[a-z]+", "([a-z0-9-]+)"\]/g)) used.add(m[1]);
for (const map of [P.TYPE_ICONS, P.CLASS_ICONS, P.KIND_ICONS]) for (const v of Object.values(map)) used.add(v);
for (const n of used) assert.ok(MDI[n], `missing mdi icon ${n}`);
// every t.key used exists
for (const m of src.matchAll(/\bt\.([a-z_0-9]+)/g)) assert.ok(m[1] in STR.zh, `missing string ${m[1]}`);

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
assert.match(el._p_devices(), /title="已手动固定到 xiaomihub\n尝试顺序: xiaomihub → cloud_http"/);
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
assert.equal(P.localityOf({ path: "miio_lan", kind: "miio_lan" }), "local");
assert.equal(P.localityOf({}), "none");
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
const engHtml = Eng.render({
  data: {
    enabled: true, account_masked: "***9999", has_password: true, tariff_override: "fj_resident_tou",
    daily_budget: { used: 0, budget: 2, remaining: 2 }, fresh_hours: 8, last_sync_at: 1700000000, last_error: "",
    accounts: [{ tag: "···1234", org_name: "<b>x</b>", balance: 12.34, last_day_usage: 5.2, last_day_date: "2026-12-01",
      month: { tariff: "T", usage: 100, cost: 50, projected_usage: 200, projected_cost: 100, tier_name: "第一档" },
      statistic_usage_id: "sgcc:electricity_usage_1234", statistic_cost_id: "sgcc:electricity_cost_1234" }],
  },
  busy: new Set(), esc: P.esc, icon: P.icon, lang: "zh", draft: null,
});
assert.match(engHtml, /electricity_usage_1234/);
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
console.log("panel smoke ok");
