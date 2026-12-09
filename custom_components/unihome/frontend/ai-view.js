// AI control view: command preview, execution, confirmations, audit undo, rules, steward, and device permissions.
// Talks to ws/ai.py commands via the panel WS map.
import { AI_STR, ensureAiLang, resolveAiLangCode } from "./ai-i18n.js";
import { busyCall, esc as _esc, fmtTs, isZhLang, lazyDraft, loadingMarkup, opt, pickLocale, swRow } from "./view-utils.js";

export const RISKS = ["lock", "opener", "valve", "heater", "cooking", "alarm", "camera"];
const OPS = { eq: "=", ne: "≠", gt: ">", ge: "≥", lt: "<", le: "≤" };
const SPEECH_DRAFT_KEYS = [
  "stt_url", "stt_key", "stt_model", "stt_lang",
  "tts_url", "tts_key", "tts_model", "tts_voice", "tts_fmt", "tts_speed",
  "task_model", "task_img",
];
// Page-scoped styles using theme variables.
const AI_CSS = ".ai-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}"
  + ".ai-page .card,.ai-page .banner,.ai-page .row,.ai-page .form,.ai-page .field{min-inline-size:0;max-inline-size:100%}"
  + ".ai-page .card,.ai-page .btn,.ai-page .pill{box-shadow:none}"
  + ".ai-page .card{background:var(--uh-s1);border:1px solid var(--uh-div)}"
  + ".ai-page .card>p.muted{margin-top:0}"
  + ".ai-page .card:hover,.ai-page .btn:hover:not(:disabled){box-shadow:none;transform:none}"
  + ".ai-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}"
  + ".ai-page .pill{border:1px solid var(--uh-div)}"
  + ".ai-page .pill.ok .dot{box-shadow:none}"
  + ".ai-page .banner{border:1px solid var(--uh-div)}"
  + ".ai-page .banner.warn{border-color:color-mix(in oklab,var(--uh-warn) 28%,var(--uh-div))}"
  + ".ai-page .banner.err{border-color:color-mix(in oklab,var(--uh-err) 28%,var(--uh-div))}"
  + ".ai-page textarea{width:100%;box-sizing:border-box;resize:vertical}.ai-page h3{font-size:13.5px;font-weight:600;margin:14px 0 6px}"
  + ".ai-dev.risky{border-inline-start:3px solid var(--uh-warn);padding-inline-start:10px;background:color-mix(in oklab,var(--uh-warn) 5%,transparent)}"
  + ".ai-room+.ai-room{margin-top:10px;padding-top:6px;border-top:1px dashed var(--uh-div)}"
  + ".ai-rule{margin-top:12px;box-shadow:none;background:color-mix(in oklab,var(--uh-s2) 38%,var(--uh-s1));border:1px solid var(--uh-div)}"
  + ".ai-preview,.ai-result{padding:12px 14px;border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 42%,var(--uh-s1));border:1px solid var(--uh-div)}"
  + ".ai-audit{font-size:13px;font-variant-numeric:tabular-nums}"
  + ".ai-audit-list{max-height:360px;overflow-y:auto;overflow-anchor:none;contain:layout style}"
  + ".ai-time-range{display:flex;align-items:center;gap:6px;flex-wrap:wrap}.ai-time-range input[type=\"time\"]{width:auto;min-width:110px;flex:1 1 110px}"
  + ".ai-details{margin-top:12px;border:1px solid var(--uh-div);border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 28%,var(--uh-s1));overflow:clip}"
  + ".ai-details>summary{list-style:none;display:flex;align-items:center;gap:8px;padding:10px 12px;cursor:pointer;font-size:13.5px;font-weight:600}"
  + ".ai-details>summary::-webkit-details-marker{display:none}"
  + ".ai-details>summary .chev{transition:rotate .2s}.ai-details[open]>summary .chev{rotate:180deg}"
  + ".ai-details-body{padding:0 12px 12px;border-top:1px solid var(--uh-div)}"
  + "details.ai-details::details-content{interpolate-size:allow-keywords;overflow:clip;contain:layout}"
  + "details.ai-details:not([open])::details-content{block-size:0}"
  + "@media(prefers-reduced-motion:no-preference){details.ai-details::details-content{transition:block-size,content-visibility,display;transition-duration:.25s;transition-timing-function:ease-in-out;transition-behavior:allow-discrete}}"
  + "@media(max-width:640px){.ai-page .card>h2{flex-wrap:wrap;row-gap:6px}.ai-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.ai-page .btn,.ai-page .pill{white-space:nowrap}.ai-page .row{flex-wrap:wrap;gap:8px}.ai-page .row .acts{width:100%;flex-wrap:wrap}}";

const SRC_ZH = {
  panel: "面板指令",
  conversation: "语音对话",
  rule: "自动规则",
  steward: "AI 管家",
  service: "服务调用",
  voice: "语音播报",
  undo: "撤销回退",
};
const VIA_ZH = {
  xiaoai: "小爱音箱",
  apple_tv: "Apple TV / HomePod",
  cast: "Google Cast",
  sonos: "Sonos",
  homekit_controller: "HomeKit",
  dlna_dmr: "DLNA",
  xiaomi_miot: "小米生态",
  music_assistant: "Music Assistant (AirPlay 2 推荐)",
  esphome: "ESPHome 语音卫星",
};
const VIA_EN = {
  music_assistant: "Music Assistant (AirPlay 2 recommended)",
  esphome: "ESPHome Voice Satellite",
};
const SKIP_ZH = {
  cooldown: "冷却保护中",
  rate_limit: "已达每小时上限",
  quiet_hours: "免打扰时段",
  disabled: "未启用",
  no_targets: "未配置播报设备",
  actions_stopped: "AI 操作已暂停",
  idle: "空闲",
  online: "在线",
  offline: "离线",
  running: "运行中",
  cached: "已缓存",
  dry_run: "预演模拟",
};

export function aiStrings(lang) {
  const resolved = lang ? AI_STR[resolveAiLangCode(lang)] : null;
  return resolved ? { ...AI_STR.en, ...resolved } : { ...AI_STR.en };
}

const aiSw = (fn, checked, label, esc) => swRow(`data-ch="lazy" data-mod="ai" data-fn="${fn}"`, checked, label, esc);
const draftVal = (d, dk, fallback) => (d[dk] !== undefined ? String(d[dk]) : String(fallback ?? ""));

function fmtAiSource(v, isZh) {
  const s = String(v ?? "");
  if (!isZh || !s) return s;
  return SRC_ZH[s.trim().toLowerCase()] || s;
}

function fmtAiVia(v, lang) {
  const s = String(v ?? "");
  if (!s) return s;
  const key = s.trim().toLowerCase();
  const dict = pickLocale({ zh: VIA_ZH, en: VIA_EN }, lang);
  return dict[key] || s;
}

function fmtAiSkip(v, isZh) {
  const s = String(v ?? "");
  if (!isZh || !s) return s;
  return SKIP_ZH[s.trim().toLowerCase()] || s;
}

function fmtV(v, s) {
  if (v === true) return s.on;
  if (v === false) return s.off;
  if (Array.isArray(v)) return v.map((x) => fmtV(x, s)).join(", ");
  if (v == null) return "–";
  return String(v);
}

function riskPill(risk, s, esc) {
  if (!risk) return "";
  return `<span class="pill warn" title="${esc(s.risk_hint)}">${esc(s.risk)}: ${esc(s["risk_" + risk] || risk)}</span>`;
}

function stepLine(st, s, esc) {
  const what = st.kind === "set" ? `${esc(st.target)} → <b>${esc(fmtV(st.value, s))}</b>` : `${esc(st.target)}(${esc(fmtV(st.args || [], s))})`;
  return `<li><b>${esc(st.name || st.did)}</b> · ${what} ${riskPill(st.risk, s, esc)}${st.needs_confirm ? ` <span class="pill warn">${esc(s.needs_confirm)}</span>` : ""}</li>`;
}

function days(list, s) {
  const names = String(s.day_names).split(",");
  if (!Array.isArray(list) || list.length >= 7) return s.every_day;
  return list.map((d) => names[d] || String(d)).join(" ");
}

