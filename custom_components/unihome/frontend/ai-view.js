// AI control view: command preview, execution, confirmations, audit undo, rules, steward, and device permissions.
// Talks to ws/ai.py commands via the panel WS map.
import { AI_STR, aiLangLoaded, ensureAiLang, resolveAiLangCode } from "./ai-i18n.js";
import { bannerHtml, busyCall, copyText, detailsBox, detailsCss, draftOr, esc as _esc, fieldHtml, fmtTs, isZhLang, lazyDraft, loadingMarkup, opt, pickLocale, swRow, useCss , groupBy } from "./view-utils.js";

export const RISKS = ["lock", "opener", "valve", "heater", "cooking", "alarm", "camera"];
const OPS = { eq: "=", ne: "≠", gt: ">", ge: "≥", lt: "<", le: "≤" };
const SPEECH_DRAFT_KEYS = ["stt_url", "stt_key", "stt_model", "stt_lang", "tts_url", "tts_key", "tts_model", "tts_voice", "tts_fmt", "tts_speed", "task_model", "task_img"];
const AI_CSS = `.ai-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}.ai-page .card,.ai-page .banner,.ai-page .row,.ai-page .form,.ai-page .field{min-inline-size:0;max-inline-size:100%}.ai-page .form{max-width:none}.ai-page .card>p.muted{margin-top:0}.ai-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}.ai-page .banner{border:1px solid var(--uh-div)}.ai-page .banner.warn{border-color:color-mix(in oklab,var(--uh-warn) 28%,var(--uh-div))}.ai-page .banner.err{border-color:color-mix(in oklab,var(--uh-err) 28%,var(--uh-div))}.ai-page textarea{width:100%;box-sizing:border-box;resize:vertical}.ai-page h3{font-size:13.5px;font-weight:600;margin:14px 0 6px}.ai-dev.risky{border-inline-start:3px solid var(--uh-warn);padding-inline-start:10px;border-radius:0 8px 8px 0;background:color-mix(in oklab,var(--uh-warn) 5%,transparent)}.ai-room+.ai-room{margin-top:10px;padding-top:6px;border-top:1px dashed var(--uh-div)}.ai-rule{margin-top:12px;background:color-mix(in oklab,var(--uh-s2) 38%,var(--uh-s1));border:1px solid var(--uh-div)}.ai-preview,.ai-result{padding:12px 14px;border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 42%,var(--uh-s1));border:1px solid var(--uh-div)}.ai-audit{font-size:13px;font-variant-numeric:tabular-nums}.ai-audit-list{max-height:360px;overflow-y:auto;overflow-anchor:none;contain:layout style;scrollbar-width:thin}.ai-time-range{display:flex;align-items:center;gap:6px;flex-wrap:wrap}.ai-time-range input[type="time"]{width:auto;min-width:110px;flex:1 1 110px}.ai-page .my6{margin:6px 0}.ai-page .my8{margin:8px 0}.ai-page .mt8{margin-top:8px}.ai-page .mt10{margin-top:10px}.ai-page .mb8{margin-bottom:8px}.ai-meta-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:8px;margin:10px 0 12px}.ai-meta-cell{padding:8px 11px;border-radius:11px;background:color-mix(in oklab,var(--uh-s2) 48%,var(--uh-s1));border:1px solid var(--uh-div);display:grid;gap:3px;min-inline-size:0}.ai-meta-cell small{font-size:11.5px;color:var(--uh-sec)}.ai-meta-cell .v{font-size:13px;overflow-wrap:anywhere}.ai-presets{padding-top:12px;margin-top:2px;border-top:1px solid var(--uh-div)}${detailsCss("ai-details", ";overflow:clip")}.ai-tabpanel[hidden]{display:none}@media(max-width:640px){.ai-page .card>h2{flex-wrap:wrap;row-gap:6px}.ai-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.ai-page .btn{white-space:nowrap}.ai-page .row{gap:8px}}`;

const SRC_ZH = { panel: "面板指令", conversation: "语音对话", rule: "自动规则", steward: "AI 管家", service: "服务调用", voice: "语音播报", undo: "撤销回退" };
const VIA_ZH = { xiaoai: "小爱音箱", apple_tv: "Apple TV / HomePod", cast: "Google Cast", sonos: "Sonos", homekit_controller: "HomeKit", dlna_dmr: "DLNA", xiaomi_miot: "小米生态", music_assistant: "Music Assistant (AirPlay 2 推荐)", esphome: "ESPHome 语音卫星" };
const VIA_EN = { music_assistant: "Music Assistant (AirPlay 2 recommended)", esphome: "ESPHome Voice Satellite" };
const SKIP_ZH = { cooldown: "冷却保护中", rate_limit: "已达每小时上限", quiet_hours: "免打扰时段", disabled: "未启用", no_targets: "未配置播报设备", actions_stopped: "AI 操作已暂停", idle: "空闲", online: "在线", offline: "离线", running: "运行中", cached: "已缓存", dry_run: "预演模拟" };

export function aiStrings(lang) {
  const resolved = lang ? AI_STR[resolveAiLangCode(lang)] : null;
  return resolved ? { ...AI_STR.en, ...resolved } : { ...AI_STR.en };
}

const aiSw = (fn, checked, label, esc) => swRow(`data-ch="lazy" data-mod="ai" data-fn="${fn}"`, checked, label, esc);
const ab = (fn, label, { cls = "btn sm", ic = "", dis = false, attrs = "" } = {}) =>
  `<button class="${cls}" data-a="lazy" data-mod="ai" data-fn="${fn}"${attrs ? ` ${attrs}` : ""}${dis ? " disabled" : ""}>${ic}${label}</button>`;
const draftVal = (d, dk, fb) => String(draftOr(d, dk, fb));
const fmtDictZh = (dict, v, isZh) => {
  const s = String(v ?? "");
  return isZh && s ? (dict[s.trim().toLowerCase()] || s) : s;
};

function fmtAiVia(v, lang) {
  const s = String(v ?? "");
  return s ? (pickLocale({ zh: VIA_ZH, en: VIA_EN }, lang)[s.trim().toLowerCase()] || s) : s;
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
  const rid = `data-rid="${esc(r.id)}"`;
  const acts = [
    st !== "enabled" ? ab("rule_approve", esc(s.approve), { cls: "btn sm pri", ic: icon("check", 15), attrs: rid }) : ab("rule_disable", esc(s.pause), { ic: icon("pause", 15), attrs: rid }),
    ab("rule_delete", esc(s.delete), { cls: "btn sm danger", ic: icon("delete-outline", 15), attrs: rid }),
  ];
  return `<div class="card ai-rule"><h2>${icon("timer-outline", 18)}<span>${esc(r.name || s.rule)}</span><span class="sp"></span><span class="pill ${pill}">${esc(s["r_" + st] || st)}</span></h2>
${r.text ? `<p class="muted">“${esc(r.text)}”</p>` : ""}${r.summary ? `<p>${esc(r.summary)}</p>` : ""}
${r.error ? bannerHtml(icon, "err", esc(r.error)) : ""}
<div class="kv"><span>${esc(s.when)}</span><span>${list(r.triggers, triggerText)}</span>
<span>${esc(s.only_if)}</span><span>${list(r.conditions, conditionText)}</span>
<span>${esc(s.then)}</span><span>${list(r.actions, actionText)}</span>
<span>${esc(s.limits)}</span><span class="num">${esc(s.cooldown)} ${esc(r.cooldown_s ?? "–")} ${esc(s.sec)} · ${esc(s.per_hour)} ${esc(r.max_per_hour ?? "–")}</span>
${r.last_run ? `<span>${esc(s.last_run)}</span><span class="num">${esc(fmtTs(r.last_run))} · ${esc(s.runs_hour)} ${esc(r.runs_last_hour ?? 0)}</span>` : ""}
${r.skipped ? `<span>${esc(s.skipped)}</span><span>${esc(fmtDictZh(SKIP_ZH, r.skipped, isZh))}</span>` : ""}</div>
<div class="acts mt">${acts.join("")}</div></div>`;
}

