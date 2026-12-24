// Ecosystems entity controls, Haier OAuth, ESPHome, protocol config, and curator actions.
import { arcDraftKey, areClipUrlsFresh, bannerHtml, bumpClipCacheVersion, busyCall, COMMON_STATE_ZH, copyText, detailsBox, detailsCss, dotPill, draftOr, esc as _esc, fieldHtml, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtFloat, fmtIsoFinishTime, fmtOptionLabel, fmtScaledValUnit, fmtUnit, fmtUptime, getClipCacheVersion, handleRouterBleAction, hasValState, isClipUrlFresh, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, openCameraArchive, openMoreInfo, opt, pickLocale, safeClipUrl, safeHrefUrl, safeImgSrc, safeSvgImg, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, swRow, syncHaWebRtcVideo, useCss } from "./view-utils.js";
import { ECO_STATE_ZH, L, MB_DOMAINS, PROTO_ICONS, PROTO_ORDER, ecoPillCls, fmtEcoState, loc } from "./ecosystems-view-i18n.js";
import { UNHANDLED } from "./ecosystems-view-actions-media.js";

export function collectProtoConfig(pid, panel) {
  const s = panel._s;
  const d = (s.lazyDraft && s.lazyDraft.ecosystems) || {};
  const proto = (s.eco && s.eco.protocols && s.eco.protocols[pid]) || {};
  const cfg = proto.config || {};
  const hints = proto.hints || {};
  const g = (k, fb = "") => draftOr(d, k, fb);
  const tr = (k, fb = "") => String(g(k, fb)).trim();
  switch (pid) {
    case "thread": return { otbr_url: tr("thread_otbr_url", cfg.otbr_url || hints.otbr_url), dataset_name: tr("thread_dataset", cfg.dataset_name) };
    case "zigbee": return { backend: g("zigbee_backend", cfg.backend || "auto"), z2m_url: tr("zigbee_z2m_url", cfg.z2m_url), mqtt_topic: tr("zigbee_mqtt_topic", cfg.mqtt_topic || "zigbee2mqtt") };
    case "aqara": return { enabled: g("aqara_enabled", cfg.enabled || "auto"), hosts: tr("aqara_hosts", (cfg.hosts || []).join(", ")), lan_password: g("aqara_password"), keep_password: !(d.aqara_password && d.aqara_password.length) };
    case "matter": return { server_url: tr("matter_server_url", cfg.server_url || hints.server_url) };
    case "homekit": return { include_bridges: d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false) };
    case "lan_iot": return { mqtt_host: tr("lan_mqtt_host", cfg.mqtt_host || hints.mqtt_host), mqtt_port: parseInt(g("lan_mqtt_port", cfg.mqtt_port || hints.mqtt_port), 10) || 1883 };
    default: return {};
  }
}

export function _updateEntityState(s, eid, nextState) {
  for (const list of [s.eco && s.eco.appliances, s.eco && s.eco.ble, s.eco && s.eco.cameras]) {
    for (const item of list || []) {
      for (const ent of item.entities || []) {
        if (ent && ent.entity_id === eid) ent.state = nextState;
      }
    }
  }
}

