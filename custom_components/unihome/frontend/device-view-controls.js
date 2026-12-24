// Device dialog interactive event wiring and entity control rows.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";
import { ACTIVE_ST, CONN_ZH, COUNTDOWN_RE, ENT_ZH, EVENT_TYPE_ZH, FAN_ZH, HVAC_ZH, L, LIGHT_SCENES, PRESET_ZH, RAW_ENT_DOMAIN_ZH, RGB_SWATCHES, STATE_ZH, SWING_ZH, YEELIGHT_SCENE_ZH, _AQ_KIND_RE, _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, _isTempF, _toCelsius, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, loc, renderFaultPill, stripDevPrefix } from "./device-view-i18n.js";

export function onPreviewInput(el) {
  if (!el) return;
  const mn = Number(el.min || 0), mx = Number(el.max || 100);
  const ratio = Math.max(0, Math.min(1, (Number(el.value) - mn) / ((mx - mn) || 1)));
  const pct = ratio * 100;
  if (el.style && el.style.setProperty) {
    el.style.setProperty("--p", ratio.toFixed(4));
    el.style.setProperty("--pct", `${pct.toFixed(1)}%`);
  }
  const txt = fmtStep(el.value, el.step) + (el.dataset.unit || "");
  const box = el.closest ? (el.closest(".uh-ctl-block") || el.closest(".dev-srow")) : el.parentElement;
  const out = box && box.querySelector("output");
  if (out) out.textContent = txt;
  const row = el.closest && el.closest(".ios-row");
  const rowVal = row && row.querySelector("[data-preview-val]");
  if (rowVal) rowVal.textContent = txt;
}

