// Lazy-loaded view for Zero-Overhead Multi-Protocol Hub + ESPHome + Appliances + Cameras.

const L = {
  zh: {
    zero_banner: "零常驻架构：所有外部协议复用 HA 内存注册表（零后台轮询 / 零额外常驻端口），关闭即零开销，仅点击「探测」时发起 2.5s 内单次校验。",
    tab_all: "全部生态",
    tab_protocols: "协议中心",
    tab_esphome: "ESPHome",
    tab_appliances: "大家电",
    tab_cameras: "安防摄像",
    proto_title: "多协议零开销接入中心",
    proto_hint: "统一纳管 Thread / Zigbee / Aqara / Matter / HomeKit / BLE / 局域网开放协议，按需配置、即时生效、不重启 MIoT 主栈。",
    enabled_on: "已启用",
    enabled_off: "已关闭",
    ha_detected: "已接入 HA",
    not_configured: "待配置 / 未发现",
    proto_disabled_msg: "已关闭：零扫描、零聚合、零资源占用。",
    config_btn: "配置与按需探测",
    probe: "即时探测",
    save: "保存",
    refresh: "刷新",
    connect: "连接",
    disconnect: "断开",
    connected: "已连接",
    idle: "未连接",
    turn_on: "打开电源",
    turn_off: "关闭电源",
    disabled_badge: "已关闭",
    entities: "项实体",
    devices: "台设备",
    more_devices: "展开其余设备",
    probe_ok: "连通正常",
    probe_fail: "未连通 / 未发现",
    hubs_discovered: "已发现网关",
    running: "运行中",
    esp_title: "ESPHome 节点管理",
    esp_hint: "保持长连接实时同步 280+ 实体（完全替代独立 ESPHome），支持在线 OTA 刷机与核心升级。",
    esp_enabled: "启用内置 ESPHome 节点管理（关闭后零连接/零占用，适合低配 ARM 盒子或独立 ESPHome 用户）",
    esp_disabled_hint: "内置 ESPHome 已关闭：UniHome 不建立任何 ESPHome 连接、不扫描 YAML、不调用 ESPHome CLI，适合低内存 ARM 盒子（N1 / 树莓派等）或继续使用独立 ESPHome。",
    esp_arm_hint: "提示：轻量长连接控制（aioesphomeapi）在 ARM 盒子上可低占用运行；但本机 OTA 固件编译较耗内存，1GB 以下 ARM 盒子建议仅做控制或关闭此项。",
    yaml_dir: "YAML 配置目录",
    yaml_ph: "例如配置文件夹下 esphome/config",
    idle_ttl: "休眠阈值(秒)",
    persistent: "保持持续连接（开启后替代独立 ESPHome）",
    ota_update: "OTA 升级",
    upgrade_core: "升级 ESPHome 核心",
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
    no_cameras: "暂无已接入摄像头（支持 Aqara / HomeKit / ONVIF / Generic / Frigate / Reolink）。",
    cam_open: "打开原生播放器",
    cam_streams: "视频流 / 镜头",
    cam_subdevices: "关联网关子设备",
    media_play: "播放",
    media_pause: "暂停",
    hk_guide_title: "HomeKit / Aqara G2H · G2H Pro + go2rtc 接入指南",
    hk_guide_steps: [
      "点击上方「打开原生播放器」直接唤起 HA 原生相机详情，页面空闲时零后台拉流。",
      "Aqara G2H / G2H Pro 无原生 RTSP/ONVIF 入口：请在 HA「设置 → 设备与服务」使用 HomeKit Device 配对，再在 go2rtc (>= 1.9.15) 中使用 hass:<entry_title> 作为源并输出 RTSP 给 Generic Camera（需开启 HA stream）。",
      "若仍需保留苹果家庭 HKSV 录像与通知，可先独立验证 go2rtc HomeKit 透明代理（transparent proxy），再将代理桥接回苹果家庭与原有网关子设备。",
    ],
    protos: {
      thread: { name: "Thread / OTBR", desc: "OpenThread 边界路由器与 Mesh 凭证协同（复用 HA Thread/OTBR 集成）。" },
      zigbee: { name: "Zigbee (ZHA / Z2M / deCONZ)", desc: "统一纳管 ZHA 协调器、Zigbee2MQTT 与 deCONZ 子设备。" },
      aqara: { name: "Aqara 原生协议", desc: "支持 Lumi LAN / 已 Root 网关回环 MQTT / aqara_gateway 零延迟接入。" },
      matter: { name: "Matter over Thread/Wi-Fi", desc: "聚合 HA Matter 设备并支持 Matter Server 端口按需连通校验。" },
      homekit: { name: "HomeKit 本地控制", desc: "纳管 HomeKit Controller 与桥接实体，零额外 HAP 连接开销。" },
      ble: { name: "蓝牙低功耗 (BTHome / BLE)", desc: "汇聚 BTHome / SwitchBot / Govee / Inkbird，UniHome 原生解析 MiBeacon。" },
      lan_iot: { name: "通用局域网 (MQTT / Hue / Shelly / Tuya)", desc: "零轮询汇聚 MQTT / Hue / Shelly / WLED / LocalTuya / KNX / Modbus。" },
    },
    fields: {
      otbr_url: "OTBR REST 地址",
      dataset_name: "Thread 网络名称（可选）",
      zigbee_backend: "偏好后端",
      zigbee_z2m_url: "Zigbee2MQTT 前端地址（可选）",
      zigbee_topic: "MQTT 根主题",
      aqara_mode: "启用模式",
      aqara_hosts: "网关 IP（逗号分隔）",
      aqara_password: "LAN 密码（留空保留已存）",
      matter_url: "Matter Server 地址（可选）",
      homekit_bridges: "包含 HomeKit 桥接端设备",
      lan_mqtt_host: "MQTT Broker 地址（可选）",
      lan_mqtt_port: "MQTT 端口",
      tri_auto: "自动（发现时启用）",
      tri_on: "强制开启",
      tri_off: "关闭（零占用）",
      z_auto: "自动识别",
    },
    metrics: {
      power: "功率", voltage: "电压", current: "电流",
      energy_today: "今日用电", energy_total: "累计用电",
      free_mem: "可用内存", mem_frag: "内存碎片", rssi: "信号", uptime: "运行", protection: "保护",
    },
    loading: "加载中…",
  },
  en: {
    zero_banner: "Zero-overhead architecture: reuses HA registries with zero background polling, zero persistent sockets, and instant stack-free config saves. Probes only run on explicit click (<=2.5s).",
    tab_all: "All",
    tab_protocols: "Protocol Hub",
    tab_esphome: "ESPHome",
    tab_appliances: "Appliances",
    tab_cameras: "Cameras",
    proto_title: "Multi-Protocol Zero-Overhead Hub",
    proto_hint: "Configure Thread, Zigbee, Aqara, Matter, HomeKit, BLE, and Local LAN protocols with zero idle overhead.",
    enabled_on: "Enabled",
    enabled_off: "Disabled",
    ha_detected: "Detected in HA",
    not_configured: "Unconfigured / Idle",
    proto_disabled_msg: "Disabled: zero collection, zero probes, zero resource overhead.",
    config_btn: "Configure & Probe",
    probe: "Probe",
    save: "Save",
    refresh: "Refresh",
    connect: "Connect",
    disconnect: "Disconnect",
    connected: "Connected",
    idle: "Idle",
    turn_on: "Turn on",
    turn_off: "Turn off",
    disabled_badge: "Disabled",
    entities: "entities",
    devices: "devices",
    more_devices: "More devices",
    probe_ok: "Reachable",
    probe_fail: "Unreachable / Not Found",
    hubs_discovered: "Discovered Hubs",
    running: "Active",
    esp_title: "ESPHome Manager",
    esp_hint: "Persistent ReconnectLogic sync (replaces standalone ESPHome) or idle sleep, plus OTA & core upgrades.",
    esp_enabled: "Enable built-in ESPHome manager (zero connections & zero overhead when off; ideal for low-RAM ARM boxes or standalone ESPHome)",
    esp_disabled_hint: "Built-in ESPHome is disabled: UniHome opens no ESPHome connections, skips YAML scans, and runs no ESPHome CLI. Recommended for low-RAM ARM boxes (RPi / N1) or standalone ESPHome.",
    esp_arm_hint: "Tip: persistent aioesphomeapi control is lightweight on ARM boxes, whereas local OTA firmware builds need 1-2 GB+ RAM; keep OTA for stronger hosts or toggle off.",
    yaml_dir: "YAML directory",
    yaml_ph: "Path to esphome YAML configs",
    idle_ttl: "Idle TTL (s)",
    persistent: "Keep persistent connections (replaces standalone ESPHome)",
    ota_update: "OTA Update",
    upgrade_core: "Upgrade Core",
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
    no_cameras: "No cameras found yet (supports Aqara / HomeKit / ONVIF / Generic / Frigate / Reolink).",
    cam_open: "Open Native Player",
    cam_streams: "Streams / Lenses",
    cam_subdevices: "Gateway Sub-devices",
    media_play: "Play",
    media_pause: "Pause",
    hk_guide_title: "HomeKit / Aqara G2H & G2H Pro + go2rtc Guide",
    hk_guide_steps: [
      "Click 'Open Native Player' on any camera or lens to open HA's native more-info player with zero background stream until clicked.",
      "Aqara G2H / G2H Pro have no native RTSP/ONVIF endpoint: pair via HA HomeKit Device, import into go2rtc (>= 1.9.15) with hass:<entry_title>, and point HA Generic Camera at the go2rtc RTSP output (with HA stream enabled).",
      "To keep Apple Home HKSV recording & notifications alongside HA, test a go2rtc HomeKit transparent proxy and bridge the proxy back to Apple Home.",
    ],
    protos: {
      thread: { name: "Thread / OTBR", desc: "OpenThread Border Router state and Mesh integration via HA Thread/OTBR." },
      zigbee: { name: "Zigbee (ZHA / Z2M / deCONZ)", desc: "Unified view & on-demand check for ZHA, Zigbee2MQTT, and deCONZ." },
      aqara: { name: "Aqara Native Hub", desc: "Zero-latency Lumi LAN, rooted gateway MQTT, and aqara_gateway integration." },
      matter: { name: "Matter over Thread/Wi-Fi", desc: "Aggregates HA Matter nodes with optional Matter Server reachability check." },
      homekit: { name: "HomeKit Local", desc: "Aggregates HomeKit Controller & bridge accessories without extra HAP sockets." },
      ble: { name: "BLE (BTHome / SwitchBot)", desc: "Collects BTHome, SwitchBot, Govee & Inkbird alongside native MiBeacon." },
      lan_iot: { name: "Local LAN (MQTT / Hue / Shelly)", desc: "Passive aggregation for MQTT, Hue, Shelly, WLED, LocalTuya, KNX & Modbus." },
    },
    fields: {
      otbr_url: "OTBR REST URL",
      dataset_name: "Thread Dataset Name (optional)",
      zigbee_backend: "Preferred Backend",
      zigbee_z2m_url: "Zigbee2MQTT Frontend URL (optional)",
      zigbee_topic: "MQTT Base Topic",
      aqara_mode: "Mode",
      aqara_hosts: "Hub IPs (comma separated)",
      aqara_password: "LAN Password (blank keeps saved)",
      matter_url: "Matter Server URL (optional)",
      homekit_bridges: "Include HomeKit bridge devices",
      lan_mqtt_host: "MQTT Broker Host (optional)",
      lan_mqtt_port: "MQTT Port",
      tri_auto: "Auto (on when detected)",
      tri_on: "Always On",
      tri_off: "Off (Zero Overhead)",
      z_auto: "Auto Detect",
    },
    metrics: {
      power: "Power", voltage: "Voltage", current: "Current",
      energy_today: "Today", energy_total: "Total",
      free_mem: "Free RAM", mem_frag: "Frag", rssi: "RSSI", uptime: "Uptime", protection: "Protection",
    },
    loading: "Loading…",
  },
};

