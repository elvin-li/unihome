// Device preferences, light group, HA entity card actions, handleChange, and extended detail loader.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";
import { DRAWER_STYLES, authorizedDevices as _authorizedDevices, buildLightGroupMemberMap as _buildLightGroupMemberMap, cloneLgDraft as _cloneLgDraft, formatMemberLabel as _formatMemberLabel, lightModeCaps as _lightModeCaps, collectLightGroupCandidates as _collectLgCands, lightGroupCandEid as _lightGroupCandEid, renderLightGroupFormBody as _renderLgFormBody, renderLightGroupMembersControl as _renderLgMembersCtl, resolveLightGroupMember } from "./device-drawer.js";
import { ACTIVE_ST, CONN_ZH, COUNTDOWN_RE, ENT_ZH, EVENT_TYPE_ZH, FAN_ZH, HVAC_ZH, L, LIGHT_SCENES, PRESET_ZH, RAW_ENT_DOMAIN_ZH, RGB_SWATCHES, STATE_ZH, SWING_ZH, YEELIGHT_SCENE_ZH, _AQ_KIND_RE, _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, _isTempF, _toCelsius, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, loc, renderFaultPill, stripDevPrefix } from "./device-view-i18n.js";
import { ctlBlock, db, entDomain, entHint, entIcon, entState, fmtEventParts, haInfoBtn, hexToRgb, initDialog, iosGroup, miotTag, onPreviewInput, parseJsonOrPrim, pwrBtn, renderControlRow, rgbToHex, sb, segButtons, srow, togSvc } from "./device-view-controls.js";
import { _CLIP_CACHE, _CLIP_INFLIGHT, _LOG_CACHE, _LOG_INFLIGHT, _STATELESS_CTL_PLATFORMS, _clearDevLogCache, _clipCacheKey, _collectDeviceLogEntities, _ensureDevClips, _ensureDevLog, _fmtControlStatusMeta, _renderControlStatusSection, _renderDeviceClipsCard, _renderDeviceLogCard, _resolveArchiveCam, _setDevClipsCache } from "./device-view-logs.js";
import { _SUPPORTED_HA_ENT_DOMAINS, _collectExistingHaEntityCandidates, _collectHomeRoomCatalog, _orderedPrefsRooms, _renderDlgLayoutBtn, _roomHomeCandidates, classifyDeviceEntities, collectLightGroupCandidates, renderAirQualityStage, renderDeviceLightGroupSection, renderDevicePrefsDialog, renderDispBlock, renderLightGroupFormBody, renderLightGroupMembersControl } from "./device-view-prefs.js";

function _clearPendingChgTimers(panel) {
  if (!(panel?._chgTimers instanceof Map)) return;
  for (const entry of panel._chgTimers.values()) {
    if (entry?.timer) clearTimeout(entry.timer);
    if (typeof entry?.resolve === "function") entry.resolve();
  }
  panel._chgTimers.clear();
}

export function closeDlg(panel) {
  _clearPendingChgTimers(panel);
  stopAllHaWebRtc("dlg:", panel);
  panel._s.devDid = "";
  const devDraft = panel._s?.lazyDraft?.device;
  if (devDraft) {
    for (const k of ["lg_return", "dev_clip_playing", "dev_clip_poster", "dev_clip_title", "dev_clip_did", "dev_clip_del_confirm"]) {
      delete devDraft[k];
    }
  }
  panel._tsC = null;
  if (panel._closeDlg) panel._closeDlg();
  else if (panel._dlg && panel._dlg.open) panel._dlg.close();
}

export function setMiotCurVal(panel, did, siid, piid, val) {
  const dev = (panel._s.devices || []).find((x) => x.did === did);
  const ent = dev && (dev.entities || []).find((e) => e.siid === Number(siid) && e.piid === Number(piid));
  if (ent) ent.cur_val = val;
}

