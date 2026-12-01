// UniHome sidebar panel. Vanilla web component, no build step.
// Talks only to Home Assistant's WebSocket API (commands under "unihome/").
// All untrusted text (device names, logs) is inserted with textContent, never innerHTML.

const CONFIRM_WORD = "I-UNDERSTAND";

const I18N = {
  zh: {
    title: "UniHome", devices: "设备", cloud: "云端登录", root: "网关 Root", links: "连接",
    ble: "BLE 密钥", logs: "日志", settings: "设置", status: "状态",
    name: "名称", room: "房间", model: "型号", online: "在线", path: "通道", latency: "延迟",
    yes: "是", no: "否", unknown: "未知", search: "搜索设备", none: "没有设备",
    region: "服务器", start_login: "开始扫码登录", scan: "用米家 App 扫描二维码", open_link: "或在浏览器打开登录链接",
    logged_in: "已登录", not_logged_in: "未登录", login_ok: "登录成功，正在导入设备…", waiting: "等待扫码…",
    detect: "检测可 Root 的网关", host: "地址", gw_model: "型号（可选）", plan: "生成计划（只预览，不执行）",
    plan_hint: "这是将要在网关上执行的命令。只有在下面输入确认词后才会真正执行。",
    confirm_label: `输入 ${CONFIRM_WORD} 以确认执行`, execute: "执行", executed: "已执行",
    xh_host: "xiaomihub 地址（留空自动）", xh_port: "MQTT 端口（0 = 自动）",
    central: "中枢网关（mDNS 只浏览，不广播）", add: "添加", remove: "删除", port: "端口",
    mac: "MAC", key: "Bindkey（32 位十六进制）", save: "保存", saved: "已保存，集成正在重新加载",
    transports: "通道开关", poll: "轮询间隔（秒，0 = 关闭）", log_level: "日志级别",
    connected: "已连接", disconnected: "未连接", errors: "错误", push: "推送", mode: "模式",
    entities: "实体", uptime: "运行时间", error: "出错了", not_supported: "此版本暂不支持",
    refresh: "刷新", lang: "English",
  },
  en: {
    title: "UniHome", devices: "Devices", cloud: "Cloud login", root: "Gateway root", links: "Links",
    ble: "BLE keys", logs: "Logs", settings: "Settings", status: "Status",
    name: "Name", room: "Room", model: "Model", online: "Online", path: "Path", latency: "Latency",
    yes: "yes", no: "no", unknown: "unknown", search: "Search devices", none: "No devices",
    region: "Server", start_login: "Start QR login", scan: "Scan the QR code with the Mi Home app", open_link: "or open the login link",
    logged_in: "Logged in", not_logged_in: "Not logged in", login_ok: "Logged in, importing devices…", waiting: "Waiting for scan…",
    detect: "Detect rootable gateways", host: "Host", gw_model: "Model (optional)", plan: "Make plan (preview only)",
    plan_hint: "These commands would run on the gateway. Nothing runs until you type the confirm word below.",
    confirm_label: `Type ${CONFIRM_WORD} to run it`, execute: "Run", executed: "Done",
    xh_host: "xiaomihub host (empty = auto)", xh_port: "MQTT port (0 = auto)",
    central: "Central hubs (mDNS browse only, never advertised)", add: "Add", remove: "Remove", port: "Port",
    mac: "MAC", key: "Bindkey (32 hex digits)", save: "Save", saved: "Saved, reloading the integration",
    transports: "Transports", poll: "Poll interval (s, 0 = off)", log_level: "Log level",
    connected: "connected", disconnected: "disconnected", errors: "errors", push: "push", mode: "Mode",
    entities: "Entities", uptime: "Uptime", error: "Error", not_supported: "Not available in this build",
    refresh: "Refresh", lang: "中文",
  },
};

const TABS = ["devices", "cloud", "root", "links", "ble", "logs", "settings", "status"];

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked") el.checked = !!v;
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

