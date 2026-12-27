// Lazy-loaded device catalog and customizes editor (hass-xiaomi-miot compatible).
import { busyCall, esc as _esc, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, pickLocale, useCss } from "./view-utils.js";

const L = {
  zh: {
    title: "型号目录与定制规则 (MIoT Spec / Customizes)",
    hint: "兼容 hass-xiaomi-miot 的 device_customizes 规则：按型号屏蔽属性、指定传感器/开关/数值分类或比例偏移，保存后实时重建实体。",
    shipped: "内置规则库",
    user_rules: "自定义规则",
    tab_home: "本机设备",
    tab_market: "全市场型号库",
    search: "按型号过滤…",
    search_market: "搜索 15,000+ 全市场型号（如 yeelink、curtain、switch）…",
    search_btn: "搜索",
    search_hint: "输入品牌、型号或品类后点击「搜索」，即可浏览全市场 MIoT 型号与规格。",
    matches: "匹配",
    model_key: "设备型号（或 型号:属性）",
    exclude: "排除属性 (逗号分隔)",
    exclude_ph: "例如：indicator-light, alarm",
    sensors: "强制传感器属性",
    switches: "强制开关属性",
    extra_json: "附加规则 JSON（可选）",
    save: "保存并应用",
    reset: "清除此规则",
    edit: "编辑",
    no_models: "没有匹配的型号。",
    spec: "MIoT 规格 ↗",
    badge_shipped: "内置规则",
    badge_custom: "已定制",
    loading: "加载中…",
  },
  en: {
    title: "Device Catalog & Customizes",
    hint: "Edit hass-xiaomi-miot compatible per-model rules (exclude properties, override platforms, scale/offset). Saved changes rebuild matching devices live.",
    shipped: "Shipped catalog",
    user_rules: "User rules",
    tab_home: "My devices",
    tab_market: "All market models",
    search: "Filter models…",
    search_market: "Search 15,000+ market models (e.g. yeelink, curtain, switch)…",
    search_btn: "Search",
    search_hint: "Enter a brand, model, or category and click Search to browse all released MIoT models.",
    matches: "matches",
    model_key: "Model or model:prop",
    exclude: "exclude_properties (comma-separated)",
    exclude_ph: "prop_a, prop_b",
    sensors: "sensor_properties",
    switches: "switch_properties",
    extra_json: "Extra JSON options (optional)",
    save: "Save & Apply",
    reset: "Remove rule",
    edit: "Edit",
    no_models: "No matching models.",
    spec: "MIoT Spec ↗",
    badge_shipped: "shipped",
    badge_custom: "custom",
    loading: "Loading…",
  },
};

const CAT_ZH = {
  light: "照明灯具",
  curtain: "智能窗帘",
  switch: "墙壁开关",
  outlet: "智能插座",
  plug: "智能插座",
  "air-conditioner": "空调温控",
  climate: "空调温控",
  fan: "风扇",
  "ceiling-fan": "吊扇灯",
  humidifier: "加湿器",
  dehumidifier: "除湿机",
  "air-purifier": "空气净化器",
  heater: "取暖器",
  "bath-heater": "浴霸",
  "ptc-bath-heater": "风暖浴霸",
  vacuum: "扫地机器人",
  "robot-cleaner": "扫地机器人",
  lock: "智能门锁",
  camera: "安防摄像",
  gateway: "中枢网关",
  router: "路由器",
  speaker: "智能音箱",
  wifispeaker: "小爱音箱",
  sensor: "环境传感",
  "temperature-humidity-sensor": "温湿度计",
  "motion-sensor": "人体传感",
  "occupancy-sensor": "人体存在",
  "magnet-sensor": "门窗传感",
  "submersion-sensor": "水浸传感",
  "smoke-sensor": "烟雾报警",
  "illumination-sensor": "光照传感",
  "water-heater": "热水器",
  "water-purifier": "净水器",
  "remote-control": "无线遥控",
};

