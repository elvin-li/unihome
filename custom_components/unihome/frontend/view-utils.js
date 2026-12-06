// Shared helpers for lazy-loaded panel views.
import { esc } from "./i18n.js";

export { esc };

export const isZhLang = (lang) => !!(lang && String(lang).toLowerCase().startsWith("zh"));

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
