// Interactive 4-Tier SVG Link Topology Graph:
// Home Assistant / Rust unihome_core -> Transports -> Gateways / BLE Proxies -> Room & Endpoint Clusters.
import { esc as _esc, fmtMs, isZhLang, useCss } from "./view-utils.js";

export const TOPO_CSS = `
.topo-card{margin-top:14px;overflow:hidden}
.topo-sub{margin:0 0 10px;font-size:12.5px}
.topo-wrap{position:relative;border:1px solid var(--uh-div);border-radius:14px;background:color-mix(in oklab,var(--uh-s1) 92%,var(--uh-s2));padding:10px;overflow-x:auto}
.topo-svg{display:block;width:100%;min-width:680px;height:auto;font-family:inherit;font-variant-numeric:tabular-nums}
.topo-tier-lbl{font-size:10.5px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;fill:var(--uh-sec)}
.topo-edge{fill:none;stroke-width:1.75;stroke-linecap:round;opacity:.72;transition:opacity .18s,stroke-width .18s}
.topo-edge.ok{stroke:var(--uh-ok,#16a34a)}
.topo-edge.warn{stroke:var(--uh-warn,#d97706)}
.topo-edge.err{stroke:var(--uh-err,#dc2626);stroke-dasharray:4 4}
.topo-edge.muted{stroke:color-mix(in oklab,var(--uh-sec) 42%,transparent)}
.topo-node{cursor:pointer}
.topo-node rect{rx:10;ry:10;fill:var(--uh-s1,#fff);stroke:color-mix(in oklab,var(--uh-div) 95%,transparent);stroke-width:1.2;transition:stroke .15s,fill .15s}
.topo-node:hover rect{stroke:var(--uh-pri);fill:color-mix(in oklab,var(--uh-pri) 7%,var(--uh-s1))}
.topo-node.core rect{fill:color-mix(in oklab,var(--uh-pri) 12%,var(--uh-s1));stroke:color-mix(in oklab,var(--uh-pri) 45%,transparent);stroke-width:1.6}
.topo-node.ok rect{stroke:color-mix(in oklab,var(--uh-ok,#16a34a) 45%,var(--uh-div))}
.topo-node.warn rect{stroke:color-mix(in oklab,var(--uh-warn,#d97706) 52%,var(--uh-div))}
.topo-node.err rect{stroke:color-mix(in oklab,var(--uh-err,#dc2626) 52%,var(--uh-div))}
.topo-title{font-size:11.8px;font-weight:650;fill:var(--uh-pt)}
.topo-meta{font-size:10.4px;fill:var(--uh-sec)}
.topo-badge{font-size:10px;font-weight:700}
.topo-badge.ok{fill:var(--uh-ok,#16a34a)}
.topo-badge.warn{fill:var(--uh-warn,#d97706)}
.topo-badge.err{fill:var(--uh-err,#dc2626)}
.topo-legend{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:10px;font-size:11.5px;color:var(--uh-sec)}
.topo-dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-inline-end:5px;vertical-align:middle}
.topo-dot.ok{background:var(--uh-ok,#16a34a)}
.topo-dot.warn{background:var(--uh-warn,#d97706)}
.topo-dot.err{background:var(--uh-err,#dc2626)}
.topo-dev-mini{margin:8px 0 4px;padding:10px 12px;border-radius:12px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s0) 64%,var(--uh-s1))}
.topo-dev-svg{display:block;width:100%;height:auto;max-height:76px}
@media (forced-colors:active){
  .topo-wrap,.topo-dev-mini{border-color:CanvasText}
  .topo-node rect{stroke:CanvasText}
}
`;

function _latTone(ms, connected = true) {
  if (!connected) return "err";
  if (ms == null || ms === "" || !Number.isFinite(Number(ms))) return "muted";
  const v = Number(ms);
  return v <= 25 ? "ok" : (v <= 100 ? "warn" : "err");
}