function cmp(c, name, s, esc) {
  const op = c.op === "changed" ? esc(s.op_changed) : `${esc(OPS[c.op] || c.op)} ${esc(fmtV(c.value, s))}`;
  return `${esc(name(c.device))} · ${esc(c.prop)} ${op}`;
}

export function triggerText(t, name, s, esc = _esc) {
  if (t.type === "state") return cmp(t, name, s, esc);
  if (t.type === "time") return `${esc(s.at)} ${esc(t.at)} (${esc(days(t.days, s))})`;
  if (t.type === "interval") return `${esc(s.every)} ${esc(t.minutes)} ${esc(s.min)}`;
  return esc(JSON.stringify(t));
}

export function conditionText(c, name, s, esc = _esc) {
  if (c.type === "state") return cmp(c, name, s, esc);
  if (c.type === "time") return `${esc(c.after)}–${esc(c.before)}`;
  return esc(JSON.stringify(c));
}

export function actionText(a, name, s, esc = _esc) {
  if (a.prop) return `${esc(name(a.device))} · ${esc(a.prop)} → ${esc(fmtV(a.value, s))}`;
  return `${esc(name(a.device))} · ${esc(a.action)}(${esc(fmtV(a.args || [], s))})`;
}

function ruleCard(r, name, s, esc, icon, isZh = false) {
  const st = r.status || "pending";
  const pill = st === "enabled" ? "ok" : st === "pending" ? "warn" : "";
  const list = (xs, fn) => (xs && xs.length ? `<ul class="plan">${xs.map((x) => `<li>${fn(x, name, s, esc)}</li>`).join("")}</ul>` : "–");
  const acts = [];
  if (st !== "enabled") acts.push(`<button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="rule_approve" data-rid="${esc(r.id)}">${icon("check", 15)}${esc(s.approve)}</button>`);
  if (st === "enabled") acts.push(`<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="rule_disable" data-rid="${esc(r.id)}">${icon("pause", 15)}${esc(s.pause)}</button>`);
  acts.push(`<button class="btn sm danger" data-a="lazy" data-mod="ai" data-fn="rule_delete" data-rid="${esc(r.id)}">${icon("delete-outline", 15)}${esc(s.delete)}</button>`);
  return `<div class="card ai-rule"><h2>${icon("timer-outline", 18)}<span>${esc(r.name || s.rule)}</span><span class="sp"></span><span class="pill ${pill}">${esc(s["r_" + st] || st)}</span></h2>
${r.text ? `<p class="muted">“${esc(r.text)}”</p>` : ""}${r.summary ? `<p>${esc(r.summary)}</p>` : ""}
${r.error ? `<div class="banner err">${icon("alert-circle-outline", 16)}<div>${esc(r.error)}</div></div>` : ""}
<div class="kv"><span>${esc(s.when)}</span><span>${list(r.triggers, triggerText)}</span>
<span>${esc(s.only_if)}</span><span>${list(r.conditions, conditionText)}</span>
<span>${esc(s.then)}</span><span>${list(r.actions, actionText)}</span>
<span>${esc(s.limits)}</span><span class="num">${esc(s.cooldown)} ${esc(r.cooldown_s ?? "–")} ${esc(s.sec)} · ${esc(s.per_hour)} ${esc(r.max_per_hour ?? "–")}</span>
${r.last_run ? `<span>${esc(s.last_run)}</span><span class="num">${esc(fmtTs(r.last_run))} · ${esc(s.runs_hour)} ${esc(r.runs_last_hour ?? 0)}</span>` : ""}
${r.skipped ? `<span>${esc(s.skipped)}</span><span>${esc(fmtAiSkip(r.skipped, isZh))}</span>` : ""}</div>
<div class="acts mt">${acts.join("")}</div></div>`;
}

function voiceCard(v, res, s, esc, icon, b, d, isZh = false, lang = "en") {
  if (!v || !v.voice) return "";
  const c = v.voice, cand = v.candidates || {};
  const tg = c.targets || [];
  const known = new Map();
  for (const p of cand.media_players || []) known.set(p.id, p);
  for (const x of cand.xiaoai || []) known.set(x.did, { name: x.name, via: "XiaoAI" });
  const taken = new Set(tg.map((t) => t.id));
  const optItem = (id, label) => opt(id, label, false, false, esc);
  const mpAvail = (cand.media_players || []).filter((p) => !taken.has(p.id));
  const mpOpts = mpAvail.map((p) => optItem(p.id, `${p.name}${p.via ? ` (${fmtAiVia(p.via, lang)})` : ""}${p.kind_hint === "homepod_ma" || p.recommended ? ` · ${s.v_recommended}` : ""}`)).join("");
  const xaOpts = (cand.xiaoai || []).filter((x) => !taken.has(x.did)).map((x) => optItem(x.did, x.name)).join("");
  const hasQuickTarget = mpAvail.some((p) => p.kind_hint === "homepod_ma" || p.kind_hint === "homepod_atv" || /homepod|nest|cast|airplay|apple_tv|music_assistant/i.test(`${p.kind_hint || ""} ${p.via || ""} ${p.name || ""} ${p.id || ""}`));
  const att = (res && res.attempts) || (v.last && v.last.attempts) || [];
  const attById = new Map(att.map((x) => [x.id, x]));
  const row = (t, i) => {
    const k = known.get(t.id) || {};
    const a = attById.get(t.id);
    const latTxt = a && (a.tts_ms || a.play_ms) ? ` (${a.tts_ms || 0}+${a.play_ms || 0} ms)` : "";
    const mark = a ? `<span class="pill ${a.ok ? "ok" : "err"}" title="${esc(a.method || a.error || "")}">${esc(a.ok ? s.ok : s.failed)}${a.method ? ` · ${esc(a.method)}` : ""}${latTxt}${a.error ? `: ${esc(a.error)}` : ""}</span>` : "";
    return `<div class="row"><span class="muted num">${i + 1}</span><span><b>${esc(t.name || k.name || t.id)}</b> <code>${esc(t.id)}</code>${k.via ? ` <span class="pill">${esc(fmtAiVia(k.via, lang))}</span>` : ""}${k.kind_hint === "homepod_ma" || k.recommended ? ` <span class="pill ok">${esc(s.v_recommended)}</span>` : ""}</span>${mark}<span class="sp"></span>
<button class="ib" data-a="lazy" data-mod="ai" data-fn="v_up" data-id="${esc(t.id)}" title="${esc(s.v_up)}" aria-label="${esc(s.v_up)}" ${i === 0 ? "disabled" : ""}>${icon("chevron-up", 18)}</button>
<button class="ib" data-a="lazy" data-mod="ai" data-fn="v_down" data-id="${esc(t.id)}" title="${esc(s.v_down)}" aria-label="${esc(s.v_down)}" ${i === tg.length - 1 ? "disabled" : ""}>${icon("chevron-down", 18)}</button>
<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="v_test" data-id="${esc(t.id)}" ${b.has("ai:vtest") ? "disabled" : ""}>${icon("play", 15)}${esc(s.v_test)}</button>
<button class="ib" data-a="lazy" data-mod="ai" data-fn="v_remove" data-id="${esc(t.id)}" title="${esc(s.delete)}" aria-label="${esc(s.delete)}">${icon("delete-outline", 18)}</button></div>`;
  };
  const tts = cand.tts || [];
  const ttsSel = `<label class="field"><span>${esc(s.v_tts)}</span><select data-ch="lazy" data-mod="ai" data-fn="v_tts">${opt("", s.v_tts_auto, !c.tts_entity, false, esc)}${tts.map((t) => opt(t, t, c.tts_entity === t, false, esc)).join("")}</select></label>`;
  const q = { from: d.qf ?? (c.quiet || {}).from ?? "", to: d.qt ?? (c.quiet || {}).to ?? "" };
  const pick = (key, opts, kind, ph) => (opts ? `<div class="acts"><select data-bind="lazy.ai.${key}" aria-label="${esc(ph)}"><option value="">${esc(ph)}</option>${opts}</select>
<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="v_add" data-kind="${kind}">${icon("plus", 15)}${esc(s.v_add)}</button></div>` : "");
  const failed = res && !res.ok;
  const resTel = res && (res.method || res.tts_ms || res.play_ms)
    ? ` <span class="pill">${esc(s.v_method)}: <code>${esc(res.method || "–")}</code> · ${esc(s.v_tts_ms)} <span class="num">${esc(res.tts_ms || 0)} ms</span> · ${esc(s.v_play_ms)} <span class="num">${esc(res.play_ms || 0)} ms</span></span>`
    : "";
  const note = res ? `<p class="${failed ? "err" : "muted"}">${esc(failed ? (res.skipped ? `${s.failed}: ${fmtAiSkip(res.skipped, isZh)}` : s.v_failed) : s.v_spoken)}${resTel}</p>${failed && res.hint ? `<div class="banner warn" style="margin:6px 0">${icon("information-outline", 16)}<div><b>${esc(s.v_hint_lbl)}:</b> ${esc(res.hint)}</div></div>` : ""}` : "";
  return `<div class="card"><h2>${icon("speaker")}<span>${esc(s.v_title)}</span><span class="sp"></span>
${hasQuickTarget ? `<button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="v_quick_add" ${b.has("ai:vquick") ? "disabled" : ""}>${icon("plus", 15)}${esc(s.v_quick_add)}</button>` : ""}
<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="v_test" data-id="" ${b.has("ai:vtest") || !tg.length ? "disabled" : ""}>${icon("play", 15)}${esc(s.v_test_all)}</button></h2>
<p class="muted">${esc(s.v_hint)}</p>
${aiSw("v_enable", c.enabled, s.v_enable, esc)}${aiSw("v_answers", c.speak_answers, s.v_answers, esc)}${aiSw("v_alerts", c.speak_alerts, s.v_alerts, esc)}
<h3>${esc(s.v_targets)}</h3>${tg.length ? tg.map(row).join("") : `<p class="muted">${esc(s.v_none)}</p>`}
${pick("v_mp", mpOpts, "media_player", s.v_add_mp)}${pick("v_xa", xaOpts, "xiaoai", s.v_add_xa)}${note}
<label class="field"><span>${esc(s.v_mode)}</span><select data-ch="lazy" data-mod="ai" data-fn="v_mode">${opt("first", s.v_mode_first, c.mode !== "all", false, esc)}${opt("all", s.v_mode_all, c.mode === "all", false, esc)}</select></label>
${ttsSel}
<label class="field"><span>${esc(s.v_quiet)}</span><span class="ai-time-range"><input type="time" data-ch="lazy" data-mod="ai" data-fn="v_qfrom" value="${esc(q.from || "")}" aria-label="${esc(s.v_quiet)}"> – <input type="time" data-ch="lazy" data-mod="ai" data-fn="v_qto" value="${esc(q.to || "")}" aria-label="${esc(s.v_quiet)}"></span></label></div>`;
}

