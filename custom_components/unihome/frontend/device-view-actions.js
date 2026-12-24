// Device dialog primary control, media/clip, and settings action dispatcher.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";
import { DRAWER_STYLES, authorizedDevices as _authorizedDevices, buildLightGroupMemberMap as _buildLightGroupMemberMap, cloneLgDraft as _cloneLgDraft, formatMemberLabel as _formatMemberLabel, lightModeCaps as _lightModeCaps, collectLightGroupCandidates as _collectLgCands, lightGroupCandEid as _lightGroupCandEid, renderLightGroupFormBody as _renderLgFormBody, renderLightGroupMembersControl as _renderLgMembersCtl, resolveLightGroupMember } from "./device-drawer.js";
import { ACTIVE_ST, CONN_ZH, COUNTDOWN_RE, ENT_ZH, EVENT_TYPE_ZH, FAN_ZH, HVAC_ZH, L, LIGHT_SCENES, PRESET_ZH, RAW_ENT_DOMAIN_ZH, RGB_SWATCHES, STATE_ZH, SWING_ZH, YEELIGHT_SCENE_ZH, _AQ_KIND_RE, _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, _isTempF, _toCelsius, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, loc, renderFaultPill, stripDevPrefix } from "./device-view-i18n.js";
import { ctlBlock, db, entDomain, entHint, entIcon, entState, fmtEventParts, haInfoBtn, hexToRgb, initDialog, iosGroup, miotTag, onPreviewInput, parseJsonOrPrim, pwrBtn, renderControlRow, rgbToHex, sb, segButtons, srow, togSvc } from "./device-view-controls.js";
import { _HT_CACHE, _HT_INFLIGHT, _evalComfortComposite, _extractHtEntities, _renderHtChartCard, isTempHumidityDevice, renderTempHumiditySection } from "./device-view-charts.js";
import { _CLIP_CACHE, _CLIP_INFLIGHT, _LOG_CACHE, _LOG_INFLIGHT, _STATELESS_CTL_PLATFORMS, _clearDevLogCache, _clipCacheKey, _collectDeviceLogEntities, _ensureDevClips, _ensureDevLog, _fmtControlStatusMeta, _renderControlStatusSection, _renderDeviceClipsCard, _renderDeviceLogCard, _resolveArchiveCam, _setDevClipsCache } from "./device-view-logs.js";
import { _SUPPORTED_HA_ENT_DOMAINS, _collectExistingHaEntityCandidates, _collectHomeRoomCatalog, _orderedPrefsRooms, _renderDlgLayoutBtn, _roomHomeCandidates, classifyDeviceEntities, collectLightGroupCandidates, renderAirQualityStage, renderDeviceLightGroupSection, renderDevicePrefsDialog, renderDispBlock, renderLightGroupFormBody, renderLightGroupMembersControl } from "./device-view-prefs.js";
import { _applyLightGroupSync, closeDlg, handleChange, handlePrefsAndLgAction, loadDeviceExtendedDetail, setMiotCurVal } from "./device-view-prefs-actions.js";

export { closeDlg, handleChange, loadDeviceExtendedDetail, setMiotCurVal };