const ECO_STATE_ZH = {
  online: "在线",
  offline: "离线",
  on: "开启",
  off: "关闭",
  idle: "空闲",
  standby: "待机",
  running: "运行中",
  active: "运行中",
  streaming: "推流中",
  recording: "录像中",
  playing: "播放中",
  paused: "已暂停",
  buffering: "缓冲中",
  connected: "已连接",
  disconnected: "未连接",
  available: "可用",
  unavailable: "不可用",
  unknown: "未知",
  cached: "已缓存",
  open: "已打开",
  closed: "已关闭",
  opening: "正在打开",
  closing: "正在关闭",
  locked: "已上锁",
  unlocked: "已解锁",
  cool: "制冷",
  cooling: "制冷中",
  heat: "制热",
  heating: "制热中",
  dry: "除湿",
  drying: "除湿中",
  fan_only: "送风",
  auto: "自动",
  cleaning: "清扫中",
  docked: "回充待命",
  returning: "回充中",
  normal: "正常",
  ok: "正常",
  "no faults": "正常",
  problem: "异常",
  error: "异常",
  detected: "检测到",
  clear: "正常",
  home: "在家",
  not_home: "离家",
};

const ECO_CSS = `
.eco-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.eco-page .card,.eco-cam-card,.eco-node-card,.eco-page .form-grid,.eco-page .field{min-inline-size:0;max-inline-size:100%}
.eco-page .proto-grid>.card{background:color-mix(in oklab,var(--uh-s2) 34%,var(--uh-s1));border-color:color-mix(in oklab,var(--uh-div) 92%,rgba(255,255,255,.06));padding:16px 18px}
.eco-page .proto-grid>.card.is-off{opacity:.78;background:color-mix(in oklab,var(--uh-s2) 55%,var(--uh-s1))}
.eco-page .tog-row{display:flex;align-items:flex-start;width:100%;max-inline-size:100%}
.eco-page .tog-row .sw{flex:0 0 40px;width:40px;margin-top:1px}
.eco-page .tog-row>span{flex:1;min-inline-size:0;white-space:normal;word-break:break-word;line-height:1.4}
.eco-page .kv-rows .kv{display:flex;align-items:baseline;justify-content:space-between;padding:7px 0;gap:8px;min-inline-size:0}
.eco-page .kv-rows .kv>span:first-child{flex:1 1 auto;min-inline-size:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-page .kv-rows .kv>span:last-child{flex:0 1 auto;min-inline-size:0;max-inline-size:58%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:right}
.eco-page .meta-line{gap:4px 10px;font-variant-numeric:tabular-nums}
.eco-cam-grid{grid-template-columns:repeat(auto-fill,minmax(min(340px,100%),1fr));align-items:stretch;gap:14px}
.eco-node-grid{grid-template-columns:repeat(auto-fill,minmax(min(300px,100%),1fr));align-items:stretch;gap:14px}
.eco-cam-card,.eco-node-card{display:flex;flex-direction:column}
.eco-cam-card .card-foot,.eco-node-card .card-foot{margin-top:auto}
.eco-node-card .card-foot{gap:6px;flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none}
.eco-node-card .card-foot::-webkit-scrollbar{display:none}
.eco-node-card .card-foot .btn.sm{padding:5px 9px;font-size:12.5px;gap:4px;min-height:30px;white-space:nowrap}
.cam-stream{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;padding:8px 0;border-top:1px solid var(--uh-div)}
.cam-stream:first-child{border-top:0}
.cam-stream-top{display:flex;align-items:center;gap:8px;min-inline-size:0}
.cam-stream-name{flex:1;min-inline-size:0;font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cam-stream-id{display:block;min-inline-size:0;font-size:11.5px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:640px){.eco-page .gd,.eco-cam-grid,.eco-node-grid,.eco-page .proto-grid,.eco-page .form-grid{grid-template-columns:minmax(0,1fr)}.eco-page .card>h2{flex-wrap:wrap;row-gap:6px}.eco-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .row{flex-wrap:wrap;gap:8px}.eco-page .row .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .btn,.eco-page .pill{white-space:nowrap}.eco-page code{overflow-wrap:anywhere}}
`;

