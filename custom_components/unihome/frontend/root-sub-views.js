// Lazy-loaded root wizard, logs, import filters, keys, settings, and cloud views.
import { bannerHtml, copyText, esc as _esc, handleRouterBleAction, isZhLang, NO_AUTO, openCameraArchive, safeHrefUrl, safeImgSrc, useCss , groupBy } from "./view-utils.js";

const LOGS_CSS = `.logs{font-family:var(--code-font-family,monospace);font-size:12.5px;scrollbar-width:thin;scrollbar-color:color-mix(in oklab,var(--uh-sec) 40%,transparent) transparent;line-height:1.55;max-height:calc(100dvh - 300px);min-height:300px;overflow:auto;overflow-anchor:none;scrollbar-gutter:stable;overscroll-behavior:contain;padding:8px 0}.logs div{display:grid;grid-template-columns:auto auto 1fr;gap:10px;padding:1px 12px;white-space:pre-wrap;word-break:break-word}.logs div:hover{background:var(--um)}.logs .lv{font-weight:600;width:58px}.lv.INFO{color:var(--uh-pri)}.lv.DEBUG{color:var(--uh-sec)}.lv.WARNING{color:var(--uh-warn)}.lv.ERROR{color:var(--uh-err)}.log-diag{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-bottom:10px;font-size:12px}.log-diag .pill{font-size:11.5px}`;
export function renderLogs({ t, s, ls, LEVELS, opt, esc = _esc, icon, panel }) {
  const fmtT = (ts) => {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    return isNaN(d) ? esc(ts) : d.toTimeString().slice(0, 8);
  };
  const isZh = isZhLang(panel?._effLang?.() || "");
  const bkLv = String(s.logBackendLevel || "").toUpperCase();
  const cfgLv = String(s.logConfiguredLevel || "WARNING").toUpperCase();
  const selIdx = LEVELS.indexOf(String(s.logLevel || "").toUpperCase());
  const bkIdx = LEVELS.indexOf(bkLv);
  const captureBlocked = !!(bkLv && selIdx >= 0 && bkIdx > selIdx);
  const captureBtn = bkLv === "DEBUG"
    ? `<button class="btn sm" data-a="log_set_level" data-level="RESET">${esc(isZh ? `恢复默认 (${cfgLv})` : `Reset (${cfgLv})`)}</button>`
    : `<button class="btn sm pri" data-a="log_set_level" data-level="DEBUG">${esc(isZh ? "开启 DEBUG 采集" : "Capture DEBUG")}</button>`;
  const warnBanner = captureBlocked
    ? bannerHtml(
      icon,
      "warn",
      `<span>${esc(isZh
        ? `当前后端日志采集级别为 ${bkLv}，因此低于 ${bkLv} 的日志（含 DEBUG）不会被记录，下拉框仅作前端筛选。`
        : `Backend log capture is currently ${bkLv}; records below ${bkLv} (including DEBUG) are not emitted yet.`)}</span> <button class="btn sm pri" data-a="log_set_level" data-level="${esc(s.logLevel)}">${esc(isZh ? `一键开启后端 ${s.logLevel} 采集` : `Enable ${s.logLevel} Capture`)}</button>`,
      { style: "margin:0 0 10px" },
    )
    : "";
  const st = s.logBleStats && s.logBleStats.available ? s.logBleStats : null;
  const diagRow = `<div class="log-diag">
    <span class="pill ${bkLv === "DEBUG" ? "ok" : ""}">${esc(isZh ? "后端采集" : "Backend")}: <b>${esc(bkLv || "–")}</b></span>
    ${st ? `
      <span class="pill num">BLE ${esc(st.frames ?? 0)}</span>
      <span class="pill num">${esc(isZh ? "已发布" : "Pub")} ${esc(st.published ?? 0)}</span>
      <span class="pill num">Mesh ${esc(st.mesh_messages ?? 0)}</span>
      <span class="pill ${st.heard_devices > 0 ? "ok" : ""} num">${esc(isZh ? "已收推" : "Heard")} ${esc(st.heard_devices ?? 0)}</span>
      ${st.no_key > 0 ? `<span class="pill warn num">${esc(isZh ? "缺密钥" : "No key")} ${esc(st.no_key)}</span>` : ""}
      ${st.conflicts > 0 ? `<span class="pill warn num">${esc(isZh ? "代理槽冲突" : "Slot conflict")} ${esc(st.conflicts)}</span>` : ""}
    ` : ""}
  </div>`;
  return `${useCss(panel, "data-uh-logs-css", LOGS_CSS)}<div class="toolbar"><select data-bind="logLevel" title="${t.logs_level}">${LEVELS.map((l) => opt(l, l, s.logLevel === l)).join("")}</select>${captureBtn}<div class="search">${icon("magnify")}<input type="search" data-bind="logQ" placeholder="${t.logs_filter}" value="${esc(s.logQ)}"></div><button class="btn sm ${s.follow ? "pri" : ""}" data-a="log_follow">${icon("chevron-right", 16)}${t.logs_follow}</button><button class="btn sm" data-a="log_copy">${t.logs_copy}</button><button class="btn sm" data-a="log_reload">${icon("refresh", 16)}</button></div>${diagRow}${warnBanner}<div class="card p0"><div class="logs">${ls.length ? ls.map((l) => `<div><span class="muted">${fmtT(l.ts)}</span><span class="lv ${esc(l.level)}">${esc(l.level)}</span><span><span class="muted">${esc(l.logger || "")}</span> ${esc(l.msg)}</span></div>`).join("") : `<p class="empty">${t.logs_empty}</p>`}</div></div>`;
}


