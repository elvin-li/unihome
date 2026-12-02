// Lazy-loaded Device Catalog & Customizes editor (hass-xiaomi-miot compatible).

const L = {
  zh: {
    title: "型号目录与定制规则 (MIoT Spec / Customizes)",
    hint: "兼容 hass-xiaomi-miot 的 device_customizes 规则：按型号屏蔽属性、指定传感器/开关/数值分类或比例偏移，保存后实时重建实体。",
    shipped: "内置规则库",
    market: "全市场型号",
    user_rules: "自定义规则",
    tab_home: "本机设备",
    tab_market: "全市场型号库",
    search: "按型号过滤…",
    search_market: "搜索 15,000+ 全市场型号（如 yeelink、curtain、switch）…",
    search_btn: "搜索",
    search_hint: "输入品牌、型号或品类后点击「搜索」，即可浏览全市场 MIoT 型号与规格。",
    matches: "匹配",
    model_key: "型号或 model:prop",
    exclude: "排除属性 (逗号分隔)",
    sensors: "强制传感器属性",
    switches: "强制开关属性",
    extra_json: "附加规则 JSON（可选）",
    save: "保存并应用",
    reset: "清除此规则",
    edit: "编辑",
    no_models: "没有匹配的型号。",
    spec: "MIoT 规格 ↗",
  },
  en: {
    title: "Device Catalog & Customizes",
    hint: "Edit hass-xiaomi-miot compatible per-model rules (exclude properties, override platforms, scale/offset). Saved changes rebuild matching devices live.",
    shipped: "Shipped catalog",
    market: "Market catalog",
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
    sensors: "sensor_properties",
    switches: "switch_properties",
    extra_json: "Extra JSON options (optional)",
    save: "Save & Apply",
    reset: "Remove rule",
    edit: "Edit",
    no_models: "No matching models.",
    spec: "MIoT Spec ↗",
  },
};

function loc(lang) {
  return lang && lang.startsWith("zh") ? L.zh : L.en;
}