function _trunc(str, maxLen = 18) {
  const s = String(str || "").trim();
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

function _bezier(x1, y1, x2, y2) {
  const mx = ((x1 + x2) / 2).toFixed(1);
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${mx} ${y1.toFixed(1)}, ${mx} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

export function renderDeviceMiniTopology({ dev, parent, childrenCount = 0, pathLabel = "", esc = _esc, lang = "zh" }) {
  const isZh = isZhLang(lang);
  const tone = !dev?.online ? "err" : _latTone(dev?.p50_ms, true);
  const coreLbl = "Home Assistant";
  const pathTxt = _trunc(pathLabel || dev?.path || (isZh ? "未选路" : "No path"), 18);
  const rttTxt = dev?.p50_ms != null ? `${fmtMs(dev.p50_ms)} ms` : (dev?.online ? "live" : "offline");
  const gwLbl = parent
    ? _trunc(parent.name || parent.model || parent.did, 16)
    : (childrenCount > 0 ? (isZh ? `下挂 ${childrenCount} 子设备` : `${childrenCount} children`) : (isZh ? "直连节点" : "Direct Hop"));
  const devLbl = _trunc(dev?.name || dev?.did || "Device", 17);

  return `<div class="topo-dev-mini">
    <svg class="topo-dev-svg" viewBox="0 0 520 64" role="img" aria-label="${esc(isZh ? "四跳链路拓扑" : "4-Hop Link Topology")}">
      <path class="topo-edge ${tone}" d="${_bezier(112, 32, 142, 32)}"/>
      <path class="topo-edge ${tone}" d="${_bezier(256, 32, 286, 32)}"/>
      <path class="topo-edge ${tone}" d="${_bezier(394, 32, 418, 32)}"/>
      <g class="topo-node core"><rect x="4" y="10" width="108" height="44"/><text x="14" y="29" class="topo-title">${esc(coreLbl)}</text><text x="14" y="44" class="topo-meta">Rust ABI3</text></g>
      <g class="topo-node ${tone}"><rect x="142" y="10" width="114" height="44"/><text x="152" y="29" class="topo-title">${esc(pathTxt)}</text><text x="152" y="44" class="topo-badge ${tone}">${esc(rttTxt)}</text></g>
      <g class="topo-node ${tone}"><rect x="286" y="10" width="108" height="44"/><text x="296" y="29" class="topo-title">${esc(gwLbl)}</text><text x="296" y="44" class="topo-meta">${esc(dev?.protocol || "lan")}</text></g>
      <g class="topo-node ${dev?.online ? "ok" : "err"}"><rect x="418" y="10" width="98" height="44"/><text x="428" y="29" class="topo-title">${esc(devLbl)}</text><text x="428" y="44" class="topo-meta">${esc(dev?.online ? (isZh ? "在线" : "Online") : (isZh ? "离线" : "Offline"))}</text></g>
    </svg>
  </div>`;
}

export function renderTopologyCard({ status, devices, pathLabel, esc = _esc, icon, lang = "zh", panel = null }) {
  const cssHtml = useCss(panel, "data-uh-topo-css", TOPO_CSS);
  const isZh = isZhLang(lang);
  const devs = Array.isArray(devices) ? devices : [];
  const rawTrs = Array.isArray(status?.transports) ? status.transports : [];
  const hubs = status?.hubs || {};

  const devByPath = new Map();
  for (const d of devs) {
    const p = d?.path || "-";
    devByPath.set(p, (devByPath.get(p) || 0) + 1);
  }
  const trNodes = rawTrs
    .filter((tr) => tr && (tr.connected || (devByPath.get(tr.name) || 0) > 0 || tr.devices > 0))
    .slice(0, 7)
    .map((tr) => {
      const cnt = devByPath.get(tr.name) ?? tr.devices ?? 0;
      const lbl = typeof pathLabel === "function" ? pathLabel(tr.name) : (tr.label || tr.name);
      const conn = !!tr.connected || tr.state === "connected";
      return {
        id: tr.name,
        label: _trunc(lbl, 18),
        rtt: tr.rtt_ms,
        count: cnt,
        connected: conn,
        tone: _latTone(tr.rtt_ms, conn),
      };
    });
  if (!trNodes.length) {
    trNodes.push({
      id: "local",
      label: isZh ? "本地直连总线" : "Local Bus",
      rtt: null,
      count: devs.length,
      connected: devs.length > 0,
      tone: devs.length > 0 ? "ok" : "muted",
    });
  }

  const _asList = (v) => (Array.isArray(v) ? v : (v && typeof v === 'object' ? [v] : []));
  const gwNodes = [];
  if (hubs.xiaomihub?.found) {
    gwNodes.push({
      id: "xhub",
      label: _trunc(hubs.xiaomihub.name || "XiaomiHub Native", 18),
      sub: hubs.xiaomihub.host ? `${hubs.xiaomihub.host}` : "LINK-01 / MQTT",
      tone: hubs.xiaomihub.state === "connected" ? "ok" : "warn",
      trIdx: Math.max(0, trNodes.findIndex((t) => t.id.includes("xiaomihub"))),
    });
  }
  for (const c of _asList(hubs.central).slice(0, 2)) {
    gwNodes.push({
      id: `central:${c.host || ""}`,
      label: _trunc(c.name || (isZh ? "米家中枢网关" : "Central Hub"), 18),
      sub: `${c.host || "LAN"}${c.rtt_ms != null ? ` · ${fmtMs(c.rtt_ms)}ms` : ""}`,
      tone: _latTone(c.rtt_ms, c.state === "connected"),
      trIdx: Math.max(0, trNodes.findIndex((t) => t.id.includes("central"))),
    });
  }
  for (const g of _asList(hubs.gateways).slice(0, 3)) {
    gwNodes.push({
      id: `gw:${g.host || ""}`,
      label: _trunc(g.name || g.model || g.host || "Rooted GW", 18),
      sub: `${g.devices ?? 0} ${isZh ? "子设备" : "children"}`,
      tone: g.state === "connected" ? "ok" : "warn",
      trIdx: Math.max(0, trNodes.findIndex((t) => t.id.includes("gateway_root"))),
    });
  }
  const espRaw = _asList(status?.esphome_ble_proxies);
  const espFallback = espRaw.length
    ? espRaw
    : _asList(panel?._s?.ecosystems?.esphome?.nodes).filter(
        (n) => n && (n.ble_proxy_capable || n.supports_mesh_service || Number(n.bluetooth_proxy_feature_flags || 0) > 0)
      );
  const espTrIdx = Math.max(
    0,
    (() => {
      const mi = trNodes.findIndex((t) => t.id.includes("esphome") || t.id.includes("mesh"));
      return mi >= 0 ? mi : trNodes.findIndex((t) => t.id.includes("ble"));
    })()
  );
  for (const ep of espFallback.slice(0, 6)) {
    const baseName = String(ep.name || ep.friendly_name || ep.node_id || ep.host || "ESP32 Proxy").trim();
    const rmSuffix = ep.room && !baseName.includes(ep.room) ? ` ${ep.room}` : "";
    const roleCode = ep.role || ep.mesh_role || "";
    const roleTag = roleCode === "primary"
      ? (isZh ? "主" : "Pri")
      : (roleCode === "secondary" || roleCode === "follower" ? (isZh ? "备" : "Sec") : "");
    const hostTxt = ep.host || "ESP32";
    const tailTxt = ep.rtt_ms != null
      ? ` · ${fmtMs(ep.rtt_ms)}ms`
      : (ep.supports_adv_tx || ep.supports_mesh_service ? " · Mesh 0x2A" : "");
    gwNodes.push({
      id: `esp:${ep.node_id || ep.proxy_id || ep.host}`,
      label: _trunc(`${baseName}${rmSuffix}`, 18),
      sub: `${roleTag ? `${roleTag} · ` : ""}${hostTxt}${tailTxt}`,
      tone: !ep.connected ? "err" : (ep.rtt_ms != null ? _latTone(ep.rtt_ms, true) : "ok"),
      trIdx: espTrIdx,
      nav: "ecosystems",
    });
  }
  const rbleTrIdx = Math.max(
    0,
    (() => {
      const bi = trNodes.findIndex((t) => t.id === "ble");
      return bi >= 0 ? bi : trNodes.findIndex((t) => t.id.includes("ble") || t.id.includes("mesh"));
    })()
  );
  for (const p of _asList(status?.router_ble_proxies).slice(0, 4)) {
    gwNodes.push({
      id: `rble:${p.proxy_id || p.host}`,
      label: _trunc(p.name || p.host || "BLE SSH Proxy", 18),
      sub: p.last_rssi != null ? `RSSI ${p.last_rssi} dBm` : "BLE Tap",
      tone: p.connected ? "ok" : "muted",
      trIdx: rbleTrIdx,
    });
  }
  if (!gwNodes.length) {
    const gwDevs = devs.filter((d) => /gateway|router|hub/i.test(`${d.model || ""} ${d.type || ""}`)).slice(0, 4);
    for (const gd of gwDevs) {
      gwNodes.push({
        id: gd.did,
        did: gd.did,
        label: _trunc(gd.name || gd.model || gd.did, 18),
        sub: gd.ip || gd.protocol || "LAN",
        tone: gd.online ? "ok" : "err",
        trIdx: Math.max(0, trNodes.findIndex((t) => t.id === gd.path)),
      });
    }
  }
  if (!gwNodes.length) {
    gwNodes.push({
      id: "direct_lan",
      label: isZh ? "局域网直连交换" : "Direct LAN Switch",
      sub: `${devs.filter((d) => d.online).length} / ${devs.length}`,
      tone: "ok",
      trIdx: 0,
    });
  }

  const roomMap = new Map();
  for (const d of devs) {
    const rm = String(d?.room || "").trim() || (isZh ? "未分配房间" : "Unassigned");
    const rec = roomMap.get(rm) || { room: rm, rawRoom: String(d?.room || "").trim(), total: 0, online: 0 };
    rec.total += 1;
    if (d?.online) rec.online += 1;
    roomMap.set(rm, rec);
  }
  const rmNodes = [...roomMap.values()]
    .sort((a, b) => b.total - a.total)
    .slice(0, 7)
    .map((r, idx) => ({
      ...r,
      tone: r.online === r.total ? "ok" : (r.online > 0 ? "warn" : "err"),
      gwIdx: idx % gwNodes.length,
    }));

  const rowsMax = Math.max(1, trNodes.length, gwNodes.length, rmNodes.length);
  const rowH = 54;
  const padTop = 38;
  const svgH = Math.max(210, padTop + rowsMax * rowH + 16);
  const yCenter = (idx, len) => {
    const span = len * rowH;
    const offset = padTop + (svgH - padTop - 16 - span) / 2;
    return offset + idx * rowH + 22;
  };
  const coreY = yCenter(0, 1);

  const edges = [];
  trNodes.forEach((tr, i) => {
    edges.push(`<path class="topo-edge ${tr.tone}" d="${_bezier(154, coreY, 206, yCenter(i, trNodes.length))}"/>`);
  });
  gwNodes.forEach((gw, i) => {
    const ti = Math.min(trNodes.length - 1, Math.max(0, gw.trIdx || 0));
    edges.push(`<path class="topo-edge ${gw.tone}" d="${_bezier(368, yCenter(ti, trNodes.length), 420, yCenter(i, gwNodes.length))}"/>`);
  });
  rmNodes.forEach((rm, i) => {
    const gi = Math.min(gwNodes.length - 1, Math.max(0, rm.gwIdx || 0));
    edges.push(`<path class="topo-edge ${rm.tone}" d="${_bezier(582, yCenter(gi, gwNodes.length), 634, yCenter(i, rmNodes.length))}"/>`);
  });

  const onlineTotal = devs.filter((d) => d?.online).length;
  const _ic = typeof icon === "function" ? icon : () => "";

  return `${cssHtml}<article class="card topo-card">
  <h2>${_ic("hub", 20)}<span>${esc(isZh ? "四层实时链路拓扑图" : "4-Tier Live Link Topology")}</span>
    <span class="pill ok num">${onlineTotal} / ${devs.length} ${esc(isZh ? "在线" : "online")}</span>
    <span class="sp"></span>
    <button type="button" class="btn sm" data-a="nav" data-p="hubs">${_ic("server-network", 14)}${esc(isZh ? "管理网关与中枢" : "Manage Hubs")}</button>
  </h2>
  <p class="muted topo-sub">${esc(isZh ? "点击右侧房间簇可直接跳转到对应房间设备视图；连线颜色实时反映链路 p50 延迟与连通健康度。" : "Click any room cluster on the right to jump straight to its devices; edge colors track live p50 RTT and link health.")}</p>
  <div class="topo-wrap">
    <svg class="topo-svg" viewBox="0 0 800 ${svgH}" role="img" aria-label="${esc(isZh ? "UniHome 四层实时链路拓扑" : "UniHome 4-Tier Link Topology")}">
      <text x="16" y="20" class="topo-tier-lbl">${esc(isZh ? "1 · 原生内核" : "1 · Native Core")}</text>
      <text x="208" y="20" class="topo-tier-lbl">${esc(isZh ? "2 · 传输总线" : "2 · Transports")}</text>
      <text x="422" y="20" class="topo-tier-lbl">${esc(isZh ? "3 · 网关 / 代理" : "3 · Hubs & Proxies")}</text>
      <text x="636" y="20" class="topo-tier-lbl">${esc(isZh ? "4 · 房间终端簇" : "4 · Room Clusters")}</text>
      ${edges.join("")}
      <g class="topo-node core" data-a="nav" data-p="devices">
        <rect x="14" y="${(coreY - 24).toFixed(1)}" width="140" height="48"/>
        <text x="26" y="${(coreY - 4).toFixed(1)}" class="topo-title">UniHome Core</text>
        <text x="26" y="${(coreY + 13).toFixed(1)}" class="topo-meta">Rust ABI3 · ${devs.length} ${esc(isZh ? "设备" : "devs")}</text>
      </g>
      ${trNodes.map((tr, i) => {
        const cy = yCenter(i, trNodes.length);
        const rttStr = tr.rtt != null ? `${fmtMs(tr.rtt)} ms` : (tr.connected ? "live" : "down");
        return `<g class="topo-node ${tr.tone}" data-a="nav" data-p="hubs">
          <rect x="206" y="${(cy - 21).toFixed(1)}" width="162" height="42"/>
          <text x="218" y="${(cy - 3).toFixed(1)}" class="topo-title">${esc(tr.label)}</text>
          <text x="218" y="${(cy + 13).toFixed(1)}" class="topo-meta">${tr.count} ${esc(isZh ? "设备" : "devs")} · <tspan class="topo-badge ${tr.tone}">${esc(rttStr)}</tspan></text>
        </g>`;
      }).join("")}
      ${gwNodes.map((gw, i) => {
        const cy = yCenter(i, gwNodes.length);
        const actAttrs = gw.did ? `data-a="dev_open" data-did="${esc(gw.did)}"` : `data-a="nav" data-p="${esc(gw.nav || "hubs")}"`;
        return `<g class="topo-node ${gw.tone}" ${actAttrs}>
          <rect x="420" y="${(cy - 21).toFixed(1)}" width="162" height="42"/>
          <text x="432" y="${(cy - 3).toFixed(1)}" class="topo-title">${esc(gw.label)}</text>
          <text x="432" y="${(cy + 13).toFixed(1)}" class="topo-meta">${esc(_trunc(gw.sub, 25))}</text>
        </g>`;
      }).join("")}
      ${rmNodes.map((rm, i) => {
        const cy = yCenter(i, rmNodes.length);
        return `<g class="topo-node ${rm.tone}" data-a="topo_room" data-room="${esc(rm.rawRoom || "-")}">
          <rect x="634" y="${(cy - 21).toFixed(1)}" width="152" height="42"/>
          <text x="646" y="${(cy - 3).toFixed(1)}" class="topo-title">${esc(_trunc(rm.room, 15))}</text>
          <text x="646" y="${(cy + 13).toFixed(1)}" class="topo-meta"><tspan class="topo-badge ${rm.tone}">${rm.online}/${rm.total}</tspan> ${esc(isZh ? "在线" : "online")}</text>
        </g>`;
      }).join("")}
    </svg>
  </div>
  <div class="topo-legend">
    <span><i class="topo-dot ok"></i>${esc(isZh ? "极速本地 (≤ 25 ms)" : "Fast Local (≤ 25 ms)")}</span>
    <span><i class="topo-dot warn"></i>${esc(isZh ? "中速 / 跨网段 (26–100 ms)" : "Medium / Cloud (26–100 ms)")}</span>
    <span><i class="topo-dot err"></i>${esc(isZh ? "高延迟或待重连" : "High RTT / Reconnecting")}</span>
  </div>
</article>`;
}

export async function handleAction({ fn, ds, panel }) {
  if (fn === "jump_room" && panel && panel._s) {
    panel._s.room = ds?.room || "";
    panel._go?.("devices");
  }
}
