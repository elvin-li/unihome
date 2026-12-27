import { getFrontendCore, handleAction, handleRootAction, renderLogs } from "./root-sub-views.js";
export { handleAction, handleRootAction, renderLogs };
// Lazy-loaded root wizard, logs, import filters, keys, settings, and cloud views.
import { bannerHtml, esc as _esc, isZhLang, NO_AUTO, safeHrefUrl, safeImgSrc, useCss, groupBy } from "./view-utils.js";

const ROOT_CSS = `.steps{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:16px}.steps span{font-size:13px;color:var(--uh-sec);border-radius:999px;padding:6px 12px;background:var(--um)}.steps span.on{background:var(--uh-pri);color:#fff}.steps span.done{background:var(--us);color:var(--uh-pri)}ol.plan{display:grid;margin:0;padding-left:22px;gap:10px}ol.plan li{padding-left:4px}.subcard{background:color-mix(in oklab,var(--uh-s2) 36%,var(--uh-s1))}`;

export function render({ data: w, busy, esc = _esc, icon, t, panel }) {
  const stepCls = (n) => (w.step === n ? "on" : w.step > n ? "done" : "");
  const spin = busy ? icon("refresh", 16, "spin") : "";
  let body = "";
  if (w.step === 1) {
    const det = w.det;
    body = `<div class="form"><label>${t.wiz_host}<input data-bind="wiz.host" data-enter="wiz_detect" value="${esc(w.host)}" placeholder="10.0.0.20" inputmode="decimal" autocomplete="off"></label>
<label>${t.wiz_model_hint}<input data-bind="wiz.model" data-enter="wiz_detect" value="${esc(w.model)}" autocomplete="off"></label>
<div><button class="btn" data-a="wiz_detect" ${busy || !w.host.trim() ? "disabled" : ""}>${spin || icon("magnify", 16)}${t.wiz_detect}</button></div></div>
${det ? `<div class="card subcard" style="margin-top:16px"><div class="kv"><span>${t.wiz_host}</span><span><code>${esc(det.host)}</code></span><span>${t.wiz_model}</span><span><code>${esc(det.model || "–")}</code></span><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(det.profile || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(det.method || "–")}</code></span></div>
${det.recognised ? "" : bannerHtml(icon, "warn", t.wiz_unrecognised, { style: "margin:12px 0 0", size: 18 })}
${det.mqtt_open ? bannerHtml(icon, "ok", t.wiz_mqtt_open, { style: "margin:12px 0 0", size: 18 }) : ""}
<div class="acts" style="margin-top:12px">${det.mqtt_open ? `<button class="btn pri" data-a="wiz_attach" ${busy ? "disabled" : ""}>${spin || icon("check", 16)}${t.wiz_attach}</button>` : ""}<button class="btn ${det.mqtt_open ? "" : "pri"}" data-a="wiz_plan" ${busy ? "disabled" : ""}>${spin}${t.wiz_make_plan}${icon("chevron-right", 16)}</button></div></div>` : ""}`;
  } else if (w.step === 2) {
    const p = w.plan || {};
    body = `${bannerHtml(icon, "", t.wiz_plan_note, { size: 18 })}
${(p.warnings || []).map((x) => bannerHtml(icon, "warn", esc(x), { size: 18 })).join("")}
<div class="card subcard"><div class="kv" style="margin-bottom:12px"><span>${t.wiz_profile}</span><span><span class="pill pri">${esc(p.model_class || "–")}</span></span><span>${t.wiz_method}</span><span><code>${esc(p.method || "–")}</code></span></div>
<ol class="plan">${(p.steps || []).map((st) => `<li>${esc(st.description)} ${st.manual ? `<span class="pill warn">${t.wiz_manual}</span>` : ""}${st.command ? `<pre>${esc(st.command)}</pre>` : ""}</li>`).join("")}</ol></div>
<div class="acts mt"><button class="btn" data-a="wiz_back">${t.back}</button>
${p.auto_runnable ? `<button class="btn pri" data-a="wiz_to_confirm">${t.next}${icon("chevron-right", 16)}</button>` : `<span class="pill warn">${t.wiz_not_auto}</span>`}</div>`;
  } else {
    const p = w.plan || {}, r = w.result, ok = w.confirm === p.confirm_token;
    body = `${bannerHtml(icon, "err", `<p style="margin:0 0 6px">${t.wiz_safety}</p>${t.wiz_confirm_hint} <code><b>${esc(p.confirm_token)}</b></code>`, { size: 18 })}
<div class="form"><input data-bind="wiz.confirm" value="${esc(w.confirm)}" autocomplete="off" spellcheck="false" placeholder="${esc(p.confirm_token)}">
<div class="acts"><button class="btn" data-a="wiz_back">${t.back}</button><button class="btn danger" data-a="wiz_exec" ${!ok || busy ? "disabled" : ""}>${spin || icon("console", 16)}${t.wiz_execute}</button></div></div>
${r ? `<div class="card mt subcard"><h2>${r.executed && r.message === "ok" ? `<span class="ok">${icon("check")}</span>${t.wiz_done}` : `<span class="err">${icon("alert-circle-outline")}</span>${t.wiz_failed}`}</h2>${r.message && r.message !== "ok" ? `<p class="muted">${esc(r.message)}</p>` : ""}
${(r.results || []).map((x) => `<div class="row" style="display:block"><b class="${x.ok ? "ok" : "err"}">${x.ok ? "✓" : "✗"} ${esc(x.description)}</b>${x.stdout || x.stderr ? `<pre>${esc(x.stdout)}${esc(x.stderr)}</pre>` : ""}</div>`).join("")}</div>` : ""}`;
  }
  return `${useCss(panel, "data-uh-root-css", ROOT_CSS)}<div class="card" style="font-variant-numeric:tabular-nums"><h2>${icon("router-wireless")}${t.wiz_title}<span class="sp"></span><button class="ib" data-a="wiz_close" title="${esc(t.close)}">${icon("close")}</button></h2>
<div class="steps"><span class="${stepCls(1)}">${t.wiz_step_detect}</span><span class="${stepCls(2)}">${t.wiz_step_plan}</span><span class="${stepCls(3)}">${t.wiz_step_confirm}</span></div>${body}</div>`;
}

export async function loadSettings(panel) {
  const h = panel?._hass;
  if (!h?.connection?.sendMessagePromise) return;
  const isAdmin = h.user ? !!h.user.is_admin : true;
  const hasRouterBle = Array.isArray(panel._s?.status?.router_ble_proxies);
  const [uVal, sVal, stVal] = await Promise.all([
    getFrontendCore(h, "frontend/get_user_data"),
    isAdmin ? getFrontendCore(h, "frontend/get_system_data") : Promise.resolve(null),
    !hasRouterBle && typeof panel._ws === "function" ? panel._ws("unihome/status").catch(() => null) : Promise.resolve(null),
  ]);
  if (stVal && Array.isArray(stVal.router_ble_proxies)) {
    (panel._s.status ||= {}).router_ble_proxies = stVal.router_ble_proxies;
    panel._s.routerBleProxies = stVal.router_ble_proxies;
  }
  panel._s.homeDef = {
    user: uVal ?? h.userData ?? null,
    sys: sVal ?? h.systemData ?? null,
  };
}

