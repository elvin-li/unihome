import { renderHomekitAccModeBanner } from "./ecosystems-view.js";
// Ecosystems HomeKit, Mesh gateway pool, Router BLE/WAN, and SmartCore bridge cards.
import { renderSmartCoreCard } from "./smartcore-view.js";
import { arcDraftKey, areClipUrlsFresh, bannerHtml, bumpClipCacheVersion, busyCall, COMMON_STATE_ZH, copyText, detailsBox, detailsCss, dotPill, draftOr, esc as _esc, fieldHtml, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtFloat, fmtIsoFinishTime, fmtOptionLabel, fmtScaledValUnit, fmtUnit, fmtUptime, getClipCacheVersion, handleRouterBleAction, hasValState, isClipUrlFresh, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, openCameraArchive, openMoreInfo, opt, pickLocale, safeClipUrl, safeHrefUrl, safeImgSrc, safeSvgImg, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, swRow, syncHaWebRtcVideo, useCss } from "./view-utils.js";
import { ECO_STATE_ZH, L, MB_DOMAINS, PROTO_ICONS, PROTO_ORDER, ecoPillCls, fmtEcoState, loc } from "./ecosystems-view-i18n.js";
import { ECO_CSS, _cleanEcoLabel, bf, bi, bs, eb, ecoBox, fsBlock, renderEntityControl, renderEntityRow, renderHaCards, renderMetaLine, subBox } from "./ecosystems-view-ui.js";
import { collectAvailableAreas, mbCurrentFilter, renderCuratorCard } from "./ecosystems-view-curator.js";

export function renderHomeKitCard(ov, d, busy, s, esc, icon) {
  const hk = (ov && ov.homekit) || {};
  const bridges = Array.isArray(hk.bridges) ? hk.bridges : [];
  const hkBusy = busy && busy.has("homekit_action");
  const sheet = d.hk_sheet || null;
  const resetRes = d.hk_reset_res || null;

  const rows = bridges.length ? bridges.map((b) => {
    const accCount = Number(b.accessory_count || 0);
    const pct = Math.min(100, Math.round((accCount / 150) * 100));
    const meterCls = accCount >= 150 ? "err" : (accCount >= 120 ? "warn" : "");
    const needAcc = Array.isArray(b.needs_accessory_mode) ? b.needs_accessory_mode : [];
        const eids = Array.isArray(b.entity_ids) ? b.entity_ids : [];
    return `<div class="sub-card" style="margin-top:8px"><div class="sub-card-body">
      <div class="row">
        <div class="name">
          <b>${esc(b.title || b.entry_id || "HomeKit")}</b>
          <small><code>:${esc(b.port ?? 21063)}</code> · ${esc(b.mode || "bridge")} · <span class="num">${esc(accCount)} / 150</span> ${esc(s.hk_acc_budget)}</small>
        </div>
        <span class="pill ${b.paired ? "ok" : "warn"}"><span class="dot" aria-hidden="true"></span>${esc(b.paired ? s.br_paired : s.br_unpaired)}</span>
      </div>
      <div class="eco-meter ${meterCls}" aria-label="${esc(s.hk_acc_budget)} ${esc(accCount)} / 150"><i style="width:${pct}%"></i></div>
      ${!b.paired && (b.xhm_uri || b.pincode) ? `<div class="meta-line" style="margin:4px 0">
        ${b.pincode ? `<span>PIN: <code>${esc(b.pincode)}</code></span>` : ""}
        ${b.xhm_uri ? `<span>URI: <code>${esc(b.xhm_uri)}</code></span>` : ""}
      </div>` : ""}
      ${renderHomekitAccModeBanner(b, needAcc, s, icon, esc, bannerHtml)}
      <div class="acts mt6">
        ${eb("hk_setup_sheet", esc(s.hk_setup_sheet), { ic: icon("text-box-outline", 14), attrs: `data-entry="${esc(b.entry_id || "")}"`, dis: hkBusy })}
        ${eb("hk_reset_accessory", `${esc(s.hk_reset_acc)} (<code>homekit.reset_accessory</code>)`, { ic: icon("refresh", 14, hkBusy ? "spin" : ""), attrs: `data-entry="${esc(b.entry_id || "")}"`, dis: hkBusy || !eids.length })}
      </div>
    </div></div>`;
  }).join("") : `<p class="muted my6">${esc(s.hk_none)}</p>`;

  const sheetHtml = sheet && Array.isArray(sheet.rooms) && sheet.rooms.length ? ecoBox(icon, "text-box-outline", 15, `${esc(s.hk_setup_sheet)} (${esc(sheet.total_entities ?? 0)})`,
    sheet.rooms.map((rm) => `<div class="kv"><span><b>${esc(rm.area_name || rm.area_id || "Unassigned")}</b></span><span class="num muted">${esc((rm.entities || []).length)} ${esc(s.entities)}</span></div>`).join(""),
    { bind: "lazy.ecosystems.hk_sheet_open", open: d.hk_sheet_open !== false }) : "";

  return `<article class="card mt">
    <h2>${icon("home-automation", 20)}<span>${esc(s.hk_card_title)}</span><span class="sp"></span>
      <span class="pill pri num">${esc(bridges.length)}</span>
    </h2>
    <p class="muted mb8" style="margin-top:0;font-size:13px">${esc(s.hk_card_hint)}</p>
    ${rows}
    ${resetRes ? bannerHtml(icon, resetRes.ok ? "ok" : "err", esc(resetRes.ok ? `${s.hk_reset_ok} (${(resetRes.entity_ids || []).length})` : (resetRes.error || s.probe_fail)), { style: "margin:8px 0 0" }) : ""}
    ${sheetHtml}
  </article>`;
}

