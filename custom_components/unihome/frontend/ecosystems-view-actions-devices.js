// Ecosystems bridge, HomeKit, Mesh pool, Matter filter, LAN brand, Panasonic, and Haier actions.
import { arcDraftKey, areClipUrlsFresh, bannerHtml, bumpClipCacheVersion, busyCall, COMMON_STATE_ZH, copyText, detailsBox, detailsCss, dotPill, draftOr, esc as _esc, fieldHtml, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtFloat, fmtIsoFinishTime, fmtOptionLabel, fmtScaledValUnit, fmtUnit, fmtUptime, getClipCacheVersion, handleRouterBleAction, hasValState, isClipUrlFresh, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, openCameraArchive, openMoreInfo, opt, pickLocale, safeClipUrl, safeHrefUrl, safeImgSrc, safeSvgImg, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, swRow, syncHaWebRtcVideo, useCss } from "./view-utils.js";
import { ECO_STATE_ZH, L, MB_DOMAINS, PROTO_ICONS, PROTO_ORDER, ecoPillCls, fmtEcoState, loc } from "./ecosystems-view-i18n.js";
import { LAN_BRAND_META, LAN_BRAND_ORDER } from "./ecosystems-view-protocols.js";
import { mbCurrentFilter } from "./ecosystems-view-curator.js";
import { _updateEntityState } from "./ecosystems-view-actions-curator.js";

