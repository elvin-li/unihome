// Lazy-loaded State Grid (95598), CSG, and Energy integration view.
import { busyCall, esc as _esc, fmtTs, hasValState, isZhLang, lazyDraft, loadingMarkup, openMoreInfo, opt, pickLocale, safeImgSrc, swRow, useCss } from "./view-utils.js";

const L = {
  zh: {
    title: "电网电费 · 能源面板直连",
    hint_sgcc: "集成国家电网 95598 纯 HTTP 登录（每日限额防锁号）、峰谷/阶梯电价与 HA 能源长期统计。验证码/短信浏览器兜底保留在外部脚本。",
    hint_csg: "集成中国南方电网（广东、广西、云南、贵州、海南五省区），支持南网在线/微信/支付宝扫码、短信验证码或 x-auth-token 登录。",
    prov_sgcc: "国家电网 (95598)",
    prov_csg: "南方电网 (粤桂云贵琼)",
    enabled: "启用定时同步",
    account: "95598 手机号/账号",
    password: "密码（网页通道备用，留空保留已存）",
    sgcc_code: "短信验证码（推荐 App 通道，免 RK1003 滑块）",
    sgcc_app_saved: "App 短信已登录",
    sgcc_sess: "浏览器会话导入（遇到 RK1003 验证码时选填，留空保留已存）",
    sess_saved: "会话已导入",
    sgcc_sess_ph: '{"token":"...","keyCode":"..."}',
    csg_phone: "南网注册手机号",
    csg_code: "短信验证码",
    csg_send: "发送验证码",
    csg_sms_login: "短信登录",
    csg_qr_chan: "扫码方式",
    csg_qr_app: "南网在线 App",
    csg_qr_wx: "微信",
    csg_qr_ali: "支付宝",
    csg_qr_gen: "生成登录二维码",
    csg_qr_poll: "检查扫码结果",
    csg_qr_wait: "请用对应 App 扫描下方二维码后点击「检查扫码结果」",
    csg_qr_pending: "尚未完成扫码确认",
    csg_tok: "x-auth-token（可选，留空保留已存）",
    tok_saved: "已登录",
    tariff: "电价方案",
    t_auto: "自动匹配",
    t_res: "福建居民·峰谷阶梯",
    t_ev: "福建充电桩·峰谷",
    t_gd_s: "广东居民·夏季(5-10月)",
    t_gd_w: "广东居民·非夏季(11-4月)",
    t_sz_s: "深圳居民·夏季(5-10月)",
    t_sz_w: "深圳居民·非夏季(11-4月)",
    t_zj: "浙江居民·峰谷阶梯(年)",
    t_js: "江苏居民·峰谷阶梯(年)",
    t_sh: "上海居民·峰谷阶梯(年)",
    t_bj: "北京居民·峰谷阶梯(年)",
    t_sd: "山东居民·峰谷阶梯(年)",
    t_ah: "安徽居民·峰谷阶梯(年)",
    t_hb: "湖北居民·峰谷阶梯(年)",
    t_hn: "湖南居民·峰谷阶梯(月)",
    t_sc: "四川居民·峰谷阶梯(月)",
    t_he: "河北居民·峰谷阶梯(年)",
    t_ha: "河南居民·峰谷阶梯(年)",
    year_kwh: "本年累计",
    tou_prices: "峰谷电价",
    fresh: "缓存新鲜度(小时)",
    save: "保存配置",
    sync: "立即同步",
    balance: "账户余额",
    month_kwh: "本月用电",
    month_cost: "本月估算电费",
    projected: "预计整月",
    tier: "当前阶梯",
    last_day: "最近日用电",
    last_day_cost: "昨日电费",
    est_badge: "预计",
    budget: "今日登录额度",
    last_sync: "上次同步",
    no_accts: "暂无已同步户号。配置账号密码或完成南网登录后点击「立即同步」，数据将直接写入 HA 能源面板。",
    stat_ids: "能源统计源",
    ha_sensors: "HA 历史传感器",
    loading: "加载中…",
    never_sync: "尚未同步",
    st_auto: "自动同步",
    st_manual: "手动同步",
    st_cached: "缓存有效",
    st_cooldown: "冷却保护中",
    pwd_saved: "已存",
    acct_more: "电价与实体详情",
    cfg_more: "账号与电价设置",
  },
  en: {
    title: "Utility Grid & Energy",
    hint_sgcc: "In-process State Grid (95598) HTTP client with daily login budget, tiered/TOU billing, and native HA Energy statistics.",
    hint_csg: "China Southern Power Grid (GD/GX/YN/GZ/HI) with QR scan, SMS verification login, or x-auth-token session sync.",
    prov_sgcc: "State Grid (95598)",
    prov_csg: "Southern Grid (CSG)",
    enabled: "Auto sync",
    account: "95598 Mobile / Account",
    password: "Password (web fallback; blank keeps saved)",
    sgcc_code: "SMS OTP Code (App 3.2.5 channel, avoids RK1003 captcha)",
    sgcc_app_saved: "App SMS logged in",
    sgcc_sess: "Browser Session Import (optional for RK1003 verification; blank keeps saved)",
    sess_saved: "Session imported",
    sgcc_sess_ph: '{"token":"...","keyCode":"..."}',
    csg_phone: "CSG Mobile Phone",
    csg_code: "SMS Code",
    csg_send: "Send SMS",
    csg_sms_login: "Login with SMS",
    csg_qr_chan: "QR Channel",
    csg_qr_app: "CSG App",
    csg_qr_wx: "WeChat",
    csg_qr_ali: "Alipay",
    csg_qr_gen: "Generate QR Code",
    csg_qr_poll: "Check QR Status",
    csg_qr_wait: "Scan the QR code below, then click Check QR Status.",
    csg_qr_pending: "QR scan not confirmed yet",
    csg_tok: "x-auth-token (optional, blank keeps saved)",
    tok_saved: "Logged in",
    tariff: "Tariff preset",
    t_auto: "Auto detect",
    t_res: "Fujian Resident Tier+TOU",
    t_ev: "Fujian EV Charger TOU",
    t_gd_s: "Guangdong Summer (May-Oct)",
    t_gd_w: "Guangdong Non-Summer (Nov-Apr)",
    t_sz_s: "Shenzhen Summer (May-Oct)",
    t_sz_w: "Shenzhen Non-Summer (Nov-Apr)",
    t_zj: "Zhejiang Resident Tier+TOU",
    t_js: "Jiangsu Resident Tier+TOU",
    t_sh: "Shanghai Resident Tier+TOU",
    t_bj: "Beijing Resident Tier+TOU",
    t_sd: "Shandong Resident Tier+TOU",
    t_ah: "Anhui Resident Tier+TOU",
    t_hb: "Hubei Resident Tier+TOU",
    t_hn: "Hunan Resident Tier+TOU",
    t_sc: "Sichuan Resident Tier+TOU",
    t_he: "Hebei Resident Tier+TOU",
    t_ha: "Henan Resident Tier+TOU",
    year_kwh: "Year total",
    tou_prices: "TOU prices",
    fresh: "Freshness (h)",
    save: "Save",
    sync: "Sync now",
    balance: "Balance",
    month_kwh: "Month kWh",
    month_cost: "Month cost",
    projected: "Projected",
    tier: "Current tier",
    last_day: "Latest day",
    last_day_cost: "Yesterday's cost",
    est_badge: "est.",
    budget: "Daily login budget",
    last_sync: "Last sync",
    no_accts: "No synced utility accounts yet. Configure State Grid or log in to Southern Grid and click Sync now.",
    stat_ids: "Energy statistic IDs",
    ha_sensors: "HA History Sensors",
    loading: "Loading…",
    never_sync: "Never",
    st_auto: "Auto-sync",
    st_manual: "Manual",
    st_cached: "Cached",
    st_cooldown: "Cooldown",
    pwd_saved: "Saved",
    acct_more: "Tariff & Entities",
    cfg_more: "Account & Tariff Settings",
  },
};

