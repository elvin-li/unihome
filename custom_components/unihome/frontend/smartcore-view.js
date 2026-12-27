import { _confirmModal } from "./smartcore-modal.js";
// Lazy-loaded SmartCore Omni-Gateway sub-console (HAP, Matter Bridge, and Gemini Home):
// renders a WAI-ARIA role="tablist" with roving tabindex and arrow-key navigation,
// imperative ShadowRoot <dialog> confirmations, data-bind="lazy.smartcore.*" drafts,
// and safe data:image/svg+xml <img> QR previews.
import {
  busyCall,
  copyText,
  esc as _esc,
  isZhLang,
  lazyDraft,
  NO_AUTO,
  opt,
  safeSvgImg,
  swRow,
  useCss,
} from "./view-utils.js";

const SC_TABS = ["hap", "matter", "gemini"];
const _TAB_BOUND = new WeakSet();

const SC_CSS = `
.sc-tablist{display:flex;gap:4px;border-bottom:1px solid var(--uh-div);margin:8px 0 14px;overflow-x:auto;scrollbar-width:none}
.sc-tablist::-webkit-scrollbar{display:none}
.sc-tab{position:relative;background:none;border:0;color:var(--uh-sec);padding:9px 14px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;flex:none;white-space:nowrap}
.sc-tab:hover{color:var(--uh-pt)}
.sc-tab:focus-visible{outline:2px solid var(--uh-pri);outline-offset:-2px;border-radius:6px}
.sc-tab[aria-selected="true"]{color:var(--uh-pri)}
.sc-tab[aria-selected="true"]::after{content:"";position:absolute;inset:auto 0 0;border-block-end:3px solid var(--uh-pri)}
.sc-qr{display:flex;gap:14px;align-items:center;flex-wrap:wrap;padding:12px;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s2);color:var(--uh-pt)}
.sc-qr-img{width:136px;height:136px;background:#fff;padding:6px;border-radius:8px;flex:none;display:block}
.sc-qr-code{margin:4px 0}
.sc-sub{margin:0 0 8px;font-size:12.5px}
.sc-empty-hint{margin:4px 0;font-size:12.5px}
.sc-alert{padding:10px 12px;border-radius:10px;border:1px solid var(--uh-div);margin:10px 0;font-size:13px;color:var(--uh-pt)}
.sc-alert.warn{background:var(--uwb);border-color:color-mix(in oklab,var(--uh-warn) 38%,transparent)}
.sc-alert.ok{background:var(--uob);border-color:color-mix(in oklab,var(--uh-ok) 38%,transparent)}
.sc-alert.err{background:var(--ueb);border-color:color-mix(in oklab,var(--uh-err) 38%,transparent)}
.sc-form{display:grid;gap:10px}
.sc-field{display:flex;flex-direction:column;gap:4px;min-inline-size:0}
.sc-field.span2{grid-column:1/-1}
.sc-field label{font-size:12px;font-weight:600;color:var(--uh-sec)}
.sc-field input,.sc-field select{font:inherit;padding:8px 10px;border-radius:8px;border:1px solid var(--uh-bdr);background:var(--uh-s1);color:var(--uh-pt);min-height:38px;box-sizing:border-box;width:100%}
.sc-field input:focus-visible,.sc-field select:focus-visible{outline:2px solid var(--uh-pri);outline-offset:1px}
.sc-hint{font-size:11.5px;color:var(--uh-sec)}
.sc-pwd-row{display:flex;gap:6px;align-items:center}
.sc-pwd-row input{flex:1}
.sc-room-box{margin:10px 0;padding:10px 12px;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s2)}
.sc-sub-list{display:grid;gap:8px;margin-top:10px}
.sc-sub-item{padding:10px 12px;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s2)}
.sc-sub-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.sc-sub-acts{display:flex;gap:6px;margin-left:auto}
dialog.sc-dlg{border:1px solid var(--uh-bdr);border-radius:16px;padding:18px 20px;max-width:440px;width:calc(100% - 32px);background:var(--uh-s1);color:var(--uh-pt);box-shadow:0 16px 40px rgba(0,0,0,.28)}
dialog.sc-dlg:modal{overscroll-behavior:contain}
dialog.sc-dlg::backdrop{background:rgba(0,0,0,.48);backdrop-filter:blur(4px)}
dialog.sc-dlg h3{margin:0 0 8px;font-size:16px}
dialog.sc-dlg .sc-dlg-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.sc-dual-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:10px 0 6px}
.sc-dual-card{display:flex;gap:10px;align-items:center;padding:10px 12px;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s2);min-inline-size:0}
.sc-dual-card .sc-qr-img{width:76px;height:76px;padding:4px}
.sc-dual-meta{flex:1;min-inline-size:0;display:grid;gap:3px}
.sc-dual-meta code{font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:block}
.sc-shard-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:6px;font-size:12px}
.sc-shard-svg{width:110px;height:7px;border-radius:999px;overflow:hidden;flex:none;display:block}
.sc-shard-bg{fill:color-mix(in oklab,var(--uh-sec) 22%,transparent)}
.sc-shard-fg{fill:var(--uh-ok,#16a34a)}
.sc-shard-fg.warn{fill:var(--uh-warn,#d97706)}
.sc-undo-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
@container(max-width:560px){.sc-dual-grid{grid-template-columns:1fr}}
@container(max-width:500px){.sc-field.span2{grid-column:auto}}
@container(max-width:420px){.sc-tablist{flex-wrap:wrap}.sc-tab{padding:7px 10px;font-size:12.5px}}
@media (forced-colors:active){
  .sc-tab[aria-selected="true"]{color:Highlight}
  .sc-tab[aria-selected="true"]::after{border-block-end-color:Highlight}
  .sc-tab:focus-visible,.sc-field input:focus-visible,.sc-field select:focus-visible{outline:2px solid Highlight}
  .sc-qr,.sc-alert,dialog.sc-dlg{border-color:CanvasText}
}
`;

function _draft(panel) {
  return panel && typeof panel === "object" ? lazyDraft(panel, "smartcore") : {};
}

function _isZh(panel, lang) {
  return isZhLang(lang || panel?._effLang?.() || panel?.lang || panel?._hass?.locale?.language || panel?._hass?.language);
}

function _clampPort(raw, fallback = 5540) {
  const n = parseInt(String(raw ?? "").trim(), 10);
  if (!Number.isFinite(n) || Number.isNaN(n)) return fallback;
  return Math.max(1, Math.min(65535, n));
}

