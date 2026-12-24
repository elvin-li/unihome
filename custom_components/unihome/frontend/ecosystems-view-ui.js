// Ecosystems view styles and shared form/card UI primitives.
import { detailsBox, fieldHtml, fmtIsoFinishTime, fmtUnit, hasValState, NO_AUTO, opt } from "./view-utils.js";
import { fmtEcoState } from "./ecosystems-view-i18n.js";

export const eb = (fn, label, { cls = "", ic = "", attrs = "", dis = false } = {}) =>
  `<button type="button" class="btn sm${cls ? ` ${cls}` : ""}" data-a="lazy" data-mod="ecosystems" data-fn="${fn}"${attrs ? ` ${attrs}` : ""}${dis ? " disabled" : ""}>${ic}${label}</button>`;
export const bi = (esc, bind, val, { type = "", ph = "", cls = "", attrs = NO_AUTO, extra = "" } = {}) =>
  `<input${type ? ` type="${type}"` : ""} data-bind="lazy.ecosystems.${bind}" value="${esc(val)}"${ph ? ` placeholder="${esc(ph)}"` : ""}${cls ? ` class="${cls}"` : ""}${attrs ? ` ${attrs}` : ""}${extra}>`;
export const bf = (esc, label, bind, val, o = {}) => fieldHtml(esc(label), bi(esc, bind, val, o), o.fCls || "");
export const bs = (esc, label, bind, cur, pairs, { fCls = "", attrs = "" } = {}) =>
  fieldHtml(esc(label), `<select data-bind="lazy.ecosystems.${bind}"${attrs ? ` ${attrs}` : ""}>${pairs.map(([v, l]) => opt(v, l, cur === v, false, esc)).join("")}</select>`, fCls);
export const subBox = (icon, open, sum, body, bind = "", style = "margin:6px 0 0") =>
  detailsBox("sub-card", bind, open, `${sum}<span class="sp"></span>${icon("chevron-down", 16, "chev")}`, body, style);
export const ecoBox = (icon, ic, icSz, title, body, { bind = "", open = false, pill = "", style = "" } = {}) =>
  detailsBox("eco-details", bind, open, `${icon(ic, icSz)}<span>${title}</span>${pill}<span class="sp"></span>${icon("chevron-down", 16, "chev")}`, body, style);

export function fsBlock(icon, iconName, titleHtml, bodyHtml, { extra = "", mt = 14, pt = 14, fs = 14, icSize = 16 } = {}) {
  return `<fieldset class="fg-fs" style="margin:${mt}px 0 0;padding-top:${pt}px;border-top:1px solid var(--uh-div)"><legend style="display:flex;align-items:center;gap:8px;width:100%;font-size:${fs}px;color:var(--primary-text-color)">${icon(iconName, icSize)}<span>${titleHtml}</span>${extra}</legend>${bodyHtml}</fieldset>`;
}

export function renderEntityControl(e, s, esc, icon, isZh) {
  if (!e || !e.entity_id) return "";
  if (e.domain === "light" || e.domain === "switch") {
    const isOn = e.state === "on";
    const actLbl = isOn ? s.turn_off : s.turn_on;
    return `<button type="button" class="tog ${isOn ? "on" : ""}" aria-pressed="${isOn}" title="${esc(actLbl)}" aria-label="${esc(`${e.name || ""} ${actLbl}`.trim())}" data-a="lazy" data-mod="ecosystems" data-fn="ent_toggle" data-domain="${esc(e.domain)}" data-eid="${esc(e.entity_id)}" data-on="${isOn ? "1" : "0"}"></button>`;
  }
  if (e.domain === "button") {
    return `<button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="ent_press" data-eid="${esc(e.entity_id)}">${icon("gesture-tap-button", 14)}${esc(s.press_btn)}</button>`;
  }
  if (e.domain === "select" && Array.isArray(e.options) && e.options.length) {
    return `<select aria-label="${esc(e.name || "")}" data-ch="eco_ctl" data-mode="sel_opt" data-eid="${esc(e.entity_id)}">${e.options.map((v) => opt(v, fmtEcoState(v, isZh, e.option_labels), String(v) === String(e.state), false, esc)).join("")}</select>`;
  }
  if (e.domain === "media_player") {
    const isPlaying = e.state === "playing";
    const svc = isPlaying ? "media_pause" : "media_play";
    return `<button type="button" class="btn sm ${isPlaying ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="ent_media" data-eid="${esc(e.entity_id)}" data-svc="${esc(svc)}">${icon(isPlaying ? "pause" : "play", 14)}${esc(isPlaying ? s.media_pause : s.media_play)}</button>`;
  }
  return "";
}

