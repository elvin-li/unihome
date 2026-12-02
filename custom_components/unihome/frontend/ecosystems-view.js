// Lazy-loaded view for ESPHome on-demand management + multi-ecosystem appliances/cameras.

const L = {
  zh: {
    esp_title: "ESPHome 节点管理",
    esp_hint: "保持长连接实时同步 280+ 实体（完全替代独立 ESPHome），支持在线 OTA 刷机与核心升级。",
    esp_enabled: "启用内置 ESPHome 节点管理（关闭后零连接/零占用，适合低配 ARM 盒子或独立 ESPHome 用户）",
    esp_disabled_hint: "内置 ESPHome 已关闭：UniHome 不建立任何 ESPHome 连接、不扫描 YAML、不调用 ESPHome CLI，适合低内存 ARM 盒子（N1 / 树莓派等）或继续使用独立 ESPHome。",
    esp_arm_hint: "提示：轻量长连接控制（aioesphomeapi）在 ARM 盒子上可低占用运行；但本机 OTA 固件编译较耗内存，1GB 以下 ARM 盒子建议仅做控制或关闭此项。",
    disabled_badge: "已关闭",
    yaml_dir: "YAML 配置目录",
    yaml_ph: "例如配置文件夹下 esphome/config",
    idle_ttl: "休眠阈值(秒)",
    persistent: "保持持续连接（开启后替代独立 ESPHome）",
    ota_update: "OTA 升级",
    upgrade_core: "升级 ESPHome 核心",
    save: "保存",
    refresh: "刷新",
    connect: "连接",
    disconnect: "断开",
    connected: "已连接",
    idle: "未连接",
    turn_on: "打开电源",
    turn_off: "关闭电源",
    no_esp: "未发现 ESPHome 节点，可在下方填写 YAML 目录。",
    appliances_title: "大家电生态（博世 / 三星 / 海尔）",
    ble_title: "蓝牙生态（BTHome / Xiaomi BLE）",
    no_ble: "暂无外部蓝牙生态设备（支持 BTHome / Xiaomi BLE，UniHome 内部亦原生解码）。",
    haier_lan_title: "海尔本地直连 (uHome TCP 56800)",
    haier_host: "设备 IP",
    haier_port: "端口",
    haier_mac: "MAC（可选）",
    haier_key: "AES 密钥（留空明文）",
    haier_model: "型号",
    haier_probe: "本地探测",
    haier_save: "保存直连",
    haier_ok: "探测成功",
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
    esp_title: "ESPHome Manager",
    esp_hint: "Persistent ReconnectLogic sync (replaces standalone ESPHome) or idle sleep, plus OTA & core upgrades.",
    esp_enabled: "Enable built-in ESPHome manager (zero connections & zero overhead when off; ideal for low-RAM ARM boxes or standalone ESPHome)",
    esp_disabled_hint: "Built-in ESPHome is disabled: UniHome opens no ESPHome connections, skips YAML scans, and runs no ESPHome CLI. Recommended for low-RAM ARM boxes (RPi / N1) or standalone ESPHome.",
    esp_arm_hint: "Tip: persistent aioesphomeapi control is lightweight on ARM boxes, whereas local OTA firmware builds need 1-2 GB+ RAM; keep OTA for stronger hosts or toggle off.",
    disabled_badge: "Disabled",
    yaml_dir: "YAML directory",
    yaml_ph: "Path to esphome YAML configs",
    idle_ttl: "Idle TTL (s)",
    persistent: "Keep persistent connections (replaces standalone ESPHome)",
    ota_update: "OTA Update",
    upgrade_core: "Upgrade Core",
    save: "Save",
    refresh: "Refresh",
    connect: "Connect",
    disconnect: "Disconnect",
    connected: "Connected",
    idle: "Idle",
    turn_on: "Turn on",
    turn_off: "Turn off",
    no_esp: "No ESPHome nodes found. Configure a YAML folder below.",
    appliances_title: "Appliances (Bosch / Samsung / Haier)",
    ble_title: "Bluetooth Ecosystem (BTHome / Xiaomi BLE)",
    no_ble: "No external Bluetooth ecosystem devices (BTHome / Xiaomi BLE).",
    haier_lan_title: "Haier Local LAN (uHome TCP 56800)",
    haier_host: "Device IP",
    haier_port: "Port",
    haier_mac: "MAC (optional)",
    haier_key: "AES Key (blank=plain)",
    haier_model: "Model",
    haier_probe: "Probe LAN",
    haier_save: "Save LAN",
    haier_ok: "Reachable",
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

export function renderEcosystems({ data, busy, esc, icon, lang, espDraft, draft, haierProbe }) {
  const s = loc(lang);
  if (!data) {
    return `<div class="empty">${icon("refresh", 40, "spin")}<p>Loading…</p></div>`;
  }
  const esp = data.esphome || { enabled: true, yaml_dir: "", idle_ttl_s: 120, persistent: true, versions: {}, nodes: [] };
  const nodes = esp.nodes || [];
  const vers = esp.versions || {};
  const enabled = espDraft && espDraft.enabled !== undefined ? !!espDraft.enabled : (esp.enabled !== undefined ? !!esp.enabled : true);
  const yamlDir = espDraft && espDraft.yaml_dir !== undefined ? espDraft.yaml_dir : (esp.yaml_dir || "");
  const idleTtl = espDraft && espDraft.idle_ttl_s !== undefined ? espDraft.idle_ttl_s : (esp.idle_ttl_s || 120);
  const persistent = espDraft && espDraft.persistent !== undefined ? !!espDraft.persistent : (esp.persistent !== undefined ? !!esp.persistent : true);
  const coreBusy = busy && busy.has("esp_core");
  const hd = draft || {};
  const savedHaier = (data.haier_lan && data.haier_lan[0]) || {};
  const hHost = hd.h_host !== undefined ? hd.h_host : (savedHaier.host || "");
  const hPort = hd.h_port !== undefined ? hd.h_port : (savedHaier.port || 56800);
  const hMac = hd.h_mac !== undefined ? hd.h_mac : (savedHaier.mac || "");
  const hKey = hd.h_key !== undefined ? hd.h_key : "";
  const hModel = hd.h_model !== undefined ? hd.h_model : (savedHaier.model || "LHPA200-1.0HU1");
  const hBusy = busy && busy.has("haier_lan");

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
      ${n.esphome_version ? `<span class="pill">v${esc(n.esphome_version)}</span>` : ""}
      <span class="pill ${n.connected ? "ok" : ""}"><span class="dot" aria-hidden="true"></span>${n.connected ? s.connected : s.idle}</span></h2>
      <div class="muted" style="font-size:12px;margin-bottom:8px"><code>${esc(n.host)}:${n.port}</code>${n.project ? ` · ${esc(n.project)}` : ""}${n.ha_entity_count ? ` · ${n.ha_entity_count} ${esc(s.entities)}` : ""}</div>
      ${n.last_error ? `<div class="banner err" style="margin:6px 0">${icon("alert-circle-outline", 16)}<div>${esc(n.last_error)}</div></div>` : ""}
      ${ms || haFallback}
      <div class="card-foot">
        ${n.connected
          ? `<button type="button" class="btn sm" data-a="esp_disconnect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${s.disconnect}</button>`
          : `<button type="button" class="btn sm pri" data-a="esp_connect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("lan-connect", 14)}${s.connect}</button>`}
        ${sws}
        ${n.yaml_path ? `<button type="button" class="btn sm" data-a="esp_ota_update" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${esc(s.ota_update)}</button>` : ""}
      </div>
    </article>`;
  }).join("")}</div>` : `<p class="muted">${esc(s.no_esp)}</p>`;

  const counts = data.counts || {};
  return `
<article class="card mt" style="margin-top:0">
  <h2>${icon("power-socket-eu", 20)}${esc(s.esp_title)}
    ${enabled
      ? `<span class="pill pri num">${counts.esphome_connected || 0} / ${counts.esphome || 0}</span>`
      : `<span class="pill">${esc(s.disabled_badge)}</span>`}
    ${enabled && vers.cli_version ? `<span class="pill">CLI ${esc(vers.cli_version)}</span>` : ""}
    ${enabled && vers.api_version ? `<span class="pill">API ${esc(vers.api_version)}</span>` : ""}
    <span class="sp"></span>
    ${enabled ? `<button type="button" class="btn sm" data-a="esp_upgrade_core" ${coreBusy ? "disabled" : ""}>${coreBusy ? icon("refresh", 14, "spin") : ""}${esc(s.upgrade_core)}</button>` : ""}
    <button type="button" class="btn sm" data-a="esp_refresh">${icon("refresh", 15)}${esc(s.refresh)}</button>
  </h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.esp_hint)}</p>
  <div class="form-grid" style="margin-bottom:12px">
    <label class="field span2" style="flex-direction:row;align-items:center;gap:10px"><input type="checkbox" class="sw" role="switch" data-bind="esp.enabled" ${enabled ? "checked" : ""}><span>${esc(s.esp_enabled)}</span></label>
    ${enabled ? `
    <label class="field"><span>${esc(s.yaml_dir)}</span><input data-bind="esp.yaml_dir" value="${esc(yamlDir)}" placeholder="${esc(s.yaml_ph)}" spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="none"></label>
    <label class="field"><span>${esc(s.idle_ttl)}</span><input type="number" data-bind="esp.idle_ttl_s" value="${esc(idleTtl)}" min="10" max="3600" inputmode="numeric"></label>
    <label class="field span2" style="flex-direction:row;align-items:center;gap:10px"><input type="checkbox" class="sw" role="switch" data-bind="esp.persistent" ${persistent ? "checked" : ""}><span>${esc(s.persistent)}</span></label>` : ""}
  </div>
  ${enabled ? `<p class="muted" style="margin:0 0 12px;font-size:12px">${esc(s.esp_arm_hint)}</p>` : `<p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.esp_disabled_hint)}</p>`}
  <div class="card-foot" style="margin-bottom:${enabled ? "14px" : "0"}">
    <button type="button" class="btn sm pri" data-a="esp_save">${esc(s.save)}</button>
  </div>
  ${enabled ? nodeCards : ""}
</article>
<article class="card mt">
  <h2>${icon("home-automation", 20)}${esc(s.appliances_title)} <span class="pill pri num">${(data.appliances || []).length}</span></h2>
  ${renderHaCards(data.appliances || [], s.no_appliances, "home-automation", { esc, icon })}
  <fieldset class="fg-fs" style="margin:16px 0 0;padding-top:14px;border-top:1px solid var(--uh-div)">
    <legend style="display:flex;align-items:center;gap:8px;width:100%;font-size:14px;color:var(--primary-text-color)">${icon("lan-connect", 16)}<span>${esc(s.haier_lan_title)}</span><span class="sp"></span>
      ${savedHaier.host ? `<span class="pill ok"><span class="dot" aria-hidden="true"></span><code>${esc(savedHaier.host)}:${savedHaier.port}</code>${savedHaier.has_key ? " · 🔐" : ""}</span>` : ""}</legend>
    <div class="form-grid" style="margin-bottom:10px">
      <label class="field"><span>${esc(s.haier_host)}</span><input data-bind="lazy.ecosystems.h_host" value="${esc(hHost)}" placeholder="10.0.0.8" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" inputmode="decimal"></label>
      <label class="field"><span>${esc(s.haier_port)}</span><input type="number" data-bind="lazy.ecosystems.h_port" value="${esc(hPort)}" min="1" max="65535" inputmode="numeric"></label>
      <label class="field"><span>${esc(s.haier_model)}</span><input data-bind="lazy.ecosystems.h_model" value="${esc(hModel)}" placeholder="LHPA200-1.0HU1" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
      <label class="field"><span>${esc(s.haier_mac)}</span><input data-bind="lazy.ecosystems.h_mac" value="${esc(hMac)}" placeholder="001122334455" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
      <label class="field span2"><span>${esc(s.haier_key)}</span><input type="password" data-bind="lazy.ecosystems.h_key" value="${esc(hKey)}" autocomplete="new-password"></label>
    </div>
    ${haierProbe ? `<div class="banner ${haierProbe.reachable ? "ok" : "err"}" style="margin:0 0 10px">${icon(haierProbe.reachable ? "check" : "alert-circle-outline", 16)}<div>${haierProbe.reachable ? `${esc(s.haier_ok)}: <code>${esc(haierProbe.model)}</code>` : esc(haierProbe.error || "failed")}</div></div>` : ""}
    <div class="card-foot">
      <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="haier_probe" ${hBusy || !hHost ? "disabled" : ""}>${esc(s.haier_probe)}</button>
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="haier_save" ${hBusy || !hHost ? "disabled" : ""}>${esc(s.haier_save)}</button>
    </div>
  </fieldset>
</article>
<article class="card mt">
  <h2>${icon("camera-outline", 20)}${esc(s.cameras_title)} <span class="pill pri num">${(data.cameras || []).length}</span></h2>
  ${renderHaCards(data.cameras || [], s.no_cameras, "camera-outline", { esc, icon })}
</article>${(data.ble || []).length ? `
<article class="card mt">
  <h2>${icon("bluetooth", 20)}${esc(s.ble_title)} <span class="pill pri num">${data.ble.length}</span></h2>
  ${renderHaCards(data.ble, s.no_ble, "bluetooth", { esc, icon })}
</article>` : ""}`;
}

