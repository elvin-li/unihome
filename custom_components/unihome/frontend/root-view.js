// Lazy-loaded root gateway wizard view (detect, plan, confirm).
import { esc as _esc } from "./i18n.js";

export function render({ data: w, busy: isBusy, esc = _esc, icon, t }) {
const busy = isBusy;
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
return `<div class="card" style="font-variant-numeric:tabular-nums"><h2>${icon("router-wireless")}${t.wiz_title}<span class="sp"></span><button class="ib" data-a="wiz_close" title="${t.close}">${icon("close")}</button></h2>
<div class="steps"><span class="${stepCls(1)}">${t.wiz_step_detect}</span><span class="${stepCls(2)}">${t.wiz_step_plan}</span><span class="${stepCls(3)}">${t.wiz_step_confirm}</span></div>${body}</div>`;
}
