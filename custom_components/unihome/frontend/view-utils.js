// Shared helpers for lazy-loaded panel views.
import { esc } from "./i18n.js";

export { esc };

export const isZhLang = (lang) => !!(lang && String(lang).toLowerCase().startsWith("zh"));

export function pickLocale(table, lang) {
  const l = String(lang || "").trim();
  return (l && (table[l] || table[l.toLowerCase()] || table[l.toLowerCase().split(/[-_]/)[0]])) || table.en;
}

export const fmtMs = (v) => (v == null || v === "" || !Number.isFinite(Number(v)) ? "–" : Number(v) < 10 ? Number(v).toFixed(1) : Math.round(Number(v)));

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
  intensiv70: "超净强洗 70°",
  intensive70: "超净强洗 70°",
  kurz60: "超快洗 60°",
  quick65: "快洗 65°",
  quick45: "快洗 45°",
  expresssparkle65: "晶亮快洗 65°",
  glas40: "晶柔洗 40°",
  glass40: "晶柔洗 40°",
  machine_care: "自清洁 70°",
  machinecare: "自清洁",
  pre_rinse: "预冲洗",
  prerinse: "预冲洗",
  night_wash: "静音夜洗",
  nightwash: "静音夜洗",
  quick65: "强快洗 65°",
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
  cotton: "棉麻洗",
  synthetics: "化纤洗",
  mix: "混合洗",
  delicates_silk: "轻柔洗",
  wool: "羊毛洗",
  super15: "超快 15 分钟",
  super30: "超快 30 分钟",
  rinse: "单漂洗",
  spin: "单脱水",
  drain: "排水",
  hot_air: "热风烘干",
  dry: "烘干",
};

export function fmtApplianceState(raw, isZh) {
  if (raw == null) return "";
  const text = String(raw).trim();
  if (!text) return "";
  const leaf = text.includes(".") && /^[a-z_][a-z0-9_.]*$/i.test(text) ? text.slice(text.lastIndexOf(".") + 1) : text;
  if (!isZh) return leaf;
  const norm = leaf.toLowerCase().replace(/[-\s]+/g, "_");
  const compact = norm.replace(/_/g, "");
  return (
    COMMON_STATE_ZH[norm]
    || COMMON_STATE_ZH[compact]
    || APPLIANCE_PROG_ZH[norm]
    || APPLIANCE_PROG_ZH[compact]
    || leaf
  );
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