const CUS_CSS = `
.cus-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.cus-page .card,.cus-page .row,.cus-page .name,.cus-page .form-grid,.cus-page .field{min-inline-size:0;max-inline-size:100%}
.cus-page .card,.cus-page .btn,.cus-page .pill,.cus-page .seg button.on,.cus-page .search input{box-shadow:none}
.cus-page .card{background:var(--uh-s1);border:1px solid var(--uh-div)}
.cus-page .card+.card{margin-top:16px}
.cus-page .card>p.muted{margin:0 0 14px;font-size:13px}
.cus-page .form-grid{margin-bottom:14px}
.cus-page .empty{padding:28px 16px}
.cus-page .card:hover,.cus-page .btn:hover:not(:disabled){box-shadow:none;transform:none}
.cus-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}
.cus-page .pill,.cus-page .cat-tag{border:1px solid var(--uh-div)}
.cus-page .seg{background:var(--uh-s2);border:1px solid var(--uh-div)}
.cus-page .seg button.on{background:var(--uh-s1);border-color:var(--uh-div)}
.cus-page .search input{background:var(--uh-s0);border:1px solid var(--uh-div)}
.cus-page .row{border-inline-start:3px solid transparent;padding-inline-start:10px}
.cus-page .row:hover:not(.sel){background:color-mix(in oklab,var(--uh-sec) 6%,transparent)}
.cus-page .row.sel{background:color-mix(in oklab,var(--uh-pri) 11%,var(--uh-s1));border-inline-start-color:var(--uh-pri)}
.cus-list{overflow-anchor:none;scrollbar-width:thin}
.cus-page .name small{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:3px}
@media (min-width:960px){.cus-grid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,.85fr);gap:16px;align-items:start}.cus-grid>.card+.card{margin-top:0}}
@media (max-width:640px){.cus-page .card>h2{flex-wrap:wrap;row-gap:6px}.cus-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.cus-page .row{flex-wrap:wrap;gap:8px}.cus-page .row .acts{width:100%}.cus-page .btn,.cus-page .pill{white-space:nowrap}.cus-page .form-grid{grid-template-columns:minmax(0,1fr)}}
`;

const _FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function _sanitizePlain(val) {
  if (Array.isArray(val)) return val.map(_sanitizePlain);
  if (val && typeof val === "object") {
    const out = {};
    for (const k of Object.keys(val)) {
      if (_FORBIDDEN_KEYS.has(k)) continue;
      out[k] = _sanitizePlain(val[k]);
    }
    return out;
  }
  return val;
}

const loc = (lang) => pickLocale(L, lang);

export function fmtCategory(cat, isZh) {
  const s = String(cat ?? "").trim();
  if (!isZh || !s) return s;
  return CAT_ZH[s.toLowerCase()] || s;
}

const asCsv = (v) => (Array.isArray(v) ? v.join(", ") : v ? String(v) : "");

function renderRow(m, s, esc, selModel, isZh) {
  const title = m.name ? `${esc(m.name)}${m.count ? ` <span class="muted num">×${esc(m.count)}</span>` : ""}` : `<code>${esc(m.model)}</code>`;
  const rawSpecUrl = String(m.spec_url || "").trim();
  const safeSpecUrl = /^https:\/\/home\.miot-spec\.com\//i.test(rawSpecUrl) ? rawSpecUrl : "";
  const spec = safeSpecUrl
    ? `<a class="speclnk" href="${esc(safeSpecUrl)}" target="_blank" rel="noopener noreferrer"><code>${esc(m.model)}</code> · ${esc(s.spec)}</a>`
    : `<code>${esc(m.model)}</code>`;
  const cat = m.category ? ` <span class="cat-tag">${esc(fmtCategory(m.category, isZh))}</span>` : "";
  const isSel = !!selModel && m.model === selModel;
  return `<div class="row${isSel ? " sel" : ""}">
    <div class="name"><b>${title}</b><small>${spec}${cat}</small></div>
    <div class="acts">
      ${m.has_shipped ? `<span class="pill ok">${esc(s.badge_shipped || "shipped")}</span>` : ""}
      ${m.has_user ? `<span class="pill pri">${esc(s.badge_custom || "custom")}</span>` : ""}
      <button type="button" class="btn sm${isSel ? " pri" : ""}" data-a="lazy" data-mod="customizes" data-fn="pick" data-model="${esc(m.model)}">${esc(s.edit)}</button>
    </div>
  </div>`;
}