export async function _applyLightGroupSync(panel, res, fallbackItem, prevRev) {
  const item = res?.device || fallbackItem;
  const rev = res?.rev | 0;
  const baseRev = res?.base_rev | 0;
  const curRev = panel?._devRev | 0;
  if (rev && curRev === rev) return;
  if (rev && (!prevRev || baseRev === curRev) && item && typeof panel?._onPush === "function") {
    panel._onPush({ event: "devices_delta", data: { items: [item], base_rev: baseRev || curRev, rev } });
    return;
  }
  if (!rev && curRev > prevRev) return;
  if (!rev && item && typeof panel?._onPush === "function") {
    const hasMatch = !item.removed || (panel?._s?.devices || []).some((x) => x.did === item.did);
    if (hasMatch) {
      panel._onPush({ event: "device", data: item });
      return;
    }
  }
  try {
    const fresh = await panel._ws("unihome/devices");
    if (fresh && Array.isArray(fresh.devices)) {
      panel._setDevices?.(fresh);
    }
  } catch (_err) {
    // Fallback when mock server omits unihome/devices refresh.
  }
}

export async function handlePrefsAndLgAction({ fn, el, ds, panel, WS, isZh, s, draft, renderDlg }) {
  switch (fn) {
    case "prefs_dlg_layout": {
      const next = ds.val === "side" ? "side" : (ds.val === "center" ? "center" : (panel._dp?.dl === "side" ? "center" : "side"));
      panel._setDevPrefs?.({ dl: next });
      if (panel._dlg) {
        panel._dlg.classList?.toggle("side-drawer", next === "side");
        panel._dlg.classList?.toggle("centered-modal", next !== "side");
      }
      if (panel._scrim) panel._scrim.classList?.toggle("side-mode", next === "side");
      panel._toast?.(next === "side" ? (isZh ? "已切换为侧边弹出（主界面无毛玻璃）" : "Side drawer enabled (no backdrop blur)") : (isZh ? "已切换为居中卡片（毛玻璃背景）" : "Centered card enabled (frosted backdrop)"));
      return renderDlg();
    }
    case "prefs_lg":
      panel._setDevPrefs?.({ lg: Math.max(0, Math.min(2, Number(ds.val) || 0)) });
      panel._toast(s.saved);
      return panel._render(1);
    case "prefs_room_move": {
      const rawRm = String(ds.room || "").trim();
      const normRm = rawRm.replace(/^(.+?)\s+-\s+(.+)$/, "$1 · $2");
      const dir = ds.dir || "up", list = _orderedPrefsRooms(panel);
      let idx = list.indexOf(rawRm);
      if (idx < 0) idx = list.indexOf(normRm);
      if (idx < 0 && rawRm) idx = list.findIndex((x) => x.endsWith(` · ${rawRm}`));
      if (idx < 0) return;
      if (dir === "top" && idx > 0) { const [item] = list.splice(idx, 1); list.unshift(item); }
      else if (dir === "up" && idx > 0) [list[idx - 1], list[idx]] = [list[idx], list[idx - 1]];
      else if (dir === "down" && idx < list.length - 1) [list[idx], list[idx + 1]] = [list[idx + 1], list[idx]];
      else return;
      panel._setDevPrefs?.({ ro: list });
      return panel._render(1);
    }
    case "prefs_room_reset": panel._setDevPrefs?.({ ro: [] }); panel._toast(s.saved); return panel._render(1);
    case "prefs_reset_all":
      panel._setDevPrefs?.({ dh: "", lg: 0, hs: 0, dl: "center", ro: [] });
      panel._s.home = ""; panel._s.room = "";
      panel._toast(s.saved);
      return panel._render(1);
    case "lg_new":
      draft.lg_editing = "1";
      draft.lg_id = "";
      draft.lg_name = "";
      draft.lg_room = "";
      draft.lg_all_mode = false;
      draft.lg_sync_on_off = false;
      draft.lg_hide_members = false;
      draft.lg_filter_room = "";
      draft.lg_selected = [];
      return renderDlg();
    case "lg_room_quick": {
      const rm = ds.room || "";
      const cands = collectLightGroupCandidates(panel, isZh).filter((c) => c.room === rm);
      draft.lg_editing = "1";
      draft.lg_id = "";
      draft.lg_name = rm ? (isZh ? `${rm}灯组` : `${rm} Lights`) : "";
      draft.lg_room = rm;
      draft.lg_all_mode = false;
      draft.lg_sync_on_off = false;
      draft.lg_hide_members = false;
      draft.lg_filter_room = rm;
      draft.lg_selected = cands.map((c) => c.entity_id);
      return renderDlg();
    }
    case "lg_edit": {
      const gid = String(ds.gid || "").replace(/^group\.uh_/, "");
      const g = (panel?._devs || panel?._s?.devices || []).find(
        (x) => (x.light_group_id === gid || x.did === `group.uh_${gid}`)
      );
      if (!g) return;
      draft.lg_editing = "1";
      draft.lg_id = gid;
      draft.lg_name = g.name || gid;
      draft.lg_room = g.room || "";
      draft.lg_all_mode = !!g.light_group_all_mode;
      draft.lg_sync_on_off = !!g.light_group_sync_on_off;
      draft.lg_hide_members = !!g.light_group_hide_members;
      draft.lg_filter_room = g.room || "";
      draft.lg_selected = Array.isArray(g.light_group_entities) ? [...g.light_group_entities] : [];
      return renderDlg();
    }
    case "lg_open_from_dev": {
      const srcDev = (panel?._devs || panel?._s?.devices || []).find((x) => x.did === ds.did);
      const devEids = srcDev
        ? (srcDev.entities || []).map((e) => String(e.entity_id || "").toLowerCase()).filter((eid) => eid.startsWith("light.") || eid.startsWith("switch."))
        : [];
      const rm = String(srcDev?.room || "").trim();
      draft.lg_editing = "1";
      draft.lg_id = "";
      draft.lg_name = rm ? (isZh ? `${rm}灯组` : `${rm} Lights`) : `${srcDev?.name || ""}${isZh ? "灯组" : " Group"}`;
      draft.lg_room = rm;
      draft.lg_all_mode = false;
      draft.lg_sync_on_off = false;
      draft.lg_hide_members = false;
      draft.lg_filter_room = rm;
      draft.lg_selected = devEids.slice(0, 1);
      if (panel._s) {
        panel._s.devDid = "";
        panel._s.devCfg = true;
      }
      return renderDlg();
    }
    case "lg_cancel":
      draft.lg_editing = "";
      draft.lg_id = "";
      return renderDlg();
    case "lg_filter_room":
      draft.lg_filter_room = ds.room || "";
      return renderDlg();
    case "lg_member_settings": {
      const eid = String(ds.eid || "").trim().toLowerCase();
      const ref = resolveLightGroupMember(panel, eid);
      if (!ref || !ref.dev?.did) {
        panel._toast?.(s.lg_member_missing);
        return;
      }
      const targetDid = ref.dev.did;
      const fromCfg = !panel._s?.devDid && !!panel._s?.devCfg;
      const curDid = String(panel._s?.devDid || "");
      const curDev = curDid ? _authorizedDevices(panel).find((x) => x.did === curDid) : null;
      const curTab = String(panel._s?.devTab || (curDev ? "control" : ""));
      const retLabel = fromCfg
        ? String(draft.lg_name || "").trim()
        : String(curDev?.name || draft.lg_name || curDid).trim();
      const b = panel._dlg?.querySelector?.(".dlg-body, .dlg-b");
      const ts = panel._dlg?.querySelector?.(".dev-tabs");
      const retCtx = (fromCfg || curDid)
        ? {
            devDid: fromCfg ? "" : curDid,
            devTab: fromCfg ? "" : curTab,
            devCfg: fromCfg ? 1 : 0,
            label: retLabel,
            memberEid: eid,
            scrollTop: b ? Number(b.scrollTop) || 0 : 0,
            tabsScrollLeft: ts ? Number(ts.scrollLeft) || 0 : 0,
            draft: _cloneLgDraft(draft),
          }
        : null;
      stopAllHaWebRtc("dlg:", panel);
      if (!panel._s.lazyDraft) panel._s.lazyDraft = {};
      panel._s.lazyDraft.device = retCtx ? { _did: targetDid, lg_return: retCtx } : { _did: targetDid };
      panel._s.devCfg = 0;
      panel._s.devDid = targetDid;
      panel._s.devTab = "settings";
      if (b) b.scrollTop = 0;
      if (ts) ts.scrollLeft = 0;
      return renderDlg();
    }
    case "lg_return": {
      const ret = draft.lg_return;
      if (!ret || (!ret.devDid && !ret.devCfg)) return;
      if (!ret.devCfg && ret.devDid) {
        const exists = _authorizedDevices(panel).some((x) => x.did === ret.devDid);
        if (!exists) {
          delete draft.lg_return;
          panel._toast?.(s.lg_return_missing);
          return renderDlg();
        }
      }
      stopAllHaWebRtc("dlg:", panel);
      if (!panel._s.lazyDraft) panel._s.lazyDraft = {};
      panel._s.lazyDraft.device = _cloneLgDraft(ret.draft);
      panel._s.devCfg = ret.devCfg ? 1 : 0;
      panel._s.devDid = ret.devCfg ? "" : String(ret.devDid || "");
      panel._s.devTab = ret.devCfg ? "" : String(ret.devTab || "control");
      const restoreScroll = () => {
        const nb = panel._dlg?.querySelector?.(".dlg-body, .dlg-b");
        if (nb) nb.scrollTop = Number(ret.scrollTop) || 0;
        const nt = panel._dlg?.querySelector?.(".dev-tabs");
        if (nt) nt.scrollLeft = Number(ret.tabsScrollLeft) || 0;
      };
      const res = panel._renderDlg ? panel._renderDlg(1) : renderDlg();
      restoreScroll();
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(restoreScroll);
      return res;
    }
    case "lg_toggle_ent": {
      const eid = String(ds.eid || "").trim().toLowerCase();
      if (!eid) return;
      const cur = Array.isArray(draft.lg_selected) ? [...draft.lg_selected] : [];
      const idx = cur.indexOf(eid);
      if (idx >= 0) cur.splice(idx, 1);
      else cur.push(eid);
      draft.lg_selected = cur;
      return renderDlg();
    }
    case "lg_room_sel_all": {
      const rm = ds.room || "";
      const cands = collectLightGroupCandidates(panel, isZh).filter((c) => !rm || c.room === rm);
      const next = new Set(Array.isArray(draft.lg_selected) ? draft.lg_selected : []);
      for (const c of cands) next.add(c.entity_id);
      draft.lg_selected = [...next];
      return renderDlg();
    }
    case "lg_clear_sel":
      draft.lg_selected = [];
      return renderDlg();
    case "lg_save": {
      const gid = String(ds.gid || draft.lg_id || "").trim();
      const name = String(draft.lg_name || "").trim();
      const entities = Array.isArray(draft.lg_selected) ? draft.lg_selected : [];
      if (!name || entities.length < 2) {
        panel._toast(isZh ? "请填写灯组名称并至少选择 2 个灯具" : "Enter a name and select at least 2 lights");
        return;
      }
      const busy = (panel._busy ||= new Set());
      const bKey = `lg:save:${gid || "new"}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const prevRev = panel?._devRev | 0;
        const res = await panel._ws("unihome/light_group_save", {
          ...(gid ? { group_id: gid } : {}),
          name,
          room: String(draft.lg_room || "").trim() || null,
          entities,
          all_mode: !!draft.lg_all_mode,
          sync_on_off: !!draft.lg_sync_on_off,
          hide_members: !!draft.lg_hide_members,
        });
        await _applyLightGroupSync(panel, res, res?.device || null, prevRev);
        draft.lg_editing = "";
        if (gid && panel._s?.devDid === `group.uh_${gid}` && res?.group) {
          const curG = (panel?._devs || panel?._s?.devices || []).find((x) => x.did === panel._s.devDid);
          if (curG) {
            curG.name = res.group.name;
            curG.room = res.group.room || null;
            curG.light_group_entities = res.group.entities;
            curG.group_members = res.group.member_dids;
            curG.light_group_all_mode = !!res.group.all_mode;
            curG.light_group_sync_on_off = !!res.group.sync_on_off;
            curG.light_group_hide_members = !!res.group.hide_members;
            panel._invalidateDevs?.();
          }
        }
        panel._toast(isZh ? "灯组已保存并生效" : "Light group saved");
        return renderDlg();
      } finally {
        busy.delete(bKey);
      }
    }
    case "lg_delete": {
      const gid = String(ds.gid || draft.lg_id || "").trim().replace(/^group\.uh_/, "");
      if (!gid) return;
      const busy = (panel._busy ||= new Set());
      const bKey = `lg:del:${gid}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const prevRev = panel?._devRev | 0;
        const delRes = await panel._ws("unihome/light_group_delete", { group_id: gid });
        await _applyLightGroupSync(
          panel,
          delRes,
          { did: `group.uh_${gid}`, removed: true },
          prevRev
        );
        if (panel._s?.devDid === `group.uh_${gid}`) {
          panel._s.devDid = "";
        }
        draft.lg_editing = "";
        draft.lg_id = "";
        panel._toast(isZh ? "已解散灯组" : "Light group deleted");
        return renderDlg();
      } finally {
        busy.delete(bKey);
      }
    }
    case "ha_ent_filter_dom":
      draft.ha_ent_dom = String(ds.dom || "all");
      return renderDlg();
    case "ha_ent_add": {
      const eid = String(ds.eid || "").trim().toLowerCase();
      if (!eid) return;
      const busy = (panel._busy ||= new Set());
      const bKey = `ha_ent:add:${eid}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const prevRev = panel?._devRev | 0;
        const roomOv = String(draft.ha_ent_room || "").trim();
        const res = await panel._ws("unihome/ha_entity_card_save", {
          entity_id: eid,
          ...(roomOv ? { room: roomOv } : {}),
        });
        await _applyLightGroupSync(panel, res, res?.device || null, prevRev);
        panel._toast(isZh ? "已添加到 UniHome 主页" : "Entity card added");
        return renderDlg();
      } finally {
        busy.delete(bKey);
      }
    }
    case "ha_ent_delete": {
      const eid = String(ds.eid || "").trim().toLowerCase().replace(/^ha_ent:/, "");
      if (!eid) return;
      const busy = (panel._busy ||= new Set());
      const bKey = `ha_ent:del:${eid}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const prevRev = panel?._devRev | 0;
        const delRes = await panel._ws("unihome/ha_entity_card_delete", { entity_id: eid });
        await _applyLightGroupSync(
          panel,
          delRes,
          { did: `ha_ent:${eid}`, removed: true },
          prevRev
        );
        if (panel._s?.devDid === `ha_ent:${eid}`) {
          closeDlg(panel);
        }
        panel._toast(isZh ? "已从 UniHome 移除（原 HA 实体保留）" : "Removed from UniHome (HA entity untouched)");
        return panel._s?.devCfg ? renderDlg() : panel._render();
      } finally {
        busy.delete(bKey);
      }
    }
  }
}