const ENG_CSS = `
.eng-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.eng-page .card,.eng-page .banner,.eng-page .form-grid,.eng-page .field{min-inline-size:0;max-inline-size:100%}
.eng-page .card{overflow:hidden}
.eng-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}
.eng-page .card>p.muted{margin:0 0 10px;font-size:13px}
.eng-page .form-grid{margin-bottom:10px}
.eng-page .banner{border:1px solid var(--uh-div)}
.eng-page .banner.err{border-color:color-mix(in oklab,var(--uh-err) 28%,var(--uh-div))}
.eng-accts{grid-template-columns:repeat(auto-fit,minmax(min(380px,100%),1fr));align-items:start}
.eng-page .seg button.on{border-color:var(--uh-div)}
.eng-kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:2px 0 10px}
.eng-kpi{padding:10px 12px;border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 48%,var(--uh-s1));border:1px solid var(--uh-div);display:grid;gap:3px;min-inline-size:0}
.eng-kpi small{font-size:11.5px;color:var(--uh-sec)}
.eng-kpi b{font-size:18px;font-weight:700;line-height:1.15;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.eng-page .kv-rows .kv{grid-template-columns:auto minmax(0,1fr);align-items:baseline;padding:6px 0;gap:6px 10px;min-inline-size:0}
.eng-page .kv-rows .kv>span:first-child{white-space:nowrap;color:var(--uh-sec);font-size:12.5px}
.eng-page .kv-rows .kv>span:last-child{min-inline-size:0;text-align:right;overflow-wrap:break-word;word-break:break-word}
.eng-page .meta-line{gap:4px 10px}
.eng-tou-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:5px 8px;margin-top:2px}
.eng-tou-item{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:4px 8px;border-radius:8px;background:color-mix(in oklab,var(--uh-s2) 45%,var(--uh-s1));border:1px solid var(--uh-div);font-size:12px;min-inline-size:0}
.eng-tou-item>span{color:var(--uh-sec);white-space:nowrap}
.eng-tou-item>b{font-variant-numeric:tabular-nums;white-space:nowrap}
.eng-fold{margin-top:8px;border-top:1px solid var(--uh-div);padding-top:6px;min-inline-size:0}
.eng-fold>summary{list-style:none;display:flex;align-items:center;gap:6px;cursor:pointer;font-size:12px;font-weight:500;color:var(--uh-sec);padding:4px 2px;border-radius:6px;user-select:none}
.eng-fold>summary::-webkit-details-marker{display:none}
.eng-fold>summary:hover{color:var(--uh-pri)}
.eng-fold>summary::before{content:"▾";display:inline-block;font-size:11px;line-height:1;transform:rotate(-90deg)}
.eng-fold[open]>summary::before{transform:rotate(0deg)}
.eng-fold-body{padding:6px 2px 3px;display:grid;grid-template-columns:minmax(0,1fr);gap:6px;min-inline-size:0}
.eng-fold-body .kv-rows,.eng-fold-body .meta-line{margin:0}
.eng-page .stat-foot{margin-top:2px;padding-top:6px;border-top:1px solid var(--uh-div);font-size:11px;color:var(--uh-sec);overflow-wrap:anywhere;word-break:break-all;line-height:1.45}
.ha-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px;padding-top:8px;border-top:1px solid var(--uh-div)}
.ha-chip{display:inline-flex;align-items:center;gap:4px;font-size:11.5px;padding:4px 9px;min-height:0;max-inline-size:100%;min-inline-size:0;border-radius:999px;border:1px solid var(--uh-div);background:var(--uh-s0);color:var(--uh-sec);cursor:pointer;white-space:nowrap}
.ha-chip:hover{border-color:color-mix(in oklab,var(--uh-pri) 42%,var(--uh-div));color:var(--uh-pri);background:color-mix(in oklab,var(--uh-pri) 10%,var(--uh-s1))}
@media (prefers-reduced-motion:no-preference){.eng-fold>summary::before{transition:transform .18s ease}.eng-fold::details-content{interpolate-size:allow-keywords;overflow:clip;contain:layout;transition:block-size .22s ease,content-visibility .22s ease allow-discrete}.eng-fold:not([open])::details-content{block-size:0}}
@media (max-width:520px){.eng-page .gd,.eng-accts,.eng-page .form-grid{grid-template-columns:minmax(0,1fr)}.eng-page .card>h2{flex-wrap:wrap;row-gap:6px}.eng-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eng-page .btn{white-space:nowrap}.eng-page .card-foot{flex-wrap:wrap;gap:8px}}
`;

