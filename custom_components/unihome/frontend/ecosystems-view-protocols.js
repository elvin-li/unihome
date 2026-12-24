// Ecosystems zero-overhead protocol cards, LAN brands, Panasonic, and Haier sections.
import { bannerHtml, detailsBox, dotPill, draftOr, NO_AUTO, swRow } from "./view-utils.js";
import { PROTO_ICONS } from "./ecosystems-view-i18n.js";
import { bf, bs, eb, ecoBox, fsBlock, subBox } from "./ecosystems-view-ui.js";

export function protoFields(pid, cfg, hints, d, s, esc) {
  const fld = s.fields;
  const val = (k, fb) => draftOr(d, k, fb);
  switch (pid) {
    case "thread":
      return `<div class="form-grid">
        ${bf(esc, fld.otbr_url, "thread_otbr_url", val("thread_otbr_url", cfg.otbr_url || hints.otbr_url || ""), { fCls: "span2", ph: hints.otbr_url || "http://homeassistant.local:8081" })}
        ${bf(esc, fld.dataset_name, "thread_dataset", val("thread_dataset", cfg.dataset_name || ""), { fCls: "span2", ph: "MyThreadNetwork", attrs: 'autocomplete="off"' })}
      </div>`;
    case "zigbee":
      return `<div class="form-grid">
        ${bs(esc, fld.zigbee_backend, "zigbee_backend", val("zigbee_backend", cfg.backend || "auto"), [["auto", fld.z_auto], ["zha", "ZHA"], ["zigbee2mqtt", "Zigbee2MQTT"], ["deconz", "deCONZ"]])}
        ${bf(esc, fld.zigbee_topic, "zigbee_mqtt_topic", val("zigbee_mqtt_topic", cfg.mqtt_topic || "zigbee2mqtt"), { ph: "zigbee2mqtt" })}
        ${bf(esc, fld.zigbee_z2m_url, "zigbee_z2m_url", val("zigbee_z2m_url", cfg.z2m_url || ""), { fCls: "span2", ph: "http://10.0.0.10:8080" })}
      </div>`;
    case "aqara":
      return `<div class="form-grid">
        ${bs(esc, fld.aqara_mode, "aqara_enabled", val("aqara_enabled", cfg.enabled || "auto"), [["auto", fld.tri_auto], ["on", fld.tri_on], ["off", fld.tri_off]])}
        ${bf(esc, fld.aqara_password, "aqara_password", val("aqara_password", ""), { type: "password", ph: cfg.has_password ? "***" : "", attrs: 'autocomplete="new-password"' })}
        ${bf(esc, fld.aqara_hosts, "aqara_hosts", val("aqara_hosts", (cfg.hosts || []).join(", ")), { fCls: "span2", ph: "10.0.0.6, 10.0.0.7" })}
      </div>`;
    case "matter":
      return `<div class="form-grid">${bf(esc, fld.matter_url, "matter_server_url", val("matter_server_url", cfg.server_url || hints.server_url || ""), { fCls: "span2", ph: hints.server_url || "ws://10.0.0.10:5580/ws" })}</div>`;
    case "homekit":
      return swRow('data-bind="lazy.ecosystems.homekit_bridges"', d.homekit_bridges !== undefined ? !!d.homekit_bridges : (cfg.include_bridges !== false), fld.homekit_bridges, esc);
    case "lan_iot":
      return `<div class="form-grid">
        ${bf(esc, fld.lan_mqtt_host, "lan_mqtt_host", val("lan_mqtt_host", cfg.mqtt_host || hints.mqtt_host || ""), { ph: hints.mqtt_host || "10.0.0.10", attrs: `${NO_AUTO} inputmode="decimal"` })}
        ${bf(esc, fld.lan_mqtt_port, "lan_mqtt_port", val("lan_mqtt_port", cfg.mqtt_port || hints.mqtt_port || 1883), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
      </div>`;
    default:
      return "";
  }
}