const PROTO_ICONS = {
  thread: "access-point-network",
  zigbee: "hub",
  aqara: "router-wireless",
  matter: "devices",
  homekit: "home-automation",
  ble: "bluetooth",
  lan_iot: "lan-connect",
};

const PROTO_ORDER = ["thread", "zigbee", "aqara", "matter", "homekit", "ble", "lan_iot"];

function loc(lang) {
  if (lang && lang.startsWith("zh")) return L.zh;
  return L.en;
}

export function fmtEcoState(val, isZh) {
  if (val == null) return "–";
  const s = typeof val === "number" ? String(val) : String(val);
  if (/^-?\d+\.\d{5,}$/.test(s.trim())) {
    const n = Number(s);
    if (Number.isFinite(n)) return String(Number(n.toFixed(3)));
  }
  if (!isZh || !s) return s;
  const low = s.trim().toLowerCase();
  return ECO_STATE_ZH[low] || s;
}

function ecoPillCls(val) {
  const low = String(val ?? "").trim().toLowerCase();
  if (["online", "on", "streaming", "recording", "playing", "connected", "running", "active", "normal", "ok"].includes(low)) return "ok";
  if (["offline", "unavailable", "error", "problem", "disconnected"].includes(low)) return "err";
  if (["buffering", "opening", "closing", "returning"].includes(low)) return "warn";
  return "";
}

function fmtUptime(sec, isZh = false) {
  if (sec == null) return "–";
  const s = Number(sec);
  if (!Number.isFinite(s)) return String(sec);
  if (s >= 86400) return isZh ? `${Math.floor(s / 86400)}天 ${Math.floor((s % 86400) / 3600)}小时` : `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
  if (s >= 3600) return isZh ? `${Math.floor(s / 3600)}小时 ${Math.floor((s % 3600) / 60)}分` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return isZh ? `${Math.round(s)}秒` : `${Math.round(s)}s`;
}

const UNIT_ZH = { min: "分钟", mins: "分钟", s: "秒", sec: "秒", h: "小时", hr: "小时", d: "天" };
function fmtEcoUnit(u, isZh) {
  const s = String(u ?? "").trim();
  if (!isZh || !s) return s;
  return UNIT_ZH[s.toLowerCase()] || s;
}

function renderEntityControl(e, s, esc, icon) {
  if (!e || !e.entity_id) return "";
  if (e.domain === "light" || e.domain === "switch") {
    const isOn = e.state === "on";
    return `<button type="button" class="btn sm ${isOn ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="ent_toggle" data-domain="${esc(e.domain)}" data-eid="${esc(e.entity_id)}" data-on="${isOn ? "1" : "0"}">${icon(isOn ? "toggle-switch" : "toggle-switch-off-outline", 14)}${esc(isOn ? s.turn_off : s.turn_on)}</button>`;
  }
  if (e.domain === "media_player") {
    const isPlaying = e.state === "playing";
    const svc = isPlaying ? "media_pause" : "media_play";
    return `<button type="button" class="btn sm ${isPlaying ? "pri" : ""}" data-a="lazy" data-mod="ecosystems" data-fn="ent_media" data-eid="${esc(e.entity_id)}" data-svc="${esc(svc)}">${icon(isPlaying ? "pause" : "play", 14)}${esc(isPlaying ? s.media_pause : s.media_play)}</button>`;
  }
  return "";
}

function hasValState(v) {
  if (v == null) return false;
  const s = String(v).trim().toLowerCase();
  return s !== "" && s !== "–" && s !== "unavailable" && s !== "unknown";
}

function renderMetaLine(parts) {
  const xs = parts.filter(Boolean);
  return xs.length ? `<div class="meta-line">${xs.map((p) => `<span>${p}</span>`).join("")}</div>` : "";
}

function renderEntityRow(e, s, esc, icon, isZh) {
  const ctl = renderEntityControl(e, s, esc, icon);
  const unit = hasValState(e.state) ? fmtEcoUnit(e.unit, isZh) : "";
  return `<div class="kv"><span>${esc(e.name || "–")}</span><span class="acts" style="justify-content:flex-end;gap:6px"><span class="num">${esc(fmtEcoState(e.state, isZh))}${unit ? ` ${esc(unit)}` : ""}</span>${ctl}</span></div>`;
}