export function renderSettings({ t, s, panel, lang, LANGS, eq, opt, icon, esc = _esc, bn }) {
  const so = s.settings;
  if (!so) return "";
  const tr = (o, d = "") => o?.[lang] || o?.en || o?.zh || d;
  const sections = groupBy(s.schema || [], (f) => f.section || "general");
  const dirty = Object.keys(s.draft).length;
  const field = (f) => {
    const v = f.key in s.draft ? s.draft[f.key] : so[f.key] ?? f.default;
    const label = tr(f.label, f.key);
    const help = tr(f.help);
    let input;
    if (f.type === "bool") {
      input = `<input type="checkbox" role="switch" data-bind="set.${esc(f.key)}" ${v ? "checked" : ""}>`;
    } else if (f.type === "select") {
      input = `<select data-bind="set.${esc(f.key)}">${(f.options || [])
        .map((o) => {
          const ov = typeof o === "object" ? o.value : o;
          const ol = typeof o === "object" ? tr(o.label, o.value) : o;
          return opt(ov, ol, String(ov) === String(v));
        })
        .join("")}</select>`;
    } else {
      const minAttr = f.min != null && f.min !== "" && Number.isFinite(Number(f.min)) ? `min="${Number(f.min)}"` : "";
      const maxAttr = f.max != null && f.max !== "" && Number.isFinite(Number(f.max)) ? `max="${Number(f.max)}"` : "";
      input = `<input type="${f.type === "int" || f.type === "float" ? "number" : f.secret ? "password" : "text"}" data-bind="set.${esc(f.key)}" value="${esc(v ?? "")}" ${minAttr} ${maxAttr} ${f.type === "float" ? 'step="any"' : ""} ${f.placeholder ? `placeholder="${esc(f.placeholder)}"` : ""} autocomplete="off">`;
    }
    return `<div class="set"><div><b>${esc(label)}${f.key in s.draft ? ' <span class="dirty">●</span>' : ""}</b>${help ? `<small>${esc(help)}</small>` : ""}</div><div>${input}</div><button class="ib" data-a="set_default" data-key="${esc(f.key)}" title="${esc(t.reset_default)}: ${esc(JSON.stringify(f.default))}" ${eq(v, f.default) ? 'style="visibility:hidden"' : ""}>${icon("refresh", 18)}</button></div>`;
  };
  const secTitle = (k) => tr(s.schema.find((x) => (x.section || "general") === k && x.section_label)?.section_label, k);
  const isZh = isZhLang(lang), isHant = lang === "zh-Hant";
  const pick3 = (en, zh, hant) => (isHant ? hant : isZh ? zh : en);
  const uCore = s.homeDef?.user ?? panel?._hass?.userData ?? null;
  const sCore = s.homeDef?.sys ?? panel?._hass?.systemData ?? null;
  const userOn = uCore?.default_panel === "unihome", sysOn = sCore?.default_panel === "unihome";
  const isAdmin = panel?._hass?.user ? !!panel._hass.user.is_admin : true;
  const busyHome = !!panel?._busy?.has?.("set_home");
  const navRow = (hint, btns) => `<div class="set nav"><div><small style="margin-top:0">${esc(hint)}</small></div><div class="acts">${btns.map((b) => `<button type="button" class="btn sm" data-a="nav" data-p="${b.p}">${esc(b.label)}</button>`).join("")}</div></div>`;
  const redirSecs = {
    zhonghong: [isZh ? "中弘/中宏网关已统一归口至「网关与中枢」管理（含实时状态、延迟与内机数）。" : "Manage the ZhongHong VRF gateway with live status and latency on Hubs & Gateways.", [{ p: "hubs", label: isZh ? "前往网关与中枢" : "Open Hubs & Gateways" }]],
    hubs: [isZh ? "本地中枢、小米中枢网关、Root 网关与 Aqara 网关均在专属页面统一配置。" : "Local hubs, central hubs, rooted gateways, and Aqara hubs are managed on their dedicated pages.", [{ p: "hubs", label: isZh ? "前往网关与中枢" : "Open Hubs & Gateways" }, { p: "ecosystems", label: isZh ? "前往多生态（Aqara）" : "Open Ecosystems (Aqara)" }]],
    ai: [isZh ? "AI 服务地址、模型、规则与语音管家均在「AI」页面统一管理。" : "AI endpoint, model, rules, and voice steward are managed on the AI tab.", [{ p: "ai", label: isZh ? "前往 AI 控制" : "Open AI Control" }]],
  };
  const renderSection = (k, fs) => {
    const fieldsHtml = (fs ?? []).map(field).join("");
    const redir = redirSecs[k];
    if (redir) {
      return `<div class="card"><h2>${esc(secTitle(k))}</h2>${navRow(redir[0], redir[1])}<details class="sub-card mt8"><summary><span>${esc(isZh ? "底层参数（高级覆盖）" : "Raw overrides (advanced)")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body">${fieldsHtml}</div></details></div>`;
    }
    const cloudTop = k === "cloud" ? navRow(isZh ? "小米账号扫码登录、OAuth 授权及会话导入均在「云账号」页面操作。" : "Sign in via QR/OAuth and manage sessions on the Cloud Account page.", [{ p: "cloud", label: isZh ? "前往云账号" : "Open Cloud Account" }]) : "";
    let bleFoot = "";
    if (k === "ble") {
      const bleBusy = !!panel?._busy?.has?.("ble_join"), healBusy = !!panel?._busy?.has?.("ble_heal");
      const jr = s.bleJoinRes || null, hr = s.bleHealRes || null;
      const healHist = Array.isArray(hr?.history) ? hr.history : (Array.isArray(s.status?.ble_self_heal_history) ? s.status.ble_self_heal_history : []);
      const cands = jr && Array.isArray(jr.candidates) ? jr.candidates : [];
      const candHtml = cands.length ? `<div class="mt8" style="display:grid;gap:6px">${cands.slice(0, 8).map((c) => {
        const badge = c.factory_reset ? (isZh ? "疑似误重置 · 自动自愈中" : "Factory reset · auto-healing") : (c.unprovisioned ? (isZh ? "待米家初次配网" : "Needs Mi Home pairing") : (c.encrypted ? (isZh ? "已捕获新广播" : "New broadcast") : (isZh ? "免密广播" : "Unencrypted")));
        return `<div class="kv"><span><b>${esc(c.name || c.model || (c.pdid ? `PDID ${c.pdid}` : c.mac))}</b> <code style="font-size:11.5px">${esc(c.mac)}</code></span><span class="muted">${esc(badge)}${c.predicted_room ? ` · ${esc(c.predicted_room)}` : ""}${c.rssi != null ? ` · ${esc(c.rssi)} dBm` : ""}</span></div>`;
      }).join("")}</div>` : "";
      const healHistHtml = healHist.length ? bannerHtml(icon, "ok", `<b>${esc(isZh ? `已自动自愈恢复 ${healHist.length} 台重置设备` : `Self-healed ${healHist.length} reset device(s)`)}</b>${healHist.slice(0, 3).map((h) => `<div class="muted" style="font-size:12px;margin-top:2px">${esc(h.name || h.mac)} (${esc(h.mac)})${h.room ? ` · ${esc(h.room)}` : ""}${h.gateway ? ` · ${esc(h.gateway)}` : ""}${h.flex_restored ? (isZh ? " · 凌动已恢复" : " · Flex restored") : ""}</div>`).join("")}`, { cls: "", style: "margin-top:8px" }) : "";
      const pm = Array.isArray(hr?.pending_manual) ? hr.pending_manual : (Array.isArray(s.status?.ble_self_heal_pending) ? s.status.ble_self_heal_pending : []);
      const pmHtml = pm.length ? bannerHtml(icon, "warn", esc(isZh ? `检测到 Mesh 1.0 重置设备（${pm.map((x) => x.name || x.mac).join("、")}）— 已保存原配置，请在米家 App 重新添加后点上方「发现并加入新设备」自动还原` : `Detected Mesh 1.0 reset (${pm.map((x) => x.name || x.mac).join(", ")}) — snapshot saved; re-add in Mi Home App then click Discover & Join to restore`), { style: "margin-top:8px" }) : "";
      const rbRows = Array.isArray(s.routerBleProxies)
        ? s.routerBleProxies
        : (Array.isArray(s.status?.router_ble_proxies) ? s.status.router_ble_proxies : []);
      const rd = s.lazyDraft?.root || {};
      const rbBusy = !!panel?._busy?.has?.("router_ble");
      const rbSpin = rbBusy ? icon("refresh", 14, "spin") : "";
      const rbProbe = s.rbProbe || null;
      const rbEditPid = String(rd.rb_edit_pid || "");
      const rbPassPh = rd.rb_has_pass ? "***" : (isZh ? "若已配置公钥可留空" : "Optional if key auth");
      const rbEn = rd.rb_enabled !== undefined ? !!rd.rb_enabled : true;
      const rbCtl = rd.rb_control !== undefined ? !!rd.rb_control : true;
      const rbShowPwd = !!rd.rb_show_pwd;
      const nA = NO_AUTO.slice(19);
      const rbListHtml = rbRows.length
        ? `<div class="rb-rows">${rbRows.map((r) => {
            const pid = String(r.proxy_id || r.host || "");
            const lbl = String(r.name || pid || "–");
            const listenOn = r.enabled !== false;
            const ctlOn = r.control_enabled !== false;
            const lCls = !listenOn ? "" : (r.connected ? "ok" : "warn");
            const lTxt = !listenOn
              ? (isZh ? "监听已停" : "Listen off")
              : (r.connected ? (isZh ? "监听中" : "Listening") : (isZh ? "连接中" : "Connecting"));
            const cCls = ctlOn ? "pri" : "";
            const cTxt = ctlOn ? (isZh ? "控制/自愈已启" : "Control RPC on") : (isZh ? "控制已关" : "Control off");
            const advTxt = r.adv_count ? ` · <span class="num">${esc(r.adv_count)} ${esc(isZh ? "广播" : "advs")}</span>` : "";
            const rssiTxt = r.last_rssi != null ? ` · <span class="num">${esc(r.last_rssi)} dBm</span>` : "";
            const errTxt = r.last_error ? ` · <span class="err">${esc(r.last_error)}</span>` : "";
            const dsAttrs = `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}" data-port="${esc(r.port ?? 22)}" data-user="${esc(r.user || "root")}"`;
            return `<div class="rb-row"><div class="name"><b>${esc(lbl)}</b><span class="rb-pills">${r.room ? `<span class="pill pri">${esc(r.room)}</span>` : ""}<span class="pill ${lCls}">${esc(lTxt)}</span><span class="pill ok">${esc(isZh ? "共存 miio_bt" : "Coexist miio_bt")}${r.miio_bt_pid ? ` #${esc(r.miio_bt_pid)}` : ""}</span><span class="pill ${cCls}">${esc(cTxt)}</span></span><small><code>${esc(r.user || "root")}@${esc(r.host || "")}:${esc(r.port ?? 22)}</code>${advTxt}${rssiTxt}${errTxt}</small></div><div class="rb-acts"><button type="button" class="btn sm ${listenOn ? "" : "pri"}" data-a="lazy" data-mod="root" data-fn="rb_toggle_listen" ${dsAttrs} data-next="${listenOn ? "0" : "1"}" aria-pressed="${listenOn}" ${rbBusy ? "disabled" : ""}>${esc(listenOn ? (isZh ? "停用监听" : "Stop Listen") : (isZh ? "启用监听" : "Start Listen"))}</button><button type="button" class="btn sm ${ctlOn ? "" : "pri"}" data-a="lazy" data-mod="root" data-fn="rb_toggle_control" ${dsAttrs} data-next="${ctlOn ? "0" : "1"}" aria-pressed="${ctlOn}" ${rbBusy ? "disabled" : ""}>${esc(ctlOn ? (isZh ? "停用控制" : "Disable Control") : (isZh ? "启用控制" : "Enable Control"))}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="rb_test" ${dsAttrs} ${rbBusy ? "disabled" : ""}>${icon("magnify", 14)}${esc(isZh ? "探测" : "Probe")}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="rb_edit" ${dsAttrs} ${rbBusy ? "disabled" : ""}>${icon("tune", 14)}${esc(isZh ? "编辑" : "Edit")}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="rb_restore" ${dsAttrs} ${rbBusy ? "disabled" : ""}>${icon("undo", 14)}${esc(isZh ? "恢复原厂" : "Restore")}</button><button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="root" data-fn="rb_remove" ${dsAttrs} ${rbBusy ? "disabled" : ""}>${icon("delete-outline", 14)}${esc(isZh ? "移除" : "Remove")}</button></div></div>`;
          }).join("")}</div>`
        : `<p class="muted mt8" style="font-size:12.5px">${esc(isZh ? "尚未添加已开启 SSH 的小米从网关/路由器。" : "No SSH-enabled Xiaomi sub-gateways configured yet.")}</p>`;
      const rbProbeHtml = rbProbe
        ? `<div role="status" aria-live="polite">${bannerHtml(
            icon,
            rbProbe.ok ? "ok" : "err",
            rbProbe.ok
              ? `<b>${esc(isZh ? "SSH 探测通过" : "SSH Probe Passed")}</b> <code>${esc(rbProbe.host || "")}</code>${rbProbe.model ? ` · ${esc(rbProbe.model)}` : ""}${rbProbe.tty_device ? ` · <code>${esc(rbProbe.tty_device)}</code>` : ""}${rbProbe.miio_bt_pid ? ` · miio_bt #${esc(rbProbe.miio_bt_pid)}` : ""} · ${esc(isZh ? (rbProbe.listen_supported ? "监听分流 ✓" : "监听不支持") : (rbProbe.listen_supported ? "Listen tap ✓" : "Listen N/A"))} · ${esc(isZh ? (rbProbe.control_supported ? "控制/自愈 RPC :54322 ✓" : "RPC :54322 不可达") : (rbProbe.control_supported ? "Control RPC :54322 ✓" : "RPC :54322 N/A"))}`
              : `<b>${esc(isZh ? "探测失败" : "Probe Failed")}</b> ${esc(rbProbe.error || t.error)}`,
            { ic: rbProbe.ok ? "check" : "alert-circle-outline", style: "margin-top:8px" },
          )}</div>`
        : "";
      const rbAddOpen = !!rbEditPid || !rbRows.length || !!rbProbe || !!String(rd.rb_host || "").trim();
      const rbSecHtml = `<div class="rb-sec"><div class="rb-hdr">${icon("router-wireless", 16)}<span>${esc(isZh ? "小米从网关蓝牙监听与控制（SSH 共存代理）" : "Xiaomi Sub-Gateway BLE Listen & Control (SSH Coexist)")}</span></div><small class="muted" style="display:block;margin-top:4px">${esc(isZh ? "仅连接用户已自行开启 SSH 的小米路由器/中枢子网关：在内存 /tmp 运行 Lua PTY 旁路并保留官方 miio_bt 子蓝牙网关；同时经 127.0.0.1:54322 miio_client 通道支持蓝牙控制与 Mesh 1.0 重置配网自愈。" : "Connects only to routers where you already enabled SSH: runs a RAM-only Lua PTY tap keeping official miio_bt intact, plus 127.0.0.1:54322 miio_client RPC for BLE control & Mesh 1.0 self-heal.")}</small>${rbProbeHtml}${rbListHtml}<details class="sub-card mt8"${rbAddOpen ? " open" : ""}><summary><span>${esc(rbEditPid ? (isZh ? "编辑路由器代理" : "Edit Router Proxy") : (isZh ? "添加 SSH 路由器子网关" : "Add SSH Router Sub-Gateway"))}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body"><div class="form-grid">${`<label class="field"><span>${esc(isZh ? "路由器 IP / 主机" : "Router Host / IP")}</span><input type="text" data-bind="lazy.root.rb_host" value="${esc(rd.rb_host ?? "")}" placeholder="10.0.0.2" inputmode="decimal" ${NO_AUTO}></label><label class="field"><span>${esc(isZh ? "SSH 端口" : "SSH Port")}</span><input type="text" inputmode="numeric" pattern="[0-9]*" data-bind="lazy.root.rb_port" value="${esc(rd.rb_port ?? 22)}" placeholder="22" autocomplete="off"></label><label class="field"><span>${esc(isZh ? "SSH 用户名" : "SSH User")}</span><input type="text" data-bind="lazy.root.rb_user" value="${esc(rd.rb_user ?? "root")}" placeholder="root" autocomplete="username" ${nA}></label><div class="field"><label for="uh-rb-pass"><span>${esc(isZh ? "SSH 密码" : "SSH Password")}</span></label><div class="pwd-wrap"><input id="uh-rb-pass" type="${rbShowPwd ? "text" : "password"}" data-bind="lazy.root.rb_pass" value="${esc(rd.rb_pass ?? "")}" placeholder="${esc(rbPassPh)}" autocomplete="new-password"><button type="button" class="btn sm pwd-btn" data-a="lazy" data-mod="root" data-fn="rb_pwd_vis" aria-pressed="${rbShowPwd}">${esc(isZh ? (rbShowPwd ? "隐藏" : "显示") : (rbShowPwd ? "Hide" : "Show"))}</button></div></div><label class="field"><span>${esc(isZh ? "名称（可选）" : "Name (optional)")}</span><input type="text" data-bind="lazy.root.rb_name" value="${esc(rd.rb_name ?? "")}" placeholder="${esc(isZh ? "如 走廊从网关 RN01" : "e.g. Hallway RN01")}" autocomplete="off"></label><label class="field"><span>${esc(isZh ? "所在房间（可选）" : "Room (optional)")}</span><input type="text" data-bind="lazy.root.rb_room" value="${esc(rd.rb_room ?? "")}" placeholder="${esc(isZh ? "如 走廊 / 次卧" : "e.g. Hallway / Bedroom")}" autocomplete="off"></label><label class="field span2"><span>${esc(isZh ? "SSH 私钥路径（可选）" : "SSH Key Path (optional)")}</span><input type="text" data-bind="lazy.root.rb_key_path" value="${esc(rd.rb_key_path ?? "")}" placeholder="~/.ssh/id_ed25519" ${NO_AUTO}></label>`}</div><div class="rb-togs"><label class="tog-row"><input type="checkbox" role="switch" class="sw" data-bind="lazy.root.rb_enabled" ${rbEn ? "checked" : ""}><span>${esc(isZh ? "启用蓝牙监听（内存 PTY 分流，保留官方 miio_bt 子蓝牙网关）" : "Enable BLE listening (RAM PTY tap, keep official miio_bt)")}</span></label><label class="tog-row"><input type="checkbox" role="switch" class="sw" data-bind="lazy.root.rb_control" ${rbCtl ? "checked" : ""}><span>${esc(isZh ? "启用蓝牙控制 / Mesh 配网自愈（经本机 127.0.0.1:54322 miio_client RPC）" : "Enable BLE control / Mesh self-heal (127.0.0.1:54322 miio_client RPC)")}</span></label></div><div class="card-foot mt8"><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="rb_probe" ${rbBusy ? "disabled" : ""}>${rbSpin || icon("magnify", 14)}${esc(isZh ? "探测能力" : "Probe")}</button><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="rb_save" ${rbBusy ? "disabled" : ""}>${rbSpin || icon(rbEditPid ? "check" : "plus", 14)}${esc(rbEditPid ? (isZh ? "保存修改" : "Save Changes") : (isZh ? "添加并应用" : "Add & Apply"))}</button>${rbEditPid ? `<button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="rb_cancel_edit" ${rbBusy ? "disabled" : ""}>${esc(t.cancel)}</button>` : ""}</div></div></details></div>`;
      bleFoot = `<div class="set nav"><div><b>${esc(isZh ? "立即扫描并同步新设备 / 自愈误重置开关" : "Discover New & Self-Heal Reset Switches")}</b><small>${esc(isZh ? "同步米家新增蓝牙/Mesh 设备与密钥；若开关或通断器被连续按压误重置，可调度就近网关重绑定并恢复名称、房间与凌动模式。" : "Sync newly paired Xiaomi BLE/Mesh devices and re-provision accidentally factory-reset switches via the nearest gateway.")}</small></div><div class="acts"><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="ble_discover_join" ${bleBusy ? "disabled" : ""}>${bleBusy ? icon("refresh", 14, "spin") : icon("bluetooth", 14)}${esc(isZh ? "发现并加入新设备" : "Discover & Join")}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="ble_self_heal" ${healBusy ? "disabled" : ""}>${icon("refresh", 14, healBusy ? "spin" : "")}${esc(isZh ? "巡检并自愈重置设备" : "Self-Heal Reset")}</button></div></div>${jr ? bannerHtml(icon, jr.joined_count > 0 || jr.assigned_rooms > 0 ? "ok" : "", `${esc(isZh ? `已加入 ${jr.joined_count ?? 0} 台新设备 · 分配房间 ${jr.assigned_rooms ?? 0} 台 · 附近新广播 ${cands.length} 台` : `Joined ${jr.joined_count ?? 0} device(s), assigned ${jr.assigned_rooms ?? 0} room(s), nearby broadcasts: ${cands.length}`)}${candHtml}`, { ic: "check", style: "margin-top:8px" }) : ""}${hr ? bannerHtml(icon, hr.healed_count > 0 ? "ok" : "", esc(isZh ? `网关巡检待配网设备 ${hr.scanned_unprovisioned ?? 0} 台 · 本次自愈恢复 ${hr.healed_count ?? 0} 台` : `Gateway unprovisioned scan: ${hr.scanned_unprovisioned ?? 0} · Healed ${hr.healed_count ?? 0} device(s)`), { ic: "refresh", style: "margin-top:8px" }) : ""}${pmHtml}${healHistHtml}${rbSecHtml}`;
    }
    return `<div class="card"><h2>${esc(secTitle(k))}</h2>${cloudTop}${fieldsHtml}${bleFoot}</div>`;
  };
  const lblUser = pick3("Set as HA Default Home Page (Current User)", "一键设为 HA 默认首页（当前账号）", "一鍵設為 HA 預設首頁（目前帳號）");
  const hlpUser = pick3("Opens UniHome directly on web and HA Companion App for this user (persisted in HA frontend.user_data).", "开启后，当前账号在电脑网页与手机 HA App 打开时将直接进入 UniHome（写入 HA 服务端 frontend.user_data，免开 F12）。", "開啟後，目前帳號在電腦網頁與手機 HA App 打開時將直接進入 UniHome（寫入 HA 伺服器 frontend.user_data）。");
  const lblSys = pick3("Set as System Default Home Page (All Users)", "设为全局系统默认首页（所有账号）", "設為全域系統預設首頁（所有帳號）");
  const hlpSys = pick3("Sets UniHome as the system-wide default home page for users without a personal override.", "为所有未单独指定默认仪表盘的家庭成员将 UniHome 设为系统默认首页（写入 frontend.system_data）。", "為所有未單獨指定預設儀表板的家庭成員將 UniHome 設為系統預設首頁（寫入 frontend.system_data）。");
  const lblCard = pick3("Lovelace Custom Card (custom:unihome-panel)", "Lovelace 自定义卡片（custom:unihome-panel）", "Lovelace 自訂卡片（custom:unihome-panel）");
  const hlpCard = pick3("Registered in the HA Card Picker — search 'UniHome' in a Panel or Sections dashboard view, or copy the YAML snippet.", "已自动注册到 HA 卡片选择器，新建「面板（单张卡片）」或「分区」视图仪表盘时可直接搜索 UniHome 选用，或复制右侧配置。", "已自動註冊到 HA 卡片選擇器，新建「面板（單張卡片）」或「分區」儀表板時可直接搜尋 UniHome 選用，或複製右側配置。");
  const homeSw = (lbl, hlp, scope, on) => `<div class="set"><div><b>${esc(lbl)}</b><small>${esc(hlp)}</small></div><div><input type="checkbox" role="switch" aria-label="${esc(lbl)}" data-ch="set_home" data-scope="${scope}" ${on ? "checked" : ""} ${busyHome ? "disabled" : ""}></div><span></span></div>`;
  const secEntries = Object.entries(sections);
  const paneMap = {
    panel: "general",
    general: "general",
    entities: "general",
    paths: "network",
    routing: "network",
    cloud: "network",
    ble: "ble",
    hubs: "ble",
    zhonghong: "ble",
    ai: "advanced",
  };
  const paneGroups = { general: [], network: [], ble: [], advanced: [] };
  for (const pair of secEntries) {
    const pid = paneMap[pair[0]] || "general";
    paneGroups[pid].push(pair);
  }
  const sd = (s.lazyDraft ||= {}).settings ||= {};
  const activeTab = ["general", "network", "ble", "optimizer", "advanced", "all"].includes(sd.set_tab) ? sd.set_tab : "general";
  const tabDefs = [
    ["general", pick3("General & Panel", "常规与界面", "常規與介面")],
    ["network", pick3("Network & Routing", "连接与路由", "連線與路由")],
    ["ble", pick3("Bluetooth & Hubs", "蓝牙与网关", "藍牙與閘道")],
    ["optimizer", pick3("System Optimize & Takeover", "系统优化与接管", "系統最佳化與接管")],
    ["advanced", pick3("AI & Advanced", "AI 与高级", "AI 與進階")],
    ["all", pick3("All Settings", "全部", "全部")],
  ];
  const tabBar = `<div class="set-tabs" role="tablist" aria-label="${esc(t.nav_settings || "Settings")}">${tabDefs.map(([id, lbl]) => `<button type="button" role="tab" aria-selected="${activeTab === id}" class="chip ${activeTab === id ? "on" : ""}" data-a="lazy" data-mod="root" data-fn="set_tab" data-tab="${id}">${esc(lbl)}</button>`).join("")}</div>`;
  const isPaneActive = (pid) => activeTab === "all" || activeTab === pid;
  const paneHidden = (pid) => (!isPaneActive(pid) ? " hidden" : "");

  const renderGroupSecs = (pairs) => pairs.map(([k, fs]) => renderSection(k, fs)).join("");
  const networkHtml = isPaneActive("network") ? renderGroupSecs(paneGroups.network) : "";
  const bleHtml = isPaneActive("ble")
    ? (() => {
        const bleList = paneGroups.ble.filter(([k]) => !(k in redirSecs));
        const bleRedir = paneGroups.ble.filter(([k]) => k in redirSecs);
        const bleRedirGrid = bleRedir.length ? `<div class="grid g2" style="align-items:start">${renderGroupSecs(bleRedir)}</div>` : "";
        return `${renderGroupSecs(bleList)}${bleRedirGrid}`;
      })()
    : "";
  const generalHtml = isPaneActive("general")
    ? (() => {
        const panelCard = `<div class="card"><h2>${icon("translate")}${t.settings_panel}</h2><div class="set"><div><b>${t.language}</b></div><div><select data-bind="lang">${opt("auto", t.lang_auto, s.langPref === "auto")}${LANGS.map(([code, name]) => opt(code, name, s.langPref === code)).join("")}</select></div><span></span></div>${homeSw(lblUser, hlpUser, "user", userOn)}${isAdmin ? homeSw(lblSys, hlpSys, "system", sysOn) : ""}<div class="set nav"><div><b>${esc(lblCard)}</b><small>${esc(hlpCard)}</small></div><div class="acts" style="justify-content:flex-end"><code style="font-size:12px">custom:unihome-panel</code><button type="button" class="btn sm" data-a="set_card_copy">${t.logs_copy}</button></div></div></div>`;
        const videoCard = `<article class="card"><h2>${icon("camera-outline")}${esc(pick3("Cameras & Local Clip Archive", "安防摄像与本地录像归档", "安防攝影與本地錄影歸檔"))}</h2><div class="set nav"><div><b>${esc(pick3("Manage cameras, Mi P2P auth, RTSP, and Xiaomi event clip storage", "管理摄像机、米家 P2P 授权、RTSP 与小米事件录像本地存储", "管理攝影機、米家 P2P 授權、RTSP 與小米事件錄影本地儲存"))}</b><small>${esc(pick3("Configure storage directory (local / SD card / NAS), capacity cap, and playback; also accessible from Ecosystems → Cameras or Media → UniHome.", "可自定义保存目录（本机 / SD 卡 / NAS）、容量上限与回放；也可从顶部「多生态 → 安防摄像」或 HA 左侧「媒体 → UniHome」进入。", "可自訂儲存目錄、容量上限與回放；亦可從頂部「多生態 → 安防攝影」進入。"))}</small></div><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="set_open_cameras">${icon("camera-outline", 14)}${esc(pick3("Open Camera Settings", "前往摄像机设置", "前往攝影機設定"))}</button></div></article>`;
        return `${panelCard}${videoCard}${renderGroupSecs(paneGroups.general)}`;
      })()
    : "";
  const optimizerCard = isPaneActive("optimizer")
    ? (() => {
        const optData = s.setOpt || s.migration?.optimizer || null;
        const optBusy = !!(panel?._busy?.has?.("set_opt_scan") || panel?._busy?.has?.("set_opt_apply"));
        const optMem = optData?.memory || {};
        const optIo = optData?.rust_io_hub || {};
        const optPlan = Array.isArray(optData?.takeover_plan) ? optData.takeover_plan : [];
        const optStubs = Array.isArray(optData?.override_stubs) ? optData.override_stubs : [];
        const optUnusedCc = Array.isArray(optData?.unused_custom_components) ? optData.unused_custom_components : [];
        const optSafeCount = Number(optData?.recommended_safe_count || 0);
        const optEstMb = Number(optData?.estimated_savings_mb || 0);
        const optRes = s.setOptRes || null;
        return `<article class="card"><h2>${icon("flash")}${esc(pick3("Auto-Detect, Optimize & Takeover (Universal HA)", "全系统自动检测 · 瘦身优化与生态接管", "全系統自動偵測 · 瘦身最佳化與生態接管"))}<span class="sp"></span><span class="acts"><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_scan" ${optBusy ? "disabled" : ""}>${icon("refresh", 14, panel?._busy?.has?.("set_opt_scan") ? "spin" : "")}${esc(pick3("Detect Now", "立即扫描检测", "立即掃描偵測"))}</button><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="set_opt_apply_safe" ${optBusy ? "disabled" : ""}>${icon("flash", 14)}${esc(pick3("One-Click Safe Optimize & Takeover", "一键安全优化与接管", "一鍵安全最佳化與接管"))}${optSafeCount ? ` (${optSafeCount})` : ""}</button></span></h2><p class="muted">${esc(pick3("Automatically inspects installed integrations, redundant hubs, switch_as_x/UPnP helpers, ignored mDNS heavy stacks, and Rust IoHub status on any HA install.", "适用于任意一台全新或存量 HA：自动识别已安装集成、可由 UniHome 接管的助手与协议栈、零引用冗余条目、未使用目录及 Rust IoHub 吞吐状态。", "適用於任意一台全新或存量 HA：自動識別已安裝整合、可由 UniHome 接管的助手與協定堆疊、零引用冗餘項目及 Rust IoHub 狀態。"))}</p>${optRes?.restart_required ? bannerHtml(icon, "warn", esc(pick3("Override stub changed — restart Home Assistant to unload legacy Python extensions.", "已更新空覆盖桩，请重启 Home Assistant 以彻底卸载旧 Python 扩展依赖。", "已更新空覆蓋樁，請重啟 Home Assistant 以卸載舊 Python 擴充。")), { style: "margin-bottom:10px" }) : ""}${!optData ? `<div class="empty" style="padding:16px"><p>${esc(pick3("Click Detect Now to inspect this Home Assistant system and generate tailored one-click optimizations.", "点击右上角「立即扫描检测」开始体检当前系统并生成专属接管与瘦身方案。", "點擊右上角「立即掃描偵測」開始體檢目前系統。"))}</p></div>` : `<div class="set-opt-pills"><span class="pill pri">RSS ${esc(optMem.rss_mb != null && optMem.rss_mb !== "" && Number.isFinite(Number(optMem.rss_mb)) ? `${Number(optMem.rss_mb).toFixed(1)} MB` : "–")}</span><span class="pill">${esc(String(optMem.runtime_kind || "native").toUpperCase())} · ${esc(optMem.python_alloc || "pymalloc")} / ${esc(optMem.c_allocator || "unknown")}</span><span class="pill ${optIo.active ? "ok" : ""}">Rust IoHub ${optIo.active ? esc(`ESP ${optIo.esphome_conns || 0} · Tap ${optIo.hci_taps || 0}${optIo.mqtt_conns ? ` · MQTT ${optIo.mqtt_conns}` : ""}${optIo.tcp_conns ? ` · TCP ${optIo.tcp_conns}` : ""}${optIo.udp_conns ? ` · UDP ${optIo.udp_conns}` : ""}${optIo.ws_conns ? ` · WS ${optIo.ws_conns}` : ""} · BLE丢弃 ${(optIo.ble_dropped_filter || 0) + (optIo.ble_dropped_dedup || 0)}`) : esc(pick3("Idle", "待命", "待命"))}</span>${optIo.bridge_only_count ? `<span class="pill pri">${esc(pick3(`Bridge-only ${optIo.bridge_only_count}`, `仅桥接设备 ${optIo.bridge_only_count}`, `僅橋接設備 ${optIo.bridge_only_count}`))}</span>` : ""}${optEstMb > 0 ? `<span class="pill ok">${esc(pick3(`Est. safe savings ~${optEstMb} MB`, `安全可释放约 ${optEstMb} MB`, `安全可釋放約 ${optEstMb} MB`))}</span>` : ""}</div><div class="mt10">${optPlan.length ? optPlan.map((it) => `<div class="row"><div class="name"><b>${esc(isZh ? (it.title_zh || it.title) : it.title)}</b><small>${esc(isZh ? (it.description_zh || it.description) : it.description)}</small></div><div class="acts">${it.estimated_mb ? `<span class="pill">${esc(`~${it.estimated_mb} MB`)}</span>` : ""}<span class="pill ${it.safe ? "ok" : "warn"}">${esc(it.safe ? pick3("Safe", "安全自动", "安全自動") : pick3("Guided", "按需操作", "按需操作"))}</span>${it.action_kind === "apply" ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="set_opt_apply" data-payload="${esc(JSON.stringify(it.apply_payload || {}))}" ${optBusy ? "disabled" : ""}>${esc(pick3("Apply", "立即执行", "立即執行"))}</button>` : (() => { const guide = it.target_guide || (it.id === "mcp_sidecar_offload" ? "mcp_sidecar" : it.id === "voice_pipeline_slim" ? "voice_pipeline_slim" : ""); const subtab = it.target_subtab || (it.id === "migrate_xiaomi_ecosystems" ? "migrate" : guide ? "optimizer" : ""); const view = it.target_view || "migrate"; return (guide || subtab) ? `<button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_goto" data-view="${esc(view)}" data-tab="${esc(subtab)}" data-guide="${esc(guide)}">${esc(pick3("Open", "前往处理", "前往處理"))}</button>` : `<button type="button" class="btn sm" data-a="nav" data-p="${esc(view)}">${esc(pick3("Open", "前往处理", "前往處理"))}</button>`; })()}</div></div>`).join("") : `<div class="banner ok" style="margin-top:8px">${icon("check", 16)}<span>${esc(pick3("No pending redundant integrations or safe takeovers detected.", "当前系统已高度精简，未发现待清理冗余项。", "目前系統已精簡，無待清理項目。"))}</span></div>`}</div>${optStubs.length ? `<div class="mt10"><small class="muted">${esc(pick3("Zero-Dependency Override Stubs (prevents mDNS loading legacy stacks):", "零依赖空覆盖桩（阻止 HA 发现时预加载重型依赖）：", "零依賴空覆蓋樁："))}</small><div class="set-opt-pills">${optStubs.map((sb) => `<span class="pill ${sb.installed ? "ok" : (sb.conflict_custom ? "warn" : "")}"><code>${esc(sb.domain)}</code> · ${esc(sb.installed ? pick3("Installed", "已安装", "已安裝") : (sb.conflict_custom ? pick3("Custom Dir Exists", "存在自定义目录", "存在自訂目錄") : pick3("Not Installed", "未安装", "未安裝")))}</span>${!sb.conflict_custom ? (sb.installed ? `<button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_apply" data-payload="${esc(JSON.stringify({ remove_stub_domains: [sb.domain] }))}" ${optBusy ? "disabled" : ""}>${esc(pick3("Remove", "移除", "移除"))}</button>` : `<button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_apply" data-payload="${esc(JSON.stringify({ install_stub_domains: [sb.domain] }))}" ${optBusy ? "disabled" : ""}>${esc(pick3("Install Stub", "安装空桩", "安裝空樁"))}</button>`) : ""}`).join("")}</div></div>` : ""}${optUnusedCc.length ? `<div class="mt10"><small class="muted">${esc(pick3("Unused custom_components directories:", "未使用的 custom_components 目录：", "未使用的目錄："))}</small><div class="acts mt8">${optUnusedCc.map((c) => `<code>${esc(c.domain)}</code>`).join(" ") }<button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_apply" data-payload="${esc(JSON.stringify({ archive_custom_components: optUnusedCc.map((c) => c.domain) }))}" ${optBusy ? "disabled" : ""}>${esc(pick3("Archive Unused Dirs", "一键归档未使用目录", "一鍵歸檔"))}</button></div></div>` : ""}`}<div class="acts mt10"><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_opt_full">${icon("swap-horizontal", 14)}${esc(pick3("Open Full System Optimizer & Guides", "打开完整 HAOS 体检、依赖清单与配置指南", "開啟完整系統體檢與指南"))}</button></div></article>`;
      })()
    : "";
  const advancedHtml = isPaneActive("advanced")
    ? `${renderGroupSecs(paneGroups.advanced)}<article class="card"><h2>${icon("tune")}${esc(pick3("Common Management Shortcuts", "常用管理入口", "常用管理入口"))}</h2><div class="set-shortcuts"><button type="button" class="btn sm" data-a="nav" data-p="import">${icon("view-dashboard-outline", 14)}${esc(t.nav_import || "Import & Bridge-Only Filters")}</button><button type="button" class="btn sm" data-a="nav" data-p="ecosystems">${icon("home-import-outline", 14)}${esc(t.nav_ecosystems || "Ecosystems & SmartCore")}</button><button type="button" class="btn sm" data-a="lazy" data-mod="root" data-fn="set_open_cameras">${icon("camera-outline", 14)}${esc(pick3("Cameras & Local Archive", "安防摄像与本地录像", "安防攝影與本地錄影"))}</button><button type="button" class="btn sm" data-a="nav" data-p="migrate">${icon("swap-horizontal", 14)}${esc(t.nav_migrate || "Migration & Rollback")}</button><button type="button" class="btn sm" data-a="nav" data-p="customizes">${icon("tune", 14)}${esc(t.nav_customizes || "Model Customizes")}</button><button type="button" class="btn sm" data-a="nav" data-p="logs">${icon("text-box-outline", 14)}${esc(t.nav_logs || "Logs")}</button></div></article>`
    : "";

  return `${useCss(panel, "data-uh-root-sub-css", SUB_CSS)}${bn(t.settings_hint)}${tabBar}<div class="grid g1"><div class="set-pane grid g1" data-pane="network"${paneHidden("network")}>${networkHtml}</div><div class="set-pane grid g1" data-pane="ble"${paneHidden("ble")}>${bleHtml}</div><div class="set-pane grid g1" data-pane="general"${paneHidden("general")}>${generalHtml}</div><div class="set-pane grid g1" data-pane="optimizer"${paneHidden("optimizer")}>${optimizerCard}</div><div class="set-pane grid g1" data-pane="advanced"${paneHidden("advanced")}>${advancedHtml}</div></div>${dirty ? `<div class="card mt acts sticky-foot"><span class="dirty">● ${t.changed} (${dirty})</span><span class="sp"></span><button class="btn" data-a="set_discard">${t.cancel}</button><button class="btn pri" data-a="set_save">${t.save}</button></div>` : ""}`;
}

const REG_ZH = {
  cn: "中国大陆 (cn)",
  de: "欧洲德国 (de)",
  i2: "印度 (i2)",
  ru: "俄罗斯 (ru)",
  sg: "新加坡 (sg)",
  us: "美国 (us)",
};

function fmtAgo(ts, t) {
  if (!ts) return t.never;
  const sec = Math.max(0, Date.now() / 1000 - ts);
  if (sec < 60) return `${Math.round(sec)} ${t.ago_s}`;
  if (sec < 3600) return `${Math.round(sec / 60)} ${t.ago_m}`;
  return `${Math.round(sec / 3600)} ${t.ago_h}`;
}

export function renderCloud({ t, s, busy, opt, icon, esc = _esc, bn, zh, panel }) {
  const c = s.status?.cloud || {};
  const f = s.cloud;
  const region = s.cloudRegion || c.region || "cn";
  let flow = "";
  if (f) {
    const left = Math.max(0, Math.round((f.expires_in || 0) - (Date.now() - f.t0) / 1000));
    const safeUrl = safeHrefUrl(f.url);
    const safeQr = safeImgSrc(f.qr_image_url);
    const lnk = safeUrl ? `<p><a href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>` : "";
    if (f.state === "pending" && f.method !== "oauth") {
      flow = `<div class="qr">${safeQr ? `<img src="${esc(safeQr)}" alt="QR" referrerpolicy="no-referrer">` : `<div class="ph">${icon("qrcode", 80)}</div>`}<div><p><b>${t.cloud_scan}</b></p><p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_waiting}${left ? ` <span class="num">${left}s</span>` : ""}</p>${lnk}<button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
    } else if (f.state === "pending") {
      flow = `<p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_oauth_hint}</p>${lnk}<div class="form"><input data-bind="oauthCode" value="${esc(s.oauthCode || "")}" placeholder="${esc(t.cloud_oauth_paste)}" autocomplete="off" spellcheck="false"><div class="acts"><button class="btn pri sm" data-a="cloud_oauth_submit" ${busy ? "disabled" : ""}>${esc(t.cloud_oauth_submit)}</button><button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
    } else if (f.state === "done") {
      flow = bn(t.cloud_ok, "", "check");
    } else {
      flow =
        bn(f.state === "expired" ? t.cloud_expired : esc(f.error || t.error), "err", "alert-circle-outline") +
        `<div class="acts"><button class="btn pri" data-a="cloud_start" data-method="${esc(f.method || "qr")}">${icon("qrcode", 16)}${f.method === "oauth" ? t.cloud_oauth : t.cloud_login}</button><button class="btn" data-a="cloud_cancel">${t.cancel}</button></div>`;
    }
  }
  const xhList = Array.isArray(s.xhAccounts) ? s.xhAccounts : null;
  const xhRows = xhList
    ? (xhList.length
        ? `<div class="kv" style="margin-top:10px">${xhList.map((a) => `<span>${esc(a.nick_name || a.user)} <small class="muted">(${esc(a.region)}${a.active ? ` · ${zh ? "xiaomi_home 已启用" : "active"}` : ""})</small></span><button type="button" class="btn sm" data-a="cloud_xh_import" data-uid="${esc(a.user_id)}" data-region="${esc(a.region)}" ${busy ? "disabled" : ""}>${zh ? "导入此账号" : "Import"}</button>`).join("")}</div>`
        : `<p class="muted" style="margin-top:8px">${zh ? "本机未检测到其他 xiaomi_home 账号缓存。" : "No xiaomi_home account storage found."}</p>`)
    : "";
  const xhBlock = `<div class="acts" style="margin-top:10px"><button type="button" class="btn sm" data-a="cloud_xh_scan" ${busy ? "disabled" : ""}>${icon("swap-horizontal", 15)}${zh ? "检测本机 xiaomi_home 多账号" : "Detect xiaomi_home accounts"}</button></div>${xhRows}`;
  const hz = s.status?.hubs?.zhonghong || {};
  const zhBadge = hz.host
    ? `<span class="pill ${hz.connected ? "ok" : ""}"><span class="dot"></span><code>${esc(hz.host)}</code> · ${esc(hz.connected ? t.state_connected : (zh ? "已配置" : "Configured"))}</span>`
    : `<span class="pill">${esc(zh ? "未配置" : "Unconfigured")}</span>`;
  const ecoRows = [
    [zh ? "中弘/中宏网关与本地中枢" : "ZhongHong VRF & Local Hubs", zh ? "中弘空调网关 IP/端口、小米本地中枢与 Root 网关均在此统一配置。" : "Configure ZhongHong VRF, Xiaomi local/central hubs, and rooted gateways.", "hubs", zh ? "前往网关与中枢" : "Open Hubs & Gateways", zhBadge],
    [zh ? "海尔智家 / 博西 Home Connect / 绿米 Aqara / 多品牌直连" : "Haier / Bosch Home Connect / Aqara / LAN Direct", zh ? "海尔账密、博西 OAuth 与密钥导入、Aqara 及多品牌局域网直连统一管理。" : "Manage Haier cloud, Home Connect OAuth, Aqara LAN keys, and multi-brand LAN.", "ecosystems", zh ? "前往多生态" : "Open Ecosystems", ""],
    [zh ? "国网 / 南网电费账号" : "SGCC / CSG Utility Accounts", zh ? "国家电网户号凭证与南方电网扫码/短信登录。" : "Configure State Grid credentials and China Southern Power Grid login.", "energy", zh ? "前往能源" : "Open Energy", ""],
    [zh ? "AI 服务与 API 密钥" : "AI Service & API Keys", zh ? "大模型接口地址、API 密钥与语音管家。" : "Configure LLM endpoints, API keys, and voice steward.", "ai", zh ? "前往 AI" : "Open AI", ""],
  ];
  const ecoDir = `<div class="card mt"><h2>${icon("hub")}${esc(zh ? "其他生态账号与网关入口" : "Other Ecosystem Accounts & Gateways")}</h2><div class="grid g2" style="gap:10px;align-items:start">${ecoRows.map(([ttl, desc, p, btn, badge]) => `<div class="subcard" style="padding:12px 14px;border:1px solid var(--uh-div);border-radius:12px;display:grid;gap:8px"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap"><b>${esc(ttl)}</b>${badge || ""}</div><small class="muted">${esc(desc)}</small><div><button type="button" class="btn sm" data-a="nav" data-p="${p}">${esc(btn)}</button></div></div>`).join("")}</div></div>`;
  return `${useCss(panel, "data-uh-root-sub-css", SUB_CSS)}<div class="grid g2"><div class="card"><h2>${icon("account-circle-outline")}${t.cloud_status}<span class="sp"></span>${c.logged_in ? `<span class="pill ok">${t.logged_in}</span>` : `<span class="pill warn">${t.not_logged_in}</span>`}</h2><div class="kv">${c.logged_in ? `<span>${t.cloud_user}</span><span>${esc(c.user || "–")}</span>` : ""}<span>${t.cloud_region}</span><span>${esc(c.region || region)}</span>${c.logged_in ? `<span>${t.cloud_devices}</span><span class="num">${c.devices ?? "–"}</span><span>${t.cloud_last_sync}</span><span>${fmtAgo(c.last_sync, t)}</span>` : ""}</div><p class="muted">${t.cloud_fills}</p>${c.logged_in ? `<div class="acts"><button type="button" class="btn sm" data-a="nav" data-p="import">${icon("view-dashboard-outline", 15)}${esc(t.nav_import)}</button><button type="button" class="btn sm" data-a="cloud_logout" ${busy ? "disabled" : ""}>${zh ? "退出当前账号" : "Sign out"}</button></div>` : ""}${xhBlock}</div><div class="card"><h2>${icon("qrcode")}${c.logged_in ? t.cloud_relogin : t.cloud_login}</h2>${f ? flow : `<div class="form"><label>${t.cloud_region}<select data-bind="region">${Object.entries(REG_ZH).map(([r, l]) => opt(r, zh ? l : r, r === region)).join("")}</select></label><div class="acts"><button type="button" class="btn pri" data-a="cloud_start" data-method="qr" ${busy ? "disabled" : ""}>${busy ? icon("refresh", 16, "spin") : icon("qrcode", 16)}${t.cloud_login}</button>${(c.methods || []).includes("oauth") ? `<button type="button" class="btn" data-a="cloud_start" data-method="oauth" ${busy ? "disabled" : ""}>${t.cloud_oauth}</button>` : ""}</div><p class="muted" style="margin-top:10px;font-size:12px">${zh ? "提示：若同时保留官方/原版 xiaomi_home 在线，建议用「扫码登录」创建独立会话，避免共享 refresh_token 刷新互踢。" : "Tip: Scanning QR here creates an independent session so OAuth refresh_token rotation will not conflict with an active xiaomi_home integration."}</p></div>`}</div></div>${ecoDir}`;
}

export const SUB_CSS = `.qr{display:flex;align-items:center;flex-wrap:wrap;gap:20px}.qr img,.qr .ph{width:200px;height:200px;border-radius:12px;background:#fff;padding:8px;border:1px solid var(--uh-div);display:inline-flex;align-items:center;justify-content:center;color:var(--uh-sec)}.sticky-foot{position:sticky;bottom:calc(12px + env(safe-area-inset-bottom,0px));z-index:2;padding:12px 18px;border-radius:14px;background:color-mix(in oklab,var(--uh-s1) 94%,transparent);border:1px solid var(--upb);backdrop-filter:blur(12px);box-shadow:0 4px 16px light-dark(rgba(15,23,42,.08),rgba(0,0,0,.36))}.dirty{color:var(--uh-warn);font-size:13px}.kin{width:250px;font-family:var(--code-font-family,monospace);font-size:12.5px}.set{display:grid;grid-template-columns:minmax(0,1fr) minmax(150px,210px) 36px;gap:8px 12px;align-items:center;padding:11px 0;border-top:1px solid var(--uh-div)}.set:first-of-type{border-top:0}.set input[type=checkbox]{justify-self:end;display:block;margin-inline-start:auto;flex:none;appearance:none;position:relative;width:40px;height:22px;min-width:40px;min-height:0;padding:0;border-radius:999px;border:1.5px solid var(--uh-bdr);background:var(--um);cursor:pointer;transition:background .15s,border-color .15s}.set input[type=checkbox]::before{content:"";position:absolute;top:50%;left:2px;width:15px;height:15px;border-radius:50%;background:#fff;border:1px solid var(--uh-div);transform:translateY(-50%);transition:transform .15s}.set input[type=checkbox]:checked{background:var(--uh-pri);border-color:var(--uh-pri)}.set input[type=checkbox]:checked::before{transform:translate(18px,-50%);border-color:transparent}.set input[type=checkbox]:focus-visible{outline:2px solid var(--uh-pri);outline-offset:2px}.set b{font-weight:500;font-size:14px}.set small{display:block;font-size:12px;margin-top:2px;color:var(--uh-sec)}.set input:not([type=checkbox]),.set select{width:100%}.flt-sec{padding:14px 0;border-top:1px solid var(--uh-div)}.flt-sec:first-of-type{border-top:0;padding-top:4px}.flt-hd{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px}.flt-hd select{width:auto;min-height:32px;padding:4px 12px;font-size:12.5px;border-radius:999px;background:var(--uh-s2);border-color:var(--uh-div);font-weight:500}.chips label{position:relative;display:inline-flex;align-items:center;gap:5px;font-size:13px;font-weight:500;padding:6px 13px;min-height:34px;border-radius:999px;background:var(--uh-s2);border:1.5px solid var(--uh-div);color:var(--uh-pt);max-width:100%;overflow-wrap:anywhere;cursor:pointer;transition:background .15s,border-color .15s}.chips label:hover{border-color:var(--upb)}.chips label.on{background:var(--us);border-color:var(--uh-pri);color:var(--uh-pri);font-weight:600}.chips label.on::before{content:"✓";font-size:11.5px;font-weight:700}.chips label:focus-within{outline:2px solid var(--uh-pri);outline-offset:2px}.chips input{position:absolute;opacity:0;width:1px;height:1px;pointer-events:none}.btn{white-space:nowrap}.set.nav{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px 16px}.set.nav>:first-child{flex:1 1 240px;min-inline-size:0}.rb-sec{margin-top:12px;padding-top:12px;border-top:1px solid var(--uh-div)}.rb-hdr{display:flex;align-items:center;gap:6px;font-weight:600;font-size:14px}.rb-rows{display:grid;gap:8px;margin-top:8px}.rb-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 12px;padding:10px 12px;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s2)}.rb-row .name{flex:1 1 240px;min-inline-size:0}.rb-row .name small{display:block;font-size:12px;color:var(--uh-sec);margin-top:3px}.rb-pills{display:inline-flex;flex-wrap:wrap;gap:5px;margin-inline-start:6px;vertical-align:middle}.rb-togs{display:grid;gap:6px;margin-top:10px}.rb-acts{display:flex;flex-wrap:wrap;gap:6px}.mt8{margin-top:8px}.mt10{margin-top:10px}.set-tabs{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}.set-pane[hidden]{display:none !important}.set-pane[data-pane="general"]{order:-1}.set-shortcuts{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}.set-opt-pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}@container(max-width:480px){.set{grid-template-columns:1fr auto}.set>:nth-child(2){grid-column:1/-1;grid-row:2}}@media(max-width:640px){.kform{flex-wrap:nowrap}.kin{flex:1;min-width:0;width:auto}}`;

const FCATS = ["rooms", "connection", "models", "devices"];

export function renderImport({ t, s, eq, opt, icon, esc = _esc, bn, panel }) {
  const f = s.flt;
  if (!f) return "";
  const d = f.draft;
  const ch = f.choices || {};
  const pv = f.preview || {};
  const dirty = !eq(d, f.saved);
  const chip = (bind, v, label, on) =>
    `<label class="${on ? "on" : ""}" title="${esc(v)}"><input type="checkbox" data-bind="${bind}" data-v="${esc(v)}" ${on ? "checked" : ""}>${esc(label)}</label>`;
  const homes = ch.homes || [];
  const selHomes = new Set(d.homes || []);
  const allDevs = ch.devices || [];
  const useHome = selHomes.size && allDevs.some((x) => x.home);
  const scoped = useHome ? allDevs.filter((x) => !x.home || selHomes.has(x.home)) : allDevs;
  const countMaps = useHome
    ? (() => {
        const maps = { rooms: new Map(), models: new Map(), connection: new Map() };
        for (const x of scoped) {
          if (x.room) maps.rooms.set(x.room, (maps.rooms.get(x.room) || 0) + 1);
          if (x.model) maps.models.set(x.model, (maps.models.get(x.model) || 0) + 1);
          if (x.connection) maps.connection.set(x.connection, (maps.connection.get(x.connection) || 0) + 1);
        }
        const toSorted = (m) => [...m.entries()].sort((a, b) => a[0].localeCompare(b[0])).map(([value, count]) => ({ value, count }));
        return { rooms: toSorted(maps.rooms), models: toSorted(maps.models), connection: toSorted(maps.connection) };
      })()
    : null;
  const allDevIds = new Set(allDevs.map((x) => x.did));
  const scopedIds = useHome ? new Set(scoped.map((x) => x.did)) : allDevIds;
  const toDevOpt = (x) => ({
    value: x.did,
    label: `${x.name}${x.room ? " · " + x.room : ""}${homes.length > 1 && x.home ? ` [${x.home}]` : ""}`,
  });
  const baseDevOpts = scoped.map(toDevOpt);
  const devOpts = (selSet) => {
    let hasOutOfHome = false;
    if (useHome) {
      for (const id of selSet) {
        if (!scopedIds.has(id) && allDevIds.has(id)) {
          hasOutOfHome = true;
          break;
        }
      }
    }
    const base = hasOutOfHome
      ? allDevs.filter((x) => !x.home || selHomes.has(x.home) || selSet.has(x.did)).map(toDevOpt)
      : baseDevOpts;
    const missing = [];
    for (const id of selSet) {
      if (!allDevIds.has(id)) missing.push({ value: id, label: id });
    }
    return missing.length ? base.concat(missing) : base;
  };
  const cat = (c) => {
    const sel = new Set(d[c].items || []);
    let opts;
    if (c === "devices") {
      opts = devOpts(sel);
    } else {
      const base = useHome ? countMaps[c] : ch[c] || [];
      const seen = new Set(base.map((x) => x.value));
      opts = base
        .concat([...sel].filter((v) => !seen.has(v)).map((v) => ({ value: v, count: 0 })))
        .map((x) => ({
          value: x.value,
          label: `${(c === "connection" && t["conn_" + x.value]) || (c === "models" && ch.model_names?.[x.value]) || x.value} (${x.count})`,
        }));
    }
    return `<div class="flt-sec"><div class="flt-hd"><b>${t["flt_" + c]}</b><select data-bind="flt.${c}.mode">${opt("exclude", t.flt_exclude, d[c].mode === "exclude")}${opt("include", t.flt_include, d[c].mode === "include")}</select></div><div class="chips">${opts.length ? opts.map((o) => chip(`flt.${c}.item`, o.value, o.label, sel.has(o.value))).join("") : `<span class="muted">–</span>`}</div></div>`;
  };
  const boSel = new Set(d.bridge_only || []);
  const boOpts = devOpts(boSel);
  const boChips = boOpts.length
    ? boOpts.map((o) => chip("flt.bridge_only", o.value, o.label, boSel.has(o.value))).join("")
    : `<span class="muted">–</span>`;
  return (
    useCss(panel, "data-uh-root-sub-css", SUB_CSS) +
    bn(t.flt_hint) +
    `<div class="card"><h2>${icon("home-automation")}${t.flt_homes}</h2><div class="chips">${homes.length ? homes.map((h) => chip("flt.home", h.value, `${h.value} (${h.count})`, (d.homes || []).includes(h.value))).join("") : `<span class="muted">${t.flt_no_homes}</span>`}</div><small class="muted">${t.flt_homes_hint}</small></div><div class="card mt"><h2>${icon("tune")}${t.flt_title}<span class="sp"></span><label class="muted">${t.flt_logic} <select data-bind="flt.logic">${opt("or", t.flt_or, d.logic === "or")}${opt("and", t.flt_and, d.logic === "and")}</select></label></h2>${FCATS.map(cat).join("")}</div><div class="card mt"><h2>${icon("lan-connect")}${esc(panel?._zh ? "仅桥接（不建 HA 实体）" : "Bridge Only (Skip HA Entities)")}</h2><small class="muted" style="display:block;margin-bottom:10px">${esc(panel?._zh ? "勾选后的设备不在 Home Assistant 创建 Python 实体与历史记录，但仍保留在 SmartCore 内核供 HomeKit / Matter / Gemini 毫秒级直控（大幅减少 HA 内存与数据库磨损）。" : "Checked devices skip Home Assistant Python entity & recorder creation while remaining available to HomeKit, Matter, and Gemini via SmartCore.")}</small><div class="chips">${boChips}</div></div><div class="card mt acts sticky-foot"><span class="num"><b>${pv.included ?? "–"}</b> / ${pv.total ?? "–"} ${t.flt_match}</span><span class="sp"></span>${dirty ? `<span class="dirty">● ${t.changed}</span><button class="btn" data-a="flt_discard">${t.cancel}</button>` : ""}<button class="btn pri" data-a="flt_save" ${dirty ? "" : "disabled"}>${t.save}</button></div>`
  );
}

export function renderKeys({ t, s, devs, deviceIcon, icon, esc = _esc, bn, zh, panel }) {
  const ble = [];
  let setCount = 0;
  for (const d of devs) {
    if (d.protocol === "ble" || d.protocol === "mesh" || d.protocol === "ble_mesh" || d.bindkey) {
      ble.push(d);
      if (d.bindkey === "set") setCount += 1;
    }
  }
  return (
    useCss(panel, "data-uh-root-sub-css", SUB_CSS) +
    bn(t.keys_hint, "", "shield-key-outline") +
    `<div class="card"><h2>${icon("bluetooth")}${t.keys_title}<span class="sp"></span><span class="muted num">${setCount} / ${ble.length}</span></h2>${
      ble.length
        ? ble
            .map((d) => {
              const has = d.bindkey === "set";
              const v = s.keyDraft[d.mac] || "";
              return `<div class="row">${icon(deviceIcon(d), 22, "muted")}<div class="name"><b>${esc(d.name || d.did)}</b><small title="${esc(d.model)}">${esc(d.model_name || d.model)} · ${t.mac} <code>${esc(d.mac || "–")}</code> · ${esc(t["conn_" + (d.protocol === "ble_mesh" ? "mesh" : d.protocol)] || d.protocol || "–")}</small></div>${
                has
                  ? `<span class="pill ok">${icon("key-variant", 14)}${t.key_set} · ${d.bindkey_source === "manual" ? t.key_source_manual : t.key_source_cloud}</span>`
                  : d.mac
                    ? `<div class="acts kform"><input class="kin" data-bind="key.${esc(d.mac)}" value="${esc(v)}" placeholder="${esc(d.protocol === "ble" ? t.key_input : zh ? "网关自动解密 (可选)" : t.key_input)}" maxlength="32" spellcheck="false" autocomplete="off"><button class="btn sm" data-a="key_save" data-mac="${esc(d.mac)}" ${/^[0-9a-fA-F]{32}$/.test(v) ? "" : "disabled"}>${t.save}</button></div>`
                    : `<span class="pill err">${t.key_missing}</span>`
              }</div>`;
            })
            .join("")
        : `<div class="empty">${icon("bluetooth", 40)}<p>${t.no_ble}</p></div>`
    }</div>`
  );
}

