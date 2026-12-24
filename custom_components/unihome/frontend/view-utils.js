// Shared helpers for lazy-loaded panel views.
import { esc } from "./i18n.js";

export { esc };

export const isZhLang = (lang) => !!(lang && String(lang).toLowerCase().startsWith("zh"));

export function pickLocale(table, lang) {
  const l = String(lang || "").trim();
  return (l && (table[l] || table[l.toLowerCase()] || table[l.toLowerCase().split(/[-_]/)[0]])) || table.en;
}

export const fmtMs = (v) => (v == null || v === "" || !Number.isFinite(Number(v)) ? "–" : Number(v) > 0 && Number(v) < 0.1 ? "<0.1" : Number(v) < 10 ? Number(v).toFixed(1) : Math.round(Number(v)));

export const COMMON_STATE_ZH={on:"开启",off:"关闭",open:"打开",closed:"关闭",opening:"正在打开",closing:"正在关闭",unknown:"未知",unavailable:"不可用",idle:"空闲",standby:"待机",playing:"播放中",paused:"已暂停",cleaning:"清扫中",docked:"回充待命",returning:"返回充电座",error:"异常",charging:"充电中",full:"已充满",otaing:"固件升级中",updating:"更新中",busy:"忙碌",ready:"就绪",normal:"正常",none:"无",home:"在家",not_home:"离家",online:"在线",offline:"离线",streaming:"推流中",recording:"录像中",locked:"已上锁",unlocked:"已解锁",disarmed:"已撤防",armed_home:"在家布防",armed_away:"离家布防",armed_night:"夜间布防",armed_vacation:"度假布防",armed_custom_bypass:"自定义布防",arming:"布防倒计时",pending:"触发缓冲",triggered:"告警触发中",inactive:"关机/待命",delayed_start:"预约延时中",delayedstart:"预约延时中",run:"运行中",running:"运行中",pause:"已暂停",action_required:"需人工干预",actionrequired:"需人工干预",finished:"已完成",aborting:"正在终止",washing:"洗涤中",rinsing:"漂洗中",drying:"烘干中",spinning:"脱水中",cooling:"制冷中",heating:"加热中",preheating:"预热中"};

export const APPLIANCE_PROG_ZH={eco50:"节能洗 50°",auto1:"智能洗 35-45°",auto2:"智能洗 45-65°",auto3:"智能洗 65-75°",auto_half_load:"智能半载",intensiv70:"超净强洗 70°",intensive70:"超净强洗 70°",intensiv45:"强洗 45°",intensive45:"强洗 45°",intensiv_power:"强力洗",kurz60:"超快洗 60°",express60:"超快洗 60°",quick65:"快洗 65°",quick45:"快洗 45°",expresssparkle65:"晶亮快洗 65°",glas40:"晶柔洗 40°",glass40:"晶柔洗 40°",glass_care:"玻璃护理",machine_care:"自清洁 70°",machinecare:"自清洁",pre_rinse:"预冲洗",prerinse:"预冲洗",night_wash:"静音夜洗",nightwash:"静音夜洗",magic_daily:"日常洗",magicdaily:"日常洗",steam_fresh:"蒸汽除菌洗",steamfresh:"蒸汽除菌洗",maximum_cleaning:"超净洗",maximumcleaning:"超净洗",quick_d:"智能快洗",quickd:"智能快洗","001":"收藏程序",favorite_001:"收藏程序",favorite001:"收藏程序",mixed_load:"混合洗",normal45:"常规洗 45°",normal65:"常规洗 65°",super60:"超级洗 60°",learning_dishwasher:"智能学习洗",cotton:"棉麻洗",synthetics:"化纤洗",mix:"混合洗",delicates_silk:"轻柔洗",delicate:"轻柔洗",wool:"羊毛洗",quick_wash:"快速洗",bedding:"大件/床品",hygiene:"除菌洗",baby_care:"婴童洗",sportswear:"运动服",shirts:"衬衫",towels:"毛巾",duvet:"羽绒/被褥",allergie_plus:"除敏洗",eco_40_60:"节能 40-60°",cupboard_dry:"即穿烘干",cupboard_dry_plus:"超干即穿",extra_dry:"超干",iron_dry:"微潮熨烫",super15:"超快 15 分钟",super30:"超快 30 分钟",rinse:"单漂洗",spin:"单脱水",drain:"排水",hot_air:"热风烘干",dry:"烘干",espresso:"浓缩咖啡",cappuccino:"卡布奇诺",caffe_latte:"拿铁",latte_macchiato:"拿铁玛奇朵",americano:"美式咖啡",ristretto:"精萃浓缩",hot_water:"热水",warm_milk:"温牛奶",milk_froth:"奶泡"};