const _CHG_SVC = {
  light_kt: ["light", "turn_on", (el) => ({ color_temp_kelvin: Number(el.value) })],
  light_rgb: ["light", "turn_on", (el) => ({ rgb_color: hexToRgb(el.value) })],
  light_fx: ["light", "turn_on", (el) => ({ effect: el.value })],
  clim_temp: ["climate", "set_temperature", (el) => ({ temperature: Number(el.value) })],
  clim_hum: ["climate", "set_humidity", (el) => ({ humidity: Number(el.value) })],
  clim_mode_sel: ["climate", "set_hvac_mode", (el) => ({ hvac_mode: el.value })],
  wh_temp: ["water_heater", "set_temperature", (el) => ({ temperature: Number(el.value) })],
  wh_mode_sel: ["water_heater", "set_operation_mode", (el) => ({ operation_mode: el.value })],
  cover_pos: ["cover", "set_cover_position", (el) => ({ position: Number(el.value) })],
  cover_tilt: ["cover", "set_cover_tilt_position", (el) => ({ tilt_position: Number(el.value) })],
  fan_pct: ["fan", "set_percentage", (el) => ({ percentage: Number(el.value) })],
  fan_preset: ["fan", "set_preset_mode", (el) => ({ preset_mode: el.value })],
  hum_pct: ["humidifier", "set_humidity", (el) => ({ humidity: Number(el.value) })],
  hum_mode: ["humidifier", "set_mode", (el) => ({ mode: el.value })],
  vac_speed: ["vacuum", "set_fan_speed", (el) => ({ fan_speed: el.value })],
  mp_vol: ["media_player", "volume_set", (el) => ({ volume_level: Number(el.value) / 100 })],
  sel_opt: ["select", "select_option", (el) => ({ option: el.value })],
  num_val: ["number", "set_value", (el) => ({ value: Number(el.value) })],
};

