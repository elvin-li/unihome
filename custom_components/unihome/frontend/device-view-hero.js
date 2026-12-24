// Device hero stage, camera WebRTC stage, and KPI strip.
import { fmtEventTime, fmtFloat, fmtLocalFullTime, fmtScaledValUnit, fmtStep, fmtUnit, hasValState, isIsoTimestamp, isZhLang, rangeSlider, safeImgSrc, safeNum, sliderPct, syncHaWebRtcVideo } from "./view-utils.js";
import { COUNTDOWN_RE, LIGHT_SCENES, RGB_SWATCHES, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, renderFaultPill } from "./device-view-i18n.js";
import { _resolveArchiveCam } from "./device-view-logs.js";
import { ctlBlock, entDomain, entIcon, entState, pwrBtn, rgbToHex, segButtons } from "./device-view-controls.js";

export function renderLightRgbControl({ hasRgb, ctlBlock, esc, s, showRgb, rgbNums, disHa, eid, rgbToHex, rgbColor }) {
  return hasRgb ? ctlBlock({ title: esc(s.rgb_color), body: `<div class="swatches">${RGB_SWATCHES.map((c) => { const match = showRgb && Math.max(Math.abs(c[0] - rgbNums[0]), Math.abs(c[1] - rgbNums[1]), Math.abs(c[2] - rgbNums[2])) <= 8; return `<button type="button" class="swatch ${match ? "on" : ""}" style="background:rgb(${c.join(",")})" ${disHa} data-a="lazy" data-mod="device" data-fn="light_rgb_preset" data-eid="${esc(eid)}" data-rgb="${c.join(",")}" aria-label="rgb(${c.join(",")})"></button>`; }).join("")}<input class="dev-color" type="color" value="${esc(rgbToHex(rgbColor))}" ${disHa} data-ch="dev_ctl" data-mode="light_rgb" data-eid="${esc(eid)}"></div>` }) : "";
}
export function renderLightEffectsControl({ effects, ctlBlock, esc, s, effect, fmtState, isZh, panel, eid, disHa }) {
  return effects.length ? ctlBlock({ title: esc(s.effect), out: effect ? `<output>${esc(fmtState(effect, isZh, null, panel, eid))}</output>` : "", body: `<div class="dev-presets mi-seg-grid" role="group">${effects.map((fx) => `<button type="button" class="btn sm mi-seg-btn ${fx === effect ? "pri on" : ""}" ${disHa} aria-pressed="${fx === effect}" data-a="lazy" data-mod="device" data-fn="light_fx" data-mode="light_fx" data-eid="${esc(eid)}" data-val="${esc(fx)}">${esc(fmtState(fx, isZh, null, panel, eid))}</button>`).join("")}</div>` }) : "";
}

export const WH_KPI_KEYS = ["odd_hot_water", "hot_water", "water_level", "power", "energy", "pm25", "tds_out", "battery", "remaining_time", "fault"];
export const HERO_KPI_KEYS = ["power", "energy", "temperature", "humidity", "pm25", "carbon_dioxide", "volatile_organic_compounds", "illuminance", "battery", "water_level", "tds", "filter", "remaining_time", "left_time"];

export function heroKpiRank(se, val, plat) {
  const txt = `${se.device_class || ""} ${se.key || ""} ${se.name || ""}`.toLowerCase();
  if (plat === "water_heater") {
    const wi = WH_KPI_KEYS.findIndex((k) => txt.includes(k));
    if (wi >= 0) return wi;
  }
  const hi = HERO_KPI_KEYS.findIndex((k) => (se.device_class || "").toLowerCase() === k || txt.includes(k));
  if (hi >= 0) return 20 + hi;
  if (COUNTDOWN_RE.test(txt) && Number(val) > 0) return 40;
  if (isFaultEnt(se)) return isHealthyFaultVal(val) ? 95 : 41;
  return 80;
}

export function buildHeroStrip(dev, sensEnts, panel, esc, icon, isZh, hasHeroCtl, plat) {
  const items = [];
  for (const se of sensEnts) {
    if (se.disabled) continue;
    const ss = entState(panel, se), sa = ss.attributes || {};
    const val = hasValState(ss.state) ? ss.state : se.cur_val;
    if (!hasValState(val)) continue;
    if (isDiagNoiseEnt(se, val) || isIdleCountdownEnt(se, val)) continue;
    if (hasHeroCtl && plat === "light" && isFaultEnt(se) && isHealthyFaultVal(val)) continue;
    items.push({ se, sa, val, rank: heroKpiRank(se, val, plat) });
  }
  items.sort((a, b) => a.rank - b.rank);
  const top4 = items.slice(0, 4);
  const pills = top4.map(({ se, sa, val }) => {
    const seName = cleanEntName(se, isZh, dev && dev.name);
    const isLivePower = (se.device_class || "").toLowerCase() === "power" || /(?:^|\s|\b)功率|power/i.test(seName);
    const priCls = isLivePower ? " pri" : "";
    if (isFaultEnt(se)) {
      const fp = renderFaultPill(val, isZh, esc);
      if (fp) return `<span class="mi-metric${priCls}">${icon(entIcon(se), 14, "muted")}<span>${esc(seName)}</span>${fp}</span>`;
    }
    if (se.platform === "event" || isIsoTimestamp(val)) {
      return `<span class="mi-metric${priCls}" title="${esc(fmtLocalFullTime(val))}">${icon(entIcon(se), 14, "muted")}<span>${esc(seName)}</span><b>${esc(fmtEventTime(val, isZh) || fmtState(val, isZh))}</b></span>`;
    }
    const rawUnit = sa.unit_of_measurement || se.unit || "";
    const scaled = fmtScaledValUnit(val, rawUnit, se, isZh);
    const unit = scaled ? scaled.unit : fmtUnit(rawUnit, isZh);
    const valTxt = scaled ? scaled.val : fmtState(val, isZh);
    const sep = unit && /^[\u4e00-\u9fffA-Za-z]/.test(unit) ? " " : "";
    return `<span class="mi-metric${priCls}">${icon(entIcon(se), 14, isLivePower ? "pri" : "muted")}<span>${esc(seName)}</span><b class="num">${esc(valTxt)}${sep}${esc(unit)}</b></span>`;
  }).join("");
  return pills ? `<div class="mi-metric-strip${top4.length >= 3 ? " cols2" : ""}">${pills}</div>` : "";
}

export function buildCamProxyUrl(panel, camEid, ts) {
  if (!camEid) return "";
  const camSt = panel?._hass?.states?.[camEid];
  const attrs = camSt?.attributes || {};
  const tok = String(attrs.access_token || "").trim();
  const ep = safeImgSrc(attrs.entity_picture);
  const base = tok
    ? `/api/camera_proxy/${encodeURIComponent(camEid)}?token=${encodeURIComponent(tok)}`
    : (ep || `/api/camera_proxy/${encodeURIComponent(camEid)}`);
  if (!ts) return base;
  return `${base}${base.includes("?") ? "&" : "?"}t=${encodeURIComponent(ts)}`;
}

