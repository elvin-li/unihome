// Device activity logbook, clip archive cards, and control status metadata.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";
import { formatMemberLabel as _formatMemberLabel, resolveLightGroupMember } from "./device-drawer.js";
import { ACTIVE_ST, CONN_ZH, COUNTDOWN_RE, ENT_ZH, EVENT_TYPE_ZH, FAN_ZH, HVAC_ZH, L, LIGHT_SCENES, PRESET_ZH, RAW_ENT_DOMAIN_ZH, RGB_SWATCHES, STATE_ZH, SWING_ZH, YEELIGHT_SCENE_ZH, _AQ_KIND_RE, _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, _isTempF, _toCelsius, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, loc, renderFaultPill, stripDevPrefix } from "./device-view-i18n.js";
import { ctlBlock, db, entDomain, entHint, entIcon, entState, fmtEventParts, haInfoBtn, hexToRgb, initDialog, iosGroup, miotTag, onPreviewInput, parseJsonOrPrim, pwrBtn, renderControlRow, rgbToHex, sb, segButtons, srow, togSvc } from "./device-view-controls.js";

export const _STATELESS_CTL_PLATFORMS = new Set(["button", "scene", "remote", "notify"]);
const _LOG_SKIP_DCS = new Set([
  "temperature", "humidity", "power", "energy", "voltage", "current",
  "illuminance", "battery", "signal_strength", "pm25", "pm10",
  "carbon_dioxide", "volatile_organic_compounds", "atmospheric_pressure",
  "data_rate", "data_size", "duration",
]);
export const _LOG_CACHE = new Map();
export const _LOG_INFLIGHT = new Map();
const _LOG_MAX = 32;
const _LOG_TTL_MS = 30_000;

function _logCacheSet(key, val) {
  if (_LOG_CACHE.has(key)) _LOG_CACHE.delete(key);
  else if (_LOG_CACHE.size >= _LOG_MAX) _LOG_CACHE.delete(_LOG_CACHE.keys().next().value);
  _LOG_CACHE.set(key, val);
}

export function _clearDevLogCache(did) {
  if (!did) return;
  const pfx = `${did}:`;
  for (const k of [..._LOG_CACHE.keys()]) if (k.startsWith(pfx)) _LOG_CACHE.delete(k);
}

export const _CLIP_CACHE = new Map();
export const _CLIP_INFLIGHT = new Map();
const _CLIP_TTL_MS = 30_000;

export function _clipCacheKey(did) {
  return `${did}@v${getClipCacheVersion()}`;
}

export function _setDevClipsCache(did, clips, device) {
  const key = _clipCacheKey(did);
  if (_CLIP_CACHE.has(key)) _CLIP_CACHE.delete(key);
  else if (_CLIP_CACHE.size >= _LOG_MAX) _CLIP_CACHE.delete(_CLIP_CACHE.keys().next().value);
  _CLIP_CACHE.set(key, { at: Date.now(), clips: Array.isArray(clips) ? clips : [], device: device || null });
}

export function _resolveArchiveCam(dev, panel) {
  if (!dev) return { did: "", eid: "" };
  const ecoArc = panel?._s?.eco?.video?.archive;
  const hasEligible = Boolean(ecoArc && Array.isArray(ecoArc.eligible_devices));
  const eligible = hasEligible ? ecoArc.eligible_devices : [];
  const lockEid = String(dev.lock_camera_eid || "").trim();
  const camEnt = (dev.entities || []).find((e) => !e.disabled && e.platform === "camera" && e.entity_id) || null;
  const isDisallowed = (dObj) => {
    if (!dObj) return true;
    const dId = String(dObj.did || "").trim();
    const proto = String(dObj.protocol || "").toLowerCase();
    const mdl = String(dObj.model || "").toLowerCase();
    if (!dId || dObj.ha_entity_card || dObj.bridged_ha) return true;
    if (["ha_entity", "esphome", "haier", "haier_lan", "homeconnect", "zhonghong", "sgcc", "zigbee", "matter", "hap", "homekit"].includes(proto)) return true;
    if (/^(lumi\.|aqara|tp-link|tplink|tl-|tapo|ezviz|hikvision|dahua|reolink|imou)/i.test(mdl)) return true;
    if (/^(blt\.|ir\.|group\.|ha:|esphome:)/i.test(dId)) return true;
    return false;
  };
  if (lockEid) {
    const hit = eligible.find((x) => x.entity_id === lockEid);
    if (hit?.did) return { did: hit.did, eid: lockEid };
    if (hasEligible) return { did: "", eid: "" };
    const matchedDev = (panel?._s?.devices || []).find((d2) => d2 && d2.did !== dev.did && (d2.entities || []).some((e) => e.entity_id === lockEid));
    if (matchedDev && !isDisallowed(matchedDev)) {
      return { did: matchedDev.did, eid: lockEid };
    }
    return { did: "", eid: "" };
  }
  const devDid = String(dev.did || "").trim();
  if (!devDid) return { did: "", eid: "" };
  const hitByDid = eligible.find((x) => x.did === devDid || (camEnt && x.entity_id === camEnt.entity_id));
  if (hitByDid?.did) return { did: hitByDid.did, eid: camEnt?.entity_id || hitByDid.entity_id || "" };
  if (hasEligible) return { did: "", eid: "" };
  const camAttrs = camEnt ? (panel?._hass?.states?.[camEnt.entity_id]?.attributes || null) : null;
  if (camAttrs && (camAttrs.video_mode === "xiaomi_p2p_webrtc" || camAttrs.last_clip_media_source_id)) {
    return { did: devDid, eid: camEnt.entity_id };
  }
  if (isDisallowed(dev)) return { did: "", eid: "" };
  const looksCam = Boolean(camEnt || /cateye|doorbell|camera/i.test(`${dev.category || ""} ${dev.model || ""}`));
  if (looksCam && !dev.lock_camera_eid) {
    return { did: devDid, eid: camEnt?.entity_id || "" };
  }
  return { did: "", eid: "" };
}