export function initDialog(dlg, panel) {
  if (!dlg || dlg._uhInit) return;
  dlg._uhInit = true;
  let _activeWrap = null;
  const _clearScrub = (wrap = _activeWrap) => {
    if (!wrap) return;
    const st = wrap._htScrub;
    if (st) {
      if (st.raf) { cancelAnimationFrame(st.raf); st.raf = 0; }
      st.rect = null;
      if (st.line) st.line.setAttribute("hidden", "");
      if (st.dot1) st.dot1.setAttribute("hidden", "");
      if (st.dot2) st.dot2.setAttribute("hidden", "");
      if (st.tip) st.tip.hidden = true;
    }
    if (wrap === _activeWrap) _activeWrap = null;
  };
  dlg.addEventListener("error", (ev) => {
    const t = ev.target;
    if (t && t.tagName === "IMG" && t.classList?.contains("mi-cam-img")) t.style.display = "none";
  }, true);
  dlg.addEventListener("close", () => {
    if (dlg.open || dlg.hasAttribute?.("open") || dlg._opening) return;
    _clearScrub();
    if (panel._chgTimers instanceof Map) {
      for (const entry of panel._chgTimers.values()) {
        if (entry?.timer) clearTimeout(entry.timer);
        if (typeof entry?.resolve === "function") entry.resolve();
      }
      panel._chgTimers.clear();
    }
    stopAllHaWebRtc("dlg:", panel);
    if (panel._s.devDid || panel._s.devCfg) { panel._s.devDid = ""; panel._s.devTab = ""; panel._s.devCfg = 0; }
    if (panel._s?.lazyDraft?.device?.lg_return) delete panel._s.lazyDraft.device.lg_return;
    if (panel._scrim) panel._scrim.hidden = true;
    dlg.classList?.remove("ios-sheet");
    dlg._lastHtml = "";
    dlg.returnValue = "";
    dlg.replaceChildren();
  });
  if (typeof HTMLDialogElement === "undefined" || !("closedBy" in HTMLDialogElement.prototype)) {
    const _outsideDlg = (ev) => {
      const r = dlg.getBoundingClientRect();
      if (!r.width || !r.height) return false;
      return ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom;
    };
    let _pressedOutside = false;
    dlg.addEventListener("pointerdown", (ev) => {
      _pressedOutside = ev.target === dlg && _outsideDlg(ev);
    });
    dlg.addEventListener("pointerup", (ev) => {
      const wasOut = _pressedOutside;
      _pressedOutside = false;
      if (wasOut && ev.target === dlg && _outsideDlg(ev)) {
        if (panel._closeDlg) panel._closeDlg(true);
        else dlg.close();
      }
    });
  }
  dlg.addEventListener("keydown", (ev) => {
    const tab = ev.target && ev.target.closest && ev.target.closest('[role="tab"]');
    if (!tab || (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft")) return;
    ev.preventDefault();
    const order = [...dlg.querySelectorAll('.dev-tabs [role="tab"]')].map((el) => el.dataset.tab).filter(Boolean);
    const idx = order.indexOf(tab.dataset.tab);
    if (idx < 0) return;
    const next = order[(idx + (ev.key === "ArrowRight" ? 1 : order.length - 1)) % order.length];
    panel._s.devTab = next;
    const b = dlg.querySelector(".dlg-body");
    if (b) b.scrollTop = 0;
    if (panel._renderDlg) panel._renderDlg(); else panel._render(1);
    requestAnimationFrame(() => {
      if (!dlg.open || panel._dc) return;
      const n = dlg.querySelector(`#uh-tab-${next}`);
      if (n) n.focus();
    });
  });
  const _getHtScrub = (wrap) => {
    const raw = wrap?.dataset?.pts || "";
    let st = wrap?._htScrub;
    if (st && st.raw === raw) return st;
    let pts;
    try { pts = JSON.parse(raw || "[]"); } catch { return null; }
    if (!Array.isArray(pts) || !pts.length) return null;
    st = {
      raw,
      pts,
      svg: wrap.querySelector("svg.ht-svg"),
      line: wrap.querySelector("[data-ht-cross]"),
      dot1: wrap.querySelector("[data-ht-dot1]"),
      dot2: wrap.querySelector("[data-ht-dot2]"),
      tip: wrap.querySelector(".ht-tooltip"),
      rect: null,
      raf: 0,
      lastX: 0,
    };
    wrap._htScrub = st;
    return st;
  };
  const _refreshHtRect = (wrap) => {
    const st = _getHtScrub(wrap);
    if (!st) return null;
    const tgt = st.svg || wrap;
    st.rect = tgt.getBoundingClientRect ? tgt.getBoundingClientRect() : null;
    return st;
  };
  const _updateHtScrub = (wrap, clientX) => {
    if (!wrap || wrap.isConnected === false) return;
    const st = _getHtScrub(wrap);
    if (!st) return;
    const rect = st.rect || (st.svg || wrap).getBoundingClientRect?.();
    if (!rect || rect.width <= 0) return;
    st.rect = rect;
    const pts = st.pts;
    const vbX = Math.max(0, Math.min(480, ((clientX - rect.left) / rect.width) * 480));
    let lo = 0, hi = pts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pts[mid].x < vbX) lo = mid + 1;
      else hi = mid;
    }
    let best = pts[lo];
    if (lo > 0 && Math.abs(pts[lo - 1].x - vbX) <= Math.abs(best.x - vbX)) best = pts[lo - 1];
    const { line, dot1, dot2, tip } = st;
    if (line) { line.setAttribute("x1", best.x.toFixed(1)); line.setAttribute("x2", best.x.toFixed(1)); line.removeAttribute("hidden"); }
    if (dot1) {
      if (best.y1 != null) { dot1.setAttribute("cx", best.x.toFixed(1)); dot1.setAttribute("cy", best.y1.toFixed(1)); dot1.removeAttribute("hidden"); }
      else dot1.setAttribute("hidden", "");
    }
    if (dot2) {
      if (best.y2 != null) { dot2.setAttribute("cx", best.x.toFixed(1)); dot2.setAttribute("cy", best.y2.toFixed(1)); dot2.removeAttribute("hidden"); }
      else dot2.setAttribute("hidden", "");
    }
    if (tip) {
      tip.textContent = best.label || "";
      tip.hidden = false;
      const pct = Math.max(8, Math.min(88, (best.x / 480) * 100));
      tip.style.left = `${pct.toFixed(1)}%`;
      tip.style.transform = pct > 65 ? "translateX(-92%)" : "translateX(-12%)";
    }
  };
  dlg.addEventListener("pointerenter", (ev) => {
    const wrap = ev.target && ev.target.closest && ev.target.closest(".ht-svg-wrap");
    if (wrap) _refreshHtRect(wrap);
  }, true);
  dlg.addEventListener("pointermove", (ev) => {
    const wrap = ev.target && ev.target.closest && ev.target.closest(".ht-svg-wrap");
    if (!wrap) return;
    const st = _getHtScrub(wrap);
    if (!st) return;
    _activeWrap = wrap;
    st.lastX = ev.clientX;
    if (st.raf) return;
    st.raf = requestAnimationFrame(() => {
      st.raf = 0;
      _updateHtScrub(wrap, st.lastX);
    });
  });
  dlg.addEventListener("pointerdown", (ev) => {
    const wrap = ev.target && ev.target.closest && ev.target.closest(".ht-svg-wrap");
    if (wrap) {
      _activeWrap = wrap;
      _refreshHtRect(wrap);
      _updateHtScrub(wrap, ev.clientX);
    }
  });
  dlg.addEventListener("pointerleave", (ev) => {
    const wrap = ev.target && ev.target.closest && ev.target.closest(".ht-svg-wrap");
    if (!wrap) return;
    _clearScrub(wrap);
  }, true);
  dlg.addEventListener("pointercancel", (ev) => {
    const wrap = ev.target && ev.target.closest && ev.target.closest(".ht-svg-wrap");
    _clearScrub(wrap || _activeWrap);
  }, true);
}