const _ACT_SVC = {
  light_kt: ["light", "turn_on", (ds) => ({ color_temp_kelvin: Number(ds.k) })],
  light_fx: ["light", "turn_on", (ds) => ({ effect: ds.val })],
  light_rgb_preset: ["light", "turn_on", (ds) => ({ rgb_color: String(ds.rgb || "").split(",").map(Number) })],
  clim_step: ["climate", "set_temperature", (ds) => ({ temperature: Number(ds.val) })],
  clim_mode: ["climate", "set_hvac_mode", (ds) => ({ hvac_mode: ds.mode })],
  clim_fan: ["climate", "set_fan_mode", (ds) => ({ fan_mode: ds.val })],
  clim_swing: ["climate", "set_swing_mode", (ds) => ({ swing_mode: ds.val })],
  clim_hswing: ["climate", "set_swing_horizontal_mode", (ds) => ({ swing_horizontal_mode: ds.val })],
  clim_preset: ["climate", "set_preset_mode", (ds) => ({ preset_mode: ds.val })],
  wh_step: ["water_heater", "set_temperature", (ds) => ({ temperature: Number(ds.val) })],
  wh_mode: ["water_heater", "set_operation_mode", (ds) => ({ operation_mode: ds.mode })],
  cover_pos_preset: ["cover", "set_cover_position", (ds) => ({ position: Number(ds.pos) })],
  fan_osc: ["fan", "oscillate", (ds) => ({ oscillating: ds.cur !== "1" })],
  fan_dir: ["fan", "set_direction", (ds) => ({ direction: ds.dir })],
  fan_preset: ["fan", "set_preset_mode", (ds) => ({ preset_mode: ds.val })],
  hum_preset: ["humidifier", "set_humidity", (ds) => ({ humidity: Number(ds.val) })],
  hum_mode: ["humidifier", "set_mode", (ds) => ({ mode: ds.val })],
  vac_speed: ["vacuum", "set_fan_speed", (ds) => ({ fan_speed: ds.val })],
  mp_mute: ["media_player", "volume_mute", (ds) => ({ is_volume_muted: ds.cur !== "1" })],
};