export function _ensureDevClips(panel, did, openDid) {
  if (!panel || typeof panel._ws !== "function" || !did) return { status: "empty", clips: [], device: null };
  const key = _clipCacheKey(did);
  const cached = _CLIP_CACHE.get(key);
  const cacheFresh = Boolean(cached && areClipUrlsFresh(cached.clips));
  if (cached && cacheFresh && (Date.now() - cached.at) < _CLIP_TTL_MS) {
    return { status: "ready", clips: cached.clips, device: cached.device };
  }
  if (_CLIP_INFLIGHT.has(key)) {
    return { status: cacheFresh ? "ready" : "loading", clips: cacheFresh ? cached.clips : [], device: cached ? cached.device : null };
  }
  const p = (async () => {
    const res = await panel._ws("unihome/ecosystem_action", {
      protocol: "video",
      action: "archive_list",
      config: { filter_did: did, limit: 24 },
    });
    _setDevClipsCache(did, res?.clips || [], res?.device || null);
  })().catch(() => {
    _setDevClipsCache(did, [], null);
  }).finally(() => {
    _CLIP_INFLIGHT.delete(key);
    if (panel?._s?.devDid === openDid) {
      if (typeof panel._renderDlg === "function") panel._renderDlg();
      else if (typeof panel._render === "function") panel._render(1);
    }
  });
  _CLIP_INFLIGHT.set(key, p);
  return { status: "loading", clips: cacheFresh ? cached.clips : [], device: cached ? cached.device : null };
}