const TARIFF_ZH = {
  fj_resident_tou: "福建居民·峰谷阶梯",
  fj_ev_tou: "福建充电桩·峰谷",
  gd_resident_summer: "广东居民·夏季(5-10月)",
  gd_resident_winter: "广东居民·非夏季(11-4月)",
  sz_resident_summer: "深圳居民·夏季(5-10月)",
  sz_resident_winter: "深圳居民·非夏季(11-4月)",
  zj_resident_tou: "浙江居民阶梯·峰谷(年)",
  js_resident_tou: "江苏居民阶梯·峰谷(年)",
  sh_resident_tou: "上海居民阶梯·峰谷(年)",
  bj_resident_tou: "北京居民阶梯·峰谷(年)",
  sd_resident_tou: "山东居民阶梯·峰谷(年)",
  ah_resident_tou: "安徽居民阶梯·峰谷(年)",
  hb_resident_tou: "湖北居民阶梯·峰谷(年)",
  hn_resident_tou: "湖南居民阶梯·峰谷(月)",
  sc_resident_tou: "四川居民阶梯·峰谷(月)",
  he_resident_tou: "河北居民阶梯·峰谷(年)",
  ha_resident_tou: "河南居民阶梯·峰谷(年)",
  resident_tou: "居民峰谷阶梯",
  resident: "居民阶梯电价",
  ev_tou: "充电桩峰谷电价",
  auto: "自动匹配",
};
const TIER_ZH = {
  "tier 1": "第一阶梯",
  tier_1: "第一阶梯",
  "1": "第一阶梯",
  "tier 2": "第二阶梯",
  tier_2: "第二阶梯",
  "2": "第二阶梯",
  "tier 3": "第三阶梯",
  tier_3: "第三阶梯",
  "3": "第三阶梯",
};

const loc = (lang) => pickLocale(L, lang);

export function fmtTariff(v, isZh) {
  const s = String(v ?? "").trim();
  if (!isZh || !s) return s;
  return TARIFF_ZH[s.toLowerCase()] || s;
}

export function fmtTier(v, isZh) {
  const s = String(v ?? "").trim();
  if (!s) return "–";
  if (!isZh) return s;
  return TIER_ZH[s.toLowerCase()] || s;
}

const SGCC_SENSORS = [
  ["balance", /(?:^|_)(?:electricity_)?balance(?:$|_)/, "balance"],
  ["last_day_usage", /(?:^|_)last_day_usage(?:$|_)/, "last_day"],
  ["last_day_cost", /(?:^|_)last_day_cost(?:$|_)/, "last_day_cost"],
  ["month_usage", /(?:^|_)(?:month|monthly)_usage(?:$|_)/, "month_kwh"],
  ["month_cost", /(?:^|_)(?:month|monthly)_cost(?:$|_)/, "month_cost"],
  ["month_estimate", /(?:^|_)(?:month_estimate|estimated_monthly_bill)(?:$|_)/, "projected"],
  ["tier", /(?:^|_)(?:tariff_)?tier(?:$|_)/, "tier"],
];

