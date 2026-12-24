// Slide-over Multi-Brand LAN Setup Wizard + Rust Proactive Health Diagnostics Banner/Drawer.
import { esc as _esc, fieldHtml, isZhLang, NO_AUTO, opt, useCss } from "./view-utils.js";

export const WIZARD_CSS = `
.eco-diag-bar{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:12px 0}
@container(max-width:740px){.eco-diag-bar{grid-template-columns:repeat(2,minmax(0,1fr))}}
.eco-diag-tile{display:flex;flex-direction:column;gap:4px;padding:11px 13px;border-radius:12px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s1) 94%,var(--uh-s2));font-variant-numeric:tabular-nums}
.eco-diag-tile.warn{border-color:color-mix(in oklab,var(--uh-warn) 44%,var(--uh-div));background:color-mix(in oklab,var(--uh-warn) 6%,var(--uh-s1))}
.eco-diag-tile.ok{border-color:color-mix(in oklab,var(--uh-ok) 36%,var(--uh-div))}
.eco-diag-top{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--uh-sec);font-weight:600}
.eco-diag-val{font-size:18px;font-weight:700;color:var(--uh-pt)}
.eco-diag-sub{font-size:11.5px;color:var(--uh-sec)}
.eco-diag-list{display:grid;gap:6px;margin-top:8px}
.eco-wiz-scrim{position:fixed;inset:0;z-index:9996;background:rgba(15,23,42,.38);backdrop-filter:blur(3px)}
.eco-wiz-drawer{position:fixed;top:12px;right:12px;bottom:12px;z-index:9997;width:min(460px,calc(100vw - 24px));border-radius:20px;border:1px solid var(--uh-div);background:var(--uh-s1,#fff);color:var(--uh-pt);box-shadow:-12px 0 36px rgba(15,23,42,.22);display:flex;flex-direction:column;overflow:hidden;animation:uhEcoWizIn .18s cubic-bezier(.22,1,.36,1)}
@keyframes uhEcoWizIn{from{opacity:0;transform:translateX(24px)}to{opacity:1;transform:none}}
.eco-wiz-hd{display:flex;align-items:center;gap:10px;padding:14px 16px;border-bottom:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s1) 94%,var(--uh-s2))}
.eco-wiz-hd h3{margin:0;font-size:15.5px;font-weight:650;flex:1}
.eco-wiz-steps{display:flex;gap:6px;padding:10px 16px;border-bottom:1px solid var(--uh-div);background:var(--uh-s2)}
.eco-wiz-step{flex:1;font-size:11.5px;font-weight:600;padding:5px 8px;border-radius:8px;text-align:center;color:var(--uh-sec);background:color-mix(in oklab,var(--uh-s1) 70%,transparent)}
.eco-wiz-step.on{color:var(--uh-pri);background:color-mix(in oklab,var(--uh-pri) 14%,var(--uh-s1))}
.eco-wiz-body{flex:1;min-height:0;overflow-y:auto;padding:14px 16px;display:grid;gap:12px;align-content:start}
.eco-wiz-brands{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.eco-wiz-bcard{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:10px 12px;border-radius:10px;border:1px solid var(--uh-div);background:var(--uh-s2);color:var(--uh-pt);font:inherit;font-size:12.5px;font-weight:600;cursor:pointer;text-align:start}
.eco-wiz-bcard.on{border-color:var(--uh-pri);background:color-mix(in oklab,var(--uh-pri) 11%,var(--uh-s1));color:var(--uh-pri)}
.eco-wiz-ft{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:12px 16px;border-top:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s1) 94%,var(--uh-s2))}
@media (forced-colors:active){
  .eco-diag-tile,.eco-wiz-drawer,.eco-wiz-bcard{border-color:CanvasText}
}
`;