function renderHaCards(items, emptyMsg, iconName, s, { esc, icon, isZh }) {
  if (!items.length) return `<p class="muted" style="margin:6px 0">${esc(emptyMsg)}</p>`;
  return `<div class="grid gd">${items.map((d) => {
    const ents = (d.entities || []).slice(0, 6).map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("");
    const meta = renderMetaLine([
      d.manufacturer ? esc(d.manufacturer) : "",
      d.model ? `<code>${esc(d.model)}</code>` : "",
      d.entity_count ? `<span class="num">${esc(d.entity_count)} ${esc(s.entities)}</span>` : "",
    ]);
    return `<article class="card">
      <h2>${icon(iconName, 20)}<span>${esc(d.name || "–")}</span><span class="sp"></span><span class="pill pri">${esc(d.brand || d.domain || "–")}</span></h2>
      ${meta}
      ${ents ? `<div class="kv-rows">${ents}</div>` : ""}
    </article>`;
  }).join("")}</div>`;
}

function renderCameraCards(items, s, { esc, icon, isZh }) {
  if (!items.length) return `<p class="muted" style="margin:6px 0">${esc(s.no_cameras)}</p>`;
  return `<div class="grid eco-cam-grid">${items.map((d) => {
    const streams = Array.isArray(d.streams) && d.streams.length
      ? d.streams
      : (d.entity_id ? [{ entity_id: d.entity_id, name: d.name || d.entity_id, state: d.state ?? "–", domain: "camera" }] : (d.entities || []).filter((e) => e && e.domain === "camera"));
    const primaryEid = d.entity_id || (streams[0] && streams[0].entity_id) || "";
    const multiStream = streams.length > 1;
    const streamRows = streams.map((st) => {
      const sName = st.name || st.entity_id || "–";
      return `<div class="cam-stream">
        <div class="cam-stream-top">
          <span class="cam-stream-name" title="${esc(sName)}">${esc(sName)}</span>
          <span class="pill ${ecoPillCls(st.state)}"><span class="dot" aria-hidden="true"></span>${esc(fmtEcoState(st.state, isZh))}</span>
          ${multiStream && st.entity_id ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="open_entity" data-eid="${esc(st.entity_id)}">${icon("play", 14)}${esc(s.media_play)}</button>` : ""}
        </div>
        ${st.entity_id ? `<code class="cam-stream-id" title="${esc(st.entity_id)}">${esc(st.entity_id)}</code>` : ""}
      </div>`;
    }).join("");
    const otherEnts = (d.entities || []).filter((e) => e && e.domain !== "camera").slice(0, 4).map((e) => renderEntityRow(e, s, esc, icon, isZh)).join("");
    const subs = Array.isArray(d.subdevices) ? d.subdevices : [];
    const subCard = subs.length ? `<details class="sub-card" style="margin:6px 0 0"><summary><span>${esc(s.cam_subdevices)} (${subs.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body"><div class="kv-rows">${subs.map((c) => `<div class="kv"><span>${esc(c.name || c.id || "–")}${c.model ? ` <code>${esc(c.model)}</code>` : ""}</span><span class="num muted">${esc(c.entity_count ?? 0)} ${esc(s.entities)}</span></div>`).join("")}</div></div></details>` : "";
    const meta = renderMetaLine([
      d.manufacturer ? esc(d.manufacturer) : "",
      d.model ? `<code>${esc(d.model)}</code>` : "",
      d.domain ? `<code>${esc(d.domain)}</code>` : "",
      d.entity_count ? `<span class="num">${esc(d.entity_count)} ${esc(s.entities)}</span>` : "",
    ]);
    return `<article class="card eco-cam-card">
      <h2>${icon("camera-outline", 20)}<span>${esc(d.name || "–")}</span><span class="sp"></span><span class="pill pri">${esc(d.brand || d.domain || "–")}</span></h2>
      ${meta}
      ${streamRows ? `<div class="kv-rows">${streamRows}</div>` : ""}
      ${otherEnts ? `<div class="kv-rows">${otherEnts}</div>` : ""}
      ${subCard}
      ${!multiStream && primaryEid ? `<div class="card-foot"><button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="open_entity" data-eid="${esc(primaryEid)}">${icon("play", 14)}${esc(s.cam_open)}</button></div>` : ""}
    </article>`;
  }).join("")}</div>`;
}

function protoFields(pid, cfg, hints, d, s, esc) {
  const fld = s.fields;
  const val = (k, fallback) => (d[k] !== undefined ? d[k] : (fallback ?? ""));
  switch (pid) {
    case "thread": {
      const url = val("thread_otbr_url", cfg.otbr_url || hints.otbr_url || "");
      const ds = val("thread_dataset", cfg.dataset_name || "");
      return `<div class="form-grid">
        <label class="field span2"><span>${esc(fld.otbr_url)}</span><input data-bind="lazy.ecosystems.thread_otbr_url" value="${esc(url)}" placeholder="${esc(hints.otbr_url || "http://homeassistant.local:8081")}" spellcheck="false" autocomplete="off"></label>
        <label class="field span2"><span>${esc(fld.dataset_name)}</span><input data-bind="lazy.ecosystems.thread_dataset" value="${esc(ds)}" placeholder="MyThreadNetwork" autocomplete="off"></label>
      </div>`;
    }
    case "zigbee": {
      const bk = val("zigbee_backend", cfg.backend || "auto");
      const z2m = val("zigbee_z2m_url", cfg.z2m_url || "");
      const topic = val("zigbee_mqtt_topic", cfg.mqtt_topic || "zigbee2mqtt");
      return `<div class="form-grid">
        <label class="field"><span>${esc(fld.zigbee_backend)}</span><select data-bind="lazy.ecosystems.zigbee_backend">
          <option value="auto" ${bk === "auto" ? "selected" : ""}>${esc(fld.z_auto)}</option>
          <option value="zha" ${bk === "zha" ? "selected" : ""}>ZHA</option>
          <option value="zigbee2mqtt" ${bk === "zigbee2mqtt" ? "selected" : ""}>Zigbee2MQTT</option>
          <option value="deconz" ${bk === "deconz" ? "selected" : ""}>deCONZ</option>
        </select></label>
        <label class="field"><span>${esc(fld.zigbee_topic)}</span><input data-bind="lazy.ecosystems.zigbee_mqtt_topic" value="${esc(topic)}" placeholder="zigbee2mqtt" spellcheck="false" autocomplete="off"></label>
        <label class="field span2"><span>${esc(fld.zigbee_z2m_url)}</span><input data-bind="lazy.ecosystems.zigbee_z2m_url" value="${esc(z2m)}" placeholder="http://10.0.0.10:8080" spellcheck="false" autocomplete="off"></label>
      </div>`;
    }
    case "aqara": {
      const mode = val("aqara_enabled", cfg.enabled || "auto");
      const hosts = val("aqara_hosts", (cfg.hosts || []).join(", "));
      const pw = val("aqara_password", "");
      return `<div class="form-grid">
        <label class="field"><span>${esc(fld.aqara_mode)}</span><select data-bind="lazy.ecosystems.aqara_enabled">
          <option value="auto" ${mode === "auto" ? "selected" : ""}>${esc(fld.tri_auto)}</option>
          <option value="on" ${mode === "on" ? "selected" : ""}>${esc(fld.tri_on)}</option>
          <option value="off" ${mode === "off" ? "selected" : ""}>${esc(fld.tri_off)}</option>
        </select></label>
        <label class="field"><span>${esc(fld.aqara_password)}</span><input type="password" data-bind="lazy.ecosystems.aqara_password" value="${esc(pw)}" placeholder="${cfg.has_password ? "***" : ""}" autocomplete="new-password"></label>
        <label class="field span2"><span>${esc(fld.aqara_hosts)}</span><input data-bind="lazy.ecosystems.aqara_hosts" value="${esc(hosts)}" placeholder="10.0.0.6, 10.0.0.7" spellcheck="false" autocomplete="off"></label>
      </div>`;
    }
    case "matter": {
      const srv = val("matter_server_url", cfg.server_url || hints.server_url || "");
      return `<div class="form-grid">
        <label class="field span2"><span>${esc(fld.matter_url)}</span><input data-bind="lazy.ecosystems.matter_server_url" value="${esc(srv)}" placeholder="${esc(hints.server_url || "ws://10.0.0.10:5580/ws")}" spellcheck="false" autocomplete="off"></label>
      </div>`;
    }
    case "homekit": {
      const bridges = d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false);
      return `<label class="tog-row"><input type="checkbox" class="sw" role="switch" data-bind="lazy.ecosystems.homekit_bridges" ${bridges ? "checked" : ""}><span>${esc(fld.homekit_bridges)}</span></label>`;
    }
    case "ble":
      return "";
    case "lan_iot": {
      const mh = val("lan_mqtt_host", cfg.mqtt_host || hints.mqtt_host || "");
      const mp = val("lan_mqtt_port", cfg.mqtt_port || hints.mqtt_port || 1883);
      return `<div class="form-grid">
        <label class="field"><span>${esc(fld.lan_mqtt_host)}</span><input data-bind="lazy.ecosystems.lan_mqtt_host" value="${esc(mh)}" placeholder="${esc(hints.mqtt_host || "10.0.0.10")}" spellcheck="false" autocomplete="off" inputmode="decimal"></label>
        <label class="field"><span>${esc(fld.lan_mqtt_port)}</span><input type="number" data-bind="lazy.ecosystems.lan_mqtt_port" value="${esc(mp)}" min="1" max="65535" inputmode="numeric"></label>
      </div>`;
    }
    default:
      return "";
  }
}

function renderProtocolCard(pid, proto, s, { busy, draft, protoProbe, esc, icon }) {
  const tProto = (s.protos && s.protos[pid]) || { name: pid, desc: "" };
  const isOn = !!proto.enabled;
  const isBusy = busy && busy.has(`proto:${pid}`);
  const cfg = proto.config || {};
  const hints = proto.hints || {};
  const entries = proto.ha_entries || [];
  const devs = proto.devices || [];
  const hubs = proto.hubs || [];
  const count = proto.device_count || devs.length || hubs.length;
  const openKey = `open_${pid}`;
  const isOpen = !!(draft && draft[openKey]);
  const pr = protoProbe && protoProbe[pid];

  const devRow = (dv) => {
    const sub = [dv.brand || dv.domain, dv.model ? `<code>${esc(dv.model)}</code>` : ""].filter(Boolean).join(" · ");
    return `<div class="kv"><span>${esc(dv.name || "–")}${sub ? ` <small class="muted">(${sub})</small>` : ""}</span><span class="num muted">${dv.entity_count ? `${esc(dv.entity_count)} ${esc(s.entities)}` : "–"}</span></div>`;
  };

  const headList = devs.slice(0, 4).map(devRow).join("");
  const tailList = devs.slice(4);
  const hubPills = hubs.length
    ? `<div class="meta-line" style="margin-top:2px"><span>${esc(s.hubs_discovered)}:</span>${hubs.map((h) => `<span class="pill ${h.running ? "ok" : ""}"><span class="dot" aria-hidden="true"></span><code>${esc(h.host)}</code>${h.name ? ` · ${esc(h.name)}` : ""} (${esc(h.running ? s.running : s.idle)})</span>`).join("")}</div>`
    : "";
  const entryPills = entries.length
    ? `<div class="meta-line" style="margin-top:2px">${entries.slice(0, 4).map((e) => `<span class="pill">${esc(e.label || e.domain)}: ${esc(e.title)}</span>`).join("")}</div>`
    : "";

  const fieldsHtml = protoFields(pid, cfg, hints, draft || {}, s, esc);
  return `<article class="card${isOn ? "" : " is-off"}" style="display:flex;flex-direction:column;gap:8px">
    <h2>${icon(PROTO_ICONS[pid] || "hub", 20)}<span>${esc(tProto.name)}</span>
      <span class="sp"></span>
      <span class="pill ${isOn ? (proto.ha_detected ? "ok" : "pri") : ""}"><span class="dot" aria-hidden="true"></span>${esc(isOn ? (proto.ha_detected ? s.ha_detected : s.enabled_on) : s.enabled_off)}</span>
      ${count ? `<span class="pill pri num">${esc(count)}</span>` : ""}
      <button type="button" class="tog ${isOn ? "on" : ""}" aria-pressed="${isOn}" data-a="lazy" data-mod="ecosystems" data-fn="proto_toggle" data-proto="${esc(pid)}" data-next="${isOn ? "0" : "1"}" ${isBusy ? "disabled" : ""} title="${esc(isOn ? s.enabled_on : s.enabled_off)}"></button>
    </h2>
    <p class="muted" style="margin:0;font-size:12.5px">${esc(isOn ? tProto.desc : s.proto_disabled_msg)}</p>
    ${isOn ? `${entryPills}${hubPills}${headList ? `<div class="kv-rows">${headList}</div>` : ""}${tailList.length ? `<details class="sub-card" style="margin:0"><summary><span>${esc(s.more_devices)} (${tailList.length})</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body"><div class="kv-rows">${tailList.map(devRow).join("")}</div></div></details>` : ""}` : ""}
    ${pr ? `<div class="banner ${pr.reachable ? "ok" : "err"}" style="margin:2px 0 0">${icon(pr.reachable ? "check" : "alert-circle-outline", 16)}<div><b>${esc(pr.reachable ? s.probe_ok : s.probe_fail)}</b>${pr.rtt_ms != null ? ` · <span class="num">${esc(pr.rtt_ms)} ${s === L.zh ? "毫秒" : "ms"}</span>` : ""}${pr.detail ? ` · ${esc(pr.detail)}` : ""}${!pr.reachable && pr.error ? ` (${esc(pr.error)})` : ""}</div></div>` : ""}
    <div style="margin-top:auto">
      <details class="sub-card" style="margin:0" data-bind="lazy.ecosystems.${openKey}" ${isOpen ? "open" : ""}>
        <summary>${icon("shield-key-outline", 15)}<span>${esc(s.config_btn)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary>
        <div class="sub-card-body">
          ${fieldsHtml}
          <div class="card-foot" style="margin-top:0;padding-top:8px">
            <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="proto_probe" data-proto="${esc(pid)}" ${isBusy || !isOn ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("magnify", 15)}${esc(s.probe)}</button>
            ${fieldsHtml ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="proto_save" data-proto="${esc(pid)}" ${isBusy ? "disabled" : ""}>${icon("check", 15)}${esc(s.save)}</button>` : ""}
          </div>
        </div>
      </details>
    </div>
  </article>`;
}

export function renderEcosystems({ data, busy, esc, icon, lang, espDraft, draft, haierProbe, protoProbe, ecoTab }) {
  const s = loc(lang);
  const isZh = !!(lang && lang.startsWith("zh"));
  if (!data) {
    return `<div class="empty">${icon("refresh", 40, "spin")}<p>${esc(s.loading)}</p></div>`;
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
  const counts = data.counts || {};
  const protos = data.protocols || {};
  const tab = ecoTab || "";
  const show = (k) => !tab || tab === k;
  const protoTotal = (counts.thread || 0) + (counts.zigbee || 0) + (counts.aqara || 0) + (counts.matter || 0) + (counts.homekit || 0) + (counts.ble || 0) + (counts.lan_iot || 0);

  const tabBtn = (val, label, cnt) => `<button type="button" class="chip ${tab === val ? "on" : ""}" aria-pressed="${tab === val}" data-a="lazy" data-mod="ecosystems" data-fn="eco_tab" data-tab="${esc(val)}">${esc(label)}${cnt != null ? ` <span class="num">${esc(cnt)}</span>` : ""}</button>`;

  const protoCards = Object.keys(protos).length ? `
<article class="card">
  <h2>${icon("hub", 20)}<span>${esc(s.proto_title)}</span><span class="sp"></span><span class="pill pri num">${esc(protoTotal)} ${esc(s.devices)}</span></h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.proto_hint)}</p>
  <div class="grid g2 proto-grid">${PROTO_ORDER.filter((pid) => protos[pid]).map((pid) => renderProtocolCard(pid, protos[pid], s, { busy, draft: hd, protoProbe, esc, icon })).join("")}</div>
</article>` : "";

  const nodeCards = nodes.length ? `<div class="grid eco-node-grid">${nodes.map((n) => {
    const isBusy = busy && busy.has(`esp:${n.node_id}`);
    const ms = Object.entries(n.metrics || {}).map(([k, m]) => {
      const label = s.metrics[k] || (m && m.name) || k;
      const raw = m && m.value !== undefined ? m.value : null;
      const unit = hasValState(raw) ? fmtEcoUnit(m && m.unit, isZh) : "";
      const val = k === "uptime" ? fmtUptime(raw, isZh) : `${raw == null || raw === "" ? "–" : fmtEcoState(raw, isZh)}${unit ? ` ${unit}` : ""}`;
      return `<div class="kv"><span title="${esc(label)}">${esc(label)}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`;
    }).join("");
    const sws = (n.switches || []).map((sw) =>
      `<button type="button" class="btn sm ${sw.state ? "pri" : ""}" data-a="esp_switch" data-node="${esc(n.node_id)}" data-ent="${esc(sw.name)}" data-next="${sw.state ? "0" : "1"}" ${isBusy ? "disabled" : ""}>${icon("power-socket-eu", 15)}${esc(sw.state ? s.turn_off : s.turn_on)}</button>`
    ).join("");
    const haFallback = !ms && (n.ha_entities || []).length
      ? n.ha_entities.slice(0, 6).map((e) => {
        const unit = hasValState(e.state) ? fmtEcoUnit(e.unit, isZh) : "";
        const val = `${fmtEcoState(e.state, isZh)}${unit ? ` ${unit}` : ""}`;
        return `<div class="kv"><span title="${esc(e.name || "–")}">${esc(e.name || "–")}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`;
      }).join("")
      : "";
    const meta = renderMetaLine([
      n.host ? `<code>${esc(n.host)}${n.port != null ? `:${esc(n.port)}` : ""}</code>` : "",
      n.project ? esc(n.project) : "",
      n.ha_entity_count ? `<span class="num">${esc(n.ha_entity_count)} ${esc(s.entities)}</span>` : "",
    ]);
    const rows = ms || haFallback;
    return `<article class="card eco-node-card">
      <h2>${icon("power-socket-eu", 20)}<span>${esc(n.friendly_name || n.name || "–")}</span><span class="sp"></span>
      ${n.esphome_version ? `<span class="pill num">v${esc(n.esphome_version)}</span>` : ""}
      <span class="pill ${n.connected ? "ok" : ""}"><span class="dot" aria-hidden="true"></span>${esc(n.connected ? s.connected : s.idle)}</span></h2>
      ${meta}
      ${n.last_error ? `<div class="banner err" style="margin:6px 0 8px">${icon("alert-circle-outline", 16)}<div>${esc(n.last_error)}</div></div>` : ""}
      ${rows ? `<div class="kv-rows">${rows}</div>` : ""}
      <div class="card-foot">
        ${n.connected
          ? `<button type="button" class="btn sm" data-a="esp_disconnect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${icon("lan-disconnect", 14)}${esc(s.disconnect)}</button>`
          : `<button type="button" class="btn sm pri" data-a="esp_connect" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("lan-connect", 14)}${esc(s.connect)}</button>`}
        ${sws}
        ${n.yaml_path ? `<button type="button" class="btn sm" data-a="esp_ota_update" data-node="${esc(n.node_id)}" ${isBusy ? "disabled" : ""}>${esc(s.ota_update)}</button>` : ""}
      </div>
    </article>`;
  }).join("")}</div>` : `<p class="muted">${esc(s.no_esp)}</p>`;

  const espCard = show("esphome") ? `
<article class="card ${tab ? "" : "mt"}">
  <h2>${icon("power-socket-eu", 20)}<span>${esc(s.esp_title)}</span>
    ${enabled
      ? `<span class="pill pri num">${counts.esphome_connected || 0} / ${counts.esphome || 0}</span>`
      : `<span class="pill warn"><span class="dot" aria-hidden="true"></span>${esc(s.disabled_badge)}</span>`}
    ${enabled && vers.cli_version ? `<span class="pill num">CLI ${esc(vers.cli_version)}</span>` : ""}
    ${enabled && vers.api_version ? `<span class="pill num">API ${esc(vers.api_version)}</span>` : ""}
    <span class="sp"></span>
    <span class="acts">
      ${enabled ? `<button type="button" class="btn sm" data-a="esp_upgrade_core" ${coreBusy ? "disabled" : ""}>${coreBusy ? icon("refresh", 14, "spin") : ""}${esc(s.upgrade_core)}</button>` : ""}
      <button type="button" class="btn sm" data-a="esp_refresh">${icon("refresh", 15)}${esc(s.refresh)}</button>
    </span>
  </h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.esp_hint)}</p>
  <div class="form-grid" style="margin-bottom:12px">
    <div class="field span2"><label class="tog-row"><input type="checkbox" class="sw" role="switch" data-bind="esp.enabled" ${enabled ? "checked" : ""}><span>${esc(s.esp_enabled)}</span></label></div>
    ${enabled ? `
    <label class="field"><span>${esc(s.yaml_dir)}</span><input data-bind="esp.yaml_dir" value="${esc(yamlDir)}" placeholder="${esc(s.yaml_ph)}" spellcheck="false" autocomplete="off" autocorrect="off" autocapitalize="none"></label>
    <label class="field"><span>${esc(s.idle_ttl)}</span><input type="number" data-bind="esp.idle_ttl_s" value="${esc(idleTtl)}" min="10" max="3600" inputmode="numeric"></label>
    <div class="field span2"><label class="tog-row"><input type="checkbox" class="sw" role="switch" data-bind="esp.persistent" ${persistent ? "checked" : ""}><span>${esc(s.persistent)}</span></label></div>` : ""}
  </div>
  ${enabled ? `<p class="muted" style="margin:0 0 12px;font-size:12px">${esc(s.esp_arm_hint)}</p>` : `<p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.esp_disabled_hint)}</p>`}
  <div class="card-foot" style="margin-bottom:${enabled ? "14px" : "0"}">
    <button type="button" class="btn sm pri" data-a="esp_save">${icon("check", 15)}${esc(s.save)}</button>
  </div>
  ${enabled ? nodeCards : ""}
</article>` : "";

  const appCard = show("appliances") ? `
<article class="card mt">
  <h2>${icon("home-automation", 20)}<span>${esc(s.appliances_title)}</span><span class="sp"></span><span class="pill pri num">${(data.appliances || []).length}</span></h2>
  ${renderHaCards(data.appliances || [], s.no_appliances, "home-automation", s, { esc, icon, isZh })}
  <fieldset class="fg-fs" style="margin:16px 0 0;padding-top:14px;border-top:1px solid var(--uh-div)">
    <legend style="display:flex;align-items:center;gap:8px;width:100%;font-size:14px;color:var(--primary-text-color)">${icon("lan-connect", 16)}<span>${esc(s.haier_lan_title)}</span><span class="sp"></span>
      ${savedHaier.host ? `<span class="pill ok"><span class="dot" aria-hidden="true"></span><code>${esc(savedHaier.host)}:${esc(savedHaier.port ?? 56800)}</code>${savedHaier.has_key ? " · 🔐" : ""}</span>` : ""}</legend>
    <div class="form-grid" style="margin-bottom:10px">
      <label class="field"><span>${esc(s.haier_host)}</span><input data-bind="lazy.ecosystems.h_host" value="${esc(hHost)}" placeholder="10.0.0.8" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" inputmode="decimal"></label>
      <label class="field"><span>${esc(s.haier_port)}</span><input type="number" data-bind="lazy.ecosystems.h_port" value="${esc(hPort)}" min="1" max="65535" inputmode="numeric"></label>
      <label class="field"><span>${esc(s.haier_model)}</span><input data-bind="lazy.ecosystems.h_model" value="${esc(hModel)}" placeholder="LHPA200-1.0HU1" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
      <label class="field"><span>${esc(s.haier_mac)}</span><input data-bind="lazy.ecosystems.h_mac" value="${esc(hMac)}" placeholder="001122334455" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
      <label class="field span2"><span>${esc(s.haier_key)}</span><input type="password" data-bind="lazy.ecosystems.h_key" value="${esc(hKey)}" autocomplete="new-password"></label>
    </div>
    ${haierProbe ? `<div class="banner ${haierProbe.reachable ? "ok" : "err"}" style="margin:0 0 10px">${icon(haierProbe.reachable ? "check" : "alert-circle-outline", 16)}<div>${haierProbe.reachable ? `${esc(s.haier_ok)}: <code>${esc(haierProbe.model || "–")}</code>` : esc(haierProbe.error || s.probe_fail)}</div></div>` : ""}
    <div class="card-foot">
      <button type="button" class="btn sm" data-a="lazy" data-mod="ecosystems" data-fn="haier_probe" ${hBusy || !hHost ? "disabled" : ""}>${hBusy ? icon("refresh", 14, "spin") : icon("magnify", 15)}${esc(s.haier_probe)}</button>
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="ecosystems" data-fn="haier_save" ${hBusy || !hHost ? "disabled" : ""}>${icon("check", 15)}${esc(s.haier_save)}</button>
    </div>
  </fieldset>
</article>` : "";

  const hkGuide = `<details class="sub-card" style="margin-top:12px">
    <summary>${icon("information-outline", 16)}<span>${esc(s.hk_guide_title)}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary>
    <div class="sub-card-body"><ul style="margin:0;padding-inline-start:18px;font-size:12.5px;display:grid;gap:6px">${(s.hk_guide_steps || []).map((step) => `<li>${esc(step)}</li>`).join("")}</ul></div>
  </details>`;

  const camCard = show("cameras") ? `
<article class="card mt">
  <h2>${icon("camera-outline", 20)}<span>${esc(s.cameras_title)}</span><span class="sp"></span><span class="pill pri num">${(data.cameras || []).length}</span></h2>
  ${renderCameraCards(data.cameras || [], s, { esc, icon, isZh })}
  ${hkGuide}
</article>${!Object.keys(protos).length && (data.ble || []).length ? `
<article class="card mt">
  <h2>${icon("bluetooth", 20)}<span>${esc(s.ble_title)}</span><span class="sp"></span><span class="pill pri num">${data.ble.length}</span></h2>
  ${renderHaCards(data.ble, s.no_ble, "bluetooth", s, { esc, icon, isZh })}
</article>` : ""}` : "";

  return `<style>${ECO_CSS}</style><div class="eco-page"><div class="banner">${icon("information-outline")}<div>${esc(s.zero_banner)}</div></div>
<div class="chips rooms">${tabBtn("", s.tab_all, null)}${protoCards ? tabBtn("protocols", s.tab_protocols, protoTotal) : ""}${tabBtn("esphome", s.tab_esphome, counts.esphome || 0)}${tabBtn("appliances", s.tab_appliances, counts.appliances || 0)}${tabBtn("cameras", s.tab_cameras, counts.cameras || 0)}</div>
${show("protocols") ? protoCards : ""}
${espCard}
${appCard}
${camCard}</div>`;
}

function collectProtoConfig(pid, panel) {
  const s = panel._s;
  const d = (s.lazyDraft && s.lazyDraft.ecosystems) || {};
  const proto = (s.eco && s.eco.protocols && s.eco.protocols[pid]) || {};
  const cfg = proto.config || {};
  const hints = proto.hints || {};
  switch (pid) {
    case "thread":
      return {
        otbr_url: String(d.thread_otbr_url !== undefined ? d.thread_otbr_url : (cfg.otbr_url || hints.otbr_url || "")).trim(),
        dataset_name: String(d.thread_dataset !== undefined ? d.thread_dataset : (cfg.dataset_name || "")).trim(),
      };
    case "zigbee":
      return {
        backend: d.zigbee_backend !== undefined ? d.zigbee_backend : (cfg.backend || "auto"),
        z2m_url: String(d.zigbee_z2m_url !== undefined ? d.zigbee_z2m_url : (cfg.z2m_url || "")).trim(),
        mqtt_topic: String(d.zigbee_mqtt_topic !== undefined ? d.zigbee_mqtt_topic : (cfg.mqtt_topic || "zigbee2mqtt")).trim(),
      };
    case "aqara":
      return {
        enabled: d.aqara_enabled !== undefined ? d.aqara_enabled : (cfg.enabled || "auto"),
        hosts: String(d.aqara_hosts !== undefined ? d.aqara_hosts : (cfg.hosts || []).join(", ")).trim(),
        lan_password: d.aqara_password !== undefined ? d.aqara_password : "",
        keep_password: !(d.aqara_password && d.aqara_password.length),
      };
    case "matter":
      return {
        server_url: String(d.matter_server_url !== undefined ? d.matter_server_url : (cfg.server_url || hints.server_url || "")).trim(),
      };
    case "homekit":
      return {
        include_bridges: d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false),
      };
    case "ble":
      return {};
    case "lan_iot":
      return {
        mqtt_host: String(d.lan_mqtt_host !== undefined ? d.lan_mqtt_host : (cfg.mqtt_host || hints.mqtt_host || "")).trim(),
        mqtt_port: parseInt(d.lan_mqtt_port !== undefined ? d.lan_mqtt_port : (cfg.mqtt_port || hints.mqtt_port), 10) || 1883,
      };
    default:
      return {};
  }
}

