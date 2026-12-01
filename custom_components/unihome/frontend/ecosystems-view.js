// Lazy-loaded view for ESPHome on-demand management + multi-ecosystem appliances/cameras.

const L = {
  zh: {
    esp_title: "ESPHome 按需管理",
    esp_hint: "平时零常驻连接；点击连接后实时拉取功耗/电压/内存，空闲自动断开以维持低内存。",
    yaml_dir: "YAML 配置目录",
    yaml_ph: "例如配置文件夹下 esphome/config",
    idle_ttl: "空闲断开(秒)",
    save: "保存",
    refresh: "刷新",
    connect: "按需连接",
    disconnect: "断开",
    connected: "已连接",
    idle: "按需休眠",
    turn_on: "打开电源",
    turn_off: "关闭电源",
    no_esp: "未发现 ESPHome 节点，可在下方填写 YAML 目录或先在 HA 中接入 ESPHome。",
    appliances_title: "大家电生态（博世 / 三星 / 海尔）",
    no_appliances: "暂无已接入大家电（支持 Home Connect / SmartThings / Haier）。",
    cameras_title: "安防摄像（绿米 G2H / HomeKit / ONVIF）",
    no_cameras: "暂无已接入摄像头（支持 Aqara / HomeKit / ONVIF）。",
    entities: "项实体",
    metrics: {
      power: "功率", voltage: "电压", current: "电流",
      energy_today: "今日用电", energy_total: "累计用电",
      free_mem: "可用内存", mem_frag: "内存碎片", rssi: "信号", uptime: "运行", protection: "保护",
    },
  },
  en: {
    esp_title: "ESPHome On-Demand Manager",
    esp_hint: "Zero idle sockets: connect only when inspecting or toggling; auto-disconnects after idle TTL.",
    yaml_dir: "YAML directory",
    yaml_ph: "Path to esphome YAML configs",
    idle_ttl: "Idle TTL (s)",
    save: "Save",
    refresh: "Refresh",
    connect: "Connect",
    disconnect: "Disconnect",
    connected: "Connected",
    idle: "Idle",
    turn_on: "Turn on",
    turn_off: "Turn off",
    no_esp: "No ESPHome nodes found. Configure a YAML folder or add ESPHome entries in Home Assistant.",
    appliances_title: "Appliances (Bosch / Samsung / Haier)",
    no_appliances: "No appliances found yet (supports Home Connect / SmartThings / Haier).",
    cameras_title: "Cameras (Aqara G2H / HomeKit / ONVIF)",
    no_cameras: "No cameras found yet (supports Aqara / HomeKit / ONVIF).",
    entities: "entities",
    metrics: {
      power: "Power", voltage: "Voltage", current: "Current",
      energy_today: "Today", energy_total: "Total",
      free_mem: "Free RAM", mem_frag: "Frag", rssi: "RSSI", uptime: "Uptime", protection: "Protection",
    },
  },
};

function loc(lang) {
  if (lang && lang.startsWith("zh")) return L.zh;
  return L.en;
}