function _maybeAutoLoad(panel, d) {
  if (!panel || typeof panel._ws !== "function") return;
  if (d.status || d._sc_loading || d._sc_loaded) return;
  if ((d._sc_err_cnt || 0) >= 3 || (d._sc_retry_at && Date.now() < d._sc_retry_at)) return;
  d._sc_loading = true;
  let req;
  try {
    req = Promise.resolve(panel._ws("unihome/smartcore_status", {}));
  } catch (err) {
    d._sc_loading = false;
    d._sc_err = err?.message || err?.code || String(err || "Error");
    d._sc_err_cnt = (d._sc_err_cnt || 0) + 1;
    d._sc_retry_at = Date.now() + 5000;
    return;
  }
  req
    .then((res) => {
      d._sc_loading = false;
      if (panel._dc || panel.isConnected === false) return;
      if (res && res.ok === false) {
        d._sc_err = res.detail ? `${res.error || "error"}: ${res.detail}` : (res.error || res.message || "Error");
        d._sc_err_cnt = (d._sc_err_cnt || 0) + 1;
        d._sc_retry_at = Date.now() + 5000;
      } else {
        delete d._sc_err;
        delete d._sc_retry_at;
        d._sc_err_cnt = 0;
        d._sc_loaded = true;
        if (res && !d.status) d.status = res;
      }
      panel._render?.();
    })
    .catch((err) => {
      d._sc_loading = false;
      if (panel._dc || panel.isConnected === false) return;
      d._sc_err = err?.message || err?.code || String(err || "Error");
      d._sc_err_cnt = (d._sc_err_cnt || 0) + 1;
      d._sc_retry_at = Date.now() + 5000;
      panel._render?.();
    })
    .finally(() => {
      d._sc_loading = false;
    });
}

function _bindTabKeyboard(panel) {
  const sr = panel?.shadowRoot;
  if (!sr || typeof sr.addEventListener !== "function" || _TAB_BOUND.has(sr)) return;
  _TAB_BOUND.add(sr);
  sr.addEventListener("keydown", (e) => {
    const tabEl = e.target?.closest
      ? e.target.closest('.sc-tablist [role="tab"]')
      : (e.target?.dataset?.fn === "sc_tab" ? e.target : null);
    if (!tabEl) return;
    const idx = SC_TABS.indexOf(tabEl.dataset?.tab);
    if (idx < 0) return;
    let nextIdx = -1;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % SC_TABS.length;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + SC_TABS.length) % SC_TABS.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = SC_TABS.length - 1;
    else return;
    e.preventDefault();
    const nextTab = SC_TABS[nextIdx];
    const d = _draft(panel);
    d.tab = nextTab;
    panel._render?.();
    const focusNext = () => {
      const btn = sr.getElementById?.(`sc-tab-${nextTab}`) || sr.querySelector?.(`#sc-tab-${nextTab}`);
      btn?.focus?.({ preventScroll: true });
    };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(focusNext);
    else if (typeof queueMicrotask === "function") queueMicrotask(focusNext);
    else focusNext();
  });
}