export function render({ data, busy, esc = _esc, icon, lang, draft, panel }) {
  const s = loc(lang);
  const isZh = isZhLang(lang);
  if (!data) return loadingMarkup(icon, s.loading, esc);
  const cssHtml = useCss(panel, "data-uh-customizes-css", CUS_CSS);
  const d = draft || {};
  const scope = d.scope === "market" ? "market" : "home";
  const q = (d.q || "").trim().toLowerCase();
  const sh = data.shipped || {};
  const mk = data.market || {};
  const loaded = (data.loaded_models || []).filter((m) => !q || (m.model || "").toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q));
  const searchRes = d.searchRes || null;
  const marketItems = searchRes && Array.isArray(searchRes.items) ? searchRes.items : [];
  const user = data.user || {};
  const selModel = d.model ?? (scope === "market" ? (marketItems[0]?.model ?? "") : (loaded[0]?.model ?? ""));
  const curRule = Object.hasOwn(user, selModel) ? user[selModel] : {};
  const excludeVal = d.exclude !== undefined ? d.exclude : asCsv(curRule.exclude_properties);
  const sensorVal = d.sensors !== undefined ? d.sensors : asCsv(curRule.sensor_properties);
  const switchVal = d.switches !== undefined ? d.switches : asCsv(curRule.switch_properties);
  const extraVal = d.extra !== undefined ? d.extra : "";
  const isBusy = busy && busy.has("customizes");
  const isSearching = busy && busy.has("customizes_search");

  let listHtml;
  if (scope === "market") {
    if (!searchRes) {
      listHtml = `<div class="empty">${icon("magnify", 34)}<p>${esc(s.search_hint)}</p></div>`;
    } else if (marketItems.length) {
      listHtml = `<div class="meta-line num" style="margin:0 0 8px">${esc(s.matches)}: ${marketItems.length} / ${searchRes.total ?? marketItems.length}</div>`
        + marketItems.map((m) => renderRow(m, s, esc, selModel, isZh)).join("");
    } else {
      listHtml = `<div class="empty"><p>${esc(s.no_models)}</p></div>`;
    }
  } else {
    listHtml = loaded.length ? loaded.map((m) => renderRow(m, s, esc, selModel, isZh)).join("") : `<div class="empty"><p>${esc(s.no_models)}</p></div>`;
  }

  const fields = [
    ["model", s.model_key, selModel, "yeelink.light.ceiling1", ""],
    ["exclude", s.exclude, excludeVal, s.exclude_ph, ""],
    ["sensors", s.sensors, sensorVal, "", ""],
    ["switches", s.switches, switchVal, "", ""],
    ["extra", s.extra_json, extraVal, '{"chunk_properties": 1}', " span2"],
  ];
  return `${cssHtml}<div class="cus-page cus-grid">
<article class="card">
  <div class="toolbar">
    <div class="seg" role="tablist">
      <button type="button" role="tab" aria-selected="${scope === "home"}" class="${scope === "home" ? "on" : ""}" data-a="lazy" data-mod="customizes" data-fn="scope" data-scope="home">${esc(s.tab_home)}<span class="cnt">${(data.loaded_models || []).length}</span></button>
      <button type="button" role="tab" aria-selected="${scope === "market"}" class="${scope === "market" ? "on" : ""}" data-a="lazy" data-mod="customizes" data-fn="scope" data-scope="market">${esc(s.tab_market)}${mk.model_count ? `<span class="cnt">${mk.model_count}</span>` : ""}</button>
    </div>
    <div class="search" style="flex:1;min-width:200px">${icon("magnify")}<input type="search" data-bind="lazy.customizes.q"${scope === "market" ? ' data-enter="lazy" data-mod="customizes" data-fn="search" enterkeyhint="search"' : ""} value="${esc(d.q || "")}" placeholder="${esc(scope === "market" ? s.search_market : s.search)}"></div>
    ${scope === "market" ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="customizes" data-fn="search" ${isSearching ? "disabled" : ""}>${isSearching ? icon("refresh", 14, "spin") : icon("magnify", 15)}${esc(s.search_btn)}</button>` : ""}
  </div>
  <div class="cus-list">${listHtml}</div>