function acctTokens(a) {
  const out = new Set();
  for (const val of [a.tag, a.cons_no, a.account_no, a.id, a.prefix]) {
    if (!val) continue;
    for (const part of String(val).toLowerCase().split(/[^a-z0-9]+/)) {
      if (part.length >= 2) out.add(part);
    }
  }
  return [...out];
}

const CSG_TARIFFS = [
  ["", "t_auto"], ["sz_resident_summer", "t_sz_s"], ["sz_resident_winter", "t_sz_w"],
  ["gd_resident_summer", "t_gd_s"], ["gd_resident_winter", "t_gd_w"],
  ["fj_resident_tou", "t_res"], ["fj_ev_tou", "t_ev"],
];
const SGCC_TARIFFS = [
  ["", "t_auto"], ["zj_resident_tou", "t_zj"], ["js_resident_tou", "t_js"], ["sh_resident_tou", "t_sh"],
  ["bj_resident_tou", "t_bj"], ["sd_resident_tou", "t_sd"], ["ah_resident_tou", "t_ah"], ["hb_resident_tou", "t_hb"],
  ["hn_resident_tou", "t_hn"], ["sc_resident_tou", "t_sc"], ["he_resident_tou", "t_he"], ["ha_resident_tou", "t_ha"],
  ["fj_resident_tou", "t_res"], ["fj_ev_tou", "t_ev"],
  ["sz_resident_summer", "t_sz_s"], ["sz_resident_winter", "t_sz_w"],
  ["gd_resident_summer", "t_gd_s"], ["gd_resident_winter", "t_gd_w"],
];

let _lastCand = null;

function getSensorCandidates(haStates) {
  if (!haStates || typeof haStates !== "object") return [];
  if (_lastCand) {
    let n = 0;
    let same = true;
    for (const k in haStates) {
      if (!k.startsWith("sensor.")) continue;
      n += 1;
      if (_lastCand.map.get(k) !== haStates[k]) {
        same = false;
        break;
      }
    }
    if (same && n === _lastCand.map.size) return _lastCand.list;
  }
  const map = new Map();
  const list = Object.keys(haStates)
    .filter((k) => k.startsWith("sensor."))
    .sort()
    .map((eid) => {
      const st = haStates[eid];
      map.set(eid, st);
      const fn = String(st?.attributes?.friendly_name || "");
      return { eid, body: eid.slice(7).toLowerCase(), hay: `${eid} ${fn}`.toLowerCase(), fnLow: fn.toLowerCase(), st };
    });
  _lastCand = { map, list };
  return list;
}

function findSgccSensors(haStates, a, singleAcct, candidates) {
  if (!haStates || typeof haStates !== "object") return [];
  const tokens = acctTokens(a);
  const items = candidates || getSensorCandidates(haStates, false);
  const isSgccLike = (c) => /(?:sgcc|state_grid|southern_power_grid|csg|95598|unihome)/.test(c.eid.toLowerCase())
    || /(?:state grid|southern power grid|95598|国网|南网)/.test(c.fnLow);
  const matched = [];
  for (const [key, rx, lblKey] of SGCC_SENSORS) {
    const hitToken = tokens.length ? items.find((c) => rx.test(c.body) && tokens.some((tk) => c.hay.includes(tk))) : null;
    const hitFallback = !hitToken && (singleAcct || !tokens.length)
      ? items.find((c) => rx.test(c.body) && isSgccLike(c))
      : null;
    const hit = hitToken || hitFallback;
    if (hit) matched.push({ key, eid: hit.eid, lblKey, st: hit.st });
  }
  return matched;
}