function speechCard(v, s, esc, icon, b, d) {
  if (!v) return "";
  const stt = v.stt || {}, tts = v.tts || {}, task = v.task || {};
  const inp = (dk, cur, ph, type = "text") => `<input type="${type}" data-bind="lazy.ai.${dk}" value="${esc(draftVal(d, dk, cur))}" placeholder="${esc(ph || "")}">`;
  const curFmt = draftVal(d, "tts_fmt", tts.response_format || "mp3");
  const fmtOpts = ["mp3", "wav", "opus", "aac", "flac"].map((f) => opt(f, f, curFmt === f, false, esc)).join("");
  const taskBlock = v.task_supported === false ? "" : `${aiSw("sp_task_en", !!task.enabled, s.sp_task, esc)}
<label class="field"><span>${esc(s.model)}</span>${inp("task_model", task.model, "gpt-4o-mini")}</label>
<label class="field"><span>${esc(s.sp_img_model)}</span>${inp("task_img", task.image_model, "dall-e-3")}</label>`;
  return `<div class="card"><h2>${icon("translate")}<span>${esc(s.sp_title)}</span></h2>
<p class="muted">${esc(s.sp_hint)}</p>
${aiSw("sp_stt_en", !!stt.enabled, s.sp_stt, esc)}
<label class="field"><span>${esc(s.sp_base)}</span>${inp("stt_url", stt.base_url, "https://api.siliconflow.cn/v1")}</label>
<label class="field"><span>${esc(s.sp_key)}</span>${inp("stt_key", stt.key_set ? "***" : "", s.key_none, "password")}</label>
<label class="field"><span>${esc(s.model)}</span>${inp("stt_model", stt.model, "whisper-1")}</label>
<label class="field"><span>${esc(s.sp_lang)}</span>${inp("stt_lang", stt.language, "zh")}</label>
${aiSw("sp_tts_en", !!tts.enabled, s.sp_tts, esc)}
<label class="field"><span>${esc(s.sp_base)}</span>${inp("tts_url", tts.base_url, "https://api.siliconflow.cn/v1")}</label>
<label class="field"><span>${esc(s.sp_key)}</span>${inp("tts_key", tts.key_set ? "***" : "", s.key_none, "password")}</label>
<label class="field"><span>${esc(s.model)}</span>${inp("tts_model", tts.model, "tts-1")}</label>
<label class="field"><span>${esc(s.sp_voice)}</span>${inp("tts_voice", tts.voice, "alloy")}</label>
<label class="field"><span>${esc(s.sp_fmt)}</span><select data-bind="lazy.ai.tts_fmt">${fmtOpts}</select></label>
<label class="field"><span>${esc(s.sp_speed)}</span><input type="number" step="0.05" min="0.25" max="4" data-bind="lazy.ai.tts_speed" value="${esc(draftVal(d, "tts_speed", tts.speed ?? 1.0))}"></label>
${taskBlock}
<div class="acts mt"><button class="btn pri" data-a="lazy" data-mod="ai" data-fn="sp_save" ${b.has("ai:speech") ? "disabled" : ""}>${b.has("ai:speech") ? icon("refresh", 16, "spin") : icon("check", 16)}${esc(s.sp_save)}</button></div></div>`;
}

function pipelineCard(v, res, recipes, on, s, esc, icon, b, d) {
  const p = (v && v.pipeline) || {};
  if (p.available === false) return "";
  const pill = p.exists ? `<span class="pill ok">${esc(s.p_ready)}</span>` : `<span class="pill warn">${esc(s.p_missing)}</span>`;
  const warn = res && res.warnings && res.warnings.length ? `<div class="banner warn">${icon("alert-outline", 16)}<div>${esc(s.p_warn)} <code>${esc(res.warnings.join(", "))}</code></div></div>` : "";
  const candPlayers = ((v && v.candidates && v.candidates.media_players) || []);
  const roomVal = d.p_room !== undefined ? d.p_room : ((recipes && recipes.room) || "");
  const spkVal = d.p_speaker !== undefined ? d.p_speaker : ((recipes && recipes.speaker) || (candPlayers[0] && candPlayers[0].id) || "");
  const m1 = recipes && recipes.iphone_assist;
  const m2 = recipes && recipes.homepod_personal_request;
  const yamlTxt = (recipes && recipes.homekit_local_yaml) || "";
  const guideBody = recipes ? `<div style="display:grid;gap:10px;margin-top:8px">
    <div><b>${esc(s.p_mode1)}</b>${m1 && m1.steps ? `<ol class="plan">${m1.steps.map((st) => `<li>${esc(st)}</li>`).join("")}</ol>` : ""}</div>
    <div><b>${esc(s.p_mode2)}</b>
      <div class="acts" style="margin:6px 0">
        <input data-bind="lazy.ai.p_room" value="${esc(roomVal)}" placeholder="${esc(s.p_room_ph)}" aria-label="${esc(s.p_room_ph)}">
        <select data-bind="lazy.ai.p_speaker" aria-label="${esc(s.p_speaker_lbl)}"><option value="">${esc(s.p_speaker_lbl)}</option>${candPlayers.map((mp) => opt(mp.id, mp.name, spkVal === mp.id, false, esc)).join("")}</select>
        <button class="btn sm" data-a="lazy" data-mod="ai" data-fn="p_recipes" ${b.has("ai:recipes") ? "disabled" : ""}>${icon("refresh", 14, b.has("ai:recipes") ? "spin" : "")}${esc(s.refresh)}</button>
      </div>
      ${m2 && m2.steps ? `<ol class="plan">${m2.steps.map((st) => `<li>${esc(st)}</li>`).join("")}</ol>` : ""}
      ${m2 && m2.json ? `<pre>${esc(m2.json)}</pre><div class="acts"><button class="btn sm" data-a="lazy" data-mod="ai" data-fn="p_copy_json">${icon("text-box-outline", 14)}${esc(s.p_copy_json)}</button><button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="p_test_hp" ${b.has("ai:vtest") ? "disabled" : ""}>${icon("play", 14)}${esc(s.p_test_hp)}</button></div>` : ""}
    </div>
    <div><b>${esc(s.p_mode3)}</b>${yamlTxt ? `<pre>${esc(yamlTxt)}</pre><div class="acts"><button class="btn sm" data-a="lazy" data-mod="ai" data-fn="p_copy_yaml">${icon("text-box-outline", 14)}${esc(s.p_copy_yaml)}</button></div>` : ""}</div>
  </div>` : `<div class="acts" style="margin-top:8px"><button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="p_recipes" ${b.has("ai:recipes") ? "disabled" : ""}>${b.has("ai:recipes") ? icon("refresh", 14, "spin") : icon("text-box-outline", 14)}${esc(s.p_recipes_load)}</button></div>`;
  return `<div class="card"><h2>${icon("robot-outline")}<span>${esc(s.p_title)}</span><span class="sp"></span>${pill}${p.exists && p.is_preferred ? `<span class="pill ok">${esc(s.p_preferred)}</span>` : ""}${p.exists && p.prefer_local_intents ? `<span class="pill">${esc(s.p_local)}</span>` : ""}</h2>
<p class="muted">${esc(s.p_hint)}</p>${warn}
${swRow('data-bind="lazy.ai.p_set_pref"', !!d.p_set_pref, s.p_set_pref, esc)}
<div class="acts mt"><button class="btn pri" data-a="lazy" data-mod="ai" data-fn="p_create" ${!on || b.has("ai:pipe") ? "disabled" : ""}>${b.has("ai:pipe") ? icon("refresh", 16, "spin") : icon("plus", 16)}${esc(s.p_create)}</button></div>
<details class="ai-details" data-bind="lazy.ai.p_guide_open" ${(d.p_guide_open !== undefined ? d.p_guide_open : !!recipes) ? "open" : ""}><summary>${icon("information-outline", 16)}<span>${esc(s.p_guide)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="ai-details-body">${guideBody}</div></details></div>`;
}