export function rgbToHex(rgb) {
  if (!Array.isArray(rgb) || rgb.length < 3) return "#ffffff";
  return "#" + rgb.slice(0, 3).map((n) => Math.round(Math.max(0, Math.min(255, Number(n) || 0))).toString(16).padStart(2, "0")).join("");
}

export function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
  if (!m) return [255, 255, 255];
  const v = parseInt(m[1], 16);
  return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
}

export function parseJsonOrPrim(raw) {
  const s = String(raw ?? "").trim();
  if (s === "true") return true;
  if (s === "false") return false;
  if (s === "null") return null;
  if (s !== "" && !isNaN(Number(s))) return Number(s);
  if ((s.startsWith("[") && s.endsWith("]")) || (s.startsWith("{") && s.endsWith("}")) || (s.startsWith('"') && s.endsWith('"'))) {
    try { return JSON.parse(s); } catch (e) { /* Preserve raw text when JSON parsing fails. */ }
  }
  return s;
}

export function entState(panel, e) {
  if (panel && typeof panel._entState === "function") return panel._entState(e);
  return { state: e.cur_val != null ? String(e.cur_val) : "unknown", attributes: {} };
}

export function miotTag(e) {
  if (e.siid == null) return "";
  if (e.aiid != null) return `S${e.siid}.A${e.aiid}`;
  if (e.piid != null) return `S${e.siid}.P${e.piid}`;
  return "";
}

export const _ENT_ICONS = [
  [/\bfault\b|故障|\balarm\b|报警|error[_ ]code|fault[_ ]code/, "shield-alert-outline"],
  [/water.?heater|热水|速热|双源/, "water-boiler"],
  [/\bpump\b|热泵/, "water-pump"],
  [/\bfan\b|\bwind\b|风速|风档|风量/, "fan"],
  [/\btemp\b|temperature|温度|室温|水温/, "thermometer"],
  [/humid|湿度|moisture|浸水/, "water-percent"],
  [/\bconnect|\bonline\b|连接状态|在线/, "lan-connect"],
  [/\bpower\b|\bwatt\b|voltage|current|energy|kwh|功率|电压|电流|电量|用电|能耗|上电/, "flash"],
  [/\bled\b|indicator|指示灯|night|夜灯/, "lightbulb-outline"],
  [/\block\b|童锁/, "lock"],
  [/\bdelay\b|\btime\b|延时|定时|预约|\bresn\b|schedule/, "timer-outline"],
  [/\bradar\b|presence|存在|灵敏度/, "radar"],
  [/wireless|\bflex\b|凌动|无线|按键|\bbutton\b/, "gesture-tap-button"],
  [/\bsound\b|buzzer|\bvoice\b|提示音|蜂鸣|音量/, "speaker"],
  [/battery|电池/, "battery-60"],
  [/illum|照度|\blux\b|brightness/, "brightness-6"],
  [/\bsmoke\b|烟雾|烟感/, "smoke-detector"],
  [/\bdoor\b|门磁|门锁/, "door-open"],
  [/window|门窗|开窗/, "window-open-variant"],
  [/motion|人体/, "motion-sensor"],
];
export function entIcon(e) {
  const cleanKey = String(e.key || "").replace(/chu[_-]?fang/gi, "");
  const txt = `${e.device_class || ""} ${e.name || ""} ${cleanKey}`.toLowerCase().replace(/[_-]+/g, " ");
  for (const [rx, ic] of _ENT_ICONS) if (rx.test(txt)) return ic;
  return "tune";
}