function _snapshotControl(el, ds, panel) {
  const isCheck = !!(el && (el.type === "checkbox" || el.type === "radio"));
  if (isCheck) {
    const prevChecked = typeof el.defaultChecked === "boolean" ? el.defaultChecked : !el.checked;
    return { isCheck: true, prevChecked, hasPrev: true };
  }
  let prevVal;
  if (el?.options && typeof el.options.length === "number") {
    for (let i = 0; i < el.options.length; i++) {
      if (el.options[i]?.defaultSelected) { prevVal = el.options[i].value; break; }
    }
  }
  if (prevVal === undefined && el?.defaultValue !== undefined && el.defaultValue !== "") {
    prevVal = el.defaultValue;
  }
  if (prevVal === undefined) {
    const hs = ds?.eid && panel?._hass?.states?.[ds.eid];
    const a = hs?.attributes || {};
    if (hs && ds?.mode) {
      switch (ds.mode) {
        case "light_br": prevVal = hs.state === "on" ? (a.brightness != null && Number.isFinite(Number(a.brightness)) ? Math.round((Number(a.brightness) / 255) * 100) : 100) : 0; break;
        case "light_kt": if (a.color_temp_kelvin != null) prevVal = a.color_temp_kelvin; break;
        case "light_rgb": if (Array.isArray(a.rgb_color)) prevVal = rgbToHex(a.rgb_color); break;
        case "light_fx": if (a.effect != null) prevVal = a.effect; break;
        case "clim_temp": case "wh_temp": if (a.temperature != null) prevVal = a.temperature; break;
        case "clim_hum": case "hum_pct": if (a.humidity != null) prevVal = a.humidity; break;
        case "cover_pos": if (a.current_position != null) prevVal = a.current_position; break;
        case "cover_tilt": if (a.current_tilt_position != null) prevVal = a.current_tilt_position; break;
        case "fan_pct": if (a.percentage != null) prevVal = a.percentage; break;
        case "fan_preset": if (a.preset_mode != null) prevVal = a.preset_mode; break;
        case "hum_mode": if (a.mode != null) prevVal = a.mode; break;
        case "vac_speed": if (a.fan_speed != null) prevVal = a.fan_speed; break;
        case "mp_vol": if (a.volume_level != null && a.volume_level !== "" && Number.isFinite(Number(a.volume_level))) prevVal = Math.round(Number(a.volume_level) * 100); break;
        case "clim_mode_sel": case "wh_mode_sel": case "sel_opt": case "num_val": case "time_val":
          if (hs.state !== "unknown" && hs.state !== "unavailable") prevVal = hs.state;
          break;
      }
    }
    if (prevVal === undefined && ds?.mode === "lock_cam") {
      const dev = (panel?._s?.devices || []).find((x) => x.did === ds.did);
      prevVal = dev?.lock_camera_eid || "";
    }
    if (prevVal === undefined && ds?.mode === "miot_prop") {
      const dev = (panel?._s?.devices || []).find((x) => x.did === ds.did);
      const ent = dev && (dev.entities || []).find((e) => e.siid === Number(ds.siid) && e.piid === Number(ds.piid));
      if (ent && ent.cur_val != null) prevVal = ent.cur_val;
    }
  }
  return { isCheck: false, prevVal, hasPrev: prevVal !== undefined };
}

