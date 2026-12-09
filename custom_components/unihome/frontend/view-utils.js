// Shared helpers for lazy-loaded panel views.
import { esc } from "./i18n.js";

export { esc };

export const isZhLang = (lang) => !!(lang && String(lang).toLowerCase().startsWith("zh"));

export function pickLocale(table, lang) {
  const l = String(lang || "").trim();
  return (l && (table[l] || table[l.toLowerCase()] || table[l.toLowerCase().split(/[-_]/)[0]])) || table.en;
}

export const fmtMs = (v) => (v == null || v === "" || !Number.isFinite(Number(v)) ? "–" : Number(v) > 0 && Number(v) < 0.1 ? "<0.1" : Number(v) < 10 ? Number(v).toFixed(1) : Math.round(Number(v)));

export const COMMON_STATE_ZH = {
  on: "开启",
  off: "关闭",
  open: "打开",
  closed: "关闭",
  opening: "正在打开",
  closing: "正在关闭",
  unknown: "未知",
  unavailable: "不可用",
  idle: "空闲",
  standby: "待机",
  playing: "播放中",
  paused: "已暂停",
  cleaning: "清扫中",
  docked: "回充待命",
  returning: "返回充电座",
  error: "异常",
  charging: "充电中",
  full: "已充满",
  otaing: "固件升级中",
  updating: "更新中",
  busy: "忙碌",
  ready: "就绪",
  normal: "正常",
  none: "无",
  home: "在家",
  not_home: "离家",
  online: "在线",
  offline: "离线",
  streaming: "推流中",
  recording: "录像中",
  locked: "已上锁",
  unlocked: "已解锁",
  disarmed: "已撤防",
  armed_home: "在家布防",
  armed_away: "离家布防",
  armed_night: "夜间布防",
  armed_vacation: "度假布防",
  armed_custom_bypass: "自定义布防",
  arming: "布防倒计时",
  pending: "触发缓冲",
  triggered: "告警触发中",
  inactive: "关机/待命",
  delayed_start: "预约延时中",
  delayedstart: "预约延时中",
  run: "运行中",
  running: "运行中",
  pause: "已暂停",
  action_required: "需人工干预",
  actionrequired: "需人工干预",
  finished: "已完成",
  aborting: "正在终止",
  washing: "洗涤中",
  rinsing: "漂洗中",
  drying: "烘干中",
  spinning: "脱水中",
  cooling: "制冷中",
  heating: "加热中",
  preheating: "预热中",
};

export const APPLIANCE_PROG_ZH = {
  eco50: "节能洗 50°",
  auto1: "智能洗 35-45°",
  auto2: "智能洗 45-65°",
  auto3: "智能洗 65-75°",
  auto_half_load: "智能半载",
  intensiv70: "超净强洗 70°",
  intensive70: "超净强洗 70°",
  intensiv45: "强洗 45°",
  intensive45: "强洗 45°",
  intensiv_power: "强力洗",
  kurz60: "超快洗 60°",
  express60: "超快洗 60°",
  quick65: "快洗 65°",
  quick45: "快洗 45°",
  expresssparkle65: "晶亮快洗 65°",
  glas40: "晶柔洗 40°",
  glass40: "晶柔洗 40°",
  glass_care: "玻璃护理",
  machine_care: "自清洁 70°",
  machinecare: "自清洁",
  pre_rinse: "预冲洗",
  prerinse: "预冲洗",
  night_wash: "静音夜洗",
  nightwash: "静音夜洗",
  magic_daily: "日常洗",
  magicdaily: "日常洗",
  steam_fresh: "蒸汽除菌洗",
  steamfresh: "蒸汽除菌洗",
  maximum_cleaning: "超净洗",
  maximumcleaning: "超净洗",
  quick_d: "智能快洗",
  quickd: "智能快洗",
  "001": "收藏程序",
  favorite_001: "收藏程序",
  favorite001: "收藏程序",
  mixed_load: "混合洗",
  normal45: "常规洗 45°",
  normal65: "常规洗 65°",
  super60: "超级洗 60°",
  learning_dishwasher: "智能学习洗",
  cotton: "棉麻洗",
  synthetics: "化纤洗",
  mix: "混合洗",
  delicates_silk: "轻柔洗",
  delicate: "轻柔洗",
  wool: "羊毛洗",
  quick_wash: "快速洗",
  bedding: "大件/床品",
  hygiene: "除菌洗",
  baby_care: "婴童洗",
  sportswear: "运动服",
  shirts: "衬衫",
  towels: "毛巾",
  duvet: "羽绒/被褥",
  allergie_plus: "除敏洗",
  eco_40_60: "节能 40-60°",
  cupboard_dry: "即穿烘干",
  cupboard_dry_plus: "超干即穿",
  extra_dry: "超干",
  iron_dry: "微潮熨烫",
  super15: "超快 15 分钟",
  super30: "超快 30 分钟",
  rinse: "单漂洗",
  spin: "单脱水",
  drain: "排水",
  hot_air: "热风烘干",
  dry: "烘干",
  espresso: "浓缩咖啡",
  cappuccino: "卡布奇诺",
  caffe_latte: "拿铁",
  latte_macchiato: "拿铁玛奇朵",
  americano: "美式咖啡",
  ristretto: "精萃浓缩",
  hot_water: "热水",
  warm_milk: "温牛奶",
  milk_froth: "奶泡",
};