function voiceAuditCard(audit, fixRes, s, esc, icon, b) {
  const rep = audit || null;
  const dups = (rep && rep.duplicate_names_in_room) || [];
  const phs = (rep && rep.placeholder_names) || [];
  const aliases = (rep && rep.room_prefix_aliases) || [];
  const gangs = (rep && rep.generic_gang_entities) || {};
  const budget = (rep && rep.homekit_budget) || {};
  const fixable = (rep && rep.alias_fixes) ? rep.alias_fixes.filter((x) => !x.already_aliased) : [];
  const allClean = rep && !dups.length && !phs.length && !aliases.length && !(gangs.count > 0) && !budget.over_150_bridge_limit;
  return `<div class="card"><h2>${icon("magnify")}<span>${esc(s.va_title)}</span><span class="sp"></span>
    <button class="btn sm" data-a="lazy" data-mod="ai" data-fn="va_scan" ${b.has("ai:vaudit") ? "disabled" : ""}>${b.has("ai:vaudit") ? icon("refresh", 14, "spin") : icon("magnify", 14)}${esc(s.va_scan)}</button>
    ${rep && fixable.length ? `<button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="va_fix" ${b.has("ai:vfix") ? "disabled" : ""}>${icon("check", 14)}${esc(s.va_fix_all)} (${esc(fixable.length)})</button>` : ""}
  </h2>
  <p class="muted">${esc(s.va_hint)}</p>
  ${fixRes ? `<div class="banner ok" style="margin-bottom:8px">${icon("check", 16)}<div>${esc(s.va_fixed)}${esc(fixRes.count ?? 0)}</div></div>` : ""}
  ${rep ? `${allClean ? `<div class="banner ok">${icon("check", 16)}<div>${esc(s.va_ok)}</div></div>` : `<div class="acts" style="margin-bottom:8px">
    <span class="pill ${dups.length ? "warn" : "ok"} num">${esc(s.va_dups)}: ${esc(dups.length)}</span>
    <span class="pill ${phs.length ? "warn" : "ok"} num">${esc(s.va_placeholders)}: ${esc(phs.length)}</span>
    <span class="pill ${aliases.length ? "pri" : "ok"} num">${esc(s.va_aliases)}: ${esc(aliases.length)}</span>
    <span class="pill ${gangs.count ? "warn" : "ok"} num">${esc(s.va_gangs)}: ${esc(gangs.count || 0)}</span>
    <span class="pill ${budget.over_150_bridge_limit ? "err" : "ok"} num">${esc(s.va_hk_budget)}: ${esc(budget.included_devices ?? 0)} / 150</span>
  </div>`}${budget.over_150_bridge_limit ? `<div class="banner warn" style="margin-bottom:8px">${icon("alert-outline", 16)}<div>${esc(s.va_hk_over)}</div></div>` : ""}${aliases.slice(0, 8).map((a) => `<div class="row"><div class="name"><b>${esc(a.name)}</b><small>${esc(a.room)} → <code>${esc(a.suggested_alias)}</code></small></div>${a.already_aliased ? `<span class="pill ok">${esc(s.va_aliased)}</span>` : ""}</div>`).join("")}` : ""}
  </div>`;
}

function xiaoaiCard(xa, speakers, s, esc, icon, b, d) {
  const st = xa || null;
  const spList = Array.isArray(speakers) ? speakers : [];
  const cfg = (st && st.settings) || {};
  const enabled = !!cfg.enabled;
  const trig = d.xa_trigger !== undefined ? d.xa_trigger : ((Array.isArray(cfg.triggers) && cfg.triggers[0]) || "管家");
  const xaBusy = b.has("ai:xa");
  return `<div class="card"><h2>${icon("speaker")}<span>${esc(s.xa_title)}</span><span class="sp"></span>
    ${st ? `<span class="pill ${st.session_ok ? "ok" : "warn"}">${esc(st.session_ok ? s.xa_session_ok : s.xa_session_no)}</span>` : ""}
    <button class="btn sm" data-a="lazy" data-mod="ai" data-fn="xa_refresh" ${xaBusy ? "disabled" : ""}>${icon("refresh", 14, xaBusy ? "spin" : "")}${esc(st ? s.xa_speakers_load : s.xa_load)}</button>
  </h2>
  <p class="muted">${esc(s.xa_hint)}</p>
  ${st ? `${swRow('data-ch="lazy" data-mod="ai" data-fn="xa_enable"', enabled, s.xa_enable, esc)}
  <div class="acts mt">
    <label class="field" style="flex:1;min-width:160px"><span>${esc(s.xa_trigger)}</span><input data-bind="lazy.ai.xa_trigger" value="${esc(trig)}" maxlength="8"></label>
    <button class="btn sm" data-a="lazy" data-mod="ai" data-fn="xa_trigger_save" ${xaBusy ? "disabled" : ""}>${icon("check", 14)}${esc(s.xa_trigger_save)}</button>
  </div>
  <h3>${esc(s.xa_speakers)}</h3>
  ${spList.length ? spList.map((sp) => `<div class="row"><div class="name"><b>${esc(sp.name || sp.did)}</b><small><code>${esc(sp.did)}</code>${sp.hardware ? ` · ${esc(sp.hardware)}` : ""}</small></div>${swRow(`data-ch="lazy" data-mod="ai" data-fn="xa_speaker" data-did="${esc(sp.did)}"`, !!sp.enabled, s.xa_opt_in, esc)}</div>`).join("") : `<p class="muted">${esc(s.xa_none)}</p>`}` : ""}
  </div>`;
}

function undoable(r) {
  return r.ok && r.kind === "set" && !r.undone && r.before != null && r.source !== "undo";
}