export async function handleAction({ fn, panel, WS }) {
  const s = panel._s;
  const eco = s.eco || {};
  const saved = (eco.haier_lan && eco.haier_lan[0]) || {};
  const d = (s.lazyDraft && s.lazyDraft.ecosystems) || {};
  const host = (d.h_host !== undefined ? d.h_host : (saved.host || "")).trim();
  const payload = {
    host,
    port: Number(d.h_port !== undefined ? d.h_port : (saved.port || 56800)),
    mac: (d.h_mac !== undefined ? d.h_mac : (saved.mac || "")).trim(),
    key: d.h_key !== undefined ? d.h_key : "",
    model: (d.h_model !== undefined ? d.h_model : (saved.model || "LHPA200-1.0HU1")).trim(),
  };
  if (!host) return;
  panel._busy.add("haier_lan");
  panel._render();
  try {
    if (fn === "haier_probe") {
      s.haierProbe = await panel._ws(WS.HAIER_PROBE, payload);
    } else if (fn === "haier_save") {
      const r = await panel._ws(WS.HAIER_SAVE, { ...payload, enabled: true, keep_key: !payload.key && !!saved.has_key });
      if (r && r.haier_lan && s.eco) s.eco.haier_lan = r.haier_lan;
      panel._toast(panel.t.saved);
    }
  } finally {
    panel._busy.delete("haier_lan");
  }
  return panel._render();
}