export const COMMON_OPTION_ZH = {
  wy: "白光",
  day: "日光",
  daylight: "日光",
  night: "夜灯",
  night_light: "夜灯",
  warmth: "温馨",
  warm: "暖光",
  warm_white: "暖白",
  cool: "冷光",
  cool_white: "冷白",
  tv: "观影",
  tv_time: "观影",
  reading: "阅读",
  computer: "电脑",
  office: "办公",
  leisure: "休闲",
  hospitality: "会客",
  entertainment: "娱乐",
  wakeup: "唤醒",
  wake_up: "唤醒",
  dusk: "黄昏",
  sunset: "日落",
  sleeping: "睡眠",
  sleep: "睡眠",
  bedtime: "就寝",
  flow: "流光",
  water_grass: "水草",
  color: "彩光",
  no: "无",
  none: "无",
  close: "关闭",
  half: "半亮",
  full: "全亮",
  fast: "快闪",
  slow: "慢闪",
  ocean: "海洋",
  romance: "浪漫",
  party: "派对",
  fireplace: "壁炉",
  cozy: "温馨",
  forest: "森林",
  pastel_colors: "柔和彩光",
  focus: "专注",
  relax: "放松",
  true_colors: "真彩",
  plantgrowth: "植物生长",
  spring: "春意",
  summer: "夏日",
  fall: "秋意",
  deepdive: "深海",
  jungle: "丛林",
  mojito: "莫吉托",
  club: "律动",
  christmas: "圣诞",
  halloween: "万圣节",
  candlelight: "烛光",
  golden_white: "金白",
  pulse: "呼吸",
  steampunk: "蒸汽朋克",
  rhythm: "节律",
  smart: "智能",
  clothes_drying: "干衣",
  continuous: "连续",
  basic: "标准",
  full_speed: "强力",
  silent: "静音",
  quiet: "静音",
  gentle: "轻柔",
  balanced: "均衡",
  standard: "标准",
  strong: "强力",
  turbo: "强力",
  boost: "强力",
  max: "最大",
  max_plus: "超强",
  mop_only: "仅拖地",
  vacuum_only: "仅扫地",
  vacuum_and_mop: "扫拖同时",
  mop_after_vacuum: "先扫后拖",
  deep: "深度",
  deep_plus: "深度+",
  custom: "自定义",
  auto: "自动",
  manual: "手动",
  eco: "节能",
  comfort: "舒适",
  low: "低",
  medium: "中",
  mid: "中",
  high: "高",
  mute: "静音",
  abnormal: "异常",
  normal: "正常",
  memory: "断电记忆",
  toggle: "切换",
  control: "启用",
  decontrol: "取消",
  remote_add: "添加遥控器",
  no_faults: "无故障",
  no_fault: "无故障",
  plug_in_pending_reset: "插件待重置",
  device_pending_reset: "设备待重置",
  plug_in_and_device_reset_sync_completed: "重置已同步",
  enabled: "已启用",
  disabled: "已禁用",
  left: "左",
  right: "右",
  up: "上",
  down: "下",
  center: "中",
  all: "全部",
  both: "全部",
  cold: "冷水",
  hot: "热水",
  empty: "空",
  default: "默认",
  remember: "断电记忆",
  power_off: "默认关闭",
  power_on: "默认开启",
  always_on: "常亮",
  always_off: "常灭",
  normal_switch: "普通开关",
  wireless_switch: "无线开关",
  flex_switch: "凌动开关",
  inching_switch: "点动开关",
  create_backup: "创建备份中",
  blocked: "已阻塞",
  receive_backup: "接收备份中",
  restore_backup: "恢复备份中",
};