export function renderProactiveDiagnosticsCard({ diag, busy, esc = _esc, icon, lang = "zh", panel = null }) {
  const cssHtml = useCss(panel, "data-uh-ecowiz-css", WIZARD_CSS);
  const isZh = isZhLang(lang);
  const _ic = typeof icon === "function" ? icon : () => "";
  const isBusy = !!(busy && busy.has("proactive_diag"));
  const counts = diag?.counts || {};
  const batCnt = Number(counts.battery_alerts) || 0;
  const blindCnt = Number(counts.blindspots) || 0;
  const consCnt = Number(counts.consumable_alerts) || 0;
  const touCnt = Number(counts.tou_recommendations) || 0;
  const hapCap = diag?.hap_capacity || {};
  const accCnt = Number(hapCap.accessory_count) || 0;

  const detailsRows = [];
  for (const b of (diag?.battery_alerts || []).slice(0, 3)) {
    const tag = b.cold_sag_compensated
      ? (isZh ? "低温压降补偿（暂缓误报）" : "Cold-sag compensated")
      : (b.needs_replacement ? (isZh ? "需更换纽扣电池" : "Replace coin cell") : (isZh ? "低电量关注" : "Low battery"));
    detailsRows.push(`<div class="row"><div class="name"><b>${esc(b.name)}</b><small>${esc(tag)}${b.ambient_temp_c != null ? ` · ${esc(b.ambient_temp_c)}°C` : ""}</small></div><span class="pill ${b.cold_sag_compensated ? "ok" : "warn"} num">${esc(b.battery_pct)}%</span></div>`);
  }
  for (const bs of (diag?.blindspots || []).slice(0, 3)) {
    detailsRows.push(`<div class="row"><div class="name"><b>${esc(bs.name)}</b><small>${esc(isZh ? "单代理弱信号盲区 · 建议就近增补蓝牙代理" : "Single-proxy weak RSSI blindspot")}</small></div><span class="pill warn num">${esc(bs.rssi)} dBm</span></div>`);
  }
  for (const c of (diag?.consumable_alerts || []).slice(0, 3)) {
    const valStr = c.remaining_pct != null ? `${c.remaining_pct}%` : `${c.remaining_days ?? 0}d`;
    detailsRows.push(`<div class="row"><div class="name"><b>${esc(c.name)}</b><small>${esc(isZh ? "耗材寿命预警" : "Consumable life alert")}</small></div><span class="pill warn num">${esc(valStr)}</span></div>`);
  }
  for (const t of (diag?.tou_recommendations || []).slice(0, 2)) {
    detailsRows.push(`<div class="row"><div class="name"><b>${esc(t.name)}</b><small>${esc(isZh ? `推荐谷电错峰窗口 ${t.recommended_window}` : `Recommended off-peak window ${t.recommended_window}`)}</small></div><span class="pill ok num">${esc(isZh ? `省 ¥${t.estimated_saving_cny}` : `Save ¥${t.estimated_saving_cny}`)}</span></div>`);
  }

  return `${cssHtml}<article class="card mb12">
  <h2>${_ic("radar", 20)}<span>${esc(isZh ? "Rust 原生主动健康巡检" : "Rust Native Proactive Diagnostics")}</span>
    ${diag ? `<span class="pill ${batCnt + blindCnt + consCnt === 0 ? "ok" : "warn"} num">${esc(isZh ? `${batCnt + blindCnt + consCnt} 项提醒` : `${batCnt + blindCnt + consCnt} alerts`)}</span>` : ""}
    ${accCnt > 0 ? `<span class="pill ${hapCap.needs_sharding ? "warn" : "ok"} num">HomeKit ${esc(accCnt)}/149</span>` : ""}
    <span class="sp"></span>
    <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="proactive_diag_run" ${isBusy ? "disabled" : ""}>${_ic("refresh", 14, isBusy ? "spin" : "")}${esc(diag ? (isZh ? "重新巡检" : "Re-scan") : (isZh ? "一键健康巡检" : "Run Check"))}</button>
  </h2>
  ${diag ? `<div class="eco-diag-bar">
    <div class="eco-diag-tile ${batCnt ? "warn" : "ok"}"><div class="eco-diag-top">${_ic("battery-60", 15)}<span>${esc(isZh ? "纽扣电池 / 低温补偿" : "Coin-Cell Health")}</span></div><div class="eco-diag-val">${esc(batCnt)}</div><div class="eco-diag-sub">${esc(diag.ambient_temp_c != null ? (isZh ? `环境基准 ${diag.ambient_temp_c}°C` : `Ambient ${diag.ambient_temp_c}°C`) : (isZh ? "CR2032 压降评估" : "CR2032 sag guard"))}</div></div>
    <div class="eco-diag-tile ${blindCnt ? "warn" : "ok"}"><div class="eco-diag-top">${_ic("bluetooth", 15)}<span>${esc(isZh ? "蓝牙覆盖盲区" : "BLE Blindspots")}</span></div><div class="eco-diag-val">${esc(blindCnt)}</div><div class="eco-diag-sub">${esc(isZh ? "单代理 ≤ -82 dBm" : "1-proxy ≤ -82 dBm")}</div></div>
    <div class="eco-diag-tile ${consCnt ? "warn" : "ok"}"><div class="eco-diag-top">${_ic("water-pump", 15)}<span>${esc(isZh ? "滤芯与耗材寿命" : "Consumables")}</span></div><div class="eco-diag-val">${esc(consCnt)}</div><div class="eco-diag-sub">${esc(isZh ? "净水 / 扫地机 / 新风" : "Filters & brushes")}</div></div>
    <div class="eco-diag-tile ok"><div class="eco-diag-top">${_ic("flash", 15)}<span>${esc(isZh ? "谷电错峰调度" : "TOU Valley Windows")}</span></div><div class="eco-diag-val">${esc(touCnt)}</div><div class="eco-diag-sub">${esc(isZh ? "00:00–08:00 低谷电价" : "Off-peak tariff")}</div></div>
  </div>${detailsRows.length ? `<div class="eco-diag-list">${detailsRows.join("")}</div>` : ""}` : `<p class="muted" style="margin:0;font-size:12.5px">${esc(isZh ? "基于 smarthome-core 原生算子检测纽扣电池冬季低温虚电、单代理信号盲区、家电耗材余量、峰谷电错峰预约窗口及 HomeKit 150 配件分片容量。" : "Evaluates winter coin-cell voltage sag, single-proxy BLE coverage blindspots, appliance consumable life, off-peak TOU windows, and HomeKit 150-accessory shard capacity.")}</p>`}
</article>`;
}