export function renderProtocolCard(pid, proto, s, { busy, draft, protoProbe, esc, icon, isZh }) {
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
    const brandOrDom = dv.brand || dv.domain;
    const sub = [brandOrDom ? esc(brandOrDom) : "", dv.model ? `<code>${esc(dv.model)}</code>` : ""].filter(Boolean).join(" · ");
    return `<div class="kv"><span>${esc(dv.name || "–")}${sub ? ` <small class="muted">(${sub})</small>` : ""}</span><span class="num muted">${dv.entity_count ? `${esc(dv.entity_count)} ${esc(s.entities)}` : "–"}</span></div>`;
  };

  const headList = devs.slice(0, 2).map(devRow).join("");
  const tailList = devs.slice(2);
  const hubPills = hubs.length
    ? `<div class="meta-line" style="margin-top:2px"><span>${esc(s.hubs_discovered)}:</span>${hubs.map((h) => `<span class="pill ${h.running ? "ok" : ""}"><span class="dot" aria-hidden="true"></span><code>${esc(h.host)}</code>${h.name ? ` · ${esc(h.name)}` : ""} (${esc(h.running ? s.running : s.idle)})</span>`).join("")}</div>`
    : "";
  const entryPills = entries.length
    ? `<div class="meta-line" style="margin-top:2px">${entries.slice(0, 4).map((e) => `<span class="pill">${esc(e.label || e.domain)}: ${esc(e.title)}</span>`).join("")}</div>`
    : "";

  const fieldsHtml = protoFields(pid, cfg, hints, draft || {}, s, esc);
  const pa = `data-proto="${esc(pid)}"`;
  const activeSummaryInner = isOn ? `${entryPills}${hubPills}${headList ? `<div class="kv-rows">${headList}</div>` : ""}${tailList.length ? subBox(icon, false, `<span>${esc(s.more_devices)} (${tailList.length})</span>`, `<div class="kv-rows">${tailList.map(devRow).join("")}</div>`, "", "margin:0") : ""}` : "";
  return `<article class="card eco-proto-card${isOn ? "" : " is-off"}">
    <h2>${icon(PROTO_ICONS[pid] || "hub", 20)}<span class="eco-hd-title" title="${esc(tProto.name)}">${esc(tProto.name)}</span>
      <span class="eco-hd-ctl">
        ${dotPill(esc(isOn ? (proto.ha_detected ? s.ha_detected : s.enabled_on) : s.enabled_off), isOn ? (proto.ha_detected ? "ok" : "pri") : "")}
        ${count ? `<span class="pill pri num">${esc(count)}</span>` : ""}
        <button type="button" class="tog ${isOn ? "on" : ""}" aria-pressed="${isOn}" data-a="lazy" data-mod="ecosystems" data-fn="proto_toggle" ${pa} data-next="${isOn ? "0" : "1"}" ${isBusy ? "disabled" : ""} title="${esc(isOn ? s.enabled_on : s.enabled_off)}"></button>
      </span>
    </h2>
    <div class="eco-proto-body">
      <p class="muted" style="margin:0;font-size:12.5px">${esc(isOn ? tProto.desc : s.proto_disabled_msg)}</p>
      ${activeSummaryInner ? `<div class="eco-proto-summary">${activeSummaryInner}</div>` : ""}
      ${pr ? bannerHtml(icon, pr.reachable ? "ok" : "err", `<b>${esc(pr.reachable ? s.probe_ok : s.probe_fail)}</b>${pr.reachable && pr.rtt_ms != null ? ` · <span class="num">${esc(pr.rtt_ms)} ${isZh ? "毫秒" : "ms"}</span>` : ""}${pr.detail ? ` · ${esc(pr.detail)}` : ""}${!pr.reachable && pr.error ? ` (${esc(pr.error)})` : ""}`, { style: "margin:2px 0 0", cls: pr.reachable ? "" : "eco-err-msg", title: !pr.reachable && pr.error ? esc(pr.error) : "" }) : ""}
    </div>
    <div class="eco-card-bottom">
      ${subBox(icon, isOpen, `${icon("shield-key-outline", 15)}<span>${esc(s.config_btn)}</span>`, `
          ${fieldsHtml}
          <div class="card-foot" style="margin-top:0;padding-top:8px">
            ${eb("proto_probe", esc(s.probe), { ic: isBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), attrs: pa, dis: isBusy || !isOn })}
            ${fieldsHtml ? eb("proto_save", esc(s.save), { cls: "pri", ic: icon("check", 15), attrs: pa, dis: isBusy }) : ""}
          </div>`, `lazy.ecosystems.${openKey}`, "margin:0")}
    </div>
  </article>`;
}