export async function getFrontendCore(hass, type) {
  try {
    const r = await hass.connection.sendMessagePromise({ type, key: "core" });
    return r && typeof r.value === "object" && r.value ? r.value : null;
  } catch {
    return null;
  }
}

export async function handleRootAction({ a, el, ds, panel, WS, eq, clone, csshArgs }) {
  const s = panel._s;
  const w = (tp, ex) => panel._ws(tp, ex);
  const so = (o) => w(WS.SETTINGS_SET, { options: o });
  const bws = (k, tp, ex) => panel._withBusy(k, () => w(tp, ex));
  const ok = () => panel._toast(panel.t.saved);
  const hubOk = () => { ok(); return panel._lp("hubs"); };
  const clrCloud = () => { panel._clr("_pollT", "_cloudDoneT"); s.cloud = null; s.oauthCode = ""; };
  switch (a) {
    case "wiz_open":
      s.wiz = panel._nw();
      if (panel._view === "root") panel._render();
      else panel._go("root");
      return false;
    case "wiz_close": s.wiz = null; panel._go("hubs"); return false;
    case "wiz_back": s.wiz.step = Math.max(1, s.wiz.step - 1); s.wiz.confirm = ""; return true;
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
      s.wiz = null; ok(); panel._go("hubs"); return false;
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
      const safeOpenUrl = safeHrefUrl(r.url);
      if (method === "oauth" && safeOpenUrl) window.open(safeOpenUrl, "_blank", "noopener,noreferrer");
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
    case "cloud_cancel": clrCloud(); return true;
    case "cloud_logout": await bws("cloud", WS.CLOUD_LOGOUT, {}); clrCloud(); ok(); return true;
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
    case "log_set_level": {
      const target = String((ds && ds.level) || "DEBUG").toUpperCase();
      const r = await w(WS.LOG_LEVEL_SET, { level: target });
      if (r) {
        if (Array.isArray(r.lines)) s.logs = r.lines;
        if (r.backend_level) s.logBackendLevel = r.backend_level;
        if (r.configured_level) s.logConfiguredLevel = r.configured_level;
        if (r.ble_stats !== undefined) s.logBleStats = r.ble_stats;
        if (["DEBUG", "INFO", "WARNING", "ERROR"].includes(target)) s.logLevel = target;
      }
      const isZh = isZhLang(panel?._effLang?.() || "");
      panel._toast(
        target === "RESET"
          ? (isZh ? `已恢复默认日志级别 (${r?.backend_level || ""})` : `Restored log level (${r?.backend_level || ""})`)
          : (isZh ? `已开启后端 ${r?.backend_level || target} 实时采集` : `Backend ${r?.backend_level || target} capture enabled`),
      );
      return true;
    }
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
    case "gw_auto_recover": {
      const next = ds.next === "1";
      const r = await bws("gw_rec", WS.GATEWAY_CONTROL, {
        gateway: ds.host,
        action: "set_auto_recover_mqtt",
        enabled: next,
      });
      const isZh = isZhLang(panel?._effLang?.() || "");
      const gws = s.status?.hubs?.gateways;
      if (Array.isArray(gws)) {
        const hit = gws.find((x) => x.host === ds.host);
        if (hit) {
          hit.auto_recover_mqtt = next;
          if (r?.recovery) hit.mqtt_recovery = r.recovery;
        }
      }
      panel._toast(
        isZh
          ? (next ? "已开启网关 MQTT 自动恢复" : "已关闭网关 MQTT 自动恢复")
          : (next ? "Gateway MQTT auto-recovery enabled" : "Gateway MQTT auto-recovery disabled"),
      );
      await panel._lp("hubs");
      return false;
    }
    case "gw_recover_mqtt": {
      const r = await bws("gw_rec", WS.GATEWAY_CONTROL, {
        gateway: ds.host,
        action: "recover_mqtt",
        dry_run: false,
      });
      const isZh = isZhLang(panel?._effLang?.() || "");
      const rec = r?.recovery || {};
      const gws = s.status?.hubs?.gateways;
      if (Array.isArray(gws)) {
        const hit = gws.find((x) => x.host === ds.host);
        if (hit && r?.recovery) hit.mqtt_recovery = r.recovery;
      }
      panel._toast(
        r?.ok
          ? (isZh ? (r?.connected ? "MQTT 已恢复并重连" : "MQTT 已恢复，正在重连…") : (r?.connected ? "MQTT recovered and reconnected" : "MQTT recovered; reconnecting…"))
          : (rec.hint || rec.reason || panel.t.error),
      );
      await panel._lp("hubs");
      return false;
    }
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

export async function handleAction({ fn, ds = {}, panel, WS }) {
  const s = panel._s;
  const isZh = panel._zh;
  const scanCmd = WS?.SYSTEM_OPTIMIZER_SCAN || "unihome/system_optimizer_scan";
  const applyCmd = WS?.SYSTEM_OPTIMIZER_APPLY || "unihome/system_optimizer_apply";
  if (fn === "set_tab") {
    const tab = ds.tab || "general";
    ((s.lazyDraft ||= {}).settings ||= {}).set_tab = tab;
    if (tab === "optimizer" && !s.setOpt && !s.migration?.optimizer) {
      await panel._withBusy("set_opt_scan", async () => {
        const res = await panel._ws(scanCmd, {});
        s.setOpt = res;
        (s.migration ||= {}).optimizer = res;
      });
    }
    panel._render(1);
    return;
  }
  if (fn === "set_opt_scan") {
    await panel._withBusy("set_opt_scan", async () => {
      const res = await panel._ws(scanCmd, {});
      s.setOpt = res;
      (s.migration ||= {}).optimizer = res;
    });
    panel._render(1);
    return;
  }
  if (fn === "set_opt_apply_safe" || fn === "set_opt_apply") {
    let payload = { apply_recommended_safe: true };
    if (fn === "set_opt_apply" && ds.payload) {
      try { payload = JSON.parse(ds.payload); } catch { payload = {}; }
    }
    await panel._withBusy("set_opt_apply", async () => {
      const applyRes = await panel._ws(applyCmd, payload);
      s.setOptRes = applyRes || null;
      const scanRes = await panel._ws(scanCmd, {});
      s.setOpt = scanRes;
      (s.migration ||= {}).optimizer = scanRes;
      panel._toast(applyRes?.restart_required ? (isZh ? "已应用；请重启 Home Assistant 使空覆盖桩生效" : "Applied; restart Home Assistant to activate override stubs") : (panel.t?.saved || "Saved"));
    });
    panel._render(1);
    return;
  }
  if (fn === "set_opt_full") {
    ((s.lazyDraft ||= {}).migration ||= {}).mig_tab = "optimizer";
    panel._go("migrate");
    return;
  }
  if (fn === "set_opt_goto") {
    const migDraft = ((s.lazyDraft ||= {}).migration ||= {});
    migDraft.mig_tab = ds.tab || (ds.guide ? "optimizer" : "migrate");
    if (ds.guide) migDraft.focus_guide = ds.guide;
    panel._go(ds.view || "migrate");
    return;
  }
  if (fn === "set_open_cameras") {
    openCameraArchive(panel, WS);
    return;
  }
  if (fn.startsWith("rb_")) {
    return handleRouterBleAction({ fn, ds, panel, WS, mod: "root", busyKey: "router_ble" });
  }
  const spec = {
    ble_self_heal: { k: "ble_heal", prop: "bleHealRes", cnt: "healed_count", fb: { ok: true, scanned_unprovisioned: 0, healed_count: 0, healed: [], history: [] }, msg: (r) => (isZh ? `已巡检重置设备：恢复 ${r?.healed_count ?? 0} 台` : `Self-heal scan finished: ${r?.healed_count ?? 0} restored`) },
    ble_discover_join: { k: "ble_join", prop: "bleJoinRes", cnt: "joined_count", fb: { ok: true, joined_count: 0, assigned_rooms: 0, candidates: [] }, msg: (r) => (isZh ? `已扫描同步：新加入 ${r?.joined_count ?? 0} 台，分配房间 ${r?.assigned_rooms ?? 0} 台` : `Synced: ${r?.joined_count ?? 0} joined, ${r?.assigned_rooms ?? 0} room(s) assigned`) },
  }[fn];
  if (!spec) return;
  const r = await panel._withBusy(spec.k, () => panel._ws(WS.ESPHOME_ACTION, { action: fn }));
  panel._s[spec.prop] = r || spec.fb;
  if (r && r[spec.cnt] > 0 && typeof panel._rf === "function") await panel._rf(panel._initSeq);
  panel._toast(spec.msg(r));
  panel._render(1);
}
