// Lazy-loaded root wizard, logs, import filters, keys, settings, and cloud views.
import { copyText, esc as _esc, isZhLang } from "./view-utils.js";

const ROOT_CSS = `.steps{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:16px}.steps span{font-size:13px;color:var(--uh-sec);border-radius:999px;padding:6px 12px;background:var(--um)}.steps span.on{background:var(--uh-pri);color:#fff}.steps span.done{background:var(--us);color:var(--uh-pri)}ol.plan{display:grid;margin:0;padding-left:22px;gap:10px}ol.plan li{padding-left:4px}.subcard{background:color-mix(in oklab,var(--uh-s2) 36%,var(--uh-s1))}`;
const LOGS_CSS = `.logs{font-family:var(--code-font-family,monospace);font-size:12.5px;scrollbar-width:thin;scrollbar-color:color-mix(in oklab,var(--uh-sec) 40%,transparent) transparent;line-height:1.55;max-height:calc(100dvh - 260px);min-height:300px;overflow:auto;overflow-anchor:none;scrollbar-gutter:stable;overscroll-behavior:contain;padding:8px 0}.logs div{display:grid;grid-template-columns:auto auto 1fr;gap:10px;padding:1px 12px;white-space:pre-wrap;word-break:break-word}.logs div:hover{background:var(--um)}.logs .lv{font-weight:600;width:58px}.lv.INFO{color:var(--uh-pri)}.lv.DEBUG{color:var(--uh-sec)}.lv.WARNING{color:var(--uh-warn)}.lv.ERROR{color:var(--uh-err)}`;
const SUB_CSS = `.qr{display:flex;align-items:center;flex-wrap:wrap;gap:20px}.qr img,.qr .ph{width:200px;height:200px;border-radius:12px;background:#fff;padding:8px;border:1px solid var(--uh-div);display:inline-flex;align-items:center;justify-content:center;color:var(--uh-sec)}.sticky-foot{position:sticky;bottom:calc(12px + env(safe-area-inset-bottom,0px));z-index:2;padding:12px 18px;border-radius:14px;background:color-mix(in oklab,var(--uh-s1) 94%,transparent);border:1px solid var(--upb);backdrop-filter:blur(12px)}.dirty{color:var(--uh-warn);font-size:13px}.kin{width:250px;font-family:var(--code-font-family,monospace);font-size:12.5px}.set{display:grid;grid-template-columns:minmax(0,1fr) minmax(160px,230px) 36px;gap:8px 12px;align-items:center;padding:11px 0;border-top:1px solid var(--uh-div)}.set:first-of-type{border-top:0}.set input[type=checkbox]{justify-self:end;appearance:none;position:relative;width:40px;height:22px;min-height:0;padding:0;border-radius:999px;border:1.5px solid var(--uh-bdr);background:var(--um);cursor:pointer;transition:background .15s,border-color .15s}.set input[type=checkbox]::before{content:"";position:absolute;top:2px;left:2px;width:15px;height:15px;border-radius:50%;background:#fff;border:1px solid var(--uh-div);transition:transform .15s}.set input[type=checkbox]:checked{background:var(--uh-pri);border-color:var(--uh-pri)}.set input[type=checkbox]:checked::before{transform:translateX(18px);border-color:transparent}.set input[type=checkbox]:focus-visible{outline:2px solid var(--uh-pri);outline-offset:2px}.set b{font-weight:500;font-size:14px}.set small{display:block;font-size:12px;margin-top:2px;color:var(--uh-sec)}.set input:not([type=checkbox]),.set select{width:100%}.flt-sec{padding:14px 0;border-top:1px solid var(--uh-div)}.flt-sec:first-of-type{border-top:0;padding-top:4px}.flt-hd{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px}.flt-hd select{width:auto;min-height:32px;padding:4px 12px;font-size:12.5px;border-radius:999px;background:var(--uh-s2);border-color:var(--uh-div);font-weight:500}.chips label{position:relative;display:inline-flex;align-items:center;gap:5px;font-size:13px;font-weight:500;padding:6px 13px;min-height:34px;border-radius:999px;background:var(--uh-s2);border:1.5px solid var(--uh-div);color:var(--uh-pt);max-width:100%;overflow-wrap:anywhere;cursor:pointer;transition:background .15s,border-color .15s}.chips label:hover{border-color:var(--upb)}.chips label:is(.on,:has(:checked)){background:var(--us);border-color:var(--uh-pri);color:var(--uh-pri);font-weight:600}.chips label:is(.on,:has(:checked))::before{content:"✓";font-size:11.5px;font-weight:700}.chips label:has(:focus-visible){outline:2px solid var(--uh-pri);outline-offset:2px}.chips input{position:absolute;opacity:0;width:1px;height:1px;pointer-events:none}.btn{white-space:nowrap}.set.nav{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px 16px}.set.nav>:first-child{flex:1 1 240px;min-inline-size:0}@container(max-width:640px){.set{grid-template-columns:1fr auto}.set>:nth-child(2){grid-column:1/-1;grid-row:2}}@media(max-width:640px){.kform{flex-wrap:nowrap}.kin{flex:1;min-width:0;width:auto}}`;