export const db = (fn, lbl, { cls = "btn sm", dis = "", attrs = "" } = {}) =>
  `<button type="button" class="${cls}" ${dis} data-a="lazy" data-mod="device" data-fn="${fn}"${attrs ? ` ${attrs}` : ""}>${lbl}</button>`;
export const entDomain = (e) => {
  const eid = String(e?.entity_id || "");
  return e?.domain || (eid.includes(".") ? eid.split(".")[0] : "") || e?.platform || "";
};
export const sb = (dom, svc, eid, lbl, { cls = "btn sm", dis = "", attrs = "" } = {}, esc = _esc) =>
  `<button type="button" class="${cls}" ${dis} data-a="svc" data-domain="${esc(dom)}" data-svc="${esc(svc)}" data-eid="${esc(eid)}"${attrs ? ` ${attrs}` : ""}>${lbl}</button>`;
export const togSvc = (on, dom, eid, dis = "", esc = _esc) =>
  `<button type="button" class="tog ${on ? "on" : ""}" ${dis} aria-pressed="${on}" data-a="svc" data-domain="${esc(dom)}" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}"></button>`;
export const pwrBtn = (on, attrs, aria = "") =>
  `<button type="button" class="mi-pwr ${on ? "on" : ""}" aria-pressed="${on}" ${attrs}${aria ? ` aria-label="${aria}"` : ""}>⏻</button>`;
export const srow = (sliderOpts, outHtml, pre = "") =>
  `<div class="dev-srow">${pre}${rangeSlider(sliderOpts)}<output>${outHtml}</output></div>`;
export const iosGroup = (ic, title, body, right = "") =>
  `<div class="ios-group"><div class="ios-hd">${ic}${title}${right}</div>${body}</div>`;

export function haInfoBtn(e, esc, icon, s) {
  if (!e.entity_id) return "";
  return `<button type="button" class="icb" data-a="lazy" data-mod="device" data-fn="more_info" data-eid="${esc(e.entity_id)}" title="${esc(s.ha_more)}" aria-label="${esc(s.ha_more)}">${icon("information-outline", 14)}</button>`;
}

export function entHint(e, st, activeInHa, isZh) {
  const txt = `${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`;
  const on = activeInHa ? st.state === "on" : (e.cur_val === true || e.cur_val === 1 || st.state === "on");
  const off = activeInHa ? st.state === "off" : (e.cur_val === false || e.cur_val === 0 || st.state === "off");
  if (!on && !off) return "";
  if (/\bdual_heater_lock\b|锁定禁止双源速热|禁止双源速热/i.test(txt)) {
    if (on) return isZh ? "已锁定：自动拦截并关闭双源速热" : "Locked: blocks dual heat";
    return isZh ? "未锁定：允许开启双源速热" : "Unlocked: dual heat allowed";
  }
  if (/\bdual_heater\b|双源速热/i.test(txt)) {
    if (on) return isZh ? "热泵 + 电辅热协同" : "Heat pump + electric assist";
    return isZh ? "仅热泵节能运行" : "Heat pump only";
  }
  return "";
}

export function ctlBlock({ ic = "", title, out = "", body }) {
  return `<div class="uh-ctl-block"><div class="uh-ctl-hd">${ic}<span>${title}</span>${out}</div>${body}</div>`;
}

export function segButtons({ items, cur, disHa, fn, eid, attr = "val", dv = "", fmt = (x) => x, esc }) {
  return items.map((v) => {
    const sel = v === cur;
    return `<button type="button" class="btn sm mi-seg-btn ${sel ? "pri on" : ""}" ${disHa} aria-pressed="${sel}" data-a="lazy" data-mod="device" data-fn="${fn}" data-eid="${esc(eid)}" data-${attr}="${esc(v)}"${dv ? ` data-dv="${dv}"` : ""}>${esc(fmt(v))}</button>`;
  }).join("");
}