export const LAN_BRAND_META = {
  gree: { zh: "格力 (UDP 7000)", en: "Gree (UDP 7000)", port: 7000 },
  midea: { zh: "美的 / VRF (6444)", en: "Midea / VRF (6444)", port: 6444 },
  daikin: { zh: "大金 (HTTP)", en: "Daikin (HTTP)", port: 80 },
  broadlink: { zh: "奥克斯 / 博联 (UDP 80)", en: "AUX / Broadlink (UDP 80)", port: 80 },
  tuya: { zh: "涂鸦本地 (TCP 6668)", en: "Tuya Local (TCP 6668)", port: 6668 },
  homeconnect: { zh: "博西家电 (Home Connect LAN)", en: "Home Connect LAN (Bosch/Siemens)", port: 443 },
  tplink: { zh: "TP-Link Kasa / Tapo (9999)", en: "TP-Link Kasa / Tapo (9999)", port: 9999 },
  shelly: { zh: "Shelly Gen1/2/3 (HTTP)", en: "Shelly Gen1/2/3 (HTTP)", port: 80 },
  yeelight: { zh: "Yeelight Wi-Fi (TCP 55443)", en: "Yeelight Wi-Fi (TCP 55443)", port: 55443 },
  wiz: { zh: "WiZ 智能照明 (UDP 38899)", en: "WiZ Lighting (UDP 38899)", port: 38899 },
  hue: { zh: "Philips Hue Bridge (CLIP v2)", en: "Philips Hue Bridge (CLIP v2)", port: 443 },
  panasonic: { zh: "松下本地 (ECHONET / TaiSEIA)", en: "Panasonic Local (ECHONET / TaiSEIA)", port: 3610 },
};
export const LAN_BRAND_ORDER = [
  "gree", "midea", "daikin", "broadlink", "tuya", "homeconnect",
  "tplink", "shelly", "yeelight", "wiz", "hue", "panasonic",
];

