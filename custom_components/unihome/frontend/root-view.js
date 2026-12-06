// Lazy-loaded root gateway wizard view (detect, plan, confirm).
import { esc as _esc } from "./view-utils.js";

const ROOT_CSS = `.steps{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:16px}.steps span{font-size:13px;color:var(--uh-sec);border-radius:999px;padding:6px 12px;background:var(--um)}.steps span.on{background:var(--uh-pri);color:#fff}.steps span.done{background:var(--us);color:var(--uh-pri)}ol.plan{display:grid;margin:0;padding-left:22px;gap:10px}ol.plan li{padding-left:4px}`;
const LOGS_CSS = `.logs{font-family:var(--code-font-family,monospace);font-size:12.5px;scrollbar-width:thin;scrollbar-color:color-mix(in oklab,var(--uh-sec) 40%,transparent) transparent;line-height:1.55;max-height:calc(100dvh - 260px);min-height:300px;overflow:auto;scrollbar-gutter:stable;overscroll-behavior:contain;padding:8px 0}.logs div{display:grid;grid-template-columns:auto auto 1fr;gap:10px;padding:1px 12px;white-space:pre-wrap;word-break:break-word}.logs div:hover{background:var(--um)}.logs .lv{font-weight:600;width:58px}.lv.INFO{color:var(--uh-pri)}.lv.DEBUG{color:var(--uh-sec)}.lv.WARNING{color:var(--uh-warn)}.lv.ERROR{color:var(--uh-err)}`;