export function renderBrandSetupDrawer({ hd, brandOrder, brandMeta, busy, esc = _esc, icon, lang = "zh", panel = null }) {
  if (!hd || !hd.wiz_open) return "";
  const cssHtml = useCss(panel, "data-uh-ecowiz-css", WIZARD_CSS);
  const isZh = isZhLang(lang);
  const _ic = typeof icon === "function" ? icon : () => "";
  const step = Number(hd.wiz_step || 1);
  const curBrand = brandOrder.includes(hd.lb_brand) ? hd.lb_brand : brandOrder[0];
  const meta = brandMeta[curBrand] || { zh: curBrand, en: curBrand, port: 80, zeroKey: false };
  const bLabel = isZh ? meta.zh : meta.en;
  const lbBusy = !!(busy && busy.has("lan_brands"));
  const hostVal = String(hd.lb_host || "").trim();
  const portVal = hd.lb_port ?? meta.port ?? 80;
  const probeRes = hd.lan_probe || null;

  let bodyHtml = "";
  if (step === 1) {
    bodyHtml = `<p class="muted" style="margin:0;font-size:12.5px">${esc(isZh ? "选择要接入的局域网直连品牌，支持自动扫描发现与免云端握手测试：" : "Choose a local LAN brand for guided discovery, probe verification, and instant onboarding:")}</p>
    <div class="eco-wiz-brands">
      ${brandOrder.map((b) => {
        const m = brandMeta[b] || { zh: b, en: b };
        const on = b === curBrand;
        return `<button type="button" class="eco-wiz-bcard ${on ? "on" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_pick" data-brand="${esc(b)}">
          <span>${esc(isZh ? m.zh : m.en)}</span>
          <small class="num">:${esc(m.port || "")}</small>
        </button>`;
      }).join("")}
    </div>`;
  } else if (step === 2) {
    bodyHtml = `<div class="acts">
      <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="lan_scan" ${lbBusy ? "disabled" : ""}>${_ic("magnify", 14)}${esc(isZh ? "扫描局域网设备" : "Scan LAN")}</button>
      <span class="pill pri">${esc(bLabel)}</span>
    </div>
    <div class="form-grid">
      ${fieldHtml(esc(isZh ? "设备 IP / 主机" : "Device IP / Host"), `<input data-bind="lazy.ecosystems.lb_host" value="${esc(hostVal)}" placeholder="10.0.0.20" ${NO_AUTO} inputmode="decimal">`, "span2")}
      ${fieldHtml(esc(isZh ? "端口" : "Port"), `<input type="number" data-bind="lazy.ecosystems.lb_port" value="${esc(portVal)}" min="1" max="65535">`)}
      ${fieldHtml(esc(isZh ? "显示名称（可选）" : "Display Name"), `<input data-bind="lazy.ecosystems.lb_name" value="${esc(hd.lb_name || "")}">`)}
      ${fieldHtml(esc(isZh ? "设备 ID（可选）" : "Device ID"), `<input data-bind="lazy.ecosystems.lb_dev_id" value="${esc(hd.lb_dev_id || "")}" ${NO_AUTO}>`)}
      ${fieldHtml(esc(isZh ? "本地密钥 / Token（按需）" : "Local Key / Token"), `<input type="password" data-bind="lazy.ecosystems.lb_key" value="${esc(hd.lb_key || "")}" autocomplete="new-password">`)}
    </div>
    ${probeRes ? `<div class="banner ${probeRes.ok ? "ok" : "err"}">${_ic(probeRes.ok ? "check" : "alert-circle-outline", 16)}<span>${esc(probeRes.ok ? (isZh ? "局域网握手探测成功，可直接下一步保存！" : "LAN probe succeeded! Proceed to save.") : (isZh ? "未探测到响应，请确认 IP、端口或本地密钥。" : "Probe failed; check IP, port, or key."))}</span></div>` : ""}`;
  } else {
    bodyHtml = `<div class="sub-card"><div class="sub-card-body">
      <div class="kv">
        <span>${esc(isZh ? "品牌协议" : "Brand")}</span><span><b>${esc(bLabel)}</b></span>
        <span>${esc(isZh ? "目标地址" : "Endpoint")}</span><span><code>${esc(hostVal || "–")}:${esc(portVal)}</code></span>
        ${hd.lb_name ? `<span>${esc(isZh ? "名称" : "Name")}</span><span>${esc(hd.lb_name)}</span>` : ""}
      </div>
    </div></div>
    <p class="muted" style="margin:0;font-size:12.5px">${esc(isZh ? "点击下方「保存并立即接入」，UniHome 将在本地建立持久直连并自动生成实体。" : "Click Save & Connect below to establish a local session and register entities immediately.")}</p>`;
  }

  return `${cssHtml}
  <div class="eco-wiz-scrim" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_close"></div>
  <aside class="eco-wiz-drawer" role="dialog" aria-modal="true" aria-label="${esc(isZh ? "品牌局域网接入向导" : "LAN Brand Setup Wizard")}">
    <div class="eco-wiz-hd">
      ${_ic("lan-connect", 20)}
      <h3>${esc(isZh ? "局域网直连接入向导" : "LAN Direct Setup Wizard")}</h3>
      <button type="button" class="ib" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_close" aria-label="${esc(isZh ? "关闭" : "Close")}">${_ic("close", 18)}</button>
    </div>
    <div class="eco-wiz-steps">
      <div class="eco-wiz-step ${step === 1 ? "on" : ""}">1. ${esc(isZh ? "选择品牌" : "Pick Brand")}</div>
      <div class="eco-wiz-step ${step === 2 ? "on" : ""}">2. ${esc(isZh ? "探测验证" : "Probe")}</div>
      <div class="eco-wiz-step ${step === 3 ? "on" : ""}">3. ${esc(isZh ? "保存生效" : "Activate")}</div>
    </div>
    <div class="eco-wiz-body">${bodyHtml}</div>
    <div class="eco-wiz-ft">
      ${step > 1
        ? `<button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_step" data-step="${step - 1}">${esc(isZh ? "上一步" : "Back")}</button>`
        : `<button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_close">${esc(isZh ? "取消" : "Cancel")}</button>`}
      <div class="acts">
        ${step === 2 ? `<button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="lan_probe" ${lbBusy || !hostVal ? "disabled" : ""}>${_ic("magnify", 14)}${esc(isZh ? "探测连通性" : "Test Probe")}</button>` : ""}
        ${step < 3
          ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_step" data-step="${step + 1}" ${step === 2 && !hostVal ? "disabled" : ""}>${esc(isZh ? "下一步" : "Next")}</button>`
          : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="lan_wiz_finish" ${lbBusy || !hostVal ? "disabled" : ""}>${_ic("check", 14)}${esc(isZh ? "保存并立即接入" : "Save & Connect")}</button>`}
      </div>
    </div>
  </aside>`;
}