export function render({ data, busy, esc = _esc, icon, draft, lang, rooms }) {
  const s = aiStrings(lang);
  const isZh = isZhLang(lang);
  if (!data || !data.st) return loadingMarkup(icon, s.loading, esc);
  const st = data.st, d = draft || {}, b = busy || new Set();
  const devs = st.devices || [];
  const names = new Map(devs.map((x) => [x.did, x.name || x.did]));
  const name = (did) => names.get(did) || did;
  const spin = (k, ic) => (b.has(k) ? icon("refresh", 16, "spin") : icon(ic, 16));
  const on = !!st.enabled, acts = !!st.actions_enabled;
  const steward = st.steward || {};
  const lastErr = data.lastErr || (steward.last && steward.last.error) || "";

  // Status card
  const models = data.models || [];
  const presets = st.presets || [];
  const presetSel = presets.length ? `<label class="field"><span>${esc(s.preset)}</span><select data-ch="lazy" data-mod="ai" data-fn="preset">${opt("", s.preset_pick, false, false, esc)}
${presets.map((p) => opt(p.id, (p.name && pickLocale({ zh: p.name.zh || p.name.en, en: p.name.en || p.name.zh }, lang)) || p.id, !!(p.base_url && st.endpoint === p.base_url), false, esc)).join("")}</select></label>` : "";
  const modelSel = models.length ? `<label class="field"><span>${esc(s.model)}</span><select data-ch="lazy" data-mod="ai" data-fn="model">
${opt("", s.model_auto, !data.settings || !data.settings.ai_model, false, esc)}
${models.map((m) => opt(m, m, !!(data.settings && data.settings.ai_model === m), false, esc)).join("")}</select></label>` : "";
  const status = `<div class="card"><h2>${icon("robot-outline")}<span>${esc(s.title)}</span><span class="sp"></span>
<button class="ib" data-a="lazy" data-mod="ai" data-fn="refresh" title="${esc(s.refresh)}" aria-label="${esc(s.refresh)}">${icon("refresh", 18)}</button></h2>
<p class="muted">${esc(s.hint)}</p>
${swRow('data-ch="lazy" data-mod="ai" data-fn="enable"', on, s.enabled, esc)}
<div class="kv" style="margin-top:10px">
<span>${esc(s.endpoint)}</span><span>${st.endpoint ? `<code>${esc(st.endpoint)}</code>${st.detected ? ` <span class="pill">${esc(s.detected)}</span>` : ""}` : `<span class="pill warn">${esc(s.not_found)}</span>`}</span>
${st.protocol ? `<span>${esc(s.protocol)}</span><span><code>${esc(st.protocol)}</code></span>` : ""}
<span>${esc(s.model)}</span><span>${st.model ? `<code>${esc(st.model)}</code>` : "–"}</span>
<span>${esc(s.key)}</span><span>${esc(st.key_set ? s.key_set : s.key_none)}</span>
<span>${esc(s.actions)}</span><span><span class="pill ${acts ? "ok" : "err"}">${esc(acts ? s.on : s.actions_stopped)}</span></span>
<span>${esc(s.last_error)}</span><span>${lastErr ? `<span class="err">${esc(lastErr)}</span>` : esc(s.none)}</span></div>
${presetSel}${modelSel}
<div class="acts mt"><button class="btn sm" data-a="lazy" data-mod="ai" data-fn="detect" ${b.has("ai:detect") ? "disabled" : ""}>${spin("ai:detect", "magnify")}${esc(s.detect)}</button>
<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="models" ${b.has("ai:models") ? "disabled" : ""}>${spin("ai:models", "tune")}${esc(s.models_load)}</button>
${acts ? `<button class="btn sm danger" data-a="lazy" data-mod="ai" data-fn="stop">${icon("stop", 16)}${esc(s.stop_all)}</button>` : `<button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="resume">${icon("play", 16)}${esc(s.resume)}</button>`}
<button class="btn sm" data-a="nav" data-p="settings">${icon("cog-outline", 16)}${esc(s.more_settings)}</button></div>
<p class="muted" style="font-size:12px">${icon("information-outline", 14)} ${esc(s.privacy)}</p></div>`;

  const offBanner = on ? "" : `<div class="banner warn">${icon("alert-outline")}<div>${esc(s.off_banner)}</div></div>`;

  // Command box and preview
  const pv = data.preview, plan = pv && pv.plan;
  let preview = "";
  if (pv) {
    const steps = (plan && plan.steps) || [];
    const risky = steps.some((x) => x.needs_confirm);
    preview = `<div class="ai-preview mt">
${pv.error ? `<div class="banner err">${icon("alert-circle-outline", 16)}<div>${esc(s.plan_failed)}: <code>${esc(pv.error)}</code>${pv.answer ? ` · ${esc(pv.answer)}` : ""}</div></div>` : ""}
${plan && plan.reply ? `<p>${esc(plan.reply)}</p>` : ""}
${plan ? `<h3>${esc(s.steps)}</h3>${steps.length ? `<ol class="plan">${steps.map((x) => stepLine(x, s, esc)).join("")}</ol>` : `<p class="muted">${esc(s.no_steps)}</p>`}` : ""}
${plan && plan.rejected && plan.rejected.length ? `<h3>${esc(s.rejected)}</h3><ul class="plan">${plan.rejected.map((r) => `<li class="muted">${esc(r.device || "#" + r.index)}: ${esc(r.reason)}</li>`).join("")}</ul>` : ""}
${risky ? `<div class="banner warn">${icon("shield-alert-outline", 16)}<div>${esc(s.risky_note)}</div></div>` : ""}
<div class="acts">${pv.plan_id ? `<button class="btn pri" data-a="lazy" data-mod="ai" data-fn="run" ${b.has("ai:run") ? "disabled" : ""}>${spin("ai:run", "play")}${esc(s.run)}</button>
<button class="btn" data-a="lazy" data-mod="ai" data-fn="discard">${icon("close", 16)}${esc(s.discard)}</button>` : `<button class="btn" data-a="lazy" data-mod="ai" data-fn="clear">${icon("close", 16)}${esc(s.close)}</button>`}</div></div>`;
  }
  const res = data.result;
  const result = res ? `<div class="ai-result mt">${(res.done || []).length ? `<h3>${esc(s.done)}</h3><ul class="plan">${res.done.map((x) => stepLine(x, s, esc)).join("")}</ul>` : ""}
${(res.skipped || []).length ? `<h3>${esc(s.skipped)}</h3><ul class="plan">${res.skipped.map((x) => `<li>${esc(x.name || x.did)} · ${esc(x.target)}: <span class="muted">${esc(x.why)}</span></li>`).join("")}</ul>` : ""}
${!(res.done || []).length && !(res.skipped || []).length ? `<p class="muted">${esc(s.no_steps)}</p>` : ""}</div>` : "";
  const text = d.text || "";
  const command = `<div class="card"><h2>${icon("console")}<span>${esc(s.cmd_title)}</span></h2>
<div class="form"><textarea data-bind="lazy.ai.text" rows="2" maxlength="500" placeholder="${esc(s.cmd_ph)}" aria-label="${esc(s.cmd_title)}">${esc(text)}</textarea>
<div class="acts"><button class="btn pri" data-a="lazy" data-mod="ai" data-fn="preview" ${!text.trim() || b.has("ai:preview") || !on ? "disabled" : ""}>${spin("ai:preview", "magnify")}${esc(s.preview)}</button></div></div>
${preview}${result}</div>`;

  // Pending confirmations
  const pend = st.pending_list || [];
  const pending = `<div class="card"><h2>${icon("shield-alert-outline")}<span>${esc(s.pending_title)}</span><span class="sp"></span><span class="muted num">${pend.length}</span></h2>
${pend.length ? pend.map((p) => `<div class="row" style="display:block"><ol class="plan">${(p.steps || []).map((x) => stepLine(x, s, esc)).join("")}</ol>
<p class="muted">${esc(p.reason)} · ${esc(Math.max(0, Math.ceil((p.expires_in || 0) / 60)))} ${esc(s.min_left)}</p>
<div class="acts"><button class="btn sm pri" data-a="lazy" data-mod="ai" data-fn="p_confirm" data-pid="${esc(p.plan_id)}">${icon("check", 15)}${esc(s.confirm)}</button>
<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="p_reject" data-pid="${esc(p.plan_id)}">${icon("close", 15)}${esc(s.reject)}</button></div></div>`).join("") : `<p class="muted">${esc(s.pending_none)}</p>`}</div>`;

  // Audit log
  const audit = data.audit || [];
  const seen = new Set();
  const auditRows = audit.map((r) => {
    let undo = "";
    if (undoable(r) && !seen.has(r.batch)) {
      seen.add(r.batch);
      undo = `<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="undo" data-batch="${esc(r.batch)}">${icon("undo", 15)}${esc(s.undo)}</button>`;
    }
    const change = r.kind === "set" ? `${esc(fmtV(r.before, s))} → ${esc(fmtV(r.after ?? r.value, s))}` : `${esc(fmtV(r.value, s))}`;
    return `<div class="row ai-audit"><span class="muted num">${esc(fmtTs(r.ts))}</span><span class="pill">${esc(fmtAiSource(r.source, isZh))}</span>
<span><b>${esc(r.name || r.did)}</b> · ${esc(r.target)} ${change}</span>${riskPill(r.risk, s, esc)}
<span class="pill ${r.ok ? "ok" : "err"}">${esc(r.ok ? s.ok : s.failed)}</span>${r.undone ? `<span class="pill">${esc(s.undone)}</span>` : ""}
${r.error ? `<span class="err">${esc(r.error)}</span>` : ""}<span class="sp"></span>${undo}</div>`;
  }).join("");
  const auditCard = `<div class="card"><h2>${icon("text-box-outline")}<span>${esc(s.audit_title)}</span><span class="sp"></span>
${audit.some(undoable) ? `<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="undo">${icon("undo", 15)}${esc(s.undo_last)}</button>` : ""}</h2>
${audit.length ? `<div class="ai-audit-list">${auditRows}</div>` : `<p class="muted">${esc(s.audit_none)}</p>`}</div>`;

  // Automation rules
  const rules = st.rule_list || [];
  const rtext = d.rule || "";
  const rulesCard = `<div class="card"><h2>${icon("timer-outline")}<span>${esc(s.rules_title)}</span><span class="sp"></span><span class="muted num">${rules.length}</span></h2>
<p class="muted">${esc(s.rules_hint)}</p>
<div class="form"><textarea data-bind="lazy.ai.rule" rows="2" maxlength="500" placeholder="${esc(s.rule_ph)}" aria-label="${esc(s.rules_title)}">${esc(rtext)}</textarea>
<div class="acts"><button class="btn pri" data-a="lazy" data-mod="ai" data-fn="compile" ${!rtext.trim() || b.has("ai:compile") || !on ? "disabled" : ""}>${spin("ai:compile", "check")}${esc(s.compile)}</button></div></div>
${rules.length ? rules.map((r) => ruleCard(r, name, s, esc, icon, isZh)).join("") : `<p class="muted">${esc(s.rule_none)}</p>`}</div>`;

  // AI steward
  const last = steward.last;
  const stewardCard = `<div class="card"><h2>${icon("home-automation")}<span>${esc(s.steward_title)}</span></h2>
<p class="muted">${esc(s.steward_hint)}</p>
${swRow('data-ch="lazy" data-mod="ai" data-fn="steward"', !!(data.settings && data.settings.ai_steward), s.steward_title, esc)}
<div class="kv" style="margin-top:10px"><span>${esc(s.steward_every)}</span><span class="num">${esc(Math.round((steward.interval_s || 900) / 60))} ${esc(s.min)}</span>
<span>${esc(s.steward_last)}</span><span>${last ? `${esc(last.answer || "–")}${last.error ? ` <span class="err">${esc(last.error)}</span>` : ""}` : "–"}</span></div></div>`;

  // Devices grouped by room (Object.groupBy returns a null-prototype object).
  const groups = Object.groupBy(devs, (x) => (rooms && rooms[x.did]) || s.no_room);
  const roomNames = Object.keys(groups).sort((a, z) => (a === s.no_room) - (z === s.no_room) || a.localeCompare(z));
  let allowedN = 0;
  let eligibleN = 0;
  let eligibleAllowedN = 0;
  for (const x of devs) {
    if (x.allowed) allowedN++;
    if (x.has_spec !== false) {
      eligibleN++;
      if (x.allowed) eligibleAllowedN++;
    }
  }
  const allAllowed = eligibleN > 0 && eligibleAllowedN === eligibleN;
  const bulkBtns = devs.length ? `<button class="btn sm" data-a="lazy" data-mod="ai" data-fn="allow_all" data-on="1" ${!eligibleN || allAllowed || b.has("ai:allow") ? "disabled" : ""}>${icon("check", 15)}${esc(s.allow_all)}</button><button class="btn sm" data-a="lazy" data-mod="ai" data-fn="allow_all" data-on="0" ${!allowedN || b.has("ai:allow") ? "disabled" : ""}>${icon("close", 15)}${esc(s.allow_none)}</button>` : "";
  const devCard = `<div class="card"><h2>${icon("devices")}<span>${esc(s.dev_title)}</span><span class="sp"></span>${bulkBtns}<span class="muted num">${allowedN} / ${devs.length}</span></h2>
<p class="muted">${esc(s.dev_hint)}</p>
${devs.length ? roomNames.map((room) => `<section class="ai-room"><h3>${esc(room)}</h3>${(groups[room] ?? []).toSorted((a, z) => String(a.name).localeCompare(String(z.name))).map((x) => `<div class="row ai-dev${x.risk ? " risky" : ""}">
<span><b>${esc(x.name)}</b></span>${riskPill(x.risk, s, esc)}${x.has_spec === false ? `<span class="pill">${esc(s.no_spec)}</span>` : ""}<span class="sp"></span>
${swRow(`data-ch="lazy" data-mod="ai" data-fn="allow" data-did="${esc(x.did)}"${x.has_spec === false && !x.allowed ? " disabled" : ""} aria-label="${esc(s.allow)}: ${esc(x.name)}"`, !!x.allowed, s.allow, esc)}</div>`).join("")}</section>`).join("") : `<p class="muted">${esc(s.dev_none)}</p>`}</div>`;

  const voice = voiceCard(data.voice, data.voiceRes, s, esc, icon, b, d, isZh, lang);
  const speech = speechCard(data.voice, s, esc, icon, b, d);
  const pipe = pipelineCard(data.voice, data.pipeRes, data.recipes, on, s, esc, icon, b, d);
  const vAudit = voiceAuditCard(data.voiceAudit, data.voiceFixRes, s, esc, icon, b);
  const xaCard = xiaoaiCard(data.xa, data.xaSpeakers, s, esc, icon, b, d);
  return `<style>${AI_CSS}</style><div class="ai-page">${offBanner}<div class="grid">${status}${command}${pending}${voice}${speech}${pipe}${vAudit}${xaCard}${auditCard}${rulesCard}${stewardCard}${devCard}</div></div>`;
}