export function renderRtcStageBox(camEid, name, draft, panel, s, esc, icon, { isZh, archiveDid = "" }) {
  if (!camEid) return "";
  const isRtc = draft.rtc_eid === camEid;
  const rtcSt = isRtc ? (draft.rtc_state || "connecting") : "idle";
  const rtcErr = isRtc ? (draft.rtc_err || "") : "";
  const badgeTxt = isRtc ? (rtcSt === "error" ? (rtcErr || "Error") : (rtcSt === "live" ? "" : s.cam_webrtc_connecting)) : "";
  const camSt = panel?._hass?.states?.[camEid];
  const tokTail = String(camSt?.attributes?.access_token || "").slice(-8);
  const effTs = draft.cam_ts || (!draft.cam_err && (tokTail || camSt?.attributes?.entity_picture) ? (tokTail || "1") : "");
  const camSrc = effTs ? buildCamProxyUrl(panel, camEid, effTs) : "";
  const rtcPoster = draft.cam_ts && camSrc ? `poster="${esc(camSrc)}" ` : "";
  const muted = draft.rtc_muted !== false;
  const camBusy = !!draft.cam_busy;
  if (isRtc) syncHaWebRtcVideo(`dlg:${camEid}`, muted, panel);
  return `<div class="mi-cam-wrap">
    <span class="mi-cam-badge"${badgeTxt ? "" : " hidden"}>${esc(badgeTxt)}</span>
    ${isRtc
      ? `<video class="mi-cam-video" id="uh-dlg-rtc-video" data-rtc-eid="${esc(camEid)}" width="1280" height="720" ${rtcPoster}autoplay playsinline ${muted ? "muted" : ""} controls preload="none"></video>`
      : `${camSrc ? `<img class="mi-cam-img" src="${esc(camSrc)}" alt="" data-a="lazy" data-mod="device" data-fn="rtc_start" data-eid="${esc(camEid)}">` : ""}<div class="mi-cam-overlay"${camSrc ? ' style="background:linear-gradient(180deg,rgba(15,23,42,.1),rgba(15,23,42,.62))"' : ""}><button type="button" class="btn pri" data-a="lazy" data-mod="device" data-fn="rtc_start" data-eid="${esc(camEid)}">${icon("play", 16)}${esc(s.cam_webrtc_play)}</button>${isZh ? `<small style="opacity:.88">${esc(s.cam_webrtc_idle)}</small>` : ""}</div>`}
  </div>
  <div class="dev-presets">
    ${isRtc
      ? `<button type="button" class="btn sm err" data-a="lazy" data-mod="device" data-fn="rtc_stop" data-eid="${esc(camEid)}">${icon("stop", 15)}${esc(s.cam_webrtc_stop)}</button>
         <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="rtc_mute" data-eid="${esc(camEid)}">${icon("speaker", 15)}${esc(muted ? s.cam_unmute : s.cam_mute)}</button>`
      : `<button type="button" class="btn pri sm" data-a="lazy" data-mod="device" data-fn="rtc_start" data-eid="${esc(camEid)}">${icon("play", 15)}${esc(s.cam_webrtc_play)}</button>`}
    <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="cam_refresh" data-eid="${esc(camEid)}" ${camBusy ? "disabled" : ""}>${icon("refresh", 15, camBusy ? "spin" : "")}${esc(s.cam_refresh)}</button>
    <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="more_info" data-eid="${esc(camEid)}">${icon("camera-outline", 15)}${esc(s.cam_stream)}</button>
    ${archiveDid ? `<button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="go_cam_archive" data-did="${esc(archiveDid)}">${icon("tune", 15)}${esc(isZh ? "本地录像" : "Local Archive")}</button>` : ""}
  </div>`;
}

export function renderCateyeHero(dev, sensEnts, diagEnts, panel, s, esc, icon, isZh, draft = {}, archiveDid = "") {
  const camEnt = (dev.entities || []).find((e) => !e.disabled && e.platform === "camera" && e.entity_id) || null;
  const evEnt = sensEnts.find((se) => !se.disabled && (se.platform === "event" || isIsoTimestamp(entState(panel, se).state))) || null;
  const motionEnt = sensEnts.find((se) => !se.disabled && se.platform === "binary_sensor") || null;
  const batEnt = sensEnts.concat(diagEnts).find((se) => !se.disabled && se.device_class === "battery") || null;
  const evSt = evEnt ? entState(panel, evEnt) : null;
  const evRaw = evSt && hasValState(evSt.state) ? evSt.state : "";
  const evTime = evRaw ? (fmtEventTime(evRaw, isZh) || fmtState(evRaw, isZh)) : "";
  const evType = evSt?.attributes?.event_type ? fmtEventType(evSt.attributes.event_type, isZh) : "";
  const mSt = motionEnt ? entState(panel, motionEnt) : null;
  const batVal = batEnt ? entState(panel, batEnt).state : null;
  const bigTxt = evTime
    ? [evType || cleanEntName(evEnt, isZh, dev.name), evTime].filter(Boolean).join(" · ")
    : (mSt && hasValState(mSt.state) ? fmtState(mSt.state, isZh) : (dev.online ? (isZh ? "待机守卫" : "Standby") : s.offline));
  const subParts = [];
  if (evEnt && !evType) subParts.push(cleanEntName(evEnt, isZh, dev.name));
  if (batVal != null && hasValState(batVal) && !isNaN(Number(batVal))) subParts.push(`${s.battery || (isZh ? "电量" : "Battery")} ${batVal}%`);
  if (dev.protocol) subParts.push(connLabel(dev.protocol, isZh));
  const stripHtml = buildHeroStrip(dev, sensEnts.filter((se) => se !== evEnt), panel, esc, icon, isZh, true, "camera");
  const rtcHtml = camEnt ? renderRtcStageBox(camEnt.entity_id, dev.name, draft, panel, s, esc, icon, { isZh, archiveDid }) : "";
  return `<section class="mi-stage ${dev.online ? "lit" : ""}">
    <div class="mi-stage-top">
      <div class="mi-lamp-orb ${dev.online ? "on" : ""}">${icon("camera-outline", 32)}</div>
      <div class="mi-stage-kpi"><div class="big">${esc(bigTxt)}</div><div class="sub">${esc(subParts.filter(Boolean).join(" · "))}</div></div>
    </div>
    ${rtcHtml}
    ${stripHtml}
  </section>`;
}