export const COMMON_OPTION_ZH={wy:"白光",day:"日光",daylight:"日光",night:"夜灯",night_light:"夜灯",warmth:"温馨",warm:"暖光",warm_white:"暖白",cool:"冷光",cool_white:"冷白",tv:"观影",tv_time:"观影",reading:"阅读",computer:"电脑",office:"办公",leisure:"休闲",hospitality:"会客",entertainment:"娱乐",wakeup:"唤醒",wake_up:"唤醒",dusk:"黄昏",sunset:"日落",sleeping:"睡眠",sleep:"睡眠",bedtime:"就寝",flow:"流光",water_grass:"水草",color:"彩光",no:"无",none:"无",close:"关闭",half:"半亮",full:"全亮",fast:"快闪",slow:"慢闪",ocean:"海洋",romance:"浪漫",party:"派对",fireplace:"壁炉",cozy:"温馨",forest:"森林",pastel_colors:"柔和彩光",focus:"专注",relax:"放松",true_colors:"真彩",plantgrowth:"植物生长",spring:"春意",summer:"夏日",fall:"秋意",deepdive:"深海",jungle:"丛林",mojito:"莫吉托",club:"律动",christmas:"圣诞",halloween:"万圣节",candlelight:"烛光",golden_white:"金白",pulse:"呼吸",steampunk:"蒸汽朋克",rhythm:"节律",smart:"智能",clothes_drying:"干衣",continuous:"连续",basic:"标准",full_speed:"强力",silent:"静音",quiet:"静音",gentle:"轻柔",balanced:"均衡",standard:"标准",strong:"强力",turbo:"强力",boost:"强力",max:"最大",max_plus:"超强",mop_only:"仅拖地",vacuum_only:"仅扫地",vacuum_and_mop:"扫拖同时",mop_after_vacuum:"先扫后拖",deep:"深度",deep_plus:"深度+",custom:"自定义",auto:"自动",manual:"手动",eco:"节能",comfort:"舒适",low:"低",medium:"中",mid:"中",high:"高",mute:"静音",abnormal:"异常",normal:"正常",memory:"断电记忆",toggle:"切换",control:"启用",decontrol:"取消",remote_add:"添加遥控器",no_faults:"无故障",no_fault:"无故障",plug_in_pending_reset:"插件待重置",device_pending_reset:"设备待重置",plug_in_and_device_reset_sync_completed:"重置已同步",enabled:"已启用",disabled:"已禁用",left:"左",right:"右",up:"上",down:"下",center:"中",all:"全部",both:"全部",cold:"冷水",hot:"热水",empty:"空",default:"默认",remember:"断电记忆",power_off:"默认关闭",power_on:"默认开启",always_on:"常亮",always_off:"常灭",normal_switch:"普通开关",wireless_switch:"无线开关",flex_switch:"凌动开关",inching_switch:"点动开关",create_backup:"创建备份中",blocked:"已阻塞",receive_backup:"接收备份中",restore_backup:"恢复备份中"};

const _US_PROG_RE = /^(?:dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|cooking_oven|cooking_common|consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot|b_?s_?h_common)_program_(?:(?:beverage|cleaning|basic)_)?/i;
const _US_ENUM_RE = /^(?:b_?s_?h_common|dishcare_dishwasher|laundry_?care_washer|laundry_?care_dryer|consumer_?products_coffee_?maker|consumer_?products_cleaning_?robot)_enum_?type_(?:operation_state|door_state|program_phase|drying_target|spin_speed|temperature|ambient_light_color|bean_amount|cleaning_mode|fan_level|water_hardness|[a-z]+)_/i;

function _stripEnumPrefix(text) {
  if (text.includes(".") && /^[a-z_][a-z0-9_.]*$/i.test(text)) {
    const parts = text.split(".");
    const rawLeaf = parts[parts.length - 1];
    const leaf = parts.length >= 2 && parts[parts.length - 2].toLowerCase() === "favorite" ? `favorite_${rawLeaf}` : rawLeaf;
    return { leaf, rawLeaf, hadDot: true, hadUs: false };
  }
  for (const rx of [_US_PROG_RE, _US_ENUM_RE]) {
    const stripped = text.replace(rx, "");
    if (stripped !== text && stripped) return { leaf: stripped, rawLeaf: stripped, hadDot: false, hadUs: true };
  }
  return { leaf: text, rawLeaf: text, hadDot: false, hadUs: false };
}

const _normLeaf = (leaf) => {
  const norm = leaf.toLowerCase().replace(/[-\s]+/g, "_");
  return [norm, norm.replace(/_/g, "")];
};

const _lookupFrom = (dict, norm, compact) => dict[norm] || dict[compact] || "";