export function renderMeshPoolCard(data, d, busy, s, esc, icon, isZh = true) {
  const pool = data.mesh_pool || {};
  const mpBusy = busy && busy.has("mesh_pool");
  const proxies = Array.isArray(d.mesh_proxies) ? d.mesh_proxies : (Array.isArray(pool.proxies) ? pool.proxies : []);
  const activeProxy = String(pool.active_proxy || "");
  const testRes = d.mesh_test || null;
  const actionRes = d.mesh_res || null;

  const proxyRows = proxies.length ? proxies.map((raw) => {
    const p = typeof raw === "string" ? { proxy_id: raw, node_id: raw, name: raw } : (raw || {});
    const pid = String(p.proxy_id || p.node_id || p.host || "");
    const label = String(p.name || p.friendly_name || pid || "–");
    const isActive = !!(activeProxy && (activeProxy === pid || activeProxy === p.node_id || activeProxy === p.host));
    const isVoicePe = !!(p.assist_satellite || p.kind_hint === "esphome" || /voice|satellite|pe\b/i.test(`${label} ${pid}`));
    const freeSlots = p.connections_free ?? p.free_slots;
    const limitSlots = p.connections_limit ?? p.slots_limit;
    const gattOk = isActive || (p.connected && (freeSlots == null || freeSlots > 0));
    const hasAdvTx = !!p.supports_adv_tx;
    const slotConflict = !!p.subscription_conflict;
    const zeroFreeGatt = !!(p.connected && freeSlots === 0 && !hasAdvTx);
    const rssi = p.rssi ?? p.wifi_rssi;
    const rolePill = p.role === "primary"
      ? `<span class="pill ok">${isZh ? "主节点" : "Primary"}</span>`
      : (p.role === "secondary"
        ? `<span class="pill pri">${isZh ? "备节点" : "Secondary"}</span>`
        : (p.role === "follower"
          ? `<span class="pill pri">${isZh ? "协作备节点" : "Backup"}</span>`
          : (p.role === "standby"
            ? `<span class="pill">${isZh ? "待命" : "Standby"}</span>`
            : "")));
    return `<div class="row">
      <div class="name">
        <b>${esc(label)}</b>
        ${rolePill}
        ${isVoicePe ? ` <span class="pill pri">${esc(s.mp_voice_pe)}</span>` : ""}
        <span class="pill ${gattOk ? "ok" : ""}">${esc(s.mp_bearer_gatt)}</span>
        ${hasAdvTx ? `<span class="pill ok">${esc(s.mp_bearer_adv)}</span>` : ""}
        ${slotConflict ? `<span class="pill warn">${esc(isZh ? "BLE 广告槽冲突" : "BLE adv slot conflict")}</span>` : ""}
        ${zeroFreeGatt ? `<span class="pill warn">${esc(isZh ? "无空闲 GATT 槽" : "0 free GATT slots")}</span>` : ""}
        <small>${p.host ? `<code>${esc(p.host)}:${esc(p.port ?? 6053)}</code>` : `<code>${esc(pid)}</code>`}${rssi != null ? ` · ${esc(s.mp_rssi)} <span class="num">${esc(rssi)} dBm</span>` : ""}${freeSlots != null ? ` · ${esc(s.mp_slots)} <span class="num">${esc(freeSlots)}${Number(limitSlots) > 0 ? `/${esc(limitSlots)}` : ""}</span>` : ""}${p.ema_ack_ms != null ? ` · <span class="num">${esc(p.ema_ack_ms)} ms</span>` : ""}${p.assigned_devices > 0 ? ` · <span class="num">${esc(p.assigned_devices)} ${esc(s.devices)}</span>` : ""}</small>
      </div>
      <div class="acts">
        ${!p.connected && !isActive ? eb("mp_enable", esc(s.mp_enable), { cls: "pri", ic: icon("lan-connect", 14), attrs: `data-pid="${esc(pid)}" data-host="${esc(p.host || "")}" data-port="${esc(p.port ?? 6053)}" data-name="${esc(label)}"`, dis: mpBusy }) : ""}
        ${eb("mp_test", esc(s.mp_test), { ic: icon("magnify", 14), attrs: `data-pid="${esc(pid)}" data-host="${esc(p.host || "")}" data-port="${esc(p.port ?? 6053)}"`, dis: mpBusy })}
        ${eb("mp_remove", esc(s.mp_remove), { cls: "danger-ghost", attrs: `data-pid="${esc(pid)}" data-host="${esc(p.host || "")}"`, dis: mpBusy })}
      </div>
    </div>`;
  }).join("") : `<p class="muted my6">${esc(s.mp_none)}</p>`;

  const vst = pool.command_verify_stats || null;
  const gattCnt = Array.isArray(pool.gatt_sessions) ? pool.gatt_sessions.length : 0;
  const epoch = pool.cluster?.epoch || 0;
  const conflictIds = Array.isArray(pool.subscription_conflicts) && pool.subscription_conflicts.length
    ? pool.subscription_conflicts
    : proxies.filter((px) => px && px.subscription_conflict).map((px) => String(px.name || px.proxy_id || px.node_id || ""));
  const conflictBanner = conflictIds.length
    ? bannerHtml(
      icon,
      "warn",
      esc(isZh
        ? `${conflictIds.join("、")} 的单一 BLE 广播订阅槽被官方 ESPHome 集成占用。UniHome 已自动通过 HA 蓝牙总线共享接收广播并在未收推前保持轮询兜底；若需直连控灯请保留至少 1 个空闲槽位或使用独立代理。`
        : `Single BLE adv slot on ${conflictIds.join(", ")} is held by HA's ESPHome integration. UniHome shares RX via HA Bluetooth & keeps polling fallback until pushes verify; free a GATT slot or add a dedicated proxy for direct TX.`),
      { style: "margin:0 0 8px" },
    )
    : "";
  const heardCnt = Number(pool.heard_devices || 0);
  const candCnt = Number(pool.candidate_count || 0);
  const nearbyCnt = Number(pool.nearby_1828_count || 0);
  const chVal = String(pool.channel || "passive");
  const showReadiness = !!(pool.available || proxies.length || pool.keys_ready);
  const readyPills = showReadiness
    ? `${pool.keys_ready ? `<span class="pill ok">${esc(isZh ? "密钥已就绪" : "Keys ready")}</span>` : `<span class="pill warn">${esc(isZh ? "缺少 Mesh 密钥" : "No Mesh keys")}</span>`}<span class="pill ${chVal !== "passive" ? "ok" : "warn"}">${esc(chVal !== "passive" ? chVal : (isZh ? "仅被动" : "Passive"))}</span>${candCnt > 0 ? `<span class="pill ok num">0x1828 ×${esc(candCnt)}</span>` : (nearbyCnt > 0 ? `<span class="pill warn num">0x1828 未匹配 ×${esc(nearbyCnt)}</span>` : "")}`
    : "";
  const vstLine = (vst || readyPills) ? `<div class="meta-line mb8">${vst ? `<span>${esc(s.mp_verify_stats)}:</span><span class="pill num">✓ ${esc(vst.confirmed ?? 0)}</span><span class="pill num">↻ ${esc(vst.retries ?? 0)}</span><span class="pill num">+${esc(vst.recovered ?? 0)}</span><span class="pill num">GET ${esc(vst.queries ?? 0)}</span>${vst.mismatches ? `<span class="pill warn num">! ${esc(vst.mismatches)}</span>` : ""}` : ""}${heardCnt > 0 ? `<span class="pill ok num">RX ${esc(heardCnt)}</span>` : ""}${pool.avg_ack_ms != null ? `<span class="pill num">ACK ${esc(pool.avg_ack_ms)} ms</span>` : ""}${gattCnt > 1 ? `<span class="pill ok num">GATT ×${esc(gattCnt)}</span>` : ""}${epoch > 0 ? `<span class="pill num">E${esc(epoch)}</span>` : ""}${readyPills}</div>` : "";
  const autoJoin = d.mp_auto_join !== undefined ? !!d.mp_auto_join : (pool.auto_discover_join !== false);
  const autoRoom = d.mp_auto_room !== undefined ? !!d.mp_auto_room : (pool.auto_assign_room !== false);
  const selfHeal = d.mp_self_heal !== undefined ? !!d.mp_self_heal : (pool.ble_mesh_reset_self_heal !== false);
  const joinRes = d.mesh_join_res || null;
  const healRes = d.mesh_heal_res || null;
  const healHist = Array.isArray(healRes?.history) ? healRes.history : (Array.isArray(pool.ble_self_heal_history) ? pool.ble_self_heal_history : []);
  const pendingManual = Array.isArray(healRes?.pending_manual) ? healRes.pending_manual : (Array.isArray(pool.ble_self_heal_pending) ? pool.ble_self_heal_pending : []);
  const cands = Array.isArray(d.mesh_cands) ? d.mesh_cands : (Array.isArray(pool.discovered_candidates) ? pool.discovered_candidates : []);
  const candBlock = cands.length ? `<div class="sub-card mb10"><div class="sub-card-body">
    <div class="eco-sub-hdr">${esc(s.mp_cand_title)} (${esc(cands.length)})</div>
    ${cands.slice(0, 12).map((c) => {
      const badge = c.factory_reset ? s.mp_cand_reset : (c.unprovisioned ? s.mp_cand_unprov : (c.encrypted ? s.mp_cand_enc : s.mp_cand_plain));
      const srcTxt = c.proxy_kind === "router_ble"
        ? `${isZh ? "路由器 SSH" : "Router SSH"}: ${c.proxy_label || c.best_proxy}`
        : (c.proxy_label || c.best_proxy || "");
      return `<div class="row"><div class="name"><b>${esc(c.name || c.model || (c.pdid ? `PDID ${c.pdid}` : c.mac))}</b><span class="pill ${c.factory_reset || c.unprovisioned ? "warn" : "pri"}">${esc(badge)}</span>${c.predicted_room ? `<span class="pill ok">${esc(c.predicted_room)}</span>` : ""}<small><code>${esc(c.mac)}</code>${srcTxt ? ` · ${esc(srcTxt)}` : ""}${c.rssi != null ? ` · <span class="num">${esc(c.rssi)} dBm</span>` : ""}</small></div></div>`;
    }).join("")}
  </div></div>` : "";
  const healBanner = healHist.length
    ? bannerHtml(icon, "ok", `<b>${esc(s.mp_heal_done)} ${esc(healHist.length)}</b> · ${esc(healHist.slice(0, 2).map((h) => `${h.name || h.mac}${h.room ? ` (${h.room})` : ""}`).join("、"))}`, { style: "margin:0 0 8px" })
    : "";
  const mpActs = [
    ["mp_discover_join", s.mp_discover_join, "bluetooth", "pri"],
    ["mp_self_heal", s.mp_self_heal_btn, "refresh"],
    ["mp_scan", s.mp_scan, "magnify"],
    ["mp_sync_keys", s.mp_sync_keys, "shield-key-outline"],
    ["mp_rotate_addr", s.mp_rotate_addr, "swap-horizontal"],
    ["mp_reconnect_gatt", s.mp_reconnect_gatt, "lan-connect"],
  ];
  const headerConn = !!(pool.connected || proxies.some((px) => px && px.connected));
  return `<article class="card mt">
    <h2>${icon("bluetooth", 20)}<span>${esc(s.mp_card_title)}</span><span class="sp"></span>
      ${dotPill(`${esc(headerConn ? s.connected : s.idle)} (${esc(proxies.length || pool.proxy_count || 0)})`, headerConn ? "ok" : "")}
    </h2>
    <p class="muted mb8" style="margin-top:0;font-size:13px">${esc(s.mp_card_hint)}</p>
    <div class="mb10" style="display:grid;gap:6px">
      ${[["mp_toggle_auto_join", autoJoin, s.mp_auto_join], ["mp_toggle_auto_room", autoRoom, s.mp_auto_room], ["mp_toggle_self_heal", selfHeal, s.mp_self_heal]].map(([f, v, l]) => swRow(`data-ch="lazy" data-mod="ecosystems" data-fn="${f}"`, v, l, esc)).join("")}
    </div>
    ${vstLine}
    <div class="acts mb10">
      ${mpActs.map(([f, l, ic, cls]) => eb(f, esc(l), { cls: cls || "", ic: mpBusy && cls !== undefined || mpBusy && (f === "mp_self_heal" || f === "mp_scan") ? icon("refresh", 14, "spin") : icon(ic, 14), dis: mpBusy })).join("")}
    </div>
    ${joinRes ? bannerHtml(icon, "ok", esc(`${s.mp_action_ok}: +${joinRes.joined_count ?? 0} ${s.devices} · ${joinRes.assigned_rooms ?? 0} ${s.mp_auto_room.split("（")[0]}`), { style: "margin:0 0 8px" }) : ""}
    ${healRes && !healHist.length ? bannerHtml(icon, "", esc(`${s.mp_self_heal_btn}: ${healRes.healed_count ?? 0} / ${healRes.scanned_unprovisioned ?? 0}`), { style: "margin:0 0 8px" }) : ""}
    ${pendingManual.length ? bannerHtml(icon, "warn", esc(`${pendingManual.map((x) => x.name || x.mac).join("、")} (Mesh 1.0)`), { style: "margin:0 0 8px" }) : ""}
    ${healBanner}${candBlock}
    ${pool.last_gatt_error ? bannerHtml(icon, "warn", esc(pool.last_gatt_error), { style: "margin:0 0 8px", cls: "eco-err-msg" }) : ""}
    ${testRes ? bannerHtml(icon, testRes.reachable ? "ok" : "err", `<b>${esc(testRes.reachable ? s.probe_ok : s.probe_fail)}</b>${testRes.host ? ` <code>${esc(testRes.host)}:${esc(testRes.port ?? 6053)}</code>` : ""}${testRes.reachable && testRes.rtt_ms != null ? ` · <span class="num">${esc(testRes.rtt_ms)} ms</span>` : ""}`, { style: "margin:0 0 8px" }) : ""}
    ${actionRes ? bannerHtml(icon, actionRes.tone || "ok", actionRes.text ? esc(actionRes.text) : `${esc(s.mp_action_ok)}: <code>${esc(actionRes.label || "ok")}</code>`, { style: "margin:0 0 8px" }) : ""}
    ${proxyRows ? `${conflictBanner}${proxyRows}` : ""}
    <div class="form-grid mt10">
      ${bf(esc, s.mp_host_ph, "mp_host", d.mp_host || "", { ph: "10.0.0.50", attrs: `${NO_AUTO} inputmode="decimal"` })}
      ${bf(esc, s.haier_port, "mp_port", draftOr(d, "mp_port", 6053), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      ${bf(esc, s.mp_name_ph, "mp_name", d.mp_name || "", { attrs: 'autocomplete="off"' })}
      ${bf(esc, s.mp_psk_ph, "mp_psk", d.mp_psk || "", { type: "password", attrs: 'autocomplete="new-password"' })}
    </div>
    <div class="card-foot mt8">${eb("mp_add", esc(s.mp_add_proxy), { cls: "pri", ic: icon("plus", 14), dis: mpBusy })}</div>
    ${renderRouterBleSubSection(pool, d, mpBusy, s, esc, icon)}
  </article>`;
}