export function renderLanBrandsCard(data, hd, busy, s, esc, icon, isZh) {
  const lb = data.lan_brands || {};
  const brands = lb.brands || {};
  const scanRes = hd.lan_scan || null;
  const rawDiscovered = (scanRes && Array.isArray(scanRes.discovered)) ? scanRes.discovered : (Array.isArray(lb.discovered) ? lb.discovered : []);
  const discovered = rawDiscovered.filter((dv) => dv && !dv.configured && LAN_BRAND_ORDER.includes(dv.brand));
  const rawHints = Array.isArray(lb.ha_hints) ? lb.ha_hints : [];
  const hints = rawHints.filter((h) => h && !h.configured && (LAN_BRAND_ORDER.includes(h.brand) || h.brand === "haier"));
  const lbBusy = busy && busy.has("lan_brands");
  const curBrand = LAN_BRAND_ORDER.includes(hd.lb_brand) ? hd.lb_brand : "gree";
  const defPort = (LAN_BRAND_META[curBrand] && LAN_BRAND_META[curBrand].port) || 7000;
  const lbHost = draftOr(hd, "lb_host");
  const lbFields = [
    [s.lan_host, "lb_host", lbHost, { ph: "10.0.0.20", attrs: `${NO_AUTO} inputmode="decimal"` }],
    [s.lan_port, "lb_port", draftOr(hd, "lb_port", defPort), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' }],
    [s.lan_name, "lb_name", draftOr(hd, "lb_name"), { attrs: 'autocomplete="off"' }],
    [s.lan_dev_id, "lb_dev_id", draftOr(hd, "lb_dev_id"), {}],
    [s.lan_mac, "lb_mac", draftOr(hd, "lb_mac"), {}],
    [s.lan_ver, "lb_ver", draftOr(hd, "lb_ver", curBrand === "tuya" ? "3.3" : ""), { ph: "3.3 / 2" }],
    [s.lan_model, "lb_model", draftOr(hd, "lb_model"), {}],
    [s.lan_token, "lb_token", draftOr(hd, "lb_token"), { type: "password", attrs: 'autocomplete="new-password"' }],
    [s.lan_key, "lb_key", draftOr(hd, "lb_key"), { type: "password", attrs: 'autocomplete="new-password"' }],
  ];
  if (curBrand === "tplink" || curBrand === "shelly") {
    lbFields.push([s.lan_username, "lb_user", draftOr(hd, "lb_user"), {}], [s.lan_password, "lb_pass", draftOr(hd, "lb_pass"), { type: "password", attrs: 'autocomplete="new-password"' }]);
  }
  const probeRes = hd.lan_probe || null;

  const activeBrandTiles = [];
  let idleBrandCnt = 0;
  for (const b of LAN_BRAND_ORDER) {
    const info = brands[b] || {};
    const cnt = Array.isArray(info.devices) ? info.devices.length : 0;
    const onl = info.online_count || 0;
    if (cnt > 0) {
      const lbl = isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en;
      activeBrandTiles.push(`<div class="eco-strip-item"><span>${esc(lbl)}</span><span class="pill ${onl > 0 ? "ok" : "pri"}">${esc(cnt)}${onl > 0 ? ` · ${esc(onl)} ${esc(s.lan_online)}` : ""}</span></div>`);
    } else idleBrandCnt++;
  }
  const brandPills = activeBrandTiles.length
    ? `<div class="eco-strip">${activeBrandTiles.join("")}${idleBrandCnt ? `<div class="eco-strip-item"><span class="muted">${esc(isZh ? `+ ${idleBrandCnt} 个待添加支持品牌` : `+ ${idleBrandCnt} more supported`)}</span></div>` : ""}</div>`
    : `<div class="meta-line mb10"><span class="pill">${esc(isZh ? `支持 ${LAN_BRAND_ORDER.length} 个主流局域网直连品牌（按需下方添加）` : `${LAN_BRAND_ORDER.length} LAN brands supported`)}</span></div>`;

  const configuredRows = LAN_BRAND_ORDER.flatMap((b) => {
    const info = brands[b] || {};
    const bLbl = isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en;
    return (info.devices || []).map((dv) => {
      const ba = `data-brand="${esc(b)}" data-host="${esc(dv.host)}" data-devid="${esc(dv.device_id || "")}"`;
      return `<div class="row">
      <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><span class="pill">${esc(bLbl)}</span> <code>${esc(dv.host)}:${esc(dv.port ?? defPort)}</code>${dv.device_id ? ` · <code>${esc(dv.device_id)}</code>` : ""}${dv.has_local_key || dv.has_key || dv.has_token ? ` <span class="pill ok">${icon("lock", 12)} ${esc(isZh ? "已配密钥" : "Keyed")}</span>` : ""}</small></div>
      <div class="acts">
        ${eb("lan_edit", esc(s.lan_edit), { attrs: ba })}
        ${eb("lan_probe", esc(s.lan_probe), { attrs: `${ba} data-port="${esc(dv.port ?? defPort)}"`, dis: lbBusy })}
        ${eb("lan_delete", esc(s.lan_del), { cls: "danger-ghost", attrs: ba, dis: lbBusy })}
      </div>
    </div>`;
    });
  }).join("");

  const discList = discovered.length || hints.length ? fsBlock(icon, "magnify", `${esc(s.lan_disc_title)} (${discovered.length || hints.length})`, `
    ${discovered.map((dv) => {
      const da = `data-brand="${esc(dv.brand)}" data-host="${esc(dv.host)}" data-port="${esc(dv.port || "")}" data-name="${esc(dv.name || "")}" data-devid="${esc(dv.device_id || "")}"`;
      const daFull = `${da} data-mac="${esc(dv.mac || "")}" data-model="${esc(dv.model || "")}" data-ver="${esc(dv.version || "")}"`;
      return `<div class="row">
      <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><span class="pill">${esc(dv.brand)}</span> <code>${esc(dv.host)}:${esc(dv.port ?? "")}</code>${dv.device_id ? ` · <code>${esc(dv.device_id)}</code>` : ""}${dv.configured ? ` · <span class="pill ok">${esc(s.lan_configured)}</span>` : (dv.ready_zero_key ? ` · <span class="pill pri">${esc(s.lan_ready)}</span>` : ` · <span class="pill warn">${esc(s.lan_need_key)}</span>`)}${dv.ha_has_credentials ? ` · <span class="pill">${esc(s.lan_ha_cred)}</span>` : ""}</small></div>
      <div class="acts">
        ${LAN_BRAND_ORDER.includes(dv.brand) && dv.ready_zero_key && !dv.configured ? eb("lan_add_ready", esc(s.lan_add), { cls: "pri", attrs: daFull, dis: lbBusy }) : ""}
        ${dv.brand === "hue" && !dv.configured ? eb("lan_hue_pair", esc(s.lan_hue_pair), { cls: "pri", ic: icon("key-variant", 14), attrs: `${da} data-port="${esc(dv.port || 443)}"`, dis: lbBusy }) : ""}
        ${LAN_BRAND_ORDER.includes(dv.brand) ? eb("lan_pick_disc", esc(s.lan_fill), { attrs: daFull }) : ""}
      </div>
    </div>`;
    }).join("")}
    ${!discovered.length && hints.map((h) => `<div class="row">
      <div class="name"><b>${esc(h.name || h.title || h.host)}</b><small><span class="pill">${esc(h.brand)}</span> <code>${esc(h.host)}</code>${h.has_credentials ? ` · <span class="pill ok">${esc(s.lan_ha_cred)}</span>` : ""}</small></div>
    </div>`).join("")}`, { mt: 12, pt: 12, fs: 13.5, icSize: 15 }) : "";

  return `<article class="card">
    <h2>${icon("lan-connect", 20)}<span>${esc(s.lan_title)}</span><span class="sp"></span>
      <span class="pill ${lb.total_configured ? "pri" : ""} num">${esc(lb.total_configured || 0)} ${esc(s.devices)}</span>
    </h2>
    <p class="muted eco-note">${esc(s.lan_hint)}</p>
    ${brandPills}
    <div class="acts mb10">
      ${eb("lan_scan", esc(s.lan_scan), { cls: "pri", ic: lbBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: lbBusy })}
      ${eb("lan_connect_ready", esc(s.lan_connect_ready), { ic: icon("flash", 15), dis: lbBusy })}
      ${eb("lan_import_ha", esc(s.lan_import_ha), { ic: icon("home-import-outline", 15), dis: lbBusy })}
      ${eb("lan_wiz_open", esc(isZh ? "品牌接入向导" : "Setup Wizard"), { ic: icon("lan-connect", 15), dis: lbBusy })}
    </div>
    ${discList}
    ${fsBlock(icon, "devices", `${esc(s.lan_cfg_title)} (${lb.total_configured || 0})`, configuredRows || `<p class="muted" style="margin:0;font-size:12.5px">${esc(s.lan_none)}</p>`, { mt: 12, pt: 12, fs: 13.5, icSize: 15 })}
    ${ecoBox(icon, "plus", 15, esc(s.lan_form_title), `
        <div class="form-grid my10">
          ${bs(esc, s.lan_brand, "lb_brand", curBrand, LAN_BRAND_ORDER.map((b) => [b, isZh ? LAN_BRAND_META[b].zh : LAN_BRAND_META[b].en]))}
          ${lbFields.map(([l, k, v, o]) => bf(esc, l, k, v, o)).join("")}
        </div>
        ${curBrand === "homeconnect" ? `<p class="muted" style="margin:0 0 10px;font-size:12px">${esc(isZh ? "提示：首次授权登录或导入 .zip 配置文件可在下方「大家电生态 → 博西家电本地直连」完成，已导入设备统一在此管理。" : "Tip: Complete OAuth authorization or .zip profile import under Appliances → Home Connect LAN; configured devices are managed here.")}</p>` : ""}
        ${curBrand === "panasonic" ? `<p class="muted" style="margin:0 0 10px;font-size:12px">${esc(isZh ? "提示：境外松下直接局域网免密发现/探测（ECHONET Lite UDP 3610 / 台湾 TaiSEIA TCP 57223）；中国大陆型号请使用下方「大家电生态 → 松下智能家电（中国大陆云端）」登录。" : "Tip: Overseas Panasonic uses zero-key LAN discovery/probe (ECHONET Lite UDP 3610 / TaiSEIA TCP 57223); Mainland China models sign in under Appliances → Panasonic Smart China Cloud.")}</p>` : ""}
        ${probeRes ? bannerHtml(icon, probeRes.ok ? "ok" : "err", `<b>${esc(probeRes.ok ? s.lan_probe_ok : s.probe_fail)}</b> (${esc(probeRes.brand || curBrand)})`, { style: "margin:0 0 10px", cls: probeRes.ok ? "" : "eco-err-msg" }) : ""}
        <div class="card-foot">
          ${curBrand === "hue" ? eb("lan_hue_pair", esc(s.lan_hue_pair), { cls: "pri", ic: icon("key-variant", 15), dis: lbBusy || !lbHost }) : ""}
          ${eb("lan_probe", esc(s.lan_probe), { ic: lbBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: lbBusy || !lbHost })}
          ${eb("lan_save", esc(s.lan_save), { cls: "pri", ic: icon("check", 15), dis: lbBusy || !lbHost })}
          ${eb("lan_new", esc(s.lan_new))}
        </div>`, { bind: "lazy.ecosystems.lb_open", open: draftOr(hd, "lb_open", !!lbHost) })}
  </article>`;
}

export function renderPanasonicChinaSection(data, hd, busy, s, esc, icon, isZh) {
  const acct = data.panasonic_account || {};
  const loggedIn = !!acct.logged_in;
  const pBusy = busy && busy.has("panasonic_cloud");
  const cloudDevs = Array.isArray(acct.cloud_devices) ? acct.cloud_devices : [];
  const formBody = `<div class="form-grid mb10">
      ${bf(esc, s.pana_user, "pana_user", hd.pana_user || "", { ph: "138..." })}
      ${bf(esc, s.pana_pass, "pana_pass", hd.pana_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
    </div>
    <div class="acts mb8">
      ${eb("panasonic_login", esc(s.pana_login), { cls: "pri", ic: pBusy ? icon("refresh", 14, "spin") : icon("check", 15), dis: pBusy })}
      ${loggedIn ? eb("panasonic_sync", esc(s.pana_sync), { ic: icon("refresh", 14, pBusy ? "spin" : ""), dis: pBusy }) : ""}
      ${loggedIn ? eb("panasonic_logout", esc(s.pana_logout), { cls: "danger-ghost", dis: pBusy }) : ""}
      ${eb("eco_tab", esc(isZh ? "境外本地直连 (ECHONET / TaiSEIA)" : "Overseas Local LAN (ECHONET / TaiSEIA)"), { ic: icon("lan-connect", 14), attrs: 'data-tab="lan_brands"' })}
    </div>
    ${cloudDevs.length ? `<div class="sub-card mt6"><div class="sub-card-body"><b style="font-size:12.5px">${esc(s.pana_devices_lbl)} (${cloudDevs.length})</b>${cloudDevs.map((dv) => `<div class="row"><div class="name"><b>${esc(dv.name || dv.device_id)}</b><small><span class="pill">${esc(dv.subtype || dv.category || "cloud")}</span> <code>${esc(dv.device_id || "")}</code></small></div></div>`).join("")}</div></div>` : ""}`;
  return `<div class="mt12">${detailsBox(
    "eco-details",
    "lazy.ecosystems.pana_cloud_open",
    hd.pana_cloud_open !== undefined ? !!hd.pana_cloud_open : (loggedIn || !!hd.pana_user || !!cloudDevs.length),
    `${icon("cloud-check-outline", 16)}<span>${esc(s.pana_cloud_title)}</span><span class="sp"></span>${dotPill(esc(loggedIn ? (acct.account_hint || s.haier_logged_in) : s.haier_logged_out), loggedIn ? "ok" : "")}${icon("chevron-down", 16, "chev")}`,
    formBody,
  )}</div>`;
}

export function renderHaierSection(data, hd, haierProbe, busy, s, esc, icon) {
  const haierAcct = data.haier_account || {};
  const haierList = Array.isArray(data.haier_lan) ? data.haier_lan : [];
  const editing = (hd.h_edit_host && haierList.find((x) => x.host === hd.h_edit_host)) || haierList[0] || {};
  const hHost = draftOr(hd, "h_host", editing.host || "");
  const hBusy = busy && busy.has("haier_lan");
  const hcBusy = busy && busy.has("haier_cloud");
  const normDid = (v) => String(v || "").replace(/[:\-]/g, "").trim().toLowerCase();
  const hHostSet = new Set(haierList.map((x) => String(x.host || "").trim().toLowerCase()).filter(Boolean));
  const hMacSet = new Set(haierList.map((x) => normDid(x.mac)).filter(Boolean));
  const disc = (Array.isArray(hd.haier_disc) ? hd.haier_disc : []).filter((dv) => {
    const h = String(dv && dv.host || "").trim().toLowerCase();
    const m = normDid(dv && (dv.device_id || dv.mac));
    return !(h && hHostSet.has(h)) && !(m && hMacSet.has(m));
  });
  const loggedIn = !!haierAcct.logged_in;

  const haierFormBody = `<div class="form-grid mb10">
      ${bf(esc, s.haier_user, "haier_user", hd.haier_user || "", { ph: "138..." })}
      ${bf(esc, s.haier_pass, "haier_pass", hd.haier_pass || "", { type: "password", attrs: 'autocomplete="new-password"' })}
      ${bf(esc, s.haier_rtok, "haier_rtok", hd.haier_rtok || "", { type: "password", attrs: 'autocomplete="off"' })}
      ${bf(esc, s.haier_atok, "haier_atok", hd.haier_atok || "", { type: "password", attrs: 'autocomplete="off"' })}
      ${bf(esc, s.haier_cid, "haier_cid", hd.haier_cid !== undefined ? hd.haier_cid : (haierAcct.client_id || ""), { attrs: 'autocomplete="off"' })}
      ${bs(esc, s.haier_app_src, "haier_app_src", hd.haier_app_src || haierAcct.app_source || "app", [["app", s.haier_src_app], ["wxapp", s.haier_src_wxapp], ["oauth", s.haier_src_oauth]])}
    </div>
    <div class="acts mb8">
      ${eb("haier_login", esc(s.haier_login), { cls: "pri", ic: hcBusy ? icon("refresh", 14, "spin") : icon("check", 15), dis: hcBusy })}
      ${eb("haier_sync", esc(s.haier_sync), { ic: icon("refresh", 14, hcBusy ? "spin" : ""), dis: hcBusy })}
      ${eb("haier_discover", esc(s.haier_discover), { ic: icon("magnify", 15), dis: hcBusy })}
      ${loggedIn ? eb("haier_logout", esc(s.haier_logout), { cls: "danger-ghost", dis: hcBusy }) : ""}
    </div>
    ${disc.length ? `<div class="sub-card mt6"><div class="sub-card-body"><b style="font-size:12.5px">${esc(s.haier_disc_found)} (${disc.length})</b>${disc.map((dv) => `<div class="row"><div class="name"><b><code>${esc(dv.host)}:${esc(dv.port ?? 56800)}</code></b><small><code>${esc(dv.device_id || "–")}</code>${dv.protocol_tag ? ` · ${esc(dv.protocol_tag)}` : ""}</small></div>${eb("haier_pick_disc", esc(s.haier_apply), { attrs: `data-host="${esc(dv.host || "")}" data-port="${esc(dv.port || 56800)}" data-mac="${esc(dv.device_id || "")}"` })}</div>`).join("")}</div></div>` : ""}`;
  const haierFold = detailsBox(
    "eco-details",
    "lazy.ecosystems.haier_cloud_open",
    hd.haier_cloud_open !== undefined ? !!hd.haier_cloud_open : (loggedIn || !!hd.haier_user || !!disc.length),
    `${icon("cloud-check-outline", 16)}<span>${esc(s.haier_cloud_title)}</span><span class="sp"></span>${dotPill(esc(loggedIn ? (haierAcct.account_hint || s.haier_logged_in) : s.haier_logged_out), loggedIn ? "ok" : "")}${icon("chevron-down", 16, "chev")}`,
    haierFormBody,
  );
  const cloudSec = `<div class="mt12">${haierFold}</div>`;

  const multiRows = haierList.length ? `<div class="mb10">${haierList.map((dv) => `<div class="row">
    <div class="name"><b>${esc(dv.name || dv.model || dv.host)}</b><small><code>${esc(dv.host)}:${esc(dv.port ?? 56800)}</code> · <code>${esc(dv.model || "–")}</code>${dv.mac ? ` · <code>${esc(dv.mac)}</code>` : ""}${dv.has_key ? " · 🔐" : ""}</small></div>
    <div class="acts">
      ${eb("haier_edit", esc(s.haier_edit), { attrs: `data-host="${esc(dv.host)}"` })}
      ${eb("haier_probe", esc(s.haier_probe), { attrs: `data-host="${esc(dv.host)}" data-port="${esc(dv.port ?? 56800)}" data-mac="${esc(dv.mac || "")}" data-model="${esc(dv.model || "LHPA200-1.0HU1")}"`, dis: hBusy })}
      ${eb("haier_delete", esc(s.haier_del), { cls: "danger-ghost", attrs: `data-host="${esc(dv.host)}"`, dis: hBusy })}
    </div>
  </div>`).join("")}</div>` : "";

  const hFields = [
    [s.haier_host, "h_host", hHost, { ph: "10.0.0.8", attrs: `${NO_AUTO} inputmode="decimal"` }],
    [s.haier_port, "h_port", draftOr(hd, "h_port", editing.port || 56800), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' }],
    [s.haier_name, "h_name", draftOr(hd, "h_name", editing.name || ""), { attrs: 'autocomplete="off"' }],
    [s.haier_model, "h_model", draftOr(hd, "h_model", editing.model || "LHPA200-1.0HU1"), { ph: "LHPA200-1.0HU1" }],
    [s.haier_mac, "h_mac", draftOr(hd, "h_mac", editing.mac || ""), { ph: "001122334455" }],
    [s.haier_key, "h_key", draftOr(hd, "h_key"), { type: "password", attrs: 'autocomplete="new-password"' }],
  ];
  const lanSec = fsBlock(icon, "lan-connect", esc(s.haier_lan_title), `
    ${multiRows}
    <div class="form-grid mb10">${hFields.map(([l, k, v, o]) => bf(esc, l, k, v, o)).join("")}</div>
    ${haierProbe ? bannerHtml(icon, haierProbe.reachable ? "ok" : "err", haierProbe.reachable ? `${esc(s.haier_ok)}: <code>${esc(haierProbe.model || "–")}</code>` : esc(haierProbe.error || s.probe_fail), { style: "margin:0 0 10px", cls: haierProbe.reachable ? "" : "eco-err-msg", title: haierProbe.reachable ? "" : esc(haierProbe.error || s.probe_fail) }) : ""}
    <div class="card-foot">
      ${eb("haier_probe", esc(s.haier_probe), { ic: hBusy ? icon("refresh", 14, "spin") : icon("magnify", 15), dis: hBusy || !hHost })}
      ${eb("haier_save", esc(s.haier_save), { cls: "pri", ic: icon("check", 15), dis: hBusy || !hHost })}
      ${eb("haier_new", esc(s.haier_new), { ic: icon("plus", 14) })}
    </div>`, {
    extra: `<span class="sp"></span>${haierList.length ? `<span class="pill pri num">${haierList.length}</span>` : ""}`,
    mt: 16, pt: 14, fs: 14,
  });

  return cloudSec + lanSec;
}
