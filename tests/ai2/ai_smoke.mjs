// Node smoke test for the AI page (lane ai2): render in all 13 languages, every action sends the
// right websocket command with the right arguments, device names and model text are escaped.
// Run: node --import ../panel/dom_shim.mjs ai_smoke.mjs <frontend dir>
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { readFileSync } from "node:fs";

const dir = process.argv[2];
const P = await import(pathToFileURL(`${dir}/unihome-panel.js`));
const A = await import(pathToFileURL(`${dir}/ai-view.js`));
const aiI18n = await import(pathToFileURL(`${dir}/ai-i18n.js`));
const { AI_STR } = aiI18n;
const { STR, loadAllLangs } = await import(pathToFileURL(`${dir}/i18n.js`));
const { MDI } = await import(pathToFileURL(`${dir}/mdi-icons.js`));
await loadAllLangs();
if (typeof aiI18n.loadAllAiLangs === "function") await aiI18n.loadAllAiLangs();
else if (typeof aiI18n.loadAllLangs === "function") await aiI18n.loadAllLangs();
else if (typeof aiI18n.loadAiLang === "function") await Promise.all(["de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant"].map((l) => aiI18n.loadAiLang(l)));
else if (typeof aiI18n.loadLang === "function") await Promise.all(["de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant"].map((l) => aiI18n.loadLang(l)));

