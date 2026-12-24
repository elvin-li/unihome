// Ecosystems tab navigation, proactive diagnostics, router WAN, and video/camera actions.
import { arcDraftKey, areClipUrlsFresh, bannerHtml, bumpClipCacheVersion, busyCall, COMMON_STATE_ZH, copyText, detailsBox, detailsCss, dotPill, draftOr, esc as _esc, fieldHtml, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtFloat, fmtIsoFinishTime, fmtOptionLabel, fmtScaledValUnit, fmtUnit, fmtUptime, getClipCacheVersion, handleRouterBleAction, hasValState, isClipUrlFresh, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, openCameraArchive, openMoreInfo, opt, pickLocale, safeClipUrl, safeHrefUrl, safeImgSrc, safeSvgImg, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, swRow, syncHaWebRtcVideo, useCss } from "./view-utils.js";
import { ECO_STATE_ZH, L, MB_DOMAINS, PROTO_ICONS, PROTO_ORDER, ecoPillCls, fmtEcoState, loc } from "./ecosystems-view-i18n.js";
import { LAN_BRAND_META, LAN_BRAND_ORDER } from "./ecosystems-view-protocols.js";

export const UNHANDLED = Symbol("ECO_UNHANDLED");

export async function handleEcoMediaAction({ fn, el, ds, panel, WS, s, d, eco, locStr, ecoWs }) {
  if (fn === "proactive_diag_run") {
    return busyCall(panel, "proactive_diag", async () => {
      const cmd = (WS && WS.PROACTIVE_DIAGNOSTICS) || "unihome/proactive_diagnostics";
      const r = await panel._ws(cmd, {});
      if (r) {
        d.proactive_diag = r;
        eco.proactive_diag = r;
      }
    });
  }
  if (fn === "lan_wiz_open") {
    d.wiz_open = true;
    d.wiz_step = 1;
    d.lb_brand = LAN_BRAND_ORDER.includes(d.lb_brand) ? d.lb_brand : "gree";
    d.lb_port = d.lb_port || ((LAN_BRAND_META[d.lb_brand] && LAN_BRAND_META[d.lb_brand].port) || 7000);
    delete d.lan_probe;
    return panel._render();
  }
  if (fn === "lan_wiz_close") {
    d.wiz_open = false;
    return panel._render();
  }
  if (fn === "lan_wiz_pick") {
    const b = (ds && ds.brand) || "gree";
    d.lb_brand = b;
    d.lb_port = (LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000;
    delete d.lan_probe;
    return panel._render();
  }
  if (fn === "lan_wiz_step") {
    d.wiz_step = Math.max(1, Math.min(3, parseInt((ds && ds.step) || 1, 10) || 1));
    return panel._render();
  }

  if (fn === "rw_refresh") {
    return busyCall(panel, "router_wan", async () => {
      const cmd = (WS && WS.ROUTER_WAN_STATUS) || "unihome/router_wan_status";
      const r = await panel._ws(cmd, {});
      if (r) {
        d.router_wan_status = r;
        eco.router_wan = r;
      }
    });
  }
  if (fn === "rw_save_adopt") {
    return busyCall(panel, "router_wan", async () => {
      const curRw = d.router_wan_status || eco.router_wan || {};
      const enabled = d.rw_enabled !== undefined ? !!d.rw_enabled : !!curRw.enabled;
      const host = d.rw_host !== undefined ? String(d.rw_host).trim() : String(curRw.host || "").trim();
      const cmd = (WS && WS.ROUTER_WAN_ADOPT) || "unihome/router_wan_adopt";
      const r = await panel._ws(cmd, { enabled, host, adopt: true });
      if (r) {
        d.router_wan_status = r;
        d.rw_res = r;
        eco.router_wan = r;
        delete d.rw_enabled;
        delete d.rw_host;
        panel._toast?.(panel.t?.saved || "Saved");
      }
    });
  }

  if (fn === "eco_tab") {
    const nextTab = (ds && ds.tab) || "";
    const prevTab = s.ecoTab || "";
    if (nextTab !== prevTab) {
      const keep = (k) => !nextTab || nextTab === k;
      if (!keep("bridge") && !keep("esphome")) {
        for (const k of [
          "mesh_proxies", "mesh_test", "mesh_res", "mp_psk", "mesh_join_res", "mesh_heal_res", "mesh_cands",
          "router_ble_proxies", "rb_probe_res", "rb_pass",
        ]) delete d[k];
      }
      if (!keep("bridge")) {
        for (const k of [
          "mb_probe", "mb_quick", "mb_preview", "mb_export", "mb_detect",
          "mb_bridges", "bridge_overview", "hk_sheet", "mb_sync_res",
          "br_expose_res", "hk_reset_res", "mb_auth_token",
        ]) delete d[k];
        if (s.lazyDraft?.smartcore) {
          delete s.lazyDraft.smartcore.g_key;
          delete s.lazyDraft.smartcore.g_show_key;
        }
      }
      if (!keep("lan_brands")) {
        for (const k of ["lan_scan", "lan_probe", "lb_token", "lb_key", "lb_pass"]) delete d[k];
      }
      if (!keep("appliances")) {
        for (const k of [
          "hc_profile_raw", "hc_oauth_code", "hc_oauth_url", "hc_state", "hc_res",
          "haier_disc", "haier_pass", "haier_rtok", "haier_atok", "h_key",
        ]) delete d[k];
        s.haierProbe = null;
      }
      if (!keep("cameras")) {
        stopAllHaWebRtc("eco:", panel);
        if (panel._xmQrTimer) { clearInterval(panel._xmQrTimer); panel._xmQrTimer = 0; }
        delete d.xm_login_id; delete d.xm_qr_img; delete d.xm_login_url; delete d.xm_expires_in;
        delete d.eco_rtc_eid; delete d.eco_rtc_st; delete d.eco_rtc_err;
        delete d.vid_arc_playing; delete d.vid_arc_poster; delete d.vid_arc_play_title; delete d.vid_arc_del_confirm;
      }
      if (!keep("protocols")) {
        delete d.aqara_password;
        s.protoProbe = {};
      }
      s.ecoTab = nextTab;
    }
    if (nextTab === "bridge" && !d.curator_rm && !d.curator_auto_loaded && typeof panel._ws === "function") {
      d.curator_auto_loaded = true;
      panel._ws((WS && WS.ROOM_MAPPING_GET) || "unihome/room_mapping_get")
        .then((res) => {
          if (res) {
            d.curator_rm = res;
            d.cur_gg_lang = (res && res.google_room_lang) || d.cur_gg_lang || "detected";
            panel._render();
          }
        })
        .catch(() => {});
    }
    return panel._render();
  }
  if (fn === "open_entity") {
    const eid = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (d.eco_rtc_eid && eid.startsWith("camera.")) {
      stopAllHaWebRtc("eco:", panel);
      d.eco_rtc_eid = "";
      d.eco_rtc_st = "";
      d.eco_rtc_err = "";
      panel._render();
    }
    return openMoreInfo(panel, eid);
  }
  if (fn === "vid_rtc_start") {
    const eid = (ds && ds.eid) || "";
    if (!eid) return;
    stopAllHaWebRtc("eco:", panel);
    delete d.vid_arc_playing; delete d.vid_arc_poster; delete d.vid_arc_play_title;
    d.eco_rtc_eid = eid;
    d.eco_rtc_st = "connecting";
    d.eco_rtc_err = "";
    panel._render();
    startHaWebRtc(
      panel,
      eid,
      () => panel.shadowRoot?.querySelector?.("#uh-eco-rtc-video"),
      (stName, errMsg) => {
        if (d.eco_rtc_eid !== eid) return;
        d.eco_rtc_st = stName;
        d.eco_rtc_err = errMsg || "";
        const curVid = panel.shadowRoot?.querySelector?.("#uh-eco-rtc-video");
        const pill = curVid?.parentElement?.querySelector?.(".pill");
        if (pill) {
          const zh = isZhLang(panel._effLang?.());
          const txt = stName === "live" ? "" : (stName === "error" ? (errMsg || "Error") : (zh ? "WebRTC 连接中…" : "Connecting WebRTC…"));
          pill.textContent = txt;
          pill.hidden = !txt;
          if (pill.style) pill.style.display = txt ? "" : "none";
        }
      },
      `eco:${eid}`,
    );
    return;
  }
  if (fn === "vid_rtc_stop") {
    const eid = (ds && ds.eid) || d.eco_rtc_eid || "";
    stopHaWebRtc(`eco:${eid}`, {}, panel);
    d.eco_rtc_eid = ""; d.eco_rtc_st = ""; d.eco_rtc_err = "";
    return panel._render();
  }
  if (fn === "vid_toggle_xm") {
    d.vid_xm_open = !d.vid_xm_open;
    return panel._render();
  }
  if (fn === "vid_toggle_add") {
    d.vid_add_open = !d.vid_add_open;
    return panel._render();
  }
  if (fn === "vid_toggle_archive") {
    d.vid_archive_open = !d.vid_archive_open;
    const curVer = getClipCacheVersion();
    const fDid = String(d.vid_arc_filter_did || "").trim();
    const clipsFresh = areClipUrlsFresh(d.vid_arc_clips);
    if (d.vid_archive_open && (!Array.isArray(d.vid_arc_clips) || !clipsFresh || d.vid_arc_loaded_did !== fDid || d.vid_arc_loaded_ver !== curVer)) {
      if (!clipsFresh || d.vid_arc_loaded_did !== fDid) d.vid_arc_clips = null;
      panel._render();
      return busyCall(panel, "vid:vid_arc_list", async () => {
        const cfg = { limit: 60 };
        if (fDid) cfg.filter_did = fDid;
        const r = await ecoWs("video", "archive_list", { config: cfg });
        if (r && Array.isArray(r.clips)) {
          d.vid_arc_clips = r.clips;
          d.vid_arc_loaded_did = fDid;
          d.vid_arc_loaded_ver = getClipCacheVersion();
        }
      });
    }
    return panel._render();
  }
  if (fn === "vid_open_cam_arc") {
    const did = String((ds && ds.did) || "").trim();
    if (!did) return;
    delete d.vid_arc_del_confirm;
    openCameraArchive(panel, WS, { did, tab: "clips" });
    return panel._render();
  }
  if (fn === "vid_arc_tab") {
    const tab = String((ds && ds.tab) || "clips");
    d.vid_arc_tab = tab === "settings" ? "settings" : "clips";
    delete d.vid_arc_del_confirm;
    if (d.vid_arc_tab === "clips" && d.vid_archive_open && (!Array.isArray(d.vid_arc_clips) || !areClipUrlsFresh(d.vid_arc_clips))) {
      d.vid_arc_clips = null;
      panel._render();
      const fDid = String(d.vid_arc_filter_did || "").trim();
      return busyCall(panel, "vid:vid_arc_list", async () => {
        const cfg = { limit: 60 };
        if (fDid) cfg.filter_did = fDid;
        const r = await ecoWs("video", "archive_list", { config: cfg });
        if (r && Array.isArray(r.clips)) {
          d.vid_arc_clips = r.clips;
          d.vid_arc_loaded_did = fDid;
          d.vid_arc_loaded_ver = getClipCacheVersion();
        }
      });
    }
    return panel._render();
  }
  if (fn === "vid_arc_mode") {
    const mode = String((ds && ds.mode) || "") === "selected" ? "selected" : "all";
    d.vid_arc_mode = mode;
    if (mode === "selected" && !Array.isArray(d.vid_arc_devices)) {
      const arcCfg = (eco.video && eco.video.archive && eco.video.archive.config) || {};
      const eligibleList = (eco.video && eco.video.archive && Array.isArray(eco.video.archive.eligible_devices)) ? eco.video.archive.eligible_devices : [];
      const curDevs = Array.isArray(arcCfg.devices) ? arcCfg.devices : [];
      d.vid_arc_devices = curDevs.length ? [...curDevs] : eligibleList.map((x) => x.did);
    }
    return panel._render();
  }
  if (fn === "vid_arc_filter") {
    const fDid = String((ds && ds.did) || "").trim();
    d.vid_arc_filter_did = fDid;
    d.vid_arc_clips = null;
    delete d.vid_arc_del_confirm;
    delete d.vid_arc_err;
    panel._render();
    return busyCall(panel, "vid:vid_arc_list", async () => {
      const cfg = { limit: 60 };
      if (fDid) cfg.filter_did = fDid;
      const r = await ecoWs("video", "archive_list", { config: cfg });
      if (r && Array.isArray(r.clips)) {
        d.vid_arc_clips = r.clips;
        d.vid_arc_loaded_did = fDid;
        d.vid_arc_loaded_ver = getClipCacheVersion();
      }
    });
  }
  if (fn === "vid_arc_dev") {
    const did = String((ds && ds.did) || "").trim();
    if (!did) return;
    const arcCfg = (eco.video && eco.video.archive && eco.video.archive.config) || {};
    const curMode = String(d.vid_arc_mode || arcCfg.selection_mode || ((Array.isArray(arcCfg.devices) && arcCfg.devices.length) ? "selected" : "all"));
    const eligibleList = (eco.video && eco.video.archive && Array.isArray(eco.video.archive.eligible_devices)) ? eco.video.archive.eligible_devices : [];
    const base = Array.isArray(d.vid_arc_devices)
      ? [...d.vid_arc_devices]
      : (curMode === "all"
        ? eligibleList.map((x) => x.did)
        : [...(Array.isArray(arcCfg.devices) ? arcCfg.devices : [])]);
    if (curMode === "all") d.vid_arc_mode = "selected";
    const idx = base.indexOf(did);
    if (idx >= 0) base.splice(idx, 1);
    else base.push(did);
    d.vid_arc_devices = base;
    return panel._render();
  }
  if (fn === "vid_arc_del_arm") {
    const cDid = String((ds && ds.did) || "").trim();
    const cFn = String((ds && ds.filename) || "").trim();
    if (!cDid || !cFn) return;
    d.vid_arc_del_confirm = `${cDid}:${cFn}`;
    return panel._render();
  }
  if (fn === "vid_arc_play") {
    const url = safeClipUrl(ds && ds.url);
    if (!url) return;
    if (!isClipUrlFresh(url)) {
      d.vid_arc_clips = null;
      delete d.vid_arc_playing; delete d.vid_arc_poster; delete d.vid_arc_play_title;
      panel._render();
      const fDid = String(d.vid_arc_filter_did || "").trim();
      return busyCall(panel, "vid:vid_arc_list", async () => {
        const cfg = { limit: 60 };
        if (fDid) cfg.filter_did = fDid;
        const r = await ecoWs("video", "archive_list", { config: cfg });
        if (r && Array.isArray(r.clips)) {
          d.vid_arc_clips = r.clips;
          d.vid_arc_loaded_did = fDid;
          d.vid_arc_loaded_ver = getClipCacheVersion();
        }
      });
    }
    delete d.vid_arc_del_confirm;
    if (d.eco_rtc_eid) {
      stopAllHaWebRtc("eco:", panel);
      delete d.eco_rtc_eid; delete d.eco_rtc_st; delete d.eco_rtc_err;
    }
    d.vid_arc_playing = url;
    d.vid_arc_poster = safeClipUrl(ds && ds.poster);
    d.vid_arc_play_title = String((ds && ds.title) || "");
    return panel._render();
  }
  if (fn === "vid_arc_stop") {
    delete d.vid_arc_playing; delete d.vid_arc_poster; delete d.vid_arc_play_title;
    return panel._render();
  }
  if (fn === "vid_preset") {
    const p = (el && el.value) || d.vid_new_preset || "custom";
    const map = {
      ezviz: [554, "/Streaming/Channels/101", "admin", "EZVIZ"],
      tplink: [554, "/stream1", "", "TP-Link"],
      dahua: [554, "/cam/realmonitor?channel=1&subtype=0", "admin", "Dahua"],
      custom: [554, "/stream1", "", "RTSP"],
    };
    const [port, path, user, brand] = map[p] || map.custom;
    d.vid_new_preset = p; d.vid_new_port = port; d.vid_new_path = path; d.vid_new_user = user; d.vid_new_brand = brand;
    return panel._render();
  }
  const stopXmQrPoll = () => {
    if (panel._xmQrTimer) {
      clearInterval(panel._xmQrTimer);
      panel._xmQrTimer = null;
    }
  };
  const startXmQrPoll = () => {
    stopXmQrPoll();
    const maxDeadline = Date.now() + 600_000;
    let deadline = Math.min(maxDeadline, Date.now() + Math.max(30, Number(d.xm_expires_in) || 240) * 1000);
    let errCount = 0;
    const leftCamTab = () => !!(s.ecoTab && s.ecoTab !== "cameras");
    const dropXmQrState = () => {
      delete d.xm_qr_img; delete d.xm_login_id; delete d.xm_login_url; delete d.xm_expires_in;
    };
    panel._xmQrTimer = setInterval(async () => {
      if (panel._dc || panel.isConnected === false || leftCamTab() || !d.xm_login_id || panel._xmQrPolling) {
        if (!d.xm_login_id || panel._dc || panel.isConnected === false || leftCamTab()) {
          stopXmQrPoll();
          if (leftCamTab()) dropXmQrState();
        }
        return;
      }
      if (Date.now() > deadline) {
        stopXmQrPoll();
        dropXmQrState();
        d.xm_qr_err = panel._zh ? "二维码已过期，请重新生成" : "QR code expired";
        panel._render(1);
        return;
      }
      panel._xmQrPolling = true;
      try {
        const pr = await ecoWs("video", "xm_qr_poll", { config: { login_id: d.xm_login_id } });
        if (panel._dc || panel.isConnected === false || leftCamTab() || !d.xm_login_id) {
          stopXmQrPoll();
          if (leftCamTab()) dropXmQrState();
          return;
        }
        errCount = 0;
        if (pr && pr.video) eco.video = pr.video;
        if (pr && pr.status === "pending") {
          if (pr.expires_in) {
            d.xm_expires_in = pr.expires_in;
            deadline = Math.min(maxDeadline, Date.now() + Math.max(10, Number(pr.expires_in)) * 1000);
          }
          panel._render(1);
        } else if (pr && pr.status === "confirmed") {
          stopXmQrPoll();
          delete d.xm_qr_img; delete d.xm_login_id; delete d.xm_login_url; delete d.xm_qr_err; delete d.xm_expires_in;
          panel._toast(panel.t.saved);
          panel._render(1);
        } else if (pr && (pr.status === "expired" || pr.status === "error" || pr.ok === false)) {
          stopXmQrPoll();
          dropXmQrState();
          d.xm_qr_err = pr.error || (panel._zh ? "二维码已过期，请重新生成" : "QR code expired");
          panel._render(1);
        }
      } catch (err) {
        if (panel._dc || panel.isConnected === false || leftCamTab() || !d.xm_login_id) {
          stopXmQrPoll();
          if (leftCamTab()) dropXmQrState();
          return;
        }
        errCount += 1;
        if (errCount >= 5) {
          stopXmQrPoll();
          delete d.xm_qr_img; delete d.xm_login_id; delete d.xm_login_url; delete d.xm_expires_in;
          d.xm_qr_err = (err && err.message) || (panel._zh ? "扫码轮询多次失败，请重新生成" : "QR poll failed repeatedly, please retry");
          panel._render(1);
        }
      } finally {
        panel._xmQrPolling = false;
      }
    }, 2500);
  };
  if (fn === "vid_scan" || fn === "vid_hibernate" || fn === "vid_xm_qr" || fn === "vid_xm_poll" || fn === "vid_xm_pwd_login" || fn === "vid_xm_verify_2fa" || fn === "vid_xm_logout" || fn === "vid_g2h_enable" || fn === "vid_g2h_restore" || fn === "vid_probe_src" || fn === "vid_save_src" || fn === "vid_disable_src" || fn === "vid_add_custom" || fn === "vid_arc_save" || fn === "vid_arc_sync" || fn === "vid_arc_list" || fn === "vid_arc_del") {
    const sid = (ds && ds.sid) || "";
    const srcList = (eco.video && Array.isArray(eco.video.sources)) ? eco.video.sources : [];
    const curSrc = srcList.find((x) => x.id === sid) || {};
    return busyCall(panel, `vid:${sid || fn}`, async () => {
      let act = "hibernate";
      let cfg = {};
      if (fn === "vid_scan") {
        act = "scan";
      } else if (fn === "vid_xm_qr") {
        act = "xm_qr_start";
      } else if (fn === "vid_xm_poll") {
        act = "xm_qr_poll";
        cfg = { login_id: d.xm_login_id || "" };
      } else if (fn === "vid_xm_pwd_login") {
        act = "xm_pwd_login";
        cfg = { username: (d.vid_xm_user || "").trim(), password: d.vid_xm_pass || "" };
      } else if (fn === "vid_xm_verify_2fa") {
        act = "xm_verify_2fa";
        cfg = { verify_id: d.xm_verify_id || "", code: (d.vid_xm_2fa_code || "").trim() };
      } else if (fn === "vid_xm_logout") {
        act = "xm_logout";
        stopXmQrPoll();
      } else if (fn === "vid_g2h_enable" || fn === "vid_g2h_restore") {
        act = fn === "vid_g2h_enable" ? "g2h_enable" : "g2h_restore";
        cfg = {
          id: sid,
          host: curSrc.host,
          path: d[`vid_path_${sid}`] || curSrc.path || "/14",
          name: (d[`vid_name_${sid}`] !== undefined ? d[`vid_name_${sid}`] : (curSrc.name || "")).trim(),
          room: (d[`vid_room_${sid}`] !== undefined ? d[`vid_room_${sid}`] : (curSrc.room || "")).trim(),
        };
      } else if (fn === "vid_disable_src") {
        act = "save_source";
        cfg = { ...curSrc, id: sid, keep_password: true, enabled: false };
      } else if (fn === "vid_probe_src" || fn === "vid_save_src") {
        act = fn === "vid_probe_src" ? "probe_source" : "save_source";
        cfg = {
          ...curSrc,
          id: sid,
          name: (d[`vid_name_${sid}`] !== undefined ? d[`vid_name_${sid}`] : (curSrc.name || "")).trim() || curSrc.name || sid,
          room: (d[`vid_room_${sid}`] !== undefined ? d[`vid_room_${sid}`] : (curSrc.room || "")).trim(),
          path: d[`vid_path_${sid}`] !== undefined ? d[`vid_path_${sid}`] : curSrc.path,
          username: d[`vid_u_${sid}`] !== undefined ? d[`vid_u_${sid}`] : (curSrc.username || ""),
          password: d[`vid_p_${sid}`] || "",
          keep_password: !d[`vid_p_${sid}`],
          enabled: true,
        };
      } else if (fn === "vid_arc_save") {
        act = "archive_save";
        const arcCfg = (eco.video && eco.video.archive && eco.video.archive.config) || {};
        const eligibleList = (eco.video && eco.video.archive && Array.isArray(eco.video.archive.eligible_devices)) ? eco.video.archive.eligible_devices : [];
        const cfgOverrides = (arcCfg.device_overrides && typeof arcCfg.device_overrides === "object") ? arcCfg.device_overrides : {};
        const maxMb = parseInt(d.vid_arc_max_mb ?? arcCfg.max_mb ?? 2048, 10);
        const maxDays = parseInt(d.vid_arc_max_days ?? arcCfg.max_days ?? 30, 10);
        const maxFiles = parseInt(d.vid_arc_max_files ?? arcCfg.max_files ?? 0, 10);
        const pollS = parseInt(d.vid_arc_poll_s ?? arcCfg.poll_interval_s ?? 300, 10);
        if (!Number.isFinite(maxMb) || maxMb < 50 || maxMb > 1048576) {
          d.vid_arc_err = panel._zh ? "容量上限需在 50 至 1048576 MB 之间" : "Capacity cap must be between 50 and 1048576 MB";
          return;
        }
        if (!Number.isFinite(maxDays) || maxDays < 0 || maxDays > 3650) {
          d.vid_arc_err = panel._zh ? "保留天数需在 0 至 3650 之间" : "Retention days must be between 0 and 3650";
          return;
        }
        if (!Number.isFinite(maxFiles) || maxFiles < 0 || maxFiles > 100000) {
          d.vid_arc_err = panel._zh ? "最大条数需在 0 至 100000 之间" : "Max clips must be between 0 and 100000";
          return;
        }
        const devOverrides = { ...cfgOverrides };
        for (const dev of eligibleList) {
          const dk = arcDraftKey(dev.did);
          const sv = cfgOverrides[dev.did] || {};
          const rawMb = d[`vid_arc_ov_${dk}_mb`] !== undefined ? d[`vid_arc_ov_${dk}_mb`] : (sv.max_mb ?? "");
          const rawDays = d[`vid_arc_ov_${dk}_days`] !== undefined ? d[`vid_arc_ov_${dk}_days`] : (sv.max_days ?? "");
          const rawFiles = d[`vid_arc_ov_${dk}_files`] !== undefined ? d[`vid_arc_ov_${dk}_files`] : (sv.max_files ?? "");
          const nextOv = {};
          if (String(rawMb).trim() !== "") {
            const v = parseInt(rawMb, 10);
            if (!Number.isFinite(v) || v < 50 || v > 1048576) {
              d.vid_arc_err = panel._zh ? `${dev.name || dev.did} 容量上限需在 50 至 1048576 MB 之间` : "Per-device cap must be 50..1048576 MB";
              return;
            }
            nextOv.max_mb = v;
          }
          if (String(rawDays).trim() !== "") {
            const v = parseInt(rawDays, 10);
            if (!Number.isFinite(v) || v < 0 || v > 3650) {
              d.vid_arc_err = panel._zh ? `${dev.name || dev.did} 保留天数需在 0 至 3650 之间` : "Per-device days must be 0..3650";
              return;
            }
            nextOv.max_days = v;
          }
          if (String(rawFiles).trim() !== "") {
            const v = parseInt(rawFiles, 10);
            if (!Number.isFinite(v) || v < 0 || v > 100000) {
              d.vid_arc_err = panel._zh ? `${dev.name || dev.did} 最大条数需在 0 至 100000 之间` : "Per-device max files must be 0..100000";
              return;
            }
            nextOv.max_files = v;
          }
          if (Object.keys(nextOv).length) devOverrides[dev.did] = nextOv;
          else delete devOverrides[dev.did];
        }
        const defaultMode = arcCfg.selection_mode || ((Array.isArray(arcCfg.devices) && arcCfg.devices.length) ? "selected" : "all");
        const mode = String(d.vid_arc_mode || defaultMode) === "selected" ? "selected" : "all";
        cfg = {
          enabled: d.vid_arc_enabled !== undefined ? !!d.vid_arc_enabled : !!arcCfg.enabled,
          storage_dir: String(d.vid_arc_dir !== undefined ? d.vid_arc_dir : (arcCfg.storage_dir || "")).trim(),
          max_mb: maxMb,
          max_days: maxDays,
          max_files: maxFiles,
          poll_interval_s: Number.isFinite(pollS) ? (pollS <= 0 ? 0 : Math.max(60, Math.min(86400, pollS))) : 300,
          save_thumbnail: true,
          selection_mode: mode,
          devices: Array.isArray(d.vid_arc_devices) ? d.vid_arc_devices : (Array.isArray(arcCfg.devices) ? arcCfg.devices : []),
          device_overrides: devOverrides,
        };
        delete d.vid_arc_err;
      } else if (fn === "vid_arc_sync") {
        act = "archive_sync";
        const fDid = String(d.vid_arc_filter_did || "").trim();
        cfg = {
          did: String((ds && ds.did) || "").trim(),
          filter_did: fDid,
          limit: 60,
        };
        delete d.vid_arc_err;
      } else if (fn === "vid_arc_list") {
        act = "archive_list";
        const fDid = String(d.vid_arc_filter_did || "").trim();
        cfg = fDid ? { limit: 60, filter_did: fDid } : { limit: 60 };
        delete d.vid_arc_err;
      } else if (fn === "vid_arc_del") {
        act = "archive_delete";
        const fDid = String(d.vid_arc_filter_did || "").trim();
        cfg = {
          did: String((ds && ds.did) || ""),
          filename: String((ds && ds.filename) || ""),
          filter_did: fDid,
          limit: 60,
        };
        delete d.vid_arc_del_confirm;
        delete d.vid_arc_err;
      } else if (fn === "vid_add_custom") {
        act = "save_source";
        cfg = {
          kind: "rtsp",
          brand: d.vid_new_brand || "RTSP",
          name: (d.vid_new_name || "").trim() || (d.vid_new_host || "").trim(),
          room: (d.vid_new_room || "").trim(),
          host: (d.vid_new_host || "").trim(),
          port: parseInt(d.vid_new_port, 10) || 554,
          path: (d.vid_new_path || "/stream1").trim(),
          username: (d.vid_new_user || "").trim(),
          password: d.vid_new_pass || "",
          enabled: true,
        };
      }
      const clearXmQr = (all = false) => {
        stopXmQrPoll();
        for (const k of ["xm_qr_img", "xm_login_id", "xm_login_url", "xm_expires_in", ...(all ? ["xm_qr_err", "xm_verify_id", "xm_2fa_target", "vid_xm_2fa_code"] : [])]) delete d[k];
      };
      const r = await ecoWs("video", act, { config: cfg });
      if (r && r.video) eco.video = r.video;
      if (r && Array.isArray(r.clips)) {
        d.vid_arc_clips = r.clips;
        d.vid_arc_loaded_did = String(cfg.filter_did || d.vid_arc_filter_did || "");
        d.vid_arc_loaded_ver = getClipCacheVersion();
      }
      if (fn === "vid_arc_save") {
        for (const k of ["vid_arc_enabled", "vid_arc_dir", "vid_arc_max_mb", "vid_arc_max_days", "vid_arc_max_files", "vid_arc_poll_s", "vid_arc_devices", "vid_arc_mode"]) delete d[k];
        for (const dk of Object.keys(d)) {
          if (dk.startsWith("vid_arc_ov_")) delete d[dk];
        }
        bumpClipCacheVersion();
        d.vid_arc_loaded_ver = getClipCacheVersion();
        panel._toast(panel.t.saved);
      } else if (fn === "vid_arc_del") {
        if (d.vid_arc_playing && cfg.filename && String(d.vid_arc_playing).includes(cfg.filename)) {
          delete d.vid_arc_playing; delete d.vid_arc_poster; delete d.vid_arc_play_title;
        }
        bumpClipCacheVersion();
        d.vid_arc_loaded_ver = getClipCacheVersion();
        panel._toast(panel.t.saved);
      } else if (fn === "vid_arc_sync") {
        bumpClipCacheVersion();
        d.vid_arc_loaded_ver = getClipCacheVersion();
        const sc = Number((r && r.saved) || 0);
        panel._toast(panel._zh ? (sc > 0 ? `已归档 ${sc} 条新录像` : "同步完成，暂无新录像") : (sc > 0 ? `Archived ${sc} new clip(s)` : "Up to date"));
      } else if (fn === "vid_xm_qr" && r) {
        if (panel._dc || panel.isConnected === false || (s.ecoTab && s.ecoTab !== "cameras")) {
          clearXmQr();
          return;
        }
        delete d.xm_qr_err;
        d.xm_qr_img = r.qr || ""; d.xm_login_id = r.login_id || ""; d.xm_login_url = r.login_url || ""; d.xm_expires_in = r.expires_in || 240;
        if (d.xm_login_id) startXmQrPoll();
      } else if (fn === "vid_xm_poll" && r) {
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else if (r.status === "expired" || r.status === "error" || r.ok === false) { clearXmQr(); d.xm_qr_err = r.error || (panel._zh ? "二维码已过期，请重新生成" : "QR code expired"); }
        else if (r.expires_in) d.xm_expires_in = r.expires_in;
      } else if (fn === "vid_xm_pwd_login" && r) {
        delete d.vid_xm_pass;
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else if (r.status === "2fa_required") { delete d.xm_qr_err; d.xm_verify_id = r.verify_id || ""; d.xm_2fa_target = r.target || ""; d.vid_xm_2fa_code = ""; }
        else if (r.ok === false) d.xm_qr_err = r.error || (panel._zh ? "登录失败" : "Login failed");
      } else if (fn === "vid_xm_verify_2fa" && r) {
        if (r.status === "confirmed") { clearXmQr(true); panel._toast(panel.t.saved); }
        else { if (r.status === "expired") delete d.xm_verify_id; d.xm_qr_err = r.error || (panel._zh ? "验证码错误" : "Verification failed"); }
      } else if (fn === "vid_xm_logout") {
        clearXmQr(true);
        panel._toast(panel.t.saved);
      } else if (fn === "vid_probe_src") {
        d[`vid_probe_${sid}`] = r;
      } else if (fn === "vid_save_src" || fn === "vid_disable_src" || fn === "vid_g2h_enable" || fn === "vid_add_custom") {
        delete d[`vid_p_${sid}`]; delete d.vid_new_pass;
        if (fn === "vid_add_custom") d.vid_add_open = false;
        panel._toast(panel.t.saved);
        panel._invalidateDevs?.();
      } else if (r && r.ok) {
        panel._toast(panel.t.saved);
      }
    });
  }
  return UNHANDLED;
}