function _restoreControl(el, snap, panel) {
  if (el && snap?.hasPrev) {
    if (snap.isCheck) el.checked = !!snap.prevChecked;
    else {
      el.value = String(snap.prevVal);
      if (el.type === "range" || el.dataset?.preview === "1") onPreviewInput(el);
    }
  }
  if (!panel?._dc && panel?.isConnected !== false) {
    if (panel?._renderDlg) panel._renderDlg();
    else panel?._render?.(1);
  }
}

function _scheduleRangeChange(panel, key, el, snap, run) {
  const timers = (panel._chgTimers ||= new Map());
  const prev = timers.get(key);
  const effSnap = prev?.snap || snap;
  if (prev) {
    clearTimeout(prev.timer);
    prev.resolve?.();
  }
  return new Promise((resolve, reject) => {
    const entry = {
      snap: effSnap,
      resolve,
      timer: setTimeout(async () => {
        if (timers.get(key) === entry) timers.delete(key);
        try {
          resolve(await run());
        } catch (err) {
          _restoreControl(el, effSnap, panel);
          reject(err);
        }
      }, 120),
    };
    timers.set(key, entry);
  });
}

export async function handleChange({ el, ds, panel }) {
  const s = loc(panel._effLang && panel._effLang());
  const chgSpec = _CHG_SVC[ds.mode];
  if (chgSpec) {
    const snap = _snapshotControl(el, ds, panel);
    const payload = { entity_id: ds.eid, ...chgSpec[2](el) };
    const run = () => panel._hass.callService(chgSpec[0], chgSpec[1], payload);
    if (el?.type === "range") {
      return _scheduleRangeChange(panel, `${chgSpec[0]}:${ds.eid || ""}:${ds.mode}`, el, snap, run);
    }
    try {
      return await run();
    } catch (err) {
      _restoreControl(el, snap, panel);
      throw err;
    }
  }
  switch (ds.mode) {
    case "light_br": {
      const snap = _snapshotControl(el, ds, panel);
      const br = Number(el.value);
      const run = () => br === 0
        ? panel._hass.callService("light", "turn_off", { entity_id: ds.eid })
        : panel._hass.callService("light", "turn_on", { entity_id: ds.eid, brightness_pct: br });
      if (el?.type === "range") {
        return _scheduleRangeChange(panel, `light:${ds.eid || ""}:light_br`, el, snap, run);
      }
      try {
        return await run();
      } catch (err) {
        _restoreControl(el, snap, panel);
        throw err;
      }
    }
    case "time_val": {
      const v = String(el.value || "").trim();
      if (!v) return undefined;
      const snap = _snapshotControl(el, ds, panel);
      try {
        return await panel._hass.callService("time", "set_value", { entity_id: ds.eid, time: v.length === 5 ? `${v}:00` : v });
      } catch (err) {
        _restoreControl(el, snap, panel);
        throw err;
      }
    }
    case "lock_cam": {
      const snap = _snapshotControl(el, ds, panel);
      const nextCam = el.value || "";
      try {
        await panel._ws("unihome/ecosystem_action", { protocol: "video", action: "pair_lock", config: { lock_did: ds.did, camera_entity_id: nextCam } });
      } catch (err) {
        _restoreControl(el, snap, panel);
        throw err;
      }
      const dev = (panel._s.devices || []).find((x) => x.did === ds.did);
      if (dev) dev.lock_camera_eid = nextCam;
      panel._toast(s.saved);
      return panel._render();
    }
    case "miot_prop": {
      const snap = _snapshotControl(el, ds, panel);
      const val = ds.vtype === "number" ? Number(el.value) : (ds.vtype === "boolean" ? el.value === "true" : el.value);
      const run = async () => {
        await panel._hass.callService("unihome", "set_property", { did: ds.did, siid: Number(ds.siid), piid: Number(ds.piid), value: val });
        setMiotCurVal(panel, ds.did, ds.siid, ds.piid, val);
        return panel._toast(s.saved);
      };
      if (el?.type === "range") {
        return _scheduleRangeChange(panel, `unihome:${ds.did || ""}:${ds.siid || ""}:${ds.piid || ""}:miot_prop`, el, snap, run);
      }
      try {
        return await run();
      } catch (err) {
        _restoreControl(el, snap, panel);
        throw err;
      }
    }
    case "prefs_home":
      panel._setDevPrefs?.({ dh: el.value || "" });
      panel._s.home = el.value || ""; panel._s.room = "";
      panel._toast(s.saved);
      return panel._render(1);
    case "prefs_hs":
      panel._setDevPrefs?.({ hs: el.checked ? 1 : 0 });
      panel._toast(s.saved);
      return panel._render(1);
    case "lg_all_mode": {
      const draft = lazyDraft(panel, "device");
      draft.lg_all_mode = !!el.checked;
      return panel._renderDlg ? panel._renderDlg() : panel._render(1);
    }
    case "dev_arc_toggle": {
      const targetDid = String(ds.did || "").trim();
      if (!targetDid) return;
      const prev = _CLIP_CACHE.get(_clipCacheKey(targetDid));
      let res;
      try {
        res = await panel._ws("unihome/ecosystem_action", {
          protocol: "video",
          action: "archive_device_save",
          config: { did: targetDid, selected: !!el.checked },
        });
      } catch (err) {
        el.checked = !el.checked;
        if (panel._renderDlg) panel._renderDlg();
        else panel._render(1);
        throw err;
      }
      bumpClipCacheVersion();
      if (prev && areClipUrlsFresh(prev.clips)) _setDevClipsCache(targetDid, prev.clips, res?.device || null);
      if (res?.video && panel._s?.eco) panel._s.eco.video = res.video;
      panel._toast(s.saved);
      return panel._renderDlg ? panel._renderDlg() : panel._render(1);
    }
    case "lg_sync_on_off": {
      const draft = lazyDraft(panel, "device");
      draft.lg_sync_on_off = !!el.checked;
      return panel._renderDlg ? panel._renderDlg() : panel._render(1);
    }
    case "lg_hide_members": {
      const draft = lazyDraft(panel, "device");
      draft.lg_hide_members = !!el.checked;
      return panel._renderDlg ? panel._renderDlg() : panel._render(1);
    }
    case "dev_home_room": {
      const draft = lazyDraft(panel, "device");
      const v = String(el.value || "");
      if (v === "__ambig__") return;
      if (!v) {
        draft.edit_home = "";
        draft.edit_room = "";
      } else {
        const ti = v.indexOf("\t");
        draft.edit_home = ti >= 0 ? v.slice(0, ti).trim() : "";
        draft.edit_room = ti >= 0 ? v.slice(ti + 1).trim() : v.trim();
      }
      return panel._render(1);
    }
  }
}

export async function loadDeviceExtendedDetail(panel, did, entityId) {
  const cleanDid = String(did || "").trim();
  const cleanEid = String(entityId || "").trim();
  const legacyAttrs = (panel && panel._hass && panel._hass.states && cleanEid && panel._hass.states[cleanEid] && panel._hass.states[cleanEid].attributes) || {};
  if (panel && typeof panel._ws === "function") {
    try {
      const res = await panel._ws("unihome/device_extended_detail", { did: cleanDid, entity_id: cleanEid });
      if (res && res.ok) return res;
    } catch (_err) {
      // Fall back to legacy attributes if state was hydrated before upgrade.
    }
  }
  return {
    ok: true,
    did: cleanDid,
    entity_id: cleanEid,
    route: legacyAttrs.mesh_route || {},
    proxy_rssi: legacyAttrs.proxy_rssi || {},
    ble_engine: {},
    spec_summary: legacyAttrs.raw_spec || {},
  };
}
