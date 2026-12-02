// Lazy-loaded State Grid (95598) & Energy integration view.

const L = {
  zh: {
    title: "国家电网 · 能源面板直连",
    hint: "集成 95598 纯 HTTP 登录（每日限额防锁号）、峰谷/阶梯电价与 HA 能源长期统计。验证码/短信浏览器兜底保留在外部脚本。",
    enabled: "启用定时同步",
    account: "95598 账号/手机号",
    password: "密码（留空保留已存）",
    tariff: "电价方案",
    t_auto: "自动匹配",
    t_res: "福建居民·峰谷阶梯",
    t_ev: "福建充电桩·峰谷",
    fresh: "缓存新鲜度(小时)",
    save: "保存配置",
    sync: "立即同步",
    balance: "账户余额",
    month_kwh: "本月用电",
    month_cost: "本月估算电费",
    projected: "预计整月",
    tier: "当前阶梯",
    last_day: "最近日用电",
    budget: "今日登录额度",
    last_sync: "上次同步",
    no_accts: "暂无已同步户号。配置账号密码后点击「立即同步」，数据将直接写入 HA 能源面板。",
    stat_ids: "能源统计源",
  },
  en: {
    title: "State Grid (95598) & Energy",
    hint: "In-process 95598 HTTP client with daily login budget, tiered/TOU billing, and native HA Energy statistics. Browser captcha fallback stays standalone outside UniHome.",
    enabled: "Auto sync",
    account: "95598 Account",
    password: "Password (blank keeps saved)",
    tariff: "Tariff preset",
    t_auto: "Auto detect",
    t_res: "Resident Tier+TOU",
    t_ev: "EV Charger TOU",
    fresh: "Freshness (h)",
    save: "Save",
    sync: "Sync now",
    balance: "Balance",
    month_kwh: "Month kWh",
    month_cost: "Month cost",
    projected: "Projected",
    tier: "Current tier",
    last_day: "Latest day",
    budget: "Daily login budget",
    last_sync: "Last sync",
    no_accts: "No synced utility accounts yet. Save credentials and click Sync now to populate HA Energy.",
    stat_ids: "Energy statistic IDs",
  },
};

function loc(lang) {
  return lang && lang.startsWith("zh") ? L.zh : L.en;
}