const CSS = `
:host{display:block;font-family:var(--paper-font-body1_-_font-family,system-ui,sans-serif);
  color:var(--primary-text-color,#222);background:var(--primary-background-color,#fafafa);min-height:100vh}
header{display:flex;align-items:center;gap:12px;padding:12px 16px;background:var(--app-header-background-color,#03a9f4);
  color:var(--app-header-text-color,#fff)}
header h1{font-size:20px;margin:0;flex:1;font-weight:400}
nav{display:flex;flex-wrap:wrap;gap:4px;padding:8px 16px;border-bottom:1px solid var(--divider-color,#ddd)}
nav button{border:0;background:none;padding:8px 12px;border-radius:16px;cursor:pointer;color:inherit;font:inherit}
nav button.on{background:var(--primary-color,#03a9f4);color:var(--text-primary-color,#fff)}
main{padding:16px;max-width:1100px}
table{border-collapse:collapse;width:100%;background:var(--card-background-color,#fff)}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--divider-color,#eee);font-size:14px;vertical-align:top}
.card{background:var(--card-background-color,#fff);border-radius:8px;padding:16px;margin-bottom:16px;
  box-shadow:var(--ha-card-box-shadow,0 1px 3px rgba(0,0,0,.15))}
label{display:block;margin:8px 0 4px;font-size:13px;color:var(--secondary-text-color,#666)}
input,select{font:inherit;padding:6px 8px;border:1px solid var(--divider-color,#ccc);border-radius:4px;
  background:var(--card-background-color,#fff);color:inherit}
button.act{font:inherit;padding:6px 14px;border-radius:4px;border:0;cursor:pointer;margin:8px 8px 0 0;
  background:var(--primary-color,#03a9f4);color:var(--text-primary-color,#fff)}
button.act[disabled]{opacity:.5;cursor:default}
button.danger{background:var(--error-color,#db4437)}
pre{white-space:pre-wrap;word-break:break-all;background:var(--secondary-background-color,#f0f0f0);padding:8px;
  border-radius:4px;font-size:12px;max-height:60vh;overflow:auto}
.ok{color:var(--success-color,#43a047)} .bad{color:var(--error-color,#db4437)} .muted{color:var(--secondary-text-color,#888)}
.msg{margin:8px 0}
img.qr{width:220px;height:220px;image-rendering:pixelated;background:#fff;padding:8px}
`;

class UniHomePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = "devices";
    this._devices = new Map();
    this._status = null;
    this._settings = null;
    this._logs = [];
    this._filter = "";
    this._msg = "";
    this._plan = null;
    this._detect = null;
    this._login = null;
    this._unsub = null;
    this._lang = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._lang) this._lang = (hass && hass.language && !hass.language.startsWith("zh")) ? "en" : "zh";
    if (first) this._connect();
  }
  get hass() { return this._hass; }
  set narrow(v) { this._narrow = v; }
  set panel(v) { this._panel = v; }

  t(k) { return (I18N[this._lang] || I18N.zh)[k] || I18N.en[k] || k; }

  connectedCallback() { this._render(); }
  disconnectedCallback() {
    if (this._unsub) { this._unsub.then((u) => u && u()).catch(() => {}); this._unsub = null; }
    clearTimeout(this._pollTimer);
  }

  async _ws(type, extra = {}) {
    try {
      return await this._hass.connection.sendMessagePromise({ type, ...extra });
    } catch (err) {
      const code = err && err.code;
      this._msg = code === "not_supported" ? this.t("not_supported") : `${this.t("error")}: ${(err && err.message) || code || err}`;
      this._render();
      throw err;
    }
  }

  _connect() {
    if (!this._hass || this._unsub) return;
    this._unsub = this._hass.connection.subscribeMessage((m) => this._onPush(m), { type: "unihome/subscribe" });
    this._unsub.catch((e) => { this._msg = `${this.t("error")}: ${e && e.message}`; this._render(); });
    this._ws("unihome/settings_get").then((s) => { this._settings = s; this._render(); }).catch(() => {});
  }

  _onPush(m) {
    if (m.type === "snapshot") {
      this._devices = new Map((m.devices || []).map((d) => [d.did, d]));
      this._status = m.status || null;
    } else if (m.type === "devices") {
      for (const d of m.devices || []) this._devices.set(d.did, d);
      if (this._tab !== "devices") return;
    } else if (m.type === "log") {
      this._logs.push(m.log);
      if (this._logs.length > 500) this._logs.shift();
      if (this._tab !== "logs") return;
    } else if (m.type === "status") {
      this._status = m.status;
    }
    this._render();
  }

  _go(tab) {
    this._tab = tab; this._msg = "";
    if (tab === "logs") this._ws("unihome/logs", { limit: 300 }).then((r) => { this._logs = r.logs || []; this._render(); }).catch(() => {});
    if (tab === "status") this._ws("unihome/status").then((s) => { this._status = s; this._render(); }).catch(() => {});
    this._render();
  }

  _render() {
    const root = this.shadowRoot;
    // keep focus/typing in inputs: only rebuild the main area
    root.replaceChildren(
      h("style", {}, CSS),
      h("header", {}, h("h1", {}, this.t("title")),
        h("button", { class: "act", onclick: () => { this._lang = this._lang === "zh" ? "en" : "zh"; this._render(); } }, this.t("lang"))),
      h("nav", {}, TABS.map((k) => h("button", { class: k === this._tab ? "on" : "", onclick: () => this._go(k) }, this.t(k)))),
      h("main", {}, this._msg ? h("div", { class: "msg bad" }, this._msg) : null, this[`_view_${this._tab}`]()),
    );
  }

  _yes(v) { return v === true ? h("span", { class: "ok" }, this.t("yes")) : v === false ? h("span", { class: "bad" }, this.t("no")) : h("span", { class: "muted" }, this.t("unknown")); }

  // ---------------------------------------------------------------- views
  _view_devices() {
    const q = this._filter.toLowerCase();
    const rows = [...this._devices.values()]
      .filter((d) => !q || `${d.name} ${d.model} ${d.room || ""} ${d.did}`.toLowerCase().includes(q))
      .sort((a, b) => (a.room || "").localeCompare(b.room || "") || (a.name || "").localeCompare(b.name || ""));
    const search = h("input", { placeholder: this.t("search"), value: this._filter,
      oninput: (e) => { this._filter = e.target.value; clearTimeout(this._ft); this._ft = setTimeout(() => this._render(), 250); } });
    if (!rows.length) return [search, h("p", { class: "muted" }, this.t("none"))];
    return [search, h("table", {},
      h("tr", {}, ["name", "room", "model", "online", "path", "latency"].map((k) => h("th", {}, this.t(k)))),
      rows.map((d) => h("tr", {},
        h("td", {}, d.name, h("div", { class: "muted" }, d.did)),
        h("td", {}, d.room || ""),
        h("td", {}, d.model || ""),
        h("td", {}, this._yes(d.online)),
        h("td", {}, (d.path || []).join(" → ")),
        h("td", {}, Object.entries(d.latency_ms || {}).filter(([, v]) => v != null).map(([k, v]) => `${k} ${Number(v).toFixed(1)} ms`).join(", ")),
      )))];
  }

  _view_cloud() {
    const st = this._status || {};
    const regions = (this._settings && this._settings.choices.cloud_region) || ["cn"];
    const cur = (this._settings && this._settings.settings.cloud_region) || "cn";
    const region = h("select", {}, regions.map((r) => h("option", { value: r, selected: r === cur }, r)));
    const box = h("div", {});
    const lg = this._login;
    if (lg) {
      if (typeof lg.qr === "string" && lg.qr.startsWith("data:image/")) box.append(h("img", { class: "qr", src: lg.qr, alt: "QR" }));
      box.append(h("p", {}, this.t("scan")));
      if (typeof lg.url === "string" && /^https:\/\//.test(lg.url)) box.append(h("a", { href: lg.url, target: "_blank", rel: "noopener noreferrer" }, this.t("open_link")));
      box.append(h("p", { class: lg.done ? "ok" : "muted" }, lg.done ? this.t("login_ok") : (lg.error || this.t("waiting"))));
    }
    return h("div", { class: "card" },
      h("p", {}, st.cloud_logged_in ? h("span", { class: "ok" }, this.t("logged_in")) : h("span", { class: "muted" }, this.t("not_logged_in"))),
      h("label", {}, this.t("region")), region,
      h("div", {}, h("button", { class: "act", onclick: () => this._startLogin(region.value) }, this.t("start_login"))),
      box);
  }

  async _startLogin(region) {
    clearTimeout(this._pollTimer);
    try { this._login = await this._ws("unihome/cloud_login_start", { region }); } catch (e) { return; }
    this._render();
    const poll = async () => {
      if (!this._login || this._login.done || !this._login.session) return;
      try {
        const r = await this._ws("unihome/cloud_login_poll", { session: this._login.session });
        Object.assign(this._login, r || {});
        this._render();
        if (r && (r.done || r.error)) return;
      } catch (e) { return; }
      this._pollTimer = setTimeout(poll, 2000);
    };
    this._pollTimer = setTimeout(poll, 2000);
  }

  _view_root() {
    const host = h("input", { placeholder: "192.0.2.10" });
    const model = h("input", { placeholder: "" });
    const out = [];
    if (this._detect) {
      const gws = Array.isArray(this._detect) ? this._detect : (this._detect.gateways || []);
      out.push(h("table", {}, gws.map((g) =>
        h("tr", {}, h("td", {}, g.host || ""), h("td", {}, g.model || ""), h("td", {}, g.name || ""),
          h("td", {}, h("button", { class: "act", onclick: () => { host.value = g.host || ""; model.value = g.model || ""; } }, "→"))))));
    }
    if (this._plan) {
      const confirm = h("input", { placeholder: CONFIRM_WORD, autocomplete: "off" });
      const run = h("button", { class: "act danger", disabled: true, onclick: () => this._execute(this._plan._host, this._plan._model, confirm.value) }, this.t("execute"));
      confirm.addEventListener("input", () => { run.disabled = confirm.value !== CONFIRM_WORD; });
      out.push(h("div", { class: "card" }, h("p", {}, this.t("plan_hint")),
        h("pre", {}, JSON.stringify(this._plan, (k, v) => (k.startsWith("_") ? undefined : v), 2)),
        h("label", {}, this.t("confirm_label")), confirm, h("div", {}, run)));
    }
    return h("div", {},
      h("div", { class: "card" },
        h("button", { class: "act", onclick: async () => { try { this._detect = await this._ws("unihome/root_detect"); } catch (e) { return; } this._render(); } }, this.t("detect")),
        h("label", {}, this.t("host")), host,
        h("label", {}, this.t("gw_model")), model,
        h("div", {}, h("button", { class: "act", onclick: async () => {
          try { this._plan = await this._ws("unihome/root_plan", { host: host.value.trim(), model: model.value.trim() || undefined }); } catch (e) { return; }
          this._plan._host = host.value.trim(); this._plan._model = model.value.trim() || undefined; this._render();
        } }, this.t("plan")))),
      out);
  }

  async _execute(host, model, confirm) {
    if (confirm !== CONFIRM_WORD) return;
    try {
      const r = await this._ws("unihome/root_execute", { host, model, confirm });
      this._msg = ""; this._plan = null; this._detect = null;
      this._render();
      this.shadowRoot.querySelector("main").prepend(h("pre", {}, `${this.t("executed")}\n${JSON.stringify(r, null, 2)}`));
    } catch (e) { /* message shown */ }
  }

  _settingsBox(build) {
    if (!this._settings) return h("p", { class: "muted" }, "…");
    return build(this._settings.settings);
  }

  async _save(patch) {
    try {
      const r = await this._ws("unihome/settings_set", { settings: patch });
      this._settings.settings = r.settings;
      this._msg = ""; this._render();
      this.shadowRoot.querySelector("main").prepend(h("div", { class: "msg ok" }, this.t("saved")));
    } catch (e) { /* message shown */ }
  }

  _view_links() {
    return this._settingsBox((s) => {
      const xh = h("input", { value: s.xiaomihub.host || "" });
      const xp = h("input", { type: "number", min: 0, max: 65535, value: s.xiaomihub.mqtt_port || 0 });
      const hosts = (s.central_hosts || []).map((c) => ({ ...c }));
      const list = h("table", {});
      const draw = () => list.replaceChildren(
        h("tr", {}, h("th", {}, this.t("host")), h("th", {}, this.t("port")), h("th", {})),
        hosts.map((c, i) => h("tr", {}, h("td", {}, c.host), h("td", {}, c.port),
          h("td", {}, h("button", { class: "act", onclick: () => { hosts.splice(i, 1); draw(); } }, this.t("remove"))))));
      draw();
      const nh = h("input", { placeholder: this.t("host") });
      const np = h("input", { type: "number", value: 8883, min: 1, max: 65535 });
      return [
        h("div", { class: "card" }, h("label", {}, this.t("xh_host")), xh, h("label", {}, this.t("xh_port")), xp,
          h("div", {}, h("button", { class: "act", onclick: () => this._save({ xiaomihub: { host: xh.value.trim(), mqtt_port: parseInt(xp.value || "0", 10) } }) }, this.t("save")))),
        h("div", { class: "card" }, h("p", {}, this.t("central")), list, nh, np,
          h("button", { class: "act", onclick: () => { if (nh.value.trim()) { hosts.push({ host: nh.value.trim(), port: parseInt(np.value, 10) || 8883 }); nh.value = ""; draw(); } } }, this.t("add")),
          h("div", {}, h("button", { class: "act", onclick: () => this._save({ central_hosts: hosts }) }, this.t("save")))),
      ];
    });
  }

  _view_ble() {
    return this._settingsBox((s) => {
      const keys = { ...(s.bindkeys || {}) };
      const list = h("table", {});
      const draw = () => list.replaceChildren(
        h("tr", {}, h("th", {}, this.t("mac")), h("th", {}, this.t("key")), h("th", {})),
        Object.entries(keys).map(([mac, k]) => h("tr", {}, h("td", {}, mac), h("td", {}, k),
          h("td", {}, h("button", { class: "act", onclick: () => { delete keys[mac]; draw(); } }, this.t("remove"))))));
      draw();
      const mac = h("input", { placeholder: "A4:C1:38:00:00:00" });
      const key = h("input", { placeholder: "0123456789abcdef0123456789abcdef", autocomplete: "off" });
      return h("div", { class: "card" }, list,
        h("label", {}, this.t("mac")), mac, h("label", {}, this.t("key")), key,
        h("div", {},
          h("button", { class: "act", onclick: () => { if (mac.value.trim() && key.value.trim()) { keys[mac.value.trim().toUpperCase()] = key.value.trim(); mac.value = ""; key.value = ""; draw(); } } }, this.t("add")),
          h("button", { class: "act", onclick: () => this._save({ bindkeys: keys }) }, this.t("save"))));
    });
  }

  _view_logs() {
    return h("div", {},
      h("button", { class: "act", onclick: () => this._go("logs") }, this.t("refresh")),
      h("pre", {}, this._logs.map((l) => `${new Date(l.ts * 1000).toLocaleTimeString()} ${l.level.toUpperCase()} ${l.name}: ${l.msg}`).join("\n")));
  }

  _view_settings() {
    return this._settingsBox((s) => {
      const ch = this._settings.choices;
      const toggles = {};
      const region = h("select", {}, ch.cloud_region.map((r) => h("option", { value: r, selected: r === s.cloud_region }, r)));
      const level = h("select", {}, ch.log_level.map((r) => h("option", { value: r, selected: r === s.log_level }, r)));
      const poll = h("input", { type: "number", min: 0, max: 3600, value: s.poll_interval });
      return h("div", { class: "card" },
        h("p", {}, `${this.t("mode")}: ${this._settings.mode || ""}`),
        h("label", {}, this.t("transports")),
        ch.transports.map((k) => {
          const cb = h("input", { type: "checkbox", checked: (s.transports[k] || {}).enabled !== false });
          toggles[k] = cb;
          return h("div", {}, h("label", { style: "display:inline" }, cb, " ", k));
        }),
        h("label", {}, this.t("region")), region,
        h("label", {}, this.t("poll")), poll,
        h("label", {}, this.t("log_level")), level,
        h("div", {}, h("button", { class: "act", onclick: () => this._save({
          transports: Object.fromEntries(Object.entries(toggles).map(([k, cb]) => [k, { enabled: cb.checked }])),
          cloud_region: region.value, poll_interval: parseInt(poll.value || "0", 10), log_level: level.value,
        }) }, this.t("save"))));
    });
  }

  _view_status() {
    const st = this._status;
    if (!st) return h("p", { class: "muted" }, "…");
    return h("div", {},
      h("div", { class: "card" },
        h("p", {}, `${this.t("mode")}: ${st.mode || ""} · ${this.t("devices")}: ${st.devices} · ${this.t("entities")}: ${st.entities} · ${this.t("uptime")}: ${st.uptime_s}s`),
        h("p", {}, st.cloud_logged_in ? this.t("logged_in") : this.t("not_logged_in"))),
      h("table", {},
        h("tr", {}, ["transports", "status", "latency", "errors", "push"].map((k) => h("th", {}, this.t(k)))),
        (st.transports || []).map((r) => h("tr", {},
          h("td", {}, r.kind),
          h("td", {}, r.connected ? h("span", { class: "ok" }, this.t("connected")) : h("span", { class: "bad" }, this.t("disconnected")), r.last_error ? h("div", { class: "muted" }, r.last_error) : null),
          h("td", {}, r.rtt_ms != null ? `${Number(r.rtt_ms).toFixed(1)} ms` : ""),
          h("td", {}, r.errors),
          h("td", {}, this._yes(r.push))))));
  }
}

if (!customElements.get("unihome-panel")) customElements.define("unihome-panel", UniHomePanel);