const _PAT_ZH = [
  [/^(\d+)\s*seconds?$/i, (m) => `${m[1]} 秒`],
  [/^(\d+)\s*minutes?$/i, (m) => `${m[1]} 分钟`],
  [/^(\d+)\s*hours?$/i, (m) => `${m[1]} 小时`],
  [/^level\s*(\d+)$/i, (m) => `${m[1]} 档`],
  [/^position\s*(\d+)$/i, (m) => `位置 ${m[1]}`],
  [/^u(\d+)$/i, (m) => `自定义 ${m[1]}`],
  [/^favorite[_\s]*0*(\d+)$/i, (m) => (Number(m[1]) === 1 ? "收藏程序" : `收藏程序 ${Number(m[1])}`)],
  [/^map[_\s]*(\d+)$/i, (m) => `地图 ${m[1]}`],
];

function _fmtPatternZh(leaf) {
  for (const [rx, fn] of _PAT_ZH) {
    const m = leaf.match(rx);
    if (m) return fn(m);
  }
  return "";
}

const _titleLeaf = (leaf) => leaf.replace(/_/g, " ").replace(/\b[a-z]/g, (c) => c.toUpperCase());

export function fmtApplianceState(raw, isZh) {
  if (raw == null) return "";
  const text = String(raw).trim();
  if (!text) return "";
  const { leaf, rawLeaf, hadDot, hadUs } = _stripEnumPrefix(text);
  if (isZh) {
    const [n, c] = _normLeaf(leaf);
    const zh = _lookupFrom(COMMON_STATE_ZH, n, c) || _lookupFrom(APPLIANCE_PROG_ZH, n, c);
    if (zh) return zh;
  }
  return hadUs ? _titleLeaf(leaf) : (hadDot ? rawLeaf : text);
}

export function fmtOptionLabel(raw, isZh, extraLabels = null) {
  if (raw == null) return "";
  const text = String(raw).trim();
  if (!text) return "";
  const { leaf, rawLeaf, hadDot, hadUs } = _stripEnumPrefix(text);
  if (isZh) {
    const [n, c] = _normLeaf(leaf);
    const zh = _lookupFrom(COMMON_STATE_ZH, n, c) || _lookupFrom(APPLIANCE_PROG_ZH, n, c) || _lookupFrom(COMMON_OPTION_ZH, n, c) || _fmtPatternZh(leaf);
    if (zh) return zh;
    if (extraLabels && typeof extraLabels[text] === "string" && extraLabels[text]) return extraLabels[text];
  }
  return hadUs ? _titleLeaf(leaf) : (hadDot ? rawLeaf : text);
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
  if (!panel?._dc && panel?.isConnected !== false) panel._render?.();
  try {
    return await fn();
  } finally {
    panel._busy?.delete(key);
    if (!panel?._dc && panel?.isConnected !== false) panel._render?.();
  }
}

export function swRow(attrs, checked, label, escFn = esc) {
  return `<label class="tog-row"><input type="checkbox" role="switch" class="sw" ${attrs}${checked ? " checked" : ""}><span>${escFn(label)}</span></label>`;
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
  min: "分钟", mins: "分钟", minute: "分钟", minutes: "分钟",
  s: "秒", sec: "秒", secs: "秒", second: "秒", seconds: "秒",
  h: "小时", hr: "小时", hrs: "小时", hour: "小时", hours: "小时",
  d: "天", day: "天", days: "天", celsius: "°C", fahrenheit: "°F", cny: "元",
};

export function fmtUnit(u, isZh) {
  const s = String(u ?? "").trim();
  if (!s) return "";
  const low = s.toLowerCase();
  if (!isZh) return UNIT_NORM[low] || String(u ?? "");
  return UNIT_ZH[low] || s;
}

export function fmtUptime(sec, isZh = false) {
  if (sec == null || sec === "") return "–";
  const s = Number(sec);
  if (!Number.isFinite(s)) return String(sec);
  const total = Math.max(0, Math.round(s));
  if (total >= 86400) {
    const d = Math.floor(total / 86400), h = Math.floor((total % 86400) / 3600);
    return isZh ? (h ? `${d}天 ${h}小时` : `${d}天`) : (h ? `${d}d ${h}h` : `${d}d`);
  }
  if (total >= 3600) {
    const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60);
    return isZh ? (m ? `${h}小时 ${m}分` : `${h}小时`) : (m ? `${h}h ${m}m` : `${h}h`);
  }
  if (total >= 60) {
    const m = Math.floor(total / 60), r = total % 60;
    return isZh ? (r ? `${m}分 ${r}秒` : `${m}分钟`) : (r ? `${m}m ${r}s` : `${m}m`);
  }
  return isZh ? `${total}秒` : `${total}s`;
}