export function render({ data: w, busy, esc = _esc, icon, t }) {
const stepCls = (n) => (w.step === n ? "on" : w.step > n ? "done" : "");
const spin = busy ? icon("refresh", 16, "spin") : "";
let body = "";
if (w.step === 1) {
const det = w.det;
body = `<div class="form"><label>${t.wiz_host}<input data-bind="wiz.host" data-enter="wiz_detect" value="${esc(w.host)}" placeholder="10.0.0.20" inputmode="decimal" autocomplete="off"></label>
<label>${t.wiz_model_hint}<input data-bind="wiz.model" data-enter="wiz_detect" value="${esc(w.model)}" autocomplete="off"></label>
<div><button class="btn" data-a="wiz_detect" ${busy || !w.host.trim() ? "disabled" : ""}>${spin || icon("magnify", 16)}${t.wiz_detect}</button></div></div>
${det ? `<div class="card" style="margin-top:16px;background:color-mix(in oklab,var(--uh-s2) 36%,var(--uh-s1))"><div class="kv"><span>${t.wiz_host}</span><span><code>${esc(det.host)}</code></span><span>${t.wiz_model}</span><span><code>${esc(det.model || "–")}</code></span><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(det.profile || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(det.method || "–")}</code></span></div>
${det.recognised ? "" : `<div class="banner warn" style="margin:12px 0 0">${icon("alert-outline")}<div>${t.wiz_unrecognised}</div></div>`}
${det.mqtt_open ? `<div class="banner ok" style="margin:12px 0 0">${icon("check")}<div>${t.wiz_mqtt_open}</div></div>` : ""}
<div class="acts" style="margin-top:12px">${det.mqtt_open ? `<button class="btn pri" data-a="wiz_attach" ${busy ? "disabled" : ""}>${spin || icon("check", 16)}${t.wiz_attach}</button>` : ""}<button class="btn ${det.mqtt_open ? "" : "pri"}" data-a="wiz_plan" ${busy ? "disabled" : ""}>${spin}${t.wiz_make_plan}${icon("chevron-right", 16)}</button></div></div>` : ""}`;
} else if (w.step === 2) {
const p = w.plan || {};
body = `<div class="banner">${icon("information-outline")}<div>${t.wiz_plan_note}</div></div>
${(p.warnings || []).map((x) => `<div class="banner warn">${icon("alert-outline")}<div>${esc(x)}</div></div>`).join("")}
<div class="card" style="background:color-mix(in oklab,var(--uh-s2) 36%,var(--uh-s1))"><div class="kv" style="margin-bottom:12px"><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(p.model_class || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(p.method || "–")}</code></span></div>
<ol class="plan">${(p.steps || []).map((st) => `<li>${esc(st.description)} ${st.manual ? `<span class="pill warn">${t.wiz_manual}</span>` : ""}${st.command ? `<pre>${esc(st.command)}</pre>` : ""}</li>`).join("")}</ol></div>
<div class="acts mt"><button class="btn" data-a="wiz_back">${t.back}</button>
${p.auto_runnable ? `<button class="btn pri" data-a="wiz_to_confirm">${t.next}${icon("chevron-right", 16)}</button>` : `<span class="pill warn">${t.wiz_not_auto}</span>`}</div>`;
} else {
const p = w.plan || {}, r = w.result, ok = w.confirm === p.confirm_token;
body = `<div class="banner err">${icon("alert-circle-outline")}<div><p style="margin:0 0 6px">${t.wiz_safety}</p>${t.wiz_confirm_hint} <code><b>${esc(p.confirm_token)}</b></code></div></div>
<div class="form"><input data-bind="wiz.confirm" value="${esc(w.confirm)}" autocomplete="off" spellcheck="false" placeholder="${esc(p.confirm_token)}">
<div class="acts"><button class="btn" data-a="wiz_back">${t.back}</button><button class="btn danger" data-a="wiz_exec" ${!ok || busy ? "disabled" : ""}>${spin || icon("console", 16)}${t.wiz_execute}</button></div></div>
${r ? `<div class="card mt" style="background:color-mix(in oklab,var(--uh-s2) 36%,var(--uh-s1))"><h2>${r.executed && r.message === "ok" ? `<span class="ok">${icon("check")}</span>${t.wiz_done}` : `<span class="err">${icon("alert-circle-outline")}</span>${t.wiz_failed}`}</h2>${r.message && r.message !== "ok" ? `<p class="muted">${esc(r.message)}</p>` : ""}
${(r.results || []).map((x) => `<div class="row" style="display:block"><b class="${x.ok ? "ok" : "err"}">${x.ok ? "✓" : "✗"} ${esc(x.description)}</b>${x.stdout || x.stderr ? `<pre>${esc(x.stdout)}${esc(x.stderr)}</pre>` : ""}</div>`).join("")}</div>` : ""}`;
}
return `<style>${ROOT_CSS}</style><div class="card" style="font-variant-numeric:tabular-nums"><h2>${icon("router-wireless")}${t.wiz_title}<span class="sp"></span><button class="ib" data-a="wiz_close" title="${t.close}">${icon("close")}</button></h2>
<div class="steps"><span class="${stepCls(1)}">${t.wiz_step_detect}</span><span class="${stepCls(2)}">${t.wiz_step_plan}</span><span class="${stepCls(3)}">${t.wiz_step_confirm}</span></div>${body}</div>`;
}

export function renderLogs({ t, s, ls, LEVELS, opt, esc = _esc, icon }) {
  const fmtT = (ts) => {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    return isNaN(d) ? esc(ts) : d.toTimeString().slice(0, 8);
  };
  return `<style>${LOGS_CSS}</style><div class="toolbar"><select data-bind="logLevel" title="${t.logs_level}">${LEVELS.map((l) => opt(l, l, s.logLevel === l)).join("")}</select><div class="search">${icon("magnify")}<input type="search" data-bind="logQ" placeholder="${t.logs_filter}" value="${esc(s.logQ)}"></div><button class="btn sm ${s.follow ? "pri" : ""}" data-a="log_follow">${icon("chevron-right", 16)}${t.logs_follow}</button><button class="btn sm" data-a="log_copy">${t.logs_copy}</button><button class="btn sm" data-a="log_reload">${icon("refresh", 16)}</button></div><div class="card p0"><div class="logs">${ls.length ? ls.map((l) => `<div><span class="muted">${fmtT(l.ts)}</span><span class="lv ${esc(l.level)}">${esc(l.level)}</span><span><span class="muted">${esc(l.logger || "")}</span> ${esc(l.msg)}</span></div>`).join("") : `<p class="empty">${t.logs_empty}</p>`}</div></div>`;
}