export function render({ data, busy, esc = _esc, icon, lang, draft, states, panel }) {
  const s = loc(lang);
  const isZh = isZhLang(lang);
  if (!data) return loadingMarkup(icon, s.loading, esc);
  const haStates = states || (panel && panel._hass && panel._hass.states) || {};
  const d = draft || {};
  const dv = (k, fb) => (d[k] !== undefined ? d[k] : fb);
  const prov = dv("provider", data.provider || "sgcc");
  const isCsg = prov === "csg";
  const enabled = d.enabled !== undefined ? !!d.enabled : !!data.enabled;
  const account = dv("account", "");
  const password = dv("password", "");
  const sgccCode = dv("sgcc_code", "");
  const sgccSession = dv("sgcc_session", "");
  const authToken = dv("auth_token", "");
  const csgPhone = dv("csg_phone", "");
  const csgCode = dv("csg_code", "");
  const csgChan = dv("csg_chan", "app");
  const csgQr = d.csg_qr || null;
  const tariff = dv("tariff_override", data.tariff_override || "");
  const fresh = dv("fresh_hours", data.fresh_hours || 8);
  const b = data.daily_budget || {};
  const isBusy = busy && busy.has("sgcc_sync");
  const isAuthBusy = busy && busy.has("csg_auth");
  const isSgccAuthBusy = busy && busy.has("sgcc_auth");
  const isFresh = !!(data.last_sync_at && (Date.now() / 1000 - Number(data.last_sync_at)) < (parseInt(fresh, 10) || 8) * 3600);
  const acctMasked = data.account_masked || "";

  const acctsList = data.accounts || [];
  const sensorCandidates = acctsList.length ? getSensorCandidates(haStates, isZh) : [];
  const accts = acctsList.length
    ? `<div class="grid eng-accts">${acctsList.map((a, idx) => {
      const m = a.month || {};
      const acctFoldKey = `acct_open_${String(a.tag || a.cons_no || a.id || idx).replace(/[^a-zA-Z0-9_-]/g, "_")}`;
      const balNum = a.balance != null ? Number(a.balance) : NaN;
      const balPill = Number.isFinite(balNum)
        ? `<span class="pill num ${balNum >= 0 ? "ok" : "err"}"><span class="dot" aria-hidden="true"></span>¥${balNum.toFixed(2)}</span>`
        : "";
      const tariffTxt = fmtTariff(m.tariff, isZh);
      const meta = [a.org_name || "95598", tariffTxt].filter(Boolean).map((x) => `<span>${esc(x)}</span>`).join("");
      const statIds = [a.statistic_usage_id, a.statistic_cost_id].filter(Boolean).map((id) => `<code>${esc(id)}</code>`).join(", ");
      const chips = findSgccSensors(haStates, a, acctsList.length === 1, sensorCandidates);
      const chipHtml = chips.length
        ? `<div class="ha-chips" aria-label="${esc(s.ha_sensors)}">${chips.map(({ eid, lblKey, st }) => {
          const raw = st && st.state != null ? String(st.state).trim() : "";
          const val = hasValState(raw) ? raw : "";
          const unit = val && st?.attributes?.unit_of_measurement ? ` ${st.attributes.unit_of_measurement}` : "";
          const chipLabel = s[lblKey] || lblKey;
          return `<button type="button" class="chip ha-chip" data-a="lazy" data-mod="energy" data-fn="more_info" data-eid="${esc(eid)}" title="${esc(eid)}">${icon("flash", 12)}<span>${esc(chipLabel)}</span>${val ? `<b class="num">${esc(val)}${esc(unit)}</b>` : ""}</button>`;
        }).join("")}</div>`
        : "";
      const tierTxt = fmtTier(m.tier_name, isZh);
      const lastDayCostNum = a.last_day_cost != null ? Number(a.last_day_cost) : NaN;
      const lastDayCostTxt = Number.isFinite(lastDayCostNum)
        ? ` · ¥${esc(lastDayCostNum.toFixed(2))}${a.last_day_cost_estimated ? ` <span class="pill" style="font-size:10.5px;padding:0 6px">${esc(s.est_badge)}</span>` : ""}`
        : "";
      const priceEntries = m.prices && typeof m.prices === "object" ? Object.entries(m.prices) : [];
      const priceHtml = priceEntries.length
        ? `<div class="kv-rows"><div class="kv"><span>${esc(s.tou_prices)}</span><span>${esc(tierTxt)}</span></div></div><div class="eng-tou-grid">${priceEntries.map(([k, v]) => `<span class="eng-tou-item"><span>${esc(k)}</span><b class="num">¥${esc(v)}</b></span>`).join("")}</div>`
        : `<div class="kv-rows"><div class="kv"><span>${esc(s.tier)}</span><span>${esc(tierTxt)}</span></div></div>`;
      return `<article class="card">
        <h2>${icon("flash", 20)}<span>${esc(a.tag || "–")}</span><span class="sp"></span>${balPill}</h2>
        <div class="eng-kpis">
          <div class="eng-kpi"><small>${esc(s.month_kwh)}</small><b class="num">${esc(m.usage ?? "–")} <small class="muted" style="font-weight:500">kWh</small></b></div>
          <div class="eng-kpi"><small>${esc(s.month_cost)}</small><b class="num">¥${esc(m.cost ?? "–")}</b></div>
        </div>
        <div class="kv-rows">
          <div class="kv"><span>${esc(s.last_day)}</span><span class="num">${esc(a.last_day_usage ?? "–")} kWh${lastDayCostTxt} (${esc(a.last_day_date || "–")})</span></div>
          <div class="kv"><span>${esc(s.projected)}</span><span class="num">${esc(m.projected_usage ?? "–")} kWh · ¥${esc(m.projected_cost ?? "–")}</span></div>
          ${m.year_usage != null ? `<div class="kv"><span>${esc(s.year_kwh)}</span><span class="num">${esc(m.year_usage)} kWh</span></div>` : ""}
        </div>
        <details class="eng-fold"${d[acctFoldKey] ? " open" : ""}>
          <summary data-bind="lazy.energy.${acctFoldKey}"><span>${esc(s.acct_more)}</span><span class="sp"></span><span class="pill pri" style="font-size:11px;padding:1px 7px">${esc(tierTxt)}</span></summary>
          <div class="eng-fold-body">
            ${meta ? `<div class="meta-line">${meta}</div>` : ""}
            ${priceHtml}
            ${chipHtml}
            ${statIds ? `<div class="stat-foot">${esc(s.stat_ids)}: ${statIds}</div>` : ""}
          </div>
        </details>
      </article>`;
    }).join("")}</div>`
    : `<article class="card"><div class="empty" style="padding:28px 16px">${icon("flash", 36)}<p>${esc(s.no_accts)}</p></div></article>`;

  const tariffSel = (items) => `<label class="field"><span>${esc(s.tariff)}</span><select data-bind="lazy.energy.tariff_override">${items.map(([v, k]) => opt(v, s[k], tariff === v, false, esc)).join("")}</select></label>`;
  const freshFld = `<label class="field"><span>${esc(s.fresh)}</span><input type="number" min="1" max="48" inputmode="numeric" data-bind="lazy.energy.fresh_hours" value="${esc(fresh)}"></label>`;
  const rem = Number(b.remaining ?? 0);
  const bud = Number(b.budget ?? 2);
  const rawErr = String(data.last_error || "").trim();
  const isAuthErr = /auth|pass|token|login_failed|invalid|bad_password|RK1003|RK007|RK008|human verification|verification required|密码|认证|登录失败/i.test(rawErr);
  const budMatch = rawErr.match(/daily login budget exhausted\s*\((\d+\/\d+)\)/i);
  const rkMatch = rawErr.match(/\b(RK1003|RK007|RK008)\b/);
  const dispErr = budMatch
    ? (isZh ? `今日登录次数已达上限 (${budMatch[1]})，为防锁号已暂停自动重试（缓存数据可正常查看）` : rawErr)
    : rkMatch
      ? (isZh
        ? `国家电网 95598 网页通道触发了图形/滑块人机验证（${rkMatch[1]}，并非网络超时）。请勿反复尝试密码登录以免触发限流（RK001）；建议在下方输入手机号后使用「发送验证码 → 短信登录」（App 3.2.5 通道，约 15 天免图形验证码），或粘贴浏览器会话。`
        : `State Grid (95598) web channel requested graphic/slider verification (${rkMatch[1]}, not a network timeout). Avoid repeated password retries (triggers RK001 rate limit); enter your mobile below and use Send SMS → Login with SMS (App 3.2.5 channel, ~15-day token), or import a browser session.`)
      : rawErr;
  const errCls = budMatch && acctsList.length ? "warn" : "err";
  const hasFormDraft = Object.keys(d).some((k) => k !== "cfg_open" && !k.startsWith("acct_open_"));
  const cssHtml = useCss(panel, "data-uh-energy-css", ENG_CSS);
  const safeCsgQrUrl = csgQr ? safeImgSrc(csgQr.qr_url) : "";
  const cfgOpen = d.cfg_open !== undefined ? !!d.cfg_open : (!acctsList.length || !!safeCsgQrUrl || hasFormDraft || isAuthErr);
  return `${cssHtml}<div class="eng-page">
<article class="card" style="margin-bottom:16px">
  <h2>${icon("flash", 20)}<span>${esc(s.title)}</span><span class="sp"></span>
    <span class="acts">
      <span class="pill ${enabled ? "ok" : ""}"><span class="dot" aria-hidden="true"></span>${esc(enabled ? s.st_auto : s.st_manual)}</span>
      <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="sync" ${isBusy ? "disabled" : ""}>${icon("refresh", 14, isBusy ? "spin" : "")}${esc(s.sync)}</button>
    </span>
  </h2>
  <div class="meta-line num" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:4px;font-size:12px">
    <span class="muted">${esc(s.last_sync)}: ${esc(fmtTs(data.last_sync_at, s.never_sync))}</span>
    ${isFresh ? `<span class="pill ok">${esc(s.st_cached)}</span>` : ""}
    ${data.cooldown_active ? `<span class="pill warn">${esc(s.st_cooldown)}</span>` : ""}
    <span class="pill ${rem > 0 ? "pri" : "warn"} num">${esc(s.budget)}: ${Number.isFinite(rem) ? rem : 0}/${Number.isFinite(bud) ? bud : 2}</span>
  </div>
  ${dispErr ? `<div class="banner ${errCls}" style="margin-top:10px">${icon(errCls === "warn" ? "alert-outline" : "alert-circle-outline", 16)}<div>${esc(dispErr)}</div></div>` : ""}
  <details class="eng-fold"${cfgOpen ? " open" : ""}>
    <summary data-bind="lazy.energy.cfg_open"><span>${esc(s.cfg_more)}</span><span class="sp"></span><span class="muted num" style="font-size:11.5px">${esc(isCsg ? s.prov_csg : s.prov_sgcc)}${acctMasked && !isCsg ? ` · ${esc(acctMasked)}` : ""}</span></summary>
    <div class="eng-fold-body">
  <div class="seg" role="tablist" style="margin-bottom:8px">
    <button type="button" class="${!isCsg ? "on" : ""}" data-a="lazy" data-mod="energy" data-fn="prov" data-prov="sgcc">${esc(s.prov_sgcc)}</button>
    <button type="button" class="${isCsg ? "on" : ""}" data-a="lazy" data-mod="energy" data-fn="prov" data-prov="csg">${esc(s.prov_csg)}</button>
  </div>
  <p class="muted">${esc(isCsg ? s.hint_csg : s.hint_sgcc)}</p>
  ${isCsg ? `
  <div class="form-grid">
    <label class="field"><span>${esc(s.csg_phone)}</span>
      <input data-bind="lazy.energy.csg_phone" value="${esc(csgPhone)}" placeholder="138..." inputmode="tel" autocomplete="tel">
    </label>
    <label class="field span2"><span>${esc(s.csg_code)}</span>
      <div class="acts"><input style="flex:1" data-bind="lazy.energy.csg_code" value="${esc(csgCode)}" placeholder="6-digit code" inputmode="numeric" autocomplete="one-time-code">
        <button type="button" class="btn sm" data-a="lazy" data-mod="energy" data-fn="csg_sms_send" ${isAuthBusy ? "disabled" : ""}>${esc(s.csg_send)}</button>
        <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="csg_sms_login" ${isAuthBusy ? "disabled" : ""}>${esc(s.csg_sms_login)}</button>
      </div>
    </label>
    <label class="field"><span>${esc(s.csg_qr_chan)}</span>
      <div class="acts">
        <select style="flex:1" data-bind="lazy.energy.csg_chan">
          ${[["app", s.csg_qr_app], ["wechat", s.csg_qr_wx], ["alipay", s.csg_qr_ali]].map(([v, l]) => opt(v, l, csgChan === v, false, esc)).join("")}
        </select>
        <button type="button" class="btn sm" data-a="lazy" data-mod="energy" data-fn="csg_qr_start" ${isAuthBusy ? "disabled" : ""}>${icon("qrcode", 14)}${esc(s.csg_qr_gen)}</button>
      </div>
    </label>
    <label class="field"><span>${esc(s.csg_tok)}${data.has_token ? ` <span class="pill ok">✓ ${esc(s.tok_saved)}</span>` : ""}</span>
      <input type="password" data-bind="lazy.energy.auth_token" value="${esc(authToken)}" autocomplete="off">
    </label>
  </div>
  ${safeCsgQrUrl ? `<div class="banner" style="margin-bottom:10px;align-items:center">${icon("qrcode", 20)}<div style="flex:1"><div>${esc(s.csg_qr_wait)}</div><div class="mt8"><img src="${esc(safeCsgQrUrl)}" alt="CSG QR" width="140" height="140" style="width:140px;height:140px;border-radius:10px;background:#fff;padding:4px" referrerpolicy="no-referrer"></div></div><button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="csg_qr_poll" ${isAuthBusy ? "disabled" : ""}>${esc(s.csg_qr_poll)}</button></div>` : ""}
  <div class="form-grid">${tariffSel(CSG_TARIFFS)}${freshFld}</div>` : `
  <div class="form-grid">
    <label class="field"><span>${esc(s.account)}${acctMasked ? ` <span class="pill num">${esc(acctMasked)}</span>` : ""}${data.has_sgcc_app_session ? ` <span class="pill ok">✓ ${esc(s.sgcc_app_saved)}</span>` : ""}</span>
      <input data-bind="lazy.energy.account" value="${esc(account)}" placeholder="138..." inputmode="tel" autocomplete="username" autocorrect="off" autocapitalize="none" spellcheck="false">
    </label>
    <label class="field"><span>${esc(s.password)}${data.has_password ? ` <span class="pill ok">✓ ${esc(s.pwd_saved)}</span>` : ""}</span>
      <input type="password" data-bind="lazy.energy.password" value="${esc(password)}" autocomplete="new-password">
    </label>
    <label class="field span2"><span>${esc(s.sgcc_code)}</span>
      <div class="acts"><input style="flex:1" data-bind="lazy.energy.sgcc_code" value="${esc(sgccCode)}" placeholder="6-digit SMS code" inputmode="numeric" autocomplete="one-time-code">
        <button type="button" class="btn sm" data-a="lazy" data-mod="energy" data-fn="sgcc_sms_send" ${isSgccAuthBusy ? "disabled" : ""}>${esc(s.csg_send)}</button>
        <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="sgcc_sms_login" ${isSgccAuthBusy ? "disabled" : ""}>${esc(s.csg_sms_login)}</button>
      </div>
    </label>
    <label class="field span2"><span>${esc(s.sgcc_sess)}${data.has_sgcc_session ? ` <span class="pill ok">✓ ${esc(s.sess_saved)}</span>` : ""}</span>
      <input type="password" data-bind="lazy.energy.sgcc_session" value="${esc(sgccSession)}" placeholder="${esc(s.sgcc_sess_ph)}" autocomplete="off" spellcheck="false">
    </label>
    ${tariffSel(SGCC_TARIFFS)}${freshFld}
  </div>`}
  <div class="card-foot">
    ${swRow('data-bind="lazy.energy.enabled"', enabled, s.enabled, esc)}
    <span class="sp"></span>
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="save" ${busy && busy.has("sgcc_save") ? "disabled" : ""}>${icon("check", 15)}${esc(s.save)}</button>
  </div>
    </div>
  </details>
</article>
${accts}</div>`;
}