export function fmtEventParts(rawVal, sa, isZh, esc) {
  const valid = hasValState(rawVal);
  const evTxt = valid ? (fmtEventTime(rawVal, isZh) || fmtState(rawVal, isZh)) : (fmtState(rawVal, isZh) || "–");
  const fullTitle = valid ? fmtLocalFullTime(rawVal) : "";
  const evBadge = valid && sa.event_type ? `<span class="pill pri" style="font-size:11px;padding:1px 7px">${esc(fmtEventType(sa.event_type, isZh))}</span>` : "";
  return { evTxt, fullTitle, evBadge };
}

export function renderControlRow(dev, e, st, s, esc, icon, isZh, panel = null) {
  const a = st.attributes || {}, eid = e.entity_id || "", did = dev.did;
  const activeInHa = !!eid && !e.disabled && st.state !== "unavailable";
  const disHa = !eid || e.disabled || st.state === "unavailable" ? "disabled" : "", tag = miotTag(e);
  const labelName = cleanEntName(e, isZh, dev && dev.name);
  const isFanSel = /fan|wind|风速|风量|风档/i.test(`${e.key || ""} ${e.name || ""}`);
  const eLbls = e.option_labels || null;
  const optFmt = (v) => (isFanSel ? fmtFanMode(v, isZh, panel, eid) : fmtState(v, isZh, eLbls, panel, eid));
  const hint = entHint(e, st, activeInHa, isZh);
  const metaHtml = [
    !activeInHa && e.siid != null ? `<span class="pill pri">${esc(s.miot_direct)}</span>${tag ? `<code>${esc(tag)}</code>` : ""}` : "",
    !activeInHa && e.video_sid && e.key === "ir_led" ? `<span class="pill pri">${esc(isZh ? "G2H 直连" : "G2H Direct")}</span>` : "",
    hint ? `<span>${esc(hint)}</span>` : "",
  ].filter(Boolean).join("");

  const wrap = (rightCtrl, extraHtml = "") => `<div class="ios-row">
    <div class="ios-row-top">
      <div class="ios-ic">${icon(entIcon(e), 17)}</div>
      <div class="ios-info"><b title="${esc(e.name)}">${esc(labelName)}</b>
        ${metaHtml ? `<small>${metaHtml}</small>` : ""}
      </div>
      ${rightCtrl}
      ${e.disabled && eid ? `<button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="enable_ent" data-eid="${esc(eid)}">${esc(s.enable_ent)}</button>` : ""}
      ${haInfoBtn(e, esc, icon, s)}
    </div>
    ${extraHtml}
  </div>`;

  if (!activeInHa && e.siid != null) {
    const miotA = `data-did="${esc(did)}" data-siid="${e.siid}"`;
    if (e.aiid != null && e.platform === "button") {
      return wrap(db("miot_action", `${icon("gesture-tap-button", 15)}${esc(s.press)}`, { attrs: `${miotA} data-aiid="${e.aiid}"` }));
    }
    if (e.piid != null) {
      if (Array.isArray(e.choices) && e.choices.length) {
        const cur = e.cur_val;
        const opts = e.choices.map((c) => opt(c.v, optFmt(c.l), String(c.v) === String(cur), false, esc)).join("");
        return wrap(`<select data-ch="dev_ctl" data-mode="miot_prop" ${miotA} data-piid="${e.piid}" data-vtype="${typeof e.choices[0].v}">${opts}</select>`);
      }
      if (e.platform === "number" || Array.isArray(e.vrange)) {
        const [mn, mx, step] = e.vrange || [0, 100, 1];
        const hasKnown = e.cur_val != null && !isNaN(Number(e.cur_val));
        const cur = hasKnown ? Number(e.cur_val) : mn, pct = hasKnown ? sliderPct(cur, mn, mx) : 0;
        const u = fmtUnit(e.unit, isZh), unit = u ? ` ${esc(u)}` : "";
        const dispTxt = hasKnown ? `${esc(fmtStep(cur, step))}${unit}` : esc(fmtState("unknown", isZh) || "–");
        return wrap(`<span class="dev-val num">${dispTxt}</span>`, srow({ min: mn, max: mx, step, value: cur, pct, unit, mode: "miot_prop", attrs: `${miotA} data-piid="${e.piid}" data-vtype="number"`, escFn: esc }, dispTxt));
      }
      if (e.platform === "switch" || e.platform === "light" || typeof e.cur_val === "boolean") {
        const on = e.cur_val === true || e.cur_val === 1 || st.state === "on";
        return wrap(`<button type="button" class="tog ${on ? "on" : ""}" aria-pressed="${!!on}" data-a="lazy" data-mod="device" data-fn="miot_toggle" ${miotA} data-piid="${e.piid}" data-cur="${on ? "1" : "0"}"></button>`);
      }
    }
  }
  if (!activeInHa && e.video_sid && e.key === "ir_led") {
    const on = e.cur_val === true || e.cur_val === "on" || st.state === "on";
    return wrap(`<button type="button" class="tog ${on ? "on" : ""}" aria-pressed="${on}" data-a="lazy" data-mod="device" data-fn="g2h_ir_toggle" data-sid="${esc(e.video_sid)}" data-did="${esc(did)}" data-cur="${on ? "1" : "0"}"></button>`);
  }

  const eidAttr = `data-eid="${esc(eid)}"`;
  switch (e.platform) {
    case "light": {
      const on = st.state === "on";
      const modes = Array.isArray(a.supported_color_modes) ? a.supported_color_modes : [];
      const hasBr = a.brightness != null || modes.some((m) => m !== "onoff");
      const brDisp = on ? (a.brightness != null ? Math.round((a.brightness / 255) * 100) : 100) : 0;
      const brRow = hasBr ? srow({ min: 0, max: 100, value: brDisp, pct: sliderPct(brDisp, 0, 100), unit: "%", mode: "light_br", dis: disHa, attrs: eidAttr, escFn: esc }, `${brDisp}%`) : "";
      return wrap(togSvc(on, "light", eid, disHa, esc), brRow);
    }
    case "valve": {
      const isOpen = st.state === "open" || st.state === "opening";
      return wrap(`<button type="button" class="tog ${isOpen ? "on" : ""}" ${disHa} aria-pressed="${isOpen}" data-a="svc" data-domain="${esc(entDomain(e))}" data-svc="${isOpen ? "close_valve" : "open_valve"}" data-eid="${esc(eid)}"></button>`);
    }
    case "switch": case "input_boolean": case "siren": case "remote":
      return wrap(togSvc(st.state === "on", entDomain(e), eid, disHa, esc));
    case "select": {
      const opts = Array.isArray(a.options) && a.options.length ? a.options : (Array.isArray(e.choices) ? e.choices.map((c) => c.l) : []);
      return wrap(opts.length ? `<select ${disHa} data-ch="dev_ctl" data-mode="sel_opt" ${eidAttr}>${opts.map((v) => opt(v, optFmt(v), String(v) === String(st.state), false, esc)).join("")}</select>` : `<span class="dev-val">${esc(optFmt(st.state))}</span>`);
    }
    case "number": {
      const mn = safeNum(a.min ?? (e.vrange ? e.vrange[0] : 0), 0), mx = safeNum(a.max ?? (e.vrange ? e.vrange[1] : 100), 100), step = safeNum(a.step ?? (e.vrange ? e.vrange[2] : 1), 1);
      const hasKnown = hasValState(st.state) && !isNaN(Number(st.state)), val = hasKnown ? Number(st.state) : mn;
      const u = fmtUnit(a.unit_of_measurement || e.unit, isZh), uTxt = u ? ` ${esc(u)}` : "";
      const dispTxt = hasKnown ? `${esc(fmtStep(val, step))}${uTxt}` : esc(fmtState(st.state, isZh) || "–");
      return wrap(`<span class="dev-val num">${dispTxt}</span>`, srow({ min: mn, max: mx, step, value: val, pct: hasKnown ? sliderPct(val, mn, mx) : 0, unit: uTxt, mode: "num_val", dis: disHa, attrs: eidAttr, escFn: esc }, dispTxt));
    }
    case "water_heater": {
      const on = hasValState(st.state) && st.state !== "off";
      const opList = Array.isArray(a.operation_list) ? a.operation_list : [];
      const canTemp = a.supported_features == null || Boolean(a.supported_features & 1);
      const canOp = opList.length > 0 && (a.supported_features == null || Boolean(a.supported_features & 2));
      const canOnOff = a.supported_features == null || Boolean(a.supported_features & 8);
      const minT = safeNum(a.min_temp, 30), maxT = safeNum(a.max_temp, 75), step = safeNum(a.target_temp_step, 1);
      const hasT = a.temperature != null && !isNaN(Number(a.temperature)), tv = hasT ? Number(a.temperature) : minT, tvTxt = fmtStep(tv, step);
      const infoTxt = [a.current_temperature != null ? `${fmtState(a.current_temperature, isZh)}°C` : "", hasT ? `→ ${tvTxt}°C` : (on && st.state !== "on" ? fmtWhMode(st.state, isZh) : "")].filter(Boolean).join(" ");
      const togBtn = canOnOff ? togSvc(on, "water_heater", eid, disHa, esc) : `<button type="button" class="tog ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="lazy" data-mod="device" data-fn="wh_mode" ${eidAttr} data-mode="${esc(on ? "off" : (opList.find((m) => m !== "off") || "on"))}"></button>`;
      const tRow = canTemp ? srow({ min: minT, max: maxT, step, value: tv, pct: hasT ? sliderPct(tv, minT, maxT) : 0, unit: "°C", mode: "wh_temp", dis: disHa, attrs: eidAttr, escFn: esc }, hasT ? `${esc(tvTxt)}°C` : "–") : "";
      const opRow = canOp ? `<div class="dev-srow"><span class="muted" style="font-size:12px">${esc(s.op_mode)}</span><select ${disHa} data-ch="dev_ctl" data-mode="wh_mode_sel" ${eidAttr}>${opList.map((mv) => opt(mv, fmtWhMode(mv, isZh), String(mv) === String(st.state), false, esc)).join("")}</select></div>` : "";
      return wrap(`${infoTxt ? `<span class="dev-val num" style="margin-inline-end:6px">${esc(infoTxt)}</span>` : ""}${togBtn}`, `${tRow}${opRow}`);
    }
    case "climate": {
      const on = hasValState(st.state) && st.state !== "off";
      const hvacModes = Array.isArray(a.hvac_modes) ? a.hvac_modes : [];
      const mn = safeNum(a.min_temp, 16), mx = safeNum(a.max_temp, 30), step = safeNum(a.target_temp_step, 0.5);
      const hasT = a.temperature != null && !isNaN(Number(a.temperature)), tv = hasT ? Number(a.temperature) : mn;
      const tvTxt = hasT ? `${fmtStep(tv, step)}°C` : fmtHvacMode(st.state, isZh);
      const tRow = srow({ min: mn, max: mx, step, value: tv, pct: hasT ? sliderPct(tv, mn, mx) : 0, unit: "°C", mode: "clim_temp", dis: disHa, attrs: eidAttr, escFn: esc }, esc(tvTxt));
      const modeSel = hvacModes.length ? `<div class="dev-srow"><span class="muted" style="font-size:12px">${esc(s.hvac_mode)}</span><select ${disHa} data-ch="dev_ctl" data-mode="clim_mode_sel" ${eidAttr}>${hvacModes.map((mv) => opt(mv, fmtHvacMode(mv, isZh), String(mv) === String(st.state), false, esc)).join("")}</select></div>` : "";
      return wrap(`<span class="dev-val num" style="margin-inline-end:6px">${esc(tvTxt)}</span>${togSvc(on, "climate", eid, disHa, esc)}`, `${tRow}${modeSel}`);
    }
    case "fan": {
      const on = st.state === "on", hasPct = a.percentage != null || ((a.supported_features || 0) & 1);
      const pctVal = a.percentage != null ? safeNum(a.percentage, 0) : (on ? 50 : 0), step = safeNum(a.percentage_step, 1) || 1;
      const pctRow = hasPct ? srow({ min: 0, max: 100, step, value: pctVal, pct: sliderPct(pctVal, 0, 100), unit: "%", mode: "fan_pct", dis: disHa, attrs: eidAttr, escFn: esc }, `${fmtStep(pctVal, step)}%`) : "";
      return wrap(togSvc(on, "fan", eid, disHa, esc), pctRow);
    }
    case "cover": {
      const sf = a.supported_features;
      const canOpen = sf == null || Boolean(sf & 1);
      const canClose = sf == null || Boolean(sf & 2);
      const canStop = sf == null || Boolean(sf & 8);
      const hasPos = a.current_position != null || (sf != null && Boolean(sf & 4));
      const pos = a.current_position != null && a.current_position !== "" && Number.isFinite(Number(a.current_position))
        ? Number(a.current_position)
        : (st.state === "open" ? 100 : 0);
      const btns = [];
      if (canOpen) btns.push(sb("cover", "open_cover", eid, esc(s.open), { dis: disHa }, esc));
      if (canStop) btns.push(sb("cover", "stop_cover", eid, esc(s.stop), { dis: disHa }, esc));
      if (canClose) btns.push(sb("cover", "close_cover", eid, esc(s.close_cover), { dis: disHa }, esc));
      const cmds = btns.length ? `<div class="icbs">${btns.join("")}</div>` : "";
      return wrap(cmds, hasPos ? srow({ min: 0, max: 100, value: pos, pct: sliderPct(pos, 0, 100), unit: "%", mode: "cover_pos", dis: disHa, attrs: eidAttr, escFn: esc }, `${pos}%`) : "");
    }
    case "humidifier": {
      const on = st.state === "on", mn = safeNum(a.min_humidity, 30), mx = safeNum(a.max_humidity, 80), hv = safeNum(a.humidity, 55);
      return wrap(togSvc(on, "humidifier", eid, disHa, esc), srow({ min: mn, max: mx, value: hv, pct: sliderPct(hv, mn, mx), unit: "%", mode: "hum_pct", dis: disHa, attrs: eidAttr, escFn: esc }, `${hv}%`));
    }
    case "time": {
      const rawT = hasValState(st.state) ? String(st.state).trim() : (e.cur_val != null ? String(e.cur_val).trim() : "");
      const m = /^(\d{1,2}:\d{2})/.exec(rawT);
      return wrap(`<input type="time" value="${esc(m ? m[1].padStart(5, "0") : "")}" ${disHa} data-ch="dev_ctl" data-mode="time_val" ${eidAttr}>`);
    }
    case "button": case "input_button": return wrap(sb(entDomain(e), "press", eid, `${icon("gesture-tap-button", 15)}${esc(s.press)}`, { dis: disHa }, esc));
    case "text":
      return wrap(`<span class="dev-val">${esc(fmtState(st.state, isZh))}</span>`, `<div class="dev-srow"><input type="text" data-bind="lazy.device.txt_${esc(e.key)}" value="${esc(st.state === "unknown" || st.state === "unavailable" ? "" : st.state)}" style="flex:1">${db("text_set", esc(s.apply), { dis: disHa, attrs: `${eidAttr} data-key="${esc(e.key)}"` })}</div>`);
    case "notify": {
      const isVirt = /virtual|虚拟事件/i.test(`${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`);
      const ph = isVirt ? (isZh ? "输入虚拟事件名称（联动米家自动化）…" : "Virtual event name…") : (isZh ? "输入指令或播报文本…" : "Message…");
      const btnLbl = isVirt ? (isZh ? "触发事件" : "Emit") : (isZh ? "发送" : "Send");
      const extraA = `${eidAttr} data-key="${esc(e.key)}" data-did="${esc(did)}"${e.siid != null ? ` data-siid="${e.siid}"` : ""}${e.aiid != null ? ` data-aiid="${e.aiid}"` : ""}`;
      const draft = (panel ? lazyDraft(panel, "device") : null) || {};
      return wrap("", `<div class="dev-srow"><input type="text" data-bind="lazy.device.ntf_${esc(e.key)}" value="${esc(draft[`ntf_${e.key}`] ?? "")}" placeholder="${esc(ph)}" style="flex:1">${db("notify_send", `${icon("play", 14)}${esc(btnLbl)}`, { dis: activeInHa ? disHa : "", attrs: extraA })}</div>`);
    }
    default: {
      const fp = isFaultEnt(e) ? renderFaultPill(st.state, isZh, esc) : "";
      return wrap(fp || `<span class="dev-val">${esc(fmtState(st.state, isZh, eLbls, panel, eid))}</span>`);
    }
  }
}