const _US_PROG_RE = /^(?:dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|cooking_oven|cooking_common|consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot|b_?s_?h_common)_program_(?:(?:beverage|cleaning|basic)_)?/i;
const _US_ENUM_RE = /^(?:b_?s_?h_common|dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot)_enum_?type_(?:operation_state|door_state|program_phase|drying_target|spin_speed|temperature|ambient_light_color|bean_amount|cleaning_mode|fan_level|water_hardness|[a-z]+)_/i;

function _stripEnumPrefix(text) {
  if (text.includes(".") && /^[a-z_][a-z0-9_.]*$/i.test(text)) {
    const parts = text.split(".");
    const rawLeaf = parts[parts.length - 1];
    const leaf = parts.length >= 2 && parts[parts.length - 2].toLowerCase() === "favorite"
      ? `favorite_${rawLeaf}`
      : rawLeaf;
    return { leaf, rawLeaf, hadDot: true, hadUs: false };
  }
  for (const rx of [_US_PROG_RE, _US_ENUM_RE]) {
    const stripped = text.replace(rx, "");
    if (stripped !== text && stripped) {
      return { leaf: stripped, rawLeaf: stripped, hadDot: false, hadUs: true };
    }
  }
  return { leaf: text, rawLeaf: text, hadDot: false, hadUs: false };
}

function _lookupApplianceZh(leaf) {
  const norm = leaf.toLowerCase().replace(/[-\s]+/g, "_");
  const compact = norm.replace(/_/g, "");
  return (
    COMMON_STATE_ZH[norm]
    || COMMON_STATE_ZH[compact]
    || APPLIANCE_PROG_ZH[norm]
    || APPLIANCE_PROG_ZH[compact]
    || ""
  );
}

function _fmtPatternZh(leaf) {
  let m = leaf.match(/^(\d+)\s*seconds?$/i);
  if (m) return `${m[1]} 秒`;
  m = leaf.match(/^(\d+)\s*minutes?$/i);
  if (m) return `${m[1]} 分钟`;
  m = leaf.match(/^(\d+)\s*hours?$/i);
  if (m) return `${m[1]} 小时`;
  m = leaf.match(/^level\s*(\d+)$/i);
  if (m) return `${m[1]} 档`;
  m = leaf.match(/^position\s*(\d+)$/i);
  if (m) return `位置 ${m[1]}`;
  m = leaf.match(/^u(\d+)$/i);
  if (m) return `自定义 ${m[1]}`;
  m = leaf.match(/^favorite[_\s]*0*(\d+)$/i);
  if (m) return Number(m[1]) === 1 ? "收藏程序" : `收藏程序 ${Number(m[1])}`;
  m = leaf.match(/^map[_\s]*(\d+)$/i);
  if (m) return `地图 ${m[1]}`;
  return "";
}

function _titleLeaf(leaf) {
  return leaf.replace(/_/g, " ").replace(/\b[a-z]/g, (c) => c.toUpperCase());
}

export function fmtApplianceState(raw, isZh) {
  if (raw == null) return "";
  const text = String(raw).trim();
  if (!text) return "";
  const { leaf, rawLeaf, hadDot, hadUs } = _stripEnumPrefix(text);
  if (isZh) {
    const zh = _lookupApplianceZh(leaf);
    if (zh) return zh;
  }
  if (hadUs) return _titleLeaf(leaf);
  return hadDot ? rawLeaf : text;
}