export async function handleEcoDevicesAction({ fn, el, ds, panel, WS, s, d, eco, locStr, ecoWs, espWs: _espWsArg }) {
  const espWs = _espWsArg || ((action, extra) => panel._ws((WS && WS.ESPHOME_ACTION) || "unihome/esphome_action", { action, ...extra }));
  if (fn === "br_overview") {
    return busyCall(panel, "bridge_overview", async () => {
      const cmd = (WS && WS.BRIDGE_OVERVIEW) || "unihome/bridge_overview";
      const ov = await panel._ws(cmd);
      d.bridge_overview = ov;
      if (ov && ov.matter_bridge) (s.eco = s.eco || {}).matter_bridge = ov.matter_bridge;
    });
  }
  if (fn === "br_expose_apply") {
    return busyCall(panel, "expose_apply", async () => {
      const cmd = (WS && WS.EXPOSE_APPLY) || "unihome/expose_apply";
      d.br_expose_res = await panel._ws(cmd, { preset: "unihome_primary_safe" });
      if (d.br_expose_res && d.br_expose_res.ok) panel._toast(`${locStr.br_expose_ok}${d.br_expose_res.counts?.exposed ?? 0}`);
    });
  }
  if (fn === "hk_setup_sheet" || fn === "hk_reset_accessory") {
    const entryId = (ds && ds.entry) || "";
    const ov = d.bridge_overview || eco.bridges_summary || {};
    const hkBridges = (ov.homekit && Array.isArray(ov.homekit.bridges)) ? ov.homekit.bridges : [];
    const targetBr = hkBridges.find((b) => b.entry_id === entryId) || hkBridges[0] || {};
    return busyCall(panel, "homekit_action", async () => {
      const cmd = (WS && WS.HOMEKIT_ACTION) || "unihome/homekit_action";
      if (fn === "hk_setup_sheet") {
        const res = await panel._ws(cmd, { action: "setup_sheet", ...(entryId ? { entry_id: entryId } : {}) });
        d.hk_sheet = res;
        if (res && Array.isArray(res.rooms)) {
          const lines = res.rooms.map((r) => `## ${r.area_name || r.area_id || "Unassigned"}\n${(r.entities || []).map((e) => `- ${e.name} (${e.entity_id})${e.needs_accessory_mode ? " [Accessory Mode]" : ""}`).join("\n")}`);
          await copyText(lines.join("\n\n"), panel, locStr.hk_sheet_copied);
        }
      } else {
        const entityIds = Array.isArray(targetBr.entity_ids) ? targetBr.entity_ids : [];
        if (!entityIds.length) return;
        const res = await panel._ws(cmd, { action: "reset_accessory", ...(entryId ? { entry_id: entryId } : {}), entity_ids: entityIds });
        d.hk_reset_res = res;
        if (res && res.ok) panel._toast(locStr.hk_reset_ok);
      }
    });
  }
  if (fn.startsWith("mp_")) {
    return busyCall(panel, "mesh_pool", async () => {
      if (fn === "mp_scan") {
        const r = await espWs("scan_proxies");
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        d.mesh_res = { label: "scan_proxies" };
      } else if (fn === "mp_add") {
        const host = String(d.mp_host || "").trim();
        if (!host) return;
        const port = parseInt(d.mp_port !== undefined ? d.mp_port : 6053, 10) || 6053;
        const payload = { host, port };
        if (String(d.mp_name || "").trim()) payload.name = String(d.mp_name).trim();
        if (String(d.mp_psk || "").trim()) payload.noise_psk = String(d.mp_psk).trim();
        const r = await espWs("add_proxy", payload);
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        d.mp_host = ""; d.mp_name = ""; d.mp_psk = "";
        panel._toast(panel.t.saved);
      } else if (fn === "mp_enable") {
        const host = String(ds.host || "").trim();
        const pid = String(ds.pid || "").trim();
        if (!host && !pid) return;
        const port = parseInt(ds.port || 6053, 10) || 6053;
        const payload = { port };
        if (pid) payload.proxy_id = pid;
        if (host) payload.host = host;
        if (ds.name) payload.name = String(ds.name).trim();
        const r = await espWs("enable_proxy", payload);
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        if (r && r.mesh_pool) eco.mesh_pool = r.mesh_pool;
        panel._toast(locStr.mp_action_ok);
      } else if (fn === "mp_remove") {
        const r = await espWs("remove_proxy", { proxy_id: ds.pid || "", host: ds.host || "" });
        if (r && Array.isArray(r.proxies)) d.mesh_proxies = r.proxies;
        panel._toast(panel.t.saved);
      } else if (fn === "mp_test") {
        d.mesh_test = await espWs("test_proxy", { proxy_id: ds.pid || "", host: ds.host || "", port: parseInt(ds.port || 6053, 10) || 6053 });
      } else if (fn === "mp_sync_keys" || fn === "mp_rotate_addr" || fn === "mp_reconnect_gatt") {
        const act = `mesh_${fn.slice(3)}`;
        const r = await espWs(act);
        if (r && r.mesh_pool) eco.mesh_pool = r.mesh_pool;
        if (fn === "mp_sync_keys") {
          const isZh = locStr.connected === "已连接";
          const kCnt = Number(r?.key_count || 0);
          const mCnt = Number(r?.mesh_device_count || 0);
          const cCnt = Number(r?.candidate_count || 0);
          const ch = String(r?.channel || "passive");
          const reason = String(r?.reason || "");
          if (!r?.keys_ready) {
            const errMap = isZh
              ? {
                  not_logged_in: "请先前往「账号与接入」登录小米账号，再同步云端 Mesh 密钥",
                  oauth_requires_qr: "当前为 OAuth 授权会话，小米 OAuth 接口不开放 BLE Mesh 密钥；请前往「账号与接入」改用米家 App「扫码登录」后重试",
                  transport_disabled: "云端 Mesh 密钥已获取，但 ESPHome Mesh 传输已关闭，请先在设置中启用后再试",
                  no_mesh_keys: "小米云端未返回可用 Mesh 密钥，请确认该账号下已配网 BLE Mesh 设备或家庭权限正常",
                }
              : {
                  not_logged_in: "Sign in to Xiaomi Cloud under Accounts first, then sync Mesh keys",
                  oauth_requires_qr: "Current OAuth session cannot fetch BLE Mesh keys; sign in via Mi Home QR scan under Accounts and retry",
                  transport_disabled: "Cloud Mesh keys synced, but ESPHome Mesh transport is disabled in settings",
                  no_mesh_keys: "Xiaomi Cloud returned no BLE Mesh keys; verify this account owns paired Mesh devices",
                };
            const msg = errMap[reason] || (isZh
              ? "未同步到云端 Mesh 密钥，请先登录小米账号或检查云端权限后重试"
              : "Mesh keys not ready — sign in to Xiaomi Cloud and try again");
            d.mesh_res = { label: act, tone: "warn", text: msg };
            panel._toast(msg);
          } else if (ch === "passive" && !cCnt) {
            const countLabel = kCnt || mCnt;
            const msg = isZh
              ? (countLabel ? `已同步 ${countLabel} 台 Mesh 密钥，等待代理扫描到 0x1828 节点` : "已同步云端 Mesh 家族密钥，等待代理扫描到 0x1828 节点")
              : (countLabel ? `Synced ${countLabel} Mesh keys; waiting for proxy 0x1828 bearer` : "Synced family Mesh keys; waiting for proxy 0x1828 bearer");
            d.mesh_res = { label: act, tone: "warn", text: msg };
            panel._toast(msg);
          } else {
            const countLabel = kCnt || mCnt;
            const msg = isZh
              ? (countLabel ? `已同步 ${countLabel} 台 Mesh 密钥 · 通道 ${ch}${cCnt ? ` · 0x1828 ×${cCnt}` : ""}` : `已同步云端 Mesh 家族密钥 · 通道 ${ch}${cCnt ? ` · 0x1828 ×${cCnt}` : ""}`)
              : (countLabel ? `Synced ${countLabel} Mesh keys · channel ${ch}${cCnt ? ` · 0x1828 ×${cCnt}` : ""}` : `Synced family Mesh keys · channel ${ch}${cCnt ? ` · 0x1828 ×${cCnt}` : ""}`);
            d.mesh_res = { label: act, tone: "ok", text: msg };
            panel._toast(msg);
          }
          if (typeof panel._rf === "function") await panel._rf(panel._initSeq);
        } else {
          d.mesh_res = { label: act };
          panel._toast(locStr.mp_action_ok);
        }
      } else if (fn === "mp_discover_join" || fn === "mp_self_heal") {
        const isJoin = fn === "mp_discover_join";
        const r = await espWs(isJoin ? "ble_discover_join" : "ble_self_heal");
        if (isJoin) {
          d.mesh_join_res = r;
          if (r && Array.isArray(r.candidates)) d.mesh_cands = r.candidates;
        } else {
          d.mesh_heal_res = r;
          if (eco.mesh_pool && Array.isArray(r?.history)) eco.mesh_pool.ble_self_heal_history = r.history;
        }
        if (r && (r.joined_count > 0 || r.healed_count > 0) && typeof panel._rf === "function") await panel._rf(panel._initSeq);
        panel._toast(locStr.mp_action_ok);
      } else if (fn === "mp_toggle_auto_join" || fn === "mp_toggle_auto_room" || fn === "mp_toggle_self_heal") {
        const [optKey, dKey, pKey] = {
          mp_toggle_auto_join: ["ble_auto_discover_join", "mp_auto_join", "auto_discover_join"],
          mp_toggle_auto_room: ["auto_assign_ble_mesh_room", "mp_auto_room", "auto_assign_room"],
          mp_toggle_self_heal: ["ble_mesh_reset_self_heal", "mp_self_heal", "ble_mesh_reset_self_heal"],
        }[fn];
        const val = !!(el && el.checked);
        const res = await panel._ws(WS.SETTINGS_SET, { options: { [optKey]: val } });
        if (res && res.options) s.settings = res.options;
        d[dKey] = val;
        if (eco.mesh_pool) eco.mesh_pool[pKey] = val;
        panel._toast(panel.t.saved);
      }
    });
  }

  if (fn.startsWith("rb_")) {
    return handleRouterBleAction({
      fn,
      ds,
      panel,
      WS,
      draft: d,
      mod: "ecosystems",
      busyKey: "mesh_pool",
      onRestoreToast: () => locStr.mp_action_ok,
    });
  }

  // Matter / Google Home bridge actions
  if (fn.startsWith("mb_")) {
    const cfg = (eco.matter_bridge && eco.matter_bridge.config) || {};
    if (fn === "mb_apply_url") {
      d.mb_base_url = ds.url || "";
      if (ds.backend && ds.backend !== "auto") d.mb_backend = ds.backend;
      return panel._render();
    }
    if (fn === "mb_preset") {
      const nextPreset = (ds && ds.preset) || "google_safe";
      d.mb_preset = nextPreset;
      if (nextPreset === "google_safe") {
        d.mb_domains = ["light", "switch", "climate", "cover", "fan"];
      } else if (nextPreset === "non_homekit") {
        const ov = d.bridge_overview || eco.bridges_summary || {};
        const hkBridges = (ov.homekit && Array.isArray(ov.homekit.bridges)) ? ov.homekit.bridges : [];
        const hkEids = [...new Set(hkBridges.flatMap((b) => Array.isArray(b.entity_ids) ? b.entity_ids : []))];
        d.mb_exc_ents = hkEids.join(", ");
      } else if (nextPreset === "custom") {
        d.mb_adv = true;
      }
      return panel._render();
    }
    if (fn === "mb_area_chip") {
      const aid = String((ds && ds.area) || "").trim();
      if (!aid) return;
      const flt = mbCurrentFilter(cfg, d);
      const set = new Set(flt.areas);
      if (set.has(aid)) set.delete(aid);
      else set.add(aid);
      d.mb_areas = [...set].join(", ");
      return panel._render();
    }
    if (fn === "mb_dom") {
      const flt = mbCurrentFilter(cfg, d);
      const set = new Set(flt.domains);
      if (ds.dom) {
        if (set.has(ds.dom)) set.delete(ds.dom);
        else set.add(ds.dom);
      }
      d.mb_domains = [...set];
      return panel._render();
    }
    if (fn === "mb_copy_export") {
      const exp = d.mb_export;
      if (exp) {
        const txt = exp.format === "yaml" ? (exp.yaml || "") : JSON.stringify(exp.config || {}, null, 2);
        await copyText(txt, panel, locStr.mb_copied);
      }
      return;
    }
    return busyCall(panel, "matter_bridge", async () => {
      if (fn === "mb_quick_setup") {
        const flt = mbCurrentFilter(cfg, d);
        const uiPreset = d.mb_preset || "google_safe";
        const reqPreset = uiPreset === "custom" ? "all_safe" : (uiPreset === "non_homekit" ? "google_safe" : uiPreset);
        const r = await ecoWs("matter_bridge", "quick_setup", { preset: reqPreset, areas: flt.areas });
        d.mb_quick = r;
        if (r && r.detected) d.mb_detect = r.detected;
        if (r && r.summary) (s.eco = s.eco || {}).matter_bridge = r.summary;
        if (r && r.ok) {
          if (uiPreset === "non_homekit" && flt.exclude_entities.length) {
            await ecoWs("matter_bridge", "save", { config: { filter: { ...flt, domains: ["light", "switch", "climate", "cover", "fan"] } } });
          }
          try {
            const ov = await panel._ws((WS && WS.BRIDGE_OVERVIEW) || "unihome/bridge_overview");
            if (ov) d.bridge_overview = ov;
          } catch {}
          panel._toast(locStr.br_quick_ok);
        }
      } else if (fn === "mb_toggle") {
        const nextEn = el && typeof el.checked === "boolean" ? el.checked : !cfg.enabled;
        const r = await ecoWs("matter_bridge", "toggle", { enabled: nextEn });
        if (r) s.eco = r;
        panel._toast(panel.t.saved);
      } else if (fn === "mb_detect") {
        d.mb_detect = await ecoWs("matter_bridge", "detect");
      } else if (fn === "mb_save") {
        const rawDisc = parseInt(d.mb_discriminator !== undefined ? d.mb_discriminator : (cfg.discriminator ?? 3840), 10);
        const patch = {
          backend: d.mb_backend !== undefined ? d.mb_backend : (cfg.backend || "auto"),
          base_url: String(d.mb_base_url !== undefined ? d.mb_base_url : (cfg.base_url || "http://127.0.0.1:8482")).trim(),
          bridge_name: String(d.mb_bridge_name !== undefined ? d.mb_bridge_name : (cfg.bridge_name || "UniHome Google Bridge")).trim(),
          bridge_port: parseInt(d.mb_bridge_port !== undefined ? d.mb_bridge_port : (cfg.bridge_port || 5540), 10) || 5540,
          country_code: String(d.mb_country_code !== undefined ? d.mb_country_code : (cfg.country_code || "CN")).trim().toUpperCase(),
          passcode: parseInt(d.mb_passcode !== undefined ? d.mb_passcode : (cfg.passcode || 20202021), 10) || 20202021,
          discriminator: Number.isFinite(rawDisc) ? Math.max(0, Math.min(4095, rawDisc)) : 3840,
          project_id: String(d.mb_project_id !== undefined ? d.mb_project_id : (cfg.project_id || "")).trim(),
          filter: mbCurrentFilter(cfg, d),
        };
        if (d.mb_clear_token) patch.clear_auth_token = true;
        else if (d.mb_auth_token) patch.auth_token = d.mb_auth_token;
        const r = await ecoWs("matter_bridge", "save", { config: patch });
        if (r) s.eco = r;
        delete d.mb_auth_token;
        delete d.mb_clear_token;
        panel._toast(panel.t.saved);
      } else if (fn === "mb_probe") {
        const r = await ecoWs("matter_bridge", "probe");
        d.mb_probe = r;
        if (r && r.summary) (s.eco = s.eco || {}).matter_bridge = r.summary;
      } else if (fn === "mb_create" || fn === "mb_update" || fn === "mb_delete" || fn === "mb_control") {
        const act = fn === "mb_create" ? "create" : fn === "mb_update" ? "update" : fn === "mb_delete" ? "delete" : "control";
        const extra = {};
        if (ds.bid) extra.bridge_id = ds.bid;
        if (act === "control") extra.bridge_action = ds.bact || "restart";
        const r = await ecoWs("matter_bridge", act, extra);
        if (r && r.probe) d.mb_probe = { ...(d.mb_probe || {}), probe: r.probe };
        panel._toast(panel.t.saved);
      } else if (fn === "mb_preview") {
        d.mb_preview = await ecoWs("matter_bridge", "preview", { config: { filter: mbCurrentFilter(cfg, d) } });
      } else if (fn === "mb_google_sync") {
        d.mb_sync_res = await ecoWs("matter_bridge", "google_sync");
      } else if (fn === "mb_export") {
        d.mb_export = await ecoWs("matter_bridge", "export", { target: ds.target || "hamh" });
      }
    });
  }

  // Multi-brand LAN Direct Hub actions
  if (fn === "lan_scan" || fn === "lan_connect_ready" || fn === "lan_import_ha") {
    return busyCall(panel, "lan_brands", async () => {
      const act = fn.slice(4);
      const r = await ecoWs("lan_brands", act);
      if (r) {
        if (r.scan) {
          d.lan_scan = {
            ...r.scan,
            discovered: Array.isArray(r.scan.discovered)
              ? r.scan.discovered.filter((x) => x && !x.configured && LAN_BRAND_ORDER.includes(x.brand))
              : [],
          };
        }
        if (r.lan_brands) {
          eco.lan_brands = r.lan_brands;
          if (act !== "scan") delete d.lan_scan;
        }
        if (act !== "scan") panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "lan_new") {
    for (const k of ["lb_host", "lb_port", "lb_name", "lb_dev_id", "lb_mac", "lb_token", "lb_key", "lb_user", "lb_pass", "lb_ver", "lb_model", "lan_probe"]) delete d[k];
    d.lb_open = true;
    return panel._render();
  }
  const syncLanScan = (r, b, host) => {
    if (!d.lan_scan) return;
    if (r && Array.isArray(r.lan_brands?.discovered)) d.lan_scan = { ...d.lan_scan, discovered: r.lan_brands.discovered };
    else if (Array.isArray(d.lan_scan.discovered)) {
      const hit = d.lan_scan.discovered.find((x) => x.brand === b && x.host === host);
      if (hit) hit.configured = true;
    }
  };
  const fillLanDraft = (b, src, devKey) => {
    d.lb_brand = b;
    d.lb_host = src.host || "";
    d.lb_port = src.port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000);
    d.lb_name = src.name || "";
    d.lb_dev_id = src[devKey] || "";
    d.lb_mac = src.mac || "";
    d.lb_model = src.model || "";
    d.lb_ver = src.ver || src.version || "";
    d.lb_user = src.username || "";
    d.lb_token = d.lb_key = d.lb_pass = "";
    d.lb_open = true;
    return panel._render();
  };
  if (fn === "lan_hue_pair") {
    const host = String((ds && ds.host) || d.lb_host || "").trim();
    if (!host) return;
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        host,
        port: parseInt((ds && ds.port) || d.lb_port || 443, 10),
        name: String((ds && ds.name) || d.lb_name || "").trim(),
        bridge_id: String((ds && ds.devid) || d.lb_dev_id || "").trim(),
      };
      const r = await ecoWs("lan_brands", "hue_pair", { brand: "hue", config: cfg });
      d.lan_probe = r ? { ...r, brand: "hue" } : null;
      if (r && r.lan_brands) {
        eco.lan_brands = r.lan_brands;
        syncLanScan(r, "hue", host);
        panel._toast(locStr.lan_hue_paired);
      }
    });
  }
  if (fn === "lan_pick_disc") return fillLanDraft(ds.brand || "gree", ds, "devid");
  if (fn === "lan_edit") {
    const b = ds.brand || "gree";
    const list = (eco.lan_brands && eco.lan_brands.brands && eco.lan_brands.brands[b] && eco.lan_brands.brands[b].devices) || [];
    const hit = list.find((x) => x.host === ds.host && (!ds.devid || x.device_id === ds.devid)) || list.find((x) => x.host === ds.host);
    return hit ? fillLanDraft(b, hit, "device_id") : undefined;
  }
  if (fn === "lan_add_ready") {
    const b = ds.brand || "gree";
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        brand: b, host: ds.host || "", port: parseInt(ds.port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000), 10),
        name: ds.name || "", device_id: ds.devid || "", mac: ds.mac || "", model: ds.model || "", version: ds.ver || "",
      };
      const r = await ecoWs("lan_brands", "save", { brand: b, config: cfg });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      syncLanScan(r, b, cfg.host);
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "lan_delete") {
    return busyCall(panel, "lan_brands", async () => {
      const r = await ecoWs("lan_brands", "delete", { brand: ds.brand || "", config: { host: ds.host || "", device_id: ds.devid || "" } });
      if (r && r.lan_brands) eco.lan_brands = r.lan_brands;
      delete d.lan_scan;
      panel._toast(panel.t.saved);
    });
  }
  if (fn === "lan_probe" || fn === "lan_save" || fn === "lan_wiz_finish") {
    const b = (ds && ds.brand) || d.lb_brand || "gree";
    const host = String((ds && ds.host) || d.lb_host || "").trim();
    if (!host) return;
    return busyCall(panel, "lan_brands", async () => {
      const cfg = {
        brand: b, host, port: parseInt((ds && ds.port) || d.lb_port || ((LAN_BRAND_META[b] && LAN_BRAND_META[b].port) || 7000), 10),
        name: String(d.lb_name || "").trim(), device_id: String((ds && ds.devid) || d.lb_dev_id || "").trim(),
        mac: String(d.lb_mac || "").trim(), model: String(d.lb_model || "").trim(), version: String(d.lb_ver || "").trim(),
      };
      if (!(ds && ds.host)) {
        if (d.lb_token) cfg.token = d.lb_token;
        if (d.lb_user) cfg.username = d.lb_user;
        if (d.lb_pass) cfg.password = d.lb_pass;
        if (b === "tuya" && d.lb_key) cfg.local_key = d.lb_key;
        else if (d.lb_key) cfg.key = d.lb_key;
      }
      const act = fn === "lan_probe" ? "probe" : "save";
      const r = await ecoWs("lan_brands", act, { brand: b, config: cfg });
      if (act === "probe") {
        d.lan_probe = r && !r.brand ? { ...r, brand: b } : r;
        if (ds && ds.host) d.lb_open = true;
      } else if (r && r.lan_brands) {
        eco.lan_brands = r.lan_brands;
        syncLanScan(r, b, host);
        delete d.lb_key; delete d.lb_token; delete d.lb_pass;
        if (fn === "lan_wiz_finish") d.wiz_open = false;
        panel._toast(panel.t.saved);
      }
    });
  }

  // Haier cloud account & discovery actions
  if (fn === "panasonic_login" || fn === "panasonic_sync" || fn === "panasonic_logout") {
    return busyCall(panel, "panasonic_cloud", async () => {
      const act = fn === "panasonic_login" ? "panasonic_cloud_login" : (fn === "panasonic_sync" ? "panasonic_cloud_sync" : "panasonic_cloud_logout");
      const cfg = fn === "panasonic_login" ? { username: String(d.pana_user || "").trim(), password: String(d.pana_pass || "") } : {};
      const r = await ecoWs("lan_brands", act, { brand: "panasonic", config: cfg });
      if (r) {
        if (r.panasonic_account) eco.panasonic_account = r.panasonic_account;
        if (r.lan_brands) eco.lan_brands = r.lan_brands;
        if (fn !== "panasonic_sync") delete d.pana_pass;
        panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "haier_pick_disc") {
    d.h_host = ds.host || "";
    d.h_port = ds.port || 56800;
    d.h_mac = ds.mac || "";
    d.h_edit_host = ds.host || "";
    return panel._render();
  }
  if (fn === "haier_login" || fn === "haier_sync" || fn === "haier_discover" || fn === "haier_logout") {
    return busyCall(panel, "haier_cloud", async () => {
      const act = fn.slice(6);
      const req = { action: act };
      if (act === "login") {
        req.username = (d.haier_user || "").trim();
        req.password = d.haier_pass || "";
        req.refresh_token = (d.haier_rtok || "").trim();
        req.access_token = (d.haier_atok || "").trim();
        req.client_id = (d.haier_cid || "").trim();
        req.app_source = d.haier_app_src || "";
      }
      const r = await panel._ws(WS.HAIER_PROBE, req);
      if (r) {
        if (r.haier_account) eco.haier_account = r.haier_account;
        if (Array.isArray(r.haier_lan)) eco.haier_lan = r.haier_lan;
        if (Array.isArray(r.discovered)) d.haier_disc = r.discovered;
        if (act === "login" || act === "logout") {
          delete d.haier_pass;
          delete d.haier_rtok;
          delete d.haier_atok;
          if (act === "logout") {
            delete d.haier_disc;
            delete d.h_key;
            s.haierProbe = null;
          }
        }
        if (r.sync_error) {
          panel._toast(`${locStr.haier_login_sync_warn}: ${r.sync_error}`);
        } else if (act !== "discover") {
          panel._toast(panel.t.saved);
        }
      }
    });
  }

  // Haier LAN multi-device CRUD & probe
  const haierList = Array.isArray(eco.haier_lan) ? eco.haier_lan : [];
  if (fn === "haier_new") {
    d.h_edit_host = "";
    d.h_host = "";
    d.h_port = 56800;
    d.h_mac = "";
    d.h_key = "";
    d.h_model = "LHPA200-1.0HU1";
    d.h_name = "";
    s.haierProbe = null;
    return panel._render();
  }
  if (fn === "haier_edit") {
    const hit = haierList.find((x) => x.host === ds.host);
    if (!hit) return;
    d.h_edit_host = hit.host;
    d.h_host = hit.host;
    d.h_port = hit.port || 56800;
    d.h_mac = hit.mac || "";
    d.h_model = hit.model || "LHPA200-1.0HU1";
    d.h_name = hit.name || "";
    d.h_key = "";
    return panel._render();
  }
  if (fn === "haier_delete") {
    const delHost = ds && ds.host;
    if (!delHost) return;
    return busyCall(panel, "haier_lan", async () => {
      const r = await panel._ws(WS.HAIER_SAVE, { delete_host: delHost });
      if (r && Array.isArray(r.haier_lan)) eco.haier_lan = r.haier_lan;
      if (d.h_host === delHost) {
        delete d.h_host; delete d.h_edit_host; delete d.h_mac; delete d.h_key; delete d.h_name;
      }
      panel._toast(panel.t.saved);
    });
  }

  const saved = (d.h_edit_host && haierList.find((x) => x.host === d.h_edit_host)) || haierList[0] || {};
  const host = (ds && ds.host) ? String(ds.host).trim() : (d.h_host !== undefined ? d.h_host : (saved.host || "")).trim();
  const payload = {
    host,
    port: (ds && ds.port ? parseInt(ds.port, 10) : parseInt(d.h_port !== undefined ? d.h_port : saved.port, 10)) || 56800,
    mac: (ds && ds.mac !== undefined ? ds.mac : (d.h_mac !== undefined ? d.h_mac : (saved.mac || ""))).trim(),
    key: ds && ds.host ? "" : (d.h_key !== undefined ? d.h_key : ""),
    model: (ds && ds.model ? ds.model : (d.h_model !== undefined ? d.h_model : (saved.model || "LHPA200-1.0HU1"))).trim(),
  };
  if (!host) return;
  return busyCall(panel, "haier_lan", async () => {
    if (fn === "haier_probe") {
      s.haierProbe = await panel._ws(WS.HAIER_PROBE, payload);
    } else if (fn === "haier_save") {
      const name = (d.h_name !== undefined ? d.h_name : (saved.name || "")).trim();
      const saveReq = { ...payload, enabled: true, keep_key: !payload.key && !!saved.has_key };
      if (name) saveReq.name = name;
      const r = await panel._ws(WS.HAIER_SAVE, saveReq);
      if (r && r.haier_lan && s.eco) s.eco.haier_lan = r.haier_lan;
      delete d.h_key;
      panel._toast(panel.t.saved);
    }
  });
}

export async function handleChange({ el, ds, panel, WS }) {
  if (!ds) return;
  if (ds.mode === "cam_arc_toggle" && ds.did) {
    const cmd = (WS && WS.ECOSYSTEM_ACTION) || "unihome/ecosystem_action";
    let r;
    try {
      r = await panel._ws(cmd, {
        protocol: "video",
        action: "archive_device_save",
        config: { did: String(ds.did), selected: !!el.checked },
      });
    } catch (err) {
      el.checked = !el.checked;
      panel._render?.();
      throw err;
    }
    const s = (panel._s ||= {});
    const eco = (s.eco ||= {});
    const d = lazyDraft(panel, "ecosystems");
    if (r && r.video) eco.video = r.video;
    for (const k of ["vid_arc_enabled", "vid_arc_mode", "vid_arc_devices"]) delete d[k];
    bumpClipCacheVersion();
    panel._toast?.(panel.t?.saved || "Saved");
    return panel._render();
  }
  if (ds.mode !== "sel_opt" || !ds.eid || !panel._hass || typeof panel._hass.callService !== "function") return;
  await panel._hass.callService("select", "select_option", { entity_id: ds.eid, option: el.value });
  _updateEntityState(panel._s || {}, ds.eid, el.value);
  return panel._render();
}