function _updateEntityState(s, eid, nextState) {
  for (const list of [s.eco && s.eco.appliances, s.eco && s.eco.ble, s.eco && s.eco.cameras]) {
    for (const item of list || []) {
      for (const ent of item.entities || []) {
        if (ent && ent.entity_id === eid) ent.state = nextState;
      }
    }
  }
}

export async function handleAction({ fn, el, ds, panel, WS }) {
  const s = panel._s;
  const d = (s.lazyDraft && s.lazyDraft.ecosystems) || {};
  if (fn === "eco_tab") {
    s.ecoTab = (ds && ds.tab) || "";
    return panel._render();
  }
  if (fn === "open_entity") {
    const entityId = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (!entityId) return;
    panel.dispatchEvent(new CustomEvent("hass-more-info", {
      bubbles: true,
      composed: true,
      detail: { entityId },
    }));
    return;
  }
  if (fn === "ent_toggle" || fn === "ent_media") {
    const eid = (ds && ds.eid) || (el && el.dataset && el.dataset.eid) || "";
    if (!eid || !panel._hass || typeof panel._hass.callService !== "function") return;
    if (fn === "ent_toggle") {
      const dom = (ds && ds.domain) || (el && el.dataset && el.dataset.domain) || (eid.includes(".") ? eid.split(".", 1)[0] : "");
      if (!dom) return;
      const isOn = ((ds && ds.on) || (el && el.dataset && el.dataset.on)) === "1";
      await panel._hass.callService(dom, isOn ? "turn_off" : "turn_on", { entity_id: eid });
      _updateEntityState(s, eid, isOn ? "off" : "on");
    } else {
      const svc = (ds && ds.svc) || (el && el.dataset && el.dataset.svc) || "media_play_pause";
      await panel._hass.callService("media_player", svc, { entity_id: eid });
      _updateEntityState(s, eid, svc === "media_pause" ? "paused" : "playing");
    }
    return panel._render && panel._render();
  }
  if (fn === "proto_toggle" || fn === "proto_save" || fn === "proto_probe") {
    const pid = (ds && ds.proto) || (el && el.dataset && el.dataset.proto) || "";
    if (!pid) return;
    panel._busy.add(`proto:${pid}`);
    panel._render();
    try {
      if (fn === "proto_toggle") {
        const nextOn = ds.next === "1";
        const enabledVal = pid === "aqara" ? (nextOn ? "auto" : "off") : nextOn;
        if (pid === "aqara") {
          ((s.lazyDraft = s.lazyDraft || {}).ecosystems = s.lazyDraft.ecosystems || {}).aqara_enabled = enabledVal;
        }
        const res = await panel._ws(WS.ECOSYSTEM_ACTION, {
          protocol: pid,
          action: "toggle",
          enabled: enabledVal,
          config: collectProtoConfig(pid, panel),
        });
        if (res) s.eco = res;
        panel._toast(panel.t.saved);
      } else if (fn === "proto_save") {
        const cfg = collectProtoConfig(pid, panel);
        const payload = { protocol: pid, action: "save", config: cfg };
        if (pid === "aqara" && cfg.enabled !== undefined) payload.enabled = cfg.enabled;
        const res = await panel._ws(WS.ECOSYSTEM_ACTION, payload);
        if (res) {
          s.eco = res;
          if (pid === "aqara" && s.lazyDraft && s.lazyDraft.ecosystems) {
            delete s.lazyDraft.ecosystems.aqara_password;
          }
        }
        panel._toast(panel.t.saved);
      } else if (fn === "proto_probe") {
        const cfg = collectProtoConfig(pid, panel);
        const res = await panel._ws(WS.ECOSYSTEM_ACTION, { protocol: pid, action: "probe", config: cfg });
        (s.protoProbe = s.protoProbe || {})[pid] = res;
      }
    } finally {
      panel._busy.delete(`proto:${pid}`);
    }
    return panel._render();
  }

  const eco = s.eco || {};
  const saved = (eco.haier_lan && eco.haier_lan[0]) || {};
  const host = (d.h_host !== undefined ? d.h_host : (saved.host || "")).trim();
  const payload = {
    host,
    port: parseInt(d.h_port !== undefined ? d.h_port : saved.port, 10) || 56800,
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