function errCode(e) {
  return (e && (e.code || e.message)) || String(e);
}

async function call(panel, type, args) {
  const ai = panel._s.ai;
  try {
    return await panel._ws(type, args);
  } catch (e) {
    if (ai) ai.lastErr = errCode(e);
    throw e;
  }
}

export async function load(panel, WS) {
  const s = panel._s;
  const ai = (s.ai = s.ai || {});
  ai.audit = Array.isArray(ai.audit) ? ai.audit : [];
  const pushedDuringInit = ai.audit.slice();
  const lang = panel._effLang ? panel._effLang() : "";
  const [st, audit, set, voice] = await Promise.all([
    call(panel, WS.AI_STATUS), call(panel, WS.AI_AUDIT, { limit: 50 }), call(panel, WS.AI_SETTINGS_GET),
    call(panel, WS.AI_VOICE_GET), ensureAiLang(lang).catch(() => null),
  ]);
  ai.voice = voice || null;
  ai.st = st || {};
  const base = (audit && audit.audit) || [];
  const seen = new Set(base.map((r) => `${r.ts}|${r.batch}|${r.did}|${r.target}`));
  const head = pushedDuringInit.filter((r) => !seen.has(`${r.ts}|${r.batch}|${r.did}|${r.target}`));
  ai.audit = [...head, ...base].slice(0, 200);
  ai.settings = (set && set.options) || {};
}

async function refresh(panel, WS) {
  await load(panel, WS);
  return panel._render();
}