export async function handleAction({ fn, el, ds, panel, WS }) {
  const isZh = isZhLang(panel._effLang && panel._effLang());
  const s = loc(panel._effLang && panel._effLang());
  const draft = lazyDraft(panel, "device");
  const renderDlg = () => (panel._renderDlg ? panel._renderDlg() : panel._render(1));
  const clearRtc = (eid) => {
    if (eid) stopHaWebRtc(`dlg:${eid}`, {}, panel); else stopAllHaWebRtc("dlg:", panel);
    draft.rtc_eid = ""; draft.rtc_state = ""; draft.rtc_err = "";
  };
  const actSpec = _ACT_SVC[fn];
  if (actSpec) return panel._hass.callService(actSpec[0], actSpec[1], { entity_id: ds.eid, ...actSpec[2](ds) });
  switch (fn) {
    case "tab": {
      stopAllHaWebRtc("dlg:", panel); draft.rtc_eid = "";
      for (const k of ["dev_clip_playing", "dev_clip_poster", "dev_clip_title", "dev_clip_did", "dev_clip_del_confirm"]) delete draft[k];
      panel._s.devTab = ds.tab || "control";
      const b = panel._dlg?.querySelector?.(".dlg-body"); if (b) b.scrollTop = 0;
      return renderDlg();
    }
    case "open_did":
      if (ds.did) {
        stopAllHaWebRtc("dlg:", panel); panel._s.lazyDraft.device = {}; panel._s.devDid = ds.did; panel._s.devTab = "";
        const b = panel._dlg?.querySelector?.(".dlg-body"); if (b) b.scrollTop = 0;
        const ts = panel._dlg?.querySelector?.(".dev-tabs"); if (ts) ts.scrollLeft = 0;
        return renderDlg();
      }
      return;
    case "ht_metric":
      draft.ht_metric = ["co2", "pm25", "tvoc", "pm10", "pm1", "temp", "hum", "both"].includes(ds.val) ? ds.val : "both";
      return renderDlg();
    case "ht_range":
      draft.ht_range = ["24h", "7d", "30d"].includes(ds.val) ? ds.val : "24h";
      return renderDlg();
    case "dev_log_range":
      draft.log_range = ds.val === "7d" ? "7d" : "24h";
      draft.log_all = false;
      return renderDlg();
    case "dev_log_refresh":
      _clearDevLogCache(ds.did || panel._s?.devDid || "");
      return renderDlg();
    case "dev_log_more":
      draft.log_all = !draft.log_all;
      return renderDlg();
    case "rtc_start": {
      const camEid = ds.eid || "";
      if (!camEid) return;
      stopAllHaWebRtc("dlg:", panel);
      delete draft.dev_clip_playing; delete draft.dev_clip_poster; delete draft.dev_clip_title; delete draft.dev_clip_did;
      const openDid = panel._s?.devDid;
      draft._did = openDid; draft.rtc_eid = camEid; draft.rtc_state = "connecting"; draft.rtc_err = "";
      renderDlg();
      startHaWebRtc(panel, camEid, () => {
        const v = panel._dlg?.querySelector?.("#uh-dlg-rtc-video");
        return v && v.dataset?.rtcEid === camEid ? v : null;
      }, (stName, errMsg) => {
        const curDraft = lazyDraft(panel, "device");
        if (panel._s?.devDid !== openDid || curDraft !== draft || curDraft.rtc_eid !== camEid) return;
        draft.rtc_state = stName; draft.rtc_err = errMsg || "";
        const curVid = panel._dlg?.querySelector?.("#uh-dlg-rtc-video");
        if (!curVid || curVid.dataset?.rtcEid !== camEid) return;
        const badge = curVid.closest?.(".mi-cam-wrap")?.querySelector?.(".mi-cam-badge");
        if (badge) {
          const txt = stName === "live" ? "" : (stName === "error" ? (errMsg || "Error") : s.cam_webrtc_connecting);
          badge.textContent = txt;
          badge.hidden = !txt;
        }
      }, `dlg:${camEid}`, { muted: draft.rtc_muted !== false });
      return;
    }
    case "rtc_stop": clearRtc(ds.eid || ""); return renderDlg();
    case "rtc_mute": {
      const camEid = ds.eid || draft.rtc_eid || "";
      draft.rtc_muted = !(draft.rtc_muted !== false);
      setHaWebRtcMuted(`dlg:${camEid}`, draft.rtc_muted, panel);
      if (el && panel._dlg?.contains?.(el) && el.lastChild?.nodeType === 3) {
        el.lastChild.nodeValue = draft.rtc_muted ? s.cam_unmute : s.cam_mute;
        panel._dlg._lastHtml = panel._dlg.innerHTML;
        return;
      }
      return renderDlg();
    }
    case "more_info":
      if (draft.rtc_eid && String(ds.eid || "").startsWith("camera.")) { clearRtc(); renderDlg(); }
      return openMoreInfo(panel, ds.eid);
    case "go_customizes":
      closeDlg(panel);
      if (ds.model) panel._s.lazyDraft.customizes = { ...(panel._s.lazyDraft.customizes || {}), model: ds.model, scope: "home" };
      return panel._go("customizes");
    case "go_keys": closeDlg(panel); return panel._go("keys");
    case "go_cam_archive": clearRtc(); closeDlg(panel); return openCameraArchive(panel, WS, ds.did ? { did: ds.did, tab: "clips" } : {});
    case "dev_clip_play": {
      const url = safeClipUrl(ds.url);
      if (!url) return;
      if (!isClipUrlFresh(url)) {
        delete draft.dev_clip_playing; delete draft.dev_clip_poster; delete draft.dev_clip_title; delete draft.dev_clip_did;
        bumpClipCacheVersion();
        return renderDlg();
      }
      clearRtc();
      delete draft.dev_clip_del_confirm;
      draft.dev_clip_did = String(ds.did || "");
      draft.dev_clip_playing = url;
      draft.dev_clip_poster = safeClipUrl(ds.poster);
      draft.dev_clip_title = String(ds.title || "");
      return renderDlg();
    }
    case "dev_clip_stop":
      delete draft.dev_clip_playing; delete draft.dev_clip_poster; delete draft.dev_clip_title; delete draft.dev_clip_did;
      return renderDlg();
    case "dev_clip_more":
      draft.clip_all = !draft.clip_all;
      return renderDlg();
    case "dev_clip_refresh":
      bumpClipCacheVersion();
      delete draft.dev_clip_del_confirm;
      return renderDlg();
    case "dev_clip_sync": {
      const targetDid = String(ds.did || "").trim();
      if (!targetDid) return;
      const busy = (panel._busy ||= new Set());
      const bKey = `clip:${targetDid}:sync`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      renderDlg();
      try {
        const res = await panel._ws("unihome/ecosystem_action", {
          protocol: "video",
          action: "archive_sync",
          config: { did: targetDid, filter_did: targetDid, limit: 24 },
        });
        bumpClipCacheVersion();
        _setDevClipsCache(targetDid, res?.clips || [], res?.device || null);
        if (res?.video && panel._s?.eco) panel._s.eco.video = res.video;
        const sc = Number(res?.saved || 0);
        panel._toast(isZh ? (sc > 0 ? `已归档 ${sc} 条新录像` : "同步完成，暂无新录像") : (sc > 0 ? `Archived ${sc} new clip(s)` : "Up to date"));
      } finally {
        busy.delete(bKey);
        renderDlg();
      }
      return;
    }
    case "dev_clip_del_arm":
      if (ds.did && ds.filename) draft.dev_clip_del_confirm = `${ds.did}:${ds.filename}`;
      return renderDlg();
    case "dev_clip_del": {
      const cDid = String(ds.did || "").trim();
      const cFn = String(ds.filename || "").trim();
      const fDid = String(ds.filterDid || cDid).trim();
      if (!cDid || !cFn) return;
      const busy = (panel._busy ||= new Set());
      const bKey = `clip:${fDid}:del`;
      if (busy.has(bKey)) return;
      delete draft.dev_clip_del_confirm;
      busy.add(bKey);
      renderDlg();
      try {
        const res = await panel._ws("unihome/ecosystem_action", {
          protocol: "video",
          action: "archive_delete",
          config: { did: cDid, filename: cFn, filter_did: fDid, limit: 24 },
        });
        if (draft.dev_clip_playing && String(draft.dev_clip_playing).includes(cFn)) {
          delete draft.dev_clip_playing; delete draft.dev_clip_poster; delete draft.dev_clip_title; delete draft.dev_clip_did;
        }
        bumpClipCacheVersion();
        _setDevClipsCache(fDid, res?.clips || [], res?.device || null);
        if (res?.video && panel._s?.eco) panel._s.eco.video = res.video;
        panel._toast(s.saved);
      } finally {
        busy.delete(bKey);
        renderDlg();
      }
      return;
    }
    case "copy_txt": return copyText(ds.txt || "", panel, s.copied);
    case "light_scene": {
      if (ds.fx) return panel._hass.callService("light", "turn_on", { entity_id: ds.eid, effect: ds.fx });
      const args = { entity_id: ds.eid, brightness_pct: Number(ds.br) };
      if (ds.k) args.color_temp_kelvin = Number(ds.k);
      return panel._hass.callService("light", "turn_on", args);
    }
    case "cam_refresh": {
      if (!ds.eid || draft.cam_busy) return;
      draft.cam_busy = true;
      draft.cam_err = false;
      panel._render();
      try {
        const res = await panel._ws("unihome/ecosystem_action", {
          protocol: "video",
          action: "refresh_still",
          config: { entity_id: ds.eid },
        });
        if (res && res.has_image === false) {
          draft.cam_err = true;
          panel._toast(isZh ? "暂无抓拍画面，可直接点击实况直通观看" : "No snapshot available; use Live WebRTC");
        } else {
          draft.cam_err = false;
          draft.cam_ts = Date.now();
        }
      } catch (err) {
        draft.cam_err = true;
        panel._toast?.(err?.message || (isZh ? "刷新抓拍失败" : "Failed to refresh snapshot"));
        throw err;
      } finally {
        draft.cam_busy = false;
        panel._render();
      }
      return;
    }
    case "alarm_set": {
      const args = { entity_id: ds.eid };
      if (draft.alarm_code) args.code = String(draft.alarm_code);
      return panel._hass.callService("alarm_control_panel", ds.svc, args);
    }
    case "sw_all": {
      const eids = String(ds.eids || "").split(",").filter(Boolean);
      return eids.length ? panel._hass.callService("switch", ds.svc, { entity_id: eids }) : undefined;
    }
    case "text_set": return panel._hass.callService("text", "set_value", { entity_id: ds.eid, value: String(draft[`txt_${ds.key}`] ?? "") });
    case "notify_send": {
      const msg = String(draft[`ntf_${ds.key}`] ?? "").trim();
      if (!msg) return;
      if (ds.eid) {
        await panel._hass.callService("notify", "send_message", { entity_id: ds.eid, message: msg });
      } else if (ds.did && ds.siid != null && ds.aiid != null) {
        await panel._hass.callService("unihome", "call_action", { did: ds.did, siid: Number(ds.siid), aiid: Number(ds.aiid), params: [msg] });
      } else {
        return;
      }
      draft[`ntf_${ds.key}`] = "";
      panel._toast(isZh ? `已触发：${msg}` : `Sent: ${msg}`);
      return renderDlg();
    }
    case "enable_ent":
      if (!ds.eid) return;
      await panel._ws("config/entity_registry/update", { entity_id: ds.eid, disabled_by: null });
      for (const dv of panel._s.devices || []) {
        const ent = (dv.entities || []).find((e) => e.entity_id === ds.eid);
        if (ent) ent.disabled = false;
      }
      panel._toast(s.enabled_ok);
      return panel._render();
    case "save_general": {
      const busy = (panel._busy ||= new Set());
      const bKey = `save_general:${ds.did || ""}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const dev = (panel._s.devices || []).find((x) => x.did === ds.did);
        const newName = String(draft.edit_name !== undefined ? draft.edit_name : (dev ? dev.name : "")).trim();
        let newRoom = String(draft.edit_room !== undefined ? draft.edit_room : (dev ? dev.room || "" : "")).trim();
        const allKnownHomes = _collectHomeRoomCatalog(panel).homes;
        let parsedHome = "";
        if (newRoom) {
          for (const kh of allKnownHomes) {
            for (const sep of [" - ", " · "]) {
              const pfx = `${kh}${sep}`;
              if (newRoom.startsWith(pfx)) {
                parsedHome = kh;
                newRoom = newRoom.slice(pfx.length).trim();
                break;
              }
            }
            if (parsedHome) break;
          }
        }
        const hasHomeEdit = draft.edit_home !== undefined;
        const editHome = hasHomeEdit ? String(draft.edit_home || "").trim() : undefined;
        const prevHome = String((dev && dev.home) || "").trim();
        if (dev && (dev.ha_entity_card || dev.protocol === "ha_entity")) {
          const eid = String(dev.ha_entity_id || String(ds.did || "").replace(/^ha_ent:/, "")).trim().toLowerCase();
          const nextHome = parsedHome || (hasHomeEdit ? editHome : prevHome);
          const prevRev = panel?._devRev | 0;
          const res = await panel._ws("unihome/ha_entity_card_save", {
            entity_id: eid,
            name: newName,
            room: newRoom,
            home: String(nextHome || "").trim(),
          });
          await _applyLightGroupSync(panel, res, res?.device || null, prevRev);
          delete draft.edit_name;
          delete draft.edit_room;
          delete draft.edit_home;
          panel._toast(s.gen_saved);
          return panel._render();
        }
        const applyLocalRooms = () => {
          panel._leafC?.delete(dev);
          panel._invalidateDevs?.();
          const rooms = new Set();
          for (const x of panel._devs || panel._s.devices || []) if (x.room) rooms.add(x.room);
          panel._s.rooms = [...rooms].sort();
        };
        const didLow = String(ds.did || "").toLowerCase();
        const devs = await panel._ws("config/device_registry/list");
        const haDev = (Array.isArray(devs) ? devs : []).find((x) => (dev && dev.ha_device_id && x.id === dev.ha_device_id) || (Array.isArray(x.identifiers) && x.identifiers.some((id) => id[0] === "unihome" && (id[1] === ds.did || String(id[1] || "").toLowerCase() === didLow))));
        if (haDev) {
          let areaId = null;
          if (newRoom) {
            const areas = await panel._ws("config/area_registry/list");
            let area = (Array.isArray(areas) ? areas : []).find((a) => String(a.name || "").trim() === newRoom);
            if (!area) area = await panel._ws("config/area_registry/create", { name: newRoom });
            areaId = area && area.area_id ? area.area_id : null;
          }
          await panel._ws("config/device_registry/update", { device_id: haDev.id, name_by_user: newName || null, area_id: areaId });
          if (dev) {
            if (newName) dev.name = newName;
            dev.room = newRoom || null;
            delete draft.edit_name;
            delete draft.edit_room;
            applyLocalRooms();
          }
        }
        const explicitHome = parsedHome || (hasHomeEdit ? editHome : undefined);
        let nextHome = explicitHome !== undefined ? explicitHome : prevHome;
        const { matched: roomMatched, allHomes } = _roomHomeCandidates(panel, newRoom);
        if (!nextHome && newRoom) {
          if (roomMatched.length === 1) nextHome = roomMatched[0];
          else if (roomMatched.length === 0 && allHomes.length === 1) nextHome = allHomes[0];
          else if (roomMatched.length > 1 && panel?._s?.home && panel._s.home !== "-" && roomMatched.includes(panel._s.home)) {
            nextHome = panel._s.home;
          }
        }
        if ((explicitHome !== undefined && explicitHome !== prevHome) || (nextHome && nextHome !== prevHome)) {
          const hRes = await panel._ws("unihome/device_home_set", { did: ds.did, home: nextHome, room: newRoom || null });
          if (hRes && Object.prototype.hasOwnProperty.call(hRes, "home")) nextHome = String(hRes.home || "").trim();
        }
        if (dev) {
          if (newName) dev.name = newName;
          dev.room = newRoom || null;
          if (nextHome) dev.home = nextHome;
          else delete dev.home;
          delete draft.edit_name;
          delete draft.edit_room;
          delete draft.edit_home;
          applyLocalRooms();
          if (panel._s && panel._s.home === "-" && dev.home && !(panel._devs || panel._s.devices || []).some((x) => !x.home)) {
            panel._s.home = dev.home;
          }
        }
        panel._toast(!nextHome && newRoom && allHomes.length > 1 && roomMatched.length > 1 ? s.home_ambig_hint : s.gen_saved);
        return panel._render();
      } finally {
        busy.delete(bKey);
      }
    }
    case "miot_toggle": {
      const busy = (panel._busy ||= new Set());
      const bKey = `miot:${ds.did || ""}:${ds.siid || ""}:${ds.piid || ""}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const next = ds.cur !== "1";
        await panel._hass.callService("unihome", "set_property", { did: ds.did, siid: Number(ds.siid), piid: Number(ds.piid), value: next });
        setMiotCurVal(panel, ds.did, ds.siid, ds.piid, next);
        panel._toast(s.saved);
        return panel._render();
      } finally {
        busy.delete(bKey);
      }
    }
    case "g2h_ir_toggle": {
      const sid = String(ds.sid || "").trim();
      const busy = (panel._busy ||= new Set());
      const bKey = `g2h_ir:${ds.did || ""}:${sid}`;
      if (busy.has(bKey)) return;
      busy.add(bKey);
      try {
        const next = ds.cur !== "1";
        const res = await panel._ws("unihome/ecosystem_action", {
          protocol: "video",
          action: "g2h_ir_led",
          config: { id: sid, enabled: next },
        });
        const irOn = res && typeof res.ir_on === "boolean" ? res.ir_on : next;
        const irState = irOn ? "on" : "off";
        for (const list of [panel._devs, panel._s?.devices]) {
          if (!Array.isArray(list)) continue;
          const dev = list.find((d) => d && d.did === ds.did);
          const ent = dev?.entities?.find((e) => e && e.key === "ir_led");
          if (ent) { ent.cur_val = irState; ent.state = irState; }
        }
        if (res && res.video && panel._s) {
          if (!panel._s.eco) panel._s.eco = {};
          panel._s.eco.video = res.video;
        }
        panel._toast(`${s.cam_ir} · ${irOn ? s.power_on : s.power_off}`);
        return renderDlg();
      } finally {
        busy.delete(bKey);
      }
    }
    case "miot_action":
      await panel._hass.callService("unihome", "call_action", { did: ds.did, siid: Number(ds.siid), aiid: Number(ds.aiid), params: [] });
      return panel._toast(s.sent);
    case "spk_send":
      await panel._hass.callService("unihome", "intelligent_speaker", { did: ds.did, text: String(draft.spk_text || "").trim(), mode: draft.spk_mode || "play", silent: !!draft.spk_silent });
      return panel._toast(s.speaker_ok);
    case "spk_copy_yaml": {
      const didStr = String(ds.did || "").replace(/["\\\r\n]/g, "").trim();
      const suffix = (didStr.replace(/[^a-zA-Z0-9]+/g, "").slice(-6) || "speaker").toLowerCase();
      const spkName = String(ds.name || didStr || "XiaoAI").replace(/["\\\r\n]/g, " ").trim();
      const helperId = `xiaoai_tts_${suffix}`;
      const scriptId = `xiaoai_tts_speak_${suffix}`;
      const yaml = [
        "# 1) 添加到 configuration.yaml（然后重启或在「开发者工具 -> YAML」重载）",
        "input_text:",
        `  ${helperId}:`,
        `    name: "${spkName} 播报内容"`,
        "    max: 255",
        "",
        "script:",
        `  ${scriptId}:`,
        `    alias: "${spkName} 语音播报"`,
        "    sequence:",
        "      - action: unihome.intelligent_speaker",
        "        data:",
        `          did: "${didStr}"`,
        "          mode: play",
        `          text: "{{ states('input_text.${helperId}') }}"`,
        "      - action: input_text.set_value",
        "        target:",
        `          entity_id: input_text.${helperId}`,
        '        data:',
        '          value: ""',
        "",
        "# 2) 仪表盘卡片 YAML（添加卡片 -> 手动输入代码）",
        "# type: entities",
        `# title: ${spkName}`,
        "# entities:",
        `#   - entity: input_text.${helperId}`,
        `#     name: 播报文字`,
        `#   - entity: script.${scriptId}`,
        `#     name: 立即播报`,
      ].join("\n");
      await copyText(yaml, panel, s.speaker_yaml_copied);
      return undefined;
    }
    case "raw_get": case "raw_set": case "raw_act": {
      const siid = Number(draft.raw_siid ?? 2), num2 = Number(draft.raw_piid ?? 1);
      const p = fn === "raw_get" ? null : parseJsonOrPrim(draft.raw_val);
      const [svc, payload, toastMsg] = fn === "raw_get"
        ? ["get_property", { did: ds.did, siid, piid: num2 }, ""]
        : fn === "raw_set"
          ? ["set_property", { did: ds.did, siid, piid: num2, value: p }, s.saved]
          : ["call_action", { did: ds.did, siid, aiid: num2, params: Array.isArray(p) ? p : (draft.raw_val ? [p] : []) }, s.sent];
      const r = await panel._hass.callService("unihome", svc, payload, undefined, true, true);
      draft.raw_out = JSON.stringify(r?.response ?? r ?? (fn === "raw_get" ? {} : { ok: true }), null, 2);
      if (toastMsg) panel._toast(toastMsg);
      return renderDlg();
    }
    default:
      return handlePrefsAndLgAction({ fn, el, ds, panel, WS, isZh, s, draft, renderDlg });
  }
}