export function renderRouterBleSubSection(pool, d, mpBusy, s, esc, icon) {
  const rbList = Array.isArray(d.router_ble_proxies)
    ? d.router_ble_proxies
    : (Array.isArray(pool.router_ble_proxies) ? pool.router_ble_proxies : []);
  const rbProbe = d.rb_probe_res || null;
  const rowsHtml = rbList.length ? rbList.map((r) => {
    const pid = String(r.proxy_id || r.host || "");
    const label = String(r.name || pid || "–");
    const statusCls = !r.enabled ? "" : (r.connected ? "ok" : "warn");
    const statusTxt = !r.enabled ? s.rb_disabled : (r.connected ? s.connected : s.rb_connecting);
    const ctlOn = r.control_enabled !== false;
    return `<div class="row">
      <div class="name">
        <b>${esc(label)}</b>
        ${r.room ? `<span class="pill pri">${esc(r.room)}</span>` : ""}
        <span class="pill ${statusCls}">${esc(statusTxt)}</span>
        <span class="pill ok">${esc(s.rb_coexist)}${r.miio_bt_pid ? ` #${esc(r.miio_bt_pid)}` : ""}</span>
        <span class="pill ${ctlOn ? "pri" : ""}">RPC ${esc(ctlOn ? "✓" : "–")}</span>
        <small><code>${esc(r.user || "root")}@${esc(r.host || "")}:${esc(r.port ?? 22)}</code>${r.adv_count ? ` · <span class="num">${esc(r.adv_count)} ${esc(s.rb_advs)}</span>` : ""}${r.last_rssi != null ? ` · <span class="num">${esc(r.last_rssi)} dBm</span>` : ""}${r.last_error ? ` · <span class="err">${esc(r.last_error)}</span>` : ""}</small>
      </div>
      <div class="acts">
        ${eb("rb_test", esc(s.rb_probe), { ic: icon("magnify", 14), attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}" data-port="${esc(r.port ?? 22)}" data-user="${esc(r.user || "root")}"`, dis: mpBusy })}
        ${eb("rb_restore", esc(s.rb_restore), { attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}"`, dis: mpBusy })}
        ${eb("rb_remove", esc(s.mp_remove), { cls: "danger-ghost", attrs: `data-pid="${esc(pid)}" data-host="${esc(r.host || "")}"`, dis: mpBusy })}
      </div>
    </div>`;
  }).join("") : `<p class="muted my6">${esc(s.rb_none)}</p>`;

  const probeBanner = rbProbe ? bannerHtml(
    icon,
    rbProbe.ok ? "ok" : "err",
    rbProbe.ok
      ? `<b>${esc(s.probe_ok)}</b> · <code>${esc(rbProbe.host || "")}</code>${rbProbe.model ? ` · ${esc(rbProbe.model)}` : ""}${rbProbe.tty_device ? ` · <code>${esc(rbProbe.tty_device)}</code>` : ""}${rbProbe.miio_bt_pid ? ` · miio_bt #${esc(rbProbe.miio_bt_pid)}` : ""}${rbProbe.miio_rpc_ok ? " · RPC :54322 ✓" : ""}`
      : `<b>${esc(s.probe_fail)}</b> ${esc(rbProbe.error || "")}`,
    { style: "margin:0 0 8px" },
  ) : "";

  return `<div class="sub-card mt12"><div class="sub-card-body">
    <div class="eco-sub-hdr">${icon("router-wireless", 15)} <span>${esc(s.rb_title)}</span></div>
    <p class="muted my6" style="font-size:12px">${esc(s.rb_hint)}</p>
    ${probeBanner}
    ${rowsHtml}
    ${detailsBox(
      "eco-details",
      "lazy.ecosystems.rb_add_open",
      d.rb_add_open !== undefined ? !!d.rb_add_open : (!rbList.length || !!d.rb_host || !!rbProbe),
      `${icon("plus", 15)}<span>${esc(s.rb_save)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}`,
      `<div class="form-grid mt8">
      ${bf(esc, s.mp_host_ph, "rb_host", d.rb_host || "", { ph: "10.0.0.2", attrs: `${NO_AUTO} inputmode="decimal"` })}
      ${bf(esc, s.haier_port, "rb_port", draftOr(d, "rb_port", 22), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      ${bf(esc, s.rb_user_ph, "rb_user", draftOr(d, "rb_user", "root"), { attrs: NO_AUTO })}
      ${bf(esc, s.rb_pass_ph, "rb_pass", d.rb_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
      ${bf(esc, s.mp_name_ph, "rb_name", d.rb_name || "", { attrs: 'autocomplete="off"' })}
      ${bf(esc, s.rb_room_ph, "rb_room", d.rb_room || "", { attrs: 'autocomplete="off"' })}
    </div>
    <div class="card-foot mt8">
      ${eb("rb_probe", esc(s.rb_probe), { ic: icon("magnify", 14), dis: mpBusy })}
      ${eb("rb_save", esc(s.rb_save), { cls: "pri", ic: icon("plus", 14), dis: mpBusy })}
    </div>`,
    )}
  </div></div>`;
}

export function renderBridgeCard(data, d, busy, s, esc, icon, tab, isZh = true) {
  const mb = data.matter_bridge || {};
  const cfg = mb.config || {};
  const pairing = mb.pairing || {};
  const native = mb.native_ha || {};
  const enabled = !!cfg.enabled;
  const mbBusy = busy && (busy.has("matter_bridge") || busy.has("bridge_overview") || busy.has("expose_apply"));
  const spin = mbBusy ? icon("refresh", 14, "spin") : "";
  const ov = d.bridge_overview || data.bridges_summary || {};
  const hkOv = ov.homekit || {};
  const hkBridges = Array.isArray(hkOv.bridges) ? hkOv.bridges : [];
  const expOv = ov.exposure || {};
  const overlaps = Array.isArray(d.bridge_overview && d.bridge_overview.overlaps)
    ? d.bridge_overview.overlaps
    : (Array.isArray(ov.overlaps) ? ov.overlaps : []);
  const overlapCount = overlaps.length || Number(ov.overlap_count || 0);

  const detectRes = d.mb_detect || null;
  const addons = (detectRes && Array.isArray(detectRes.supervisor_addons)) ? detectRes.supervisor_addons : [];
  const hasArchivedT0bst4r = addons.some((ad) => ad && ad.fork_warning === "archived_t0bst4r");
  const detectHtml = detectRes ? (() => {
    const servers = Array.isArray(detectRes.servers) ? detectRes.servers : [];
    if (!servers.length && !addons.length) return bannerHtml(icon, "", esc(s.mb_detect_none), { style: "margin:8px 0" });
    return `<div class="sub-card my8"><div class="sub-card-body">
      ${servers.map((sv) => `<div class="row">
        <div class="name"><b><code>${esc(sv.url)}</code></b><small>${esc(sv.backend || "auto")}${sv.version ? ` · v${esc(sv.version)}` : ""}${sv.reachable ? ` · <span class="num">${esc(sv.latency_ms ?? 0)} ms</span> · ${esc(sv.bridge_count ?? 0)} bridges` : (sv.error ? ` · ${esc(sv.error)}` : "")}</small></div>
        <span class="pill ${sv.reachable ? "ok" : ""}">${esc(sv.reachable ? s.probe_ok : s.probe_fail)}</span>
        ${eb("mb_apply_url", esc(s.haier_apply), { attrs: `data-url="${esc(sv.url)}" data-backend="${esc(sv.backend || "auto")}"` })}
      </div>`).join("")}
      ${addons.map((ad) => `<div class="row">
        <div class="name"><b>${esc(ad.name || ad.slug)}</b><small><code>${esc(ad.slug)}</code> · ${esc(ad.state || "–")}${ad.fork_warning === "archived_t0bst4r" ? ` · <span class="err">archived t0bst4r</span>` : ""}</small></div>
        ${(ad.candidate_urls || [])[0] ? eb("mb_apply_url", esc(s.haier_apply), { attrs: `data-url="${esc(ad.candidate_urls[0])}" data-backend="auto"` }) : ""}
      </div>`).join("")}
    </div></div>`;
  })() : "";

  const backend = draftOr(d, "mb_backend", cfg.backend || "auto");
  const baseUrl = draftOr(d, "mb_base_url", cfg.base_url || "http://127.0.0.1:8482");
  const bridgeName = draftOr(d, "mb_bridge_name", cfg.bridge_name || "UniHome Google Bridge");
  const bridgePort = draftOr(d, "mb_bridge_port", cfg.bridge_port || 5540);
  const countryCode = draftOr(d, "mb_country_code", cfg.country_code || "CN");
  const passcode = draftOr(d, "mb_passcode", cfg.passcode || 20202021);
  const discriminator = draftOr(d, "mb_discriminator", cfg.discriminator || 3840);
  const projectId = draftOr(d, "mb_project_id", cfg.project_id || "");

  const flt = mbCurrentFilter(cfg, d);
  const domSet = new Set(flt.domains);
  const areaSet = new Set(flt.areas);
  const csv = (xs) => (Array.isArray(xs) ? xs.join(", ") : "");

  const probeData = d.mb_probe || null;
  const probeInfo = probeData && probeData.probe ? probeData.probe : null;
  const bridges = (probeInfo && Array.isArray(probeInfo.bridges) ? probeInfo.bridges : d.mb_bridges) || [];
  const quickRes = d.mb_quick || null;
  const liveBridge = bridges.find((b) => b && b.commissioning && (b.commissioning.qr_svg || b.commissioning.manual_code_formatted))
    || (quickRes && quickRes.bridge && quickRes.bridge.commissioning ? quickRes.bridge : null);
  const liveComm = (liveBridge && liveBridge.commissioning) || (quickRes && quickRes.commissioning) || {};
  const liveQrRaw = String(liveComm.qr_svg || (quickRes && quickRes.qr_svg) || "");
  const liveManual = String(liveComm.manual_code_formatted || (quickRes && quickRes.manual_code_formatted) || "");
  const livePayload = String(liveComm.qr_payload || liveComm.qrPairingCode || "");
  const liveQrImg = safeSvgImg(liveQrRaw, s.mb_pair_title, esc, "");
  const hasLiveQr = !!liveQrImg || !!liveManual;
  const staticQrRaw = String(pairing.qr_svg || "");
  const activeQrImg = hasLiveQr ? liveQrImg : safeSvgImg(staticQrRaw, s.mb_pair_title, esc, "");
  const activeManual = hasLiveQr ? liveManual : String(pairing.manual_code_formatted || "");
  const activePayload = hasLiveQr ? livePayload : String(pairing.qr_payload || "");

  const preset = d.mb_preset || "google_safe";
  const areas = collectAvailableAreas(data, d, ov);
  const pv = d.mb_preview || null;
  const expApplyRes = d.br_expose_res || null;

  const statusStrip = `<div class="eco-strip">
    ${[
      [s.br_status_apple, hkOv.paired, hkBridges.length ? `${hkOv.paired || 0}/${hkBridges.length} · ${hkOv.total_accessories || 0}/150` : s.br_not_configured],
      [s.br_status_google, enabled || native.google_assistant?.configured || expOv.cloud?.logged_in, enabled ? s.enabled_on : (expOv.cloud?.logged_in || native.google_assistant?.configured ? s.ha_detected : s.enabled_off)],
      [s.br_status_alexa, expOv.alexa?.configured || expOv.cloud?.logged_in, expOv.alexa?.configured || expOv.cloud?.logged_in ? s.enabled_on : s.br_not_configured],
    ].map(([lbl, ok, txt]) => `<div class="eco-strip-item"><span>${esc(lbl)}</span><span class="pill ${ok ? "ok" : ""}">${esc(txt)}</span></div>`).join("")}
  </div>`;

  const qrBox = (activePayload || activeManual || activeQrImg) ? `<div class="mb-qr my10">
    ${activeQrImg ? `<div class="mb-qr-svg">${activeQrImg}</div>` : ""}
    <div class="kv-rows" style="flex:1;min-inline-size:200px">
      <div class="kv"><span>${esc(s.mb_pair_title)}</span><span class="pill ${hasLiveQr ? "ok" : ""}">${esc(hasLiveQr ? s.br_live_qr : s.br_preview_qr)}</span></div>
      ${activeManual ? `<div class="kv"><span>${esc(s.mb_manual_code)}</span><span><code class="num" style="font-size:15px;font-weight:700">${esc(activeManual)}</code></span></div>` : ""}
      ${activePayload ? `<div class="kv"><span>${esc(s.mb_qr_payload)}</span><span><code>${esc(activePayload)}</code></span></div>` : ""}
    </div>
  </div>` : "";

  const overlapBanner = overlapCount > 0 ? bannerHtml(icon, "warn", `<b>${esc(s.br_overlap_warn)} (${esc(overlapCount)})</b>${overlaps.length ? `<div style="margin-top:4px;font-size:12px"><code>${esc(overlaps.slice(0, 6).map((x) => x.entity_id || x.name).join(", "))}${overlaps.length > 6 ? "…" : ""}</code></div>` : ""}`, { style: "margin:10px 0" }) : "";

  const commHtml = enabled ? fsBlock(icon, "qrcode", esc(s.mb_pair_title), `
    ${probeInfo ? bannerHtml(icon, probeInfo.reachable ? "ok" : "err", `<b>${esc(probeInfo.reachable ? s.probe_ok : s.probe_fail)}</b>${probeInfo.backend ? ` · <code>${esc(probeInfo.backend)}</code>` : ""}${probeInfo.version ? ` v${esc(probeInfo.version)}` : ""}${probeInfo.latency_ms != null ? ` · <span class="num">${esc(probeInfo.latency_ms)} ms</span>` : ""}${probeInfo.error ? ` · ${esc(probeInfo.error)}` : ""}`, { style: "margin:0 0 10px", cls: probeInfo.reachable ? "" : "eco-err-msg", title: probeInfo.error ? esc(probeInfo.error) : "" }) : ""}
    ${bridges.map((b) => {
      const bSt = b.status || "running";
      const bComm = b.commissioning || {};
      const ba = `data-bid="${esc(b.id)}"`;
      return `<div class="row">
        <div class="name"><b>${esc(b.name || b.id)}</b><small><code>${esc(b.id)}</code> · :${esc(b.port ?? 5540)} · ${esc(b.device_count ?? 0)} ${esc(s.devices)} · ${esc(b.commissioned ? `${s.mb_commissioned} (${b.fabric_count ?? 1})` : s.mb_uncommissioned)}${bComm.manual_code_formatted ? ` · <code>${esc(bComm.manual_code_formatted)}</code>` : ""}</small></div>
        <div class="acts">
          <span class="pill ${bSt === "running" ? "ok" : ""}">${esc(bSt)}</span>
          ${eb("mb_update", esc(s.mb_update), { attrs: ba, dis: mbBusy })}
          ${eb("mb_control", esc(bSt === "running" ? s.mb_stop : s.mb_start), { attrs: `${ba} data-bact="${bSt === "running" ? "stop" : "start"}"`, dis: mbBusy })}
          ${eb("mb_control", esc(s.mb_restart), { attrs: `${ba} data-bact="restart"`, dis: mbBusy })}
          ${eb("mb_delete", esc(s.mb_delete), { cls: "danger-ghost", attrs: ba, dis: mbBusy })}
        </div>
      </div>`;
    }).join("")}`, {
    extra: `<span class="sp"></span>${eb("mb_create", esc(s.mb_create), { ic: icon("plus", 14), dis: mbBusy })}`,
  }) : "";

  const filterHtml = fsBlock(icon, "tune", esc(s.mb_filter_title), `
    <div class="chips mb10">${MB_DOMAINS.map((dom) => `<button type="button" class="chip ${domSet.has(dom) ? "on" : ""}" aria-pressed="${domSet.has(dom)}" data-a="lazy" data-mod="ecosystems" data-fn="mb_dom" data-dom="${esc(dom)}">${esc(dom)}</button>`).join("")}</div>
    <div class="form-grid mb10">
      ${bs(esc, s.mb_filter_mode, "mb_mode", flt.mode, [["include", s.mb_mode_include], ["exclude", s.mb_mode_exclude], ["all", s.mb_mode_all]])}
      ${bf(esc, s.mb_areas, "mb_areas", draftOr(d, "mb_areas", csv(flt.areas)), { ph: "living_room, bedroom" })}
      ${bf(esc, s.mb_labels, "mb_labels", draftOr(d, "mb_labels", csv(flt.labels)))}
      ${bf(esc, s.mb_inc_ents, "mb_inc_ents", draftOr(d, "mb_inc_ents", csv(flt.include_entities)), { ph: "light.living" })}
      ${bf(esc, s.mb_exc_ents, "mb_exc_ents", draftOr(d, "mb_exc_ents", csv(flt.exclude_entities)), { fCls: "span2" })}
    </div>
    <div class="mb10" style="display:grid;gap:6px">
      ${swRow('data-bind="lazy.ecosystems.mb_merge_comp"', flt.merge_companion_sensors, s.mb_merge_comp, esc)}
      ${swRow('data-bind="lazy.ecosystems.mb_expose_unavail"', flt.expose_unavailable, s.mb_expose_unavail, esc)}
    </div>`);

  const mNat = native.matter || {};
  const gNat = native.google_assistant || {};
  const syncRes = d.mb_sync_res || null;
  const nativeHtml = fsBlock(icon, "home-automation", esc(s.mb_native_title), `
    <div class="kv-rows">
      <div class="kv"><span>${esc(s.mb_ha_matter)}</span><span class="pill ${mNat.configured ? "ok" : ""}">${esc(mNat.configured ? `${s.enabled_on} (${mNat.device_count ?? 0})` : s.enabled_off)}</span></div>
      <div class="kv"><span>${esc(s.mb_ha_ga)}</span><span class="pill ${gNat.configured ? "ok" : ""}">${esc(gNat.configured ? s.enabled_on : s.enabled_off)}</span></div>
    </div>
    <div class="acts mt8">${eb("mb_google_sync", esc(s.mb_google_sync), { ic: icon("refresh", 14, mbBusy ? "spin" : ""), dis: mbBusy })}</div>
    ${syncRes ? bannerHtml(icon, syncRes.ok ? "ok" : "warn", esc(syncRes.ok ? s.mb_sync_ok : (syncRes.error || (syncRes.reason === "service_unavailable" ? s.mb_sync_unavail : s.probe_fail))), { style: "margin:8px 0 0" }) : ""}`);

  const exp = d.mb_export || null;
  const expText = exp ? (exp.format === "yaml" ? (exp.yaml || "") : JSON.stringify(exp.config || {}, null, 2)) : "";
  const exportHtml = fsBlock(icon, "text-box-outline", esc(s.mb_export_title), `
    <div class="acts mb8">
      ${[["hamh", "HAMH JSON"], ["matterbridge", "Matterbridge JSON"], ["google_assistant", "Google Assistant YAML"]].map(([tg, lbl]) => eb("mb_export", lbl, { attrs: `data-target="${tg}"`, dis: mbBusy })).join("")}
      ${expText ? eb("mb_copy_export", esc(s.mb_copy), { cls: "pri" }) : ""}
    </div>
    ${expText ? `<pre>${esc(expText)}</pre>` : ""}`);

  const advFields = [
    [s.mb_url, "mb_base_url", baseUrl, { ph: "http://127.0.0.1:8482" }],
    [`${esc(s.mb_token)}${cfg.has_auth_token ? ` <span class="pill ok">${esc(s.mb_token_saved)}</span>` : ""}`, "mb_auth_token", d.mb_auth_token || "", { type: "password", attrs: 'autocomplete="new-password"', rawLbl: true }],
    [s.mb_name, "mb_bridge_name", bridgeName, { attrs: 'autocomplete="off"' }],
    [s.mb_port, "mb_bridge_port", bridgePort, { type: "number", attrs: 'min="1024" max="65535" inputmode="numeric"' }],
    [s.mb_country, "mb_country_code", countryCode, { attrs: `maxlength="2" ${NO_AUTO}` }],
    [s.mb_passcode, "mb_passcode", passcode, { type: "number", attrs: 'inputmode="numeric"' }],
    [s.mb_disc, "mb_discriminator", discriminator, { type: "number", attrs: 'min="0" max="4095" inputmode="numeric"' }],
    [s.mb_project, "mb_project_id", projectId, { fCls: "span2", ph: "my-gcp-project-id" }],
  ];
  const advDetails = ecoBox(icon, "tune", 16, esc(s.br_adv_summary), `
      ${swRow('data-ch="lazy" data-mod="ecosystems" data-fn="mb_toggle"', enabled, s.mb_enable, esc)}
      ${!enabled ? bannerHtml(icon, "", esc(s.mb_zero_hint), { style: "margin:10px 0 0" }) : ""}
      <div class="form-grid" style="margin-top:12px">
        ${bs(esc, s.mb_backend, "mb_backend", backend, [["auto", "Auto"], ["hamh", "HAMH"], ["matterbridge", "Matterbridge"]])}
        ${advFields.map(([l, k, v, o]) => fieldHtml(o.rawLbl ? l : esc(l), bi(esc, k, v, o), o.fCls || "")).join("")}
      </div>
      ${cfg.has_auth_token ? `<div class="mt8">${swRow('data-bind="lazy.ecosystems.mb_clear_token"', !!d.mb_clear_token, s.mb_token_clear, esc)}</div>` : ""}
      <div class="card-foot mt10">
        ${eb("mb_probe", esc(s.mb_probe), { ic: spin || icon("magnify", 15), dis: mbBusy })}
        ${eb("mb_save", esc(s.save), { cls: "pri", ic: icon("check", 15), dis: mbBusy })}
      </div>
      ${commHtml}${filterHtml}${nativeHtml}${exportHtml}`, { bind: "lazy.ecosystems.mb_adv", open: draftOr(d, "mb_adv", preset === "custom") });

  const quickConnectCard = `<article class="card ${tab ? "" : "mt"}">
    <h2>${icon("hub", 20)}<span>${esc(s.br_quick_title)}</span><span class="sp"></span>
      ${dotPill(esc(enabled ? s.enabled_on : s.enabled_off), enabled ? "ok" : "")}
      ${eb("br_overview", esc(s.br_refresh), { ic: icon("refresh", 14, mbBusy ? "spin" : ""), dis: mbBusy })}
    </h2>
    <p class="muted eco-note">${esc(s.mb_hint)}</p>
    ${statusStrip}
    <div class="acts mb10">
      <button type="button" class="btn pri" data-a="lazy" data-mod="ecosystems" data-fn="mb_quick_setup" ${mbBusy ? "disabled" : ""}>${spin || icon("flash", 15)}${esc(s.br_quick_btn)}</button>
      ${eb("mb_detect", esc(s.mb_detect), { ic: icon("magnify", 15), dis: mbBusy })}
      ${eb("mb_preview", esc(s.mb_preview), { ic: icon("tune", 15), dis: mbBusy })}
      ${eb("br_expose_apply", esc(s.br_expose_btn), { ic: icon("check", 15), dis: mbBusy })}
    </div>
    ${hasArchivedT0bst4r ? bannerHtml(icon, "warn", esc(s.br_t0bst4r_warn), { style: "margin:8px 0" }) : ""}
    ${quickRes && !quickRes.ok ? bannerHtml(icon, "err", `${esc(s.br_quick_fail)}${quickRes.error ? ` (<code>${esc(quickRes.error)}</code>)` : ""}`, { style: "margin:8px 0" }) : ""}
    ${detectHtml}
    <div class="my8">
      <div class="muted mb6" style="font-size:12px">${esc(s.br_preset_lbl)}</div>
      <div class="chips">${[["google_safe", s.br_preset_google], ["non_homekit", s.br_preset_non_hk], ["custom", s.br_preset_custom]].map(([k, lbl]) => `<button type="button" class="chip ${preset === k ? "on" : ""}" aria-pressed="${preset === k}" data-a="lazy" data-mod="ecosystems" data-fn="mb_preset" data-preset="${esc(k)}">${esc(lbl)}</button>`).join("")}</div>
    </div>
    <div class="my8">
      <div class="muted mb6" style="font-size:12px">${esc(s.br_areas_lbl)}</div>
      ${areas.length ? `<div class="chips">${areas.map((a) => `<button type="button" class="chip ${areaSet.has(a.id) ? "on" : ""}" aria-pressed="${areaSet.has(a.id)}" data-a="lazy" data-mod="ecosystems" data-fn="mb_area_chip" data-area="${esc(a.id)}">${esc(a.name)}</button>`).join("")}</div>` : `<p class="muted" style="margin:0;font-size:12px">${esc(s.br_areas_empty)}</p>`}
    </div>
    ${qrBox}${overlapBanner}
    ${expApplyRes ? bannerHtml(icon, expApplyRes.ok ? "ok" : "warn", esc(expApplyRes.ok ? `${s.br_expose_ok}${expApplyRes.counts?.exposed ?? 0} · ${s.br_expose_skip}${expApplyRes.counts?.skipped ?? 0}` : (expApplyRes.reason || s.probe_fail)), { style: "margin:8px 0" }) : ""}
    ${pv ? `<div class="sub-card my8"><div class="sub-card-body">
      <div class="meta-line"><span class="pill ok num">${esc(s.mb_matched)}: ${esc(pv.matched_count ?? 0)}</span><span class="pill pri num">${esc(s.mb_endpoints)}: ${esc(pv.endpoint_count ?? 0)}</span><span class="pill num">${esc(s.mb_merged)}: ${esc(pv.merged_count ?? 0)}</span></div>
      ${(pv.endpoints || []).slice(0, 20).map((ep) => `<div class="row"><div class="name"><b>${esc(ep.name || ep.entity_id)}</b><small><code>${esc(ep.entity_id)}</code> · <code>${esc(ep.device_type_hex || "")} ${esc(ep.device_type_name || "")}</code></small></div><span class="pill">${esc((ep.clusters || []).join(", "))}</span></div>`).join("")}
    </div></div>` : ""}
    ${advDetails}
  </article>`;

  return `${renderCuratorCard(ov, d, busy, s, esc, icon, isZh)}${quickConnectCard}${renderHomeKitCard(ov, d, busy, s, esc, icon)}${renderMeshPoolCard(data, d, busy, s, esc, icon, isZh)}`;
}


export function renderRouterWanCard(data, d, busy, s, esc, icon, isZh) {
  const rw = (d && d.router_wan_status) || (data && data.router_wan) || {};
  const rwBusy = !!(busy && busy.has("router_wan"));
  const enabled = d && d.rw_enabled !== undefined ? !!d.rw_enabled : !!rw.enabled;
  const hostVal = d && d.rw_host !== undefined ? String(d.rw_host) : String(rw.host || "");
  const st = rw.data || {};
  const connected = st.connected === true || st.connection_status === "Connected";
  const extIp = st.external_ip || "";
  const upStr = st.uptime_s ? fmtUptime(st.uptime_s, isZh) : "";
  const rxBytes = Number(st.bytes_received || 0);
  const txBytes = Number(st.bytes_sent || 0);
  const res = d && d.rw_res;

  return `<article class="card mt">
  <h2>${icon("router-wireless", 20)}<span>${isZh ? "路由器 UPnP / IGD WAN 状态与实体纳管" : "Router UPnP / IGD WAN Monitor & Adoption"}</span><span class="sp"></span>
    ${rw.running ? dotPill(esc(connected ? (isZh ? "WAN 已连通" : "WAN Connected") : (isZh ? "轮询中" : "Polling")), connected ? "ok" : "warn") : `<span class="pill">${isZh ? "按需启用" : "On-Demand"}</span>`}
  </h2>
  <p class="muted" style="margin:0 0 10px;font-size:13px">${isZh ? "基于 Rust 原生 UPnP/IGD SSDP 与 SOAP 引擎采集公网 IP、物理链路与上下行字节计数，并一键将 HA 原生 upnp WAN 实体归并至路由器设备卡片。" : "Rust-native UPnP/IGD SSDP & SOAP WAN telemetry (external IP, link status, RX/TX counters) with one-click HA upnp entity adoption."}</p>
  ${st && (extIp || st.connection_status || st.physical_link_status) ? `<div class="meta-line mb8">
    ${extIp ? `<span class="pill ok num">IP: ${esc(extIp)}</span>` : ""}
    ${st.connection_status ? `<span class="pill">${esc(st.connection_status)}</span>` : ""}
    ${st.physical_link_status ? `<span class="pill">${isZh ? "链路" : "Link"}: ${esc(st.physical_link_status)}</span>` : ""}
    ${upStr ? `<span class="pill num">${isZh ? "在线" : "Uptime"}: ${esc(upStr)}</span>` : ""}
    ${rxBytes > 0 || txBytes > 0 ? `<span class="pill num">RX ${esc(fmtClipBytes(rxBytes))} / TX ${esc(fmtClipBytes(txBytes))}</span>` : ""}
  </div>` : ""}
  <div class="form-grid" style="margin-bottom:10px">
    ${swRow('data-bind="lazy.ecosystems.rw_enabled"', enabled, isZh ? "启用 Rust UPnP/IGD WAN 实时监测" : "Enable Rust UPnP/IGD WAN Monitor", esc)}
    <label class="field"><span>${isZh ? "路由器网关地址（留空自动解析）" : "Router Host (blank = auto)"}</span>
      <input data-bind="lazy.ecosystems.rw_host" value="${esc(hostVal)}" placeholder="router.local" ${NO_AUTO}>
    </label>
  </div>
  <div class="acts">
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="rw_save_adopt" ${rwBusy ? "disabled" : ""}>${rwBusy ? icon("refresh", 14, "spin") : icon("check", 14)}${isZh ? "保存配置并纳管 UPnP 实体" : "Save & Adopt UPnP Entities"}</button>
    <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="rw_refresh" ${rwBusy ? "disabled" : ""}>${icon("refresh", 14)}${isZh ? "刷新 WAN 状态" : "Refresh Status"}</button>
  </div>
  ${res ? bannerHtml(icon, "ok", esc(isZh ? `已保存 WAN 配置，纳管 UPnP 实体 ${res.count ?? 0} 项${res.host ? `（目标网关 ${res.host}）` : ""}` : `Saved WAN settings; adopted ${res.count ?? 0} UPnP entities`), { style: "margin:8px 0 0" }) : ""}
</article>`;
}