// ---- strings: 13 languages, same keys, no empty text, own translations
const LANGS = ["de", "en", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh", "zh-Hant"];
assert.deepEqual(Object.keys(AI_STR).sort(), LANGS);
const enKeys = Object.keys(AI_STR.en).sort();
for (const l of LANGS) {
  assert.deepEqual(Object.keys(AI_STR[l]).sort(), enKeys, `ai strings: keys of ${l}`);
  for (const k of enKeys) assert.ok(typeof AI_STR[l][k] === "string" && AI_STR[l][k].trim(), `${l}.${k} empty`);
  assert.equal(String(AI_STR[l].day_names).split(",").length, 7, `${l}.day_names`);
  if (l !== "en") for (const k of ["hint", "privacy", "dev_hint", "risky_note", "rules_hint"]) assert.notEqual(AI_STR[l][k], AI_STR.en[k], `${l}.${k} untranslated`);
  assert.ok(STR[l].nav_ai, `nav_ai in ${l}`);
}
for (const r of A.RISKS) assert.ok(AI_STR.en["risk_" + r], `risk class ${r} has a label`);
// every icon the page uses exists; every string key it reads exists
const src = readFileSync(`${dir}/ai-view.js`, "utf8");
for (const m of src.matchAll(/icon\(\s*"([a-z0-9-]+)"/g)) assert.ok(MDI[m[1]], `missing mdi icon ${m[1]}`);
for (const m of src.matchAll(/\besc\(s\.([a-z_]+)\)/g)) assert.ok(m[1] in AI_STR.en, `missing ai string ${m[1]}`);

// ---- fake hass: every message is recorded; replies are canned
const EVIL = '<img src=x onerror="alert(1)">';
const sent = [];
const allSent = [];
const STATUS = {
  enabled: true, actions_enabled: true, endpoint: "http://127.0.0.1:8092/v1", model: `m${EVIL}`, protocol: "openai", detected: true, key_set: false,
  presets: [{ id: "ollama", name: { en: "Ollama", zh: "Ollama" }, base_url: "http://127.0.0.1:11434", protocol: "ollama", default_model: "qwen2.5:7b" }],
  allowed: ["1"], steward: { enabled: false, interval_s: 900, last: { answer: `steward ${EVIL}`, error: null, done: 0, pending: 0 } },
  rules: 1, pending: 1, privacy: {},
  devices: [
    { did: "1", name: `Lamp ${EVIL}`, allowed: true, risk: null, has_spec: true },
    { did: "2", name: `Lock ${EVIL}`, allowed: false, risk: "lock", has_spec: true },
    { did: "3", name: "Kettle", allowed: false, risk: "cooking", has_spec: true },
    { did: "4", name: "NoSpec", allowed: false, risk: null, has_spec: false },
  ],
  rule_list: [
    { id: "r1", text: `when hot ${EVIL}`, status: "pending", error: "", summary: `fan on ${EVIL}`, name: `Rule ${EVIL}`,
      triggers: [{ type: "state", device: "1", prop: "sensor.temperature", op: "gt", value: 28 }, { type: "time", at: "07:30", days: [0, 1, 2, 3, 4] }, { type: "interval", minutes: 15 }],
      conditions: [{ type: "time", after: "18:00", before: "23:30" }, { type: "state", device: "1", prop: "light.on", op: "eq", value: false }],
      actions: [{ device: "1", prop: "light.on", value: true }, { device: "1", action: "light.toggle", args: [] }], cooldown_s: 60, max_per_hour: 6, runs_last_hour: 0, last_run: null, skipped: "" },
    { id: "r2", text: "night", status: "enabled", error: "", name: "Night", triggers: [{ type: "time", at: "22:00", days: [0, 1, 2, 3, 4, 5, 6] }],
      conditions: [], actions: [{ device: "1", prop: "light.on", value: false }], cooldown_s: 60, max_per_hour: 6, runs_last_hour: 2, last_run: 1764560000, skipped: "" },
  ],
  pending_list: [{ plan_id: "p1", reason: `lock it ${EVIL}`, expires_in: 540, steps: [{ did: "2", device: "d2", name: `Lock ${EVIL}`, kind: "set", target: "lock.locked", value: true, needs_confirm: true, risk: "lock" }] }],
};
const AUDIT = [
  { ts: 1764560100, batch: 7, source: "panel", did: "1", name: `Lamp ${EVIL}`, kind: "set", target: "light.on", value: false, before: true, after: false, ok: true, error: "", reason: "r", undone: false, risk: null },
  { ts: 1764560000, batch: 6, source: "rule", did: "1", name: "Lamp", kind: "set", target: "light.on", value: true, before: false, after: true, ok: false, error: `err ${EVIL}`, reason: "r", undone: false, risk: null },
];
const PLAN = {
  plan_id: "pv1", error: null, answer: "", batch: null, done: [], skipped: [], pending_confirm: [],
  plan: { reply: `sure ${EVIL}`, reason: "x",
    steps: [{ did: "1", device: "d1", name: `Lamp ${EVIL}`, kind: "set", target: "light.on", value: false, needs_confirm: false },
            { did: "2", device: "d2", name: `Lock ${EVIL}`, kind: "set", target: "lock.locked", value: true, needs_confirm: true, risk: "lock" }],
    rejected: [{ index: 2, reason: `not allowed ${EVIL}`, device: `x${EVIL}` }] },
};
const VOICE = {
  voice: { enabled: false, mode: "first", speak_answers: true, speak_alerts: true, tts_entity: "", quiet: { from: "", to: "" }, targets: [{ kind: "media_player", id: "media_player.ke_ting", name: `Pod ${EVIL}` }] },
  candidates: {
    media_players: [{ id: "media_player.ke_ting", name: `Pod ${EVIL}`, via: "apple_tv", state: "idle" }, { id: "media_player.nest_hub", name: "Nest Hub", via: "cast", state: "idle" }],
    xiaoai: [{ did: "sp1", name: `Mi ${EVIL}` }], tts: ["tts.edge_tts", `tts.x${EVIL}`] },
  last: null,
  pipeline: { agent: "conversation.unihome_ai", available: true, exists: false, id: null, prefer_local_intents: false, name: "" },
  stt: { enabled: false, base_url: "", api_key: "", key_set: false, model: "", language: "", prompt: "" },
  tts: { enabled: false, base_url: "", api_key: "", key_set: false, model: "", voice: "", response_format: "mp3", speed: 1.0, strip_emoji: true },
  task: { enabled: false, base_url: "", api_key: "", key_set: false, protocol: "auto", model: "", temperature: 0.2, max_tokens: 1024, image_base_url: "", image_api_key: "", image_key_set: false, image_model: "" },
  task_supported: true,
};
const PIPE = { action: "create", id: "p1", name: `UniHome AI${EVIL}`, warnings: ["stt_language_not_zh"], source: "OPENAI", status: {} };
const VOICE_TEST = { ok: false, skipped: "", method: "", tts_ms: 0, play_ms: 0, error: `tts_failed${EVIL}`, hint: "", attempts: [{ kind: "media_player", id: "media_player.ke_ting", ok: false, method: "", error: `tts_failed${EVIL}` }] };
const VOICE_AUDIT = {
  duplicate_names_in_room: [],
  placeholder_names: [],
  room_prefix_aliases: [{ room: "Living", name: `Living Lamp ${EVIL}`, suggested_alias: "Lamp", entity_id: "light.living_lamp", aliases: [], already_aliased: false }],
  generic_gang_entities: { count: 0, sample: [] },
  homekit_budget: { included_devices: 4, primary_entities: 4, over_150_bridge_limit: false },
  alias_fixes: [{ entity_id: "light.living_lamp", room: "Living", name: `Living Lamp ${EVIL}`, suggested_alias: "Lamp", aliases: [], already_aliased: false }],
  entities: [{ entity_id: "light.living_lamp", room: "Living", name: `Living Lamp ${EVIL}`, label: "Light", platform: "light", aliases: [] }],
};
const reply = (m) => {
  switch (m.type) {
    case P.WS.AI_VOICE_GET: return JSON.parse(JSON.stringify(VOICE));
    case P.WS.AI_VOICE_SET: {
      if (m.voice) VOICE.voice = { ...VOICE.voice, ...m.voice };
      if (m.stt) VOICE.stt = { ...VOICE.stt, ...m.stt };
      if (m.tts) VOICE.tts = { ...VOICE.tts, ...m.tts };
      if (m.task) VOICE.task = { ...VOICE.task, ...m.task };
      return JSON.parse(JSON.stringify(VOICE));
    }
    case P.WS.AI_VOICE_TEST: return JSON.parse(JSON.stringify(VOICE_TEST));
    case P.WS.AI_PIPELINE_CREATE: VOICE.pipeline = { ...VOICE.pipeline, exists: true, id: "p1", prefer_local_intents: true, name: "UniHome AI" }; return JSON.parse(JSON.stringify(PIPE));
    case "unihome/ai_voice_audit": return JSON.parse(JSON.stringify(VOICE_AUDIT));
    case "unihome/ai_voice_fix": return { applied: 1, count: 1, updated: [{ entity_id: "light.living_lamp", alias: "Lamp", aliases: ["Lamp"] }], skipped: [], audit: JSON.parse(JSON.stringify(VOICE_AUDIT)) };
    case "unihome/ai_shortcut_recipes": return {
      room: m.room || "Living",
      speaker: m.speaker || "media_player.ke_ting",
      iphone_assist: { pipeline: "UniHome AI", steps: ["Open Apple Shortcuts"] },
      homepod_personal_request: { service: "unihome.ai_command", payload: { text: "{{text}}", area: m.room || "Living", speaker: m.speaker || "media_player.ke_ting" }, json: "{}", steps: ["Dictate Text"] },
      homekit_local_yaml: "script:\n  unihome_voice_command:\n    alias: UniHome",
    };
    case P.WS.AI_STATUS: return JSON.parse(JSON.stringify(STATUS));
    case P.WS.AI_AUDIT: return { audit: JSON.parse(JSON.stringify(AUDIT)) };
    case P.WS.AI_SETTINGS_GET: case P.WS.AI_SETTINGS_SET: return { options: { ai_enabled: true, ai_steward: false, ai_model: "" }, schema: [], privacy: {} };
    case P.WS.AI_DETECT: return { found: { base_url: "http://127.0.0.1:8092/v1", models: ["a"] } };
    case P.WS.AI_MODELS: return { models: ["a", `b${EVIL}`], model: "a" };
    case P.WS.AI_ALLOW: {
      const ds = new Set(Array.isArray(m.dids) ? m.dids : [m.did]);
      let cur = (STATUS.allowed || []).filter((d) => !ds.has(d));
      if (m.allowed) cur = [...cur, ...ds];
      STATUS.allowed = cur;
      return { allowed: cur };
    }
    case P.WS.AI_PLAN: return JSON.parse(JSON.stringify(PLAN));
    case P.WS.AI_RUN: return { batch: 8, done: [PLAN.plan.steps[0]], skipped: [{ ...PLAN.plan.steps[1], why: `AI never unlocks a lock ${EVIL}` }] };
    case P.WS.AI_DISCARD: return { discarded: true };
    case P.WS.AI_UNDO: return { batch: 9, done: [AUDIT[0]], skipped: [] };
    case P.WS.AI_STOP: return { actions_enabled: false };
    case P.WS.AI_RULES: return { rules: STATUS.rule_list };
    case P.WS.AI_RULE_COMPILE: return { rule: STATUS.rule_list[0] };
    case P.WS.AI_RULE_APPROVE: case P.WS.AI_RULE_DISABLE: case P.WS.AI_RULE_DELETE: return { rule: null, rules: STATUS.rule_list.slice(1) };
    default: return {};
  }
};
const hass = {
  language: "en", states: {},
  connection: { sendMessagePromise: async (m) => { sent.push(m); allSent.push(m); return reply(m); }, subscribeMessage: async () => () => {} },
  callService: async () => { throw new Error("the AI page must not call HA services"); },
};
const el = new P.UniHomePanel();
el._hass = hass;
el._s.status = { counts: {}, transports: [], cloud: {}, hubs: {} };
el._setDevices({ devices: [
  { did: "1", name: "Lamp", room: `Living ${EVIL}`, entities: [] },
  { did: "2", name: "Lock", room: "Hall", entities: [] },
  { did: "3", name: "Kettle", room: "Hall", entities: [] },
], rooms: [] });
el._mods = { ...(el._mods || {}), ai: A };

// ---- routes and nav
assert.equal(P.viewFromPath("/ai"), "ai");
el._go("ai", false);
assert.equal(el._view, "ai");
// before data arrives the page shows the loading state
assert.match(el._p_ai(), /spin/);
await new Promise((r) => setTimeout(r, 20));
// opening the page loads status, audit and the AI settings, nothing else
assert.deepEqual(sent.map((m) => m.type).sort(), [P.WS.AI_AUDIT, P.WS.AI_SETTINGS_GET, P.WS.AI_STATUS, P.WS.AI_VOICE_GET].sort());
assert.equal(sent.find((m) => m.type === P.WS.AI_AUDIT).limit, 50);

// ---- render in every language
for (const lang of LANGS) {
  el._s.langPref = lang;
  const html = el._p_ai();
  assert.ok(html.length > 1000, lang);
  assert.doesNotMatch(html, /undefined|NaN|\[object /, `ai/${lang} leaks undefined/NaN`);
  assert.doesNotMatch(html, /<img src=x/, `ai/${lang} does not escape`);
  assert.ok(html.includes("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"), `ai/${lang} shows the escaped name`);
  assert.ok(html.includes(AI_STR[lang].allow), `ai/${lang}: allow switch label`);
  assert.ok(html.includes(AI_STR[lang].risk_lock) && html.includes(AI_STR[lang].risk_cooking), `ai/${lang}: risk classes shown`);
}
el._s.langPref = "en";
{
  const html = el._p_ai();
  // grouped by room, risky rows marked, a device without spec cannot be switched on
  assert.match(html, /<section class="ai-room"><h3>Hall<\/h3>/);
  assert.match(html, /<section class="ai-room"><h3>Living &lt;img/);
  assert.match(html, /<section class="ai-room"><h3>No room<\/h3>/);
  assert.equal((html.match(/class="row ai-dev risky"/g) || []).length, 2);
  assert.match(html, /data-fn="allow" data-did="4"[^>]*disabled/);
  assert.match(html, /data-fn="allow" data-did="1"[^>]*checked/);
  // status
  assert.ok(html.includes("<code>http://127.0.0.1:8092/v1</code>"));
  assert.ok(html.includes(AI_STR.en.privacy));
  assert.match(html, /data-fn="stop"/);
  // compiled rule: triggers, conditions, actions in words; approve for pending, pause for enabled
  assert.ok(html.includes("sensor.temperature &gt; 28"));
  assert.ok(html.includes("at 07:30 (Mon Tue Wed Thu Fri)"));
  assert.ok(html.includes("at 22:00 (every day)"));
  assert.ok(html.includes("every 15 min"));
  assert.ok(html.includes("18:00–23:30"));
  assert.ok(html.includes("light.on → On"));
  assert.ok(html.includes("light.toggle()"));
  assert.match(html, /data-fn="rule_approve" data-rid="r1"/);
  assert.doesNotMatch(html, /data-fn="rule_approve" data-rid="r2"/);
  assert.match(html, /data-fn="rule_disable" data-rid="r2"/);
  assert.match(html, /data-fn="rule_delete" data-rid="r1"/);
  // pending confirm with time left
  assert.match(html, /data-fn="p_confirm" data-pid="p1"/);
  assert.match(html, /data-fn="p_reject" data-pid="p1"/);
  assert.ok(html.includes("9 min left"));
  // audit: undo only for undoable batches
  assert.match(html, /data-fn="undo" data-batch="7"/);
  assert.doesNotMatch(html, /data-batch="6"/);
  // the preview button stays off until there is text
  assert.match(html, /data-fn="preview" disabled/);
  // spoken answers card: off by default, one chosen speaker with its integration, escaped names
  assert.ok(html.includes(AI_STR.en.v_title) && html.includes(AI_STR.en.v_hint));
  assert.match(html, /data-fn="v_enable"(?![^>]*checked)/);
  assert.match(html, /data-fn="v_answers"[^>]*checked/);
  assert.match(html, /data-fn="v_up" data-id="media_player.ke_ting"[^>]*disabled/);
  assert.match(html, /data-fn="v_down" data-id="media_player.ke_ting"[^>]*disabled/);
  assert.match(html, /data-fn="v_test" data-id="media_player.ke_ting"/);
  assert.ok(html.includes("<span class=\"pill\">apple_tv</span>"));
  assert.ok(html.includes("Pod &lt;img"));
  // candidates already chosen are not offered again
  assert.doesNotMatch(html, /<option value="media_player.ke_ting">/);
  assert.match(html, /<option value="media_player.nest_hub">Nest Hub \(cast\)<\/option>/);
  assert.match(html, /<option value="sp1">Mi &lt;img/);
  assert.ok(html.includes("tts.x&lt;img"));
  assert.doesNotMatch(html, /<img src=x/);
  // the pipeline card: not created yet, one button
  assert.ok(html.includes(AI_STR.en.p_title) && html.includes(AI_STR.en.p_missing) && html.includes(AI_STR.en.p_guide));
  assert.match(html, /data-fn="p_create"/);
  assert.doesNotMatch(html, /data-fn="p_create" disabled/);
}

// ---- every action sends the right websocket command
const fake = (fn, extra = {}, props = {}) => ({ dataset: { mod: "ai", fn, ...extra }, ...props });
async function act(fn, extra, props) {
  const n = sent.length;
  await el._act("lazy", fake(fn, extra, props));
  return sent.slice(n);
}
const types = (ms) => ms.map((m) => m.type);
const toasts = [];
el._toast = (m) => toasts.push(m);

let ms = await act("enable", {}, { checked: false });
assert.deepEqual(ms[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_enabled: false } });
ms = await act("steward", {}, { checked: true });
assert.deepEqual(ms[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_steward: true } });
ms = await act("resume");
assert.deepEqual(ms[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_actions_enabled: true } });
ms = await act("model", {}, { value: "b" });
assert.deepEqual(ms[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_model: "b" } });
ms = await act("preset", {}, { value: "ollama" });
assert.deepEqual(ms[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_base_url: "http://127.0.0.1:11434", ai_protocol: "ollama", ai_model: "qwen2.5:7b" } });
ms = await act("stop");
assert.deepEqual(ms[0], { type: P.WS.AI_STOP });
assert.ok(types(ms).includes(P.WS.AI_STATUS), "stop refreshes the status");
ms = await act("detect");
assert.deepEqual(ms[0], { type: P.WS.AI_DETECT });
ms = await act("models");
assert.deepEqual(ms, [{ type: P.WS.AI_MODELS }]);
assert.match(el._p_ai(), /<option value="b&lt;img/);
ms = await act("allow", { did: "3" }, { checked: true });
assert.deepEqual(ms, [{ type: P.WS.AI_ALLOW, did: "3", allowed: true }]);
assert.equal(el._s.ai.st.devices.find((d) => d.did === "3").allowed, true);
ms = await act("allow", { did: "1" }, { checked: false });
assert.deepEqual(ms, [{ type: P.WS.AI_ALLOW, did: "1", allowed: false }]);
// bulk select all skips devices without spec ("4") and clear all empties allowed
assert.match(el._p_ai(), /data-fn="allow_all" data-on="1"/);
assert.match(el._p_ai(), /data-fn="allow_all" data-on="0"/);
ms = await act("allow_all", { on: "1" });
assert.deepEqual(ms, [{ type: P.WS.AI_ALLOW, dids: ["1", "2", "3"], allowed: true }]);
assert.deepEqual(el._s.ai.st.devices.filter((d) => d.allowed).map((d) => d.did), ["1", "2", "3"]);
ms = await act("allow_all", { on: "0" });
assert.deepEqual(ms, [{ type: P.WS.AI_ALLOW, dids: ["1", "2", "3"], allowed: false }]);
assert.deepEqual(el._s.ai.st.devices.filter((d) => d.allowed), []);
ms = await act("allow", { did: "1" }, { checked: true });
assert.deepEqual(ms, [{ type: P.WS.AI_ALLOW, did: "1", allowed: true }]);

// command: nothing is sent without text; preview -> run
ms = await act("preview");
assert.deepEqual(ms, []);
el._setLazy("lazy.ai.text", "  turn off the lamp  ");
ms = await act("preview");
assert.deepEqual(ms, [{ type: P.WS.AI_PLAN, text: "turn off the lamp", language: "en" }]);
{
  const html = el._p_ai();
  assert.match(html, /data-fn="run"/);
  assert.ok(html.includes(AI_STR.en.risky_note));
  assert.ok(html.includes(AI_STR.en.needs_confirm));
  assert.ok(html.includes("sure &lt;img"));
  assert.ok(html.includes("not allowed &lt;img"));
  assert.doesNotMatch(html, /<img src=x/);
}
ms = await act("run");
assert.deepEqual(ms[0], { type: P.WS.AI_RUN, plan_id: "pv1", confirm: true });
assert.equal(el._s.ai.preview, null);
assert.equal(el._s.lazyDraft.ai.text, "");
assert.ok(el._p_ai().includes("AI never unlocks a lock &lt;img"));
ms = await act("run");
assert.deepEqual(ms, [], "no second run without a new preview");
el._setLazy("lazy.ai.text", "x");
await act("preview");
ms = await act("discard");
assert.deepEqual(ms[0], { type: P.WS.AI_DISCARD, plan_id: "pv1" });
assert.equal(el._s.ai.preview, null);
// a plan error is kept as the last error
sent.length = 0;
const saved = PLAN.error; PLAN.error = "ai_timeout";
el._setLazy("lazy.ai.text", "x");
await act("preview");
PLAN.error = saved;
assert.equal(el._s.ai.lastErr, "ai_timeout");
assert.ok(el._p_ai().includes("ai_timeout"));

// pending confirms
ms = await act("p_confirm", { pid: "p1" });
assert.deepEqual(ms[0], { type: P.WS.AI_RUN, plan_id: "p1", confirm: true });
ms = await act("p_reject", { pid: "p1" });
assert.deepEqual(ms[0], { type: P.WS.AI_DISCARD, plan_id: "p1" });

// audit undo: one batch, or the last undoable one
ms = await act("undo", { batch: "7" });
assert.deepEqual(ms[0], { type: P.WS.AI_UNDO, batch: 7 });
ms = await act("undo");
assert.deepEqual(ms[0], { type: P.WS.AI_UNDO });

// rules: compile -> list, approve, pause, delete (asks first)
ms = await act("compile");
assert.deepEqual(ms, []);
el._setLazy("lazy.ai.rule", "when it is hot turn on the fan");
ms = await act("compile");
assert.deepEqual(ms, [{ type: P.WS.AI_RULE_COMPILE, text: "when it is hot turn on the fan", language: "en" }, { type: P.WS.AI_RULES }]);
ms = await act("rule_approve", { rid: "r1" });
assert.deepEqual(ms, [{ type: P.WS.AI_RULE_APPROVE, rule_id: "r1" }]);
ms = await act("rule_disable", { rid: "r2" });
assert.deepEqual(ms, [{ type: P.WS.AI_RULE_DISABLE, rule_id: "r2" }]);
const conf = globalThis.window.confirm;
globalThis.window.confirm = () => false;
ms = await act("rule_delete", { rid: "r1" });
assert.deepEqual(ms, [], "delete asks first");
globalThis.window.confirm = () => true;
ms = await act("rule_delete", { rid: "r1" });
assert.deepEqual(ms, [{ type: P.WS.AI_RULE_DELETE, rule_id: "r1" }]);
globalThis.window.confirm = conf;

// spoken answers: every change sends the whole settings object, targets keep their order
ms = await act("v_enable", {}, { checked: true });
assert.equal(ms[0].type, P.WS.AI_VOICE_SET);
assert.equal(ms[0].voice.enabled, true);
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["media_player.ke_ting"]);
ms = await act("v_answers", {}, { checked: false });
assert.equal(ms[0].voice.speak_answers, false);
ms = await act("v_alerts", {}, { checked: false });
assert.equal(ms[0].voice.speak_alerts, false);
ms = await act("v_mode", {}, { value: "all" });
assert.equal(ms[0].voice.mode, "all");
ms = await act("v_tts", {}, { value: "tts.edge_tts" });
assert.equal(ms[0].voice.tts_entity, "tts.edge_tts");
ms = await act("v_add", { kind: "media_player" });
assert.deepEqual(ms, [], "nothing is added without a pick");
el._setLazy("lazy.ai.v_mp", "media_player.nest_hub");
ms = await act("v_add", { kind: "media_player" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["media_player.ke_ting", "media_player.nest_hub"]);
assert.deepEqual(ms[0].voice.targets[1], { kind: "media_player", id: "media_player.nest_hub", name: "Nest Hub" });
assert.equal(el._s.lazyDraft.ai.v_mp, "", "the pick is cleared");
el._setLazy("lazy.ai.v_xa", "sp1");
ms = await act("v_add", { kind: "xiaoai" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.kind + ":" + t.id), ["media_player:media_player.ke_ting", "media_player:media_player.nest_hub", "xiaoai:sp1"]);
ms = await act("v_up", { id: "sp1" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["media_player.ke_ting", "sp1", "media_player.nest_hub"]);
ms = await act("v_down", { id: "media_player.ke_ting" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["sp1", "media_player.ke_ting", "media_player.nest_hub"]);
ms = await act("v_up", { id: "sp1" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["sp1", "media_player.ke_ting", "media_player.nest_hub"], "the first stays first");
ms = await act("v_remove", { id: "media_player.nest_hub" });
assert.deepEqual(ms[0].voice.targets.map((t) => t.id), ["sp1", "media_player.ke_ting"]);
// quiet hours need both ends: a half-filled pair stays in the draft and shows in the page
ms = await act("v_qfrom", {}, { value: "23:00" });
assert.deepEqual(ms, [], "one end alone sends nothing");
assert.match(el._p_ai(), /data-fn="v_qfrom" value="23:00"/);
ms = await act("v_qto", {}, { value: "07:00" });
assert.deepEqual(ms[0].voice.quiet, { from: "23:00", to: "07:00" });
assert.equal(el._s.lazyDraft.ai.qf, undefined, "the draft is cleared once saved");
ms = await act("v_qfrom", {}, { value: "" });
assert.deepEqual(ms, [], "clearing one end waits for the other");
ms = await act("v_qto", {}, { value: "" });
assert.deepEqual(ms[0].voice.quiet, { from: "", to: "" });
// test buttons: one target, or all of them; the result shows next to the speakers
ms = await act("v_test", { id: "media_player.ke_ting" });
assert.deepEqual(ms[0], { type: P.WS.AI_VOICE_TEST, target: "media_player.ke_ting" });
assert.ok(types(ms).includes(P.WS.AI_VOICE_GET));
{
  const html = el._p_ai();
  assert.ok(html.includes("tts_failed&lt;img"), "the failure code is shown, escaped");
  assert.ok(html.includes(AI_STR.en.v_failed));
}
ms = await act("v_test", { id: "" });
assert.deepEqual(ms[0], { type: P.WS.AI_VOICE_TEST });

// one-click voice pipeline: created, then shown as ready with its warnings (escaped)
toasts.length = 0;
ms = await act("p_create");
assert.deepEqual(ms[0], { type: P.WS.AI_PIPELINE_CREATE });
assert.ok(types(ms).includes(P.WS.AI_VOICE_GET), "the status is read again");
assert.ok(toasts.some((t) => t.startsWith(AI_STR.en.p_made + "UniHome AI")));
{
  const html = el._p_ai();
  assert.ok(html.includes(AI_STR.en.p_ready) && html.includes(AI_STR.en.p_local));
  assert.ok(html.includes("stt_language_not_zh") && html.includes(AI_STR.en.p_warn));
}
PIPE.action = "update";
await act("p_create");
assert.ok(toasts.some((t) => t.startsWith(AI_STR.en.p_updated)));
PIPE.action = "create";

// a websocket error becomes the last error and a toast
const orig = hass.connection.sendMessagePromise;
hass.connection.sendMessagePromise = async (m) => { sent.push(m); allSent.push(m); throw { code: "ai_disabled", message: "AI control is off" }; };
await el._act("lazy", fake("stop"));
hass.connection.sendMessagePromise = orig;
assert.equal(el._s.ai.lastErr, "ai_disabled");
assert.ok(toasts.some((t) => /ai_disabled|AI control is off/.test(t)));

// select and switch changes reach the page through data-ch="lazy"
sent.length = 0;
el._onChange({ target: { dataset: { ch: "lazy", mod: "ai", fn: "steward" }, checked: false } });
await new Promise((r) => setTimeout(r, 10));
assert.deepEqual(sent[0], { type: P.WS.AI_SETTINGS_SET, options: { ai_steward: false } });

// live audit rows arrive through the subscription
el._onPush({ event: "ai_audit", data: { ...AUDIT[0], batch: 11, name: `pushed ${EVIL}` } });
assert.equal(el._s.ai.audit[0].batch, 11);
assert.ok(el._p_ai().includes("pushed &lt;img"));

// every command the page sends is one of the AI commands in the panel's WS map (including voice readiness & shortcut commands)
const aiCmds = new Set([
  ...Object.entries(P.WS).filter(([k]) => k.startsWith("AI_")).map(([, v]) => v),
  "unihome/ai_voice_audit",
  "unihome/ai_voice_fix",
  "unihome/ai_shortcut_recipes",
]);
assert.equal(aiCmds.size, 24);
// exercise voice readiness audit, one-click alias fix, and Shortcut recipes with schema-valid payloads
const auditRes = await el._ws(P.WS.AI_VOICE_AUDIT || "unihome/ai_voice_audit");
assert.ok(auditRes && auditRes.homekit_budget && Array.isArray(auditRes.alias_fixes));
const fixRes = await el._ws(P.WS.AI_VOICE_FIX || "unihome/ai_voice_fix", {
  items: [{ entity_id: "light.living_lamp", alias: "Lamp" }],
});
assert.equal(fixRes.applied, 1);
const recipeRes = await el._ws(P.WS.AI_SHORTCUT_RECIPES || "unihome/ai_shortcut_recipes", {
  room: "Living",
  speaker: "media_player.ke_ting",
});
assert.ok(recipeRes && recipeRes.iphone_assist && recipeRes.homepod_personal_request && recipeRes.homekit_local_yaml);
for (const m of sent) assert.ok(aiCmds.has(m.type), m.type);
// over the whole run every AI command was used at least once
el._stop();
for (const fn of [["enable", {}, { checked: true }], ["detect"], ["models"], ["allow", { did: "1" }, { checked: true }]]) await act(...fn);
el._setLazy("lazy.ai.text", "x"); await act("preview"); await act("run");
await act("p_reject", { pid: "p1" }); await act("undo");
el._setLazy("lazy.ai.rule", "x"); await act("compile");
await act("rule_approve", { rid: "r1" }); await act("rule_disable", { rid: "r1" }); await act("rule_delete", { rid: "r1" });
await act("stop");
await act("v_enable", {}, { checked: true }); await act("v_test", { id: "" }); await act("p_create");
ms = await act("sp_stt_en", {}, { checked: true });
assert.equal(ms[0].type, P.WS.AI_VOICE_SET);
assert.equal(ms[0].stt.enabled, true);
ms = await act("sp_tts_en", {}, { checked: true });
assert.equal(ms[0].tts.enabled, true);
ms = await act("sp_task_en", {}, { checked: true });
assert.equal(ms[0].task.enabled, true);
el._setLazy("lazy.ai.stt_model", "whisper-1");
el._setLazy("lazy.ai.tts_voice", "nova");
ms = await act("sp_save");
assert.equal(ms[0].type, P.WS.AI_VOICE_SET);
assert.equal(ms[0].stt.model, "whisper-1");
assert.equal(ms[0].tts.voice, "nova");
const seenAll = new Set();
for (const m of sent) seenAll.add(m.type);
for (const c of aiCmds) assert.ok(seenAll.has(c), `never sent ${c}`);
el._stop();
// every message the page sent, for the pytest side to check against the real handler schemas
console.log("SENT " + JSON.stringify(allSent));
console.log("ai page smoke ok");
process.exit(0);