export async function handleEcoCuratorAction({ fn, el, ds, panel, WS, s, d, eco, locStr, ecoWs, espWs }) {
  if (fn === "ent_toggle" || fn === "ent_media" || fn === "ent_press") {
    const eid = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (!eid || !panel._hass || typeof panel._hass.callService !== "function") return;
    return busyCall(panel, `ent:${eid}`, async () => {
      if (fn === "ent_toggle") {
        const dom = (ds && ds.domain) || (el && el.dataset && el.dataset.domain) || (eid.includes(".") ? eid.split(".", 1)[0] : "");
        if (!dom) return;
        const isOn = ((ds && ds.on) || (el && el.dataset && el.dataset.on)) === "1";
        await panel._hass.callService(dom, isOn ? "turn_off" : "turn_on", { entity_id: eid });
        _updateEntityState(s, eid, isOn ? "off" : "on");
      } else if (fn === "ent_press") {
        await panel._hass.callService("button", "press", { entity_id: eid });
        panel._toast(panel.t.sent || locStr.press_btn);
      } else {
        const svc = (ds && ds.svc) || (el && el.dataset && el.dataset.svc) || "media_play_pause";
        await panel._hass.callService("media_player", svc, { entity_id: eid });
        _updateEntityState(s, eid, svc === "media_pause" ? "paused" : "playing");
      }
    });
  }
  if (fn === "hc_oauth_start") {
    let popup = null;
    try { if (typeof globalThis.open === "function") popup = globalThis.open("about:blank", "_blank"); } catch (_) {}
    return busyCall(panel, "hc_lan", async () => {
      try {
        const r = await ecoWs("lan_brands", "hc_oauth_start", { config: { region: d.hc_region || "cn" } });
        const authUrl = safeHrefUrl(r && (r.authorize_url || r.url));
        if (authUrl) {
          d.hc_oauth_url = authUrl;
          d.hc_state = r.state || "";
          d.hc_open = true;
          if (popup && !popup.closed) {
            try { popup.opener = null; } catch (_) {}
            try { popup.location.replace(authUrl); } catch (_) {}
          }
          const isZh = isZhLang((typeof panel._effLang === "function" ? panel._effLang() : "") || "");
          d.hc_res = {
            ok: true,
            msg: isZh
              ? "已打开 SingleKey 登录页；登录后浏览器跳转至 hcauth://auth/prod?code=...（提示无法打开属正常），请复制该完整回调链接粘贴到上方"
              : "SingleKey login opened; after login redirects to hcauth://auth/prod?code=..., paste that full callback URL above",
          };
        } else {
          try { if (popup && !popup.closed) popup.close(); } catch (_) {}
          d.hc_res = { ok: false, msg: (r && r.error) || locStr.probe_fail };
        }
      } catch (err) {
        try { if (popup && !popup.closed) popup.close(); } catch (_) {}
        throw err;
      }
    });
  }
  if (fn === "hc_oauth_submit") {
    return busyCall(panel, "hc_lan", async () => {
      const r = await ecoWs("lan_brands", "hc_oauth_submit", {
        config: {
          region: d.hc_region || "cn",
          state: d.hc_state || "",
          code_or_url: String(d.hc_oauth_code || "").trim(),
        },
      });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      const cnt = (r && Array.isArray(r.devices) ? r.devices.length : 0);
      d.hc_res = r && r.ok !== false
        ? { ok: true, msg: `${locStr.hc_oauth_ok} (${cnt})` }
        : { ok: false, msg: (r && r.error) || locStr.probe_fail };
      if (r && r.ok !== false) { delete d.hc_oauth_code; delete d.hc_state; delete d.hc_oauth_url; panel._toast(panel.t.saved); }
    });
  }
  if (fn === "hc_import_profile") {
    return busyCall(panel, "hc_lan", async () => {
      const r = await ecoWs("lan_brands", "hc_import_profile", {
        config: { content: String(d.hc_profile_raw || "").trim() },
      });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      const cnt = r && Array.isArray(r.devices) ? r.devices.length : 0;
      d.hc_res = r && r.ok !== false
        ? { ok: true, msg: `${locStr.hc_import_ok} ${cnt}` }
        : { ok: false, msg: (r && r.error) || locStr.probe_fail };
      if (r && r.ok !== false) { delete d.hc_profile_raw; panel._toast(panel.t.saved); }
    });
  }
  if (fn === "esp_refresh") {
    return busyCall(panel, "esp_refresh", async () => {
      const enabled = s.eco && s.eco.esphome && s.eco.esphome.enabled !== false;
      const r = enabled
        ? await espWs("refresh")
        : await panel._ws(WS.ECOSYSTEMS);
      if (r && r.payload) s.eco = r.payload;
      else if (r && r.esphome) s.eco = r;
      panel._toast(locStr.esp_refreshed);
    });
  }
  if (fn === "esp_upgrade_core") {
    return busyCall(panel, "esp_core", async () => {
      try {
        const r = await espWs("upgrade_core");
        if (r && r.payload) s.eco = r.payload;
        const bef = r && r.result && r.result.before && r.result.before.cli_version;
        const aft = r && r.result && r.result.after && r.result.after.cli_version;
        d.esp_upgrade_res = { ok: true, msg: `${locStr.esp_upgrade_ok}${bef ? `${bef} -> ` : ""}${aft || ""}` };
        panel._toast(panel.t.saved);
      } catch (err) {
        d.esp_upgrade_res = { ok: false, msg: String((err && err.message) || err || locStr.probe_fail) };
      }
    });
  }
  if (
    fn === "esp_yaml_list"
    || fn === "esp_yaml_open"
    || fn === "esp_yaml_create"
    || fn === "esp_yaml_save"
    || fn === "esp_yaml_validate"
    || fn === "esp_yaml_delete"
  ) {
    return busyCall(panel, "esp_yaml", async () => {
      delete d.esp_yaml_err;
      const applyYamlRes = (r, onOk) => {
        if (r && r.ok !== false) {
          onOk?.(r);
          if (Array.isArray(r.files)) d.esp_yaml_files = r.files;
          if (r.payload) s.eco = r.payload;
          panel._invalidateDevs?.();
          panel._toast(panel.t.saved);
        } else {
          d.esp_yaml_err = (r && r.error) || locStr.probe_fail;
        }
      };
      if (fn === "esp_yaml_list") {
        const r = await espWs("yaml_list");
        d.esp_yaml_files = (r && Array.isArray(r.files)) ? r.files : [];
        return;
      }
      if (fn === "esp_yaml_open") {
        const file = String((ds && ds.file) || "").trim();
        if (!file) return;
        const r = await espWs("yaml_read", { filename: file });
        if (r && r.ok !== false) {
          d.esp_yaml_file = r.filename || file;
          d.esp_yaml_content = String(r.content || "");
          delete d.esp_yaml_val;
        } else {
          d.esp_yaml_err = (r && r.error) || locStr.probe_fail;
        }
        return;
      }
      if (fn === "esp_yaml_create") {
        let file = String(d.esp_yaml_new_name || "").trim();
        if (!file) return;
        if (!file.endsWith(".yaml") && !file.endsWith(".yml")) file += ".yaml";
        applyYamlRes(
          await espWs("yaml_save", { filename: file, template: d.esp_yaml_tpl || "esp32_ble_mesh", create_only: true }),
          (r) => { d.esp_yaml_file = r.filename || file; d.esp_yaml_content = String(r.content || ""); d.esp_yaml_new_name = ""; },
        );
        return;
      }
      if (fn === "esp_yaml_save") {
        const file = String(d.esp_yaml_file || "").trim();
        if (!file) return;
        applyYamlRes(await espWs("yaml_save", { filename: file, content: String(d.esp_yaml_content || "") }));
        return;
      }
      if (fn === "esp_yaml_validate") {
        const file = String((ds && ds.file) || d.esp_yaml_file || "").trim();
        if (!file) return;
        d.esp_yaml_val = (await espWs("yaml_validate", { filename: file })) || { ok: false, error: locStr.probe_fail };
        return;
      }
      if (fn === "esp_yaml_delete") {
        const file = String((ds && ds.file) || "").trim();
        if (!file) return;
        applyYamlRes(
          await espWs("yaml_delete", { filename: file }),
          () => { if (d.esp_yaml_file === file) { delete d.esp_yaml_file; delete d.esp_yaml_content; } },
        );
      }
    });
  }
  if (fn === "esp_yaml_close") {
    delete d.esp_yaml_file;
    delete d.esp_yaml_content;
    delete d.esp_yaml_val;
    return panel._render();
  }
  if (fn === "esp_scan_nodes" || fn === "esp_add_node" || fn === "esp_add_cand" || fn === "esp_remove_node") {
    return busyCall(panel, "esp_core", async () => {
      if (fn === "esp_scan_nodes") {
        const r = await espWs("scan_nodes");
        d.esp_scan_cands = (r && Array.isArray(r.candidates)) ? r.candidates : [];
        return;
      }
      if (fn === "esp_remove_node") {
        const r = await espWs("remove_node", { node_id: (ds && ds.node) || "", host: (ds && ds.host) || "" });
        if (r && r.payload) s.eco = r.payload;
        delete d.esp_scan_cands;
        panel._invalidateDevs?.();
        panel._toast(panel.t.saved);
        return;
      }
      const host = fn === "esp_add_cand" ? String((ds && ds.host) || "").trim() : String(d.esp_add_host || "").trim();
      if (!host) return;
      const port = fn === "esp_add_cand" ? (parseInt((ds && ds.port) || 6053, 10) || 6053) : (parseInt(d.esp_add_port !== undefined ? d.esp_add_port : 6053, 10) || 6053);
      const args = { host, port };
      if (fn === "esp_add_cand") {
        if (ds.nid) args.node_id = ds.nid;
        if (ds.name) args.friendly_name = ds.name;
        if (ds.mac) args.mac = ds.mac;
      } else {
        if (String(d.esp_add_name || "").trim()) args.friendly_name = String(d.esp_add_name).trim();
        if (String(d.esp_add_psk || "").trim()) args.noise_psk = String(d.esp_add_psk).trim();
      }
      const r = await espWs("add_node", args);
      if (r && r.payload) s.eco = r.payload;
      if (fn === "esp_add_node") {
        d.esp_add_host = ""; d.esp_add_name = ""; d.esp_add_psk = "";
      }
      delete d.esp_scan_cands;
      panel._invalidateDevs?.();
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "esp_connect" || fn === "esp_disconnect" || fn === "esp_switch" || fn === "esp_ota_update") {
    const id = ds && ds.node;
    if (!id) return;
    return busyCall(panel, `esp:${id}`, async () => {
      const args = { node_id: id };
      if (fn === "esp_switch") {
        args.entity = ds.ent;
        args.state = ds.next === "1";
      }
      const r = await espWs(fn.slice(4), args);
      const list = s.eco && s.eco.esphome && s.eco.esphome.nodes;
      if (r && r.node && Array.isArray(list)) {
        const i = list.findIndex((n) => n.node_id === id);
        if (i >= 0) list[i] = { ...list[i], ...r.node };
        if (s.eco.counts) s.eco.counts.esphome_connected = list.filter((n) => n.connected).length;
      }
      if (fn === "esp_ota_update") panel._toast(panel.t.saved);
    });
  }
  if (fn === "proto_toggle" || fn === "proto_save" || fn === "proto_probe") {
    const pid = (ds && ds.proto) || (el && el.dataset && el.dataset.proto) || "";
    if (!pid) return;
    return busyCall(panel, `proto:${pid}`, async () => {
      if (fn === "proto_toggle") {
        const nextOn = ds.next === "1";
        const enabledVal = pid === "aqara" ? (nextOn ? "auto" : "off") : nextOn;
        if (pid === "aqara") d.aqara_enabled = enabledVal;
        const res = await ecoWs(pid, "toggle", {
          enabled: enabledVal,
          config: collectProtoConfig(pid, panel),
        });
        if (res) s.eco = res;
        panel._toast(panel.t.saved);
      } else if (fn === "proto_save") {
        const cfg = collectProtoConfig(pid, panel);
        const extra = { config: cfg };
        if (pid === "aqara" && cfg.enabled !== undefined) extra.enabled = cfg.enabled;
        const res = await ecoWs(pid, "save", extra);
        if (res) {
          s.eco = res;
          if (pid === "aqara") delete d.aqara_password;
        }
        panel._toast(panel.t.saved);
      } else if (fn === "proto_probe") {
        const cfg = collectProtoConfig(pid, panel);
        const res = await ecoWs(pid, "probe", { config: cfg });
        (s.protoProbe = s.protoProbe || {})[pid] = res;
      }
    });
  }

  // Multi-Ecosystem Curator & Room Mapping actions
  if (fn.startsWith("cur_")) {
    const curTab = ["homekit", "google_assistant", "matter_bridge"].includes(d.cur_tab) ? d.cur_tab : "homekit";
    const activePrefs = () => (d.curator_rm && d.curator_rm.prefs) || (d.curator_plan && d.curator_plan.prefs) || null;
    const hydrateCuratorPrefs = (prefs, targetTab, { forceTarget = false } = {}) => {
      if (!prefs || typeof prefs !== "object") return;
      if (prefs.google_room_lang && d.cur_gg_lang === undefined) d.cur_gg_lang = prefs.google_room_lang;
      if (prefs.homekit_room_lang && d.cur_hk_lang === undefined) d.cur_hk_lang = prefs.homekit_room_lang;
      if (prefs.matter_room_lang && d.cur_mt_lang === undefined) d.cur_mt_lang = prefs.matter_room_lang;
      const tp = prefs[targetTab];
      if (!tp || typeof tp !== "object") {
        if (forceTarget) d.cur_overrides = {};
        return;
      }
      if (forceTarget || d.cur_lgp === undefined) {
        if (tp.light_group_policy) d.cur_lgp = tp.light_group_policy;
        if (tp.include_safety_sensors !== undefined) d.cur_opt_safety = !!tp.include_safety_sensors;
        if (tp.include_climate_sensors !== undefined) d.cur_opt_climate = !!tp.include_climate_sensors;
        if (tp.include_security_domains !== undefined) d.cur_opt_security = !!tp.include_security_domains;
        if (tp.critical_power_guard !== undefined) d.cur_opt_crit = !!tp.critical_power_guard;
        if (tp.bilingual_aliases !== undefined) d.cur_opt_alias = !!tp.bilingual_aliases;
        if (tp.name_prefix_policy) d.cur_hk_prefix = tp.name_prefix_policy;
      }
      if (forceTarget || !d.cur_overrides || !Object.keys(d.cur_overrides).length) {
        d.cur_overrides = (tp.overrides && typeof tp.overrides === "object") ? { ...tp.overrides } : {};
      }
    };
    const tabTp = (activePrefs() && activePrefs()[curTab]) || {};
    const curatePayload = (extra = {}) => ({
      target: curTab,
      light_group_policy: d.cur_lgp || tabTp.light_group_policy || "prefer_individual",
      include_safety_sensors: d.cur_opt_safety !== undefined ? !!d.cur_opt_safety : !!tabTp.include_safety_sensors,
      include_climate_sensors: d.cur_opt_climate !== undefined ? !!d.cur_opt_climate : !!tabTp.include_climate_sensors,
      include_security_domains: d.cur_opt_security !== undefined ? !!d.cur_opt_security : !!tabTp.include_security_domains,
      critical_power_guard: d.cur_opt_crit !== undefined ? !!d.cur_opt_crit : (tabTp.critical_power_guard !== undefined ? !!tabTp.critical_power_guard : true),
      bilingual_aliases: d.cur_opt_alias !== undefined ? !!d.cur_opt_alias : (tabTp.bilingual_aliases !== undefined ? !!tabTp.bilingual_aliases : true),
      name_prefix_policy: d.cur_hk_prefix || tabTp.name_prefix_policy || "strip_for_hk_keep_for_voice",
      reset_changed_types: !!d.cur_opt_reset_hk,
      ...extra,
    });
    const clearRmDraft = (scope = "all") => {
      for (const k of Object.keys(d)) {
        if (!k.startsWith("cur_rm_")) continue;
        if (scope === "homekit" && !k.endsWith("_homekit_room")) continue;
        if (scope === "google_assistant" && !k.endsWith("_google_room")) continue;
        if (scope === "matter_bridge" && !k.endsWith("_matter_room")) continue;
        delete d[k];
      }
    };
    const rmFieldKey = (aid, field) => `cur_rm_${encodeURIComponent(String(aid || ""))}_${field}`;
    const switchToEco = (nextTab, nextStep) => {
      d.cur_view = nextTab;
      d.cur_tab = nextTab;
      d.cur_substep = nextStep;
      d.cur_overrides = {};
      d.curator_res = null;
      hydrateCuratorPrefs(activePrefs(), nextTab, { forceTarget: true });
      const needRm = (!d.curator_rm || !Array.isArray(d.curator_rm.rooms) || !d.curator_rm.rooms.length) && typeof panel._ws === "function";
      const needPlan = (!d.curator_plan || d.curator_plan.target !== nextTab) && typeof panel._ws === "function";
      if (needRm || needPlan) {
        panel._render();
        return busyCall(panel, "curator", async () => {
          if (needRm) {
            const rmRes = await panel._ws((WS && WS.ROOM_MAPPING_GET) || "unihome/room_mapping_get");
            d.curator_rm = rmRes;
            if (rmRes && rmRes.google_room_lang) d.cur_gg_lang = rmRes.google_room_lang;
            if (rmRes && rmRes.homekit_room_lang) d.cur_hk_lang = rmRes.homekit_room_lang;
            if (rmRes && rmRes.matter_room_lang) d.cur_mt_lang = rmRes.matter_room_lang;
          }
          if (needPlan) {
            const res = await panel._ws((WS && WS.CURATE_PLAN) || "unihome/ecosystem_curate_plan", {
              ...curatePayload({ include_multi_bridge_plan: true }),
              target: nextTab,
            });
            d.curator_plan = res;
            if (res && res.prefs) hydrateCuratorPrefs(res.prefs, nextTab);
          }
        });
      }
      return panel._render();
    };
    if (fn === "cur_view") {
      const nextView = (ds && ["rooms", "homekit", "google_assistant", "matter_bridge"].includes(ds.view)) ? ds.view : "rooms";
      if (nextView === "rooms") {
        d.cur_view = "rooms";
        d.cur_step = 1;
        return panel._render();
      }
      const nextStep = [1, 2, 3].includes(Number(ds && ds.step)) ? Number(ds.step) : (Number(d.cur_substep) || 1);
      return switchToEco(nextView, nextStep);
    }
    if (fn === "cur_substep" || fn === "cur_step") {
      const nextStep = [1, 2, 3].includes(Number(ds && ds.step)) ? Number(ds.step) : 1;
      d.cur_substep = nextStep;
      d.cur_step = nextStep;
      if (!["homekit", "google_assistant", "matter_bridge"].includes(d.cur_view)) {
        d.cur_view = curTab;
      }
      if (nextStep >= 2 && (!d.curator_plan || d.curator_plan.target !== curTab) && typeof panel._ws === "function") {
        panel._render();
        return busyCall(panel, "curator", async () => {
          const res = await panel._ws((WS && WS.CURATE_PLAN) || "unihome/ecosystem_curate_plan", curatePayload({ include_multi_bridge_plan: true }));
          d.curator_plan = res;
          if (res && res.prefs) hydrateCuratorPrefs(res.prefs, curTab);
        });
      }
      return panel._render();
    }
    if (fn === "cur_rm_mode") {
      d.cur_rm_mode = (ds && ds.mode === "all") ? "all" : "cards";
      return panel._render();
    }
    if (fn === "cur_filter") {
      d.cur_filter = (ds && ds.val) || "all";
      d.cur_show_all = false;
      return panel._render();
    }
    if (fn === "cur_show_all") {
      d.cur_show_all = true;
      return panel._render();
    }
    if (fn === "cur_inspect_room" && ds) {
      d.cur_room_filter = ds.room || "";
      d.cur_filter = "all";
      return switchToEco(curTab, 2);
    }
    if (fn === "cur_area_rename_open" && ds && ds.aid) {
      d.cur_rename_aid = ds.aid;
      d.cur_rename_val = ds.name || "";
      return panel._render();
    }
    if (fn === "cur_area_rename_cancel") {
      delete d.cur_rename_aid;
      delete d.cur_rename_val;
      return panel._render();
    }
    if (fn === "cur_tab") {
      const nextTab = (ds && ["homekit", "google_assistant", "matter_bridge"].includes(ds.tab)) ? ds.tab : "homekit";
      return switchToEco(nextTab, Number(d.cur_substep) || Number(d.cur_step) || 1);
    }
    if (fn === "cur_gg_lang") {
      const mode = (el && el.value) || "detected";
      d.cur_gg_lang = mode;
      const rooms = (d.curator_rm && Array.isArray(d.curator_rm.rooms)) ? d.curator_rm.rooms : [];
      for (const r of rooms) {
        const val = mode === "zh"
          ? (r.ha_name || "")
          : (mode === "en"
            ? (r.default_google_en || r.recommended_google_en || r.ha_name || "")
            : (r.default_google_detected || r.detected_google_hint || r.ha_name || ""));
        d[rmFieldKey(r.area_id, "google_room")] = val;
      }
      return panel._render();
    }
    if (fn === "cur_hk_lang") {
      const mode = (el && el.value) === "en" ? "en" : "zh";
      d.cur_hk_lang = mode;
      const rooms = (d.curator_rm && Array.isArray(d.curator_rm.rooms)) ? d.curator_rm.rooms : [];
      for (const r of rooms) {
        const val = mode === "en" ? (r.recommended_google_en || r.default_google_en || r.ha_name || "") : (r.ha_name || "");
        d[rmFieldKey(r.area_id, "homekit_room")] = val;
      }
      return panel._render();
    }
    if (fn === "cur_hk_prefix") {
      d.cur_hk_prefix = (el && el.value) || "strip_for_hk_keep_for_voice";
      return panel._render();
    }
    if (fn === "cur_mt_lang") {
      const mode = (el && ["ha", "google", "en"].includes(el.value)) ? el.value : "ha";
      d.cur_mt_lang = mode;
      const rooms = (d.curator_rm && Array.isArray(d.curator_rm.rooms)) ? d.curator_rm.rooms : [];
      for (const r of rooms) {
        let val = r.ha_name || "";
        if (mode === "google") {
          const ggDraft = d[rmFieldKey(r.area_id, "google_room")];
          val = ggDraft !== undefined ? ggDraft : (r.google_room || r.ha_name || "");
        } else if (mode === "en") {
          val = r.recommended_google_en || r.default_google_en || r.ha_name || "";
        }
        d[rmFieldKey(r.area_id, "matter_room")] = val;
      }
      return panel._render();
    }
    if (fn === "cur_accept_en" && ds && ds.aid) {
      const field = (ds.field && ["homekit_room", "google_room", "matter_room"].includes(ds.field)) ? ds.field : "google_room";
      d[rmFieldKey(ds.aid, field)] = ds.en || "";
      return panel._render();
    }
    if (fn === "cur_copy_hk_sheet") {
      const sheet = (d.curator_plan && d.curator_plan.target === "homekit" && Array.isArray(d.curator_plan.setup_sheet))
        ? d.curator_plan.setup_sheet
        : [];
      const lines = sheet.map((rm) => {
        const ents = (rm.entities || []).map((e) => `  - ${e.clean_name || e.name || e.entity_id} (${e.status || ""})`);
        return `${rm.room || "Unassigned"} (${(rm.entities || []).length}):\n${ents.join("\n")}`;
      }).join("\n\n");
      if (lines) await copyText(lines, panel, locStr.cur_hk_sheet_copied);
      return;
    }
    if (fn === "cur_ov_toggle" && ds && ds.eid) {
      if (!d.cur_overrides || !Object.keys(d.cur_overrides).length) {
        d.cur_overrides = (tabTp.overrides && typeof tabTp.overrides === "object") ? { ...tabTp.overrides } : {};
      }
      d.cur_overrides[ds.eid] = ds.cur !== "1";
      return panel._render();
    }
    if (fn === "cur_copy_yaml") {
      const yaml = d.curator_plan && d.curator_plan.yaml_preview;
      if (yaml) await copyText(yaml, panel, locStr.mb_copied);
      return;
    }
    return busyCall(panel, ["cur_load_rm", "cur_save_rm", "cur_save_rm_all", "cur_save_and_next", "cur_area_create", "cur_area_rename_save", "cur_area_delete", "cur_area_assign", "cur_area_assign_all", "cur_mismatch_fix"].includes(fn) ? "curator_rm" : "curator", async () => {
      const saveRoomMapping = async (scope = "all") => {
        const rooms = (d.curator_rm && Array.isArray(d.curator_rm.rooms)) ? d.curator_rm.rooms : [];
        if (!rooms.length) return;
        const payload = {};
        for (const r of rooms) {
          const aid = r.area_id;
          const hkV = d[rmFieldKey(aid, "homekit_room")];
          const ggV = d[rmFieldKey(aid, "google_room")];
          const mtV = d[rmFieldKey(aid, "matter_room")];
          payload[aid] = {
            ha_name: r.ha_name,
            homekit_room: hkV !== undefined ? hkV : r.homekit_room,
            google_room: ggV !== undefined ? ggV : r.google_room,
            matter_room: mtV !== undefined ? mtV : r.matter_room,
            name_prefix_policy: d.cur_hk_prefix || r.name_prefix_policy || "strip_for_hk_keep_for_voice",
          };
        }
        const wsArgs = { mapping: payload, scope };
        if (scope === "all" || scope === "google_assistant") {
          wsArgs.google_room_lang = d.cur_gg_lang || (d.curator_rm && d.curator_rm.google_room_lang) || "detected";
        }
        if (scope === "all" || scope === "homekit") {
          wsArgs.homekit_room_lang = d.cur_hk_lang || (d.curator_rm && d.curator_rm.homekit_room_lang) || "zh";
        }
        if (scope === "all" || scope === "matter_bridge") {
          wsArgs.matter_room_lang = d.cur_mt_lang || (d.curator_rm && d.curator_rm.matter_room_lang) || "ha";
        }
        const res = await panel._ws((WS && WS.ROOM_MAPPING_SET) || "unihome/room_mapping_set", wsArgs);
        d.curator_rm = res;
        if (res && res.google_room_lang) d.cur_gg_lang = res.google_room_lang;
        if (res && res.homekit_room_lang) d.cur_hk_lang = res.homekit_room_lang;
        if (res && res.matter_room_lang) d.cur_mt_lang = res.matter_room_lang;
        clearRmDraft(scope);
      };
      if (fn === "cur_load_rm") {
        const res = await panel._ws((WS && WS.ROOM_MAPPING_GET) || "unihome/room_mapping_get");
        d.curator_rm = res;
        d.cur_gg_lang = (res && res.google_room_lang) || "detected";
        d.cur_hk_lang = (res && res.homekit_room_lang) || "zh";
        d.cur_mt_lang = (res && res.matter_room_lang) || "ha";
        clearRmDraft("all");
        hydrateCuratorPrefs(res && res.prefs, curTab, { forceTarget: true });
      } else if (fn === "cur_area_create") {
        const newName = String(d.cur_new_area_name || "").trim();
        if (!newName) return;
        const ggRoom = String(d.cur_new_area_gg || "").trim();
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "create_area",
          name: newName,
          google_room: ggRoom,
        });
        d.curator_rm = res;
        d.cur_new_area_name = "";
        d.cur_new_area_gg = "";
        clearRmDraft("all");
        panel._toast(locStr.cur_area_created);
      } else if (fn === "cur_area_rename_save" && ds && ds.aid) {
        const newName = String(d.cur_rename_val || "").trim();
        if (!newName) return;
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "rename_area",
          area_id: ds.aid,
          name: newName,
        });
        d.curator_rm = res;
        delete d.cur_rename_aid;
        delete d.cur_rename_val;
        clearRmDraft("all");
        panel._toast(panel.t.saved || locStr.save || "Saved");
      } else if (fn === "cur_area_delete" && ds && ds.aid) {
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "delete_area",
          area_id: ds.aid,
        });
        d.curator_rm = res;
        clearRmDraft("all");
        panel._toast(locStr.cur_area_deleted);
      } else if (fn === "cur_area_assign" && ds && ds.eid) {
        const bindKey = `cur_assign_aid_${encodeURIComponent(String(ds.eid))}`;
        const aid = String(d[bindKey] || "").trim();
        if (!aid) return;
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "assign_area",
          area_id: aid,
          entity_ids: [ds.eid],
          sync_device: true,
        });
        d.curator_rm = res;
        delete d[bindKey];
        clearRmDraft("all");
        panel._toast(locStr.cur_area_assigned);
      } else if (fn === "cur_area_assign_all") {
        const unList = (d.curator_rm && d.curator_rm.audit && Array.isArray(d.curator_rm.audit.unassigned_entities))
          ? d.curator_rm.audit.unassigned_entities
          : [];
        const assignments = unList
          .filter((u) => u && u.entity_id && u.suggested_area_id)
          .map((u) => ({ area_id: u.suggested_area_id, entity_ids: [u.entity_id] }));
        if (!assignments.length) return;
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "batch_assign",
          assignments,
          sync_device: true,
        });
        d.curator_rm = res;
        clearRmDraft("all");
        panel._toast(locStr.cur_area_assigned);
      } else if (fn === "cur_mismatch_fix" && ds && ds.eid && ds.aid) {
        const res = await panel._ws((WS && WS.ROOM_MANAGE) || "unihome/room_manage", {
          action: "assign_area",
          area_id: ds.aid,
          entity_ids: [ds.eid],
          sync_device: true,
        });
        d.curator_rm = res;
        clearRmDraft("all");
        panel._toast(locStr.cur_area_assigned);
      } else if (fn === "cur_save_rm") {
        await saveRoomMapping(curTab);
        panel._toast(locStr.cur_rm_saved);
      } else if (fn === "cur_save_rm_all") {
        await saveRoomMapping("all");
        panel._toast(locStr.cur_rm_saved);
      } else if (fn === "cur_save_and_next") {
        await saveRoomMapping(curTab);
        d.cur_view = curTab;
        d.cur_substep = 2;
        d.cur_step = 2;
        const res = await panel._ws((WS && WS.CURATE_PLAN) || "unihome/ecosystem_curate_plan", curatePayload({ include_multi_bridge_plan: true }));
        d.curator_plan = res;
        d.curator_res = null;
        if (res && res.prefs) hydrateCuratorPrefs(res.prefs, curTab);
      } else if (fn === "cur_plan") {
        const res = await panel._ws((WS && WS.CURATE_PLAN) || "unihome/ecosystem_curate_plan", curatePayload({ include_multi_bridge_plan: true }));
        d.curator_plan = res;
        d.curator_res = null;
        if (res && res.prefs) hydrateCuratorPrefs(res.prefs, curTab);
      } else if (fn === "cur_dry_run" || fn === "cur_apply") {
        const isDry = fn === "cur_dry_run";
        const ovOut = (d.cur_overrides && Object.keys(d.cur_overrides).length) ? d.cur_overrides : (tabTp.overrides || {});
        const res = await panel._ws(
          (WS && WS.CURATE_APPLY) || "unihome/ecosystem_curate_apply",
          curatePayload({
            dry_run: isDry,
            overrides: ovOut,
            auto_request_sync: !isDry && !!d.cur_opt_sync_gg,
          }),
        );
        d.curator_plan = res;
        const msg = isDry
          ? `${locStr.cur_dry_ok} (${res?.before_count ?? 0} → ${res?.after_count ?? 0})`
          : (res?.applied ? locStr.cur_apply_ok : locStr.cur_yaml_only_ok);
        d.curator_res = { ok: !!res?.ok, msg };
        panel._toast(msg);
      } else if (fn === "cur_rollback" && ds && ds.sid) {
        const res = await panel._ws((WS && WS.CURATE_ROLLBACK) || "unihome/ecosystem_curate_rollback", { snapshot_id: ds.sid });
        d.curator_res = { ok: !!res?.ok, msg: res?.ok ? locStr.cur_rollback_ok : (res?.reason || locStr.probe_fail) };
        if (res && res.ok) panel._toast(locStr.cur_rollback_ok);
      }
    });
  }
  return UNHANDLED;
}