export function renderSmartCoreCard({ busy, esc = _esc, icon, lang, panel }) {
  const cssHtml = useCss(panel, "data-uh-smartcore-css", SC_CSS);
  _bindTabKeyboard(panel);
  const _icon = typeof icon === "function" ? icon : () => "";
  const d = _draft(panel);
  _maybeAutoLoad(panel, d);
  const isZh = _isZh(panel, lang);
  const st = d.status || null;
  const tab = SC_TABS.includes(d.tab) ? d.tab : "hap";
  const scBusy = !!(busy && busy.has("smartcore"));

  const t = {
    title: isZh ? "SmartCore 三合一原生内核网桥" : "SmartCore Native Omni-Gateway",
    sub: isZh
      ? "单 Rust 扩展直连：HomeKit 无损夺舍 + 纯原生 Matter Bridge + Gemini Home 语义中枢"
      : "Single Rust abi3 Core: Zero-Re-Pair HomeKit + Native Matter Bridge + Gemini Home",
    refresh: isZh ? "刷新状态" : "Refresh",
    tablist: isZh ? "SmartCore 网关模式" : "SmartCore Gateways",
    t_hap: isZh ? "HomeKit 原生桥" : "HomeKit Bridge",
    t_matter: isZh ? "Matter / Google Home" : "Matter Bridge",
    t_gemini: isZh ? "Gemini Home 语义引擎" : "Gemini Home",
  };

  const hap = (st && st.hap) || {};
  const matter = (st && st.matter) || {};
  const gemini = (st && st.gemini) || {};
  const sb = (st && st.switchboard) || {};
  const legacyHap = st && st.legacy_hap ? st.legacy_hap : null;
  const hamhList = (st && Array.isArray(st.hamh_installs) && st.hamh_installs) || [];
  const portConflict = st?.port_conflict ?? matter?.port_conflict ?? null;

  const renderHapPanel = () => {
    const haItems = (legacyHap && legacyHap.homeassistant_homekit) || [];
    const hbItems = (legacyHap && legacyHap.homebridge) || [];
    const allLegacy = [...haItems, ...hbItems];
    const hasBackups = Object.keys(hap.backups || {}).length > 0;
    const hapActiveHtml = hap.running
      ? `<div class="sc-alert ok" role="status"><b>${isZh ? "Rust HomeKit 原生桥运行中" : "Rust HomeKit Bridge Running"}: ${esc(hap.bridge_name || "SmartCore HAP")}</b>
        <div class="sc-hint">:${esc(hap.port || 0)} · ${esc(hap.metrics?.paired_clients_count || 0)} ${isZh ? "已配对端" : "paired"} · ${esc(hap.metrics?.accessory_count || 0)} ${isZh ? "配件" : "accessories"}</div></div>`
      : "";
    const legacyHtml = allLegacy.length
      ? allLegacy
          .map((b) => {
            const isTaken =
              (hap.running && hap.takeover_entry_id === b.entry_id) ||
              (b.disabled_by === "user" && Boolean(hap.backups && hap.backups[b.entry_id]));
            const actBtn = isTaken
              ? `<span class="pill ok">${isZh ? "已接管" : "Taken Over"}</span>`
              : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_takeover_confirm" data-eid="${esc(b.entry_id)}" data-src="${esc(b.source)}" ${scBusy ? "disabled" : ""}>${isZh ? "一键无损夺舍" : "Lossless Takeover"}</button>`;
            return `<div class="row"><div class="name"><b>${esc(b.title || b.entry_id)}</b>
            <span class="pill">${esc(b.source === "homebridge" ? "Homebridge" : "HA HomeKit")}</span>
            <small><code>${esc(b.mac || "")}</code> · :${esc(b.port)} · ${esc(b.paired_count || 0)} ${isZh ? "已配对端" : "paired"} · ${esc(b.aid_count || 0)} ${isZh ? "配件" : "AIDs"}</small></div>
            ${actBtn}</div>`;
          })
          .join("")
      : `<p class="muted sc-empty-hint">${isZh ? "点击“扫描存量桥接”检查本地 HA HomeKit 或 Homebridge 存档。" : "Click Scan Legacy Bridges to detect HA HomeKit or Homebridge persist/ state."}</p>`;

    const hapQrImg = safeSvgImg(hap.setup_qr_svg, isZh ? "HomeKit 配对二维码" : "HomeKit Setup QR Code", esc);
    const qrBlock = (hap.primary_running !== false) && (hapQrImg || hap.setup_uri)
      ? `<div class="sc-qr mt8">${hapQrImg}<div><b>${esc(hap.bridge_name || "SmartCore HAP")}</b><p class="muted sc-qr-code"><code>${esc(hap.setup_uri || "")}</code></p><small>${isZh ? "端口" : "Port"} ${esc(hap.port || 0)} · ${isZh ? "会话" : "Sessions"} ${esc(hap.metrics?.active_sessions || 0)} · ${isZh ? "15ms 写合并" : "15ms Write Coalescing"}</small></div></div>`
      : "";

    const roomSplitOn = !!hap.room_bridges_enabled;
    const pausePrimaryOn = hap.pause_primary_for_room_bridges !== false;
    const subBridges = Array.isArray(hap.bridges) ? hap.bridges : [];
    const expandedQr = d.hap_qr_bid || "";
    const subHtml = subBridges.length
      ? `<div class="sc-sub-list">${subBridges
          .map((sbItem) => {
            const bid = String(sbItem.bridge_id || "");
            const isOpen = expandedQr === bid;
            const sQrImg = isOpen
              ? safeSvgImg(sbItem.setup_qr_svg, isZh ? "分桥二维码" : "Sub-Bridge QR", esc)
              : "";
            const sQrBlock = isOpen && (sQrImg || sbItem.setup_uri)
              ? `<div class="sc-qr mt8">${sQrImg}<div><b>${esc(sbItem.bridge_name || bid)}</b><p class="muted sc-qr-code"><code>${esc(sbItem.setup_uri || "")}</code></p></div></div>`
              : "";
            return `<div class="sc-sub-item"><div class="sc-sub-head">
              <b>${esc(sbItem.bridge_name || bid)}</b>
              ${sbItem.room ? `<span class="pill">${esc(sbItem.room)}</span>` : ""}
              <span class="pill ${sbItem.running ? "ok" : ""}">${esc(sbItem.running ? (isZh ? "运行中" : "Running") : (isZh ? "已停用" : "Stopped"))}</span>
              <span class="sc-hint">:${esc(sbItem.port || 0)} · ${esc(sbItem.entity_count || 0)} ${isZh ? "设备" : "items"} · ${esc(sbItem.metrics?.paired_clients_count || 0)} ${isZh ? "已配对" : "paired"}</span>
              <div class="sc-sub-acts">
                ${sbItem.running ? `<button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_sub_qr" data-bid="${esc(bid)}">${isZh ? (isOpen ? "收起二维码" : "二维码") : (isOpen ? "Hide QR" : "QR")}</button>` : ""}
                ${(!sbItem.managed_by_room_split || !sbItem.running) ? `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_rm_sub" data-bid="${esc(bid)}" ${scBusy ? "disabled" : ""}>${isZh ? "删除" : "Remove"}</button>` : ""}
              </div>
            </div>${sQrBlock}</div>`;
          })
          .join("")}</div>`
      : "";

    const roomBoxHtml = `<div class="sc-room-box">
      <div class="acts">
        <button type="button" class="btn sm ${roomSplitOn ? "danger-ghost" : "pri"}" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_room_toggle" data-next="${roomSplitOn ? "0" : "1"}" ${scBusy ? "disabled" : ""}>
          ${isZh ? (roomSplitOn ? "关闭按房间分桥（切回单主桥）" : "开启按房间自动分桥（HomeKit 分房）") : (roomSplitOn ? "Disable Per-Room Bridges" : "Enable Per-Room Bridges")}
        </button>
        ${roomSplitOn ? `<button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_room_sync" ${scBusy ? "disabled" : ""}>${_icon("refresh", 14)}${isZh ? "同步房间分桥" : "Sync Room Bridges"}</button>` : ""}
        <span class="pill ${roomSplitOn ? "ok" : ""}">${esc(roomSplitOn ? (isZh ? "多桥分房模式" : "Per-Room Mode") : (isZh ? "单桥模式" : "Single Bridge"))}</span>
      </div>
      <div class="sc-hint mt8">${isZh
        ? `HAP 单桥协议不主动同步 HA 房间；开启后将按房间拆出独立分桥（每桥独立端口与二维码，手机扫码时直接选房间），并${pausePrimaryOn ? "暂停" : "保留"}单主桥，可随时无损切回。`
        : "Single-bridge HAP cannot push HA rooms to Apple Home. Enabling creates one independent bridge per room (select its room while scanning) and can pause the single primary bridge cleanly."}</div>
      ${subHtml}
    </div>`;

    return `
      ${hapActiveHtml}
      <div class="acts mb8">
        <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_scan" ${scBusy ? "disabled" : ""}>${_icon("magnify", 14)}${isZh ? "扫描存量桥接" : "Scan Legacy Bridges"}</button>
        <button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_create" ${scBusy ? "disabled" : ""}>${_icon("plus", 14)}${isZh ? "新建分桥" : "Create Bridge"}</button>
        ${hap.running ? `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_stop" ${scBusy ? "disabled" : ""}>${isZh ? "停止 HAP 桥" : "Stop HAP"}</button>` : ""}
        ${hasBackups ? `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_rollback_confirm" ${scBusy ? "disabled" : ""}>${isZh ? "一键回滚原桥" : "Rollback"}</button>` : ""}
      </div>
      ${d.hap_shard_plan ? `<div class="sc-alert ${d.hap_shard_plan.needs_sharding ? "warn" : "ok"}"><b>${esc(isZh ? `150 上限分片规划：建议 ${d.hap_shard_plan.shard_count || 1} 个桥接实例` : `150-Limit Shard Plan: ${d.hap_shard_plan.shard_count || 1} bridge shard(s)`)}</b><div class="sc-hint">${esc((d.hap_shard_plan.shards || []).map((s) => `${s.bridge_name} (:${s.port}, ${s.accessory_count}/150)`).join(" · "))}</div></div>` : ""}
      ${roomBoxHtml}
      ${legacyHtml}
      ${qrBlock}
    `;
  };

  const renderMatterPanel = () => {
    const manualPath = d.hamh_path ?? "";
    const portVal = d.m_port ?? matter.listen_port ?? 5540;
    const importedId = matter.imported_from_hamh?.bridge_id || "";
    const hamhHtml = hamhList.length
      ? hamhList
          .map((inst) =>
            (inst.bridges || [])
              .map((b) =>
                importedId === b.id
                  ? `<div class="row"><div class="name"><b>${isZh ? "已导入 HAMH 规则" : "Imported HAMH"}: ${esc(b.name)}</b>
                    <small>${esc(inst.storage_path)} · ${esc(b.device_count || 0)} ${isZh ? "设备" : "devices"}</small></div>
                    <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_import_hamh" data-bid="${esc(b.id)}" data-path="${esc(inst.storage_path)}" ${scBusy ? "disabled" : ""}>${isZh ? "重新导入" : "Re-import"}</button></div>`
                  : `<div class="sc-alert ok"><b>${isZh ? "发现旧版 home-assistant-matter-hub" : "Detected Legacy HAMH"}: ${esc(b.name)}</b>
                    <div class="sc-hint">${esc(inst.launchd_label || inst.storage_path)} · ${esc(b.device_count || 0)} ${isZh ? "设备" : "devices"} · ${esc(b.port)} ${isZh ? "端口" : "port"}</div>
                    <div class="acts mt8"><button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_import_hamh" data-bid="${esc(b.id)}" data-path="${esc(inst.storage_path)}" ${scBusy ? "disabled" : ""}>${isZh ? "一键导入 HAMH 过滤规则与名称" : "Import HAMH Rules"}</button></div></div>`,
              )
              .join(""),
          )
          .join("")
      : "";

    let conflictHtml = "";
    const hasConflict = Boolean(portConflict?.conflict) && !matter.running && !portConflict?.owned_by_smartcore;
    if (hasConflict) {
      conflictHtml = `<div class="sc-alert err" role="alert"><b>${isZh ? "端口 UDP :5540 占用冲突" : "UDP :5540 Port Conflict"}</b>
        <div>${esc(portConflict.message || "")}</div>
        ${portConflict.stop_command ? `<div class="mt8"><code>${esc(portConflict.stop_command)}</code> <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_copy_stop" data-cmd="${esc(portConflict.stop_command)}">${isZh ? "复制停用命令" : "Copy Stop Command"}</button></div>` : ""}
        <div class="acts mt8"><button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_start" ${scBusy ? "disabled" : ""}>${isZh ? "重新检测并接管 :5540" : "Recheck & Take Over :5540"}</button></div></div>`;
    } else if (portConflict?.http_port_alive) {
      conflictHtml = `<div class="sc-alert warn" role="status"><b>${isZh ? "检测到旧版 HTTP 管理端口仍在运行" : "Legacy HTTP Port Alive"}</b>
        <div>${esc(portConflict.message || (isZh ? "UDP :5540 当前空闲，但旧版 HAMH/Matterbridge HTTP 服务仍在运行。" : "UDP :5540 is free, though a legacy HAMH/Matterbridge HTTP service is still active."))}</div></div>`;
    } else if (portConflict && portConflict.conflict === false && !matter.running) {
      const checkedPort = portConflict.port || portVal || 5540;
      conflictHtml = `<div class="sc-alert ok" role="status">${esc(portConflict.message || (isZh ? `UDP :${checkedPort} 空闲可用` : `UDP :${checkedPort} is free and ready`))}</div>`;
    }

    const fabrics = Array.isArray(matter.fabrics) ? matter.fabrics : [];
    const bridgedCount = Math.max(0, Number(matter.metrics?.bridged_devices || 0));
    const matterActiveHtml = matter.running
      ? `<div class="sc-alert ok" role="status"><b>${isZh ? "Rust Matter 1.3 网桥运行中" : "Rust Matter 1.3 Bridge Running"}: ${esc(matter.node_label || "UniHome")}</b>
        <div class="sc-hint">UDP :${esc(matter.listen_port || portVal)} · ${esc(bridgedCount)} ${isZh ? "桥接设备" : "bridged"} · ${esc(fabrics.length)} Fabrics</div></div>`
      : "";

    const pairing = matter.pairing || {};
    const matterQrImg = safeSvgImg(pairing.qr_svg, isZh ? "Matter 配网二维码" : "Matter Commissioning QR Code", esc);
    const pairingHtml = matterQrImg || pairing.manual_code || pairing.qr_code
      ? `<div class="sc-qr mt8">${matterQrImg}<div><b>${isZh ? "Matter 1.3 配网码 (Google Home / Apple Home 通用)" : "Matter 1.3 Commissioning"}</b>
        <p class="sc-qr-code"><code>${esc(pairing.manual_code || "")}</code></p>
        <div class="sc-hint">${esc(pairing.qr_code || "")}</div>
        <div class="sc-hint mt8">${isZh ? "提示：自建桥接默认采用 CSA 测试厂商 VID 0xFFF1（开发签名 PAA），Apple 家庭或 Google Home 首次扫码前需在对应生态开启 Matter 开发者测试模式。" : "Note: Uses CSA Test VID 0xFFF1 (dev PAA); enable Matter developer/test mode in Apple Home or Google Home before first commissioning."}</div>
        <div class="acts mt8"><button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_ecm" ${scBusy ? "disabled" : ""}>${isZh ? "开启多生态增配窗口 (ECM)" : "Open Multi-Admin Window"}</button></div></div></div>`
      : "";

    const fabricsHtml = fabrics.length
      ? `<div class="mt8"><b>${isZh ? "已绑定生态 Fabrics" : "Bound Fabrics"} (${fabrics.length})</b>${fabrics
          .map((f) => {
            const rawCf = String(f.compressed_fabric_id_hex || f.compressed_fabric_id || "").replace(/^0x/i, "");
            const rawNd = String(f.node_id_hex || f.node_id || "").replace(/^0x/i, "");
            const cfHex = rawCf ? rawCf.toUpperCase().padStart(16, "0") : "";
            const ndHex = rawNd ? rawNd.toUpperCase().padStart(16, "0") : "";
            const opMdns = (cfHex && ndHex) ? ` · ${cfHex}-${ndHex}._matter._tcp` : " · _matter._tcp";
            return `<div class="row"><div class="name"><b>${esc(f.label || `Fabric #${f.fabric_index}`)}</b><small>${isZh ? "索引" : "Index"} ${esc(f.fabric_index)} · VID ${esc(f.vendor_id)}${esc(opMdns)}</small></div>
            <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_rm_fabric_confirm" data-fidx="${esc(f.fabric_index)}" ${scBusy ? "disabled" : ""}>${isZh ? "移除 Fabric" : "Remove"}</button></div>`;
          })
          .join("")}</div>`
      : "";

    return `
      ${matterActiveHtml}
      ${pairingHtml}
      ${conflictHtml}
      ${hamhHtml}
      <form class="sc-form" id="sc-matter-form">
        <div class="form-grid">
          <div class="sc-field"><label for="sc-mat-port">${isZh ? "Matter UDP 端口" : "Matter UDP Port"}</label><input id="sc-mat-port" name="listen_port" type="text" inputmode="numeric" data-bind="lazy.smartcore.m_port" value="${esc(portVal)}" aria-describedby="sc-mat-port-h"><span id="sc-mat-port-h" class="sc-hint">${isZh ? "标准 Matter 端口 5540（IPv4/IPv6 双栈）" : "Standard Matter UDP port 5540"}</span></div>
          <div class="sc-field"><label for="sc-hamh-path">${isZh ? "手动指定 HAMH 数据目录（可选）" : "Manual HAMH Storage Path (optional)"}</label><input id="sc-hamh-path" name="hamh_path" type="text" ${NO_AUTO} data-bind="lazy.smartcore.hamh_path" value="${esc(manualPath)}" placeholder="~/.home-assistant-matter-hub"></div>
        </div>
        <div class="acts">
          <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_scan_hamh" ${scBusy ? "disabled" : ""}>${isZh ? "扫描 HAMH 存档" : "Scan HAMH"}</button>
          <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_check_port" ${scBusy ? "disabled" : ""}>${isZh ? "检查 :5540 占用" : "Check :5540"}</button>
          ${matter.running
            ? `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_stop" ${scBusy ? "disabled" : ""}>${isZh ? "停止 Matter 桥" : "Stop Matter"}</button>`
            : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_matter_start" ${scBusy ? "disabled" : ""}>${isZh ? "启动 Rust Matter 网桥" : "Start Matter Bridge"}</button>`}
        </div>
      </form>
      ${fabricsHtml}
    `;
  };

  const renderGeminiPanel = () => {
    const showKey = !!d.g_show_key;
    const gMetrics = gemini.metrics || {};
    const fastTestRes = d.g_test_res || null;
    const gProto = d.g_proto ?? gemini.protocol ?? "auto";
    const gEn = d.g_en !== undefined ? !!d.g_en : !!gemini.enabled;
    const gFast = d.g_fast !== undefined ? !!d.g_fast : gemini.local_fast_intent !== false;
    return `
      <form class="sc-form" id="sc-gemini-form">
        <div class="form-grid">
          <div class="sc-field"><label for="sc-gem-proto">${isZh ? "协议模式" : "Protocol"}</label><select id="sc-gem-proto" name="protocol" data-bind="lazy.smartcore.g_proto">${opt("auto", "auto", gProto === "auto", false, esc)}${opt("gemini", "Google Gemini Native", gProto === "gemini", false, esc)}${opt("openai", "OpenAI Compatible", gProto === "openai", false, esc)}</select></div>
          <div class="sc-field"><label for="sc-gem-model">${isZh ? "模型" : "Model"}</label><input id="sc-gem-model" name="model" type="text" ${NO_AUTO} data-bind="lazy.smartcore.g_model" value="${esc(d.g_model ?? gemini.model ?? "gemini-2.5-flash")}"></div>
          <div class="sc-field span2"><label for="sc-gem-url">${isZh ? "API Base URL" : "API Base URL"}</label><input id="sc-gem-url" name="base_url" type="url" ${NO_AUTO} data-bind="lazy.smartcore.g_url" value="${esc(d.g_url ?? gemini.base_url ?? "https://generativelanguage.googleapis.com")}"></div>
          <div class="sc-field span2"><label for="sc-gem-key">${isZh ? "API Key" : "API Key"}</label><div class="sc-pwd-row"><input id="sc-gem-key" name="api_key" type="${showKey ? "text" : "password"}" ${NO_AUTO} data-bind="lazy.smartcore.g_key" placeholder="${gemini.key_set ? "***" : "AIza... / sk-..."}" value="${esc(d.g_key || "")}"><button type="button" class="btn sm" aria-pressed="${showKey}" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_toggle_key">${isZh ? (showKey ? "隐藏" : "显示") : (showKey ? "Hide" : "Show")}</button></div></div>
        </div>
        ${swRow('id="sc-gem-en" data-bind="lazy.smartcore.g_en"', gEn, isZh ? "启用 SmartCore Gemini Home 原生对话代理" : "Enable SmartCore Gemini Home Conversation Agent", esc)}
        ${swRow('id="sc-gem-fast" data-bind="lazy.smartcore.g_fast"', gFast, isZh ? "开启本地 <0.5ms 快筛直通（零 Token 消耗）" : "Enable Local <0.5ms Fast-Intent Bypass", esc)}
        <div class="acts">
          <button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_save" ${scBusy ? "disabled" : ""}>${isZh ? "保存并应用" : "Save Gemini Config"}</button>
          <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_sync" ${scBusy ? "disabled" : ""}>${isZh ? "同步 HA 设备与别名图" : "Sync HomeGraph"}</button>
        </div>
        <div class="sc-hint">${isZh ? "图谱设备" : "Graph Devices"}: ${esc(gMetrics.graph_devices || 0)} · ${isZh ? "Token 压缩率" : "Token Saved"}: ${esc((Number.isFinite(Number(gMetrics.last_compression_pct)) ? Number(gMetrics.last_compression_pct) : 0).toFixed(1))}% · ${isZh ? "快筛命中" : "Fast Hits"}: ${esc(gMetrics.fast_hits || 0)}</div>
        <div class="sc-field mt8"><label for="sc-gem-test">${isZh ? "测试本地快筛 / 指令" : "Test Fast-Intent / Command"}</label><div class="sc-pwd-row"><input id="sc-gem-test" name="test_text" type="text" ${NO_AUTO} data-bind="lazy.smartcore.g_test_txt" data-enter="lazy" data-mod="smartcore" data-fn="sc_gem_test" placeholder="${isZh ? "关闭客厅所有灯" : "turn off all living room lights"}" value="${esc(d.g_test_txt || "")}"><button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_test" ${scBusy ? "disabled" : ""}>${isZh ? "本地测速" : "Dry-Run"}</button><button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_run" ${scBusy ? "disabled" : ""}>${isZh ? "执行" : "Run"}</button></div></div>
        ${fastTestRes ? `<div class="sc-alert ok sc-undo-bar"><span>${esc(fastTestRes.answer || "")} <small>(${esc(fastTestRes.latency_us || 0)} μs · ${esc(fastTestRes.used_fast_intent ? (isZh ? "本地快筛命中" : "Fast Intent") : (isZh ? "LLM 路径" : "LLM Path"))})</small></span>${(fastTestRes.undo_available || gemini.undo_available) ? `<button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_undo" data-tok="${esc(fastTestRes.undo_token || gemini.undo_token || "")}" ${scBusy ? "disabled" : ""}>${_icon("undo", 14)}${esc(isZh ? "15秒撤销" : "15s Undo")}</button>` : ""}</div>` : ""}
        ${(!fastTestRes && (gemini.undo_available || gemini.last_undo_token)) ? `<div class="sc-alert ok sc-undo-bar"><span>${esc(isZh ? "最近一次语音/快捷控制仍在可回滚窗口内" : "Last action is still within the 15s rollback window")}</span><button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_gem_undo" data-tok="${esc(gemini.undo_token || gemini.last_undo_token || "")}" ${scBusy ? "disabled" : ""}>${_icon("undo", 14)}${esc(isZh ? "15秒撤销" : "15s Undo")}</button></div>` : ""}
      </form>
    `;
  };

  const shardSum = hap.shard_summary || {};
  const hapAccCnt = Number(shardSum.total_accessories ?? hap.metrics?.accessory_count ?? 0);
  const hapPct = Math.max(0, Math.min(100, Math.round((hapAccCnt / 149) * 100)));
  const hapOver = hapAccCnt > 149;
  const dualHapImg = safeSvgImg(hap.setup_qr_svg, isZh ? "HomeKit 二维码" : "HomeKit QR", esc);
  const dualMatImg = safeSvgImg(matter.pairing?.qr_svg, isZh ? "Matter 二维码" : "Matter QR", esc);
  const dualStripHtml = (dualHapImg || dualMatImg || hapAccCnt > 0)
    ? `<div class="sc-dual-grid">
        <div class="sc-dual-card">${dualHapImg}
          <div class="sc-dual-meta">
            <b>Apple HomeKit ${hap.running ? `<span class="pill ok">${esc(isZh ? "运行中" : "Live")}</span>` : ""}</b>
            ${hap.setup_uri ? `<code>${esc(hap.setup_uri)}</code>` : `<span class="sc-hint">${esc(isZh ? "启动后自动生成矢量配对码" : "Start bridge to render vector QR")}</span>`}
            <div class="sc-shard-row">
              <svg class="sc-shard-svg" viewBox="0 0 100 7" aria-hidden="true"><rect class="sc-shard-bg" width="100" height="7" rx="3.5"/><rect class="sc-shard-fg ${hapOver ? "warn" : ""}" width="${hapPct}" height="7" rx="3.5"/></svg>
              <span class="num">${esc(hapAccCnt)} / 149 ${esc(isZh ? "配件" : "items")}</span>
              ${hapOver ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="smartcore" data-fn="sc_hap_plan_shards" ${scBusy ? "disabled" : ""}>${esc(isZh ? "自动分桥规划" : "Plan Shards")}</button>` : ""}
            </div>
          </div>
        </div>
        <div class="sc-dual-card">${dualMatImg}
          <div class="sc-dual-meta">
            <b>Matter 1.3 ${matter.running ? `<span class="pill ok">${esc(isZh ? "运行中" : "Live")}</span>` : ""}</b>
            ${matter.pairing?.manual_code ? `<code>${esc(matter.pairing.manual_code)}</code>` : `<span class="sc-hint">${esc(isZh ? "Google Home / Apple Home 双生态通用" : "Universal Google & Apple Home")}</span>`}
            <span class="sc-hint">UDP :${esc(matter.listen_port || 5540)} · ${esc((matter.fabrics || []).length)} Fabrics</span>
          </div>
        </div>
      </div>`
    : "";

  const activePanelHtml = tab === "hap"
    ? renderHapPanel()
    : (tab === "matter" ? renderMatterPanel() : renderGeminiPanel());

  const errBanner = !st && d._sc_err
    ? `<div class="sc-alert err" role="alert"><b>${esc(isZh ? "SmartCore 状态加载失败" : "SmartCore status load failed")}:</b> ${esc(d._sc_err)} <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_refresh" ${scBusy ? "disabled" : ""}>${esc(isZh ? "重试" : "Retry")}</button></div>`
    : "";

  return `${cssHtml}
<article class="card sc-card">
  <h2>${_icon("hub", 20)}<span>${esc(t.title)}</span>
    <span class="pill ${st?.runtime_running ? "ok" : ""}">${esc(st?.runtime_running ? (isZh ? "Tokio 运行中" : "Tokio Active") : (isZh ? "按需休眠" : "Lazy Idle"))}</span>
    <span class="pill num">${esc(isZh ? "快通路" : "FastPath")} ${esc(sb.fast_path_commands || 0)} · ${esc(isZh ? "回声抑制" : "EchoGuard")} ${esc(sb.echo_suppressed || 0)}</span>
    <span class="sp"></span>
    <button type="button" class="btn sm" data-a="lazy" data-mod="smartcore" data-fn="sc_refresh" ${scBusy ? "disabled" : ""}>${_icon("refresh", 14, scBusy ? "spin" : "")}${esc(t.refresh)}</button>
  </h2>
  <p class="muted sc-sub">${esc(t.sub)}</p>${errBanner}${dualStripHtml}
  <div class="sc-tablist" role="tablist" aria-label="${esc(t.tablist)}">
    ${SC_TABS.map((k) => {
      const active = tab === k;
      return `<button type="button" role="tab" id="sc-tab-${k}" class="sc-tab" aria-selected="${active}" aria-controls="sc-panel-${k}" tabindex="${active ? 0 : -1}" data-a="lazy" data-mod="smartcore" data-fn="sc_tab" data-tab="${k}">${esc(t[`t_${k}`])}</button>`;
    }).join("")}
  </div>
  <div role="tabpanel" id="sc-panel-${tab}" aria-labelledby="sc-tab-${tab}" tabindex="0">${activePanelHtml}</div>
</article>`;
}

export async function handleAction({ fn, ds, panel, WS }) {
  const d = _draft(panel);
  const isZh = _isZh(panel);
  if (panel && typeof panel === "object") panel._busy = panel._busy || new Set();

  const wsStatus = WS?.SMARTCORE_STATUS || "unihome/smartcore_status";
  const wsHap = WS?.SMARTCORE_HAP_ACTION || "unihome/smartcore_hap_action";
  const wsMatter = WS?.SMARTCORE_MATTER_ACTION || "unihome/smartcore_matter_action";
  const wsGemini = WS?.SMARTCORE_GEMINI_ACTION || "unihome/smartcore_gemini_action";

  const toastErr = (msg) => panel?._toast?.(msg || (isZh ? "操作失败" : "Action failed"));
  const checkRes = (res) => {
    if (res && res.ok === false) {
      toastErr(res.detail ? `${res.error || "error"}: ${res.detail}` : (res.error || res.message));
      return false;
    }
    return true;
  };
  const runBusy = (work) =>
    busyCall(panel, "smartcore", async () => {
      try {
        await work();
      } catch (err) {
        toastErr(err?.message || err?.code || String(err));
      }
    });
  const refresh = async () => {
    delete d._sc_err;
    delete d._sc_retry_at;
    d._sc_err_cnt = 0;
    const res = await panel._ws(wsStatus, {});
    if (checkRes(res) && res) {
      d.status = res;
      d._sc_loaded = true;
    }
  };

  if (fn === "sc_tab") {
    d.tab = SC_TABS.includes(ds?.tab) ? ds.tab : "hap";
    return panel._render?.();
  }
  if (fn === "sc_gem_toggle_key") {
    d.g_show_key = !d.g_show_key;
    return panel._render?.();
  }
  if (fn === "sc_copy_stop" && ds?.cmd) {
    return copyText(ds.cmd, panel, isZh ? "已复制停用命令" : "Stop command copied");
  }
  if (fn === "sc_refresh") return runBusy(refresh);
  if (fn === "sc_hap_scan") {
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "scan" });
      if (!checkRes(res)) return;
      d.status = { ...(d.status || {}), legacy_hap: res };
    });
  }
  if (fn === "sc_hap_takeover_confirm") {
    const src = ds?.src || "homeassistant_homekit";
    const isHb = src === "homebridge";
    const eid = ds?.eid || "";
    const ok = await _confirmModal(panel, {
      title: isZh
        ? (isHb ? "确认无损夺舍 Homebridge 桥" : "确认无损夺舍原 HA HomeKit 桥")
        : (isHb ? "Confirm Lossless Homebridge Takeover" : "Confirm Lossless HA HomeKit Takeover"),
      body: isZh
        ? (isHb
            ? `将备份 Homebridge persist/ 存档 (${eid}) 并接管其 MAC、PIN 与已配对客户端（建议先停止原 Homebridge 进程避免端口冲突）。`
            : `将自动备份原存档并停用旧 HA HomeKit 条目 (${eid})，由 SmartCore Rust HAP 原地接管同一端口与已配对客户端。`)
        : (isHb
            ? `Back up Homebridge persist/ state (${eid}) and take over its MAC, PIN, and paired clients (stop the original Homebridge process first to avoid port conflicts).`
            : `Back up the existing state, disable the legacy HA HomeKit entry (${eid}), and let SmartCore Rust HAP take over the same port and paired clients.`),
      okLabel: isZh ? "确认夺舍" : "Take Over",
      cancelLabel: isZh ? "取消" : "Cancel",
    });
    if (!ok) return;
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "takeover", entry_id: eid, source: src });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_rollback_confirm") {
    const ok = await _confirmModal(panel, {
      title: isZh ? "确认回滚原 HA HomeKit 桥" : "Confirm Rollback to HA HomeKit",
      body: isZh
        ? "将停止 SmartCore Rust HAP 并将最新配对密钥同步回原 HA HomeKit。"
        : "Stop SmartCore Rust HAP and sync the latest pairing keys back to the original HA HomeKit entry.",
      okLabel: isZh ? "确认回滚" : "Rollback",
      cancelLabel: isZh ? "取消" : "Cancel",
    });
    if (!ok) return;
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "rollback" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_create") {
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "create_bridge" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_stop") {
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "stop" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_room_toggle") {
    const nextEn = ds?.next === "1";
    const ok = await _confirmModal(panel, {
      title: isZh
        ? (nextEn ? "开启 HomeKit 按房间自动分桥" : "关闭按房间分桥并切回单主桥")
        : (nextEn ? "Enable Per-Room HAP Bridges" : "Disable Per-Room Bridges"),
      body: isZh
        ? (nextEn
            ? "将为每个房间生成独立 HAP 分桥与二维码（并暂停单主桥以防重复制造配件）；原有主桥配置与配对保留，随时可切回。需用“家庭 App”逐个扫码添加到对应房间。"
            : "将停用按房间分桥（保留配对存档）并恢复原有单主桥运行。")
        : (nextEn
            ? "Creates one HAP sub-bridge per room and pauses the primary single bridge to avoid duplicates. You can switch back without losing primary pairings."
            : "Stops the per-room bridges cleanly (keeping saved state) and restores the primary single bridge."),
      okLabel: isZh ? (nextEn ? "确认开启" : "确认切回") : "Confirm",
      cancelLabel: isZh ? "取消" : "Cancel",
    });
    if (!ok) return;
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "set_room_bridges", enabled: nextEn });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_room_sync") {
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "sync_room_bridges" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_sub_qr") {
    const bid = String(ds?.bid || "");
    d.hap_qr_bid = d.hap_qr_bid === bid ? "" : bid;
    panel._render?.();
    return;
  }
  if (fn === "sc_hap_rm_sub") {
    const bid = String(ds?.bid || "");
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "remove_bridge", bridge_id: bid });
      if (!checkRes(res)) return;
      if (d.hap_qr_bid === bid) d.hap_qr_bid = "";
      await refresh();
    });
  }
  if (fn === "sc_matter_scan_hamh") {
    const mp = panel.shadowRoot?.getElementById?.("sc-hamh-path")?.value ?? d.hamh_path ?? "";
    d.hamh_path = mp;
    return runBusy(async () => {
      const r = await panel._ws(wsMatter, { action: "scan_hamh", storage_path: mp });
      if (!checkRes(r)) return;
      d.status = { ...(d.status || {}), hamh_installs: r.installs || [] };
    });
  }
  if (fn === "sc_matter_import_hamh") {
    return runBusy(async () => {
      const res = await panel._ws(wsMatter, {
        action: "import_hamh",
        bridge_id: ds?.bid || "",
        storage_path: ds?.path || d.hamh_path || "",
      });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_matter_check_port") {
    const portVal = _clampPort(panel.shadowRoot?.getElementById?.("sc-mat-port")?.value ?? d.m_port, 5540);
    d.m_port = portVal;
    return runBusy(async () => {
      const r = await panel._ws(wsMatter, { action: "check_port", port: portVal });
      if (!checkRes(r)) return;
      const prevMatter = (d.status && d.status.matter) || {};
      d.status = {
        ...(d.status || {}),
        port_conflict: r,
        matter: { ...prevMatter, port_conflict: r },
      };
      if (r?.conflict) {
        toastErr(r.message || (isZh ? `端口 :${portVal} 被占用` : `Port :${portVal} is in use`));
      } else if (r?.http_port_alive) {
        panel._toast?.(r.message || (isZh ? `旧版 HTTP 端口仍在运行，UDP :${portVal} 空闲` : `Legacy HTTP port alive; UDP :${portVal} is free`));
      } else {
        panel._toast?.(r?.message || (isZh ? `UDP :${portVal} 空闲可用` : `UDP :${portVal} is free`));
      }
    });
  }
  if (fn === "sc_matter_start") {
    const portVal = _clampPort(panel.shadowRoot?.getElementById?.("sc-mat-port")?.value ?? d.m_port, 5540);
    d.m_port = portVal;
    return runBusy(async () => {
      const res = await panel._ws(wsMatter, { action: "start", port: portVal });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_matter_stop") {
    return runBusy(async () => {
      const res = await panel._ws(wsMatter, { action: "stop" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_matter_ecm") {
    return runBusy(async () => {
      const res = await panel._ws(wsMatter, { action: "open_commissioning" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_matter_rm_fabric_confirm") {
    const fidx = parseInt(ds?.fidx ?? "", 10);
    if (!Number.isFinite(fidx) || fidx < 0) return;
    const ok = await _confirmModal(panel, {
      title: isZh ? `移除 Fabric #${fidx}` : `Remove Fabric #${fidx}`,
      body: isZh
        ? "移除后对应生态中枢需重新配网才能继续控制。"
        : "After removal, that ecosystem controller must be re-commissioned to regain control.",
      okLabel: isZh ? "移除" : "Remove",
      cancelLabel: isZh ? "取消" : "Cancel",
    });
    if (!ok) return;
    return runBusy(async () => {
      const res = await panel._ws(wsMatter, { action: "remove_fabric", fabric_index: fidx });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_gem_save") {
    const sr = panel.shadowRoot;
    const cfg = {
      enabled: sr?.getElementById?.("sc-gem-en")?.checked ?? (d.g_en !== undefined ? !!d.g_en : !!d.status?.gemini?.enabled),
      local_fast_intent: sr?.getElementById?.("sc-gem-fast")?.checked ?? (d.g_fast !== undefined ? !!d.g_fast : d.status?.gemini?.local_fast_intent !== false),
      protocol: sr?.getElementById?.("sc-gem-proto")?.value ?? d.g_proto ?? d.status?.gemini?.protocol ?? "auto",
      model: sr?.getElementById?.("sc-gem-model")?.value ?? d.g_model ?? d.status?.gemini?.model ?? "gemini-2.5-flash",
      base_url: sr?.getElementById?.("sc-gem-url")?.value ?? d.g_url ?? d.status?.gemini?.base_url ?? "",
    };
    const keyVal = sr?.getElementById?.("sc-gem-key")?.value ?? d.g_key ?? "";
    if (keyVal) cfg.api_key = keyVal;
    return runBusy(async () => {
      const res = await panel._ws(wsGemini, { action: "save", config: cfg });
      if (!checkRes(res)) return;
      delete d.g_key;
      await refresh();
      panel._toast?.(panel?.t?.saved || (isZh ? "已保存" : "Saved"));
    });
  }
  if (fn === "sc_gem_sync") {
    return runBusy(async () => {
      const res = await panel._ws(wsGemini, { action: "sync_graph" });
      if (!checkRes(res)) return;
      await refresh();
    });
  }
  if (fn === "sc_hap_plan_shards") {
    return runBusy(async () => {
      const res = await panel._ws(wsHap, { action: "plan_shards" });
      if (!checkRes(res)) return;
      d.hap_shard_plan = res;
    });
  }
  if (fn === "sc_gem_run") {
    const txt = panel.shadowRoot?.getElementById?.("sc-gem-test")?.value ?? d.g_test_txt ?? "";
    d.g_test_txt = txt;
    if (!txt.trim()) return;
    return runBusy(async () => {
      const res = await panel._ws(wsGemini, { action: "command", text: txt, lang: isZh ? "zh" : "en", dry_run: false });
      if (!checkRes(res)) return;
      d.g_test_res = res;
    });
  }
  if (fn === "sc_gem_undo") {
    return runBusy(async () => {
      const res = await panel._ws(wsGemini, { action: "undo", undo_token: String(ds?.tok || "") });
      if (!checkRes(res)) return;
      if (d.g_test_res) d.g_test_res = { ...d.g_test_res, undo_available: false };
      await refresh();
      panel._toast?.(isZh ? `已回滚 ${res.restored_count || 0} 个实体状态` : `Reverted ${res.restored_count || 0} entity state(s)`);
    });
  }
  if (fn === "sc_gem_test") {
    const txt = panel.shadowRoot?.getElementById?.("sc-gem-test")?.value ?? d.g_test_txt ?? "";
    d.g_test_txt = txt;
    if (!txt.trim()) return;
    return runBusy(async () => {
      const res = await panel._ws(wsGemini, { action: "test_fast_intent", text: txt, lang: isZh ? "zh" : "en" });
      if (!checkRes(res)) return;
      d.g_test_res = res;
    });
  }
}

export const handleSmartCoreAction = handleAction;