const _isDead = (panel) => !!(panel?._dc || panel?.isConnected === false);

async function _saveConfig(panel, WS, d, cur) {
  const s = panel._s;
  const prov = d.provider !== undefined ? d.provider : (cur.provider || "sgcc");
  const r = await panel._ws(WS.SGCC_SAVE, {
    enabled: d.enabled !== undefined ? !!d.enabled : !!cur.enabled,
    provider: prov,
    account: d.account !== undefined ? d.account : "",
    password: d.password !== undefined ? d.password : "",
    keep_password: !d.password && !!cur.has_password,
    sgcc_session: d.sgcc_session !== undefined ? d.sgcc_session : "",
    auth_token: d.auth_token !== undefined ? d.auth_token : "",
    keep_token: !d.auth_token && !!cur.has_token,
    tariff_override: d.tariff_override !== undefined ? d.tariff_override : (cur.tariff_override || ""),
    fresh_hours: parseInt(d.fresh_hours !== undefined ? d.fresh_hours : cur.fresh_hours, 10) || 8,
  });
  if (_isDead(panel)) return false;
  if (r && r.sgcc) s.energy = r.sgcc;
  if (s.lazyDraft) {
    const keep = {};
    if (d.cfg_open !== undefined) keep.cfg_open = d.cfg_open;
    for (const k of Object.keys(d)) if (k.startsWith("acct_open_")) keep[k] = d[k];
    s.lazyDraft.energy = keep;
  }
  return true;
}