function escHtml(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtTs(ts) {
  if (!ts) return "–";
  const d = new Date(ts * 1000);
  return isNaN(d) ? "–" : d.toLocaleString();
}

export function render({ data, busy, esc = escHtml, icon, lang, draft }) {
  const s = loc(lang);
  if (!data) return `<div class="empty">${icon("refresh", 40, "spin")}<p>Loading…</p></div>`;
  const d = draft || {};
  const enabled = d.enabled !== undefined ? !!d.enabled : !!data.enabled;
  const account = d.account !== undefined ? d.account : "";
  const password = d.password !== undefined ? d.password : "";
  const tariff = d.tariff_override !== undefined ? d.tariff_override : (data.tariff_override || "");
  const fresh = d.fresh_hours !== undefined ? d.fresh_hours : (data.fresh_hours || 8);
  const b = data.daily_budget || {};
  const isBusy = busy && busy.has("sgcc_sync");

  const accts = (data.accounts || []).length
    ? `<div class="grid gd">${data.accounts.map((a) => {
      const m = a.month || {};
      return `<article class="card">
        <h2>${icon("flash", 20)}<span>${esc(a.tag)}</span><span class="sp"></span>
        ${a.balance != null ? `<span class="pill ${Number(a.balance) >= 0 ? "ok" : "err"}">¥${Number(a.balance).toFixed(2)}</span>` : ""}</h2>
        <div class="muted" style="font-size:12px;margin-bottom:8px">${esc(a.org_name || "95598")} · ${esc(m.tariff || "")}</div>
        <div class="kv">
          <span>${esc(s.month_kwh)}</span><span class="num">${m.usage ?? "–"} kWh</span>
          <span>${esc(s.month_cost)}</span><span class="num">¥${m.cost ?? "–"}</span>
          <span>${esc(s.projected)}</span><span class="num">${m.projected_usage ?? "–"} kWh · ¥${m.projected_cost ?? "–"}</span>
          <span>${esc(s.tier)}</span><span>${esc(m.tier_name || "–")}</span>
          <span>${esc(s.last_day)}</span><span class="num">${a.last_day_usage ?? "–"} kWh (${esc(a.last_day_date || "–")})</span>
        </div>
        <div class="muted" style="font-size:11px;margin-top:8px">${esc(s.stat_ids)}: <code>${esc(a.statistic_usage_id)}</code>, <code>${esc(a.statistic_cost_id)}</code></div>
      </article>`;
    }).join("")}</div>`
    : `<p class="muted">${esc(s.no_accts)}</p>`;

  return `
<article class="card" style="margin-bottom:16px">
  <h2>${icon("flash", 20)}${esc(s.title)}<span class="sp"></span>
    <span class="pill pri num">${esc(s.budget)}: ${b.remaining ?? 0}/${b.budget ?? 2}</span>
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="sync" ${isBusy ? "disabled" : ""}>${isBusy ? icon("refresh", 14, "spin") : icon("refresh", 14)}${esc(s.sync)}</button>
  </h2>
  <p class="muted" style="margin:0 0 14px;font-size:13px">${esc(s.hint)}</p>
  ${data.last_error ? `<div class="banner err" style="margin-bottom:12px">${icon("alert-circle-outline", 16)}<div>${esc(data.last_error)}</div></div>` : ""}
  <div class="form-grid" style="margin-bottom:14px">
    <label class="field"><span>${esc(s.account)}${data.account_masked ? ` <span class="pill">${esc(data.account_masked)}</span>` : ""}</span>
      <input data-bind="lazy.energy.account" value="${esc(account)}" placeholder="138..." autocomplete="username" autocorrect="off" autocapitalize="none" spellcheck="false">
    </label>
    <label class="field"><span>${esc(s.password)}${data.has_password ? ` <span class="pill ok">✓</span>` : ""}</span>
      <input type="password" data-bind="lazy.energy.password" value="${esc(password)}" autocomplete="new-password">
    </label>
    <label class="field"><span>${esc(s.tariff)}</span>
      <select data-bind="lazy.energy.tariff_override">
        <option value="" ${tariff === "" ? "selected" : ""}>${esc(s.t_auto)}</option>
        <option value="fj_resident_tou" ${tariff === "fj_resident_tou" ? "selected" : ""}>${esc(s.t_res)}</option>
        <option value="fj_ev_tou" ${tariff === "fj_ev_tou" ? "selected" : ""}>${esc(s.t_ev)}</option>
      </select>
    </label>
    <label class="field"><span>${esc(s.fresh)}</span>
      <input type="number" min="1" max="48" inputmode="numeric" data-bind="lazy.energy.fresh_hours" value="${esc(fresh)}">
    </label>
  </div>
  <div class="card-foot">
    <label class="tog-row"><input type="checkbox" switch role="switch" class="sw" data-bind="lazy.energy.enabled" ${enabled ? "checked" : ""}><span>${esc(s.enabled)}</span></label>
    <span class="muted" style="font-size:12px">${esc(s.last_sync)}: ${esc(fmtTs(data.last_sync_at))}</span>
    <span class="sp"></span>
    <button type="button" class="btn sm pri" data-a="lazy" data-mod="energy" data-fn="save">${esc(s.save)}</button>
  </div>
</article>
${accts}`;
}

export async function handleAction({ fn, panel, WS }) {
  const s = panel._s;
  const d = (s.lazyDraft && s.lazyDraft.energy) || {};
  const cur = s.energy || {};
  if (fn === "save") {
    const r = await panel._ws(WS.SGCC_SAVE, {
      enabled: d.enabled !== undefined ? !!d.enabled : !!cur.enabled,
      account: d.account !== undefined ? d.account : "",
      password: d.password !== undefined ? d.password : "",
      keep_password: !d.password && !!cur.has_password,
      tariff_override: d.tariff_override !== undefined ? d.tariff_override : (cur.tariff_override || ""),
      fresh_hours: Number(d.fresh_hours !== undefined ? d.fresh_hours : (cur.fresh_hours || 8)),
    });
    if (r && r.sgcc) s.energy = r.sgcc;
    if (s.lazyDraft) delete s.lazyDraft.energy;
    panel._toast(panel.t.saved);
    return panel._render();
  }
  if (fn === "sync") {
    if (panel._busy.has("sgcc_sync")) return;
    panel._busy.add("sgcc_sync");
    panel._render();
    try {
      const r = await panel._ws(WS.SGCC_SYNC, { force: true });
      if (r && r.status) s.energy = r.status;
      panel._toast(panel.t.saved);
    } finally {
      panel._busy.delete("sgcc_sync");
    }
    return panel._render();
  }
}