export function fmtBytes(bytes) {
  if (bytes == null || bytes === "") return null;
  const n = Number(bytes), a = Math.abs(n);
  if (!Number.isFinite(n) || a < 1024) return null;
  if (a >= 1073741824) return { val: (n / 1073741824).toFixed(2), unit: "GB" };
  if (a >= 1048576) return { val: (n / 1048576).toFixed(1), unit: "MB" };
  return { val: (n / 1024).toFixed(1), unit: "KB" };
}

const _SEC_UNIT_RE = /^(?:s|sec|secs|second|seconds|秒)$/i;
const _BYTE_UNIT_RE = /^(?:b|bytes?)$/i;

export function fmtScaledValUnit(rawVal, rawUnit, ent, isZh) {
  if (!hasValState(rawVal)) return null;
  const n = Number(rawVal);
  if (!Number.isFinite(n)) return null;
  const u = String(rawUnit ?? "").trim();
  if (_BYTE_UNIT_RE.test(u)) return fmtBytes(n);
  if (u.toLowerCase() === "b/s" && Math.abs(n) >= 1024) {
    const mb = Math.abs(n) >= 1048576;
    return { val: (n / (mb ? 1048576 : 1024)).toFixed(1), unit: mb ? "MB/s" : "KB/s" };
  }
  if (
    _SEC_UNIT_RE.test(u)
    && n >= 60
    && (ent?.device_class === "duration" || /\buptime\b|runtime|运行时间|开机时长/i.test(`${ent?.key || ""} ${ent?.entity_id || ""} ${ent?.name || ""}`))
  ) {
    return { val: fmtUptime(n, isZh), unit: "" };
  }
  return null;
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

export function safeNum(v, fallback = 0) {
  if (v === "" || v === null || v === undefined || typeof v === "boolean") return fallback;
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
}

const _CTRL_CHAR_RE = /[\x00-\x1f\x7f]/;

export function safeHrefUrl(raw) {
  const s = String(raw ?? "").trim();
  if (!s || _CTRL_CHAR_RE.test(s)) return "";
  return /^https?:\/\//i.test(s) ? s : "";
}

export function safeImgSrc(raw) {
  const s = String(raw ?? "").trim();
  if (!s || _CTRL_CHAR_RE.test(s)) return "";
  if (s.startsWith("/") && !s.startsWith("//") && !s.startsWith("/\\")) return s;
  if (/^https?:\/\//i.test(s)) return s;
  if (/^data:image\/(?:png|jpeg|jpg|gif|webp|bmp)(?:;charset=[a-z0-9_-]+)?;base64,[a-z0-9+/=\s]+$/i.test(s)) return s;
  return "";
}

export function rangeSlider({ min, max, step, value, pct, unit = "", mode, cls = "uh-slider", dis = "", attrs = "", escFn = esc }) {
  const sMin = safeNum(min, 0);
  const sMax = safeNum(max, sMin + 100);
  const sStep = step != null && step !== "" ? (step === "any" ? "any" : safeNum(step, 1)) : null;
  const sVal = safeNum(value, sMin);
  const sCls = String(cls || "uh-slider").replace(/[^a-zA-Z0-9 _-]/g, "").trim() || "uh-slider";
  return `<input class="${escFn(sCls)}" type="range" min="${sMin}" max="${sMax}"${sStep != null ? ` step="${sStep}"` : ""} value="${sVal}" style="${sliderStyle(pct)}"${dis ? ` ${dis}` : ""} data-preview="1" data-unit="${escFn(unit)}" data-ch="dev_ctl" data-mode="${escFn(mode)}"${attrs ? ` ${attrs}` : ""}>`;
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
  const openDlg =
    panel?._dlg?.open ? panel._dlg
    : panel?.shadowRoot?.querySelector?.("dialog[open]")
    || (typeof document !== "undefined" ? document.querySelector?.("dialog[open]") : null);
  const host = (openDlg && typeof openDlg.appendChild === "function" ? openDlg : null)
    || (typeof document !== "undefined" ? document.body : null);
  if (!ok && host && typeof document !== "undefined" && typeof document.createElement === "function") {
    const ta = document.createElement("textarea");
    ta.value = s;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none";
    host.appendChild(ta);
    ta.focus?.({ preventScroll: true });
    ta.select?.();
    ta.setSelectionRange?.(0, s.length);
    try {
      ok = !!document.execCommand?.("copy");
    } catch {
      ok = false;
    }
    ta.remove?.();
  }
  if (!ok && s && typeof window !== "undefined" && typeof window.prompt === "function") {
    const isZh = isZhLang(panel?._effLang?.() ?? panel?.lang ?? panel?._hass?.language);
    window.prompt(
      isZh ? "当前浏览器限制自动复制，请手动复制以下内容：" : "Browser blocked automatic copy; copy manually:",
      s,
    );
    return false;
  }
  if (ok) panel?._toast?.(toastMsg ?? panel?.t?.copied ?? "");
  return ok;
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

export function useCss(panel, attr, css) {
  const sr = panel?.shadowRoot;
  ensureStyle(sr, attr, css);
  return sr ? "" : `<style>${css}</style>`;
}

export function safeSvgImg(rawSvg, alt = "", escFn = esc, cls = "sc-qr-img") {
  let s = typeof rawSvg === "string" ? rawSvg.trim() : "";
  if (s.startsWith("<?xml")) {
    const end = s.indexOf("?>");
    if (end < 0) return "";
    s = s.slice(end + 2).trimStart();
  }
  if (!s.startsWith("<svg")) return "";
  return `<img src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(s)}" alt="${escFn(alt)}"${cls ? ` class="${escFn(cls)}"` : ""}>`;
}
export { safeSvgImg as _safeSvgImg };

export function fmtRelTime(tsMs, isZh, justNowZh = "刚刚") {
  if (!tsMs || !Number.isFinite(tsMs)) return "";
  const sec = Math.max(0, Math.round((Date.now() - tsMs) / 1000));
  if (sec < 60) return isZh ? justNowZh : "Just now";
  const mins = Math.round(sec / 60);
  if (mins < 60) return isZh ? `${mins} 分钟前` : `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 48) return isZh ? `${hrs} 小时前` : `${hrs}h ago`;
  const days = Math.round(hrs / 24);
  return isZh ? `${days} 天前` : `${days}d ago`;
}

export function applyRouterBleRows(panel, r, draft = null) {
  const s = panel?._s;
  if (!r || !Array.isArray(r.router_ble_proxies) || !s) return;
  const rows = r.router_ble_proxies;
  s.routerBleProxies = rows;
  (s.status ||= {}).router_ble_proxies = rows;
  if (s.eco?.mesh_pool) s.eco.mesh_pool.router_ble_proxies = rows;
  if (draft) draft.router_ble_proxies = rows;
}

export async function handleRouterBleAction({ fn, ds = {}, panel, WS, draft, mod = "root", busyKey = "router_ble", onRestoreToast = null }) {
  const s = panel._s;
  const isZh = !!panel._zh;
  const d = draft || lazyDraft(panel, mod);
  const clearDraft = () => {
    for (const k of ["rb_edit_pid", "rb_host", "rb_port", "rb_user", "rb_pass", "rb_has_pass", "rb_key_path", "rb_name", "rb_room", "rb_enabled", "rb_control", "rb_show_pwd", "rb_probe_res"]) {
      delete d[k];
    }
    if (mod === "root") s.rbProbe = null;
  };
  if (fn === "rb_pwd_vis") {
    d.rb_show_pwd = !d.rb_show_pwd;
    panel._render?.(1);
    return;
  }
  if (fn === "rb_cancel_edit") {
    clearDraft();
    panel._render?.(1);
    return;
  }
  if (fn === "rb_edit") {
    const list = Array.isArray(d.router_ble_proxies)
      ? d.router_ble_proxies
      : (Array.isArray(s.routerBleProxies) ? s.routerBleProxies : (Array.isArray(s.status?.router_ble_proxies) ? s.status.router_ble_proxies : []));
    const row = list.find((x) => String(x.proxy_id || x.host || "") === String(ds.pid || "")) || {};
    d.rb_edit_pid = String(ds.pid || row.proxy_id || "");
    d.rb_host = String(row.host || ds.host || "");
    d.rb_port = row.port ?? ds.port ?? 22;
    d.rb_user = String(row.user || ds.user || "root");
    d.rb_pass = "";
    d.rb_has_pass = !!row.has_password;
    d.rb_key_path = String(row.key_path || "");
    d.rb_name = String(row.name || "");
    d.rb_room = String(row.room || "");
    d.rb_enabled = row.enabled !== false;
    d.rb_control = row.control_enabled !== false;
    d.rb_show_pwd = false;
    if (mod === "root") s.rbProbe = null;
    else d.rb_probe_res = null;
    panel._render?.(1);
    return;
  }
  const esphomeCmd = (WS && WS.ESPHOME_ACTION) || "unihome/esphome_action";
  const work = async () => {
    if (fn === "rb_probe" || fn === "rb_test") {
      const host = fn === "rb_test" ? String(ds.host || "") : String(d.rb_host || "").trim();
      if (!host) return;
      const port = parseInt(fn === "rb_test" ? (ds.port || 22) : (d.rb_port ?? 22), 10) || 22;
      const payload = {
        action: "probe_router_ble",
        host,
        port,
        user: fn === "rb_test" ? String(ds.user || "root") : (String(d.rb_user || "root").trim() || "root"),
      };
      if (fn === "rb_test" && ds.pid) payload.proxy_id = ds.pid;
      if (fn === "rb_probe") {
        if (d.rb_edit_pid) payload.proxy_id = String(d.rb_edit_pid);
        if (d.rb_pass) payload.password = String(d.rb_pass);
        if (String(d.rb_key_path || "").trim()) payload.key_path = String(d.rb_key_path).trim();
      }
      const res = await panel._ws(esphomeCmd, payload);
      if (mod === "root") s.rbProbe = res;
      else d.rb_probe_res = res;
    } else if (fn === "rb_save") {
      const host = String(d.rb_host || "").trim();
      if (!host) return;
      const port = parseInt(d.rb_port !== undefined ? d.rb_port : 22, 10) || 22;
      const payload = {
        action: "save_router_ble",
        host,
        port,
        user: String(d.rb_user || "root").trim() || "root",
        enabled: d.rb_enabled !== undefined ? !!d.rb_enabled : true,
        control_enabled: d.rb_control !== undefined ? !!d.rb_control : true,
      };
      if (d.rb_edit_pid) payload.proxy_id = String(d.rb_edit_pid);
      if (d.rb_pass) payload.password = String(d.rb_pass);
      if (String(d.rb_key_path || "").trim()) payload.key_path = String(d.rb_key_path).trim();
      if (String(d.rb_name || "").trim()) payload.name = String(d.rb_name).trim();
      if (String(d.rb_room || "").trim()) payload.room = String(d.rb_room).trim();
      const r = await panel._ws(esphomeCmd, payload);
      applyRouterBleRows(panel, r, mod === "ecosystems" ? d : null);
      clearDraft();
      panel._toast?.(panel.t?.saved);
    } else if (fn === "rb_toggle_listen" || fn === "rb_toggle_control") {
      const payload = {
        action: "save_router_ble",
        proxy_id: String(ds.pid || ""),
        host: String(ds.host || ""),
      };
      if (fn === "rb_toggle_listen") payload.enabled = ds.next === "1";
      else payload.control_enabled = ds.next === "1";
      const r = await panel._ws(esphomeCmd, payload);
      applyRouterBleRows(panel, r, mod === "ecosystems" ? d : null);
      panel._toast?.(panel.t?.saved);
    } else if (fn === "rb_restore") {
      const r = await panel._ws(esphomeCmd, { action: "restore_router_ble", proxy_id: ds.pid || "", host: ds.host || "" });
      applyRouterBleRows(panel, r, mod === "ecosystems" ? d : null);
      const msg = onRestoreToast
        ? onRestoreToast(r)
        : (isZh ? (r?.ok ? "已恢复路由器原厂 miio_bt" : (r?.error || panel.t?.error)) : (r?.ok ? "Restored stock miio_bt" : (r?.error || panel.t?.error)));
      panel._toast?.(msg);
    } else if (fn === "rb_remove") {
      const r = await panel._ws(esphomeCmd, { action: "remove_router_ble", proxy_id: ds.pid || "", host: ds.host || "" });
      applyRouterBleRows(panel, r, mod === "ecosystems" ? d : null);
      if (d.rb_edit_pid && String(d.rb_edit_pid) === String(ds.pid || "")) clearDraft();
      panel._toast?.(panel.t?.saved);
    }
  };
  if (typeof panel._withBusy === "function" && busyKey === "router_ble") {
    try {
      await panel._withBusy(busyKey, work);
    } finally {
      panel._render?.(1);
    }
    return;
  }
  return busyCall(panel, busyKey, work);
}

export function ensureStyle(root, attr, css) {
  if (typeof document === "undefined" || !root || !root.querySelector || typeof root.appendChild !== "function") return;
  if (root.querySelector(`style[${attr}]`)) return;
  const st = document.createElement("style");
  st.setAttribute(attr, "1");
  st.textContent = css;
  root.appendChild(st);
}

export { syncHaWebRtcVideo, setHaWebRtcMuted, stopHaWebRtc, stopAllHaWebRtc, startHaWebRtc } from "./view-webrtc.js";

export const NO_AUTO = 'autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"';

export function fmtFloat(v) {
  if (typeof v !== "number" || !Number.isFinite(v) || Number.isInteger(v)) return v;
  const r = Math.round(v * 1000) / 1000;
  return Math.abs(v - r) < 1e-6 ? r : Number(v.toFixed(2));
}

export function dotPill(txt, cls = "") {
  return `<span class="pill ${cls}"><span class="dot" aria-hidden="true"></span>${txt}</span>`;
}

export const draftOr = (d, k, fb = "") => (d[k] !== undefined ? d[k] : (fb ?? ""));

export function bannerHtml(icon, kind, html, { style = "", cls = "", title = "", size = 16, ic = "" } = {}) {
  const k = kind === "ok" || kind === "err" || kind === "warn" ? kind : "";
  const iconName = ic || ({ ok: "check", err: "alert-circle-outline", warn: "alert-outline" }[k] || "information-outline");
  const safeTitle = title ? String(title).replace(/&(?!(?:amp|lt|gt|quot|#39|#x27);)|[<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])) : "";
  return `<div class="banner${k ? ` ${k}` : ""}"${style ? ` style="${style}"` : ""}>${icon(iconName, size)}<div${cls ? ` class="${cls}"` : ""}${safeTitle ? ` title="${safeTitle}"` : ""}>${html}</div></div>`;
}

export function fieldHtml(label, ctrl, cls = "") {
  return `<label class="field${cls ? ` ${cls}` : ""}"><span>${label}</span>${ctrl}</label>`;
}

export function detailsBox(cls, bind, open, summaryHtml, bodyHtml, style = "") {
  return `<details class="${cls}"${style ? ` style="${style}"` : ""}${bind ? ` data-bind="${bind}"` : ""}${open ? " open" : ""}><summary>${summaryHtml}</summary><div class="${cls}-body">${bodyHtml}</div></details>`;
}

export function detailsCss(cls, extra = "") {
  return `.${cls}{margin-top:12px;border:1px solid var(--uh-div);border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 28%,var(--uh-s1))${extra}}.${cls}>summary{list-style:none;display:flex;align-items:center;gap:8px;padding:10px 12px;cursor:pointer;font-size:13.5px;font-weight:600}.${cls}>summary::-webkit-details-marker{display:none}.${cls}>summary .chev{transition:rotate .2s}.${cls}[open]>summary .chev{rotate:180deg}.${cls}-body{padding:0 12px 12px;border-top:1px solid var(--uh-div)}details.${cls}::details-content{interpolate-size:allow-keywords;overflow:clip;contain:layout}details.${cls}:not([open])::details-content{block-size:0}@media(prefers-reduced-motion:no-preference){details.${cls}::details-content{transition:block-size,content-visibility,display;transition-duration:.25s;transition-timing-function:ease-in-out;transition-behavior:allow-discrete}}`;
}


let _CLIP_CACHE_VER = 1;

export function getClipCacheVersion() {
  return _CLIP_CACHE_VER;
}

export function bumpClipCacheVersion() {
  _CLIP_CACHE_VER += 1;
  return _CLIP_CACHE_VER;
}

export function safeClipUrl(raw) {
  const s = String(raw ?? "").trim();
  if (!s || s.includes("..")) return "";
  return /^\/api\/unihome\/video\/clip\/[A-Za-z0-9._-]+\/\d{8}_\d{6}_[A-Za-z0-9_-]+\.(?:mp4|jpg)(?:\?authSig=[^\s"'<>]+)?$/.test(s) ? s : "";
}

export function clipAuthSigExpMs(url) {
  const s = String(url ?? "").trim();
  const m = /[?&]authSig=([^&#]+)/.exec(s);
  if (!m) return null;
  try {
    const token = decodeURIComponent(m[1]);
    const parts = token.split(".");
    if (parts.length < 2 || !parts[1]) return 0;
    let b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    while (b64.length % 4) b64 += "=";
    const payload = JSON.parse(atob(b64));
    const exp = Number(payload?.exp);
    return Number.isFinite(exp) && exp > 0 ? exp * 1000 : 0;
  } catch {
    return 0;
  }
}

export function isClipUrlFresh(url, skewMs = 60_000) {
  if (!safeClipUrl(url)) return false;
  const expMs = clipAuthSigExpMs(url);
  if (expMs === null) return true;
  if (expMs <= 0) return false;
  return (expMs - Date.now()) > skewMs;
}

export function areClipUrlsFresh(clips, skewMs = 60_000) {
  if (!Array.isArray(clips)) return false;
  for (const c of clips) {
    if (!c) continue;
    if (c.thumb_url && !isClipUrlFresh(c.thumb_url, skewMs)) return false;
    if (c.url && !isClipUrlFresh(c.url, skewMs)) return false;
  }
  return true;
}

export function fmtClipBytes(bytes) {
  const n = Number(bytes || 0);
  if (!Number.isFinite(n) || n <= 0) return "0 MB";
  if (n >= 1024 * 1024 * 1024) return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

export function fmtClipTime(ms) {
  const n = Number(ms || 0);
  if (!Number.isFinite(n) || n <= 0) return "–";
  const d = new Date(n);
  if (Number.isNaN(d.getTime())) return "–";
  const p = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export function fmtClipDuration(sec, isZh = false) {
  const v = Number(sec || 0);
  if (!Number.isFinite(v) || v <= 0) return "";
  const s = Math.round(v * 10) / 10;
  if (s >= 60) {
    const m = Math.floor(s / 60);
    const rem = Math.round(s % 60);
    return isZh ? `${m}分${rem ? `${rem}秒` : ""}` : `${m}m${rem ? ` ${rem}s` : ""}`;
  }
  return isZh ? `${s}秒` : `${s}s`;
}

const _CLIP_EV_ZH = {
  "pass:stay": "经过/停留",
  pass: "有人经过",
  stay: "门前逗留",
  motion: "移动侦测",
  doorbell: "按铃",
  bell: "按铃",
  ring: "按铃",
  face: "人脸识别",
  pet: "宠物",
  package: "包裹",
  babycry: "婴儿啼哭",
  event: "事件录像",
};

const _CLIP_EV_EN = {
  "pass:stay": "Pass & Stay",
  pass: "Passerby",
  stay: "Loitering",
  motion: "Motion",
  doorbell: "Doorbell",
  bell: "Doorbell",
  ring: "Doorbell",
  face: "Face",
  pet: "Pet",
  package: "Package",
  babycry: "Baby Cry",
  event: "Event",
};

export function fmtClipEventType(evType, isZh = false) {
  const raw = String(evType || "").trim();
  const dict = isZh ? _CLIP_EV_ZH : _CLIP_EV_EN;
  if (!raw) return dict.event;
  const low = raw.toLowerCase();
  if (dict[low]) return dict[low];
  if (raw.includes(":")) {
    const parts = raw.split(":").map((p) => dict[p.trim().toLowerCase()] || p.trim()).filter(Boolean);
    if (parts.length) return parts.join(isZh ? "/" : " & ");
  }
  return raw;
}

export function arcDraftKey(did) {
  return String(did || "").replace(/[^A-Za-z0-9-]/g, (c) => `_${c.charCodeAt(0).toString(16)}_`);
}

export function openCameraArchive(panel, WS, opts = {}) {
  const s = (panel._s ||= {});
  const ecoD = lazyDraft(panel, "ecosystems");
  const activeDid = (opts && typeof opts === "object" && opts.did) ? String(opts.did).trim() : "";
  const wantTab = opts && typeof opts === "object" && opts.tab ? String(opts.tab) : (activeDid ? "clips" : (ecoD.vid_arc_tab || "clips"));
  s.ecoTab = "cameras";
  ecoD.vid_archive_open = true;
  ecoD.vid_arc_tab = wantTab === "settings" ? "settings" : "clips";
  ecoD.vid_arc_filter_did = activeDid;
  delete ecoD.vid_arc_err;
  panel._go("ecosystems");
  if (ecoD.vid_arc_playing && !isClipUrlFresh(ecoD.vid_arc_playing)) {
    delete ecoD.vid_arc_playing; delete ecoD.vid_arc_poster; delete ecoD.vid_arc_play_title;
  }
  const curVer = getClipCacheVersion();
  const clipsFresh = areClipUrlsFresh(ecoD.vid_arc_clips);
  const needRefresh = !Array.isArray(ecoD.vid_arc_clips) || !clipsFresh || ecoD.vid_arc_loaded_did !== activeDid || ecoD.vid_arc_loaded_ver !== curVer;
  if (needRefresh && typeof panel._ws === "function") {
    if (!clipsFresh || ecoD.vid_arc_loaded_did !== activeDid) ecoD.vid_arc_clips = null;
    const cmd = WS?.ECOSYSTEM_ACTION || "unihome/ecosystem_action";
    const load = async () => {
      try {
        const cfg = { limit: 60 };
        if (activeDid) cfg.filter_did = activeDid;
        const r = await panel._ws(cmd, { protocol: "video", action: "archive_list", config: cfg });
        ecoD.vid_arc_clips = r && Array.isArray(r.clips) ? r.clips : [];
        ecoD.vid_arc_loaded_did = activeDid;
        ecoD.vid_arc_loaded_ver = getClipCacheVersion();
      } catch (err) {
        ecoD.vid_arc_clips = [];
        ecoD.vid_arc_err = String(err?.message || err || "");
      }
      panel._render?.();
    };
    if (typeof panel._withBusy === "function") panel._withBusy("vid:vid_arc_list", load);
    else load();
  }
}

export function groupBy(items, keyFn) {
  if (typeof Object.groupBy === "function") return Object.groupBy(items, keyFn);
  const out = Object.create(null);
  let i = 0;
  for (const it of items || []) {
    const k = keyFn(it, i++);
    (out[k] ||= []).push(it);
  }
  return out;
}