export async function handleAction({ fn, ds, panel, WS }) {
  if (fn === "more_info") {
    return openMoreInfo(panel, ds && ds.eid);
  }
  const s = panel._s;
  const d = lazyDraft(panel, "energy");
  const cur = s.energy || {};
  const locStr = loc(panel._effLang && panel._effLang());
  if (fn === "prov") {
    d.provider = ds.prov || "sgcc";
    return panel._render();
  }
  if (fn === "save") {
    return busyCall(panel, "sgcc_save", async () => {
      if (await _saveConfig(panel, WS, d, cur)) panel._toast(panel.t.saved);
    });
  }
  if (fn === "sgcc_sms_send" || fn === "sgcc_sms_login") {
    return busyCall(panel, "sgcc_auth", async () => {
      const phone = String(d.account || "").trim();
      if (fn === "sgcc_sms_send") {
        const res = await panel._ws(WS.SGCC_SMS_SEND, { phone });
        if (_isDead(panel)) return;
        if (res && res.code_key) d.sgcc_sms = { code_key: res.code_key, business_type: res.business_type || "login" };
        panel._toast(locStr.csg_send);
      } else {
        const meta = d.sgcc_sms || {};
        const r = await panel._ws(WS.SGCC_SMS_LOGIN, {
          phone,
          code: String(d.sgcc_code || "").trim(),
          code_key: String(meta.code_key || ""),
          business_type: String(meta.business_type || ""),
        });
        if (_isDead(panel)) return;
        if (r && r.sgcc) s.energy = r.sgcc;
        delete d.sgcc_code;
        delete d.sgcc_sms;
        panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "csg_qr_start" || fn === "csg_qr_poll" || fn === "csg_sms_send" || fn === "csg_sms_login") {
    return busyCall(panel, "csg_auth", async () => {
      if (fn === "csg_qr_start") {
        const qr = await panel._ws(WS.CSG_QR_START, { channel: d.csg_chan || "app" });
        if (_isDead(panel)) return;
        d.csg_qr = qr;
      } else if (fn === "csg_qr_poll") {
        const lid = d.csg_qr && d.csg_qr.login_id;
        if (lid) {
          const r = await panel._ws(WS.CSG_QR_POLL, { login_id: lid });
          if (_isDead(panel) || !d.csg_qr || d.csg_qr.login_id !== lid) return;
          if (r && r.done && r.sgcc) { s.energy = r.sgcc; delete d.csg_qr; panel._toast(panel.t.saved); }
          else panel._toast(locStr.csg_qr_pending);
        }
      } else if (fn === "csg_sms_send") {
        await panel._ws(WS.CSG_SMS_SEND, { phone: d.csg_phone || "" });
        if (_isDead(panel)) return;
        panel._toast(locStr.csg_send);
      } else if (fn === "csg_sms_login") {
        const r = await panel._ws(WS.CSG_SMS_LOGIN, { phone: d.csg_phone || "", code: d.csg_code || "", password: "" });
        if (_isDead(panel)) return;
        if (r && r.sgcc) s.energy = r.sgcc;
        delete d.csg_code;
        panel._toast(panel.t.saved);
      }
    });
  }
  if (fn === "sync") {
    return busyCall(panel, "sgcc_sync", async () => {
      if (d.account || d.password || d.auth_token || d.sgcc_session) {
        if (!(await _saveConfig(panel, WS, d, cur))) return;
      }
      try {
        const r = await panel._ws(WS.SGCC_SYNC, { force: true });
        if (_isDead(panel)) return;
        if (r && r.status) s.energy = r.status;
        panel._toast(panel.t.saved);
      } catch (err) {
        if (!_isDead(panel)) {
          try {
            const st = await panel._ws(WS.SGCC_STATUS);
            if (!_isDead(panel)) s.energy = st;
          } catch {}
        }
        throw err;
      }
    });
  }
}