export function fmtOptionLabel(raw, isZh, extraLabels = null) {
  if (raw == null) return "";
  const text = String(raw).trim();
  if (!text) return "";
  const { leaf, rawLeaf, hadDot, hadUs } = _stripEnumPrefix(text);
  if (isZh) {
    const appZh = _lookupApplianceZh(leaf);
    if (appZh) return appZh;
    const norm = leaf.toLowerCase().replace(/[-\s]+/g, "_");
    const compact = norm.replace(/_/g, "");
    if (COMMON_OPTION_ZH[norm]) return COMMON_OPTION_ZH[norm];
    if (COMMON_OPTION_ZH[compact]) return COMMON_OPTION_ZH[compact];
    const pat = _fmtPatternZh(leaf);
    if (pat) return pat;
    if (extraLabels && typeof extraLabels[text] === "string" && extraLabels[text]) {
      return extraLabels[text];
    }
  }
  if (hadUs) return _titleLeaf(leaf);
  return hadDot ? rawLeaf : text;
}

export function haFormatState(panel, eid, raw) {
  try {
    const stObj = eid && panel?._hass?.states?.[eid];
    if (!stObj || typeof panel._hass.formatEntityState !== "function") return "";
    const out = panel._hass.formatEntityState(stObj, raw);
    if (typeof out === "string" && out && out !== raw) return out;
  } catch { /* ignore HA formatter errors */ }
  return "";
}

export async function busyCall(panel, key, fn) {
  if (panel._busy?.has(key)) return undefined;
  panel._busy?.add(key);
  panel._render?.();
  try {
    return await fn();
  } finally {
    panel._busy?.delete(key);
    panel._render?.();
  }
}

export function swRow(attrs, checked, label, escFn = esc) {
  return `<label class="tog-row"><input type="checkbox" switch role="switch" class="sw" ${attrs}${checked ? " checked" : ""}><span>${escFn(label)}</span></label>`;
}

export function opt(v, l, sel = false, dis = false, escFn = esc) {
  return `<option value="${escFn(v)}"${sel ? " selected" : ""}${dis ? " disabled" : ""}>${escFn(l)}</option>`;
}

export function hasValState(v) {
  if (v == null) return false;
  const s = String(v).trim().toLowerCase();
  return s !== "" && s !== "–" && s !== "unavailable" && s !== "unknown";
}

const UNIT_NORM = { celsius: "°C", fahrenheit: "°F" };
const UNIT_ZH = {
  min: "分钟",
  mins: "分钟",
  minute: "分钟",
  minutes: "分钟",
  s: "秒",
  sec: "秒",
  secs: "秒",
  second: "秒",
  seconds: "秒",
  h: "小时",
  hr: "小时",
  hrs: "小时",
  hour: "小时",
  hours: "小时",
  d: "天",
  day: "天",
  days: "天",
  celsius: "°C",
  fahrenheit: "°F",
  cny: "元",
};

export function fmtUnit(u, isZh) {
  const s = String(u ?? "").trim();
  if (!s) return "";
  const low = s.toLowerCase();
  if (!isZh) return UNIT_NORM[low] || String(u ?? "");
  return UNIT_ZH[low] || s;
}

export function fmtTs(ts, neverLabel = "–", opts = { hour12: false }) {
  if (!ts) return neverLabel;
  const d = new Date(ts * 1000);
  return isNaN(d) ? neverLabel : d.toLocaleString(undefined, opts);
}

const ISO_DT_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;
const ISO_TS_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$/;
const pad2 = (n) => String(n).padStart(2, "0");
const fmtHHMM = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
const sameLocalDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();

export const isIsoTimestamp = (v) => ISO_TS_RE.test(String(v ?? "").trim());

function parseIsoDate(raw) {
  if (typeof raw !== "string") return null;
  const s = raw.trim();
  if (!ISO_DT_RE.test(s)) return null;
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function fmtEventTime(raw, isZh) {
  const d = parseIsoDate(raw);
  if (!d) return "";
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff >= -5 && diff < 60) return isZh ? "刚刚" : "Just now";
  if (diff >= 60 && diff < 3600) {
    const m = Math.floor(diff / 60);
    return isZh ? `${m}分钟前` : `${m}m ago`;
  }
  const now = new Date();
  const hhmm = fmtHHMM(d);
  if (sameLocalDay(d, now)) {
    return isZh ? `今天 ${hhmm}` : `Today ${hhmm}`;
  }
  const mmdd = `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hhmm}`;
  return d.getFullYear() === now.getFullYear() ? mmdd : `${d.getFullYear()}-${mmdd}`;
}