function voiceCard(v, res, s, esc, icon, b, d, isZh = false, lang = "en") {
  if (!v || !v.voice) return "";
  const c = v.voice, cand = v.candidates || {}, tg = c.targets || [], known = new Map();
  for (const p of cand.media_players || []) known.set(p.id, p);
  for (const x of cand.xiaoai || []) known.set(x.did, { name: x.name, via: "XiaoAI" });
  const taken = new Set(tg.map((t) => t.id));
  const mpAvail = (cand.media_players || []).filter((p) => !taken.has(p.id));
  const mpOpts = mpAvail.map((p) => opt(p.id, `${p.name}${p.via ? ` (${fmtAiVia(p.via, lang)})` : ""}${p.kind_hint === "homepod_ma" || p.recommended ? ` · ${s.v_recommended}` : ""}`, false, false, esc)).join("");
  const xaOpts = (cand.xiaoai || []).filter((x) => !taken.has(x.did)).map((x) => opt(x.did, x.name, false, false, esc)).join("");
  const hasQuickTarget = mpAvail.some((p) => p.kind_hint === "homepod_ma" || p.kind_hint === "homepod_atv" || /homepod|nest|cast|airplay|apple_tv|music_assistant/i.test(`${p.kind_hint || ""} ${p.via || ""} ${p.name || ""} ${p.id || ""}`));
  const att = (res && res.attempts) || (v.last && v.last.attempts) || [];
  const attById = new Map(att.map((x) => [x.id, x]));
  const row = (t, i) => {
    const k = known.get(t.id) || {}, a = attById.get(t.id), idA = `data-id="${esc(t.id)}"`;
    const latTxt = a && (a.tts_ms || a.play_ms) ? ` (${a.tts_ms || 0}+${a.play_ms || 0} ms)` : "";
    const mark = a ? `<span class="pill ${a.ok ? "ok" : "err"}" title="${esc(a.method || a.error || "")}">${esc(a.ok ? s.ok : s.failed)}${a.method ? ` · ${esc(a.method)}` : ""}${latTxt}${a.error ? `: ${esc(a.error)}` : ""}</span>` : "";
    return `<div class="row"><span class="muted num">${i + 1}</span><span><b>${esc(t.name || k.name || t.id)}</b> <code>${esc(t.id)}</code>${k.via ? ` <span class="pill">${esc(fmtAiVia(k.via, lang))}</span>` : ""}${k.kind_hint === "homepod_ma" || k.recommended ? ` <span class="pill ok">${esc(s.v_recommended)}</span>` : ""}</span>${mark}<span class="sp"></span>
${ab("v_up", icon("chevron-up", 18), { cls: "ib", dis: i === 0, attrs: `${idA} title="${esc(s.v_up)}" aria-label="${esc(s.v_up)}"` })}
${ab("v_down", icon("chevron-down", 18), { cls: "ib", dis: i === tg.length - 1, attrs: `${idA} title="${esc(s.v_down)}" aria-label="${esc(s.v_down)}"` })}
${ab("v_test", esc(s.v_test), { ic: icon("play", 15), dis: b.has("ai:vtest"), attrs: idA })}
${ab("v_remove", icon("delete-outline", 18), { cls: "ib", attrs: `${idA} title="${esc(s.delete)}" aria-label="${esc(s.delete)}"` })}</div>`;
  };
  const tts = cand.tts || [], q = { from: d.qf ?? (c.quiet || {}).from ?? "", to: d.qt ?? (c.quiet || {}).to ?? "" };
  const pick = (key, opts, kind, ph) => (opts ? `<div class="acts"><select data-bind="lazy.ai.${key}" aria-label="${esc(ph)}"><option value="">${esc(ph)}</option>${opts}</select>${ab("v_add", esc(s.v_add), { ic: icon("plus", 15), attrs: `data-kind="${kind}"` })}</div>` : "");
  const failed = res && !res.ok;
  const resTel = res && (res.method || res.tts_ms || res.play_ms) ? ` <span class="pill">${esc(s.v_method)}: <code>${esc(res.method || "–")}</code> · ${esc(s.v_tts_ms)} <span class="num">${esc(res.tts_ms || 0)} ms</span> · ${esc(s.v_play_ms)} <span class="num">${esc(res.play_ms || 0)} ms</span></span>` : "";
  const note = res ? `<p class="${failed ? "err" : "muted"}">${esc(failed ? (res.skipped ? `${s.failed}: ${fmtDictZh(SKIP_ZH, res.skipped, isZh)}` : s.v_failed) : s.v_spoken)}${resTel}</p>${failed && res.hint ? bannerHtml(icon, "warn", `<b>${esc(s.v_hint_lbl)}:</b> ${esc(res.hint)}`, { cls: "my6" }) : ""}` : "";
  return `<div class="card"><h2>${icon("speaker")}<span>${esc(s.v_title)}</span><span class="sp"></span>
${hasQuickTarget ? ab("v_quick_add", esc(s.v_quick_add), { cls: "btn sm pri", ic: icon("plus", 15), dis: b.has("ai:vquick") }) : ""}
${ab("v_test", esc(s.v_test_all), { ic: icon("play", 15), dis: b.has("ai:vtest") || !tg.length, attrs: 'data-id=""' })}</h2>
<p class="muted">${esc(s.v_hint)}</p>
${aiSw("v_enable", c.enabled, s.v_enable, esc)}${aiSw("v_answers", c.speak_answers, s.v_answers, esc)}${aiSw("v_alerts", c.speak_alerts, s.v_alerts, esc)}
<h3>${esc(s.v_targets)}</h3>${tg.length ? tg.map(row).join("") : `<p class="muted">${esc(s.v_none)}</p>`}
${pick("v_mp", mpOpts, "media_player", s.v_add_mp)}${pick("v_xa", xaOpts, "xiaoai", s.v_add_xa)}${note}
<div class="form-grid">${fieldHtml(esc(s.v_mode), `<select data-ch="lazy" data-mod="ai" data-fn="v_mode">${opt("first", s.v_mode_first, c.mode !== "all", false, esc)}${opt("all", s.v_mode_all, c.mode === "all", false, esc)}</select>`)}
${fieldHtml(esc(s.v_tts), `<select data-ch="lazy" data-mod="ai" data-fn="v_tts">${opt("", s.v_tts_auto, !c.tts_entity, false, esc)}${tts.map((t) => opt(t, t, c.tts_entity === t, false, esc)).join("")}</select>`)}
${fieldHtml(esc(s.v_quiet), `<span class="ai-time-range"><input type="time" data-ch="lazy" data-mod="ai" data-fn="v_qfrom" value="${esc(q.from || "")}" aria-label="${esc(s.v_quiet)}"> – <input type="time" data-ch="lazy" data-mod="ai" data-fn="v_qto" value="${esc(q.to || "")}" aria-label="${esc(s.v_quiet)}"></span>`, "span2")}</div></div>`;
}

function speechCard(v, s, esc, icon, b, d) {
  if (!v) return "";
  const stt = v.stt || {}, tts = v.tts || {}, task = v.task || {};
  const inp = (dk, cur, ph, type = "text") => `<input type="${type}" data-bind="lazy.ai.${dk}" value="${esc(draftVal(d, dk, cur))}" placeholder="${esc(ph || "")}">`;
  const flds = (rows) => `<div class="form-grid my6">${rows.map(([lbl, dk, cur, ph, tp]) => fieldHtml(esc(lbl), inp(dk, cur, ph, tp))).join("")}</div>`;
  const curFmt = draftVal(d, "tts_fmt", tts.response_format || "mp3");
  const fmtOpts = ["mp3", "wav", "opus", "aac", "flac"].map((f) => opt(f, f, curFmt === f, false, esc)).join("");
  const taskBlock = v.task_supported === false ? "" : `${aiSw("sp_task_en", !!task.enabled, s.sp_task, esc)}${flds([[s.model, "task_model", task.model, "gpt-4o-mini"], [s.sp_img_model, "task_img", task.image_model, "dall-e-3"]])}`;
  return `<div class="card"><h2>${icon("translate")}<span>${esc(s.sp_title)}</span></h2>
<p class="muted">${esc(s.sp_hint)}</p>
${aiSw("sp_stt_en", !!stt.enabled, s.sp_stt, esc)}${flds([[s.sp_base, "stt_url", stt.base_url, "https://api.siliconflow.cn/v1"], [s.sp_key, "stt_key", "", stt.key_set ? "***" : s.key_none, "password"], [s.model, "stt_model", stt.model, "whisper-1"], [s.sp_lang, "stt_lang", stt.language, "zh"]])}
${aiSw("sp_tts_en", !!tts.enabled, s.sp_tts, esc)}${flds([[s.sp_base, "tts_url", tts.base_url, "https://api.siliconflow.cn/v1"], [s.sp_key, "tts_key", "", tts.key_set ? "***" : s.key_none, "password"], [s.model, "tts_model", tts.model, "gpt-realtime-2.1-mini"], [s.sp_voice, "tts_voice", tts.voice, "alloy"]])}
<div class="form-grid my6">${fieldHtml(esc(s.sp_fmt), `<select data-bind="lazy.ai.tts_fmt">${fmtOpts}</select>`)}${fieldHtml(esc(s.sp_speed), `<input type="number" step="0.05" min="0.25" max="4" data-bind="lazy.ai.tts_speed" value="${esc(draftVal(d, "tts_speed", tts.speed ?? 1.0))}">`)}</div>
${taskBlock}
<div class="acts mt">${ab("sp_save", esc(s.sp_save), { cls: "btn pri", ic: b.has("ai:speech") ? icon("refresh", 16, "spin") : icon("check", 16), dis: b.has("ai:speech") })}</div></div>`;
}