export function _renderDeviceClipsCard(dev, arcCam, panel, draft, s, esc, icon, isZh) {
  if (!arcCam || !arcCam.did) return "";
  const did = arcCam.did;
  const st = _ensureDevClips(panel, did, dev.did);
  const devInfo = st.device;
  if (devInfo && devInfo.eligible === false && (!st.clips || !st.clips.length)) return "";
  const clips = Array.isArray(st.clips) ? st.clips : [];
  const isDevEnabled = !!(devInfo ? (devInfo.enabled && devInfo.selected) : false);
  const busy = panel._busy;
  const syncBusy = !!(busy && (busy.has(`clip:${did}:sync`) || busy.has(`clip:${did}:del`)));
  const showAll = !!draft.clip_all;
  const visible = showAll ? clips : clips.slice(0, 6);
  const playUrl = draft.dev_clip_did === did && isClipUrlFresh(draft.dev_clip_playing) ? safeClipUrl(draft.dev_clip_playing) : "";
  const playPoster = draft.dev_clip_did === did && isClipUrlFresh(draft.dev_clip_poster) ? safeClipUrl(draft.dev_clip_poster) : "";
  const delConfirm = String(draft.dev_clip_del_confirm || "");

  const hdr = `<div class="ios-row"><div class="ios-row-top" style="flex-wrap:wrap;gap:8px">
    <div style="display:flex;align-items:center;gap:8px;min-inline-size:0">
      <span class="pill ${isDevEnabled ? "ok" : ""}">${esc(isDevEnabled ? (isZh ? "已开启归档" : "Archiving") : (isZh ? "未开启归档" : "Off"))}</span>
      <span class="muted" style="font-size:12px">${esc(isZh ? `${devInfo ? Number(devInfo.clip_count || clips.length) : clips.length} 条${devInfo && devInfo.total_bytes ? ` · ${fmtClipBytes(devInfo.total_bytes)}` : ""}` : `${devInfo ? Number(devInfo.clip_count || clips.length) : clips.length} clip(s)`)}</span>
    </div>
    <span class="f1"></span>
    ${(!devInfo || devInfo.eligible !== false) ? `<label class="tog-row" style="margin:0"><input type="checkbox" role="switch" class="sw" data-ch="dev_ctl" data-mode="dev_arc_toggle" data-did="${esc(did)}"${isDevEnabled ? " checked" : ""}><span>${esc(isZh ? "自动保存" : "Auto-Save")}</span></label>` : ""}
    <div class="acts">
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="device" data-fn="dev_clip_sync" data-did="${esc(did)}" ${syncBusy ? "disabled" : ""}>${icon("refresh", 14, syncBusy ? "spin" : "")}${esc(isZh ? "立即拉取" : "Sync")}</button>
      <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="dev_clip_refresh" data-did="${esc(did)}" ${st.status === "loading" ? "disabled" : ""}>${icon("refresh", 14, st.status === "loading" ? "spin" : "")}${esc(isZh ? "刷新" : "Refresh")}</button>
      <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="go_cam_archive" data-did="${esc(did)}">${icon("tune", 14)}${esc(isZh ? "全部录像" : "Archive")}</button>
    </div>
  </div></div>`;

  const player = playUrl
    ? `<div class="dev-clip-player">
        <div class="kv mb8" style="display:flex;align-items:center;justify-content:space-between;gap:8px">
          <span>${icon("play", 15)} <b>${esc(draft.dev_clip_title || (isZh ? "本地录像回放" : "Clip Playback"))}</b></span>
          <span class="acts">
            <a class="btn sm" href="${esc(playUrl)}" download>${icon("arrow-down", 14)}${esc(isZh ? "下载" : "Save")}</a>
            <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="dev_clip_stop">${icon("close", 14)}${esc(isZh ? "关闭" : "Close")}</button>
          </span>
        </div>
        <video controls playsinline preload="metadata"${playPoster ? ` poster="${esc(playPoster)}"` : ""} src="${esc(playUrl)}"></video>
      </div>`
    : "";

  let body = "";
  if (st.status === "loading" && !clips.length) {
    body = `<div class="ios-row"><span class="muted" style="font-size:12.5px">${esc(isZh ? "正在加载该设备的事件录像…" : "Loading event clips…")}</span></div>`;
  } else if (!clips.length) {
    body = `<div class="ios-row"><span class="muted" style="font-size:12.5px">${esc(isZh ? "暂无已归档事件录像，开启「自动保存」或点击「立即拉取」即可保存到本地。" : "No archived clips for this device yet.")}</span></div>`;
  } else {
    body = `<div class="dev-clip-list">${visible.map((c) => {
      const u = safeClipUrl(c.url);
      const tu = isClipUrlFresh(c.thumb_url) ? safeClipUrl(c.thumb_url) : "";
      const evLabel = fmtClipEventType(c.event_type, isZh);
      const durLabel = fmtClipDuration(c.duration_s, isZh);
      const title = `${fmtClipTime(c.create_time_ms)} · ${evLabel}`;
      const meta = `${durLabel ? `${durLabel} · ` : ""}${fmtClipBytes(c.size_bytes)}`;
      const cKey = `${c.did}:${c.filename}`;
      const armed = delConfirm === cKey;
      return `<div class="dev-clip-row">
        ${tu ? `<img class="dev-clip-thumb" loading="lazy" width="96" height="54" src="${esc(tu)}" alt="${esc(evLabel)}">` : ""}
        <div class="ios-info"><b>${esc(title)}</b><small>${esc(meta)}</small></div>
        <div class="acts">
          ${u ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="device" data-fn="dev_clip_play" data-did="${esc(did)}" data-url="${esc(u)}" data-poster="${esc(tu)}" data-title="${esc(title)}">${icon("play", 14)}${esc(isZh ? "播放" : "Play")}</button>` : ""}
          ${u ? `<a class="btn sm" href="${esc(u)}" download="${esc(c.filename || "clip.mp4")}">${icon("arrow-down", 14)}${esc(isZh ? "下载" : "Save")}</a>` : ""}
          ${armed
            ? `<button type="button" class="btn sm err" data-a="lazy" data-mod="device" data-fn="dev_clip_del" data-did="${esc(c.did)}" data-filename="${esc(c.filename)}" data-filter-did="${esc(did)}">${icon("delete-outline", 14)}${esc(isZh ? "确认删除" : "Confirm")}</button>`
            : `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="device" data-fn="dev_clip_del_arm" data-did="${esc(c.did)}" data-filename="${esc(c.filename)}">${icon("delete-outline", 14)}${esc(isZh ? "删除" : "Delete")}</button>`}
        </div>
      </div>`;
    }).join("")}${clips.length > 6 ? `<button type="button" class="btn sm" style="justify-self:start" data-a="lazy" data-mod="device" data-fn="dev_clip_more">${esc(showAll ? (isZh ? "收起" : "Show Less") : (isZh ? `显示全部 ${clips.length} 条` : `Show All (${clips.length})`))}</button>` : ""}</div>`;
  }
  return iosGroup(icon("play", 15), isZh ? "事件录像" : "Event Clips", `${hdr}${player}${body}`);
}

export function _fmtControlStatusMeta(dev, e, panel, s, isZh) {
  const ss = entState(panel, e);
  const sa = ss.attributes || {};
  const raw = ss.state !== "unknown" && ss.state !== "unavailable"
    ? ss.state
    : (e.cur_val != null ? String(e.cur_val) : ss.state);
  const rawLow = String(raw ?? "").trim().toLowerCase();
  const isUnavail = rawLow === "unavailable" || rawLow === "unknown" || rawLow === "";
  const pf = e.platform;
  let stateText;
  if (pf === "switch" || pf === "light" || pf === "fan" || pf === "humidifier") {
    stateText = rawLow === "on" ? s.power_on : (rawLow === "off" ? s.power_off : fmtState(raw, isZh, e.option_labels || null, panel, e.entity_id));
  } else if (pf === "climate") {
    stateText = rawLow === "off" ? s.power_off : fmtHvacMode(raw, isZh);
  } else if (pf === "water_heater") {
    stateText = rawLow === "off" ? s.power_off : fmtWhMode(raw, isZh);
  } else if (pf === "cover") {
    if (sa.assumed_state) {
      stateText = rawLow === "open"
        ? (isZh ? "估算·开" : "Est. open")
        : (rawLow === "closed" ? (isZh ? "估算·关" : "Est. closed") : (isZh ? "估算" : "Assumed"));
    } else if (!hasValState(raw)) {
      stateText = isZh ? "未确认" : "Unconfirmed";
    } else {
      stateText = rawLow === "open" ? (isZh ? "已打开" : "Open") : (rawLow === "closed" ? (isZh ? "已关闭" : "Closed") : fmtState(raw, isZh, e.option_labels || null, panel, e.entity_id));
    }
  } else if (pf === "lock") {
    stateText = rawLow === "locked" ? (isZh ? "已上锁" : "Locked") : (rawLow === "unlocked" ? (isZh ? "已解锁" : "Unlocked") : fmtState(raw, isZh, e.option_labels || null, panel, e.entity_id));
  } else {
    stateText = fmtState(raw, isZh, e.option_labels || null, panel, e.entity_id);
    const rawUnit = sa.unit_of_measurement || e.unit || "";
    const u = hasValState(raw) ? fmtUnit(rawUnit, isZh) : "";
    if (u && !String(stateText).trim().endsWith(u)) stateText = `${stateText} ${u}`;
  }

  const isOn = !isUnavail && !(pf === "cover" && sa.assumed_state) && (
    pf === "climate" || pf === "water_heater"
      ? rawLow !== "off"
      : (pf === "lock" ? rawLow === "unlocked" : ACTIVE_ST.has(rawLow))
  );
  let pillCls = "";
  if (rawLow === "unavailable" || rawLow === "triggered") pillCls = "err";
  else if (pf === "lock") pillCls = rawLow === "locked" ? "ok" : (rawLow === "unlocked" ? "warn" : "");
  else if (isOn) pillCls = "ok";

  const metaParts = [];
  if (pf === "light" && rawLow === "on") {
    if (sa.brightness != null && Number.isFinite(Number(sa.brightness))) {
      metaParts.push(`${Math.max(1, Math.min(100, Math.round((Number(sa.brightness) / 255) * 100)))}%`);
    }
    if (sa.color_temp_kelvin != null && Number.isFinite(Number(sa.color_temp_kelvin))) {
      metaParts.push(`${Math.round(Number(sa.color_temp_kelvin))}K`);
    }
    if (sa.effect && String(sa.effect).toLowerCase() !== "none") {
      metaParts.push(fmtState(sa.effect, isZh, null, panel, e.entity_id));
    }
  } else if (pf === "climate") {
    if (rawLow !== "off" && sa.temperature != null && Number.isFinite(Number(sa.temperature))) {
      metaParts.push(`${isZh ? "目标" : "Target"} ${sa.temperature}°C`);
    }
    if (sa.current_temperature != null && Number.isFinite(Number(sa.current_temperature))) {
      metaParts.push(`${isZh ? "室温" : "Indoor"} ${sa.current_temperature}°C`);
    }
    if (rawLow !== "off" && sa.fan_mode) metaParts.push(fmtFanMode(sa.fan_mode, isZh, panel, e.entity_id));
  } else if (pf === "water_heater") {
    if (rawLow !== "off" && sa.temperature != null && Number.isFinite(Number(sa.temperature))) {
      metaParts.push(`${isZh ? "目标" : "Target"} ${sa.temperature}°C`);
    }
    if (sa.current_temperature != null && Number.isFinite(Number(sa.current_temperature))) {
      metaParts.push(`${isZh ? "水温" : "Water"} ${sa.current_temperature}°C`);
    }
  } else if (pf === "cover" && sa.current_position != null && Number.isFinite(Number(sa.current_position))) {
    metaParts.push(`${Math.round(Number(sa.current_position))}%`);
  } else if (pf === "fan" && rawLow === "on") {
    if (sa.percentage != null && Number.isFinite(Number(sa.percentage))) metaParts.push(`${Math.round(Number(sa.percentage))}%`);
    if (sa.preset_mode) metaParts.push(fmtPresetMode(sa.preset_mode, isZh, panel, e.entity_id));
  } else if (pf === "humidifier" && rawLow === "on") {
    if (sa.humidity != null && Number.isFinite(Number(sa.humidity))) metaParts.push(`${isZh ? "目标" : "Target"} ${Math.round(Number(sa.humidity))}%`);
    if (sa.current_humidity != null && Number.isFinite(Number(sa.current_humidity))) metaParts.push(`${isZh ? "当前" : "Now"} ${Math.round(Number(sa.current_humidity))}%`);
  } else if (pf === "media_player" && !["off", "unavailable", "unknown", ""].includes(rawLow)) {
    if (sa.volume_level != null && Number.isFinite(Number(sa.volume_level))) {
      metaParts.push(`${s.volume} ${Math.round(Number(sa.volume_level) * 100)}%`);
    }
  }

  if (dev && (dev.protocol === "light_group" || (Array.isArray(dev.light_group_entities) && dev.light_group_entities.length)) && Array.isArray(dev.light_group_entities)) {
    const hs = panel?._hass?.states || {};
    let onCnt = 0;
    for (const mid of dev.light_group_entities) {
      if (String(hs[mid]?.state || "").toLowerCase() === "on") onCnt++;
    }
    metaParts.push(`${onCnt}/${dev.light_group_entities.length} ${isZh ? "成员开启" : "members on"}`);
  }

  const tsRaw = ss.last_changed || ss.last_updated || "";
  const changedStr = tsRaw ? fmtEventTime(tsRaw, isZh) : "";
  const fullTs = tsRaw ? fmtLocalFullTime(tsRaw) : "";
  return { raw, stateText, isOn, pillCls, metaParts, tsRaw, changedStr, fullTs };
}

export function _renderControlStatusSection(dev, statusEnts, panel, s, esc, icon, isZh) {
  if (!statusEnts.length) return "";
  const rows = statusEnts.map((e) => {
    const info = _fmtControlStatusMeta(dev, e, panel, s, isZh);
    const subBits = info.metaParts.map((m) => `<span>${esc(m)}</span>`);
    if (info.changedStr) {
      subBits.push(`<time datetime="${esc(info.tsRaw)}"${info.fullTs ? ` title="${esc(info.fullTs)}"` : ""}>${esc(s.changed_at)} ${esc(info.changedStr)}</time>`);
    }
    return `<div class="ios-row"><div class="ios-row-top">
      <div class="ios-ic ${info.isOn ? "on" : ""}">${icon(entIcon(e), 16)}</div>
      <div class="ios-info"><b title="${esc(e.name || e.entity_id || "")}">${esc(cleanEntName(e, isZh, dev.name))}</b>${subBits.length ? `<small>${subBits.join("<span>·</span>")}</small>` : ""}</div>
      <span class="pill ${info.pillCls}"><span class="dot" aria-hidden="true"></span>${esc(info.stateText)}</span>
      ${haInfoBtn(e, esc, icon, s)}
    </div></div>`;
  });

  if (Array.isArray(dev?.light_group_entities) && dev.light_group_entities.length) {
    const hs = panel?._hass?.states || {};
    for (const rawEid of dev.light_group_entities) {
      const eid = String(rawEid || "").trim();
      if (!eid) continue;
      const st = hs[eid] || hs[eid.toLowerCase()] || { state: "unknown", attributes: {} };
      const ref = resolveLightGroupMember(panel, eid);
      const lbl = _formatMemberLabel(ref, st, eid, isZh);
      const low = String(st.state || "unknown").toLowerCase();
      const on = low === "on";
      const unavail = low === "unavailable" || low === "unknown";
      const stTxt = on ? s.power_on : (low === "off" ? s.power_off : fmtState(low, isZh, null, panel, eid));
      const pCls = on ? "ok" : (low === "unavailable" ? "err" : "");
      const tsRaw = st.last_changed || st.last_updated || "";
      const changedStr = tsRaw ? fmtEventTime(tsRaw, isZh) : "";
      const fullTs = tsRaw ? fmtLocalFullTime(tsRaw) : "";
      const ic = eid.startsWith("light.") ? "lightbulb-outline" : "toggle-switch";
      rows.push(`<div class="ios-row"><div class="ios-row-top">
        <div class="ios-ic ${on ? "on" : ""}">${icon(ic, 15)}</div>
        <div class="ios-info"><b title="${esc(eid)}">${esc(lbl)}</b><small><code>${esc(eid)}</code>${changedStr ? `<span>·</span><time datetime="${esc(tsRaw)}"${fullTs ? ` title="${esc(fullTs)}"` : ""}>${esc(s.changed_at)} ${esc(changedStr)}</time>` : ""}</small></div>
        <span class="pill ${pCls}${unavail ? "" : ""}"><span class="dot" aria-hidden="true"></span>${esc(stTxt)}</span>
      </div></div>`);
    }
  }
  return iosGroup(icon("toggle-switch", 15), esc(s.cur_state_title), rows.join(""));
}

export function _collectDeviceLogEntities(dev, ctlEnts, sensEnts) {
  const eids = [];
  const byEid = new Map();
  const addEnt = (e) => {
    const eid = String(e?.entity_id || "").trim();
    if (!eid || e.disabled || byEid.has(eid) || eids.length >= 24) return;
    byEid.set(eid, e);
    eids.push(eid);
  };
  for (const e of ctlEnts || []) {
    if (!["scene", "remote", "notify"].includes(e.platform)) addEnt(e);
  }
  for (const e of sensEnts || []) {
    if (e.platform === "binary_sensor" || e.platform === "event") {
      addEnt(e);
    } else if (e.platform === "sensor") {
      const dc = String(e.device_class || "").toLowerCase();
      if (isFaultEnt(e) || dc === "enum" || (!e.unit && !_LOG_SKIP_DCS.has(dc))) addEnt(e);
    }
  }
  if (Array.isArray(dev?.light_group_entities)) {
    for (const rawEid of dev.light_group_entities) {
      if (eids.length >= 12) break;
      const eid = String(rawEid || "").trim();
      if (eid && !byEid.has(eid)) {
        byEid.set(eid, { entity_id: eid, platform: eid.split(".")[0] || "light" });
        eids.push(eid);
      }
    }
  }
  return { eids, byEid };
}

const _MAX_DATE_MS = 8.64e15;

function _parseLogTsMs(v) {
  if (typeof v === "number") {
    if (!Number.isFinite(v)) return null;
    const ms = v < 1e12 ? v * 1000 : v;
    return Math.abs(ms) <= _MAX_DATE_MS ? ms : null;
  }
  if (typeof v === "string" && v.trim()) {
    const n = Number(v);
    if (Number.isFinite(n)) {
      const ms = n < 1e12 ? n * 1000 : n;
      return Math.abs(ms) <= _MAX_DATE_MS ? ms : null;
    }
    const ms = Date.parse(v);
    return Number.isFinite(ms) && Math.abs(ms) <= _MAX_DATE_MS ? ms : null;
  }
  return null;
}

function _normLogbookRows(rawRows) {
  const list = [];
  for (const r of rawRows || []) {
    if (!r || typeof r !== "object") continue;
    const ts = _parseLogTsMs(r.when);
    if (ts == null) continue;
    const eid = String(r.entity_id || "").trim();
    if (!eid) continue;
    const evType = r.attributes?.event_type ? String(r.attributes.event_type) : "";
    const state = r.state != null ? String(r.state) : "";
    const msg = r.message != null ? String(r.message) : "";
    list.push({
      ts,
      entity_id: eid,
      state,
      event_type: evType,
      name: r.name ? String(r.name) : "",
      message: msg,
      context_name: r.context_name ? String(r.context_name) : "",
      context_entity_id: r.context_entity_id ? String(r.context_entity_id) : "",
      context_domain: r.context_domain ? String(r.context_domain) : "",
      context_service: r.context_service ? String(r.context_service) : "",
      context_user_id: r.context_user_id ? String(r.context_user_id) : "",
    });
  }
  list.sort((a, b) => b.ts - a.ts);
  const out = [];
  const seen = new Set();
  for (const item of list) {
    const k = `${Math.floor(item.ts / 1000)}|${item.entity_id}|${item.state}|${item.message}`;
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(item);
    if (out.length >= 40) break;
  }
  return out;
}

function _normHistoryLogRows(rawObj) {
  const list = [];
  if (!rawObj || typeof rawObj !== "object" || Array.isArray(rawObj)) return list;
  for (const [eid, rows] of Object.entries(rawObj)) {
    let prev = null;
    for (const r of rows || []) {
      if (!r || typeof r !== "object") continue;
      const st = String(r.s !== undefined ? r.s : (r.state !== undefined ? r.state : "")).trim();
      if (!st) continue;
      const ts = _parseLogTsMs(r.lu !== undefined ? r.lu : (r.lc !== undefined ? r.lc : (r.last_changed || r.last_updated)));
      if (ts == null) continue;
      if (prev === st) continue;
      prev = st;
      list.push({ ts, entity_id: eid, state: st, event_type: "", name: "", message: "" });
    }
  }
  list.sort((a, b) => b.ts - a.ts);
  return list.slice(0, 40);
}

export function _ensureDevLog(panel, did, eids, range) {
  if (!panel || typeof panel._ws !== "function" || !eids.length) return { status: "empty", items: [] };
  const key = `${did}:${range}:${eids.join(",")}`;
  const cached = _LOG_CACHE.get(key);
  if (cached && (Date.now() - cached.at) < _LOG_TTL_MS) {
    _LOG_CACHE.delete(key);
    _LOG_CACHE.set(key, cached);
    return { status: "ready", items: cached.items };
  }
  if (_LOG_INFLIGHT.has(key)) return { status: cached ? "ready" : "loading", items: cached ? cached.items : [] };

  const now = new Date();
  const msBack = range === "7d" ? 7 * 86400e3 : 24 * 3600e3;
  const startIso = new Date(now.getTime() - msBack).toISOString();
  const endIso = now.toISOString();

  const p = (async () => {
    let items = null;
    try {
      const lbRes = await panel._ws("logbook/get_events", {
        start_time: startIso,
        end_time: endIso,
        entity_ids: eids,
      });
      if (Array.isArray(lbRes)) items = _normLogbookRows(lbRes);
    } catch { /* Fall back to history WS if logbook is disabled or returns error. */ }
    if (items === null) {
      const histRes = await panel._ws("history/history_during_period", {
        start_time: startIso,
        end_time: endIso,
        entity_ids: eids,
        include_start_time_state: false,
        significant_changes_only: true,
        minimal_response: true,
        no_attributes: true,
      }).catch(() => ({}));
      items = _normHistoryLogRows(histRes);
    }
    _logCacheSet(key, { at: Date.now(), items });
  })().catch(() => {
    _logCacheSet(key, { at: Date.now() - (_LOG_TTL_MS - 10_000), items: [] });
  }).finally(() => {
    _LOG_INFLIGHT.delete(key);
    if (panel?._s?.devDid === did && (!panel?._s?.devTab || panel._s.devTab === "sensors")) {
      if (typeof panel._renderDlg === "function") panel._renderDlg();
      else if (typeof panel._render === "function") panel._render(1);
    }
  });
  _LOG_INFLIGHT.set(key, p);
  return { status: cached ? "ready" : "loading", items: cached ? cached.items : [] };
}

function _fmtLogEntry(item, byEid, dev, panel, s, isZh) {
  const eid = item.entity_id;
  const ent = byEid.get(eid) || null;
  const hs = panel?._hass?.states?.[eid];
  const label = ent
    ? cleanEntName(ent, isZh, dev?.name)
    : (hs?.attributes?.friendly_name || item.name || eid);
  const pf = ent?.platform || eid.split(".")[0] || "";
  const dc = String(ent?.device_class || hs?.attributes?.device_class || "").toLowerCase();
  const raw = String(item.state || "").trim();
  const low = raw.toLowerCase();

  let stateText = "";
  let tone = "";
  if (pf === "event") {
    stateText = item.event_type ? fmtEventType(item.event_type, isZh) : (item.message || (isIsoTimestamp(raw) ? (isZh ? "已触发" : "Triggered") : fmtState(raw, isZh)));
    tone = "ok";
  } else if (pf === "binary_sensor") {
    const isOn = low === "on";
    if (dc === "occupancy" || dc === "presence" || dc === "motion") {
      stateText = isOn ? (isZh ? "有人" : "Detected") : (low === "off" ? (isZh ? "无人" : "Clear") : fmtState(raw, isZh));
      tone = isOn ? "ok" : "";
    } else if (dc === "door" || dc === "window" || dc === "opening" || dc === "garage_door") {
      stateText = isOn ? (isZh ? "已打开" : "Open") : (low === "off" ? (isZh ? "已关闭" : "Closed") : fmtState(raw, isZh));
      tone = isOn ? "warn" : "";
    } else if (dc === "moisture") {
      stateText = isOn ? (isZh ? "漏水告警" : "Wet") : (low === "off" ? (isZh ? "正常" : "Dry") : fmtState(raw, isZh));
      tone = isOn ? "err" : "ok";
    } else if (dc === "smoke" || dc === "gas" || dc === "tamper" || dc === "problem") {
      stateText = isOn ? (isZh ? "告警" : "Alert") : (low === "off" ? (isZh ? "正常" : "Normal") : fmtState(raw, isZh));
      tone = isOn ? "err" : "ok";
    } else if (dc === "light") {
      stateText = isOn ? (isZh ? "有光" : "Light") : (low === "off" ? (isZh ? "无光" : "Dark") : fmtState(raw, isZh));
      tone = isOn ? "ok" : "";
    } else {
      stateText = isOn ? (isZh ? "触发" : "On") : (low === "off" ? (isZh ? "恢复" : "Off") : fmtState(raw, isZh));
      tone = isOn ? "ok" : "";
    }
  } else if (pf === "switch" || pf === "light" || pf === "fan" || pf === "humidifier") {
    stateText = low === "on" ? s.power_on : (low === "off" ? s.power_off : fmtState(raw, isZh, ent?.option_labels || null, panel, eid));
    tone = low === "on" ? "ok" : "";
  } else if (pf === "climate") {
    stateText = low === "off" ? s.power_off : fmtHvacMode(raw, isZh);
    tone = low !== "off" && low !== "unavailable" && low !== "unknown" ? "ok" : "";
  } else if (pf === "water_heater") {
    stateText = low === "off" ? s.power_off : fmtWhMode(raw, isZh);
    tone = low !== "off" && low !== "unavailable" && low !== "unknown" ? "ok" : "";
  } else if (pf === "cover") {
    stateText = low === "open" ? (isZh ? "已打开" : "Open") : (low === "closed" ? (isZh ? "已关闭" : "Closed") : fmtState(raw, isZh));
    tone = low === "open" || low === "opening" ? "ok" : "";
  } else if (pf === "lock") {
    stateText = low === "locked" ? (isZh ? "已上锁" : "Locked") : (low === "unlocked" ? (isZh ? "已解锁" : "Unlocked") : fmtState(raw, isZh));
    tone = low === "locked" ? "ok" : (low === "unlocked" ? "warn" : "");
  } else if (raw) {
    stateText = isIsoTimestamp(raw) ? fmtEventTime(raw, isZh) : fmtState(raw, isZh, ent?.option_labels || null, panel, eid);
  } else if (item.message) {
    stateText = item.message;
  }
  if (low === "unavailable") tone = "err";

  let source = "";
  if (item.context_name) {
    source = item.context_name;
  } else if (item.context_entity_id) {
    const ctxSt = panel?._hass?.states?.[item.context_entity_id];
    source = ctxSt?.attributes?.friendly_name || item.context_entity_id;
  } else if (item.context_domain && item.context_service) {
    source = `${item.context_domain}.${item.context_service}`;
  } else if (item.context_user_id) {
    source = isZh ? "HA 操作" : "HA action";
  }

  const dt = new Date(item.ts);
  const validDt = Number.isFinite(dt.getTime());
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const sameDay = validDt && dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate();
  const timeTxt = !validDt
    ? "–"
    : (sameDay
      ? `${pad(dt.getHours())}:${pad(dt.getMinutes())}:${pad(dt.getSeconds())}`
      : `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`);
  const iso = validDt ? dt.toISOString() : "";
  const fullTs = iso ? fmtLocalFullTime(iso) : "";
  return { label, stateText: stateText || "–", tone, source, timeTxt, iso, fullTs };
}

export function _renderDeviceLogCard(dev, ctlEnts, sensEnts, panel, draft, s, esc, icon, isZh) {
  const { eids, byEid } = _collectDeviceLogEntities(dev, ctlEnts, sensEnts);
  if (!eids.length) return "";
  const range = draft.log_range === "7d" ? "7d" : "24h";
  const res = _ensureDevLog(panel, dev.did, eids, range);
  const items = res.items || [];
  const limit = draft.log_all ? 40 : 10;
  const shown = items.slice(0, limit);

  const rangeTabs = `<div class="ht-seg" role="group" aria-label="${esc(isZh ? "日志范围" : "Log range")}">
    ${[["24h", isZh ? "24小时" : "24h"], ["7d", isZh ? "7天" : "7d"]].map(([id, lbl]) => `<button type="button" aria-pressed="${range === id}" data-a="lazy" data-mod="device" data-fn="dev_log_range" data-val="${id}">${esc(lbl)}</button>`).join("")}
  </div>`;
  const refreshBtn = `<button type="button" class="icb" data-a="lazy" data-mod="device" data-fn="dev_log_refresh" data-did="${esc(dev.did)}" title="${esc(s.log_refresh)}" aria-label="${esc(s.log_refresh)}">${icon("refresh", 14, res.status === "loading" ? "spin" : "")}</button>`;

  let body;
  if (res.status === "loading" && !items.length) {
    body = '<div class="dev-log-shimmer" aria-hidden="true"><i></i><i></i><i></i></div>';
  } else if (!items.length) {
    body = `<div class="dev-log-empty">${esc(range === "7d" ? s.log_empty_7d : s.log_empty_24h)}</div>`;
  } else {
    body = `<ol class="dev-log-list" role="list">${shown.map((it) => {
      const f = _fmtLogEntry(it, byEid, dev, panel, s, isZh);
      return `<li class="dev-log-item">
        <span class="dev-log-dot ${f.tone}" aria-hidden="true"></span>
        <div class="dev-log-main">
          <div class="dev-log-top"><b>${esc(f.label)}</b><span>${esc(f.stateText)}</span></div>
          ${f.source ? `<div class="dev-log-src">${esc(f.source)}</div>` : ""}
        </div>
        <time class="dev-log-time num" datetime="${esc(f.iso)}" title="${esc(f.fullTs)}">${esc(f.timeTxt)}</time>
      </li>`;
    }).join("")}</ol>`;
    if (items.length > 10) {
      body += `<div class="dev-log-foot"><button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="dev_log_more">${esc(draft.log_all ? s.log_less : `${s.log_more} (${items.length - 10})`)}</button></div>`;
    }
  }

  return `<section class="ios-group">
    <div class="ios-hd dev-log-hd">${icon("text-box-outline", 15)}<span>${esc(s.log_title)}</span><div class="dev-log-acts">${rangeTabs}${refreshBtn}</div></div>
    ${body}
  </section>`;
}