function escHtml(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const asCsv = (v) => (Array.isArray(v) ? v.join(", ") : v ? String(v) : "");

function renderRow(m, s, esc) {
  const title = m.name ? `${esc(m.name)}${m.count ? ` <span class="muted num">×${m.count}</span>` : ""}` : `<code>${esc(m.model)}</code>`;
  const sub = [
    m.spec_url ? `<a class="speclnk" href="${esc(m.spec_url)}" target="_blank" rel="noopener noreferrer"><code>${esc(m.model)}</code> · ${esc(s.spec)}</a>` : `<code>${esc(m.model)}</code>`,
    m.category ? esc(m.category) : "",
  ].filter(Boolean).join(" · ");
  return `<div class="row">
    <div class="name"><b>${title}</b><small>${sub}</small></div>
    ${m.has_shipped ? `<span class="pill ok">shipped</span>` : ""}
    ${m.has_user ? `<span class="pill pri">custom</span>` : ""}
    <button type="button" class="btn sm" data-a="lazy" data-mod="customizes" data-fn="pick" data-model="${esc(m.model)}">${esc(s.edit)}</button>
  </div>`;
}

export function render({ data, busy, esc = escHtml, icon, lang, draft }) {
  const s = loc(lang);
  if (!data) return `<div class="empty">${icon("refresh", 40, "spin")}<p>Loading…</p></div>`;
  const d = draft || {};
  const scope = d.scope === "market" ? "market" : "home";
  const q = (d.q || "").trim().toLowerCase();
  const sh = data.shipped || {};
  const mk = data.market || {};
  const loaded = (data.loaded_models || []).filter((m) => !q || m.model.toLowerCase().includes(q) || (m.name || "").toLowerCase().includes(q));
  const searchRes = d.searchRes || null;
  const marketItems = searchRes && Array.isArray(searchRes.items) ? searchRes.items : [];
  const user = data.user || {};
  const selModel = d.model ?? (loaded[0] ? loaded[0].model : (marketItems[0] ? marketItems[0].model : ""));
  const curRule = user[selModel] || {};
  const excludeVal = d.exclude !== undefined ? d.exclude : asCsv(curRule.exclude_properties);
  const sensorVal = d.sensors !== undefined ? d.sensors : asCsv(curRule.sensor_properties);
  const switchVal = d.switches !== undefined ? d.switches : asCsv(curRule.switch_properties);
  const extraVal = d.extra !== undefined ? d.extra : "";
  const isBusy = busy && busy.has("customizes");
  const isSearching = busy && busy.has("customizes_search");

  let listHtml;
  if (scope === "market") {
    if (!searchRes) {
      listHtml = `<p class="muted">${esc(s.search_hint)}</p>`;
    } else if (marketItems.length) {
      listHtml = `<div class="muted num" style="margin-bottom:8px;font-size:12px">${esc(s.matches)}: ${marketItems.length} / ${searchRes.total ?? marketItems.length}</div>`
        + marketItems.map((m) => renderRow(m, s, esc)).join("");
    } else {
      listHtml = `<p class="muted">${esc(s.no_models)}</p>`;
    }
  } else {
    listHtml = loaded.length ? loaded.map((m) => renderRow(m, s, esc)).join("") : `<p class="muted">${esc(s.no_models)}</p>`;
  }

  return `
<article class="card" style="margin-bottom:16px">
  <h2>${icon("tune", 20)}${esc(s.title)}<span class="sp"></span>
    ${mk.model_count ? `<span class="pill pri num">${esc(s.market)}: ${mk.model_count}</span>` : ""}
    <span class="pill num">${esc(s.shipped)}: ${sh.model_count || 0}</span>
    <span class="pill num">${esc(s.user_rules)}: ${Object.keys(user).length}</span>
  </h2>
  <p class="muted" style="margin:0 0 14px;font-size:13px">${esc(s.hint)}</p>
  <div class="form-grid" style="margin-bottom:14px">
    <label class="field"><span>${esc(s.model_key)}</span><input data-bind="lazy.customizes.model" value="${esc(selModel)}" placeholder="yeelink.light.ceiling1" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
    <label class="field"><span>${esc(s.exclude)}</span><input data-bind="lazy.customizes.exclude" value="${esc(excludeVal)}" placeholder="prop_a, prop_b" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
    <label class="field"><span>${esc(s.sensors)}</span><input data-bind="lazy.customizes.sensors" value="${esc(sensorVal)}" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
    <label class="field"><span>${esc(s.switches)}</span><input data-bind="lazy.customizes.switches" value="${esc(switchVal)}" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
    <label class="field span2"><span>${esc(s.extra_json)}</span><input data-bind="lazy.customizes.extra" value="${esc(extraVal)}" placeholder='{"chunk_properties": 1}' autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
  </div>
  <div class="card-foot">
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="customizes" data-fn="save" ${isBusy || !selModel ? "disabled" : ""}>${esc(s.save)}</button>
    <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="customizes" data-fn="remove" ${isBusy || !selModel || !(selModel in user) ? "disabled" : ""}>${esc(s.reset)}</button>
  </div>
</article>
<article class="card">
  <div class="toolbar">
    <button type="button" class="btn sm ${scope === "home" ? "pri" : ""}" data-a="lazy" data-mod="customizes" data-fn="scope" data-scope="home">${esc(s.tab_home)} (${(data.loaded_models || []).length})</button>
    <button type="button" class="btn sm ${scope === "market" ? "pri" : ""}" data-a="lazy" data-mod="customizes" data-fn="scope" data-scope="market">${esc(s.tab_market)}${mk.model_count ? ` (${mk.model_count})` : ""}</button>
    <div class="search" style="flex:1;min-width:200px">${icon("magnify")}<input type="search" data-bind="lazy.customizes.q" value="${esc(d.q || "")}" placeholder="${esc(scope === "market" ? s.search_market : s.search)}"></div>
    ${scope === "market" ? `<button type="button" class="btn sm pri" data-a="lazy" data-mod="customizes" data-fn="search" ${isSearching ? "disabled" : ""}>${esc(s.search_btn)}</button>` : ""}
  </div>
  ${listHtml}
</article>`;
}

async function runSearch(panel, WS, d) {
  panel._busy.add("customizes_search");
  panel._render();
  try {
    d.searchRes = await panel._ws(WS.CUSTOMIZES_SEARCH, { query: (d.q || "").trim(), limit: 60 });
  } finally {
    panel._busy.delete("customizes_search");
  }
}

export async function handleAction({ fn, ds, panel, WS }) {
  const s = panel._s;
  const d = (s.lazyDraft = s.lazyDraft || {}).customizes = s.lazyDraft.customizes || {};
  const data = s.customizes || { user: {}, loaded_models: [] };
  if (fn === "scope") {
    d.scope = ds.scope === "market" ? "market" : "home";
    if (d.scope === "market" && !d.searchRes) {
      await runSearch(panel, WS, d);
    }
    return panel._render();
  }
  if (fn === "search") {
    d.scope = "market";
    await runSearch(panel, WS, d);
    return panel._render();
  }
  if (fn === "pick") {
    d.model = ds.model || "";
    delete d.exclude; delete d.sensors; delete d.switches; delete d.extra;
    return panel._render();
  }
  const model = (d.model || (data.loaded_models[0] && data.loaded_models[0].model) || "").trim();
  if (!model) return;
  const next = { ...(data.user || {}) };
  if (fn === "remove") {
    delete next[model];
  } else if (fn === "save") {
    const rule = { ...(next[model] || {}) };
    const split = (v) => String(v || "").split(",").map((x) => x.trim()).filter(Boolean);
    if (d.exclude !== undefined) rule.exclude_properties = split(d.exclude);
    if (d.sensors !== undefined) rule.sensor_properties = split(d.sensors);
    if (d.switches !== undefined) rule.switch_properties = split(d.switches);
    if (d.extra && d.extra.trim()) Object.assign(rule, JSON.parse(d.extra));
    for (const k of ["exclude_properties", "sensor_properties", "switch_properties"]) {
      if (Array.isArray(rule[k]) && !rule[k].length) delete rule[k];
    }
    if (Object.keys(rule).length) next[model] = rule;
    else delete next[model];
  }
  panel._busy.add("customizes");
  panel._render();
  try {
    await panel._ws(WS.CUSTOMIZES_SET, { customizes: next });
    s.customizes = await panel._ws(WS.CUSTOMIZES_GET);
    delete s.lazyDraft.customizes;
    panel._toast(panel.t.saved);
  } finally {
    panel._busy.delete("customizes");
  }
  return panel._render();
}