function pipelineCard(v, res, recipes, on, s, esc, icon, b, d) {
  const p = (v && v.pipeline) || {};
  if (p.available === false) return "";
  const pill = p.exists ? `<span class="pill ok">${esc(s.p_ready)}</span>` : `<span class="pill warn">${esc(s.p_missing)}</span>`;
  const warn = res && res.warnings && res.warnings.length ? bannerHtml(icon, "warn", `${esc(s.p_warn)} <code>${esc(res.warnings.join(", "))}</code>`) : "";
  const candPlayers = (v && v.candidates && v.candidates.media_players) || [];
  const roomVal = draftOr(d, "p_room", recipes && recipes.room);
  const spkVal = draftOr(d, "p_speaker", (recipes && recipes.speaker) || (candPlayers[0] && candPlayers[0].id));
  const m1 = recipes && recipes.iphone_assist, m2 = recipes && recipes.homepod_personal_request, yamlTxt = (recipes && recipes.homekit_local_yaml) || "";
  const ol = (xs) => (xs ? `<ol class="plan">${xs.map((st) => `<li>${esc(st)}</li>`).join("")}</ol>` : "");
  const guideBody = recipes ? `<div class="mt8" style="display:grid;gap:10px">
    <div><b>${esc(s.p_mode1)}</b>${ol(m1 && m1.steps)}</div>
    <div><b>${esc(s.p_mode2)}</b>
      <div class="acts my6">
        <input data-bind="lazy.ai.p_room" value="${esc(roomVal)}" placeholder="${esc(s.p_room_ph)}" aria-label="${esc(s.p_room_ph)}">
        <select data-bind="lazy.ai.p_speaker" aria-label="${esc(s.p_speaker_lbl)}"><option value="">${esc(s.p_speaker_lbl)}</option>${candPlayers.map((mp) => opt(mp.id, mp.name, spkVal === mp.id, false, esc)).join("")}</select>
        ${ab("p_recipes", esc(s.refresh), { ic: icon("refresh", 14, b.has("ai:recipes") ? "spin" : ""), dis: b.has("ai:recipes") })}
      </div>
      ${ol(m2 && m2.steps)}
      ${m2 && m2.json ? `<pre>${esc(m2.json)}</pre><div class="acts">${ab("p_copy_json", esc(s.p_copy_json), { ic: icon("text-box-outline", 14) })}${ab("p_test_hp", esc(s.p_test_hp), { cls: "btn sm pri", ic: icon("play", 14), dis: b.has("ai:vtest") })}</div>` : ""}
    </div>
    <div><b>${esc(s.p_mode3)}</b>${yamlTxt ? `<pre>${esc(yamlTxt)}</pre><div class="acts">${ab("p_copy_yaml", esc(s.p_copy_yaml), { ic: icon("text-box-outline", 14) })}</div>` : ""}</div>
  </div>` : `<div class="acts mt8">${ab("p_recipes", esc(s.p_recipes_load), { cls: "btn sm pri", ic: b.has("ai:recipes") ? icon("refresh", 14, "spin") : icon("text-box-outline", 14), dis: b.has("ai:recipes") })}</div>`;
  return `<div class="card"><h2>${icon("robot-outline")}<span>${esc(s.p_title)}</span><span class="sp"></span>${pill}${p.exists && p.is_preferred ? `<span class="pill ok">${esc(s.p_preferred)}</span>` : ""}${p.exists && p.prefer_local_intents ? `<span class="pill">${esc(s.p_local)}</span>` : ""}</h2>
<p class="muted">${esc(s.p_hint)}</p>${warn}
${swRow('data-bind="lazy.ai.p_set_pref"', !!d.p_set_pref, s.p_set_pref, esc)}
<div class="acts mt">${ab("p_create", esc(s.p_create), { cls: "btn pri", ic: b.has("ai:pipe") ? icon("refresh", 16, "spin") : icon("plus", 16), dis: !on || b.has("ai:pipe") })}</div>
${detailsBox("ai-details", "lazy.ai.p_guide_open", d.p_guide_open !== undefined ? d.p_guide_open : !!recipes, `${icon("information-outline", 16)}<span>${esc(s.p_guide)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`, guideBody)}</div>`;
}

function voiceAuditCard(audit, fixRes, s, esc, icon, b) {
  const rep = audit || null;
  const dups = (rep && rep.duplicate_names_in_room) || [], phs = (rep && rep.placeholder_names) || [], aliases = (rep && rep.room_prefix_aliases) || [];
  const gangs = (rep && rep.generic_gang_entities) || {}, budget = (rep && rep.homekit_budget) || {};
  const fixable = (rep && rep.alias_fixes) ? rep.alias_fixes.filter((x) => !x.already_aliased) : [];
  const allClean = rep && !dups.length && !phs.length && !aliases.length && !(gangs.count > 0) && !budget.over_150_bridge_limit;
  const metrics = [
    [s.va_dups, dups.length, dups.length ? "warn" : "ok"],
    [s.va_placeholders, phs.length, phs.length ? "warn" : "ok"],
    [s.va_aliases, aliases.length, aliases.length ? "pri" : "ok"],
    [s.va_gangs, gangs.count || 0, gangs.count ? "warn" : "ok"],
    [s.va_hk_budget, `${budget.included_devices ?? 0} / 150`, budget.over_150_bridge_limit ? "err" : "ok"],
  ];
  return `<div class="card"><h2>${icon("magnify")}<span>${esc(s.va_title)}</span><span class="sp"></span>
    ${ab("va_scan", esc(s.va_scan), { ic: b.has("ai:vaudit") ? icon("refresh", 14, "spin") : icon("magnify", 14), dis: b.has("ai:vaudit") })}
    ${rep && fixable.length ? ab("va_fix", `${esc(s.va_fix_all)} (${esc(fixable.length)})`, { cls: "btn sm pri", ic: icon("check", 14), dis: b.has("ai:vfix") }) : ""}
  </h2>
  <p class="muted">${esc(s.va_hint)}</p>
  ${fixRes ? bannerHtml(icon, "ok", `${esc(s.va_fixed)}${esc(fixRes.count ?? 0)}`, { cls: "mb8" }) : ""}
  ${rep ? `${allClean ? bannerHtml(icon, "ok", esc(s.va_ok)) : `<div class="acts mb8">${metrics.map(([lbl, val, c]) => `<span class="pill ${c} num">${esc(lbl)}: ${esc(val)}</span>`).join("")}</div>`}${budget.over_150_bridge_limit ? bannerHtml(icon, "warn", esc(s.va_hk_over), { cls: "mb8" }) : ""}${aliases.slice(0, 8).map((a) => `<div class="row"><div class="name"><b>${esc(a.name)}</b><small>${esc(a.room)} → <code>${esc(a.suggested_alias)}</code></small></div>${a.already_aliased ? `<span class="pill ok">${esc(s.va_aliased)}</span>` : ""}</div>`).join("")}` : ""}
  </div>`;
}

function xiaoaiCard(xa, speakers, s, esc, icon, b, d, ai, isZh) {
  const st = xa || null, spList = Array.isArray(speakers) ? speakers : [], cfg = (st && st.settings) || {};
  const trig = draftOr(d, "xa_trigger", (Array.isArray(cfg.triggers) && cfg.triggers[0]) || "管家");
  const xaBusy = b.has("ai:xa"), xaErr = (ai && ai.xaErr) || "";
  const noSession = (st && st.session_ok === false) || /xiaoai_no_session|no session xiaoai|passtoken/i.test(xaErr);
  const qrHelp = noSession
    ? bannerHtml(icon, "warn", `<div>${esc(isZh ? "小爱接口需要小米账号扫码登录颁发的 passToken；若当前为 OAuth 登录、从官方 xiaomi_home 导入或仅本地模式，不会包含该凭据，请到「高级 → 云账号」改用米家 App 扫码登录。" : "XiaoAI requires a passToken from Xiaomi App QR login (OAuth or official xiaomi_home import does not include it). Re-login with QR code under Advanced → Cloud Account.")}</div><button class="btn sm mt" data-a="nav" data-p="cloud">${esc(isZh ? "前往云账号扫码" : "Open Cloud Login")}</button>`, { cls: "my8" })
    : (xaErr ? bannerHtml(icon, "err", esc(xaErr), { cls: "my8" }) : "");
  return `<div class="card"><h2>${icon("speaker")}<span>${esc(s.xa_title)}</span><span class="sp"></span>
    ${st ? `<span class="pill ${st.session_ok ? "ok" : "warn"}">${esc(st.session_ok ? s.xa_session_ok : s.xa_session_no)}</span>` : ""}
    ${ab("xa_refresh", esc(st ? s.xa_speakers_load : s.xa_load), { ic: icon("refresh", 14, xaBusy ? "spin" : ""), dis: xaBusy })}
  </h2>
  <p class="muted">${esc(s.xa_hint)}</p>
  ${qrHelp}
  ${st ? `${aiSw("xa_enable", !!cfg.enabled, s.xa_enable, esc)}
  <div class="acts mt">
    <label class="field" style="flex:1;min-width:160px"><span>${esc(s.xa_trigger)}</span><input data-bind="lazy.ai.xa_trigger" value="${esc(trig)}" maxlength="8"></label>
    ${ab("xa_trigger_save", esc(s.xa_trigger_save), { ic: icon("check", 14), dis: xaBusy })}
  </div>
  <h3>${esc(s.xa_speakers)}</h3>
  ${spList.length ? spList.map((sp) => `<div class="row"><div class="name"><b>${esc(sp.name || sp.did)}</b><small><code>${esc(sp.did)}</code>${sp.hardware ? ` · ${esc(sp.hardware)}` : ""}</small></div>${swRow(`data-ch="lazy" data-mod="ai" data-fn="xa_speaker" data-did="${esc(sp.did)}"`, !!sp.enabled, s.xa_opt_in, esc)}</div>`).join("") : `<p class="muted">${esc(s.xa_none)}</p>`}` : ""}
  </div>`;
}

function undoable(r) {
  return r.ok && r.kind === "set" && !r.undone && r.before != null && r.source !== "undo";
}

const _AI_TAB_CACHE = new WeakMap();

export function render({ data, busy, esc = _esc, icon, draft, lang, rooms, panel }) {
  const s = aiStrings(lang);
  const isZh = isZhLang(lang);
  if (!data || !data.st) return loadingMarkup(icon, s.loading, esc);
  const cssHtml = useCss(panel, "data-uh-ai-css", AI_CSS);
  const st = data.st, d = draft || {}, b = busy || new Set();
  const resolvedLang = resolveAiLangCode(lang);
  const langReady = !resolvedLang || aiLangLoaded(resolvedLang);
  if (!langReady && panel && panel._aiLangFailed !== resolvedLang && panel._aiLangLoading !== resolvedLang) {
    panel._aiLangLoading = resolvedLang;
    ensureAiLang(resolvedLang)
      .then(() => {
        panel._aiLangLoading = "";
        if (!panel._dc && panel.isConnected !== false) panel._render?.(1);
      })
      .catch(() => {
        panel._aiLangLoading = "";
        panel._aiLangFailed = resolvedLang;
      });
  }
  let rec = _AI_TAB_CACHE.get(data);
  if (!rec) { rec = {}; _AI_TAB_CACHE.set(data, rec); }
  const cachedTab = (slot, key, build) => {
    const prev = rec[slot];
    if (prev && prev.key.length === key.length && prev.key.every((x, i) => x === key[i])) return prev.val;
    const val = build();
    rec[slot] = { key, val };
    return val;
  };
  const devs = st.devices || [];
  const spin = (k, ic) => (b.has(k) ? icon("refresh", 16, "spin") : icon(ic, 16));
  const on = !!st.enabled, acts = !!st.actions_enabled;
  const steward = st.steward || {};
  const lastErr = data.lastErr || (steward.last && steward.last.error) || "";
  const offBanner = on ? "" : bannerHtml(icon, "warn", esc(s.off_banner), { size: 18 });
  const pend = st.pending_list || [];
  const rules = st.rule_list || [];
  let allowedN = 0;
  for (const x of devs) if (x.allowed) allowedN++;

  const ctrlInner = cachedTab("ctrl", [
    resolvedLang, langReady, esc, icon, st, data.models, data.settings, lastErr, data.preview, data.result,
    d.text || "", d.qs_open, d.qs_preset || "", d.qs_key || "", d.qs_model || "", d.qs_allow_safe, d.qs_sync_gemini, d.qs_steward,
    b.has("ai:detect"), b.has("ai:models"), b.has("ai:preview"), b.has("ai:run"), b.has("ai:qsetup"),
  ], () => {
    const models = data.models || [];
    const presets = st.presets || [];
    const presetSel = presets.length ? fieldHtml(esc(s.preset), `<select data-ch="lazy" data-mod="ai" data-fn="preset">${opt("", s.preset_pick, false, false, esc)}
${presets.map((p) => opt(p.id, (p.name && pickLocale({ zh: p.name.zh || p.name.en, en: p.name.en || p.name.zh }, lang)) || p.id, !!(p.base_url && st.endpoint === p.base_url), false, esc)).join("")}</select>`) : "";
    const modelSel = models.length ? fieldHtml(esc(s.model), `<select data-ch="lazy" data-mod="ai" data-fn="model">
${opt("", s.model_auto, !data.settings || !data.settings.ai_model, false, esc)}
${models.map((m) => opt(m, m, !!(data.settings && data.settings.ai_model === m), false, esc)).join("")}</select>`) : "";
    const metaCell = (k, v) => `<div class="ai-meta-cell"><small>${esc(k)}</small><div class="v">${v}</div></div>`;
    const qsPresetOpts = presets.map((p) => opt(p.id, (p.name && pickLocale({ zh: p.name.zh || p.name.en, en: p.name.en || p.name.zh }, lang)) || p.id, (d.qs_preset || "") === p.id, false, esc)).join("");
    const qsOpen = d.qs_open !== undefined ? !!d.qs_open : (!on || !st.endpoint);
    const qsBody = `<p class="muted my6">${esc(s.qs_hint)}</p>
<div class="form-grid my6">${presets.length ? fieldHtml(esc(s.preset), `<select data-bind="lazy.ai.qs_preset">${opt("", s.preset_pick, !d.qs_preset, false, esc)}${qsPresetOpts}</select>`) : ""}${fieldHtml(esc(s.key), `<input type="password" data-bind="lazy.ai.qs_key" value="${esc(d.qs_key || "")}" placeholder="${esc(s.qs_key_ph)}">`)}${fieldHtml(esc(s.model), `<input data-bind="lazy.ai.qs_model" value="${esc(d.qs_model || "")}" placeholder="${esc(s.qs_model_ph)}">`)}</div>
${swRow('data-bind="lazy.ai.qs_allow_safe"', d.qs_allow_safe !== false, s.qs_allow_safe, esc)}
${swRow('data-bind="lazy.ai.qs_sync_gemini"', d.qs_sync_gemini !== false, s.qs_sync_gemini, esc)}
${swRow('data-bind="lazy.ai.qs_steward"', !!d.qs_steward, s.qs_steward, esc)}
<div class="acts mt8">${ab("qs_apply", esc(s.qs_apply), { cls: "btn pri", ic: spin("ai:qsetup", "check"), dis: b.has("ai:qsetup") })}</div>`;
    const quickSetupCard = `<div class="card mb8">${detailsBox("ai-details", "lazy.ai.qs_open", qsOpen, `${icon("flash", 18)}<span><b>${esc(s.qs_title)}</b></span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`, qsBody)}</div>`;

    const status = `<div class="card"><h2>${icon("robot-outline")}<span>${esc(s.title)}</span><span class="sp"></span>
${ab("refresh", icon("refresh", 18), { cls: "ib", attrs: `title="${esc(s.refresh)}" aria-label="${esc(s.refresh)}"` })}</h2>
<p class="muted">${esc(s.hint)}</p>
${aiSw("enable", on, s.enabled, esc)}
<div class="ai-meta-grid">
${metaCell(s.endpoint, st.endpoint ? `<code>${esc(st.endpoint)}</code>${st.detected ? ` <span class="pill">${esc(s.detected)}</span>` : ""}` : `<span class="pill warn">${esc(s.not_found)}</span>`)}
${st.protocol ? metaCell(s.protocol, `<code>${esc(st.protocol)}</code>`) : ""}
${metaCell(s.model, st.model ? `<code>${esc(st.model)}</code>` : "–")}
${metaCell(s.key, esc(st.key_set ? s.key_set : s.key_none))}
${metaCell(s.actions, `<span class="pill ${acts ? "ok" : "err"}">${esc(acts ? s.on : s.actions_stopped)}</span>`)}
${metaCell(s.last_error, lastErr ? `<span class="err">${esc(lastErr)}</span>` : esc(s.none))}</div>
${(presetSel || modelSel) ? `<div class="form-grid ai-presets">${presetSel}${modelSel}</div>` : ""}
<div class="acts mt">${ab("detect", esc(s.detect), { ic: spin("ai:detect", "magnify"), dis: b.has("ai:detect") })}
${ab("models", esc(s.models_load), { ic: spin("ai:models", "tune"), dis: b.has("ai:models") })}
${acts ? ab("stop", esc(s.stop_all), { cls: "btn sm danger", ic: icon("stop", 16) }) : ab("resume", esc(s.resume), { cls: "btn sm pri", ic: icon("play", 16) })}
<button class="btn sm" data-a="nav" data-p="settings">${icon("cog-outline", 16)}${esc(s.more_settings)}</button></div>
<p class="muted" style="font-size:12px">${icon("information-outline", 14)} ${esc(s.privacy)}</p></div>`;

    const pv = data.preview, plan = pv && pv.plan;
    let preview = "";
    if (pv) {
      const steps = (plan && plan.steps) || [];
      const risky = steps.some((x) => x.needs_confirm);
      preview = `<div class="ai-preview mt">
${pv.error ? bannerHtml(icon, "err", `${esc(s.plan_failed)}: <code>${esc(pv.error)}</code>${pv.answer ? ` · ${esc(pv.answer)}` : ""}`) : ""}
${pv.memory_saved ? bannerHtml(icon, "ok", `${esc(s.mem_saved)}: ${esc(pv.memory_saved.text || pv.answer || "")}`) : ""}
${pv.memory_deleted ? bannerHtml(icon, "ok", `${esc(s.mem_deleted)}: ${esc(pv.memory_deleted.text || pv.answer || "")}`) : (pv.memory_deleted === null && pv.fast && pv.answer && !plan ? bannerHtml(icon, "warn", esc(pv.answer)) : "")}
${plan && plan.reply ? `<p>${esc(plan.reply)}</p>` : ""}
${plan ? `<h3>${esc(s.steps)}</h3>${steps.length ? `<ol class="plan">${steps.map((x) => stepLine(x, s, esc)).join("")}</ol>` : `<p class="muted">${esc(s.no_steps)}</p>`}` : ""}
${plan && plan.rejected && plan.rejected.length ? `<h3>${esc(s.rejected)}</h3><ul class="plan">${plan.rejected.map((r) => `<li class="muted">${esc(r.device || "#" + r.index)}: ${esc(r.reason)}</li>`).join("")}</ul>` : ""}
${risky ? bannerHtml(icon, "warn", esc(s.risky_note)) : ""}
<div class="acts">${pv.plan_id ? `${ab("run", esc(s.run), { cls: "btn pri", ic: spin("ai:run", "play"), dis: b.has("ai:run") })}${ab("discard", esc(s.discard), { cls: "btn", ic: icon("close", 16) })}` : ab("clear", esc(s.close), { cls: "btn", ic: icon("close", 16) })}</div></div>`;
    }
    const res = data.result;
    const result = res ? `<div class="ai-result mt">${(res.done || []).length ? `<h3>${esc(s.done)}</h3><ul class="plan">${res.done.map((x) => stepLine(x, s, esc)).join("")}</ul>` : ""}
${(res.skipped || []).length ? `<h3>${esc(s.skipped)}</h3><ul class="plan">${res.skipped.map((x) => `<li>${esc(x.name || x.did)} · ${esc(x.target)}: <span class="muted">${esc(x.why)}</span></li>`).join("")}</ul>` : ""}
${!(res.done || []).length && !(res.skipped || []).length ? `<p class="muted">${esc(s.no_steps)}</p>` : ""}</div>` : "";
    const text = d.text || "";
    const command = `<div class="card"><h2>${icon("console")}<span>${esc(s.cmd_title)}</span></h2>
<div class="form"><textarea data-bind="lazy.ai.text" rows="2" maxlength="500" placeholder="${esc(s.cmd_ph)}" aria-label="${esc(s.cmd_title)}">${esc(text)}</textarea>
<div class="acts">${ab("preview", esc(s.preview), { cls: "btn pri", ic: spin("ai:preview", "magnify"), dis: !text.trim() || b.has("ai:preview") || !on })}</div></div>
${preview}${result}</div>`;

    const pending = `<div class="card"><h2>${icon("shield-alert-outline")}<span>${esc(s.pending_title)}</span><span class="sp"></span><span class="muted num">${pend.length}</span></h2>
${pend.length ? pend.map((p) => `<div class="row" style="display:block"><ol class="plan">${(p.steps || []).map((x) => stepLine(x, s, esc)).join("")}</ol>
<p class="muted">${esc(p.reason)} · ${esc(Math.max(0, Math.ceil((p.expires_in || 0) / 60)))} ${esc(s.min_left)}</p>
<div class="acts">${ab("p_confirm", esc(s.confirm), { cls: "btn sm pri", ic: icon("check", 15), attrs: `data-pid="${esc(p.plan_id)}"` })}${ab("p_reject", esc(s.reject), { ic: icon("close", 15), attrs: `data-pid="${esc(p.plan_id)}"` })}</div></div>`).join("") : `<p class="muted">${esc(s.pending_none)}</p>`}</div>`;

    return `${quickSetupCard}<div class="grid g2">${status}${command}</div>${pend.length ? `<div class="mt">${pending}</div>` : ""}`;
  });

  const voiceInner = cachedTab("voice", [
    resolvedLang, langReady, esc, icon, data.voice, data.voiceRes, data.pipeRes, data.recipes,
    data.voiceAudit, data.voiceFixRes, data.xa, data.xaSpeakers, data.xaErr, on,
    b.has("ai:vtest"), b.has("ai:vquick"), b.has("ai:speech"), b.has("ai:pipe"),
    b.has("ai:recipes"), b.has("ai:vaudit"), b.has("ai:vfix"), b.has("ai:xa"),
    d.qf, d.qt, d.p_room, d.p_speaker, d.p_set_pref, d.p_guide_open, d.xa_trigger,
    ...SPEECH_DRAFT_KEYS.map((k) => d[k]),
  ], () => {
    const voice = voiceCard(data.voice, data.voiceRes, s, esc, icon, b, d, isZh, lang);
    const speech = speechCard(data.voice, s, esc, icon, b, d);
    const pipe = pipelineCard(data.voice, data.pipeRes, data.recipes, on, s, esc, icon, b, d);
    const vAudit = voiceAuditCard(data.voiceAudit, data.voiceFixRes, s, esc, icon, b);
    const xaCard = xiaoaiCard(data.xa, data.xaSpeakers, s, esc, icon, b, d, data, isZh);
    return `<div class="grid">${voice}${speech}${pipe}${vAudit}${xaCard}</div>`;
  });

  const rulesInner = cachedTab("rules", [
    resolvedLang, langReady, esc, icon, rules, devs, on, d.rule || "", steward, d.steward_prompt_open, data.settings?.ai_steward,
    data.audit, data.audit?.length, data.audit?.[0], b.has("ai:compile"),
  ], () => {
    const names = new Map(devs.map((x) => [x.did, x.name || x.did]));
    const name = (did) => names.get(did) || did;
    const rtext = d.rule || "";
    const rulesCard = `<div class="card"><h2>${icon("timer-outline")}<span>${esc(s.rules_title)}</span><span class="sp"></span><span class="muted num">${rules.length}</span></h2>
<p class="muted">${esc(s.rules_hint)}</p>
<div class="form"><textarea data-bind="lazy.ai.rule" rows="2" maxlength="500" placeholder="${esc(s.rule_ph)}" aria-label="${esc(s.rules_title)}">${esc(rtext)}</textarea>
<div class="acts">${ab("compile", esc(s.compile), { cls: "btn pri", ic: spin("ai:compile", "check"), dis: !rtext.trim() || b.has("ai:compile") || !on })}</div></div>
${rules.length ? rules.map((r) => ruleCard(r, name, s, esc, icon, isZh)).join("") : `<p class="muted mt10">${esc(s.rule_none)}</p>`}</div>`;

    const last = steward.last;
    const stewardCard = `<div class="card"><h2>${icon("home-automation")}<span>${esc(s.steward_title)}</span></h2>
<p class="muted">${esc(s.steward_hint)}</p>
${aiSw("steward", !!(data.settings && data.settings.ai_steward), s.steward_title, esc)}
<div class="kv mt10"><span>${esc(s.steward_every)}</span><span class="num">${esc(Math.round((steward.interval_s || 900) / 60))} ${esc(s.min)}</span>
<span>${esc(s.steward_last)}</span><span>${last ? `${esc(last.answer || "–")}${last.error ? ` <span class="err">${esc(last.error)}</span>` : ""}` : "–"}</span></div>
${steward.prompt ? detailsBox("ai-details", "lazy.ai.steward_prompt_open", !!d.steward_prompt_open, `${icon("text-box-outline", 15)}<span>${esc(isZh ? "查看内置系统提示词 (Prompt)" : "View built-in system prompt")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`, `<pre style="white-space:pre-wrap;font-size:12px;margin:8px 0 0">${esc(steward.prompt)}</pre>`) : ""}</div>`;

    const audit = data.audit || [], seen = new Set();
    const auditRows = audit.map((r) => {
      let undo = "";
      if (undoable(r) && !seen.has(r.batch)) {
        seen.add(r.batch);
        undo = ab("undo", esc(s.undo), { ic: icon("undo", 15), attrs: `data-batch="${esc(r.batch)}"` });
      }
      const change = r.kind === "set" ? `${esc(fmtV(r.before, s))} → ${esc(fmtV(r.after ?? r.value, s))}` : `${esc(fmtV(r.value, s))}`;
      return `<div class="row ai-audit"><span class="muted num">${esc(fmtTs(r.ts))}</span><span class="pill">${esc(fmtDictZh(SRC_ZH, r.source, isZh))}</span>
<span><b>${esc(r.name || r.did)}</b> · ${esc(r.target)} ${change}</span>${riskPill(r.risk, s, esc)}
<span class="pill ${r.ok ? "ok" : "err"}">${esc(r.ok ? s.ok : s.failed)}</span>${r.undone ? `<span class="pill">${esc(s.undone)}</span>` : ""}
${r.error ? `<span class="err">${esc(r.error)}</span>` : ""}<span class="sp"></span>${undo}</div>`;
    }).join("");
    const auditCard = `<div class="card"><h2>${icon("text-box-outline")}<span>${esc(s.audit_title)}</span><span class="sp"></span>
${audit.some(undoable) ? ab("undo", esc(s.undo_last), { ic: icon("undo", 15) }) : ""}</h2>
${audit.length ? `<div class="ai-audit-list">${auditRows}</div>` : `<p class="muted">${esc(s.audit_none)}</p>`}</div>`;

    return `<div class="grid">${rulesCard}${stewardCard}${auditCard}</div>`;
  });

  const permsInner = cachedTab("perms", [
    resolvedLang, langReady, esc, icon, devs, rooms, b.has("ai:allow"),
  ], () => {
    const groups = groupBy(devs, (x) => (rooms && rooms[x.did]) || s.no_room);
    const roomNames = Object.keys(groups).sort((a, z) => (a === s.no_room) - (z === s.no_room) || a.localeCompare(z));
    let eligibleN = 0, eligibleAllowedN = 0;
    for (const x of devs) {
      if (x.has_spec !== false) { eligibleN++; if (x.allowed) eligibleAllowedN++; }
    }
    const allAllowed = eligibleN > 0 && eligibleAllowedN === eligibleN;
    const bulkBtns = devs.length ? `${ab("allow_safe", esc(s.allow_safe), { cls: "btn sm pri", ic: icon("check", 15), dis: !eligibleN || b.has("ai:allow") })}${ab("allow_all", esc(s.allow_all), { ic: icon("check", 15), dis: !eligibleN || allAllowed || b.has("ai:allow"), attrs: 'data-on="1"' })}${ab("allow_all", esc(s.allow_none), { ic: icon("close", 15), dis: !allowedN || b.has("ai:allow"), attrs: 'data-on="0"' })}` : "";
    const devCard = `<div class="card"><h2>${icon("devices")}<span>${esc(s.dev_title)}</span><span class="sp"></span>${bulkBtns}<span class="muted num">${allowedN} / ${devs.length}</span></h2>
<p class="muted">${esc(s.dev_hint)}</p>
${devs.length ? roomNames.map((room) => `<section class="ai-room"><h3>${esc(room)}</h3>${[...(groups[room] ?? [])].sort((a, z) => String(a.name).localeCompare(String(z.name))).map((x) => `<div class="row ai-dev${x.risk ? " risky" : ""}">
<span><b>${esc(x.name)}</b></span>${riskPill(x.risk, s, esc)}${x.has_spec === false ? `<span class="pill">${esc(s.no_spec)}</span>` : ""}<span class="sp"></span>
${swRow(`data-ch="lazy" data-mod="ai" data-fn="allow" data-did="${esc(x.did)}"${x.has_spec === false && !x.allowed ? " disabled" : ""} aria-label="${esc(s.allow)}: ${esc(x.name)}"`, !!x.allowed, s.allow, esc)}</div>`).join("")}</section>`).join("") : `<p class="muted">${esc(s.dev_none)}</p>`}</div>`;
    return `<div class="grid">${devCard}</div>`;
  });

  const memories = data.memories || [];
  const tasks = data.tasks || [];
  const ledger = data.ledger || [];
  const memInner = cachedTab("mem", [
    resolvedLang, langReady, esc, icon, devs, memories, tasks, ledger,
    d.mem_text || "", d.mem_kind || "preference", d.mem_scope || "global",
    d.task_new_open, d.tk_id || "", d.tk_name || "", d.tk_tdev || "", d.tk_tprop || "", d.tk_op || "gt",
    d.tk_tval || "", d.tk_eval || "", d.tk_adev || "", d.tk_aprop || "", d.tk_aval || "", d.tk_cd || "60",
    b.has("ai:mem"),
  ], () => {
    const mKind = d.mem_kind || "preference";
    const kindOpts = ["preference", "feedback", "habit", "fact"].map((k) => opt(k, s["mem_kind_" + k] || k, mKind === k, false, esc)).join("");
    const memCard = `<div class="card"><h2>${icon("lightbulb-outline")}<span>${esc(s.mem_title)}</span><span class="sp"></span><span class="muted num">${memories.length}</span></h2>
<p class="muted">${esc(s.mem_hint)}</p>
<div class="form-grid my6">${fieldHtml(esc(isZh ? "类型" : "Kind"), `<select data-bind="lazy.ai.mem_kind">${kindOpts}</select>`)}${fieldHtml(esc(isZh ? "作用域" : "Scope"), `<input data-bind="lazy.ai.mem_scope" value="${esc(d.mem_scope || "global")}" placeholder="${esc(s.mem_scope_ph)}">`)}</div>
<div class="acts my6"><input style="flex:1;min-width:180px" data-bind="lazy.ai.mem_text" value="${esc(d.mem_text || "")}" placeholder="${esc(s.mem_ph)}">${ab("mem_add", esc(s.mem_add), { cls: "btn sm pri", ic: icon("plus", 15), dis: !String(d.mem_text || "").trim() || b.has("ai:mem") })}</div>
${memories.length ? memories.map((m) => `<div class="row"><span class="pill">${esc(s["mem_kind_" + m.kind] || m.kind)}</span><span class="pill">${esc(m.scope || "global")}</span><span>${esc(m.text)}</span><span class="sp"></span>${ab("mem_delete", icon("delete-outline", 16), { cls: "ib", attrs: `data-eid="${esc(m.id)}" title="${esc(s.delete)}" aria-label="${esc(s.delete)}"` })}</div>`).join("") : `<p class="muted">${esc(s.mem_none)}</p>`}</div>`;

    const devNames = new Map(devs.map((x) => [x.did, x.name || x.did]));
    const devOpts = (sel) => `${opt("", isZh ? "选择设备…" : "Select device…", !sel, false, esc)}${devs.map((x) => opt(x.did, x.name || x.did, sel === x.did, false, esc)).join("")}`;
    const opOpts = Object.entries(OPS).map(([k, lbl]) => opt(k, lbl, (d.tk_op || "gt") === k, false, esc)).join("");
    const taskSummary = (tk) => {
      const r0 = (tk.rules || [])[0];
      if (!r0) return "";
      const c0 = (r0.entry_conditions || [])[0], e0 = (r0.exit_conditions || [])[0], a0 = (r0.actions || [])[0];
      const lhs = c0 ? `${devNames.get(c0.device) || c0.device}.${c0.prop} ${OPS[c0.op] || c0.op} ${fmtV(c0.value, s)}${e0 ? ` (${isZh ? "退" : "exit"} ${OPS[e0.op] || e0.op} ${fmtV(e0.value, s)})` : ""}` : "";
      const rhs = a0 ? ` → ${devNames.get(a0.device) || a0.device}.${a0.prop || a0.action}=${fmtV(a0.value, s)}` : "";
      return lhs || rhs ? `<small class="muted">${esc(lhs + rhs)}</small>` : "";
    };
    const tkReady = !!(String(d.tk_tdev || "").trim() && String(d.tk_tprop || "").trim() && String(d.tk_tval ?? "").trim() !== "" && String(d.tk_adev || "").trim() && String(d.tk_aprop || "").trim() && String(d.tk_aval ?? "").trim() !== "");
    const tkForm = `<div class="acts my6">${ab("task_tpl", esc(s.task_tpl_cool), { attrs: 'data-tpl="cool"' })}${ab("task_tpl", esc(s.task_tpl_dry), { attrs: 'data-tpl="dry"' })}${ab("task_tpl", esc(s.task_tpl_off), { attrs: 'data-tpl="off"' })}</div>
<div class="form-grid my6">${fieldHtml(esc(isZh ? "任务名称" : "Name"), `<input data-bind="lazy.ai.tk_name" value="${esc(d.tk_name || "")}" placeholder="${esc(s.task_name_ph)}">`, "span2")}
${fieldHtml(esc(s.task_trig_dev), `<select data-bind="lazy.ai.tk_tdev">${devOpts(d.tk_tdev || "")}</select>`)}
${fieldHtml(esc(s.task_trig_prop), `<input data-bind="lazy.ai.tk_tprop" value="${esc(d.tk_tprop || "")}" placeholder="temperature">`)}
${fieldHtml(esc(isZh ? "条件" : "Op"), `<select data-bind="lazy.ai.tk_op">${opOpts}</select>`)}
${fieldHtml(esc(s.task_trig_val), `<input data-bind="lazy.ai.tk_tval" value="${esc(d.tk_tval ?? "")}" placeholder="28">`)}
${fieldHtml(esc(s.task_exit_val), `<input data-bind="lazy.ai.tk_eval" value="${esc(d.tk_eval ?? "")}" placeholder="26">`)}
${fieldHtml(esc(s.cooldown), `<input type="number" min="0" max="86400" data-bind="lazy.ai.tk_cd" value="${esc(d.tk_cd || "60")}">`)}
${fieldHtml(esc(s.task_act_dev), `<select data-bind="lazy.ai.tk_adev">${devOpts(d.tk_adev || "")}</select>`)}
${fieldHtml(esc(s.task_act_prop), `<input data-bind="lazy.ai.tk_aprop" value="${esc(d.tk_aprop || "")}" placeholder="on">`)}
${fieldHtml(esc(s.task_act_val), `<input data-bind="lazy.ai.tk_aval" value="${esc(d.tk_aval ?? "")}" placeholder="true">`)}</div>
<div class="acts mt8">${ab("task_save", esc(s.task_save), { cls: "btn sm pri", ic: icon("plus", 15), dis: !tkReady || b.has("ai:mem") })}${d.tk_id ? ab("task_cancel", esc(s.task_cancel), { cls: "btn sm", ic: icon("close", 15) }) : ""}</div>`;
    const taskCard = `<div class="card"><h2>${icon("shield-key-outline")}<span>${esc(s.task_title)}</span><span class="sp"></span><span class="muted num">${tasks.length}</span></h2>
<p class="muted">${esc(s.task_hint)}</p>
${tasks.length ? tasks.map((tk) => `<div class="row"><div class="name"><b>${esc(tk.name || tk.id)}</b>${taskSummary(tk)}</div><span class="sp"></span>${swRow(`data-ch="lazy" data-mod="ai" data-fn="task_toggle" data-tid="${esc(tk.id)}"`, tk.enabled !== false, tk.enabled !== false ? s.r_enabled : s.r_disabled, esc)}${ab("task_edit", icon("tune", 16), { cls: "ib", attrs: `data-tid="${esc(tk.id)}" title="${esc(s.task_edit)}" aria-label="${esc(s.task_edit)}"` })}${ab("task_delete", icon("delete-outline", 16), { cls: "ib", attrs: `data-tid="${esc(tk.id)}" title="${esc(s.delete)}" aria-label="${esc(s.delete)}"` })}</div>`).join("") : `<p class="muted">${esc(s.task_none)}</p>`}
${detailsBox("ai-details", "lazy.ai.task_new_open", d.task_new_open !== undefined ? !!d.task_new_open : !tasks.length, `${icon("plus", 16)}<span>${esc(s.task_new)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`, tkForm)}</div>`;

    const ledgerCard = `<div class="card"><h2>${icon("text-box-outline")}<span>${esc(s.ledger_title)}</span><span class="sp"></span><span class="muted num">${ledger.length}</span></h2>
${ledger.length ? `<div class="ai-audit-list">${ledger.map((e) => `<div class="row ai-audit"><span class="pill">${esc(e.source || e.task_id || "task")}</span><span><b>${esc(devNames.get(e.device) || e.device)}</b> · ${esc(e.target)} → ${esc(fmtV(e.value, s))}</span><span class="pill ${e.status === "ok" ? "ok" : "err"}">${esc(e.status || "ok")}</span></div>`).join("")}</div>` : `<p class="muted">${esc(s.ledger_none)}</p>`}</div>`;
    return `<div class="grid">${memCard}${taskCard}${ledgerCard}</div>`;
  });

  const aiTab = ["ctrl", "voice", "rules", "perms", "mem"].includes(d.ai_tab) ? d.ai_tab : "ctrl";
  const tabChip = (id, lbl, cnt) => `<button type="button" role="tab" aria-selected="${aiTab === id}" class="chip ${aiTab === id ? "on" : ""}" data-a="lazy" data-mod="ai" data-fn="ai_tab" data-tab="${id}">${esc(lbl)}${cnt ? ` <span class="num">${esc(cnt)}</span>` : ""}</button>`;
  const subTabs = `<div class="chips" role="tablist" style="margin:0 0 12px;flex-wrap:wrap">
    ${tabChip("ctrl", isZh ? "控制台" : "Control", pend.length)}
    ${tabChip("voice", isZh ? "语音与管道" : "Voice & Speech", 0)}
    ${tabChip("rules", isZh ? "规则与审计" : "Rules & Audit", rules.length)}
    ${tabChip("perms", isZh ? "设备授权" : "Permissions", allowedN)}
    ${tabChip("mem", s.mem_tab, memories.length + tasks.length)}
  </div>`;
  const tabPanels = [
    `<div class="ai-tabpanel" role="tabpanel" data-tab="ctrl"${aiTab !== "ctrl" ? " hidden" : ""}>${ctrlInner}</div>`,
    `<div class="ai-tabpanel" role="tabpanel" data-tab="voice"${aiTab !== "voice" ? " hidden" : ""}>${voiceInner}</div>`,
    `<div class="ai-tabpanel" role="tabpanel" data-tab="rules"${aiTab !== "rules" ? " hidden" : ""}>${rulesInner}</div>`,
    `<div class="ai-tabpanel" role="tabpanel" data-tab="perms"${aiTab !== "perms" ? " hidden" : ""}>${permsInner}</div>`,
    `<div class="ai-tabpanel" role="tabpanel" data-tab="mem"${aiTab !== "mem" ? " hidden" : ""}>${memInner}</div>`,
  ].join("");
  return `${cssHtml}<div class="ai-page">${offBanner}${subTabs}${tabPanels}</div>`;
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
  const optCall = (type, args) => (type ? panel._ws(type, args).catch(() => null) : Promise.resolve(null));
  const [st, audit, set, voice, mems, tasks, ledger] = await Promise.all([
    call(panel, WS.AI_STATUS), call(panel, WS.AI_AUDIT, { limit: 50 }), call(panel, WS.AI_SETTINGS_GET),
    call(panel, WS.AI_VOICE_GET), optCall(WS.AI_MEMORY_LIST), optCall(WS.AI_TASKS_LIST),
    optCall(WS.AI_LEDGER, { limit: 40 }), ensureAiLang(lang).catch(() => null),
  ]);
  ai.voice = voice || null;
  ai.st = st || {};
  ai.memories = (mems && mems.memories) || ai.memories || [];
  ai.tasks = (tasks && tasks.tasks) || ai.tasks || [];
  ai.ledger = (ledger && ledger.ledger) || ai.ledger || [];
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
  const next = list.slice();
  next[i] = list[j];
  next[j] = list[i];
  return next;
}

function speechDraftPayload(cur, d) {
  const stt = cur.stt || {}, tts = cur.tts || {}, task = cur.task || {};
  const spd = Number(draftVal(d, "tts_speed", tts.speed ?? 1.0));
  const sttKey = String(d.stt_key ?? "").trim();
  const ttsKey = String(d.tts_key ?? "").trim();
  return {
    stt: {
      enabled: !!stt.enabled,
      base_url: draftVal(d, "stt_url", stt.base_url),
      api_key: sttKey || (stt.key_set ? "***" : ""),
      model: draftVal(d, "stt_model", stt.model),
      language: draftVal(d, "stt_lang", stt.language),
    },
    tts: {
      enabled: !!tts.enabled,
      base_url: draftVal(d, "tts_url", tts.base_url),
      api_key: ttsKey || (tts.key_set ? "***" : ""),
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
      if (txt) await copyText(txt, panel, aiStrings(panel._effLang()).p_copied);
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
  if (fn === "ai_tab") {
    d.ai_tab = ["ctrl", "voice", "rules", "perms", "mem"].includes(ds.tab) ? ds.tab : "ctrl";
    return panel._render();
  }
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
      const setXa = (r, fb) => { ai.xa = { ...(ai.xa || {}), settings: (r && r.settings) || fb || ai.xa?.settings }; };
      if (fn === "xa_refresh") {
        ai.xaErr = "";
        try {
          const [st, sp] = await Promise.all([call(panel, WS.XA_STATUS), call(panel, WS.XA_SPEAKERS)]);
          ai.xa = st || ai.xa;
          ai.xaSpeakers = (sp && sp.speakers) || [];
        } catch (err) {
          ai.xaErr = String((err && (err.message || err.code)) || err || "");
        }
      } else if (fn === "xa_enable") {
        setXa(await call(panel, WS.XA_SETTINGS_SET, { enabled: !!el.checked }), { ...(ai.xa?.settings || {}), enabled: !!el.checked });
      } else if (fn === "xa_trigger_save") {
        const trig = String(d.xa_trigger || "").trim();
        if (!trig) return;
        setXa(await call(panel, WS.XA_SETTINGS_SET, { triggers: [trig] }));
        panel._toast(panel.t.saved);
      } else if (fn === "xa_speaker" && ds.did) {
        const did = ds.did, enabled = !!el.checked;
        setXa(await call(panel, WS.XA_SPEAKER_SET, { did, enabled }));
        ai.xaSpeakers = (ai.xaSpeakers || []).map((sp) => (sp.did === did ? { ...sp, enabled } : sp));
      }
    });
  }
  const spMap = { sp_stt_en: "stt", sp_tts_en: "tts", sp_task_en: "task" };
  if (fn in spMap || fn === "sp_save") {
    const payload = speechDraftPayload(ai.voice || {}, d), k = spMap[fn];
    if (k) payload[k].enabled = !!el.checked;
    return busyCall(panel, "ai:speech", async () => {
      ai.voice = await call(panel, WS.AI_VOICE_SET, k ? { [k]: payload[k] } : payload);
      for (const dk of SPEECH_DRAFT_KEYS) delete d[dk];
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
        if (r && (r.memory_saved || r.memory_deleted) && WS.AI_MEMORY_LIST) {
          d.text = "";
          const m = await panel._ws(WS.AI_MEMORY_LIST).catch(() => null);
          if (m && m.memories) ai.memories = m.memories;
        }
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
      ai.st = { ...(ai.st || {}), allowed: list, devices: (ai.st?.devices || []).map((x) => ({ ...x, allowed: list.includes(x.did) })) };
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
    case "allow_safe": {
      return busyCall(panel, "ai:allow", async () => {
        const r = await call(panel, WS.AI_ALLOW_SAFE);
        const allowSet = new Set((r && r.allowed) || []);
        const devs = (ai.st && ai.st.devices) || [];
        ai.st = { ...ai.st, allowed: [...allowSet], devices: devs.map((x) => ({ ...x, allowed: allowSet.has(x.did) })) };
        panel._toast(`${t.allow_safe_done}${r && r.count != null ? r.count : allowSet.size}`);
      });
    }
    case "qs_apply": {
      const args = {
        enabled: true,
        preset: String(d.qs_preset || "").trim(),
        auto_allow_safe: d.qs_allow_safe !== false,
        sync_gemini: d.qs_sync_gemini !== false,
      };
      const k = String(d.qs_key || "").trim();
      const m = String(d.qs_model || "").trim();
      if (k) args.api_key = k;
      if (m) args.model = m;
      if (d.qs_steward !== undefined) args.steward = !!d.qs_steward;
      return busyCall(panel, "ai:qsetup", async () => {
        await call(panel, WS.AI_QUICK_SETUP, args);
        d.qs_key = "";
        d.qs_open = false;
        panel._toast(t.qs_applied);
        await load(panel, WS);
      });
    }
    case "mem_add": {
      const text = String(d.mem_text || "").trim();
      if (!text) return undefined;
      return busyCall(panel, "ai:mem", async () => {
        const r = await call(panel, WS.AI_MEMORY_UPSERT, {
          text,
          kind: String(d.mem_kind || "preference"),
          scope: String(d.mem_scope || "global").trim() || "global",
        });
        ai.memories = (r && r.memories) || ai.memories || [];
        d.mem_text = "";
        panel._toast(t.mem_saved);
      });
    }
    case "mem_delete": {
      if (!ds.eid) return undefined;
      return busyCall(panel, "ai:mem", async () => {
        const r = await call(panel, WS.AI_MEMORY_DELETE, { entry_id: ds.eid });
        ai.memories = (r && r.memories) || [];
      });
    }
    case "task_tpl": {
      delete d.tk_id;
      const devs = (ai.st && ai.st.devices) || [];
      const pick = (re) => (devs.find((x) => re.test(`${x.name || ""} ${x.did || ""}`)) || {}).did || "";
      const tpl = ds.tpl;
      if (tpl === "cool") {
        Object.assign(d, { tk_name: isZhLang(lang) ? "高温自动开空调" : "Auto cool when hot", tk_tdev: pick(/温|temp|climate|sensor_ht/i), tk_tprop: "temperature", tk_op: "gt", tk_tval: "28", tk_eval: "26", tk_adev: pick(/空调|风扇|ac|fan|climate/i), tk_aprop: "on", tk_aval: "true", tk_cd: "300", task_new_open: true });
      } else if (tpl === "dry") {
        Object.assign(d, { tk_name: isZhLang(lang) ? "高湿自动除湿" : "Auto dehumidify", tk_tdev: pick(/湿|hum|sensor_ht/i), tk_tprop: "humidity", tk_op: "gt", tk_tval: "70", tk_eval: "60", tk_adev: pick(/除湿|空调|dehum|ac/i), tk_aprop: "on", tk_aval: "true", tk_cd: "300", task_new_open: true });
      } else if (tpl === "off") {
        Object.assign(d, { tk_name: isZhLang(lang) ? "无人自动关灯" : "Auto lights off", tk_tdev: pick(/人|存在|occup|motion/i), tk_tprop: "occupancy", tk_op: "eq", tk_tval: "false", tk_eval: "true", tk_adev: pick(/灯|light|lamp/i), tk_aprop: "on", tk_aval: "false", tk_cd: "120", task_new_open: true });
      }
      return panel._render();
    }
    case "task_edit": {
      const cur = (ai.tasks || []).find((x) => x.id === ds.tid);
      if (!cur) return undefined;
      const r0 = (cur.rules || [])[0] || {};
      const c0 = (r0.entry_conditions || [])[0] || {};
      const e0 = (r0.exit_conditions || [])[0] || {};
      const a0 = (r0.actions || [])[0] || {};
      Object.assign(d, {
        tk_id: cur.id,
        tk_name: cur.name || cur.id,
        tk_tdev: c0.device || "",
        tk_tprop: c0.prop || "",
        tk_op: c0.op || "gt",
        tk_tval: c0.value != null ? String(c0.value) : "",
        tk_eval: e0.value != null ? String(e0.value) : "",
        tk_cd: String(r0.cooldown_s ?? 60),
        tk_adev: a0.device || "",
        tk_aprop: a0.prop || "",
        tk_aval: a0.value != null ? String(a0.value) : "",
        task_new_open: true,
      });
      return panel._render();
    }
    case "task_cancel": {
      delete d.tk_id;
      d.tk_name = "";
      d.task_new_open = false;
      return panel._render();
    }
    case "task_save": {
      const parseVal = (raw) => {
        const v = String(raw ?? "").trim();
        if (v.toLowerCase() === "true") return true;
        if (v.toLowerCase() === "false") return false;
        const num = Number(v);
        return v !== "" && Number.isFinite(num) ? num : v;
      };
      const op = String(d.tk_op || "gt");
      const opp = { gt: "le", ge: "lt", lt: "ge", le: "gt", eq: "ne", ne: "eq" }[op] || "ne";
      const tdev = String(d.tk_tdev || "").trim(), tprop = String(d.tk_tprop || "").trim();
      const adev = String(d.tk_adev || "").trim(), aprop = String(d.tk_aprop || "").trim();
      if (!tdev || !tprop || !adev || !aprop) return undefined;
      const exitRaw = String(d.tk_eval ?? "").trim();
      const rule = {
        id: "r1", role: "trigger", cooldown_s: Math.max(0, Number(d.tk_cd || 60) || 60), max_per_hour: 12,
        entry_conditions: [{ device: tdev, prop: tprop, op, value: parseVal(d.tk_tval) }],
        exit_conditions: exitRaw !== "" ? [{ device: tdev, prop: tprop, op: opp, value: parseVal(exitRaw) }] : [],
        actions: [{ device: adev, prop: aprop, value: parseVal(d.tk_aval) }],
      };
      const tid = String(d.tk_id || "").trim() || `tk_${Date.now().toString(36)}`;
      const existing = (ai.tasks || []).find((x) => x.id === tid);
      const enabled = existing ? existing.enabled !== false : true;
      const name = String(d.tk_name || "").trim() || tid;
      return busyCall(panel, "ai:mem", async () => {
        const r = await call(panel, WS.AI_TASK_UPSERT, { task: { id: tid, name, enabled, rules: [rule] } });
        ai.tasks = (r && r.tasks) || ai.tasks || [];
        delete d.tk_id; d.tk_name = ""; d.task_new_open = false;
        panel._toast(t.task_saved);
      });
    }
    case "task_toggle": {
      const cur = (ai.tasks || []).find((x) => x.id === ds.tid);
      if (!cur) return undefined;
      return busyCall(panel, "ai:mem", async () => {
        const r = await call(panel, WS.AI_TASK_UPSERT, { task: { ...cur, enabled: !!el.checked } });
        ai.tasks = (r && r.tasks) || ai.tasks || [];
      });
    }
    case "task_delete": {
      if (!ds.tid) return undefined;
      return busyCall(panel, "ai:mem", async () => {
        const r = await call(panel, WS.AI_TASK_DELETE, { task_id: ds.tid });
        ai.tasks = (r && r.tasks) || [];
      });
    }
  }
  return undefined;
}