</article>
<article class="card">
  <h2>${icon("tune", 20)}<span>${esc(s.title)}</span><span class="sp"></span>
    <span class="pill num">${esc(s.shipped)}: ${sh.model_count || 0}</span>
    <span class="pill num">${esc(s.user_rules)}: ${Object.keys(user).length}</span>
  </h2>
  <p class="muted">${esc(s.hint)}</p>
  <div class="form-grid">
    ${fields.map(([key, label, val, ph, cls]) => `<label class="field${cls}"><span>${esc(label)}</span><input data-bind="lazy.customizes.${key}" value="${esc(val)}"${ph ? ` placeholder="${esc(ph)}"` : ""} ${NO_AUTO}></label>`).join("")}
  </div>
  <div class="card-foot">
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="customizes" data-fn="save" ${isBusy || !selModel ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("check", 15)}${esc(s.save)}</button>
    <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="customizes" data-fn="remove" ${isBusy || !selModel || !Object.hasOwn(user, selModel) ? "disabled" : ""}>${esc(s.reset)}</button>
  </div>
</article></div>`;
}

async function runSearch(panel, WS, d) {
  return busyCall(panel, "customizes_search", async () => {
    d.searchRes = await panel._ws(WS.CUSTOMIZES_SEARCH, { query: (d.q || "").trim(), limit: 60 });
  });
}

export async function handleAction({ fn, ds, panel, WS }) {
  const s = panel._s;
  const d = lazyDraft(panel, "customizes");
  const data = s.customizes || { user: {}, loaded_models: [] };
  if (fn === "scope") {
    d.scope = ds.scope === "market" ? "market" : "home";
    if (d.scope === "market" && !d.searchRes) return runSearch(panel, WS, d);
    return panel._render();
  }
  if (fn === "search") {
    d.scope = "market";
    return runSearch(panel, WS, d);
  }
  if (fn === "pick") {
    d.model = ds.model || "";
    delete d.exclude; delete d.sensors; delete d.switches; delete d.extra;
    return panel._render();
  }
  const scope = d.scope === "market" ? "market" : "home";
  const q = (d.q || "").trim().toLowerCase();
  const loaded = (data.loaded_models || []).filter((m) => !q || (m.model || "").toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q));
  const marketItems = d.searchRes?.items || [];
  const model = (d.model ?? (scope === "market" ? (marketItems[0]?.model ?? "") : (loaded[0]?.model ?? ""))).trim();
  if (!model) return;
  if (_FORBIDDEN_KEYS.has(model)) {
    throw new Error("invalid model key");
  }
  const next = _sanitizePlain(data.user || {});
  if (fn === "remove") {
    delete next[model];
  } else if (fn === "save") {
    const rule = _sanitizePlain(Object.hasOwn(next, model) ? next[model] : {});
    const split = (v) => String(v || "").split(",").map((x) => x.trim()).filter(Boolean);
    if (d.exclude !== undefined) rule.exclude_properties = split(d.exclude);
    if (d.sensors !== undefined) rule.sensor_properties = split(d.sensors);
    if (d.switches !== undefined) rule.switch_properties = split(d.switches);
    if (d.extra && d.extra.trim()) {
      let parsed;
      try {
        parsed = JSON.parse(d.extra);
      } catch {
        throw new Error("extra must be valid JSON");
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("extra must be a JSON object");
      }
      const safeExtra = _sanitizePlain(parsed);
      for (const k of Object.keys(safeExtra)) {
        if (!_FORBIDDEN_KEYS.has(k)) rule[k] = safeExtra[k];
      }
    }
    for (const k of ["exclude_properties", "sensor_properties", "switch_properties"]) {
      if (Array.isArray(rule[k]) && !rule[k].length) delete rule[k];
    }
    if (Object.keys(rule).length) next[model] = rule;
    else delete next[model];
  }
  return busyCall(panel, "customizes", async () => {
    await panel._ws(WS.CUSTOMIZES_SET, { customizes: next });
    s.customizes = await panel._ws(WS.CUSTOMIZES_GET);
    delete d.model; delete d.exclude; delete d.sensors; delete d.switches; delete d.extra;
    panel._toast(panel.t.saved);
  });
}