export function renderMetaLine(parts) {
  const xs = parts.filter(Boolean);
  return xs.length ? `<div class="meta-line">${xs.map((p) => `<span>${p}</span>`).join("")}</div>` : "";
}

export const _cleanEcoLabel = (name) => String(name || "").replace(/([\u4e00-\u9fff]{2,4})\1+/g, "$1");

export function renderEntityRow(e, s, esc, icon, isZh) {
  const ctl = renderEntityControl(e, s, esc, icon, isZh);
  const unit = hasValState(e.state) ? fmtUnit(e.unit, isZh) : "";
  const hideState = e.domain === "button" || e.domain === "switch" || e.domain === "light" || (e.domain === "select" && Array.isArray(e.options) && e.options.length);
  const valSpan = hideState ? "" : `<span class="num">${esc(fmtEcoState(e.state, isZh, e.option_labels, e.state_label))}${unit ? ` ${esc(unit)}` : ""}</span>`;
  const cleanName = _cleanEcoLabel(e.name || "");
  return `<div class="kv"><span title="${esc(cleanName)}">${esc(cleanName || "–")}</span><span class="acts">${valSpan}${ctl}</span></div>`;
}

export function renderHaCards(items, emptyMsg, iconName, s, { esc, icon, isZh }) {
  if (!items.length) return `<p class="muted" style="margin:6px 0">${esc(emptyMsg)}</p>`;
  return `<div class="grid gd">${items.map((d) => {
    const allEnts = Array.isArray(d.entities) ? d.entities : [];
    const headEnts = allEnts.slice(0, 8).map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("");
    const tailEnts = allEnts.slice(8);
    const tailHtml = tailEnts.length
      ? subBox(icon, false, `<span>${esc(s.more_entities)} (${tailEnts.length})</span>`, `<div class="kv-rows">${tailEnts.map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("")}</div>`)
      : "";
    const hero = d.hero || null;
    const heroLbl = (val, raw) => (val ? (isZh && /[\u4e00-\u9fff]/.test(String(val)) ? String(val) : fmtEcoState(raw || val, isZh)) : "");
    const heroState = hero ? heroLbl(hero.state, hero.state_raw) : "";
    const heroProg = hero ? heroLbl(hero.program, hero.program_raw) : "";
    const heroDoor = hero ? heroLbl(hero.door, hero.door_raw) : "";
    const heroPills = hero ? [
      heroState ? `<span class="pill ${["运行中", "running", "run"].includes(String(hero.state_raw || hero.state).toLowerCase()) ? "ok" : "pri"}">${esc(heroState)}</span>` : "",
      heroProg ? `<span class="pill">${esc(heroProg)}</span>` : "",
      hero.progress != null ? `<span class="pill num">${esc(hero.progress)}%</span>` : "",
      hero.finish_time ? `<span class="pill num">${esc(fmtIsoFinishTime(hero.finish_time, isZh) || hero.finish_time)}</span>` : "",
      heroDoor ? `<span class="pill">${esc(heroDoor)}</span>` : "",
    ].filter(Boolean).join("") : "";
    const heroBlock = heroPills ? `<div class="meta-line" style="margin:6px 0 4px">${heroPills}</div>${hero.progress != null ? `<div class="eco-meter"><i style="width:${Math.min(100, Math.max(0, Number(hero.progress) || 0))}%"></i></div>` : ""}` : "";
    const meta = renderMetaLine([
      d.manufacturer ? esc(d.manufacturer) : "",
      d.model ? `<code>${esc(d.model)}</code>` : "",
      d.entity_count ? `<span class="num">${esc(d.entity_count)} ${esc(s.entities)}</span>` : "",
    ]);
    return `<article class="card">
      <h2>${icon(iconName, 20)}<span>${esc(d.name || "–")}</span><span class="sp"></span><span class="pill pri">${esc(d.brand || d.domain || "–")}</span></h2>
      ${meta}
      ${heroBlock}
      ${headEnts ? `<div class="kv-rows">${headEnts}</div>` : ""}
      ${tailHtml}
    </article>`;
  }).join("")}</div>`;
}