async function setOpt(panel, WS, key, value) {
  const r = await call(panel, WS.AI_SETTINGS_SET, { options: { [key]: value } });
  panel._s.ai.settings = (r && r.options) || panel._s.ai.settings;
  return refresh(panel, WS);
}

async function setVoice(panel, WS, patch) {
  const ai = panel._s.ai;
  const cur = (ai.voice && ai.voice.voice) || {};
  ai.voice = await call(panel, WS.AI_VOICE_SET, { voice: { ...cur, ...patch } });
  return panel._render();
}

function moveTarget(list, id, by) {
  const i = list.findIndex((t) => t.id === id), j = i + by;
  if (i < 0 || j < 0 || j >= list.length) return list;
  return list.with(i, list[j]).with(j, list[i]);
}

function speechDraftPayload(cur, d) {
  const stt = cur.stt || {}, tts = cur.tts || {}, task = cur.task || {};
  const spd = Number(draftVal(d, "tts_speed", tts.speed ?? 1.0));
  return {
    stt: {
      enabled: !!stt.enabled,
      base_url: draftVal(d, "stt_url", stt.base_url),
      api_key: draftVal(d, "stt_key", stt.key_set ? "***" : ""),
      model: draftVal(d, "stt_model", stt.model),
      language: draftVal(d, "stt_lang", stt.language),
    },
    tts: {
      enabled: !!tts.enabled,
      base_url: draftVal(d, "tts_url", tts.base_url),
      api_key: draftVal(d, "tts_key", tts.key_set ? "***" : ""),
      model: draftVal(d, "tts_model", tts.model),
      voice: draftVal(d, "tts_voice", tts.voice),
      response_format: draftVal(d, "tts_fmt", tts.response_format || "mp3"),
      speed: Number.isFinite(spd) ? spd : 1.0,
    },
    task: {
      enabled: !!task.enabled,
      model: draftVal(d, "task_model", task.model),
      image_model: draftVal(d, "task_img", task.image_model),
    },
  };
}

function runVoiceTest(panel, WS, args) {
  const ai = panel._s.ai;
  return busyCall(panel, "ai:vtest", async () => {
    ai.voiceRes = await call(panel, WS.AI_VOICE_TEST, args);
    const g = await call(panel, WS.AI_VOICE_GET);
    if (g) ai.voice = g;
  });
}

async function voiceAction({ fn, el, ds, panel, WS, d }) {
  const ai = panel._s.ai;
  const cur = (ai.voice && ai.voice.voice) || {};
  const targets = cur.targets || [];
  switch (fn) {
    case "v_enable": return setVoice(panel, WS, { enabled: !!el.checked });
    case "v_answers": return setVoice(panel, WS, { speak_answers: !!el.checked });
    case "v_alerts": return setVoice(panel, WS, { speak_alerts: !!el.checked });
    case "v_mode": return setVoice(panel, WS, { mode: el.value === "all" ? "all" : "first" });
    case "v_tts": return setVoice(panel, WS, { tts_entity: String(el.value || "") });
    case "v_qfrom": case "v_qto": {
      // Keep partial quiet-hours edits in draft until both bounds are set or cleared.
      d[fn === "v_qfrom" ? "qf" : "qt"] = String(el.value || "");
      const q = { from: d.qf ?? (cur.quiet || {}).from ?? "", to: d.qt ?? (cur.quiet || {}).to ?? "" };
      if (!q.from !== !q.to) return panel._render();
      delete d.qf; delete d.qt;
      return setVoice(panel, WS, { quiet: q });
    }
    case "v_add": {
      const kind = ds.kind === "xiaoai" ? "xiaoai" : "media_player";
      const id = String(kind === "xiaoai" ? d.v_xa || "" : d.v_mp || "");
      if (!id || targets.some((t) => t.id === id)) return undefined;
      const cand = (ai.voice && ai.voice.candidates) || {};
      const hit = kind === "xiaoai" ? (cand.xiaoai || []).find((x) => x.did === id) : (cand.media_players || []).find((x) => x.id === id);
      d[kind === "xiaoai" ? "v_xa" : "v_mp"] = "";
      return setVoice(panel, WS, { targets: [...targets, { kind, id, name: (hit && hit.name) || "" }] });
    }
    case "v_remove": return setVoice(panel, WS, { targets: targets.filter((t) => t.id !== ds.id) });
    case "v_up": return setVoice(panel, WS, { targets: moveTarget(targets, ds.id, -1) });
    case "v_down": return setVoice(panel, WS, { targets: moveTarget(targets, ds.id, 1) });
    case "v_quick_add": {
      const cand = (ai.voice && ai.voice.candidates) || {};
      const taken = new Set(targets.map((t) => t.id));
      const avail = (cand.media_players || []).filter((p) => !taken.has(p.id));
      const picked = avail.find((p) => p.kind_hint === "homepod_ma" || p.recommended)
        || avail.find((p) => p.kind_hint === "cast" || p.via === "cast" || /nest/i.test(p.name || ""))
        || avail.find((p) => p.kind_hint === "homepod_atv" || p.via === "apple_tv" || /homepod/i.test(p.name || ""))
        || avail[0];
      const t = aiStrings(panel._effLang());
      if (!picked) { panel._toast(t.v_quick_none); return undefined; }
      const ttsList = cand.tts || [];
      const zhTts = ttsList.find((x) => /edge|unihome|azure|zh/i.test(x)) || ttsList[0] || "";
      const patch = { targets: [...targets, { kind: "media_player", id: picked.id, name: picked.name || "" }] };
      if (!cur.tts_entity && zhTts) patch.tts_entity = zhTts;
      return busyCall(panel, "ai:vquick", async () => {
        ai.voice = await call(panel, WS.AI_VOICE_SET, { voice: { ...cur, ...patch } });
        panel._toast(`${t.v_quick_added}${picked.name || picked.id}`);
      });
    }
    case "p_create": {
      const args = d.p_set_pref ? { set_preferred: true } : undefined;
      return busyCall(panel, "ai:pipe", async () => {
        const r = await call(panel, WS.AI_PIPELINE_CREATE, args);
        ai.pipeRes = r;
        const t = aiStrings(panel._effLang());
        panel._toast(`${r.action === "update" ? t.p_updated : t.p_made}${r.name || ""}`);
        const g = await call(panel, WS.AI_VOICE_GET);
        if (g) ai.voice = g;
      });
    }
    case "p_recipes": {
      const args = {};
      if (String(d.p_room || "").trim()) args.room = String(d.p_room).trim();
      if (String(d.p_speaker || "").trim()) args.speaker = String(d.p_speaker).trim();
      return busyCall(panel, "ai:recipes", async () => {
        ai.recipes = await call(panel, WS.AI_SHORTCUT_RECIPES, args);
      });
    }
    case "p_copy_json": case "p_copy_yaml": {
      const rec = ai.recipes || {};
      const txt = fn === "p_copy_json" ? ((rec.homepod_personal_request && rec.homepod_personal_request.json) || "") : (rec.homekit_local_yaml || "");
      if (txt && typeof navigator !== "undefined" && navigator.clipboard) {
        await navigator.clipboard.writeText(txt);
        panel._toast(aiStrings(panel._effLang()).p_copied);
      }
      return undefined;
    }
    case "p_test_hp": {
      const spk = String(d.p_speaker || (ai.recipes && ai.recipes.speaker) || "").trim();
      const args = spk && targets.some((t) => t.id === spk) ? { target: spk } : {};
      return runVoiceTest(panel, WS, args);
    }
    case "v_test":
      return runVoiceTest(panel, WS, ds.id ? { target: ds.id } : {});
  }
  return undefined;
}