export function renderHero(dev, prim, st, sensEnts, panel, s, esc, icon, lang, ctlEnts = [], draft = {}, deviceIcon = null) {
  const isZh = isZhLang(lang);
  const eid = prim ? (prim.entity_id || "") : "";
  const disHa = !eid ? "disabled" : "";
  const a = st.attributes || {};
  const stripHtml = buildHeroStrip(dev, sensEnts, panel, esc, icon, isZh, Boolean(prim), prim?.platform);

  if ((!prim || prim.platform !== "camera") && /cateye|doorbell/i.test(dev.model || "")) return renderCateyeHero(dev, sensEnts, [], panel, s, esc, icon, isZh, draft);
  if (!prim) return "";

  if (prim.platform === "light") {
    const on = st.state === "on";
    const modes = Array.isArray(a.supported_color_modes) ? a.supported_color_modes : [];
    const hasBr = a.brightness != null || modes.some((m) => m !== "onoff");
    const br = a.brightness != null ? Math.round((a.brightness / 255) * 100) : (on ? 100 : 0);
    let minK = a.min_color_temp_kelvin, maxK = a.max_color_temp_kelvin;
    if (!minK && a.max_mireds) minK = Math.round(1000000 / a.max_mireds);
    if (!maxK && a.min_mireds) maxK = Math.round(1000000 / a.min_mireds);
    const curK = a.color_temp_kelvin || (a.color_temp ? Math.round(1000000 / a.color_temp) : (minK && maxK ? Math.round((minK + maxK) / 2) : null));
    const hasKt = (modes.includes("color_temp") || curK != null) && minK && maxK && maxK > minK;
    // Color modes indicate RGB support; HA reports rgb_color even in color_temp mode.
    const RGB_MODES = ["rgb", "rgbw", "rgbww", "hs", "xy"];
    const hasRgb = modes.length ? modes.some((m) => RGB_MODES.includes(m)) : RGB_MODES.includes(a.color_mode);
    const rgbNums = Array.isArray(a.rgb_color) && a.rgb_color.length >= 3
      ? a.rgb_color.slice(0, 3).map((n) => Math.round(Math.max(0, Math.min(255, Number(n) || 0))))
      : null;
    const showRgb = hasRgb && RGB_MODES.includes(a.color_mode) && !!rgbNums;
    const effects = Array.isArray(a.effect_list) ? a.effect_list : [];
    const nightFx = effects.find((fx) => /night|moon|夜灯|月光/i.test(fx)) || "";
    const orbCss = showRgb ? `rgb(${rgbNums.join(",")})` : (curK && curK < 3400 ? "hsl(34 95% 60%)" : (curK && curK > 4900 ? "hsl(206 90% 70%)" : "var(--dlg-acc)"));
    const summaryParts = [on ? s.power_on : s.power_off];
    if (on && hasBr) summaryParts.push(`${br}%`);
    if (on && hasKt && curK) summaryParts.push(`${curK}K`);

    const sceneHtml = hasBr ? `<div class="mi-scenes">${LIGHT_SCENES.map(([key, lKey, sBr, sK, ic]) => {
      const ck = hasKt ? Math.max(minK, Math.min(maxK, sK)) : "";
      const useFx = key === "night" && nightFx;
      const isCur = on && (useFx ? a.effect === nightFx : (Math.abs(br - sBr) <= 8 && (!hasKt || Math.abs((curK || sK) - ck) <= 350)));
      return `<button type="button" class="mi-scene ${isCur ? "on" : ""}" ${disHa} data-a="lazy" data-mod="device" data-fn="light_scene" data-eid="${esc(eid)}" data-br="${sBr}" data-k="${ck}" ${useFx ? `data-fx="${esc(nightFx)}"` : ""}>${icon(ic, 19)}<span>${esc(s[lKey])}</span></button>`;
    }).join("")}</div>` : "";

    const brDisp = on ? br : 0;
    const brHtml = hasBr ? ctlBlock({ ic: icon("brightness-6", 16), title: esc(s.brightness), out: `<output>${brDisp}%</output>`, body: rangeSlider({ min: 0, max: 100, value: brDisp, pct: sliderPct(brDisp, 0, 100), unit: "%", mode: "light_br", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc }) }) : "";
    const ktPct = hasKt ? sliderPct(curK || minK, minK, maxK) : 50;
    const ktPresets = hasKt ? `<div class="dev-presets">${[[2700, s.warm], [4000, s.neutral], [5700, s.cool]].map(([k, l]) => { const ck = Math.max(minK, Math.min(maxK, k)); return `<button type="button" class="btn sm" ${disHa} data-a="lazy" data-mod="device" data-fn="light_kt" data-eid="${esc(eid)}" data-k="${ck}">${esc(l)} ${ck}K</button>`; }).join("")}</div>` : "";
    const ktHtml = hasKt ? ctlBlock({ ic: icon("theme-light-dark", 16), title: esc(s.color_temp), out: `<output>${curK || minK}K</output>`, body: `${rangeSlider({ min: minK, max: maxK, step: 50, value: Math.max(minK, Math.min(maxK, curK || minK)), pct: ktPct, unit: "K", mode: "light_kt", cls: "uh-slider kt", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc })}${ktPresets}` }) : "";
    const rgbHtml = renderLightRgbControl({ hasRgb, ctlBlock, esc, s, showRgb, rgbNums, disHa, eid, rgbToHex, rgbColor: a.rgb_color });
    const fxHtml = renderLightEffectsControl({ effects, ctlBlock, esc, s, effect: a.effect, fmtState, isZh, panel, eid, disHa });

    return `<section class="mi-stage ${on ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${on ? "on" : ""}" style="--orb-c:${orbCss}">${icon("lightbulb", 34)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(summaryParts[0])}</div><div class="sub">${esc(summaryParts.slice(1).join(" · ") || cleanEntName(prim, isZh, dev && dev.name))}</div></div>
        <button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="svc" data-domain="light" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}" aria-label="${esc(on ? s.power_off : s.power_on)}">⏻</button>
      </div>
      ${sceneHtml}${brHtml}${ktHtml}${rgbHtml}${fxHtml}${stripHtml}
    </section>`;
  }

  if (prim.platform === "climate") {
    const on = st.state !== "off" && st.state !== "unavailable" && st.state !== "unknown";
    const hvacModes = Array.isArray(a.hvac_modes) ? a.hvac_modes : [];
    const minT = safeNum(a.min_temp, 16), maxT = safeNum(a.max_temp, 30), step = safeNum(a.target_temp_step, 0.5);
    const hasT = a.temperature != null && !isNaN(Number(a.temperature));
    const tv = hasT ? Number(a.temperature) : minT;
    const tvTxt = fmtStep(tv, step);
    const stepDown = fmtFloat(Math.max(minT, tv - step));
    const stepUp = fmtFloat(Math.min(maxT, tv + step));
    const pct = hasT ? sliderPct(tv, minT, maxT) : 0;
    const stLow = String(st.state || "").toLowerCase();
    const climOrb = stLow === "heat" ? "#f97316" : stLow === "dry" ? "#38bdf8" : stLow === "fan_only" ? "#14b8a6" : "var(--dlg-acc)";
    const subParts = [fmtHvacMode(st.state, isZh)];
    if (a.current_temperature != null) subParts.push(`${s.current_temp} ${a.current_temperature}°C`);
    if (a.current_humidity != null) subParts.push(`${isZh ? "湿度" : "RH"} ${a.current_humidity}%`);
    if (on && a.fan_mode) subParts.push(fmtFanMode(a.fan_mode, isZh));
    const hasExtTemp = Boolean(prim.display && prim.display.temp_sensor);
    const extTempBadge = hasExtTemp
      ? `<span class="pill ok" style="font-size:11px;padding:2px 7px;margin-inline-start:6px" title="${esc(prim.display.temp_sensor)}">${icon("thermometer", 12)}${esc(s.ext_temp_badge)}</span>`
      : "";
    const bigTxt = hasT ? `${tvTxt}°C` : (a.current_temperature != null ? `${fmtStep(a.current_temperature, step)}°C` : fmtHvacMode(st.state, isZh));
    const modeGrid = hvacModes.length ? ctlBlock({ ic: icon("air-conditioner", 15), title: esc(s.hvac_mode), out: `<output>${esc(fmtHvacMode(st.state, isZh))}</output>`, body: `<div class="dev-presets mi-seg-grid" role="group" aria-label="${esc(s.hvac_mode)}">${segButtons({ items: hvacModes, cur: st.state, disHa, fn: "clim_mode", eid, attr: "mode", dv: "clim_mode", fmt: (m) => fmtHvacMode(m, isZh), esc })}</div>` }) : "";
    const pillGroups = [
      ["fan_modes", "fan_mode", s.fan_mode, "clim_fan", "fan", fmtFanMode],
      ["preset_modes", "preset_mode", s.preset_mode, "clim_preset", "tune", fmtPresetMode],
      ["swing_modes", "swing_mode", s.swing_mode, "clim_swing", "swap-horizontal", fmtSwingMode],
      ["swing_horizontal_modes", "swing_horizontal_mode", s.hswing_mode, "clim_hswing", "swap-horizontal", fmtSwingMode],
    ].filter(([lk]) => Array.isArray(a[lk]) && a[lk].length)
      .map(([lk, ck, lbl, fn, ic, fmtFn]) => {
        const cur = a[ck];
        return ctlBlock({ ic: icon(ic, 15), title: esc(lbl), out: cur != null ? `<output>${esc(fmtFn(cur, isZh, panel, eid))}</output>` : "", body: `<div class="dev-presets mi-seg-grid" role="group" aria-label="${esc(lbl)}">${segButtons({ items: a[lk], cur, disHa, fn, eid, dv: fn, fmt: (v) => fmtFn(v, isZh, panel, eid), esc })}</div>` });
      }).join("");
    const canHum = (((a.supported_features || 0) & 4) || a.humidity != null || a.target_humidity != null) && (a.min_humidity != null || a.max_humidity != null || a.humidity != null || a.target_humidity != null);
    const mnH = safeNum(a.min_humidity, 30), mxH = safeNum(a.max_humidity, 80), hv = safeNum(a.humidity ?? a.target_humidity, 50);
    const humBlock = canHum ? ctlBlock({ ic: icon("water-percent", 15), title: esc(s.humidity), out: `<output>${hv}%</output>`, body: rangeSlider({ min: mnH, max: mxH, step: 1, value: hv, pct: sliderPct(hv, mnH, mxH), unit: "%", mode: "clim_hum", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc }) }) : "";
    const acChips = ctlEnts.filter((ce) => ce !== prim && !ce.disabled && ce.platform === "switch" && ce.entity_id && /^(eco|heater|dryer|sleep|soft_wind|screen)/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const acChipsHtml = acChips.length ? `<div class="mi-chip-row">${acChips.map((ce) => { const cst = entState(panel, ce), cOn = cst.state === "on"; return `<button type="button" class="btn sm mi-seg-btn ${cOn ? "pri on" : ""}" aria-pressed="${cOn}" data-a="svc" data-domain="switch" data-svc="${cOn ? "turn_off" : "turn_on"}" data-eid="${esc(ce.entity_id)}">${esc(cleanEntName(ce, isZh, dev.name))}</button>`; }).join("")}</div>` : "";
    return `<section class="mi-stage ${on ? "lit" : ""}" style="--orb-c:${climOrb}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${on ? "on" : ""}" style="--orb-c:${climOrb}">${icon("air-conditioner", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(bigTxt)}</div><div class="sub">${esc(subParts.filter(Boolean).join(" · "))}${extTempBadge}</div></div>
        ${hasT ? `<div class="icbs"><button type="button" class="icb" ${disHa} data-a="lazy" data-mod="device" data-fn="clim_step" data-eid="${esc(eid)}" data-val="${stepDown}" aria-label="-">${icon("minus", 16)}</button><button type="button" class="icb" ${disHa} data-a="lazy" data-mod="device" data-fn="clim_step" data-eid="${esc(eid)}" data-val="${stepUp}" aria-label="+">${icon("plus", 16)}</button></div>` : ""}
        <button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="svc" data-domain="climate" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}" aria-label="${esc(on ? s.power_off : s.power_on)}">⏻</button>
      </div>
      ${ctlBlock({ ic: icon("thermometer", 15), title: esc(s.target_temp), out: `<output>${hasT ? `${esc(tvTxt)}°C` : "–"}</output>`, body: rangeSlider({ min: minT, max: maxT, step, value: tv, pct, unit: "°C", mode: "clim_temp", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc }) })}
      ${modeGrid}${pillGroups}${humBlock}${acChipsHtml}${stripHtml}
    </section>`;
  }

  if (prim.platform === "water_heater") {
    const on = st.state !== "off" && st.state !== "unavailable" && st.state !== "unknown" && st.state !== "";
    const opList = Array.isArray(a.operation_list) ? a.operation_list : [];
    const canTemp = a.supported_features == null || Boolean(a.supported_features & 1);
    const canOp = opList.length > 0 && (a.supported_features == null || Boolean(a.supported_features & 2));
    const canOnOff = a.supported_features == null || Boolean(a.supported_features & 8);
    const isStSensor = (se) => se.platform === "sensor" && !se.disabled && se.entity_id && !isFaultEnt(se)
      && (/\bstatus\b|状态/i.test(se.name || "") || se.device_class === "enum");
    const whStEnt = sensEnts.find((se) => isStSensor(se) && se.key === "work_status")
      || sensEnts.find((se) => se.siid != null && se.siid === prim.siid && isStSensor(se))
      || sensEnts.find((se) => isStSensor(se) && !/appoint|预约|resn/i.test(`${se.name || ""} ${se.key || ""}`));
    const ssWh = whStEnt ? entState(panel, whStEnt) : null;
    const rawWhSt = ssWh && hasValState(ssWh.state) ? ssWh.state : (whStEnt && hasValState(whStEnt.cur_val) ? whStEnt.cur_val : "");
    const whStText = rawWhSt !== "" ? fmtWhStatus(rawWhSt, isZh) : "";
    const whStLow = String(rawWhSt || "").trim().toLowerCase();
    const whOrb = !on ? "var(--dlg-acc)"
      : (/heat|加热/.test(whStLow) ? "#f97316" : (/keep|insulation|warm|保温/.test(whStLow) ? "#f59e0b" : "var(--dlg-acc)"));
    const minT = safeNum(a.min_temp, 30), maxT = safeNum(a.max_temp, 75);
    const rawStep = safeNum(a.target_temp_step, 1);
    const step = rawStep > 0 ? rawStep : 1;
    const hasTarget = a.temperature != null && a.temperature !== "" && Number.isFinite(Number(a.temperature));
    const tv = hasTarget ? Number(a.temperature) : minT;
    const tvTxt = fmtStep(tv, step);
    const stepDown = fmtFloat(Math.max(minT, tv - step));
    const stepUp = fmtFloat(Math.min(maxT, tv + step));
    const pct = hasTarget ? sliderPct(tv, minT, maxT) : 0;
    const curT = a.current_temperature != null && !isNaN(Number(a.current_temperature))
      ? fmtState(a.current_temperature, isZh) : null;
    const bigTxt = hasTarget ? `${tvTxt}°C` : (curT != null ? `${curT}°C` : (on ? s.power_on : s.power_off));
    const subParts = [];
    if (curT != null) subParts.push(`${s.water_temp} ${curT}°C`);
    if (whStText && (on || !/^(closed|off|关机)$/i.test(whStLow))) subParts.push(whStText);
    subParts.push(on ? (st.state !== "on" ? fmtWhMode(st.state, isZh) : s.power_on) : s.power_off);
    const altMode = opList.find((m) => m !== "off") || "on";
    const pwrBtn = canOnOff
      ? `<button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="svc" data-domain="water_heater" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}" aria-label="${esc(on ? s.power_off : s.power_on)}">⏻</button>`
      : `<button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="lazy" data-mod="device" data-fn="wh_mode" data-eid="${esc(eid)}" data-mode="${esc(on ? "off" : altMode)}" aria-label="${esc(on ? s.power_off : s.power_on)}">⏻</button>`;
    const whPresets = [40, 45, 50, 55, 60, 65, 75].filter((t) => t >= minT && t <= maxT);
    const whPreHtml = whPresets.length ? `<div class="dev-presets">${whPresets.map((t) => `<button type="button" class="btn sm ${hasTarget && Math.abs(tv - t) < 0.5 ? "pri on" : ""}" ${disHa} data-a="lazy" data-mod="device" data-fn="wh_step" data-eid="${esc(eid)}" data-val="${t}">${t}°C</button>`).join("")}</div>` : "";
    const tempBlock = canTemp ? ctlBlock({ ic: icon("thermometer", 15), title: esc(s.target_temp), out: `<output>${hasTarget ? `${esc(tvTxt)}°C` : esc(fmtState(st.state, isZh) || "–")}</output>`, body: `${rangeSlider({ min: minT, max: maxT, step, value: tv, pct, unit: "°C", mode: "wh_temp", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc })}${whPreHtml}` }) : "";
    const opBlock = canOp ? ctlBlock({ ic: icon("water-boiler", 15), title: esc(s.op_mode), out: `<output>${esc(fmtWhMode(st.state, isZh))}</output>`, body: `<div class="dev-presets mi-seg-grid" role="group" aria-label="${esc(s.op_mode)}">${segButtons({ items: opList, cur: st.state, disHa, fn: "wh_mode", eid, attr: "mode", dv: "wh_mode", fmt: (m) => fmtWhMode(m, isZh), esc })}</div>` }) : "";
    return `<section class="mi-stage ${on ? "lit" : ""}" style="--orb-c:${whOrb}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${on ? "on" : ""}" style="--orb-c:${whOrb}">${icon("water-boiler", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(bigTxt)}</div><div class="sub">${esc(subParts.filter(Boolean).join(" · "))}</div></div>
        ${canTemp ? `<div class="icbs"><button type="button" class="icb" ${disHa} data-a="lazy" data-mod="device" data-fn="wh_step" data-eid="${esc(eid)}" data-val="${stepDown}" aria-label="-">${icon("minus", 16)}</button><button type="button" class="icb" ${disHa} data-a="lazy" data-mod="device" data-fn="wh_step" data-eid="${esc(eid)}" data-val="${stepUp}" aria-label="+">${icon("plus", 16)}</button></div>` : ""}
        ${pwrBtn}
      </div>
      ${tempBlock}${opBlock}${stripHtml}
    </section>`;
  }

  if (prim.platform === "cover") {
    const sf = a.supported_features;
    const canOpen = sf == null || Boolean(sf & 1);
    const canClose = sf == null || Boolean(sf & 2);
    const canPos = (sf == null && a.current_position != null) || Boolean(sf != null && (sf & 4));
    const canStop = sf == null || Boolean(sf & 8);
    const hasRealPos = a.current_position != null && Number.isFinite(Number(a.current_position));
    const isAssumed = Boolean(a.assumed_state);
    const isUnconfirmed = !hasValState(st.state);
    const pos = hasRealPos ? Number(a.current_position) : (st.state === "open" ? 100 : (st.state === "closed" ? 0 : 50));
    const panelW = Math.max(4, Math.min(50, (100 - pos) / 2));
    const stateBadgeText = isUnconfirmed
      ? (isZh ? "未确认 · 无实测回报" : "Unconfirmed · No feedback")
      : (isAssumed && !hasRealPos ? (isZh ? "估算 · 无实测回报" : "Assumed · No feedback") : "");
    const curtainLabel = hasRealPos
      ? `${pos}%`
      : (isUnconfirmed ? (isZh ? "未确认" : "Unconfirmed") : (isAssumed ? (isZh ? "估算" : "Assumed") : `${pos}%`));
    return `<section class="mi-stage${isAssumed || isUnconfirmed ? "" : " lit"}">
      <div class="mi-curtain-box"><div class="mi-curt-l" style="width:${panelW}%"></div><div class="mi-curt-r" style="width:${panelW}%"></div><div class="mi-curt-val">${esc(curtainLabel)}</div></div>
      ${stateBadgeText ? `<div style="text-align:center"><span class="pill">${esc(stateBadgeText)}</span></div>` : ""}
      <div class="dev-presets" style="justify-content:center">
        ${canOpen ? `<button type="button" class="btn sm pri" ${disHa} data-a="svc" data-domain="cover" data-svc="open_cover" data-eid="${esc(eid)}">${icon("arrow-up", 15)}${esc(s.open)}</button>` : ""}
        ${canStop ? `<button type="button" class="btn sm" ${disHa} data-a="svc" data-domain="cover" data-svc="stop_cover" data-eid="${esc(eid)}">${icon("stop", 15)}${esc(s.stop)}</button>` : ""}
        ${canClose ? `<button type="button" class="btn sm" ${disHa} data-a="svc" data-domain="cover" data-svc="close_cover" data-eid="${esc(eid)}">${icon("arrow-down", 15)}${esc(s.close_cover)}</button>` : ""}
      </div>
      ${canPos ? ctlBlock({ title: esc(s.position), out: `<output>${pos}%</output>`, body: `${rangeSlider({ min: 0, max: 100, value: pos, pct: sliderPct(pos, 0, 100), unit: "%", mode: "cover_pos", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc })}<div class="dev-presets">${[0, 25, 50, 100].map((p) => `<button type="button" class="btn sm" ${disHa} data-a="lazy" data-mod="device" data-fn="cover_pos_preset" data-eid="${esc(eid)}" data-pos="${p}">${p}%</button>`).join("")}</div>` }) : ""}
      ${a.current_tilt_position != null ? (() => { const tp = sliderPct(Number(a.current_tilt_position) || 0, 0, 100); return ctlBlock({ title: esc(s.tilt), out: `<output>${Math.round(tp)}%</output>`, body: rangeSlider({ min: 0, max: 100, value: Math.round(tp), pct: tp, unit: "%", mode: "cover_tilt", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc }) }); })() : ""}
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "fan" || prim.platform === "humidifier") {
    const on = st.state === "on";
    const isFan = prim.platform === "fan";
    const sf = a.supported_features || 0;
    const isPur = isFan && /purifier|净化器/i.test(`${dev.model || ""} ${dev.name || ""}`);
    const isDeh = !isFan && (a.device_class === "dehumidifier" || /derh|dehumidif|除湿/i.test(`${dev.model || ""} ${dev.name || ""}`));
    const hasSpeed = !isFan || a.percentage != null || Boolean(sf & 1);
    const val = isFan ? (a.percentage != null ? safeNum(a.percentage, on ? 50 : 0) : (on ? 50 : 0)) : safeNum(a.humidity, 55);
    const mn = isFan ? 0 : safeNum(a.min_humidity, 30), mx = isFan ? 100 : safeNum(a.max_humidity, 80);
    const step = isFan ? (safeNum(a.percentage_step, 1) || 1) : 1;
    const pct = sliderPct(val, mn, mx);
    const valTxt = fmtStep(val, step);
    const modeList = isFan ? a.preset_modes : a.available_modes;
    const curMode = isFan ? a.preset_mode : a.mode;
    const fmtMode = isFan ? fmtFanMode : fmtPresetMode;
    const pmEnt = isPur ? sensEnts.find((se) => !se.disabled && (se.device_class === "pm25" || /pm2\.?5/i.test(`${se.key || ""} ${se.name || ""}`))) : null;
    const pmVal = pmEnt ? entState(panel, pmEnt).state : null;
    const pmN = pmVal != null && hasValState(pmVal) ? Number(pmVal) : NaN;
    const aqiPill = !isNaN(pmN) ? `<span class="pill ${pmN <= 35 ? "ok" : pmN <= 75 ? "warn" : "err"}">PM2.5 ${esc(fmtState(pmVal, isZh))} µg/m³</span>` : "";
    const subParts = [on ? s.power_on : s.power_off];
    if (!isFan && a.current_humidity != null) subParts.push(`${isZh ? "当前湿度" : "RH"} ${a.current_humidity}%`);
    if (isDeh) subParts.push(s.dehumidifier);
    if (curMode) subParts.push(fmtMode(curMode, isZh));
    const humPresets = !isFan ? `<div class="dev-presets">${[40, 50, 60, 70].filter((h) => h >= mn && h <= mx).map((h) => `<button type="button" class="btn sm ${Math.abs(val - h) < 2 ? "pri on" : ""}" ${disHa} data-a="lazy" data-mod="device" data-fn="hum_preset" data-eid="${esc(eid)}" data-val="${h}">${h}%</button>`).join("")}</div>` : "";
    const speedBlock = hasSpeed ? ctlBlock({ title: esc(isFan ? s.fan_speed : s.humidity), out: `<output>${esc(valTxt)}%</output>`, body: `${rangeSlider({ min: mn, max: mx, step, value: val, pct, unit: "%", mode: isFan ? "fan_pct" : "hum_pct", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc })}${humPresets}` }) : "";
    const dirBlock = isFan && (a.direction != null || Boolean(sf & 4)) ? ctlBlock({ ic: icon("swap-horizontal", 15), title: esc(s.direction), out: `<output>${esc(a.direction === "reverse" ? s.dir_reverse : s.dir_forward)}</output>`, body: `<div class="dev-presets mi-seg-grid">${segButtons({ items: ["forward", "reverse"], cur: a.direction, disHa, fn: "fan_dir", eid, attr: "dir", fmt: (d) => (d === "reverse" ? s.dir_reverse : s.dir_forward), esc })}</div>` }) : "";
    const modePills = Array.isArray(modeList) && modeList.length ? ctlBlock({ ic: icon("tune", 15), title: esc(isFan ? s.preset_mode : s.op_mode), out: curMode ? `<output>${esc(fmtMode(curMode, isZh, panel, eid))}</output>` : "", body: `<div class="dev-presets mi-seg-grid" role="group">${segButtons({ items: modeList, cur: curMode, disHa, fn: isFan ? "fan_preset" : "hum_mode", eid, fmt: (v) => fmtMode(v, isZh, panel, eid), esc })}</div>` }) : "";
    return `<section class="mi-stage ${on ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${on ? "on" : ""}">${icon(isFan ? "fan" : "air-humidifier", 34)}</div>
        <div class="mi-stage-kpi"><div class="big">${hasSpeed ? `${esc(valTxt)}%` : esc(on ? s.power_on : s.power_off)}</div><div class="sub">${esc(subParts.join(" · "))}${aqiPill}</div></div>
        <button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="svc" data-domain="${prim.platform}" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}">⏻</button>
      </div>
      ${speedBlock}
      ${isFan && a.oscillating != null ? `<div class="ios-row-top"><b>${esc(s.oscillate)}</b><span style="flex:1"></span><button type="button" class="tog ${a.oscillating ? "on" : ""}" ${disHa} aria-pressed="${!!a.oscillating}" data-a="lazy" data-mod="device" data-fn="fan_osc" data-eid="${esc(eid)}" data-cur="${a.oscillating ? "1" : "0"}"></button></div>` : ""}
      ${dirBlock}${modePills}${stripHtml}
    </section>`;
  }

  if (prim.platform === "vacuum") {
    const sf = a.supported_features;
    const cmds = [
      ["start", "play", s.start, sf == null || Boolean((sf & 8192) || (sf & 1))],
      ["pause", "pause", s.pause, sf == null || Boolean(sf & 4)],
      ["stop", "stop", s.stop, sf == null || Boolean(sf & 8)],
      ["locate", "radar", s.locate, sf == null || Boolean(sf & 512)],
      ["return_to_base", "home-import-outline", s.dock, sf == null || Boolean(sf & 16)],
    ].filter(([, , , ok]) => ok);
    const speedPills = Array.isArray(a.fan_speed_list) && a.fan_speed_list.length ? ctlBlock({ ic: icon("fan", 15), title: esc(s.fan_speed), out: a.fan_speed ? `<output>${esc(fmtFanMode(a.fan_speed, isZh, panel, eid))}</output>` : "", body: `<div class="dev-presets mi-seg-grid" role="group">${segButtons({ items: a.fan_speed_list, cur: a.fan_speed, disHa, fn: "vac_speed", eid, fmt: (v) => fmtFanMode(v, isZh, panel, eid), esc })}</div>` }) : "";
    return `<section class="mi-stage lit">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb on">${icon("robot-vacuum", 34)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(fmtState(st.state, isZh))}</div><div class="sub">${a.battery_level != null ? `${icon("battery-60", 14)} ${esc(a.battery_level)}%` : ""}</div></div>
      </div>
      ${cmds.length ? `<div class="dev-presets">${cmds.map(([svc, ic, lbl]) => `<button type="button" class="btn sm" ${disHa} data-a="svc" data-domain="vacuum" data-svc="${svc}" data-eid="${esc(eid)}">${icon(ic, 15)}${esc(lbl)}</button>`).join("")}</div>` : ""}
      ${speedPills}${stripHtml}
    </section>`;
  }

  if (prim.platform === "lock") {
    const locked = st.state === "locked";
    const readOnly = Boolean(dev.read_only || prim.read_only);
    const doorEnt = sensEnts.find((se) => !se.disabled && se.platform === "binary_sensor" && /door|contact|门/i.test(`${se.device_class || ""} ${se.key || ""} ${se.name || ""}`));
    const evEnt = sensEnts.find((se) => !se.disabled && (se.platform === "event" || /unlock|lock|开锁|门锁/i.test(`${se.key || ""} ${se.name || ""}`)) && isIsoTimestamp(entState(panel, se).state));
    const doorVal = doorEnt ? entState(panel, doorEnt).state : null;
    const doorTxt = doorVal && hasValState(doorVal) ? `${s.door_contact}: ${fmtState(doorVal, isZh)}` : "";
    const evSt = evEnt ? entState(panel, evEnt) : null;
    const evTxt = evSt && hasValState(evSt.state) ? `${s.recent_unlock}: ${[fmtEventType(evSt.attributes?.event_type || "", isZh), fmtEventTime(evSt.state, isZh)].filter(Boolean).join(" · ")}` : "";
    const lockSub = [cleanEntName(prim, isZh, dev && dev.name), doorTxt, evTxt].filter(Boolean).join(" · ");
    const arcCam = _resolveArchiveCam(dev, panel);
    const lockCamHtml = dev.lock_camera_eid
      ? `<div class="uh-ctl-block"><div class="uh-ctl-hd">${icon("camera-outline", 15)}<span>${esc(s.lock_cam_title)}</span><span class="sp"></span><code>${esc(dev.lock_camera_eid)}</code></div>${renderRtcStageBox(dev.lock_camera_eid, dev.name, draft, panel, s, esc, icon, { isZh, archiveDid: arcCam.did })}</div>`
      : "";
    return `<section class="mi-stage lit">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${locked ? "on" : ""}">${icon(locked ? "lock" : "lock-open-variant", 34)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(locked ? s.locked : s.unlocked)}</div><div class="sub">${esc(lockSub)}</div></div>
        ${readOnly ? `<span class="pill">${esc(s.read_only)}</span>` : `<button type="button" class="btn ${locked ? "" : "pri"} sm" ${disHa} data-a="svc" data-domain="lock" data-svc="${locked ? "unlock" : "lock"}" data-eid="${esc(eid)}" ${locked ? 'data-confirm="confirm_unlock"' : ""}>${esc(locked ? s.unlock : s.lock)}</button>`}
      </div>
      ${lockCamHtml}
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "media_player") {
    const playing = st.state === "playing";
    const sf = a.supported_features;
    const vol = a.volume_level !== "" && a.volume_level != null && Number.isFinite(Number(a.volume_level))
      ? Math.round(Number(a.volume_level) * 100)
      : null;
    const canPrev = sf == null || Boolean(sf & 16);
    const canNext = sf == null || Boolean(sf & 32);
    const canMute = sf == null || Boolean(sf & 8);
    const canPwr = sf != null && Boolean((sf & 128) || (sf & 256));
    const isOn = hasValState(st.state) && st.state !== "off" && st.state !== "standby";
    return `<section class="mi-stage ${playing ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${playing ? "on" : ""}">${icon("speaker", 34)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(fmtState(st.state, isZh))}</div><div class="sub">${esc(a.media_title || cleanEntName(prim, isZh, dev && dev.name))}</div></div>
        ${canPwr ? `<button type="button" class="mi-pwr ${isOn ? "on" : ""}" ${disHa} aria-pressed="${isOn}" data-a="svc" data-domain="media_player" data-svc="${isOn ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}" aria-label="${esc(s.mp_power)}">⏻</button>` : ""}
      </div>
      <div class="dev-presets" style="justify-content:center">
        ${canPrev ? `<button type="button" class="btn sm" ${disHa} data-a="svc" data-domain="media_player" data-svc="media_previous_track" data-eid="${esc(eid)}" aria-label="${esc(s.mp_prev)}"><span class="mi-rtl-flip" style="display:inline-flex;transform:scaleX(-1)">${icon("chevron-right", 16)}</span>${esc(s.mp_prev)}</button>` : ""}
        <button type="button" class="btn pri sm" ${disHa} data-a="svc" data-domain="media_player" data-svc="media_play_pause" data-eid="${esc(eid)}">${icon(playing ? "pause" : "play", 15)}${esc(s.play_pause)}</button>
        ${canNext ? `<button type="button" class="btn sm" ${disHa} data-a="svc" data-domain="media_player" data-svc="media_next_track" data-eid="${esc(eid)}" aria-label="${esc(s.mp_next)}">${esc(s.mp_next)}${icon("chevron-right", 16, "mi-rtl-flip")}</button>` : ""}
        ${canMute ? `<button type="button" class="btn sm ${a.is_volume_muted ? "pri on" : ""}" ${disHa} aria-pressed="${!!a.is_volume_muted}" data-a="lazy" data-mod="device" data-fn="mp_mute" data-eid="${esc(eid)}" data-cur="${a.is_volume_muted ? "1" : "0"}">${esc(s.mp_mute)}</button>` : ""}
      </div>
      ${vol != null ? ctlBlock({ title: esc(s.volume), out: `<output>${vol}%</output>`, body: rangeSlider({ min: 0, max: 100, value: vol, pct: sliderPct(vol, 0, 100), unit: "%", mode: "mp_vol", dis: disHa, attrs: `data-eid="${esc(eid)}"`, escFn: esc }) }) : ""}
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "camera") {
    const sf = a.supported_features || 0;
    const isOn = hasValState(st.state) && st.state !== "off" && st.state !== "standby";
    const sleepEnt = ctlEnts.find((ce) => !ce.disabled && ce.platform === "switch" && /sleep|privacy|休眠|隐私/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const motionEnt = ctlEnts.find((ce) => !ce.disabled && ce.platform === "switch" && /motion|detect|移动|侦测/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const irEnt = ctlEnts.find((ce) => (!ce.disabled || (ce.key === "ir_led" && ce.video_sid)) && ce.platform === "switch" && /ir_led|night_vision|红外|补光|夜视/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const snapBtn = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /snap|photo|capture|抓拍/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const ptzUp = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /up|tilt_up|上/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const ptzDn = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /down|tilt_down|下/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const ptzL = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /left|pan_left|左/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const ptzR = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /right|pan_right|右/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const ptzHome = ctlEnts.find((ce) => !ce.disabled && ce.platform === "button" && /reset|home|calibrate|复位|归位/i.test(`${ce.key || ""} ${ce.name || ""}`));
    const hasPtz = Boolean(ptzUp || ptzDn || ptzL || ptzR);
    const ptzBtn = (ent, ic, extraStyle = "") => ent?.entity_id
      ? `<button type="button" class="icb" data-a="svc" data-domain="button" data-svc="press" data-eid="${esc(ent.entity_id)}" title="${esc(cleanEntName(ent, isZh, dev.name))}" aria-label="${esc(cleanEntName(ent, isZh, dev.name))}"${extraStyle ? ` style="${extraStyle}"` : ""}>${icon(ic, 16)}</button>`
      : "<span></span>";
    const arcCam = _resolveArchiveCam(dev, panel);
    const rtcBox = eid ? renderRtcStageBox(eid, dev.name, draft, panel, s, esc, icon, { isZh, archiveDid: arcCam.did }) : "";
    return `<section class="mi-stage ${isOn ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${isOn ? "on" : ""}">${icon("camera-outline", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(fmtState(st.state, isZh))}</div><div class="sub">${esc(cleanEntName(prim, isZh, dev && dev.name))}</div></div>
        ${(sf & 1) ? `<button type="button" class="mi-pwr ${isOn ? "on" : ""}" ${disHa} aria-pressed="${isOn}" data-a="svc" data-domain="camera" data-svc="${isOn ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}">⏻</button>` : ""}
      </div>
      ${rtcBox}
      <div class="dev-presets">
        ${snapBtn?.entity_id ? `<button type="button" class="btn sm" data-a="svc" data-domain="button" data-svc="press" data-eid="${esc(snapBtn.entity_id)}">${icon("camera-outline", 15)}${esc(s.cam_snap)}</button>` : ""}
        ${sleepEnt?.entity_id ? (() => { const on2 = entState(panel, sleepEnt).state === "on"; return `<button type="button" class="btn sm ${on2 ? "pri on" : ""}" data-a="svc" data-domain="switch" data-svc="${on2 ? "turn_off" : "turn_on"}" data-eid="${esc(sleepEnt.entity_id)}">${esc(s.cam_sleep)}</button>`; })() : ""}
        ${motionEnt?.entity_id ? (() => { const on2 = entState(panel, motionEnt).state === "on"; return `<button type="button" class="btn sm ${on2 ? "pri on" : ""}" data-a="svc" data-domain="switch" data-svc="${on2 ? "turn_off" : "turn_on"}" data-eid="${esc(motionEnt.entity_id)}">${icon("motion-sensor", 14)}${esc(s.cam_motion)}</button>`; })() : ""}
        ${irEnt ? (() => {
          const irSt = entState(panel, irEnt);
          const directG2h = !!(irEnt.video_sid && (irEnt.disabled || !irEnt.entity_id || irSt.state === "unavailable"));
          const on2 = directG2h ? (irEnt.cur_val === true || irEnt.cur_val === "on" || irSt.state === "on") : irSt.state === "on";
          if (directG2h) {
            return `<button type="button" class="btn sm ${on2 ? "pri on" : ""}" aria-pressed="${on2}" data-a="lazy" data-mod="device" data-fn="g2h_ir_toggle" data-sid="${esc(irEnt.video_sid)}" data-did="${esc(dev.did)}" data-cur="${on2 ? "1" : "0"}">${icon("brightness-6", 14)}${esc(s.cam_ir)}</button>`;
          }
          return irEnt.entity_id ? `<button type="button" class="btn sm ${on2 ? "pri on" : ""}" aria-pressed="${on2}" data-a="svc" data-domain="switch" data-svc="${on2 ? "turn_off" : "turn_on"}" data-eid="${esc(irEnt.entity_id)}">${icon("brightness-6", 14)}${esc(s.cam_ir)}</button>` : "";
        })() : ""}
      </div>
      ${hasPtz ? `<div class="uh-ctl-block"><div class="uh-ctl-hd"><span>${esc(s.cam_ptz)}</span></div><div class="mi-ptz"><span></span>${ptzBtn(ptzUp, "arrow-up")}<span></span>${ptzBtn(ptzL, "chevron-right", "transform:scaleX(-1)")}${ptzBtn(ptzHome, "radiobox-marked")}${ptzBtn(ptzR, "chevron-right")}<span></span>${ptzBtn(ptzDn, "arrow-down")}<span></span></div></div>` : ""}
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "alarm_control_panel") {
    const sf = a.supported_features;
    const raw = String(st.state || "");
    const trig = raw === "triggered", disarmed = raw === "disarmed";
    const orb = trig ? "#ef4444" : (!disarmed ? "var(--dlg-acc)" : "var(--uh-sec)");
    const stTxt = trig ? s.alarm_triggered : (disarmed ? s.alarm_disarmed : (raw.startsWith("armed_") ? s.alarm_armed : fmtState(raw, isZh)));
    const acts = [
      ["alarm_disarm", "lock-open-variant", s.alarm_disarm, true],
      ["alarm_arm_home", "home-import-outline", s.alarm_home, sf == null || Boolean(sf & 1)],
      ["alarm_arm_away", "shield-alert-outline", s.alarm_away, sf == null || Boolean(sf & 2)],
      ["alarm_arm_night", "shield-key-outline", s.alarm_night, sf == null || Boolean(sf & 4)],
    ].filter(([, , , ok]) => ok);
    return `<section class="mi-stage ${!disarmed ? "lit" : ""}" style="--orb-c:${orb}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${!disarmed ? "on" : ""}" style="--orb-c:${orb}">${icon(disarmed ? "lock-open-variant" : "shield-alert-outline", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(stTxt)}</div><div class="sub">${esc(cleanEntName(prim, isZh, dev && dev.name))}</div></div>
      </div>
      ${a.code_format ? `<label class="field"><span>${esc(s.alarm_code)}</span><input type="password" inputmode="numeric" data-bind="lazy.device.alarm_code" value="${esc(draft.alarm_code || "")}" placeholder="••••"></label>` : ""}
      <div class="dev-presets mi-seg-grid">${acts.map(([svc, ic, lbl]) => { const cur = (svc === "alarm_disarm" && disarmed) || (svc === "alarm_arm_home" && raw === "armed_home") || (svc === "alarm_arm_away" && raw === "armed_away") || (svc === "alarm_arm_night" && raw === "armed_night"); return `<button type="button" class="btn sm mi-seg-btn ${cur ? "pri on" : ""}" ${disHa} data-a="lazy" data-mod="device" data-fn="alarm_set" data-svc="${svc}" data-eid="${esc(eid)}">${icon(ic, 14)}${esc(lbl)}</button>`; }).join("")}</div>
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "switch" || prim.platform === "input_boolean") {
    const on = st.state === "on";
    const dom = entDomain(prim);
    return `<section class="mi-stage ${on ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${on ? "on" : ""}">${icon(deviceIcon ? deviceIcon(dev, on) : "power-socket-eu", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(on ? s.power_on : s.power_off)}</div><div class="sub">${esc(cleanEntName(prim, isZh, dev && dev.name))}</div></div>
        <button type="button" class="mi-pwr ${on ? "on" : ""}" ${disHa} aria-pressed="${on}" data-a="svc" data-domain="${esc(dom)}" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${esc(eid)}">⏻</button>
      </div>
      ${stripHtml}
    </section>`;
  }

  if (prim.platform === "valve") {
    const isOpen = st.state === "open" || st.state === "opening";
    const dom = entDomain(prim);
    return `<section class="mi-stage ${isOpen ? "lit" : ""}">
      <div class="mi-stage-top">
        <div class="mi-lamp-orb ${isOpen ? "on" : ""}">${icon(deviceIcon ? deviceIcon(dev, isOpen) : "toggle-switch", 32)}</div>
        <div class="mi-stage-kpi"><div class="big">${esc(fmtState(st.state, isZh))}</div><div class="sub">${esc(cleanEntName(prim, isZh, dev && dev.name))}</div></div>
        <button type="button" class="mi-pwr ${isOpen ? "on" : ""}" ${disHa} aria-pressed="${isOpen}" data-a="svc" data-domain="${esc(dom)}" data-svc="${isOpen ? "close_valve" : "open_valve"}" data-eid="${esc(eid)}">⏻</button>
      </div>
      ${stripHtml}
    </section>`;
  }

  return "";
}