export function render({ data: w, busy, esc = _esc, icon, t }) {
const stepCls = (n) => (w.step === n ? "on" : w.step > n ? "done" : "");
const spin = busy ? icon("refresh", 16, "spin") : "";
let body = "";
if (w.step === 1) {
const det = w.det;
body = `<div class="form"><label>${t.wiz_host}<input data-bind="wiz.host" data-enter="wiz_detect" value="${esc(w.host)}" placeholder="10.0.0.20" inputmode="decimal" autocomplete="off"></label>
<label>${t.wiz_model_hint}<input data-bind="wiz.model" data-enter="wiz_detect" value="${esc(w.model)}" autocomplete="off"></label>
<div><button class="btn" data-a="wiz_detect" ${busy || !w.host.trim() ? "disabled" : ""}>${spin || icon("magnify", 16)}${t.wiz_detect}</button></div></div>
${det ? `<div class="card subcard" style="margin-top:16px"><div class="kv"><span>${t.wiz_host}</span><span><code>${esc(det.host)}</code></span><span>${t.wiz_model}</span><span><code>${esc(det.model || "–")}</code></span><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(det.profile || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(det.method || "–")}</code></span></div>
${det.recognised ? "" : `<div class="banner warn" style="margin:12px 0 0">${icon("alert-outline")}<div>${t.wiz_unrecognised}</div></div>`}
${det.mqtt_open ? `<div class="banner ok" style="margin:12px 0 0">${icon("check")}<div>${t.wiz_mqtt_open}</div></div>` : ""}
<div class="acts" style="margin-top:12px">${det.mqtt_open ? `<button class="btn pri" data-a="wiz_attach" ${busy ? "disabled" : ""}>${spin || icon("check", 16)}${t.wiz_attach}</button>` : ""}<button class="btn ${det.mqtt_open ? "" : "pri"}" data-a="wiz_plan" ${busy ? "disabled" : ""}>${spin}${t.wiz_make_plan}${icon("chevron-right", 16)}</button></div></div>` : ""}`;
} else if (w.step === 2) {
const p = w.plan || {};
body = `<div class="banner">${icon("information-outline")}<div>${t.wiz_plan_note}</div></div>
${(p.warnings || []).map((x) => `<div class="banner warn">${icon("alert-outline")}<div>${esc(x)}</div></div>`).join("")}
<div class="card subcard"><div class="kv" style="margin-bottom:12px"><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(p.model_class || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(p.method || "–")}</code></span></div>
<ol class="plan">${(p.steps || []).map((st) => `<li>${esc(st.description)} ${st.manual ? `<span class="pill warn">${t.wiz_manual}</span>` : ""}${st.command ? `<pre>${esc(st.command)}</pre>` : ""}</li>`).join("")}</ol></div>
<div class="acts mt"><button class="btn" data-a="wiz_back">${t.back}</button>
${p.auto_runnable ? `<button class="btn pri" data-a="wiz_to_confirm">${t.next}${icon("chevron-right", 16)}</button>` : `<span class="pill warn">${t.wiz_not_auto}</span>`}</div>`;
} else {
const p = w.plan || {}, r = w.result, ok = w.confirm === p.confirm_token;
body = `<div class="banner err">${icon("alert-circle-outline")}<div><p style="margin:0 0 6px">${t.wiz_safety}</p>${t.wiz_confirm_hint} <code><b>${esc(p.confirm_token)}</b></code></div></div>
<div class="form"><input data-bind="wiz.confirm" value="${esc(w.confirm)}" autocomplete="off" spellcheck="false" placeholder="${esc(p.confirm_token)}">
<div class="acts"><button class="btn" data-a="wiz_back">${t.back}</button><button class="btn danger" data-a="wiz_exec" ${!ok || busy ? "disabled" : ""}>${spin || icon("console", 16)}${t.wiz_execute}</button></div></div>
${r ? `<div class="card mt subcard"><h2>${r.executed && r.message === "ok" ? `<span class="ok">${icon("check")}</span>${t.wiz_done}` : `<span class="err">${icon("alert-circle-outline")}</span>${t.wiz_failed}`}</h2>${r.message && r.message !== "ok" ? `<p class="muted">${esc(r.message)}</p>` : ""}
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

const FCATS = ["rooms", "connection", "models", "devices"];

export function renderImport({ t, s, eq, opt, icon, esc = _esc, bn }) {
  const f = s.flt;
  if (!f) return "";
  const d = f.draft;
  const ch = f.choices || {};
  const pv = f.preview || {};
  const dirty = !eq(d, f.saved);
  const chip = (bind, v, label, on) =>
    `<label class="${on ? "on" : ""}" title="${esc(v)}"><input type="checkbox" data-bind="${bind}" data-v="${esc(v)}" ${on ? "checked" : ""}>${esc(label)}</label>`;
  const homes = ch.homes || [];
  const selHomes = new Set(d.homes || []);
  const allDevs = ch.devices || [];
  const useHome = selHomes.size && allDevs.some((x) => x.home);
  const scoped = useHome ? allDevs.filter((x) => !x.home || selHomes.has(x.home)) : allDevs;
  const countMap = (key) => {
    const m = new Map();
    for (const x of scoped) if (x[key]) m.set(x[key], (m.get(x[key]) || 0) + 1);
    return [...m.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([value, count]) => ({ value, count }));
  };
  const cat = (c) => {
    const sel = new Set(d[c].items || []);
    let opts;
    if (c === "devices") {
      const devs = useHome ? allDevs.filter((x) => !x.home || selHomes.has(x.home) || sel.has(x.did)) : allDevs;
      const seen = new Set(devs.map((x) => x.did));
      opts = devs
        .map((x) => ({
          value: x.did,
          label: `${x.name}${x.room ? " · " + x.room : ""}${homes.length > 1 && x.home ? ` [${x.home}]` : ""}`,
        }))
        .concat([...sel].filter((id) => !seen.has(id)).map((id) => ({ value: id, label: id })));
    } else {
      const base = useHome ? countMap(c === "rooms" ? "room" : c === "models" ? "model" : "connection") : ch[c] || [];
      const seen = new Set(base.map((x) => x.value));
      opts = base
        .concat([...sel].filter((v) => !seen.has(v)).map((v) => ({ value: v, count: 0 })))
        .map((x) => ({
          value: x.value,
          label: `${(c === "connection" && t["conn_" + x.value]) || (c === "models" && ch.model_names?.[x.value]) || x.value} (${x.count})`,
        }));
    }
    return `<div class="flt-sec"><div class="flt-hd"><b>${t["flt_" + c]}</b><select data-bind="flt.${c}.mode">${opt("exclude", t.flt_exclude, d[c].mode === "exclude")}${opt("include", t.flt_include, d[c].mode === "include")}</select></div><div class="chips">${opts.length ? opts.map((o) => chip(`flt.${c}.item`, o.value, o.label, sel.has(o.value))).join("") : `<span class="muted">–</span>`}</div></div>`;
  };
  return (
    `<style>${SUB_CSS}</style>` +
    bn(t.flt_hint) +
    `<div class="card"><h2>${icon("home-automation")}${t.flt_homes}</h2><div class="chips">${homes.length ? homes.map((h) => chip("flt.home", h.value, `${h.value} (${h.count})`, (d.homes || []).includes(h.value))).join("") : `<span class="muted">${t.flt_no_homes}</span>`}</div><small class="muted">${t.flt_homes_hint}</small></div><div class="card mt"><h2>${icon("tune")}${t.flt_title}<span class="sp"></span><label class="muted">${t.flt_logic} <select data-bind="flt.logic">${opt("or", t.flt_or, d.logic === "or")}${opt("and", t.flt_and, d.logic === "and")}</select></label></h2>${FCATS.map(cat).join("")}</div><div class="card mt acts sticky-foot"><span class="num"><b>${pv.included ?? "–"}</b> / ${pv.total ?? "–"} ${t.flt_match}</span><span class="sp"></span>${dirty ? `<span class="dirty">● ${t.changed}</span><button class="btn" data-a="flt_discard">${t.cancel}</button>` : ""}<button class="btn pri" data-a="flt_save" ${dirty ? "" : "disabled"}>${t.save}</button></div>`
  );
}

export function renderKeys({ t, s, devs, deviceIcon, icon, esc = _esc, bn, zh }) {
  const ble = devs.filter((d) => d.protocol === "ble" || d.protocol === "mesh" || d.protocol === "ble_mesh" || d.bindkey);
  return (
    `<style>${SUB_CSS}</style>` +
    bn(t.keys_hint, "", "shield-key-outline") +
    `<div class="card"><h2>${icon("bluetooth")}${t.keys_title}<span class="sp"></span><span class="muted num">${ble.filter((d) => d.bindkey === "set").length} / ${ble.length}</span></h2>${
      ble.length
        ? ble
            .map((d) => {
              const has = d.bindkey === "set";
              const v = s.keyDraft[d.mac] || "";
              return `<div class="row">${icon(deviceIcon(d), 22, "muted")}<div class="name"><b>${esc(d.name || d.did)}</b><small title="${esc(d.model)}">${esc(d.model_name || d.model)} · ${t.mac} <code>${esc(d.mac || "–")}</code> · ${esc(t["conn_" + (d.protocol === "ble_mesh" ? "mesh" : d.protocol)] || d.protocol || "–")}</small></div>${
                has
                  ? `<span class="pill ok">${icon("key-variant", 14)}${t.key_set} · ${d.bindkey_source === "manual" ? t.key_source_manual : t.key_source_cloud}</span>`
                  : d.mac
                    ? `<div class="acts kform"><input class="kin" data-bind="key.${esc(d.mac)}" value="${esc(v)}" placeholder="${d.protocol === "ble" ? t.key_input : zh ? "网关自动解密 (可选)" : t.key_input}" maxlength="32" spellcheck="false" autocomplete="off"><button class="btn sm" data-a="key_save" data-mac="${esc(d.mac)}" ${/^[0-9a-fA-F]{32}$/.test(v) ? "" : "disabled"}>${t.save}</button></div>`
                    : `<span class="pill err">${t.key_missing}</span>`
              }</div>`;
            })
            .join("")
        : `<div class="empty">${icon("bluetooth", 40)}<p>${t.no_ble}</p></div>`
    }</div>`
  );
}

async function getFrontendCore(hass, type) {
  try {
    const r = await hass.connection.sendMessagePromise({ type, key: "core" });
    return r && typeof r.value === "object" && r.value ? r.value : null;
  } catch {
    return null;
  }
}

export async function loadSettings(panel) {
  const h = panel?._hass;
  if (!h?.connection?.sendMessagePromise) return;
  const isAdmin = h.user ? !!h.user.is_admin : true;
  const [uVal, sVal] = await Promise.all([
    getFrontendCore(h, "frontend/get_user_data"),
    isAdmin ? getFrontendCore(h, "frontend/get_system_data") : Promise.resolve(null),
  ]);
  panel._s.homeDef = {
    user: uVal ?? h.userData ?? null,
    sys: sVal ?? h.systemData ?? null,
  };
}

export function renderSettings({ t, s, panel, lang, LANGS, eq, opt, icon, esc = _esc, bn }) {
  const so = s.settings;
  if (!so) return "";
  const tr = (o, d = "") => o?.[lang] || o?.en || o?.zh || d;
  const sections = Object.groupBy(s.schema || [], (f) => f.section || "general");
  const dirty = Object.keys(s.draft).length;
  const field = (f) => {
    const v = f.key in s.draft ? s.draft[f.key] : so[f.key] ?? f.default;
    const label = tr(f.label, f.key);
    const help = tr(f.help);
    let input;
    if (f.type === "bool") {
      input = `<input type="checkbox" data-bind="set.${f.key}" ${v ? "checked" : ""}>`;
    } else if (f.type === "select") {
      input = `<select data-bind="set.${f.key}">${(f.options || [])
        .map((o) => {
          const ov = typeof o === "object" ? o.value : o;
          const ol = typeof o === "object" ? tr(o.label, o.value) : o;
          return opt(ov, ol, String(ov) === String(v));
        })
        .join("")}</select>`;
    } else {
      input = `<input type="${f.type === "int" || f.type === "float" ? "number" : f.secret ? "password" : "text"}" data-bind="set.${f.key}" value="${esc(v ?? "")}" ${f.min != null ? `min="${f.min}"` : ""} ${f.max != null ? `max="${f.max}"` : ""} ${f.type === "float" ? 'step="any"' : ""} ${f.placeholder ? `placeholder="${esc(f.placeholder)}"` : ""} autocomplete="off">`;
    }
    return `<div class="set"><div><b>${esc(label)}${f.key in s.draft ? ' <span class="dirty">●</span>' : ""}</b>${help ? `<small>${esc(help)}</small>` : ""}</div><div>${input}</div><button class="ib" data-a="set_default" data-key="${f.key}" title="${t.reset_default}: ${esc(JSON.stringify(f.default))}" ${eq(v, f.default) ? 'style="visibility:hidden"' : ""}>${icon("refresh", 18)}</button></div>`;
  };
  const secTitle = (k) => tr(s.schema.find((x) => (x.section || "general") === k && x.section_label)?.section_label, k);
  const isZh = isZhLang(lang);
  const isHant = lang === "zh-Hant";
  const uCore = s.homeDef?.user ?? panel?._hass?.userData ?? null;
  const sCore = s.homeDef?.sys ?? panel?._hass?.systemData ?? null;
  const userOn = uCore?.default_panel === "unihome";
  const sysOn = sCore?.default_panel === "unihome";
  const isAdmin = panel?._hass?.user ? !!panel._hass.user.is_admin : true;
  const busyHome = !!panel?._busy?.has?.("set_home");
  const redirSecs = {
    zhonghong: {
      hint: isZh ? "中弘/中宏网关已统一归口至「网关与中枢」管理（含实时状态、延迟与内机数）。" : "Manage the ZhongHong VRF gateway with live status and latency on Hubs & Gateways.",
      btns: [{ p: "hubs", label: isZh ? "前往网关与中枢" : "Open Hubs & Gateways" }],
    },
    hubs: {
      hint: isZh ? "本地中枢、小米中枢网关、Root 网关与 Aqara 网关均在专属页面统一配置。" : "Local hubs, central hubs, rooted gateways, and Aqara hubs are managed on their dedicated pages.",
      btns: [
        { p: "hubs", label: isZh ? "前往网关与中枢" : "Open Hubs & Gateways" },
        { p: "ecosystems", label: isZh ? "前往多生态（Aqara）" : "Open Ecosystems (Aqara)" },
      ],
    },
    ai: {
      hint: isZh ? "AI 服务地址、模型、规则与语音管家均在「AI」页面统一管理。" : "AI endpoint, model, rules, and voice steward are managed on the AI tab.",
      btns: [{ p: "ai", label: isZh ? "前往 AI 控制" : "Open AI Control" }],
    },
  };
  const renderSection = (k, fs) => {
    const fieldsHtml = (fs ?? []).map(field).join("");
    const redir = redirSecs[k];
    if (redir) {
      return `<div class="card"><h2>${esc(secTitle(k))}</h2><div class="set nav"><div><small style="margin-top:0">${esc(redir.hint)}</small></div><div class="acts">${redir.btns.map((b) => `<button type="button" class="btn sm" data-a="nav" data-p="${b.p}">${esc(b.label)}</button>`).join("")}</div></div><details class="sub-card mt8"><summary><span>${esc(isZh ? "底层参数（高级覆盖）" : "Raw overrides (advanced)")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${fieldsHtml}</div></details></div>`;
    }
    const cloudTop = k === "cloud"
      ? `<div class="set nav"><div><small style="margin-top:0">${esc(isZh ? "小米账号扫码登录、OAuth 授权及会话导入均在「云账号」页面操作。" : "Sign in via QR/OAuth and manage sessions on the Cloud Account page.")}</small></div><div class="acts"><button type="button" class="btn sm" data-a="nav" data-p="cloud">${esc(isZh ? "前往云账号" : "Open Cloud Account")}</button></div></div>`
      : "";
    let bleFoot = "";
    if (k === "ble") {
      const bleBusy = !!panel?._busy?.has?.("ble_join");
      const healBusy = !!panel?._busy?.has?.("ble_heal");
      const jr = s.bleJoinRes || null;
      const hr = s.bleHealRes || null;
      const healHist = Array.isArray(hr?.history) ? hr.history : (Array.isArray(s.status?.ble_self_heal_history) ? s.status.ble_self_heal_history : []);
      const cands = jr && Array.isArray(jr.candidates) ? jr.candidates : [];
      const candHtml = cands.length ? `<div class="mt8" style="display:grid;gap:6px">${cands.slice(0, 8).map((c) => {
        const badge = c.factory_reset
          ? (isZh ? "疑似误重置 · 自动自愈中" : "Factory reset · auto-healing")
          : (c.unprovisioned
            ? (isZh ? "待米家初次配网" : "Needs Mi Home pairing")
            : (c.encrypted ? (isZh ? "已捕获新广播" : "New broadcast") : (isZh ? "免密广播" : "Unencrypted")));
        return `<div class="kv"><span><b>${esc(c.name || c.model || (c.pdid ? `PDID ${c.pdid}` : c.mac))}</b> <code style="font-size:11.5px">${esc(c.mac)}</code></span><span class="muted">${esc(badge)}${c.predicted_room ? ` · ${esc(c.predicted_room)}` : ""}${c.rssi != null ? ` · ${esc(c.rssi)} dBm` : ""}</span></div>`;
      }).join("")}</div>` : "";
      const healHistHtml = healHist.length ? `<div class="banner ok" style="margin-top:8px">${icon("check", 16)}<div><b>${esc(isZh ? `已自动自愈恢复 ${healHist.length} 台重置设备` : `Self-healed ${healHist.length} reset device(s)`)}</b>${healHist.slice(0, 3).map((h) => `<div class="muted" style="font-size:12px;margin-top:2px">${esc(h.name || h.mac)} (${esc(h.mac)})${h.room ? ` · ${esc(h.room)}` : ""}${h.gateway ? ` · ${esc(h.gateway)}` : ""}${h.flex_restored ? (isZh ? " · 凌动已恢复" : " · Flex restored") : ""}</div>`).join("")}</div></div>` : "";
      bleFoot = `<div class="set nav"><div><b>${esc(isZh ? "立即扫描并同步新设备 / 自愈误重置开关" : "Discover New & Self-Heal Reset Switches")}</b><small>${esc(isZh ? "同步米家新增蓝牙/Mesh 设备与密钥；若开关或通断器被连续按压误重置，可调度就近网关重绑定并恢复名称、房间与凌动模式。" : "Sync newly paired Xiaomi BLE/Mesh devices and re-provision accidentally factory-reset switches via the nearest gateway.")}</small></div><div class="acts"><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="ble_discover_join" ${bleBusy ? "disabled" : ""}>${bleBusy ? icon("refresh", 14, "spin") : icon("bluetooth", 14)}${esc(isZh ? "发现并加入新设备" : "Discover & Join")}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="ble_self_heal" ${healBusy ? "disabled" : ""}>${healBusy ? icon("refresh", 14, "spin") : icon("refresh", 14)}${esc(isZh ? "巡检并自愈重置设备" : "Self-Heal Reset")}</button></div></div>${jr ? `<div class="banner ${jr.joined_count > 0 || jr.assigned_rooms > 0 ? "ok" : ""}" style="margin-top:8px">${icon("check", 16)}<div>${esc(isZh ? `已加入 ${jr.joined_count ?? 0} 台新设备 · 分配房间 ${jr.assigned_rooms ?? 0} 台 · 附近新广播 ${cands.length} 台` : `Joined ${jr.joined_count ?? 0} device(s), assigned ${jr.assigned_rooms ?? 0} room(s), nearby broadcasts: ${cands.length}`)}${candHtml}</div></div>` : ""}${hr ? `<div class="banner ${hr.healed_count > 0 ? "ok" : ""}" style="margin-top:8px">${icon("refresh", 16)}<div>${esc(isZh ? `网关巡检待配网设备 ${hr.scanned_unprovisioned ?? 0} 台 · 本次自愈恢复 ${hr.healed_count ?? 0} 台` : `Gateway unprovisioned scan: ${hr.scanned_unprovisioned ?? 0} · Healed ${hr.healed_count ?? 0} device(s)`)}</div></div>` : ""}${healHistHtml}`;
    }
    return `<div class="card"><h2>${esc(secTitle(k))}</h2>${cloudTop}${fieldsHtml}${bleFoot}</div>`;
  };
  const lblUser = isHant ? "一鍵設為 HA 預設首頁（目前帳號）" : isZh ? "一键设为 HA 默认首页（当前账号）" : "Set as HA Default Home Page (Current User)";
  const hlpUser = isHant
    ? "開啟後，目前帳號在電腦網頁與手機 HA App 打開時將直接進入 UniHome（寫入 HA 伺服器 frontend.user_data）。"
    : isZh
      ? "开启后，当前账号在电脑网页与手机 HA App 打开时将直接进入 UniHome（写入 HA 服务端 frontend.user_data，免开 F12）。"
      : "Opens UniHome directly on web and HA Companion App for this user (persisted in HA frontend.user_data).";
  const lblSys = isHant ? "設為全域系統預設首頁（所有帳號）" : isZh ? "设为全局系统默认首页（所有账号）" : "Set as System Default Home Page (All Users)";
  const hlpSys = isHant
    ? "為所有未單獨指定預設儀表板的家庭成員將 UniHome 設為系統預設首頁（寫入 frontend.system_data）。"
    : isZh
      ? "为所有未单独指定默认仪表盘的家庭成员将 UniHome 设为系统默认首页（写入 frontend.system_data）。"
      : "Sets UniHome as the system-wide default home page for users without a personal override.";
  const lblCard = isHant ? "Lovelace 自訂卡片（custom:unihome-panel）" : isZh ? "Lovelace 自定义卡片（custom:unihome-panel）" : "Lovelace Custom Card (custom:unihome-panel)";
  const hlpCard = isHant
    ? "已自動註冊到 HA 卡片選擇器，新建「面板（單張卡片）」或「分區」儀表板時可直接搜尋 UniHome 選用，或複製右側配置。"
    : isZh
      ? "已自动注册到 HA 卡片选择器，新建「面板（单张卡片）」或「分区」视图仪表盘时可直接搜索 UniHome 选用，或复制右侧配置。"
      : "Registered in the HA Card Picker — search 'UniHome' in a Panel or Sections dashboard view, or copy the YAML snippet.";
  return (
    `<style>${SUB_CSS}</style>` +
    bn(t.settings_hint) +
    `<div class="grid g1">${Object.entries(sections)
      .map(([k, fs]) => renderSection(k, fs))
      .join("")}<div class="card"><h2>${icon("translate")}${t.settings_panel}</h2><div class="set"><div><b>${t.language}</b></div><div><select data-bind="lang">${opt("auto", t.lang_auto, s.langPref === "auto")}${LANGS.map(([code, name]) => opt(code, name, s.langPref === code)).join("")}</select></div><span></span></div><div class="set"><div><b>${esc(lblUser)}</b><small>${esc(hlpUser)}</small></div><div><input type="checkbox" role="switch" aria-label="${esc(lblUser)}" data-ch="set_home" data-scope="user" ${userOn ? "checked" : ""} ${busyHome ? "disabled" : ""}></div><span></span></div>${isAdmin ? `<div class="set"><div><b>${esc(lblSys)}</b><small>${esc(hlpSys)}</small></div><div><input type="checkbox" role="switch" aria-label="${esc(lblSys)}" data-ch="set_home" data-scope="system" ${sysOn ? "checked" : ""} ${busyHome ? "disabled" : ""}></div><span></span></div>` : ""}<div class="set nav"><div><b>${esc(lblCard)}</b><small>${esc(hlpCard)}</small></div><div class="acts" style="justify-content:flex-end"><code style="font-size:12px">custom:unihome-panel</code><button type="button" class="btn sm" data-a="set_card_copy">${t.logs_copy}</button></div></div></div></div>${
      dirty
        ? `<div class="card mt acts sticky-foot"><span class="dirty">● ${t.changed} (${dirty})</span><span class="sp"></span><button class="btn" data-a="set_discard">${t.cancel}</button><button class="btn pri" data-a="set_save">${t.save}</button></div>`
        : ""
    }`
  );
}

const REG_ZH = {
  cn: "中国大陆 (cn)",
  de: "欧洲德国 (de)",
  i2: "印度 (i2)",
  ru: "俄罗斯 (ru)",
  sg: "新加坡 (sg)",
  us: "美国 (us)",
};

function fmtAgo(ts, t) {
  if (!ts) return t.never;
  const sec = Math.max(0, Date.now() / 1000 - ts);
  if (sec < 60) return `${Math.round(sec)} ${t.ago_s}`;
  if (sec < 3600) return `${Math.round(sec / 60)} ${t.ago_m}`;
  return `${Math.round(sec / 3600)} ${t.ago_h}`;
}

export function renderCloud({ t, s, busy, opt, icon, esc = _esc, bn, zh }) {
  const c = s.status?.cloud || {};
  const f = s.cloud;
  const region = s.cloudRegion || c.region || "cn";
  let flow = "";
  if (f) {
    const left = Math.max(0, Math.round((f.expires_in || 0) - (Date.now() - f.t0) / 1000));
    const lnk = f.url ? `<p><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>` : "";
    if (f.state === "pending" && f.method !== "oauth") {
      flow = `<div class="qr">${f.qr_image_url ? `<img src="${esc(f.qr_image_url)}" alt="QR" referrerpolicy="no-referrer">` : `<div class="ph">${icon("qrcode", 80)}</div>`}<div><p><b>${t.cloud_scan}</b></p><p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_waiting}${left ? ` <span class="num">${left}s</span>` : ""}</p>${lnk}<button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
    } else if (f.state === "pending") {
      flow = `<p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_oauth_hint}</p>${lnk}<div class="form"><input data-bind="oauthCode" value="${esc(s.oauthCode || "")}" placeholder="${esc(t.cloud_oauth_paste)}" autocomplete="off" spellcheck="false"><div class="acts"><button class="btn pri sm" data-a="cloud_oauth_submit" ${busy ? "disabled" : ""}>${esc(t.cloud_oauth_submit)}</button><button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
    } else if (f.state === "done") {
      flow = bn(t.cloud_ok, "", "check");
    } else {
      flow =
        bn(f.state === "expired" ? t.cloud_expired : esc(f.error || t.error), "err", "alert-circle-outline") +
        `<div class="acts"><button class="btn pri" data-a="cloud_start" data-method="${esc(f.method || "qr")}">${icon("qrcode", 16)}${f.method === "oauth" ? t.cloud_oauth : t.cloud_login}</button><button class="btn" data-a="cloud_cancel">${t.cancel}</button></div>`;
    }
  }
  const xhList = Array.isArray(s.xhAccounts) ? s.xhAccounts : null;
  const xhRows = xhList
    ? (xhList.length
        ? `<div class="kv" style="margin-top:10px">${xhList.map((a) => `<span>${esc(a.nick_name || a.user)} <small class="muted">(${esc(a.region)}${a.active ? ` · ${zh ? "xiaomi_home 已启用" : "active"}` : ""})</small></span><button type="button" class="btn sm" data-a="cloud_xh_import" data-uid="${esc(a.user_id)}" data-region="${esc(a.region)}" ${busy ? "disabled" : ""}>${zh ? "导入此账号" : "Import"}</button>`).join("")}</div>`
        : `<p class="muted" style="margin-top:8px">${zh ? "本机未检测到其他 xiaomi_home 账号缓存。" : "No xiaomi_home account storage found."}</p>`)
    : "";
  const xhBlock = `<div class="acts" style="margin-top:10px"><button type="button" class="btn sm" data-a="cloud_xh_scan" ${busy ? "disabled" : ""}>${icon("swap-horizontal", 15)}${zh ? "检测本机 xiaomi_home 多账号" : "Detect xiaomi_home accounts"}</button></div>${xhRows}`;
  const hz = s.status?.hubs?.zhonghong || {};
  const zhBadge = hz.host
    ? `<span class="pill ${hz.connected ? "ok" : ""}"><span class="dot"></span><code>${esc(hz.host)}</code> · ${esc(hz.connected ? t.state_connected : (zh ? "已配置" : "Configured"))}</span>`
    : `<span class="pill">${esc(zh ? "未配置" : "Unconfigured")}</span>`;
  const ecoDir = `<div class="card mt"><h2>${icon("hub")}${esc(zh ? "其他生态账号与网关入口" : "Other Ecosystem Accounts & Gateways")}</h2><div class="set nav"><div><b>${esc(zh ? "中弘/中宏网关与本地中枢" : "ZhongHong VRF & Local Hubs")}</b><small>${esc(zh ? "中弘空调网关 IP/端口、小米本地中枢与 Root 网关均在此统一配置。" : "Configure ZhongHong VRF, Xiaomi local/central hubs, and rooted gateways.")}</small></div><div class="acts">${zhBadge}<button type="button" class="btn sm" data-a="nav" data-p="hubs">${esc(zh ? "前往网关与中枢" : "Open Hubs & Gateways")}</button></div></div><div class="set nav"><div><b>${esc(zh ? "海尔智家 / 博西 Home Connect / 绿米 Aqara / 多品牌直连" : "Haier / Bosch Home Connect / Aqara / LAN Direct")}</b><small>${esc(zh ? "海尔账密、博西 OAuth 与密钥导入、Aqara 及多品牌局域网直连统一管理。" : "Manage Haier cloud, Home Connect OAuth, Aqara LAN keys, and multi-brand LAN.")}</small></div><button type="button" class="btn sm" data-a="nav" data-p="ecosystems">${esc(zh ? "前往多生态" : "Open Ecosystems")}</button></div><div class="set nav"><div><b>${esc(zh ? "国网 / 南网电费账号" : "SGCC / CSG Utility Accounts")}</b><small>${esc(zh ? "国家电网户号凭证与南方电网扫码/短信登录。" : "Configure State Grid credentials and China Southern Power Grid login.")}</small></div><button type="button" class="btn sm" data-a="nav" data-p="energy">${esc(zh ? "前往能源" : "Open Energy")}</button></div><div class="set nav"><div><b>${esc(zh ? "AI 服务与 API 密钥" : "AI Service & API Keys")}</b><small>${esc(zh ? "大模型接口地址、API 密钥与语音管家。" : "Configure LLM endpoints, API keys, and voice steward.")}</small></div><button type="button" class="btn sm" data-a="nav" data-p="ai">${esc(zh ? "前往 AI" : "Open AI")}</button></div></div>`;
  return `<style>${SUB_CSS}</style><div class="grid g2"><div class="card"><h2>${icon("account-circle-outline")}${t.cloud_status}<span class="sp"></span>${c.logged_in ? `<span class="pill ok">${t.logged_in}</span>` : `<span class="pill warn">${t.not_logged_in}</span>`}</h2><div class="kv">${c.logged_in ? `<span>${t.cloud_user}</span><span>${esc(c.user || "–")}</span>` : ""}<span>${t.cloud_region}</span><span>${esc(c.region || region)}</span>${c.logged_in ? `<span>${t.cloud_devices}</span><span class="num">${c.devices ?? "–"}</span><span>${t.cloud_last_sync}</span><span>${fmtAgo(c.last_sync, t)}</span>` : ""}</div><p class="muted">${t.cloud_fills}</p>${c.logged_in ? `<div class="acts"><button type="button" class="btn sm" data-a="nav" data-p="import">${icon("view-dashboard-outline", 15)}${esc(t.nav_import)}</button><button type="button" class="btn sm" data-a="cloud_logout" ${busy ? "disabled" : ""}>${zh ? "退出当前账号" : "Sign out"}</button></div>` : ""}${xhBlock}</div><div class="card"><h2>${icon("qrcode")}${c.logged_in ? t.cloud_relogin : t.cloud_login}</h2>${f ? flow : `<div class="form"><label>${t.cloud_region}<select data-bind="region">${Object.entries(REG_ZH).map(([r, l]) => opt(r, zh ? l : r, r === region)).join("")}</select></label><div class="acts"><button type="button" class="btn pri" data-a="cloud_start" data-method="qr" ${busy ? "disabled" : ""}>${busy ? icon("refresh", 16, "spin") : icon("qrcode", 16)}${t.cloud_login}</button>${(c.methods || []).includes("oauth") ? `<button type="button" class="btn" data-a="cloud_start" data-method="oauth" ${busy ? "disabled" : ""}>${t.cloud_oauth}</button>` : ""}</div><p class="muted" style="margin-top:10px;font-size:12px">${zh ? "提示：若同时保留官方/原版 xiaomi_home 在线，建议用「扫码登录」创建独立会话，避免共享 refresh_token 刷新互踢。" : "Tip: Scanning QR here creates an independent session so OAuth refresh_token rotation will not conflict with an active xiaomi_home integration."}</p></div>`}</div></div>${ecoDir}`;
}

export async function handleRootAction({ a, el, ds, panel, WS, eq, clone, csshArgs }) {
  const s = panel._s;
  const w = (tp, ex) => panel._ws(tp, ex);
  const so = (o) => w(WS.SETTINGS_SET, { options: o });
  const bws = (k, tp, ex) => panel._withBusy(k, () => w(tp, ex));
  const ok = () => panel._toast(panel.t.saved);
  const hubOk = () => {
    ok();
    return panel._lp("hubs");
  };
  switch (a) {
    case "wiz_open":
      s.wiz = panel._nw();
      if (panel._view === "root") panel._render();
      else panel._go("root");
      return false;
    case "wiz_close":
      s.wiz = null;
      panel._go("hubs");
      return false;
    case "wiz_back":
      s.wiz.step = Math.max(1, s.wiz.step - 1);
      s.wiz.confirm = "";
      return true;
    case "wiz_detect": {
      if (!s.wiz.host.trim()) return false;
      const q = { host: s.wiz.host.trim() };
      if (s.wiz.model.trim()) q.model = s.wiz.model.trim();
      s.wiz.det = await bws("wiz", WS.ROOT_DETECT, q);
      return true;
    }
    case "wiz_attach": {
      const det = s.wiz.det || {};
      if (!det.host) return false;
      await bws("wiz", WS.ROOT_ATTACH, { host: det.host, model: det.model || s.wiz.model || "" });
      s.wiz = null;
      ok();
      panel._go("hubs");
      return false;
    }
    case "wiz_plan":
      s.wiz.plan = await bws("wiz", WS.ROOT_PLAN, { host: s.wiz.det.host, profile: s.wiz.det });
      s.wiz.step = 2;
      return true;
    case "wiz_to_confirm":
      s.wiz.step = 3;
      s.wiz.result = null;
      return true;
    case "wiz_exec": {
      const p = s.wiz.plan;
      if (!p || s.wiz.confirm !== p.confirm_token) return false;
      s.wiz.result = await bws("wiz", WS.ROOT_EXECUTE, { plan: p, confirm: s.wiz.confirm });
      return true;
    }
    case "cloud_start": {
      const method = ds.method || "qr";
      const r = await bws("cloud", WS.CLOUD_START, { method, region: s.cloudRegion || s.status?.cloud?.region || "cn" });
      s.cloud = { ...r, state: "pending", t0: Date.now() };
      s.oauthCode = "";
      if (method === "oauth" && r.url) window.open(r.url, "_blank", "noopener");
      panel._render();
      panel._pc();
      return false;
    }
    case "cloud_oauth_submit": {
      const f = s.cloud, v = (s.oauthCode || "").trim();
      if (!f || !v) return false;
      const r = await bws("cloud", WS.CLOUD_OAUTH_SUBMIT, { flow_id: f.flow_id, code_or_url: v });
      if (r?.state === "done") {
        panel._clr("_pollT");
        s.cloud = r;
        s.oauthCode = "";
      } else {
        s.cloud = { ...f, ...r };
      }
      return true;
    }
    case "cloud_cancel":
      panel._clr("_pollT", "_cloudDoneT");
      s.cloud = null;
      s.oauthCode = "";
      return true;
    case "cloud_logout":
      await bws("cloud", WS.CLOUD_LOGOUT, {});
      panel._clr("_pollT", "_cloudDoneT");
      s.cloud = null;
      s.oauthCode = "";
      ok();
      return true;
    case "cloud_xh_scan": {
      const r = await bws("cloud", WS.CLOUD_XH, {});
      s.xhAccounts = Array.isArray(r?.accounts) ? r.accounts : [];
      return true;
    }
    case "cloud_xh_import": {
      if (!ds.uid || !ds.region) return false;
      await bws("cloud", WS.CLOUD_IMPORT_XH, { user_id: ds.uid, region: ds.region });
      s.cloud = null;
      ok();
      return true;
    }
    case "key_save": {
      const mac = ds.mac, v = (s.keyDraft[mac] || "").trim().toLowerCase();
      if (!/^[0-9a-f]{32}$/.test(v)) {
        panel._toast(panel.t.key_invalid);
        return false;
      }
      const cur = (s.settings && s.settings.ble_bindkeys) || {};
      const r = await so({ ble_bindkeys: { ...cur, [mac]: v } });
      s.settings = (r?.options) || s.settings;
      delete s.keyDraft[mac];
      const d = (s.devices || []).find((x) => x.mac === mac);
      if (d) {
        d.bindkey = "set";
        d.bindkey_source = "manual";
      }
      ok();
      return false;
    }
    case "set_default": {
      const f = s.schema.find((x) => x.key === ds.key);
      if (f) {
        if (eq(f.default, s.settings[f.key])) delete s.draft[f.key];
        else s.draft[f.key] = f.default;
      }
      return true;
    }
    case "set_save": {
      const r = await so(s.draft);
      s.settings = r?.options || { ...s.settings, ...s.draft };
      panel._ht(r?.hidden_tabs);
      s.draft = {};
      panel._render();
      ok();
      return false;
    }
    case "set_discard":
      s.draft = {};
      return true;
    case "set_home": {
      const isSys = ds.scope === "system";
      const on = !!el?.checked;
      const getTp = isSys ? "frontend/get_system_data" : "frontend/get_user_data";
      const setTp = isSys ? "frontend/set_system_data" : "frontend/set_user_data";
      await panel._withBusy("set_home", async () => {
        let cur = await getFrontendCore(panel._hass, getTp);
        if (!cur) {
          const fb = isSys ? (s.homeDef?.sys ?? panel._hass?.systemData) : (s.homeDef?.user ?? panel._hass?.userData);
          cur = fb && typeof fb === "object" ? fb : {};
        }
        const next = { ...cur };
        if (on) next.default_panel = "unihome";
        else delete next.default_panel;
        await panel._hass.connection.sendMessagePromise({ type: setTp, key: "core", value: next });
        const hd = (s.homeDef ||= { user: null, sys: null });
        if (isSys) {
          hd.sys = next;
          if (panel._hass) panel._hass.systemData = next;
        } else {
          hd.user = next;
          if (panel._hass) panel._hass.userData = next;
        }
      });
      const isZh = panel._zh;
      panel._toast(
        isZh
          ? on
            ? "已将 UniHome 设为默认首页"
            : "已恢复原默认首页设置"
          : on
            ? "UniHome set as default home page"
            : "Default home page restored"
      );
      panel._render();
      return false;
    }
    case "set_card_copy":
      await copyText("type: custom:unihome-panel\n", panel, panel.t.copied);
      return false;
    case "flt_save": {
      const r = await w(WS.FILTERS_SET, { filters: s.flt.draft });
      s.flt.saved = r.filters;
      s.flt.draft = clone(r.filters);
      s.flt.preview = r.preview;
      await panel._rf(panel._initSeq);
      ok();
      await panel._lp("import");
      return false;
    }
    case "flt_discard":
      s.flt.draft = clone(s.flt.saved);
      await panel._lp("import");
      return false;
    case "log_follow":
      s.follow = !s.follow;
      panel._render(1);
      if (s.follow) panel._sl(1);
      return false;
    case "log_copy": {
      const txt = panel._fl().map((l) => `${l.ts || ""} ${l.level} ${l.logger || ""} ${l.msg}`).join("\n");
      await copyText(txt, panel, panel.t.copied);
      return false;
    }
    case "log_reload":
      await panel._lp("logs");
      return false;
    case "gw_ctl": {
      const r = await w(WS.GATEWAY_CONTROL, { gateway: ds.host, action: ds.act, dry_run: true });
      s.gwCtl = { host: ds.host, action: ds.act, plan: r.plan };
      return true;
    }
    case "gw_ctl_run": {
      const g = s.gwCtl;
      if (!g) return false;
      const r = await w(WS.GATEWAY_CONTROL, { gateway: g.host, action: g.action, dry_run: false, confirm: g.action });
      s.gwCtl = null;
      panel._toast(r.ran ? panel.t.gw_sent : (r.reason || panel.t.error));
      return true;
    }
    case "gw_ctl_close":
      s.gwCtl = null;
      return true;
    case "cssh_pwd_vis":
      s.csshShowPwd = !s.csshShowPwd;
      return true;
    case "cssh_probe": {
      const c = panel._ec();
      if (!c.host.trim()) return false;
      s.csshProbe = await bws("cssh", WS.CENTRAL_SSH_PROBE, csshArgs(c));
      return true;
    }
    case "cssh_save": {
      const c = panel._ec();
      if (!c.host.trim()) return false;
      const r = await bws("cssh", WS.CENTRAL_SSH_SAVE, {
        enabled: true,
        ...csshArgs(c),
        keep_password: !c.password && !!c.has_password,
        mode: c.mode || "ssh_tunnel",
        plaintext: c.plaintext !== false,
      });
      if (r?.central_ssh) s.cssh = panel._csh(r.central_ssh);
      await hubOk();
      return false;
    }
    case "cssh_clear": {
      const r = await bws("cssh", WS.CENTRAL_SSH_CLEAR);
      s.csshProbe = s.csshAdv = null;
      s.csshShowPwd = false;
      s.cssh = panel._csh(r?.central_ssh);
      await hubOk();
      return false;
    }
    case "chost_save": {
      const ch = s.chost || {}, host = String(ch.host || "").trim();
      if (!host) return false;
      const port = parseInt(ch.port, 10) || 18883;
      const r = await bws("chost", WS.CENTRAL_HOST_SAVE, { host, port });
      s.chost = { host: "", port: 18883 };
      panel._toast(r?.probed_port && r.probed_port !== port ? `${panel.t.saved} (:${r.probed_port})` : panel.t.saved);
      await panel._lp("hubs");
      return false;
    }
    case "chost_clear":
      await bws("chost", WS.CENTRAL_HOST_CLEAR, ds.host ? { host: ds.host } : {});
      await hubOk();
      return false;
    case "set_toggle": {
      const isZh = ds.key === "zhonghong_enabled";
      const raw = ds.key in (s.settings || {})
        ? s.settings[ds.key]
        : (isZh ? s.status?.hubs?.zhonghong?.enabled !== false : false);
      const cur = !!raw && raw !== "off";
      const r = await so({ [ds.key]: isZh ? !cur : (cur ? "off" : "auto") });
      s.settings = r?.options || s.settings;
      if (isZh) s.zhDraft = null;
      await hubOk();
      return false;
    }
    case "zh_save": {
      const z = panel._zhCfg();
      const r = await bws("zh", WS.SETTINGS_SET, {
        options: {
          zhonghong_enabled: z.en,
          zhonghong_host: z.host.trim(),
          zhonghong_transport: z.tr,
          zhonghong_port: z.port,
          zhonghong_gateway_addr: z.gw,
        },
      });
      s.settings = r?.options || s.settings;
      s.zhDraft = null;
      await hubOk();
      return false;
    }
    case "esp_save": {
      const d = s.espDraft || {}, eco = s.eco?.esphome || {};
      s.eco = await w(WS.ESPHOME_ACTION, {
        action: "save_config",
        enabled: !!(d.enabled ?? eco.enabled ?? true),
        yaml_dir: d.yaml_dir ?? eco.yaml_dir ?? "",
        idle_ttl_s: parseInt(d.idle_ttl_s ?? eco.idle_ttl_s, 10) || 120,
        persistent: !!(d.persistent ?? eco.persistent ?? true),
      });
      s.espDraft = null;
      ok();
      return true;
    }
    default:
      return false;
  }
}

export async function handleAction({ fn, panel, WS }) {
  const isZh = panel._zh;
  if (fn === "ble_self_heal") {
    const r = await panel._withBusy("ble_heal", () => panel._ws(WS.ESPHOME_ACTION, { action: "ble_self_heal" }));
    panel._s.bleHealRes = r || { ok: true, scanned_unprovisioned: 0, healed_count: 0, healed: [], history: [] };
    if (r && r.healed_count > 0 && typeof panel._rf === "function") {
      await panel._rf(panel._initSeq);
    }
    panel._toast(isZh
      ? `已巡检重置设备：恢复 ${r?.healed_count ?? 0} 台`
      : `Self-heal scan finished: ${r?.healed_count ?? 0} restored`);
    panel._render(1);
    return;
  }
  if (fn !== "ble_discover_join") return;
  const r = await panel._withBusy("ble_join", () => panel._ws(WS.ESPHOME_ACTION, { action: "ble_discover_join" }));
  panel._s.bleJoinRes = r || { ok: true, joined_count: 0, assigned_rooms: 0, candidates: [] };
  if (r && r.joined_count > 0 && typeof panel._rf === "function") {
    await panel._rf(panel._initSeq);
  }
  panel._toast(isZh
    ? `已扫描同步：新加入 ${r?.joined_count ?? 0} 台，分配房间 ${r?.assigned_rooms ?? 0} 台`
    : `Synced: ${r?.joined_count ?? 0} joined, ${r?.assigned_rooms ?? 0} room(s) assigned`);
  panel._render(1);
}