export function fmtLocalFullTime(raw) {
  const d = parseIsoDate(raw);
  if (!d) return "";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${fmtHHMM(d)}:${pad2(d.getSeconds())}`;
}

export function fmtIsoFinishTime(raw, isZh) {
  const d = parseIsoDate(raw);
  if (!d) return "";
  const diffMin = Math.round((d.getTime() - Date.now()) / 60000);
  const hhmm = fmtHHMM(d);
  const datePart = sameLocalDay(d, new Date()) ? hhmm : `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hhmm}`;
  if (diffMin > 0 && diffMin < 24 * 60) {
    const h = Math.floor(diffMin / 60);
    const m = diffMin % 60;
    const rem = isZh
      ? (h > 0 ? `剩余 ${h}小时${m}分` : `剩余 ${m} 分钟`)
      : (h > 0 ? `${h}h ${m}m left` : `${m}m left`);
    return `${datePart} (${rem})`;
  }
  return datePart;
}

export function fmtStep(val, step) {
  if (val == null || val === "" || !Number.isFinite(Number(val))) return String(val ?? "");
  const n = Number(val);
  const m = String(step ?? "").match(/\.(\d+)/);
  const dec = m ? Math.min(4, m[1].length) : (step && !isNaN(Number(step)) ? 0 : -1);
  return dec >= 0 ? n.toFixed(dec) : String(n);
}

export const sliderPct = (v, mn, mx) => {
  const n = ((Number(v) - Number(mn)) / (Number(mx) - Number(mn) || 1)) * 100;
  return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
};

export const sliderStyle = (pct) => {
  const p = Number.isFinite(Number(pct)) ? Math.max(0, Math.min(100, Number(pct))) : 0;
  return `--p:${(p / 100).toFixed(4)};--pct:${p.toFixed(1)}%`;
};

export function rangeSlider({ min, max, step, value, pct, unit = "", mode, cls = "uh-slider", dis = "", attrs = "", escFn = esc }) {
  return `<input class="${cls}" type="range" min="${min}" max="${max}"${step != null ? ` step="${step}"` : ""} value="${escFn(value)}" style="${sliderStyle(pct)}"${dis ? ` ${dis}` : ""} data-preview="1" data-unit="${escFn(unit)}" data-ch="dev_ctl" data-mode="${escFn(mode)}"${attrs ? ` ${attrs}` : ""}>`;
}

export async function copyText(text, panel, toastMsg) {
  const s = String(text ?? "");
  let ok = false;
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(s);
      ok = true;
    }
  } catch {
    ok = false;
  }
  if (!ok && typeof document !== "undefined" && document.body?.appendChild) {
    const ta = document.createElement("textarea");
    ta.value = s;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;opacity:0;pointer-events:none";
    document.body.appendChild(ta);
    ta.select?.();
    try {
      ok = !!document.execCommand?.("copy");
    } catch {
      ok = false;
    }
    ta.remove?.();
  }
  if (ok) panel?._toast?.(toastMsg ?? panel?.t?.copied ?? "");
}

export function openMoreInfo(panel, eid) {
  if (eid && panel && typeof panel.dispatchEvent === "function") {
    panel.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: eid }, bubbles: true, composed: true }));
  }
}

export function lazyDraft(panel, key) {
  const s = (panel._s = panel._s || {});
  return ((s.lazyDraft = s.lazyDraft || {})[key] = s.lazyDraft[key] || {});
}

export function loadingMarkup(icon, label, escFn = esc) {
  return `<div class="empty">${icon("refresh", 40, "spin")}<p>${escFn(label)}</p></div>`;
}

export function ensureStyle(root, attr, css) {
  if (typeof document === "undefined" || !root || !root.querySelector) return;
  if (root.querySelector(`style[${attr}]`)) return;
  const st = document.createElement("style");
  st.setAttribute(attr, "1");
  st.textContent = css;
  root.appendChild(st);
}