function fmtUptime(sec) {
  const s = Number(sec);
  if (!Number.isFinite(s)) return String(sec);
  if (s >= 86400) return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
  if (s >= 3600) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.round(s)}s`;
}

function renderHaCards(items, emptyMsg, iconName, { esc, icon }) {
  if (!items.length) return `<p class="muted" style="margin:6px 0">${esc(emptyMsg)}</p>`;
  return `<div class="grid gd">${items.map((d) => {
    const ents = (d.entities || []).slice(0, 6).map((e) =>
      `<div class="kv"><span>${esc(e.name)}</span><span class="num">${esc(e.state)}${e.unit ? ` ${esc(e.unit)}` : ""}</span></div>`
    ).join("");
    return `<article class="card">
      <h2>${icon(iconName, 20)}<span>${esc(d.name)}</span><span class="sp"></span><span class="pill">${esc(d.brand || d.domain)}</span></h2>
      <div class="muted" style="font-size:12px;margin-bottom:8px">${esc(d.manufacturer || "")}${d.model ? ` · <code>${esc(d.model)}</code>` : ""}${d.entity_count ? ` · ${d.entity_count}` : ""}</div>
      ${ents}
    </article>`;
  }).join("")}</div>`;
}

export function renderEcosystems({ data, busy, esc, icon, lang, espDraft }) {
  const s = loc(lang);
  if (!data) {
    return `<div class="empty">${icon("refresh", 40, "spin")}<p>Loading…</p></div>`;
  }
  const esp = data.esphome || { yaml_dir: "", idle_ttl_s: 120, nodes: [] };
  const nodes = esp.nodes || [];
  const yamlDir = espDraft && espDraft.yaml_dir !== undefined ? espDraft.yaml_dir : (esp.yaml_dir || "");
  const idleTtl = espDraft && espDraft.idle_ttl_s !== undefined ? espDraft.idle_ttl_s : (esp.idle_ttl_s || 120);

  const nodeCards = nodes.length ? `<div class="grid gd">${nodes.map((n) => {
    const isBusy = busy && busy.has(`esp:${n.node_id}`);
    const ms = Object.entries(n.metrics || {}).map(([k, m]) => {
      const label = s.metrics[k] || m.name || k;
      const val = k === "uptime" ? fmtUptime(m.value) : `${m.value}${m.unit ? ` ${m.unit}` : ""}`;
      return `<div class="kv"><span>${esc(label)}</span><span class="num">${esc(val)}</span></div>`;
    }).join("");
    const sws = (n.switches || []).map((sw) =>
      `<button class="btn sm ${sw.state ? "pri" : ""}" data-a="esp_switch" data-node="${esc(n.node_id)}" data-ent="${esc(sw.name)}" data-next="${sw.state ? "0" : "1"}" ${isBusy ? "disabled" : ""}>${icon("power-socket-eu", 15)}${sw.state ? s.turn_off : s.turn_on}</button>`
    ).join("");
    const haFallback = !ms && (n.ha_entities || []).length
      ? n.ha_entities.slice(0, 6).map((e) => `<div class="kv"><span>${esc(e.name)}</span><span class="num">${esc(e.state)}${e.unit ? ` ${esc(e.unit)}` : ""}</span></div>`).join("")
      : "";
    return `<article class="card">
      <h2>${icon("power-socket-eu", 20)}<span>${esc(n.friendly_name || n.name)}</span><span class="sp"></span>
      <span class="pill ${n.connected ? "ok" : ""}">${n.connected ? s.connected : s.idle}</span></h2>
      <div class="muted" style="font-size:12px;margin-bottom:8px"><code>${esc(n.host)}:${n.port}</code>${n.project ? ` · ${esc(n.project)}` : ""}</div>
      ${n.last_error ? `<div class="banner err" style="margin:6px 0">${icon("alert-circle-outline", 16)}<div>${esc(n.last_error)}</div></div>` : ""}
      ${ms || haFallback}
      <div class="row" style="padding:8px 0 0;border:0;gap:8px;flex-wrap:wrap">
        ${n.connected
          ? `<button class="btn sm" data-a="esp_disconnect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${s.disconnect}</button>`
          : `<button class="btn sm pri" data-a="esp_connect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("lan-connect", 14)}${s.connect}</button>`}
        ${sws}
      </div>
    </article>`;
  }).join("")}</div>` : `<p class="muted">${esc(s.no_esp)}</p>`;

  const counts = data.counts || {};
  return `
<div class="card" style="margin-bottom:16px">
  <h2>${icon("power-socket-eu", 20)}${esc(s.esp_title)} <span class="pill">${counts.esphome_connected || 0} / ${counts.esphome || 0}</span><span class="sp"></span>
    <button class="btn sm" data-a="esp_refresh">${icon("refresh", 15)}${esc(s.refresh)}</button>
  </h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.esp_hint)}</p>
  <div class="toolbar" style="margin-bottom:12px">
    <input data-bind="esp.yaml_dir" value="${esc(yamlDir)}" placeholder="${esc(s.yaml_ph)}" style="flex:1;min-width:220px" spellcheck="false" autocomplete="off">
    <input type="number" data-bind="esp.idle_ttl_s" value="${esc(idleTtl)}" min="10" max="3600" style="width:110px" title="${esc(s.idle_ttl)}">
    <button class="btn sm pri" data-a="esp_save">${esc(s.save)}</button>
  </div>
  ${nodeCards}
</div>
<div class="card" style="margin-bottom:16px">
  <h2>${icon("home-automation", 20)}${esc(s.appliances_title)} <span class="pill">${(data.appliances || []).length}</span></h2>
  ${renderHaCards(data.appliances || [], s.no_appliances, "home-automation", { esc, icon })}
</div>
<div class="card">
  <h2>${icon("camera-outline", 20)}${esc(s.cameras_title)} <span class="pill">${(data.cameras || []).length}</span></h2>
  ${renderHaCards(data.cameras || [], s.no_cameras, "camera-outline", { esc, icon })}
</div>`;
}