export async function handleAction({ fn, el, ds, panel, WS }) {
  const s = panel._s;
  const ai = (s.ai = s.ai || {});
  const d = lazyDraft(panel, "ai");
  const lang = panel._effLang();
  const t = aiStrings(lang);
  if (fn.startsWith("v_") || fn.startsWith("p_create") || fn.startsWith("p_recipes") || fn.startsWith("p_copy_") || fn === "p_test_hp") return voiceAction({ fn, el, ds, panel, WS, d });
  if (fn === "va_scan") {
    return busyCall(panel, "ai:vaudit", async () => {
      ai.voiceAudit = await call(panel, WS.AI_VOICE_AUDIT);
    });
  }
  if (fn === "va_fix") {
    const pendingItems = ((ai.voiceAudit && ai.voiceAudit.alias_fixes) || []).filter((x) => !x.already_aliased && x.entity_id && x.suggested_alias);
    const args = pendingItems.length ? { items: pendingItems.map((x) => ({ entity_id: x.entity_id, alias: x.suggested_alias })) } : {};
    return busyCall(panel, "ai:vfix", async () => {
      const r = await call(panel, WS.AI_VOICE_FIX, args);
      ai.voiceFixRes = r;
      if (r && r.audit) ai.voiceAudit = r.audit;
      panel._toast(`${t.va_fixed}${r.count ?? 0}`);
    });
  }
  if (fn.startsWith("xa_")) {
    return busyCall(panel, "ai:xa", async () => {
      if (fn === "xa_refresh") {
        const [st, sp] = await Promise.all([call(panel, WS.XA_STATUS), call(panel, WS.XA_SPEAKERS)]);
        ai.xa = st || ai.xa;
        ai.xaSpeakers = (sp && sp.speakers) || [];
      } else if (fn === "xa_enable") {
        const r = await call(panel, WS.XA_SETTINGS_SET, { enabled: !!el.checked });
        ai.xa = { ...(ai.xa || {}), settings: (r && r.settings) || { ...(ai.xa?.settings || {}), enabled: !!el.checked } };
      } else if (fn === "xa_trigger_save") {
        const trig = String(d.xa_trigger || "").trim();
        if (!trig) return;
        const r = await call(panel, WS.XA_SETTINGS_SET, { triggers: [trig] });
        ai.xa = { ...(ai.xa || {}), settings: (r && r.settings) || ai.xa?.settings };
        panel._toast(panel.t.saved);
      } else if (fn === "xa_speaker") {
        const did = ds.did || "";
        if (!did) return;
        const enabled = !!el.checked;
        const r = await call(panel, WS.XA_SPEAKER_SET, { did, enabled });
        ai.xa = { ...(ai.xa || {}), settings: (r && r.settings) || ai.xa?.settings };
        ai.xaSpeakers = (ai.xaSpeakers || []).map((sp) => (sp.did === did ? { ...sp, enabled } : sp));
      }
    });
  }
  if (fn === "sp_stt_en" || fn === "sp_tts_en" || fn === "sp_task_en" || fn === "sp_save") {
    const payload = speechDraftPayload(ai.voice || {}, d);
    if (fn === "sp_stt_en") payload.stt.enabled = !!el.checked;
    else if (fn === "sp_tts_en") payload.tts.enabled = !!el.checked;
    else if (fn === "sp_task_en") payload.task.enabled = !!el.checked;
    const body = fn === "sp_stt_en" ? { stt: payload.stt } : fn === "sp_tts_en" ? { tts: payload.tts } : fn === "sp_task_en" ? { task: payload.task } : payload;
    return busyCall(panel, "ai:speech", async () => {
      ai.voice = await call(panel, WS.AI_VOICE_SET, body);
      for (const k of SPEECH_DRAFT_KEYS) delete d[k];
      if (fn === "sp_save") panel._toast(t.sp_saved);
    });
  }
  switch (fn) {
    case "refresh": ai.lastErr = ""; return refresh(panel, WS);
    case "enable": return setOpt(panel, WS, "ai_enabled", !!el.checked);
    case "steward": return setOpt(panel, WS, "ai_steward", !!el.checked);
    case "resume": return setOpt(panel, WS, "ai_actions_enabled", true);
    case "model": return setOpt(panel, WS, "ai_model", String(el.value || ""));
    case "preset": {
      const pid = String(el.value || "");
      const p = ((ai.st && ai.st.presets) || []).find((x) => x.id === pid);
      if (!p) return undefined;
      const opts = { ai_base_url: p.base_url || "", ai_protocol: p.protocol || "auto" };
      if (p.default_model) opts.ai_model = p.default_model;
      const r = await call(panel, WS.AI_SETTINGS_SET, { options: opts });
      ai.settings = (r && r.options) || ai.settings;
      return refresh(panel, WS);
    }
    case "stop": await call(panel, WS.AI_STOP); return refresh(panel, WS);
    case "detect": {
      return busyCall(panel, "ai:detect", async () => {
        const r = await call(panel, WS.AI_DETECT);
        panel._toast(r && r.found ? `${t.found}: ${r.found.base_url || ""}` : t.not_found);
        await load(panel, WS);
      });
    }
    case "models": {
      return busyCall(panel, "ai:models", async () => {
        const r = await call(panel, WS.AI_MODELS);
        ai.models = (r && r.models) || [];
        if (!ai.models.length) panel._toast(t.no_models);
      });
    }
    case "preview": {
      const text = String(d.text || "").trim();
      if (!text) return;
      return busyCall(panel, "ai:preview", async () => {
        const r = await call(panel, WS.AI_PLAN, { text, language: lang });
        ai.preview = r || {};
        ai.result = null;
        if (r && r.error) ai.lastErr = r.error;
      });
    }
    case "run": {
      const pid = ai.preview && ai.preview.plan_id;
      if (!pid) return;
      return busyCall(panel, "ai:run", async () => {
        const r = await call(panel, WS.AI_RUN, { plan_id: pid, confirm: true });
        ai.result = r || {};
        ai.preview = null;
        d.text = "";
        await load(panel, WS);
      });
    }
    case "discard": {
      const pid = ai.preview && ai.preview.plan_id;
      if (pid) await call(panel, WS.AI_DISCARD, { plan_id: pid });
      ai.preview = null;
      return refresh(panel, WS);
    }
    case "clear": ai.preview = null; ai.result = null; return panel._render();
    case "p_confirm": {
      ai.result = await call(panel, WS.AI_RUN, { plan_id: ds.pid, confirm: true });
      return refresh(panel, WS);
    }
    case "p_reject": await call(panel, WS.AI_DISCARD, { plan_id: ds.pid }); return refresh(panel, WS);
    case "undo": {
      const args = ds.batch !== undefined && ds.batch !== "" ? { batch: Number(ds.batch) } : {};
      const r = await call(panel, WS.AI_UNDO, args);
      panel._toast(`${t.undo}: ${(r && r.done ? r.done.length : 0)}`);
      return refresh(panel, WS);
    }
    case "compile": {
      const text = String(d.rule || "").trim();
      if (!text) return;
      return busyCall(panel, "ai:compile", async () => {
        await call(panel, WS.AI_RULE_COMPILE, { text, language: lang });
        d.rule = "";
        const rr = await call(panel, WS.AI_RULES);
        ai.st = { ...ai.st, rule_list: (rr && rr.rules) || [] };
        panel._toast(t.rule_made);
      });
    }
    case "rule_approve": case "rule_disable": case "rule_delete": {
      if (fn === "rule_delete" && typeof window !== "undefined" && window.confirm && !window.confirm(t.delete_q)) return;
      const type = { rule_approve: WS.AI_RULE_APPROVE, rule_disable: WS.AI_RULE_DISABLE, rule_delete: WS.AI_RULE_DELETE }[fn];
      const r = await call(panel, type, { rule_id: ds.rid });
      ai.st = { ...ai.st, rule_list: (r && r.rules) || [] };
      return panel._render();
    }
    case "allow": {
      const allowed = !!el.checked;
      const r = await call(panel, WS.AI_ALLOW, { did: ds.did, allowed });
      const list = (r && r.allowed) || [];
      ai.st = { ...ai.st, allowed: list, devices: (ai.st.devices || []).map((x) => ({ ...x, allowed: list.includes(x.did) })) };
      return panel._render();
    }
    case "allow_all": {
      const allowed = ds.on === "1";
      const devs = (ai.st && ai.st.devices) || [];
      const dids = devs.filter((x) => (allowed ? x.has_spec !== false : x.allowed)).map((x) => x.did);
      if (!dids.length) return undefined;
      return busyCall(panel, "ai:allow", async () => {
        const r = await call(panel, WS.AI_ALLOW, { dids, allowed });
        const allowSet = new Set((r && r.allowed) || []);
        ai.st = { ...ai.st, allowed: [...allowSet], devices: devs.map((x) => ({ ...x, allowed: allowSet.has(x.did) })) };
      });
    }
  }
  return undefined;
}
