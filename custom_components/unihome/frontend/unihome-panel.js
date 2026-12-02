import { MDI } from "./mdi-icons.js";
import { LANGS, pickLang, strings } from "./i18n.js";

export const WS = {
  STATUS: "unihome/status",
  DEVICES: "unihome/devices",
  CLOUD_START: "unihome/cloud_login_start",
  CLOUD_POLL: "unihome/cloud_login_poll",
  CLOUD_OAUTH_SUBMIT: "unihome/cloud_oauth_submit",
  ROOT_DETECT: "unihome/root_detect",
  ROOT_ATTACH: "unihome/root_attach",
  ROOT_PLAN: "unihome/root_plan",
  ROOT_EXECUTE: "unihome/root_execute",
  SETTINGS_GET: "unihome/settings_get",
  SETTINGS_SET: "unihome/settings_set",
  LOGS: "unihome/logs",
  SUBSCRIBE: "unihome/subscribe",
  PATH_SET: "unihome/path_set",
  FILTERS_GET: "unihome/filters_get",
  FILTERS_PREVIEW: "unihome/filters_preview",
  FILTERS_SET: "unihome/filters_set",
  SPEC_REFRESH: "unihome/spec_refresh",
  DISPLAY_SET: "unihome/display_set",
  GATEWAY_CONTROL: "unihome/gateway_control",
  CENTRAL_SSH_PROBE: "unihome/central_ssh_probe",
  CENTRAL_SSH_SAVE: "unihome/central_ssh_save",
  CENTRAL_SSH_CLEAR: "unihome/central_ssh_clear",
  CENTRAL_HOST_SAVE: "unihome/central_host_save",
  CENTRAL_HOST_CLEAR: "unihome/central_host_clear",
  ECOSYSTEMS: "unihome/ecosystems",
  ESPHOME_ACTION: "unihome/esphome_action",
  SGCC_STATUS: "unihome/sgcc_status",
  SGCC_SAVE: "unihome/sgcc_save",
  SGCC_SYNC: "unihome/sgcc_sync",
  HAIER_PROBE: "unihome/haier_probe",
  HAIER_SAVE: "unihome/haier_save",
  CUSTOMIZES_GET: "unihome/customizes_get",
  CUSTOMIZES_SEARCH: "unihome/customizes_search",
  CUSTOMIZES_SET: "unihome/customizes_set",
};
const FILTER_CATS = ["rooms", "connection", "models", "devices"];

export const TYPE_ICONS = {
  light: "lightbulb", switch: "toggle-switch", plug: "power-socket-eu",
  climate: "air-conditioner", fan: "fan", cover: "curtains", sensor: "thermometer",
  binary_sensor: "motion-sensor", vacuum: "robot-vacuum", lock: "lock",
  humidifier: "air-humidifier", media_player: "speaker", gateway: "router-wireless",
  camera: "camera-outline", number: "tune", select: "tune", button: "gesture-tap-button",
  event: "gesture-tap-button", other: "devices",
};
export const CLASS_ICONS = {
  temperature: "thermometer", humidity: "water-percent", motion: "motion-sensor",
  occupancy: "motion-sensor", door: "door-open", window: "window-open-variant",
  smoke: "smoke-detector", battery: "battery-60", curtain: "curtains", shade: "blinds",
  outlet: "power-socket-eu", kettle: "kettle", washer: "washing-machine",
  fridge: "fridge-outline", heater: "water-boiler", tv: "television", printer: "printer-3d-nozzle-outline",
};
export const KIND_ICONS = {
  xiaomihub: "home-import-outline", gateway_root: "router-wireless", central_mips: "hub",
  miio_lan: "lan-connect", cloud_mqtt: "cloud-check-outline", cloud_http: "cloud-outline",
  ble: "bluetooth",
};

const PLATFORM_TO_TYPE = {
  light: "light", switch: "switch", climate: "climate", fan: "fan", cover: "cover",
  sensor: "sensor", binary_sensor: "binary_sensor", vacuum: "vacuum", lock: "lock",
  humidifier: "humidifier", media_player: "media_player", button: "button", event: "event",
  number: "other", select: "other",
};

export function deviceType(dev) {
  if (dev.type && TYPE_ICONS[dev.type]) return dev.type;
  const m = (dev.model || "").toLowerCase();
  if (/gateway|hub|\.gw/.test(m)) return "gateway";
  if (/plug|outlet/.test(m)) return "plug";
  if (/camera|\.cam/.test(m)) return "camera";
  const p = primaryEntity(dev);
  return (p && PLATFORM_TO_TYPE[p.platform]) || "other";
}

export function deviceIcon(dev) {
  const p = primaryEntity(dev);
  const t = deviceType(dev);
  if (p && p.device_class && CLASS_ICONS[p.device_class] && t !== "light") return CLASS_ICONS[p.device_class];
  return TYPE_ICONS[t] || "devices";
}

function primaryEntity(dev) {
  const es = dev.entities || [];
  const main = es.filter((e) => e.entity_category !== "config" && e.entity_category !== "diagnostic");
  return main.find((e) => e.primary) || main[0] || es.find((e) => e.primary) || es[0] || null;
}

function specLink(d) {
  const u = d.spec_url && /^https:\/\/home\.miot-spec\.com\//.test(d.spec_url) ? d.spec_url : "";
  return u ? `<a class="speclnk" href="${esc(u)}" target="_blank" rel="noopener noreferrer" title="home.miot-spec.com"><code>${esc(d.model)}</code> ↗</a>` : `<code>${esc(d.model)}</code>`;
}

export const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtMs = (v) => (v == null || isNaN(v) ? "–" : v < 10 ? Number(v).toFixed(1) : Math.round(v));

export function icon(name, size = 20, cls = "") {
  const d = MDI[name] || MDI["help-circle-outline"];
  return `<svg class="mdi ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
}

export function sparkline(values, w = 120, h = 32) {
  const v = (values || []).filter((x) => x != null && !isNaN(x));
  if (v.length < 2) return `<svg class="spark" width="${w}" height="${h}"></svg>`;
  const max = Math.max(...v), min = Math.min(...v), span = max - min || 1;
  const pts = v.map((y, i) => `${((i / (v.length - 1)) * (w - 2) + 1).toFixed(1)},${(h - 2 - ((y - min) / span) * (h - 4)).toFixed(1)}`);
  return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline points="${pts.join(" ")}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/><polygon points="1,${h} ${pts.join(" ")} ${w - 1},${h}" fill="currentColor" opacity=".12"/></svg>`;
}

const TOP = [["devices", "devices"], ["ecosystems", "hub"], ["energy", "flash"], ["advanced", "tune"]];
const ADV = [
  ["paths", "lan-connect"], ["hubs", "server-network"], ["root", "router-wireless"],
  ["cloud", "cloud-outline"], ["import", "view-dashboard-outline"], ["customizes", "tune"],
  ["keys", "shield-key-outline"], ["logs", "text-box-outline"], ["settings", "cog-outline"],
];
const ADV_KEYS = ADV.map(([p]) => p);
const TOP_VIEWS = new Set(["devices", "ecosystems", "energy"]);
const LEGACY = { overview: "paths" };
export function viewFromPath(path) {
  const parts = String(path || "").replace(/^\//, "").split("/");
  const p0 = parts[0] || "";
  if (TOP_VIEWS.has(p0)) return p0;
  if (p0 === "advanced") return ADV_KEYS.includes(parts[1]) ? parts[1] : "paths";
  if (LEGACY[p0]) return LEGACY[p0];
  return ADV_KEYS.includes(p0) ? p0 : "";
}
const CLOUD_KINDS = new Set(["cloud_mqtt", "cloud_http"]);
export function localityOf(d) {
  const b = d && d.badge;
  if (b && b.locality) return b.locality;
  if (!d || !d.path) return "none";
  return CLOUD_KINDS.has(d.kind) ? "cloud" : "local";
}
const REGIONS = ["cn", "de", "i2", "ru", "sg", "us"];
const LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"];
const HISTORY = 60;

const CSS = `
:host{display:block;min-height:100vh;color-scheme:light dark;container-type:inline-size;scrollbar-gutter:stable;
 --uh-s0:var(--primary-background-color,light-dark(#f4f6f9,#101318));--uh-s1:var(--ha-card-background,var(--card-background-color,light-dark(#fff,#191d24)));--uh-s2:var(--secondary-background-color,light-dark(#eaeef4,#222731));
 --uh-card:var(--uh-s1);--uh-radius:var(--ha-card-border-radius,16px);--uh-div:var(--divider-color,light-dark(rgba(15,23,42,.1),rgba(241,245,249,.12)));--uh-bdr:light-dark(rgba(15,23,42,.26),rgba(241,245,249,.26));
 --uh-pri:var(--primary-color,light-dark(#0277bd,#38bdf8));--uh-sec:var(--secondary-text-color,light-dark(#525e6b,#9aa5b4));--uh-ok:var(--success-color,light-dark(#2e7d32,#4ade80));--uh-warn:var(--warning-color,light-dark(#9a5b00,#fbbf24));--uh-err:var(--error-color,light-dark(#c62828,#f87171));
 --uh-soft:color-mix(in oklab,var(--uh-pri) 12%,transparent);--uh-okb:color-mix(in oklab,var(--uh-ok) 14%,transparent);--uh-warnb:color-mix(in oklab,var(--uh-warn) 16%,transparent);--uh-errb:color-mix(in oklab,var(--uh-err) 14%,transparent);
 --uh-elev:light-dark(0 2px 10px rgba(15,23,42,.08),0 2px 10px rgba(0,0,0,.35));--uh-sh:var(--ha-card-box-shadow,light-dark(0 1px 3px rgba(15,23,42,.05),0 6px 18px -6px rgba(15,23,42,.07),none));
 background:var(--uh-s0);color:var(--primary-text-color,light-dark(#1a202c,#eef1f4));font-family:var(--paper-font-body1_-_font-family,Roboto,"Noto Sans SC","PingFang SC",sans-serif)}
@media (prefers-color-scheme:dark){:host{--uh-s0:var(--primary-background-color,#101318);--uh-s1:var(--ha-card-background,var(--card-background-color,#191d24));--uh-s2:var(--secondary-background-color,#222731);--uh-div:var(--divider-color,rgba(241,245,249,.12));--uh-bdr:rgba(241,245,249,.26);color:var(--primary-text-color,#eef1f4)}}
*{box-sizing:border-box}a{color:var(--uh-pri)}:is(button,input,select,textarea,a,summary):focus-visible{outline:2px solid var(--uh-pri);outline-offset:2px}
.mdi{fill:currentColor;flex:none;vertical-align:middle}
header{position:sticky;top:0;z-index:4;display:flex;align-items:center;gap:8px;height:var(--header-height,56px);padding:0 16px;background:var(--app-header-background-color,color-mix(in oklab,var(--uh-pri) 92%,var(--uh-s0)));backdrop-filter:blur(12px);color:var(--app-header-text-color,#fff);border-bottom:var(--app-header-border-bottom,1px solid color-mix(in oklab,var(--uh-div) 60%,transparent))}
header h1{font-size:19px;font-weight:600;margin:0 8px 0 4px;white-space:nowrap;letter-spacing:-.015em}header .sub{opacity:.85;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}header .sp{flex:1}
.ib{background:none;border:0;color:inherit;width:40px;height:40px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;transition:background .15s}.ib:hover{background:rgba(127,127,127,.18)}
nav,.logs{scrollbar-color:color-mix(in oklab,var(--uh-sec) 45%,transparent) transparent;scrollbar-width:thin}
nav{position:sticky;top:var(--header-height,56px);z-index:3;display:flex;gap:6px;overflow-x:auto;padding:8px 16px;background:color-mix(in oklab,var(--uh-s0) 86%,transparent);backdrop-filter:blur(12px);border-bottom:1px solid var(--uh-div);scrollbar-gutter:stable}
nav button{position:relative;display:flex;align-items:center;gap:6px;border:1px solid transparent;background:none;color:var(--uh-sec);padding:7px 14px;border-radius:999px;font:inherit;font-size:13.5px;font-weight:500;line-height:20px;cursor:pointer;white-space:nowrap;transition:background .15s,color .15s,border-color .15s,box-shadow .15s}
nav button:hover{background:var(--uh-soft);color:var(--primary-text-color)}nav button.on{background:var(--uh-s1);color:var(--uh-pri);font-weight:600;border-color:var(--uh-div);box-shadow:light-dark(0 1px 3px rgba(15,23,42,.08),none)}
nav.subnav{top:calc(var(--header-height,56px) + 52px);padding:6px 16px;background:color-mix(in oklab,var(--uh-s0) 92%,transparent)}nav.subnav button{font-size:13px;padding:5px 12px}
main{max-width:1280px;margin:0 auto;padding:20px 16px}
.grid{display:grid;gap:16px}.mt{margin-top:16px}.acts{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.g4{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}.g2{grid-template-columns:repeat(auto-fit,minmax(340px,1fr))}.gd{grid-template-columns:repeat(auto-fill,minmax(280px,1fr));align-items:start}
.card{background:var(--uh-card);border-radius:var(--uh-radius);box-shadow:var(--uh-sh);border:1px solid var(--ha-card-border-color,var(--uh-div));padding:20px;min-inline-size:0;container-type:inline-size}
.card h2{font-size:16px;font-weight:600;margin:0 0 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}.card h2 .sp,.sp{flex:1}
.tile{display:flex;align-items:center;gap:14px}
.tile .ic{width:46px;height:46px;border-radius:14px;display:flex;align-items:center;justify-content:center;background:var(--uh-soft);color:var(--uh-pri);flex:none}
.tile .n{font-size:28px;font-weight:600;line-height:1;letter-spacing:-.02em}.tile .l{color:var(--uh-sec);font-size:13px;margin-top:4px}
.ok{color:var(--uh-ok)}.warn{color:var(--uh-warn)}.err{color:var(--uh-err)}.muted{color:var(--uh-sec)}
.ic.ok{background:var(--uh-okb);color:var(--uh-ok)}.ic.err{background:var(--uh-errb);color:var(--uh-err)}.ic.warn{background:var(--uh-warnb);color:var(--uh-warn)}
.row{display:flex;flex-wrap:wrap;align-items:center;gap:10px;padding:11px 0;border-top:1px solid var(--uh-div)}.row:first-of-type{border-top:0}
.row .name{flex:1;min-inline-size:0}.row .name b{font-weight:500;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.row .name small{color:var(--uh-sec)}
.pill{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:500;line-height:1;padding:5px 9px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 13%,transparent);color:var(--uh-sec);white-space:nowrap}
.pill.ok{background:var(--uh-okb);color:var(--uh-ok)}.pill.warn{background:var(--uh-warnb);color:var(--uh-warn)}.pill.err{background:var(--uh-errb);color:var(--uh-err)}.pill.pri{background:var(--uh-soft);color:var(--uh-pri)}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor;flex:none;display:inline-block}.pill.ok .dot{box-shadow:0 0 0 3px var(--uh-okb)}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}.spark{color:var(--uh-pri);display:block}
.bar{display:flex;height:10px;border-radius:5px;overflow:hidden;background:color-mix(in oklab,var(--uh-sec) 14%,transparent);margin:8px 0 12px}.bar i{display:block;height:100%}
.legend{display:flex;flex-wrap:wrap;gap:8px 16px;font-size:13px;color:var(--uh-sec)}.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px;align-items:center}
input,select,textarea{font:inherit;font-size:14px;color:var(--primary-text-color);background:var(--uh-s1);border:1px solid var(--uh-bdr);border-radius:10px;padding:8px 11px;min-height:38px;transition:border-color .15s,box-shadow .15s}
input:focus,select:focus,textarea:focus{outline:2px solid var(--uh-pri);outline-offset:-1px;border-color:transparent}
.search{flex:1;min-width:200px;position:relative}.search input{width:100%;padding-left:36px}.search .mdi{position:absolute;left:11px;top:9px;color:var(--uh-sec)}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;font:inherit;font-size:14px;font-weight:500;border-radius:10px;padding:8px 14px;min-height:36px;border:1px solid var(--uh-bdr);background:var(--uh-s1);color:var(--uh-pri);cursor:pointer;transition:background .15s,border-color .15s,filter .15s}
.btn:hover{background:var(--uh-soft);border-color:color-mix(in oklab,var(--uh-pri) 45%,var(--uh-bdr))}
.btn.pri{background:var(--uh-pri);color:var(--text-primary-color,#fff);border-color:transparent}.btn.pri:hover{filter:brightness(1.08)}
.btn.danger{background:var(--uh-err);color:#fff;border-color:transparent}
.btn.danger-ghost{color:var(--uh-err);border-color:color-mix(in oklab,var(--uh-err) 38%,var(--uh-bdr));background:transparent;margin-inline-start:auto}
.btn.danger-ghost:hover{background:var(--uh-errb)}
.btn[disabled]{opacity:.45;cursor:not-allowed;filter:none}.btn.sm{padding:5px 11px;min-height:32px;font-size:13px}
.dev{padding:16px;content-visibility:auto;contain-intrinsic-size:auto 180px;display:flex;flex-direction:column;gap:12px;transition:border-color .15s,box-shadow .15s}
@supports not (content-visibility:auto){.dev{contain:layout style paint}}
.dev:hover{border-color:color-mix(in oklab,var(--uh-pri) 40%,var(--uh-div));box-shadow:var(--uh-elev)}.dev.off{opacity:.62}
.dev .top{display:flex;align-items:center;gap:12px;min-inline-size:0}
.dev .di{width:42px;height:42px;border-radius:12px;display:flex;align-items:center;justify-content:center;background:color-mix(in oklab,var(--uh-sec) 12%,transparent);color:var(--uh-sec);flex:none;transition:background .15s,color .15s,box-shadow .15s}
.dev .di.act{background:color-mix(in oklab,var(--state-active-color,var(--uh-warn)) 18%,transparent);color:var(--state-active-color,var(--uh-warn));box-shadow:0 0 0 4px color-mix(in oklab,var(--state-active-color,var(--uh-warn)) 13%,transparent)}
.dev .t{flex:1;min-inline-size:0}.dev .t b{display:block;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dev .t small{color:var(--uh-sec);font-size:12px}
.dev .st{font-size:15px;font-weight:600;white-space:nowrap}.dev .meta{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.dev .ctl{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.dev .ctl input[type=range]{flex:1;min-width:100px;padding:0;border:0;accent-color:var(--uh-pri);background:none}
.dev .x{border-top:1px solid var(--uh-div);padding-top:10px;font-size:13px;display:grid;gap:6px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:5px 12px;font-size:13px}.kv span:nth-child(odd){color:var(--uh-sec)}
details.egrp{border:1px solid var(--uh-div);border-radius:12px;padding:8px 12px;background:var(--uh-s2)}
details.egrp summary{cursor:pointer;font-size:13px;font-weight:500;display:flex;align-items:center;gap:6px}
.tog{position:relative;width:44px;height:24px;border-radius:999px;border:1px solid transparent;background:color-mix(in oklab,var(--uh-sec) 35%,transparent);cursor:pointer;flex:none;transition:background .15s}
.tog::after{content:"";position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#fff;transition:transform .15s;box-shadow:0 1px 2px rgba(0,0,0,.3)}
.tog.on{background:var(--uh-pri)}.tog.on::after{transform:translateX(20px)}.tog[disabled]{opacity:.4;cursor:not-allowed}
.empty{text-align:center;color:var(--uh-sec);padding:48px 16px}.empty .mdi{opacity:.4}
.banner{display:flex;gap:10px;align-items:flex-start;padding:12px 14px;border-radius:12px;background:var(--uh-soft);color:var(--primary-text-color);font-size:13.5px;margin-bottom:16px}
.banner .mdi{color:var(--uh-pri);margin-top:1px}
.banner.warn{background:var(--uh-warnb)}.banner.warn .mdi{color:var(--uh-warn)}
.banner.err{background:var(--uh-errb)}.banner.err .mdi{color:var(--uh-err)}
.banner.ok{background:var(--uh-okb)}.banner.ok .mdi{color:var(--uh-ok)}
.loc-pills{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.mode-fs,.fg-fs{border:0;padding:0;margin:0 0 14px;min-inline-size:0}
.mode-fs legend,.fg-fs legend{font-size:12px;font-weight:600;color:var(--uh-sec);margin-bottom:8px;padding:0;letter-spacing:.02em}
.mode-grid,.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 14px}
.mode-card{display:flex;align-items:flex-start;gap:10px;padding:12px 14px;border-radius:12px;border:1.5px solid var(--uh-bdr);background:var(--uh-s1);cursor:pointer;min-inline-size:0;transition:border-color .15s,background .15s,box-shadow .15s}
.mode-card:hover{border-color:color-mix(in oklab,var(--uh-pri) 55%,var(--uh-bdr))}
.mode-card:has(> input:checked){border-color:var(--uh-pri);background:color-mix(in oklab,var(--uh-pri) 8%,var(--uh-s1));box-shadow:0 0 0 1px color-mix(in oklab,var(--uh-pri) 30%,transparent)}
.mode-card:has(> input:focus-visible){outline:2px solid var(--uh-pri);outline-offset:2px}
.mode-card input[type=radio]{margin:2px 0 0;flex:none;accent-color:var(--uh-pri);width:16px;height:16px;min-height:0}
.mc-body{display:grid;gap:3px;min-inline-size:0}.mc-body b{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:14px;font-weight:600;color:var(--primary-text-color)}.mc-body small{font-size:12.5px;color:var(--uh-sec);line-height:1.35}
.field{display:flex;flex-direction:column;gap:5px;min-inline-size:0;font-size:13px;color:var(--uh-sec)}
.field>span{display:flex;align-items:center;gap:6px;font-weight:500}.field.span2{grid-column:1/-1}
.field input,.field select{width:100%;min-inline-size:0}
.pwd-wrap{display:flex;align-items:stretch;gap:6px}.pwd-wrap input{flex:1;min-inline-size:0}.pwd-btn{flex:none;white-space:nowrap}
.sub-card{border:1px solid var(--uh-div);border-radius:12px;background:var(--uh-s2);margin:0 0 14px;overflow:hidden}
.sub-card summary{list-style:none;cursor:pointer;padding:11px 14px;font-size:13px;font-weight:600;display:flex;align-items:center;gap:8px;user-select:none}
.sub-card summary::-webkit-details-marker{display:none}.sub-card summary .chev{transition:transform .15s;color:var(--uh-sec)}.sub-card[open] summary .chev{transform:rotate(180deg)}
.sub-card-body{padding:12px 14px 14px;border-top:1px solid var(--uh-div);display:grid;gap:12px}
.tog-row{display:inline-flex;align-items:center;gap:10px;font-size:13px;color:var(--primary-text-color);cursor:pointer;min-height:36px}
input.sw[type=checkbox]{appearance:none;-webkit-appearance:none;position:relative;width:40px;height:22px;min-height:0;padding:0;border-radius:999px;border:1.5px solid var(--uh-bdr);background:color-mix(in oklab,var(--uh-sec) 28%,transparent);cursor:pointer;flex:none;transition:background .15s,border-color .15s}
input.sw[type=checkbox]::before{content:"";position:absolute;top:2px;left:2px;width:15px;height:15px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.3);transition:transform .15s}
input.sw[type=checkbox]:checked{background:var(--uh-pri);border-color:var(--uh-pri)}input.sw[type=checkbox]:checked::before{transform:translateX(18px)}
.card-foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding-top:12px;margin-top:4px;border-top:1px solid var(--uh-div)}
.steps{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}.steps span{font-size:13px;padding:6px 12px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 12%,transparent);color:var(--uh-sec)}
.steps span.on{background:var(--uh-pri);color:var(--text-primary-color,#fff)}.steps span.done{background:var(--uh-soft);color:var(--uh-pri)}
ol.plan{margin:0;padding-left:22px;display:grid;gap:10px}ol.plan li{padding-left:4px}
code,pre{font-family:var(--code-font-family,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:12.5px}
pre{background:color-mix(in oklab,var(--uh-sec) 11%,transparent);border-radius:10px;padding:8px 10px;margin:6px 0 0;white-space:pre-wrap;word-break:break-all;max-height:240px;overflow:auto}
.form{display:grid;gap:12px;max-width:520px}.form label{display:grid;gap:4px;font-size:13px;color:var(--uh-sec)}
.qr{display:flex;gap:20px;align-items:center;flex-wrap:wrap}.qr img,.qr .ph{width:200px;height:200px;border-radius:12px;background:#fff;padding:8px;border:1px solid var(--uh-div)}.qr .ph{display:flex;align-items:center;justify-content:center;color:var(--uh-sec)}
.logs{font-family:var(--code-font-family,ui-monospace,Menlo,monospace);font-size:12.5px;line-height:1.55;max-height:calc(100dvh - 260px);min-height:300px;overflow:auto;scrollbar-gutter:stable;overscroll-behavior:contain;padding:8px 0}
.logs div{display:grid;grid-template-columns:auto auto 1fr;gap:10px;padding:1px 12px;white-space:pre-wrap;word-break:break-word}.logs div:hover{background:color-mix(in oklab,var(--uh-sec) 8%,transparent)}
.logs .lv{font-weight:600;width:58px}.lv.DEBUG{color:var(--uh-sec)}.lv.INFO{color:var(--uh-pri)}.lv.WARNING{color:var(--uh-warn)}.lv.ERROR{color:var(--uh-err)}
.set{display:grid;grid-template-columns:1fr minmax(160px,260px) auto;gap:8px 12px;align-items:center;padding:10px 0;border-top:1px solid var(--uh-div)}.set:first-of-type{border-top:0}
.set b{font-weight:500;font-size:14px}.set small{display:block;color:var(--uh-sec);font-size:12px;margin-top:2px}.set input:not([type=checkbox]),.set select{width:100%}
.dirty{color:var(--uh-warn);font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 2px}.chips label{display:inline-flex;align-items:center;gap:4px;font-size:13px;padding:4px 10px;border-radius:999px;border:1px solid var(--uh-bdr);cursor:pointer}.chips label.on{border-color:var(--uh-pri);color:var(--uh-pri)}.chips input{margin:0;accent-color:var(--uh-pri)}
section.room{margin-bottom:22px}section.room h2{font-size:15px;font-weight:600;margin:0 0 12px;padding-bottom:8px;border-bottom:1px solid var(--uh-div);display:flex;align-items:center;gap:8px;color:var(--primary-text-color)}
.chips.rooms{margin:0 0 16px}.chip{font:inherit;font-size:13px;padding:5px 12px;border-radius:999px;border:1px solid var(--uh-bdr);background:var(--uh-card);color:var(--uh-sec);cursor:pointer;transition:background .15s,border-color .15s,color .15s}
.chip.on{border-color:var(--uh-pri);color:var(--uh-pri);background:var(--uh-soft)}
.badge{flex:none;font-size:11px;font-weight:600;line-height:1;padding:4px 7px;border-radius:6px;cursor:help;white-space:nowrap;align-self:flex-start}
.badge.local{background:var(--uh-okb);color:var(--uh-ok)}.badge.cloud{background:var(--uh-warnb);color:var(--uh-warn)}.badge.none{background:var(--uh-errb);color:var(--uh-err)}
.prow .badge{align-self:center}.prow .ib{width:32px;height:32px;color:var(--uh-sec)}
.pdet{padding:0 0 10px 42px}.pdet .x{border-top:0;padding-top:0;font-size:13px;display:grid;gap:6px}
.speclnk{color:inherit;text-decoration:none;border-bottom:1px dotted color-mix(in oklab,currentColor 45%,transparent)}.speclnk:hover{color:var(--uh-pri);border-bottom-color:var(--uh-pri)}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#323232;color:#fff;padding:10px 18px;border-radius:10px;font-size:14px;z-index:9;box-shadow:0 4px 14px rgba(0,0,0,.3)}
.spin{animation:uhspin 1s linear infinite}@keyframes uhspin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms !important;transition-duration:.01ms !important}}
@media (pointer:coarse){.chip,.btn.sm{min-height:38px;padding:6px 14px}}
@media (forced-colors:active){.card,.mode-card,.sub-card{border-color:CanvasText}.mode-card:has(> input:checked){border-color:Highlight;outline:2px solid Highlight}.btn.pri{background:Highlight;color:HighlightText;border-color:Highlight}.pill,.badge{border:1px solid CanvasText}nav button.on{border:1px solid Highlight;color:Highlight}.tog,input.sw[type=checkbox]{border:1px solid ButtonText}.tog.on,input.sw[type=checkbox]:checked{background:Highlight;border-color:Highlight}.tog::after,input.sw[type=checkbox]::before{background:ButtonText}.tog.on::after,input.sw[type=checkbox]:checked::before{background:HighlightText}:is(button,input,select,textarea,a,summary):focus-visible{outline:2px solid Highlight;outline-offset:2px}}
@container (max-width:580px){.mode-grid,.form-grid{grid-template-columns:1fr}.field.span2{grid-column:auto}}
@container (max-width:640px){main{padding:12px}.card{padding:14px}.grid{gap:12px}.g2,.gd{grid-template-columns:1fr}.set{grid-template-columns:1fr auto}.set>:nth-child(2){grid-column:1/-1;grid-row:2}header .sub{display:none}}
@media (max-width:600px){main{padding:12px}.card{padding:14px}.grid{gap:12px}.g2,.gd{grid-template-columns:1fr}.set{grid-template-columns:1fr auto}.set>:nth-child(2){grid-column:1/-1;grid-row:2}header .sub{display:none}}
`;

const PATH_COLORS = ["var(--uh-pri)", "#26a69a", "#7e57c2", "#ef6c00", "#8d6e63", "#5c6bc0", "#78909c"];

class UniHomePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._s = {
      page: "devices", sub: "paths", status: null, devices: null, rooms: [], err: "",
      q: "", room: "", online: "", loc: "", cat: "", expanded: new Set(),
      hist: {}, logs: [], logLevel: "INFO", logQ: "", follow: true,
      settings: null, schema: [], draft: {},
      wiz: null, cloud: null, keyDraft: {}, cssh: null, csshProbe: null, csshAdv: null, csshShowPwd: false, eco: null, espDraft: null, toast: "",
      langPref: (typeof localStorage !== "undefined" && localStorage.getItem("unihome.lang")) || "auto",
    };
    this._busy = new Set();
    this._unsub = null;
    this._raf = 0;
    this._mount = null;
    this._eidStates = null;
    this._lastLang = "";
    this.shadowRoot.addEventListener("click", (e) => this._onClick(e));
    this.shadowRoot.addEventListener("input", (e) => this._onInput(e));
    this.shadowRoot.addEventListener("change", (e) => this._onChange(e));
    this.shadowRoot.addEventListener("toggle", (e) => {
      if (e.target && e.target.dataset && e.target.dataset.bind === "cssh.adv") this._s.csshAdv = !!e.target.open;
    }, true);
    this.shadowRoot.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.dataset && e.target.dataset.enter) this._act(e.target.dataset.enter, e.target);
    });
  }

  set hass(h) {
    const first = !this._hass;
    const oldConn = this._hass && this._hass.connection;
    const lang = (h && (h.locale?.language || h.language)) || "";
    const langChanged = !first && lang !== this._lastLang;
    this._hass = h;
    if (first || (oldConn && oldConn !== h.connection)) { this._lastLang = lang; this._init(); }
    else if (langChanged) { this._lastLang = lang; this._render(); }
    else if (this._view === "devices" || this._view === "paths") {
      const a = this.shadowRoot.activeElement;
      if (a && (a.tagName === "SELECT" || a.type === "range")) return;
      if (!this._hassDirty(h)) return;
      this._render();
    }
  }
  get hass() { return this._hass; }
  _hassDirty(h) {
    const states = h && h.states;
    if (!states) return false;
    if (!this._eidStates) return true;
    for (const d of this._s.devices || []) {
      for (const e of d.entities || []) {
        if (e.entity_id && states[e.entity_id] !== this._eidStates.get(e.entity_id)) return true;
      }
    }
    return false;
  }
  _snapEidStates() {
    const states = this._hass && this._hass.states;
    if (!states || !this._s.devices) return;
    const m = new Map();
    for (const d of this._s.devices) {
      for (const e of d.entities || []) if (e.entity_id) m.set(e.entity_id, states[e.entity_id]);
    }
    this._eidStates = m;
  }
  set narrow(v) { this._narrow = v; this._render(); }
  set panel(p) { this._panel = p; }
  set route(r) {
    const v = viewFromPath(r && r.path);
    if (v && v !== this._view) this._go(v, false);
  }
  get _view() { return this._s.page === "advanced" ? this._s.sub : this._s.page; }

  connectedCallback() { this._render(); }
  disconnectedCallback() { this._stop(); }

  get t() { return strings(pickLang(this._s.langPref, this._hass && (this._hass.locale?.language || this._hass.language))); }

  async _ws(type, extra = {}) {
    return this._hass.connection.sendMessagePromise({ type, ...extra });
  }

  async _init() {
    this._stop();
    this._s.err = "";
    try {
      const [status, devs] = await Promise.all([this._ws(WS.STATUS), this._ws(WS.DEVICES)]);
      this._setStatus(status);
      this._setDevices(devs);
    } catch (e) {
      this._s.err = (e && (e.message || e.code)) || String(e);
    }
    try {
      this._unsub = await this._hass.connection.subscribeMessage((m) => this._onPush(m), { type: WS.SUBSCRIBE });
    } catch (e) { /* panel still works without live updates */ }
    this._render();
    if (this._view !== "devices") this._loadPage(this._view);
  }

  _stop() {
    if (this._unsub) { try { const u = this._unsub; this._unsub = null; Promise.resolve(u()).catch(() => {}); } catch (e) {} }
    clearTimeout(this._pollT);
  }

  _setStatus(st) {
    this._s.status = st || {};
    const lh = (st && st.latency_history) || {};
    for (const [k, arr] of Object.entries(lh)) this._s.hist[k] = arr.slice(-HISTORY);
    if (!this._s.cssh && st && st.hubs) this._syncCssh(st.hubs);
  }
  _syncCssh(hubs) {
    const cs = (hubs && hubs.central_ssh) || {};
    const hintHost = (hubs && hubs.central && hubs.central[0] && hubs.central[0].host) || "";
    this._s.cssh = {
      enabled: !!cs.enabled,
      host: cs.host || hintHost || "",
      port: cs.port || 22,
      lan_port: cs.lan_port || 18889,
      user: cs.user || "root",
      key_path: cs.key_path || "",
      password: "",
      has_password: !!cs.has_password,
      mode: cs.mode || "ssh_tunnel",
      plaintext: cs.plaintext !== false,
    };
  }

  _setDevices(res) {
    this._s.devices = (res && res.devices) || [];
    const rooms = new Set((res && res.rooms) || []);
    for (const d of this._s.devices) if (d.room) rooms.add(d.room);
    this._s.rooms = [...rooms].sort();
  }

  _onPush(m) {
    if (!m) return;
    const d = m.data || {};
    switch (m.event) {
      case "status": this._setStatus({ ...this._s.status, ...d, latency_history: undefined }); break;
      case "latency": {
        const a = (this._s.hist[d.path] = this._s.hist[d.path] || []);
        a.push(d.p50_ms); if (a.length > HISTORY) a.shift(); break;
      }
      case "device": {
        const list = this._s.devices || (this._s.devices = []);
        const i = list.findIndex((x) => x.did === d.did);
        if (d.removed) { if (i >= 0) list.splice(i, 1); }
        else if (i >= 0) list[i] = { ...list[i], ...d };
        else list.push(d);
        break;
      }
      case "devices": this._setDevices(d); break;
      case "log": {
        this._s.logs.push(d); if (this._s.logs.length > 2000) this._s.logs.splice(0, 500);
        if (this._s.page !== "logs") return; break;
      }
      case "cloud": if (this._s.status) this._s.status.cloud = d; break;
      default: return;
    }
    this._render();
  }

  _go(view, push = true) {
    if (view === "advanced") view = this._s.sub || "paths";
    view = LEGACY[view] || view;
    if (!TOP_VIEWS.has(view) && !ADV_KEYS.includes(view)) view = "devices";
    if (TOP_VIEWS.has(view)) this._s.page = view;
    else { this._s.page = "advanced"; this._s.sub = view; }
    if (view === "root" && !this._s.wiz) this._s.wiz = this._newWiz();
    if (push && this._panel && this._panel.url_path && typeof history !== "undefined") {
      history.replaceState(null, "", `/${this._panel.url_path}/${TOP_VIEWS.has(view) ? view : "advanced/" + view}`);
    }
    this._loadPage(view);
    this._render();
    const m = this.shadowRoot.querySelector("main"); if (m) window.scrollTo(0, 0);
  }

  async _lazyMod(name) {
    const m = (this._mods = this._mods || {});
    if (m[name]) return m[name];
    const url = typeof import.meta !== "undefined" ? String(import.meta.url || "") : "";
    const qi = url.indexOf("?");
    const qs = qi >= 0 ? url.slice(qi) : "";
    try {
      return (m[name] = await import(`./${name}-view.js${qs}`));
    } catch (e) {
      return (m[name] = await import(`/unihome_static/${name}-view.js?t=${Date.now()}`));
    }
  }

  async _loadPage(page) {
    if (!this._hass) return;
    try {
      if (page === "logs") {
        const r = await this._ws(WS.LOGS, { limit: 500 });
        this._s.logs = (r && r.lines) || [];
      } else if (page === "ecosystems") {
        const [, eco] = await Promise.all([this._lazyMod("ecosystems"), this._ws(WS.ECOSYSTEMS)]);
        this._s.eco = eco;
      } else if (page === "energy") {
        const [, res] = await Promise.all([this._lazyMod("energy"), this._ws(WS.SGCC_STATUS)]);
        this._s.energy = res;
      } else if (page === "customizes") {
        const [, res] = await Promise.all([this._lazyMod("customizes"), this._ws(WS.CUSTOMIZES_GET)]);
        this._s.customizes = res;
      } else if (page === "settings" || page === "keys" || page === "hubs") {
        const reqs = page === "hubs" ? [this._ws(WS.SETTINGS_GET), this._ws(WS.STATUS)] : [this._ws(WS.SETTINGS_GET)];
        const [r, st] = await Promise.all(reqs);
        this._s.settings = (r && r.options) || {};
        this._s.schema = (r && r.schema) || [];
        if (st) this._setStatus(st);
        if (page === "settings") this._s.draft = {};
      } else if (page === "import") {
        const r = await this._ws(WS.FILTERS_GET);
        this._s.flt = { saved: r.filters, draft: JSON.parse(JSON.stringify(r.filters)), choices: r.choices, preview: r.preview };
      } else if (page === "paths" || page === "devices" || page === "cloud") {
        const [st, dv] = await Promise.all([this._ws(WS.STATUS), this._ws(WS.DEVICES)]);
        this._setStatus(st); this._setDevices(dv);
      }
    } catch (e) { this._toast(this._errText(e)); }
    this._render();
    if (page === "logs" && this._s.follow) this._scrollLogs();
  }

  _errText(e) { return `${this.t.error}: ${(e && (e.message || e.code)) || e}`; }
  _toast(msg) {
    this._s.toast = msg; this._render();
    clearTimeout(this._toastT); this._toastT = setTimeout(() => { this._s.toast = ""; this._render(); }, 2600);
  }

  _onClick(e) {
    const el = e.target.closest("[data-a]");
    if (!el || el.disabled) return;
    this._act(el.dataset.a, el);
  }
  _onInput(e) {
    const el = e.target, k = el.dataset.bind;
    if (!k) return;
    if (k === "q" || k === "logQ" || k === "oauthCode") { this._s[k] = el.value; if (k !== "oauthCode") this._render(); }
    else if (k.startsWith("chost.")) { (this._s.chost = this._s.chost || { host: "", port: 18883 })[k.slice(6)] = el.value; }
    else if (k.startsWith("wiz.")) { this._s.wiz[k.slice(4)] = el.value; this._render(); }
    else if (k.startsWith("key.")) { this._s.keyDraft[k.slice(4)] = el.value; this._render(); }
    else if (k.startsWith("cssh.")) { if (el.type === "checkbox" || el.type === "radio") return; this._ensureCssh()[k.slice(5)] = el.value; this._render(); }
    else if (k.startsWith("esp.")) { if (el.type === "checkbox") return; (this._s.espDraft = this._s.espDraft || {})[k.slice(4)] = el.value; }
    else if (k.startsWith("lazy.")) { if (el.type === "checkbox") return; this._setLazy(k, el.value); this._render(); }
    else if (k.startsWith("set.")) { this._setDraft(k.slice(4), el); }
  }
  _setLazy(k, val) {
    const [, m, f] = k.split(".");
    ((this._s.lazyDraft = this._s.lazyDraft || {})[m] = this._s.lazyDraft[m] || {})[f] = val;
  }
  _onChange(e) {
    const el = e.target, k = el.dataset.bind;
    if (el.dataset.ch === "bright") return this._act("bright", el);
    if (el.dataset.ch === "pathset") return this._act("pathset", el);
    if (el.dataset.ch === "dispset") return this._act("dispset", el);
    if (!k) return;
    if (k === "room" || k === "online" || k === "logLevel") { this._s[k] = el.value; this._render(); }
    else if (k === "lang") { this._s.langPref = el.value; try { localStorage.setItem("unihome.lang", el.value); } catch (x) {} this._render(); }
    else if (k === "region") { this._s.cloudRegion = el.value; }
    else if (k.startsWith("cssh.")) {
      const f = k.slice(5), c = this._ensureCssh();
      c[f] = el.type === "checkbox" ? el.checked : (f === "port" ? parseInt(el.value, 10) || 22 : f === "lan_port" ? parseInt(el.value, 10) || 18889 : el.value);
      if (f === "mode") this._s.csshAdv = c.mode !== "lan_direct" || !(this._s.status?.hubs?.central_ssh?.enabled);
      this._render();
    }
    else if (k.startsWith("flt.")) this._fltChange(k.slice(4), el);
    else if (k.startsWith("esp.") && el.type === "checkbox") { (this._s.espDraft = this._s.espDraft || {})[k.slice(4)] = !!el.checked; this._render(); }
    else if (k.startsWith("lazy.")) { this._setLazy(k, el.type === "checkbox" ? el.checked : el.value); this._render(); }
    else if (k.startsWith("set.")) this._setDraft(k.slice(4), el);
  }
  _ensureCssh() {
    if (!this._s.cssh) this._syncCssh(this._s.status && this._s.status.hubs);
    if (!this._s.cssh.lan_port) this._s.cssh.lan_port = 18889;
    return this._s.cssh;
  }

  _fltChange(key, el) {
    const f = this._s.flt; if (!f) return;
    const d = f.draft;
    if (key === "logic") d.logic = el.value;
    else if (key === "home") {
      const set = new Set(d.homes || []); el.checked ? set.add(el.dataset.v) : set.delete(el.dataset.v); d.homes = [...set];
    } else if (key.endsWith(".mode")) d[key.split(".")[0]].mode = el.value;
    else if (key.endsWith(".item")) {
      const c = key.split(".")[0], set = new Set(d[c].items || []);
      el.checked ? set.add(el.dataset.v) : set.delete(el.dataset.v); d[c].items = [...set];
    }
    clearTimeout(this._fltT);
    this._fltT = setTimeout(async () => {
      try { f.preview = await this._ws(WS.FILTERS_PREVIEW, { filters: d }); } catch (e) { this._toast(this._errText(e)); }
      this._render();
    }, 250);
    this._render();
  }

  _setDraft(key, el) {
    const f = this._s.schema.find((x) => x.key === key) || {};
    let v = el.type === "checkbox" ? el.checked : el.value;
    if (f.type === "int") v = v === "" ? null : parseInt(v, 10);
    if (f.type === "float") v = v === "" ? null : parseFloat(v);
    if (JSON.stringify(v) === JSON.stringify(this._s.settings[key])) delete this._s.draft[key];
    else this._s.draft[key] = v;
    this._render();
  }

  async _act(a, el) {
    const ds = el.dataset;
    const s = this._s;
    try {
      switch (a) {
        case "nav": return this._go(ds.p);
        case "menu": return this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
        case "reload": return this._init();
        case "room": s.room = s.room === ds.v ? "" : ds.v; return this._render();
        case "loc": s.loc = s.loc === ds.v ? "" : ds.v; return this._render();
        case "cat": s.cat = s.cat === ds.v ? "" : ds.v; return this._render();
        case "expand": s.expanded.has(ds.did) ? s.expanded.delete(ds.did) : s.expanded.add(ds.did); return this._render();
        case "svc": {
          if (ds.confirm && !window.confirm(this.t[ds.confirm])) return;
          await this._hass.callService(ds.domain, ds.svc, { entity_id: ds.eid });
          return;
        }
        case "bright": {
          await this._hass.callService("light", "turn_on", { entity_id: ds.eid, brightness_pct: Number(el.value) });
          return;
        }
        case "pathset": {
          const path = el.value || null;
          await this._ws(WS.PATH_SET, { did: ds.did, path });
          const d = (s.devices || []).find((x) => x.did === ds.did);
          if (d) { d.pinned = path; if (path) d.path = path; }
          this._toast(this.t.saved); return;
        }
        case "wiz_open": s.wiz = this._newWiz(); return this._view === "root" ? this._render() : this._go("root");
        case "wiz_close": s.wiz = null; return this._go("hubs");
        case "wiz_back": s.wiz.step = Math.max(1, s.wiz.step - 1); s.wiz.confirm = ""; return this._render();
        case "wiz_detect": {
          if (!s.wiz.host.trim()) return;
          this._busy.add("wiz"); this._render();
          const q = { host: s.wiz.host.trim() }; if (s.wiz.model.trim()) q.model = s.wiz.model.trim();
          s.wiz.det = await this._ws(WS.ROOT_DETECT, q).finally(() => this._busy.delete("wiz"));
          return this._render();
        }
        case "wiz_attach": {
          const det = s.wiz.det || {};
          if (!det.host) return;
          this._busy.add("wiz"); this._render();
          await this._ws(WS.ROOT_ATTACH, { host: det.host, model: det.model || s.wiz.model || "" }).finally(() => this._busy.delete("wiz"));
          s.wiz = null; this._toast(this.t.saved); return this._go("hubs");
        }
        case "wiz_plan": {
          this._busy.add("wiz"); this._render();
          s.wiz.plan = await this._ws(WS.ROOT_PLAN, { host: s.wiz.det.host, profile: s.wiz.det }).finally(() => this._busy.delete("wiz"));
          s.wiz.step = 2; return this._render();
        }
        case "wiz_to_confirm": s.wiz.step = 3; s.wiz.result = null; return this._render();
        case "wiz_exec": {
          const p = s.wiz.plan;
          if (!p || s.wiz.confirm !== p.confirm_token) return;
          this._busy.add("wiz"); this._render();
          s.wiz.result = await this._ws(WS.ROOT_EXECUTE, { plan: p, confirm: s.wiz.confirm }).finally(() => this._busy.delete("wiz"));
          return this._render();
        }
        case "cloud_start": {
          const method = ds.method || "qr";
          this._busy.add("cloud"); this._render();
          const r = await this._ws(WS.CLOUD_START, { method, region: s.cloudRegion || (s.status?.cloud?.region) || "cn" }).finally(() => this._busy.delete("cloud"));
          s.cloud = { ...r, state: "pending", t0: Date.now() }; s.oauthCode = "";
          if (method === "oauth" && r.url) window.open(r.url, "_blank", "noopener");
          this._render(); if (method !== "oauth") this._pollCloud(); return;
        }
        case "cloud_oauth_submit": {
          const f = s.cloud, v = (s.oauthCode || "").trim();
          if (!f || !v) return;
          this._busy.add("cloud"); this._render();
          const r = await this._ws(WS.CLOUD_OAUTH_SUBMIT, { flow_id: f.flow_id, code_or_url: v }).finally(() => this._busy.delete("cloud"));
          if (r && r.state === "done") { clearTimeout(this._pollT); s.cloud = r; s.oauthCode = ""; }
          else { s.cloud = { ...f, ...r }; }
          return this._render();
        }
        case "cloud_cancel": clearTimeout(this._pollT); s.cloud = null; s.oauthCode = ""; return this._render();
        case "key_save": {
          const mac = ds.mac, v = (s.keyDraft[mac] || "").trim().toLowerCase();
          if (!/^[0-9a-f]{32}$/.test(v)) return this._toast(this.t.key_invalid);
          const cur = (s.settings && s.settings.ble_bindkeys) || {};
          const r = await this._ws(WS.SETTINGS_SET, { options: { ble_bindkeys: { ...cur, [mac]: v } } });
          s.settings = (r && r.options) || s.settings; delete s.keyDraft[mac];
          const d = (s.devices || []).find((x) => x.mac === mac); if (d) { d.bindkey = "set"; d.bindkey_source = "manual"; }
          this._toast(this.t.saved); return;
        }
        case "gw_ctl": {
          const r = await this._ws(WS.GATEWAY_CONTROL, { gateway: ds.host, action: ds.act, dry_run: true });
          s.gwCtl = { host: ds.host, action: ds.act, plan: r.plan };
          return this._render();
        }
        case "gw_ctl_run": {
          const g = s.gwCtl;
          if (!g) return;
          const r = await this._ws(WS.GATEWAY_CONTROL, { gateway: g.host, action: g.action, dry_run: false, confirm: g.action });
          s.gwCtl = null;
          this._toast(r.ran ? this.t.gw_sent : (r.reason || this.t.error));
          return this._render();
        }
        case "gw_ctl_close": s.gwCtl = null; return this._render();
        case "cssh_pwd_vis": s.csshShowPwd = !s.csshShowPwd; return this._render();
        case "cssh_probe": {
          const c = this._ensureCssh();
          if (!c.host.trim()) return;
          c.lan_port = Number(c.lan_port || 18889);
          this._busy.add("cssh"); this._render();
          s.csshProbe = await this._ws(WS.CENTRAL_SSH_PROBE, {
            host: c.host.trim(), port: Number(c.port) || 22, user: c.user || "root",
            key_path: c.key_path || "", password: c.password || "",
          }).finally(() => this._busy.delete("cssh"));
          if (s.csshProbe && s.csshProbe.reachable && s.csshProbe.recommended_mode) c.mode = s.csshProbe.recommended_mode;
          return this._render();
        }
        case "cssh_save": {
          const c = this._ensureCssh();
          if (!c.host.trim()) return;
          this._busy.add("cssh"); this._render();
          const r = await this._ws(WS.CENTRAL_SSH_SAVE, {
            enabled: true, host: c.host.trim(), port: Number(c.port) || 22,
            lan_port: Number(c.lan_port || 18889), user: c.user || "root",
            key_path: c.key_path || "", password: c.password || "", keep_password: !c.password && !!c.has_password,
            mode: c.mode || "ssh_tunnel", plaintext: c.plaintext !== false,
          }).finally(() => this._busy.delete("cssh"));
          if (r && r.central_ssh) s.cssh = { ...r.central_ssh, lan_port: r.central_ssh.lan_port || 18889, password: "" };
          this._toast(this.t.saved);
          return this._loadPage("hubs");
        }
        case "cssh_clear": {
          this._busy.add("cssh"); this._render();
          const r = await this._ws(WS.CENTRAL_SSH_CLEAR).finally(() => this._busy.delete("cssh"));
          s.csshProbe = null; s.csshAdv = null; s.csshShowPwd = false;
          s.cssh = r && r.central_ssh ? { ...r.central_ssh, lan_port: r.central_ssh.lan_port || 18889, password: "" } : null;
          this._toast(this.t.saved);
          return this._loadPage("hubs");
        }
        case "chost_save": {
          const ch = s.chost || {}, host = String(ch.host || "").trim();
          if (!host) return;
          this._busy.add("chost"); this._render();
          await this._ws(WS.CENTRAL_HOST_SAVE, { host, port: parseInt(ch.port, 10) || 18883 }).finally(() => this._busy.delete("chost"));
          s.chost = { host: "", port: 18883 };
          this._toast(this.t.saved);
          return this._loadPage("hubs");
        }
        case "chost_clear": {
          this._busy.add("chost"); this._render();
          await this._ws(WS.CENTRAL_HOST_CLEAR, ds.host ? { host: ds.host } : {}).finally(() => this._busy.delete("chost"));
          this._toast(this.t.saved);
          return this._loadPage("hubs");
        }
        case "set_toggle": {
          const r = await this._ws(WS.SETTINGS_SET, { options: { [ds.key]: !(s.settings && s.settings[ds.key]) } });
          s.settings = (r && r.options) || s.settings; this._toast(this.t.saved);
          return this._loadPage("hubs");
        }
        case "set_default": {
          const f = s.schema.find((x) => x.key === ds.key);
          if (f) { if (JSON.stringify(f.default) === JSON.stringify(s.settings[f.key])) delete s.draft[f.key]; else s.draft[f.key] = f.default; }
          return this._render();
        }
        case "set_save": {
          const r = await this._ws(WS.SETTINGS_SET, { options: s.draft });
          s.settings = (r && r.options) || { ...s.settings, ...s.draft }; s.draft = {};
          return this._toast(this.t.saved);
        }
        case "set_discard": s.draft = {}; return this._render();
        case "dispset": {
          const d = (s.devices || []).find((x) => x.did === ds.did);
          const e = d && (d.entities || []).find((x) => x.key === ds.key);
          if (!e) return;
          const cur = { ...(e.display || {}) };
          if (ds.opt === "binary") cur.binary = el.value;
          else if (ds.opt === "dead_zone") cur.dead_zone = Math.max(0, Math.min(5, parseInt(el.value, 10) || 0));
          else if (ds.opt === "reverse") cur.reverse = !!el.checked;
          const r = await this._ws(WS.DISPLAY_SET, { did: ds.did, key: ds.key, options: cur });
          e.display = r.display; this._toast(this.t.saved); return this._render();
        }
        case "spec_refresh": {
          const key = "spec:" + (ds.did || "");
          if (this._busy.has(key)) return;
          this._busy.add(key); this._render();
          const r = await this._ws(WS.SPEC_REFRESH, ds.did ? { did: ds.did } : {}).finally(() => this._busy.delete(key));
          this._toast(`${this.t.spec_refreshed}: ${r.devices}${r.failed && r.failed.length ? ` · ${this.t.error} ${r.failed.length}` : ""}`);
          return this._loadPage(this._view);
        }
        case "flt_save": {
          const r = await this._ws(WS.FILTERS_SET, { filters: s.flt.draft });
          s.flt.saved = r.filters; s.flt.draft = JSON.parse(JSON.stringify(r.filters)); s.flt.preview = r.preview;
          this._toast(this.t.saved); return this._loadPage("import");
        }
        case "flt_discard": s.flt.draft = JSON.parse(JSON.stringify(s.flt.saved)); return this._loadPage("import");
        case "log_follow": s.follow = !s.follow; this._render(); if (s.follow) this._scrollLogs(); return;
        case "log_copy": {
          const txt = this._filteredLogs().map((l) => `${l.ts || ""} ${l.level} ${l.logger || ""} ${l.msg}`).join("\n");
          await navigator.clipboard.writeText(txt); return this._toast(this.t.copied);
        }
        case "log_reload": return this._loadPage("logs");
        case "esp_refresh": return this._loadPage("ecosystems");
        case "esp_save": {
          const d = s.espDraft || {}, eco = (s.eco && s.eco.esphome) || {};
          s.eco = await this._ws(WS.ESPHOME_ACTION, {
            action: "save_config",
            enabled: d.enabled !== undefined ? !!d.enabled : (eco.enabled !== undefined ? !!eco.enabled : true),
            yaml_dir: d.yaml_dir !== undefined ? d.yaml_dir : (eco.yaml_dir || ""),
            idle_ttl_s: Number(d.idle_ttl_s !== undefined ? d.idle_ttl_s : (eco.idle_ttl_s || 120)),
            persistent: d.persistent !== undefined ? !!d.persistent : (eco.persistent !== undefined ? !!eco.persistent : true),
          });
          s.espDraft = null; this._toast(this.t.saved); return this._render();
        }
        case "esp_upgrade_core": {
          if (this._busy.has("esp_core")) return;
          this._busy.add("esp_core"); this._render();
          const r = await this._ws(WS.ESPHOME_ACTION, { action: "upgrade_core" }).finally(() => this._busy.delete("esp_core"));
          if (r && r.payload) s.eco = r.payload;
          this._toast(this.t.saved); return this._render();
        }
        case "esp_connect": case "esp_disconnect": case "esp_switch": case "esp_ota_update": {
          const id = ds.node, bk = "esp:" + id;
          if (this._busy.has(bk)) return;
          this._busy.add(bk); this._render();
          const args = { action: a.slice(4), node_id: id };
          if (a === "esp_switch") { args.entity = ds.ent; args.state = ds.next === "1"; }
          const r = await this._ws(WS.ESPHOME_ACTION, args).finally(() => this._busy.delete(bk));
          const list = s.eco && s.eco.esphome && s.eco.esphome.nodes;
          if (r && r.node && Array.isArray(list)) {
            const i = list.findIndex((n) => n.node_id === id);
            if (i >= 0) list[i] = { ...list[i], ...r.node };
            s.eco.counts.esphome_connected = list.filter((n) => n.connected).length;
          }
          if (a === "esp_ota_update") this._toast(this.t.saved);
          return this._render();
        }
        case "lazy": {
          const mod = await this._lazyMod(ds.mod);
          return mod.handleAction && mod.handleAction({ fn: ds.fn, el, ds, panel: this, WS });
        }
      }
    } catch (e) {
      this._toast(this._errText(e));
    }
  }

  _newWiz() { return { step: 1, host: "", model: "", det: null, plan: null, confirm: "", result: null }; }

  async _pollCloud() {
    clearTimeout(this._pollT);
    const c = this._s.cloud;
    if (!c || c.state !== "pending") return;
    try {
      const r = await this._ws(WS.CLOUD_POLL, { flow_id: c.flow_id });
      if (this._s.cloud !== c) return;
      c.state = r.state; c.error = r.error || "";
      if (r.state === "done") { setTimeout(() => this._loadPage("cloud"), 800); }
      this._render();
    } catch (e) { c.state = "error"; c.error = String(e.message || e); this._render(); }
    if (c.state === "pending") this._pollT = setTimeout(() => this._pollCloud(), 2000);
  }

  _scrollLogs() {
    requestAnimationFrame(() => { const l = this.shadowRoot.querySelector(".logs"); if (l) l.scrollTop = l.scrollHeight; });
  }

  _render() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = 0; this._paint(); });
  }

  _paint() {
    const root = this.shadowRoot, t = this.t, s = this._s;
    const act = root.activeElement;
    const focus = act && act.dataset && act.dataset.bind ? { k: act.dataset.bind, a: act.selectionStart, b: act.selectionEnd } : null;
    const logEl = root.querySelector(".logs");
    const logScroll = logEl ? logEl.scrollTop : 0;
    let body;
    if (!this._hass) body = `<div class="empty">${icon("refresh", 40, "spin")}<p>${t.loading}</p></div>`;
    else if (s.err && !s.status) body = `<div class="banner err">${icon("alert-circle-outline")}<div>${esc(t.error)}: ${esc(s.err)} <button class="btn sm" data-a="reload">${t.retry}</button></div></div>`;
    else if (!s.status) body = `<div class="empty">${icon("refresh", 40, "spin")}<p>${t.loading}</p></div>`;
    else body = this[`_p_${this._view}`]();
    const narrow = this._narrow;
    const html = `
<header>${narrow ? `<button class="ib" data-a="menu" title="menu" aria-label="menu">${icon("menu", 24)}</button>` : ""}
${icon("home-automation", 26)}<h1>${t.title}</h1><span class="sub">${t.subtitle}</span><span class="sp"></span>
<button class="ib" data-a="reload" title="${t.refresh}" aria-label="${esc(t.refresh)}">${icon("refresh", 22)}</button></header>
<nav aria-label="${esc(t.nav_devices)}">${TOP.map(([p, ic]) => `<button class="${s.page === p ? "on" : ""}" ${s.page === p ? 'aria-current="page"' : ""} data-a="nav" data-p="${p}">${icon(ic, 18)}${t["nav_" + p]}</button>`).join("")}</nav>
${s.page === "advanced" ? `<nav class="subnav" aria-label="${esc(t.nav_advanced)}">${ADV.map(([p, ic]) => `<button class="${s.sub === p ? "on" : ""}" ${s.sub === p ? 'aria-current="page"' : ""} data-a="nav" data-p="${p}">${icon(ic, 16)}${t["nav_" + p]}</button>`).join("")}</nav>` : ""}
<main>${body}</main>${s.toast ? `<div class="toast" role="status" aria-live="polite">${esc(s.toast)}</div>` : ""}`;
    if (typeof document !== "undefined") {
      if (!this._mount) {
        const st = document.createElement("style");
        st.textContent = CSS;
        const m = document.createElement("div");
        root.replaceChildren(st, m);
        this._mount = m;
      }
      this._mount.innerHTML = html;
    } else {
      root.innerHTML = `<style>${CSS}</style>${html}`;
    }
    this._snapEidStates();
    if (focus) {
      const el = root.querySelector(`[data-bind="${focus.k}"]`);
      if (el) { el.focus(); try { if (focus.a != null) el.setSelectionRange(focus.a, focus.b); } catch (e) {} }
    }
    const nl = root.querySelector(".logs");
    if (nl) nl.scrollTop = s.follow ? nl.scrollHeight : logScroll;
  }

  _stateLabel(st) { return this.t["state_" + st] || st || this.t.unknown; }
  _stateCls(st) { return { connected: "ok", error: "err", waiting_login: "warn", connecting: "warn", searching: "warn" }[st] || ""; }
  _latCls(ms) { return ms == null || isNaN(ms) ? "muted" : ms <= 25 ? "ok" : ms <= 100 ? "warn" : "err"; }

  _p_paths() {
    const t = this.t, s = this._s, st = s.status, devs = s.devices || [];
    const c = st.counts || {};
    const n = c.devices ?? devs.length, on = c.online ?? devs.filter((d) => d.online).length;
    const off = c.offline ?? (n - on), ents = c.entities ?? devs.reduce((a, d) => a + (d.entities || []).length, 0);
    const tiles = [["devices", n, t.devices, ""], ["check", on, t.online, "ok"], ["alert-outline", off, t.offline, off ? "err" : ""], ["toggle-switch", ents, t.entities, ""]];
    const trs = st.transports || [];
    const byPath = {};
    for (const d of devs) { const k = d.path || "-"; byPath[k] = (byPath[k] || 0) + 1; }
    const order = trs.map((x) => x.name).filter((x) => byPath[x]).concat(Object.keys(byPath).filter((k) => !trs.some((x) => x.name === k)));
    const total = devs.length || 1;
    const allHist = this._mergedHistory();
    const cloud = st.cloud || {};
    return `
${!cloud.logged_in ? `<div class="banner warn">${icon("cloud-outline")}<div>${t.not_logged_in}. ${t.cloud_fills} <button class="btn sm" data-a="nav" data-p="cloud">${t.cloud_login}</button></div></div>` : ""}
<div class="grid g4">${tiles.map(([ic, v, l, cls]) => `<div class="card tile"><div class="ic ${cls}">${icon(ic, 24)}</div><div><div class="n num">${v}</div><div class="l">${l}</div></div></div>`).join("")}</div>
<div class="grid g2 mt">
<div class="card"><h2>${icon("lan-connect")}${t.path_health}</h2>
${trs.length ? trs.map((x) => `<div class="row">${icon(KIND_ICONS[x.kind] || "lan-connect", 22, "muted")}<div class="name"><b>${esc(x.label || x.name)}</b><small>${x.devices ?? 0} ${t.devices}${x.errors ? ` · <span class="err">${x.errors} ${t.errors}</span>` : ""}${x.last_error ? ` · ${esc(x.last_error)}` : ""}</small></div>
${x.kind === "central_mips" ? `<button class="btn sm" data-a="nav" data-p="hubs" title="${esc(t.ssh_title)}">${icon("flash", 14)}SSH</button>` : ""}<span class="muted">${sparkline(s.hist[x.name], 90, 28)}</span><span class="num ${this._latCls(x.rtt_ms)}" style="min-width:56px;text-align:right">${fmtMs(x.rtt_ms)} ${t.ms}</span><span class="pill ${this._stateCls(x.state)}"><span class="dot" aria-hidden="true"></span>${this._stateLabel(x.state)}</span></div>`).join("") : `<div class="empty">${t.no_path}</div>`}
</div>
<div class="card"><h2>${icon("timer-outline")}${t.latency_trend}<span class="sp"></span><span class="num muted">${fmtMs(allHist[allHist.length - 1])} ${t.ms}</span></h2>
${sparkline(allHist, 600, 90).replace('width="600"', 'width="100%"').replace("<svg ", '<svg preserveAspectRatio="none" ')}
<h2 class="mt">${icon("swap-horizontal")}${t.by_path}</h2>
<div class="bar">${order.map((k, i) => `<i style="width:${(byPath[k] / total) * 100}%;background:${k === "-" ? "var(--uh-err)" : PATH_COLORS[i % PATH_COLORS.length]}" title="${esc(k)}"></i>`).join("")}</div>
<div class="legend">${order.map((k, i) => `<span><i style="background:${k === "-" ? "var(--uh-err)" : PATH_COLORS[i % PATH_COLORS.length]}"></i>${esc(k === "-" ? t.no_path : this._pathLabel(k))} <b class="num">${byPath[k]}</b></span>`).join("")}</div>
</div></div>
${this._pathList()}`;
  }

  _pathList() {
    const t = this.t, s = this._s, list = this._filteredDevices();
    return `<div class="card" style="margin-top:16px"><h2>${icon("swap-horizontal")}${t.dev_paths}<span class="sp"></span>
<button class="btn sm" data-a="spec_refresh" title="${t.spec_refresh_all}" ${this._busy.has("spec:") ? "disabled" : ""}>${icon("refresh", 16, this._busy.has("spec:") ? "spin" : "")}${t.spec_refresh_all}</button></h2>
<div class="toolbar"><div class="search">${icon("magnify")}<input type="search" data-bind="q" placeholder="${t.search}" value="${esc(s.q)}"></div>
<select data-bind="room"><option value="">${t.all_rooms}</option>${s.rooms.map((r) => `<option ${s.room === r ? "selected" : ""} value="${esc(r)}">${esc(r)}</option>`).join("")}<option value="-" ${s.room === "-" ? "selected" : ""}>${t.no_room}</option></select>
<select data-bind="online"><option value="">${t.all_status}</option><option value="on" ${s.online === "on" ? "selected" : ""}>${t.only_online}</option><option value="off" ${s.online === "off" ? "selected" : ""}>${t.only_offline}</option></select>
<span class="muted num">${list.length} / ${(s.devices || []).length}</span></div>
${list.length ? list.map((d) => this._pathRow(d)).join("") : `<div class="empty">${t.no_devices}</div>`}</div>`;
  }

  _mergedHistory() {
    const s = this._s, trs = (s.status && s.status.transports) || [];
    const w = {}; for (const d of s.devices || []) if (d.path) w[d.path] = (w[d.path] || 0) + 1;
    const series = trs.filter((x) => s.hist[x.name] && s.hist[x.name].length && w[x.name]);
    const len = Math.max(0, ...series.map((x) => s.hist[x.name].length));
    const out = [];
    for (let i = 0; i < len; i++) {
      let sum = 0, ws = 0;
      for (const x of series) { const a = s.hist[x.name], v = a[a.length - len + i]; if (v != null) { sum += v * w[x.name]; ws += w[x.name]; } }
      out.push(ws ? sum / ws : null);
    }
    return out;
  }

  _pathLabel(name) {
    const tr = ((this._s.status && this._s.status.transports) || []).find((x) => x.name === name);
    return (tr && (tr.label || tr.name)) || name;
  }

  _filteredDevices() {
    const s = this._s, q = s.q.trim().toLowerCase();
    return (s.devices || []).filter((d) =>
      (!s.room || (s.room === "-" ? !d.room : d.room === s.room)) &&
      (!s.online || (s.online === "on" ? d.online : !d.online)) &&
      (!s.loc || (s.loc === "off" ? !d.online : localityOf(d) === s.loc)) &&
      (!s.cat || (d.category || deviceType(d)) === s.cat) &&
      (!q || [d.name, d.model, d.did, d.room, d.ip, d.path].some((v) => v && String(v).toLowerCase().includes(q))))
      .sort((a, b) => (b.online ? 1 : 0) - (a.online ? 1 : 0) || String(a.room || "~").localeCompare(String(b.room || "~")) || String(a.name).localeCompare(String(b.name)));
  }

  _p_devices() {
    const t = this.t, s = this._s, all = s.devices || [], list = this._filteredDevices(), cloud = (s.status && s.status.cloud) || {};
    const groups = new Map();
    for (const d of list) { const k = d.room || ""; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(d); }
    const keys = [...groups.keys()].sort((x, y) => (x === "") - (y === "") || x.localeCompare(y));
    const rooms = s.rooms.filter((r) => all.some((d) => d.room === r));
    const cats = [...new Set(all.map((d) => d.category || deviceType(d)).filter(Boolean))].sort();
    const nLoc = all.filter((d) => localityOf(d) === "local").length;
    const nCld = all.filter((d) => localityOf(d) === "cloud").length;
    const nOff = all.filter((d) => !d.online).length;
    const chip = (act, cur, v, label) => `<button class="chip ${cur === v ? "on" : ""}" aria-pressed="${cur === v}" data-a="${act}" data-v="${esc(v)}">${esc(label)}</button>`;
    const lchip = (v, label, n) => `<button class="chip ${s.loc === v ? "on" : ""}" aria-pressed="${s.loc === v}" data-a="loc" data-v="${v}">${esc(label)} <span class="num">${n}</span></button>`;
    return `${!cloud.logged_in && !all.length ? `<div class="banner warn">${icon("qrcode")}<div>${t.setup_hint} <button class="btn sm" data-a="nav" data-p="cloud">${t.cloud_login}</button></div></div>` : ""}
<div class="toolbar"><div class="search">${icon("magnify")}<input type="search" data-bind="q" placeholder="${t.search_simple}" value="${esc(s.q)}" aria-label="${esc(t.search_simple)}"></div>
${all.length ? `<div class="loc-pills">${lchip("", t.loc_all, all.length)}${lchip("local", t.loc_local, nLoc)}${nCld ? lchip("cloud", t.loc_cloud, nCld) : ""}${nOff ? lchip("off", t.offline, nOff) : ""}</div>` : ""}</div>
${rooms.length > 1 ? `<div class="chips rooms">${chip("room", s.room, "", t.all_rooms)}${rooms.map((r) => chip("room", s.room, r, r)).join("")}${all.some((d) => !d.room) ? chip("room", s.room, "-", t.no_room) : ""}</div>` : ""}
${cats.length > 1 ? `<div class="chips rooms">${chip("cat", s.cat, "", t.loc_all)}${cats.map((c) => chip("cat", s.cat, c, t["type_" + c] || c)).join("")}</div>` : ""}
${list.length ? keys.map((k) => `<section class="room"><h2>${esc(k || t.no_room)}<span class="pill num">${groups.get(k).length}</span></h2>
<div class="grid gd">${groups.get(k).map((d) => this._devCard(d)).join("")}</div></section>`).join("")
      : `<div class="empty">${icon("devices", 48)}<p>${t.no_devices}</p></div>`}`;
  }

  _p_import() {
    const t = this.t, f = this._s.flt;
    if (!f) return `<div class="empty">${icon("refresh", 40, "spin")}<p>${t.loading}</p></div>`;
    const d = f.draft, ch = f.choices || {}, pv = f.preview || {};
    const dirty = JSON.stringify(d) !== JSON.stringify(f.saved);
    const chip = (bind, v, label, on) => `<label class="${on ? "on" : ""}"><input type="checkbox" data-bind="${bind}" data-v="${esc(v)}" ${on ? "checked" : ""}>${esc(label)}</label>`;
    const homes = ch.homes || [];
    const cat = (c) => {
      const opts = c === "devices" ? (ch.devices || []).map((x) => ({ value: x.did, label: `${x.name}${x.room ? " · " + x.room : ""}` }))
        : (ch[c] || []).map((x) => ({ value: x.value, label: `${c === "connection" ? (t["conn_" + x.value] || x.value) : x.value} (${x.count})` }));
      const sel = new Set(d[c].items || []);
      return `<div class="set" style="grid-template-columns:1fr"><div><b>${t["flt_" + c]}</b>
<select data-bind="flt.${c}.mode" style="margin-left:8px"><option value="exclude" ${d[c].mode === "exclude" ? "selected" : ""}>${t.flt_exclude}</option><option value="include" ${d[c].mode === "include" ? "selected" : ""}>${t.flt_include}</option></select></div>
<div class="chips">${opts.length ? opts.map((o) => chip(`flt.${c}.item`, o.value, o.label, sel.has(o.value))).join("") : `<span class="muted">–</span>`}</div></div>`;
    };
    return `<div class="banner">${icon("information-outline")}<div>${t.flt_hint}</div></div>
<div class="card"><h2>${icon("home-automation")}${t.flt_homes}</h2><div class="chips">${homes.length ? homes.map((h) => chip("flt.home", h.value, `${h.value} (${h.count})`, (d.homes || []).includes(h.value))).join("") : `<span class="muted">${t.flt_no_homes}</span>`}</div>
<small class="muted">${t.flt_homes_hint}</small></div>
<div class="card" style="margin-top:16px"><h2>${icon("tune")}${t.flt_title}<span class="sp"></span>
<label class="muted" style="font-size:13px">${t.flt_logic} <select data-bind="flt.logic"><option value="or" ${d.logic === "or" ? "selected" : ""}>${t.flt_or}</option><option value="and" ${d.logic === "and" ? "selected" : ""}>${t.flt_and}</option></select></label></h2>
${FILTER_CATS.map(cat).join("")}</div>
<div class="card" style="position:sticky;bottom:12px;margin-top:16px;display:flex;align-items:center;gap:12px">
<span class="num"><b>${pv.included ?? "–"}</b> / ${pv.total ?? "–"} ${t.flt_match}</span><span style="flex:1"></span>
${dirty ? `<span class="dirty">● ${t.changed}</span><button class="btn" data-a="flt_discard">${t.cancel}</button>` : ""}
<button class="btn pri" data-a="flt_save" ${dirty ? "" : "disabled"}>${t.save}</button></div>`;
  }

  _entState(e) {
    const hs = e.entity_id && this._hass.states && this._hass.states[e.entity_id];
    return hs || { state: e.state ?? "unknown", attributes: e.attributes || {} };
  }

  _devCard(d) {
    const t = this.t, p = primaryEntity(d), type = deviceType(d);
    const st = p ? this._entState(p) : { state: "unknown", attributes: {} };
    const active = ["on", "open", "opening", "cleaning", "heat", "cool", "auto", "dry", "fan_only", "unlocked", "playing"].includes(st.state);
    const stateTxt = this._stateText(p, st);
    return `<article class="card dev ${d.online ? "" : "off"}">
<div class="top"><div class="di ${active && d.online ? "act" : ""}">${icon(deviceIcon(d), 24)}</div>
<div class="t"><b title="${esc(d.name)}">${esc(d.name || d.did)}</b><small>${d.online ? (t["type_" + type] || type) : `<span class="err">${t.offline}</span>`}${d.spec_url && /^https:\/\/home\.miot-spec\.com\//.test(d.spec_url) ? ` · <a class="speclnk" href="${esc(d.spec_url)}" target="_blank" rel="noopener noreferrer" title="home.miot-spec.com">Spec ↗</a>` : ""}</small></div>
${stateTxt ? `<span class="st">${stateTxt}</span>` : ""}${this._badge(d)}</div>
${d.online && p ? `<div class="ctl">${this._controls(p, st)}</div>` : ""}
</article>`;
  }

  _badge(d) {
    const t = this.t, loc = localityOf(d);
    return `<span class="badge ${loc}" title="${esc(this._why(d))}">${t["loc_" + loc]}</span>`;
  }

  _why(d) {
    const t = this.t, b = d.badge || {}, path = d.path ? this._pathLabel(d.path) : "";
    const code = b.code || (!d.path ? "no_path" : d.pinned ? "pinned" : "best");
    let why = b.why || (t["why_" + code] || "").replace("{p}", path).replace("{ms}", fmtMs(d.p50_ms));
    if (b.why && path) why = `${path}: ${why}`;
    const order = (b.order && b.order.length ? b.order : d.path ? [d.path, ...(d.fallbacks || [])] : []).map((n) => this._pathLabel(n));
    return order.length > 1 ? `${why}\n${t.why_order}: ${order.join(" → ")}` : why;
  }

  _pathRow(d) {
    const t = this.t, open = this._s.expanded.has(d.did);
    return `<div class="row prow"><button class="ib" data-a="expand" data-did="${esc(d.did)}" aria-expanded="${open}" aria-label="${esc(open ? t.less : t.more)}" title="${open ? t.less : t.more}">${icon(open ? "chevron-up" : "chevron-down", 18)}</button>
${icon(deviceIcon(d), 20, "muted")}<div class="name"><b>${esc(d.name || d.did)}</b><small>${esc(d.room || t.no_room)} · ${specLink(d)}</small></div>
${d.path ? `<span class="pill ${d.circuit === "open" ? "err" : d.pinned ? "pri" : ""}">${icon(KIND_ICONS[d.kind] || "lan-connect", 14)}${esc(this._pathLabel(d.path))} · <span class="num">${fmtMs(d.p50_ms)} ${t.ms}</span>${d.pinned ? ` · ${t.path_pinned}` : ""}</span>` : `<span class="pill err">${t.no_path}</span>`}
${this._badge(d)}</div>${open ? `<div class="pdet">${this._devDetail(d)}</div>` : ""}`;
  }

  _stateText(e, st) {
    if (!e) return "";
    const t = this.t, a = st.attributes || {};
    if (st.state === "unknown" || st.state === "unavailable") return `<span class="muted">–</span>`;
    if (e.platform === "sensor") return `${esc(st.state)}${a.unit_of_measurement || e.unit ? ` <small class="muted">${esc(a.unit_of_measurement || e.unit)}</small>` : ""}`;
    if (e.platform === "binary_sensor") return st.state === "on" ? `<span class="warn">${icon("alert-outline", 18)}</span>` : `<span class="muted">${icon("check", 18)}</span>`;
    if (e.platform === "climate" && a.current_temperature != null) return `${esc(a.current_temperature)}°`;
    if (e.platform === "cover" && a.current_position != null) return `${esc(a.current_position)}%`;
    if (e.platform === "vacuum" && a.battery_level != null) return `${icon("battery-60", 16)} ${esc(a.battery_level)}%`;
    if (e.platform === "lock") return st.state === "locked" ? icon("lock", 20) : `<span class="warn">${icon("lock-open-variant", 20)}</span>`;
    return "";
  }

  _controls(e, st) {
    const t = this.t, eid = esc(e.entity_id || ""), dis = e.entity_id ? "" : "disabled";
    const svc = (domain, s, label, ic, extra = "") => `<button class="btn sm" ${dis} data-a="svc" data-domain="${domain}" data-svc="${s}" data-eid="${eid}" ${extra}>${ic ? icon(ic, 16) : ""}${label}</button>`;
    const toggle = (domain) => {
      const on = st.state !== "off" && st.state !== "unavailable" && st.state !== "unknown";
      return `<button class="tog ${on ? "on" : ""}" ${dis} aria-pressed="${on}" title="${on ? t.turn_off : t.turn_on}" data-a="svc" data-domain="${domain}" data-svc="${on ? "turn_off" : "turn_on"}" data-eid="${eid}"></button>`;
    };
    switch (e.platform) {
      case "light": {
        const b = st.attributes && st.attributes.brightness != null ? Math.round((st.attributes.brightness / 255) * 100) : null;
        return `${toggle("light")}${b != null && st.state === "on" ? `${icon("brightness-6", 18, "muted")}<input type="range" min="1" max="100" value="${b}" data-ch="bright" data-eid="${eid}" title="${t.brightness}"><span class="num muted">${b}%</span>` : ""}`;
      }
      case "switch": case "fan": case "humidifier": case "media_player": return toggle(e.platform);
      case "climate": return `${toggle("climate")}${st.attributes && st.attributes.temperature != null ? `<span class="pill">${icon("thermometer", 14)}${esc(st.attributes.temperature)}°</span>` : ""}${st.state && st.state !== "off" ? `<span class="pill pri">${esc(st.state)}</span>` : ""}`;
      case "cover": return svc("cover", "open_cover", t.open, "arrow-up") + svc("cover", "stop_cover", t.stop, "stop") + svc("cover", "close_cover", t.close_cover, "arrow-down");
      case "vacuum": return svc("vacuum", "start", t.start, "play") + svc("vacuum", "pause", t.pause, "pause") + svc("vacuum", "return_to_base", t.dock, "home-import-outline");
      case "lock": return st.state === "locked" ? svc("lock", "unlock", t.unlock, "lock-open-variant", 'data-confirm="confirm_unlock"') : svc("lock", "lock", t.lock, "lock");
      case "button": return svc("button", "press", t.press, "gesture-tap-button");
      default: return "";
    }
  }

  _dispControls(d) {
    const t = this.t, ents = (d.entities || []).filter((e) => e.display);
    if (!ents.length) return "";
    const attrs = (e, opt) => `data-ch="dispset" data-did="${esc(d.did)}" data-key="${esc(e.key)}" data-opt="${opt}"`;
    return `<div class="kv">${ents.map((e) => {
      const v = e.display;
      const ctl = e.platform === "binary_sensor"
        ? `<select ${attrs(e, "binary")}>${["bool", "text", "both"].map((m) => `<option value="${m}" ${v.binary === m ? "selected" : ""}>${t["disp_" + m]}</option>`).join("")}</select>`
        : `<label>${t.disp_dead_zone} <input type="number" min="0" max="5" value="${esc(v.dead_zone)}" ${attrs(e, "dead_zone")} style="width:56px">%</label>
<label><input type="checkbox" ${v.reverse ? "checked" : ""} ${attrs(e, "reverse")}> ${t.disp_reverse}</label>`;
      return `<span>${esc(e.name)}</span><span>${ctl}</span>`;
    }).join("")}</div>`;
  }

  _devDetail(d) {
    const t = this.t, paths = d.paths || [];
    const opts = [`<option value="">${t.path_auto}</option>`].concat(paths.map((p) => `<option value="${esc(p.name)}" ${d.pinned === p.name ? "selected" : ""} ${p.available === false ? "disabled" : ""}>${esc(this._pathLabel(p.name))} · ${fmtMs(p.p50_ms)} ${t.ms}</option>`));
    return `<div class="x"><div class="kv"><span>DID</span><span><code>${esc(d.did)}</code></span><span>${t.model}</span><span>${specLink(d)}</span>
${d.urn ? `<span>URN</span><span><code>${esc(d.urn)}</code></span>` : ""}${d.fw_version ? `<span>FW</span><span><code>${esc(d.fw_version)}</code></span>` : ""}
<span>${t.protocol}</span><span>${esc(d.protocol || "–")}</span>${d.ip ? `<span>IP</span><span><code>${esc(d.ip)}</code></span>` : ""}
<span>${t.latency}</span><span class="num">p50 ${fmtMs(d.p50_ms)} · p95 ${fmtMs(d.p95_ms)} ${t.ms}${d.circuit === "open" ? ` · <span class="err">${t.circuit_open}</span>` : ""}</span>
${(d.fallbacks || []).length ? `<span>${t.fallbacks}</span><span>${d.fallbacks.map((f) => esc(this._pathLabel(f))).join(" → ")}</span>` : ""}</div>
${paths.length ? `<div>${paths.map((p) => `<div class="row" style="padding:6px 0">${icon(KIND_ICONS[p.kind] || "lan-connect", 16, "muted")}<div class="name">${esc(this._pathLabel(p.name))}</div><span class="muted">${sparkline(p.history, 70, 20)}</span><span class="num">${fmtMs(p.p50_ms)} ${t.ms}</span>${p.name === d.path ? `<span class="pill ok">${icon("radiobox-marked", 12)}</span>` : ""}</div>`).join("")}</div>` : ""}
<label class="muted" style="display:grid;gap:4px">${t.switch_path}<select data-ch="pathset" data-did="${esc(d.did)}">${opts.join("")}</select></label>
${this._dispControls(d)}
<div><button class="btn sm" data-a="spec_refresh" data-did="${esc(d.did)}" ${this._busy.has("spec:" + d.did) ? "disabled" : ""}>${icon("refresh", 16, this._busy.has("spec:" + d.did) ? "spin" : "")}${t.spec_refresh}</button></div>
${this._entityGroups(d)}
</div>`;
  }

  _entityGroups(d) {
    const rest = (d.entities || []).filter((e) => !e.primary);
    if (!rest.length) return "";
    const buckets = { control: [], sensor: [], config: [], diagnostic: [] };
    for (const e of rest) {
      const ec = e.entity_category;
      const g = (ec === "config" || ec === "diagnostic") ? ec : (e.platform === "sensor" || e.platform === "binary_sensor" ? "sensor" : "control");
      buckets[g].push(e);
    }
    return Object.entries(buckets).filter(([, es]) => es.length).map(([g, es]) =>
      `<details class="egrp" ${g === "control" || g === "sensor" ? "open" : ""}><summary>${esc(g)} <span class="pill">${es.length}</span></summary><div class="kv" style="margin-top:6px">${es.map((e) => {
        const s2 = this._entState(e);
        return `<span>${esc(e.name)}</span><span>${esc(s2.state)}${s2.attributes && s2.attributes.unit_of_measurement ? " " + esc(s2.attributes.unit_of_measurement) : e.unit ? " " + esc(e.unit) : ""}</span>`;
      }).join("")}</div></details>`
    ).join("");
  }

  _chLabel(ch) {
    const t = this.t;
    return ch === "ssh_tunnel" ? (t.ch_ssh_tunnel || "SSH 隧道") : ch === "lan_direct" ? (t.ch_lan_direct || "局域网直连") : (t.ch_mtls || "mTLS");
  }

  _p_hubs() {
    const t = this.t, s = this._s, h = (s.status && s.status.hubs) || {}, xh = h.xiaomihub || {}, so = s.settings || {};
    const hubRow = (ic, name, sub, st, right = "") => `<div class="row">${icon(ic, 22, "muted")}<div class="name"><b>${esc(name)}</b><small>${sub}</small></div>${right}<span class="pill ${this._stateCls(st)}"><span class="dot" aria-hidden="true"></span>${this._stateLabel(st)}</span></div>`;
    const togKey = (key) => key in so ? `<button class="tog ${so[key] ? "on" : ""}" aria-pressed="${!!so[key]}" data-a="set_toggle" data-key="${key}" title="${t.enabled}"></button>` : "";
    return `<div class="banner">${icon("information-outline")}<div>${t.hubs_hint}</div></div>
<div class="grid g2">
<div class="card"><h2>${icon("home-import-outline")}${t.hubs_xiaomihub}</h2>
${hubRow("home-import-outline", xh.name || "xiaomihub", xh.found ? `${t.hub_host}: <code>${esc(xh.host)}</code>${xh.channel ? ` · <span class="pill pri">${esc(xh.channel)}</span>` : ""}${xh.rtt_ms != null ? ` · <span class="num ${this._latCls(xh.rtt_ms)}">${fmtMs(xh.rtt_ms)} ${t.ms}</span>` : ""}${xh.devices != null ? ` · ${xh.devices} ${t.devices}` : ""}` : t.hub_not_found, xh.state || (xh.found ? "idle" : "searching"), togKey("xiaomihub_enabled"))}
</div>
<div class="card"><h2>${icon("hub")}${t.hubs_central}</h2>
${(h.central || []).length ? h.central.map((c) => hubRow("hub", c.name || c.did || c.host, `${t.hub_host}: <code>${esc(c.host)}</code>${c.channel ? ` · <span class="pill pri">${esc(this._chLabel(c.channel))}</span>` : ""}${c.rtt_ms != null ? ` · <span class="num ${this._latCls(c.rtt_ms)}">${fmtMs(c.rtt_ms)} ${t.ms}</span>` : ""}${c.devices != null ? ` · ${c.devices} ${t.devices}` : ""}${c.cert_expires ? ` · ${t.cert_expires || "cert"} ${esc(new Date(c.cert_expires * 1000).toLocaleDateString())}` : ""}`, c.state)).join("") + `<div style="margin-top:6px">${togKey("central_enabled")}</div>` : `<div class="empty" style="padding:20px">${t.hub_not_found}</div>`}
${(h.central_hosts || []).length ? `<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">${h.central_hosts.map((x) => `<span class="pill"><code>${esc(x.host)}:${esc(x.port)}</code> <button class="ib" data-a="chost_clear" data-host="${esc(x.host)}" title="${t.close}">${icon("close", 14)}</button></span>`).join("")}</div>` : ""}
<details class="sub-card" style="margin-top:10px"><summary><span>${esc(t.central_add_ip || "Manual non-SSH hub IP")}</span><span class="sp"></span>${icon("chevron-down", 16, "chev")}</summary><div class="sub-card-body"><div style="display:flex;gap:8px;flex-wrap:wrap"><input style="flex:2;min-width:140px" data-bind="chost.host" value="${esc((s.chost && s.chost.host) || "")}" placeholder="10.0.0.1" inputmode="decimal"><input style="flex:1;min-width:80px" data-bind="chost.port" value="${esc((s.chost && s.chost.port) || 18883)}" placeholder="18883" inputmode="numeric"><button class="btn pri sm" data-a="chost_save" ${this._busy.has("chost") ? "disabled" : ""}>${t.save}</button></div></div></details>
</div></div>
${this._centralSshCard(h)}
<div class="card mt"><h2>${icon("router-wireless")}${t.hubs_gateways}<span class="sp"></span><button class="btn pri sm" data-a="nav" data-p="root">${icon("plus", 16)}${t.add_gateway}</button></h2>
${(h.gateways || []).length ? h.gateways.map((g) => hubRow("router-wireless", g.name || g.model || g.host, `<code>${esc(g.host)}</code> · ${esc(g.model || "")} · ${g.rooted ? `<span class="ok">${t.rooted}</span>` : t.not_rooted}${g.devices != null ? ` · ${g.devices} ${t.devices}` : ""}`, g.state, g.rooted ? `<span class="acts" style="gap:4px"><button class="btn sm" data-a="gw_ctl" data-host="${esc(g.host)}" data-act="pair">${t.gw_pair}</button><button class="btn sm" data-a="gw_ctl" data-host="${esc(g.host)}" data-act="force_pair">${t.gw_force_pair}</button><button class="btn sm" data-a="gw_ctl" data-host="${esc(g.host)}" data-act="parent_scan">${t.gw_parent_scan}</button></span>` : "")).join("") : `<div class="empty" style="padding:20px">${icon("router-wireless", 36)}<p>${t.hub_not_found}</p></div>`}
${s.gwCtl ? `<div class="banner" style="margin-top:12px;align-items:flex-start">${icon("information-outline")}<div style="flex:1"><b>${esc(s.gwCtl.host)} · ${esc(s.gwCtl.action)}</b>${s.gwCtl.plan?.warning ? `<p class="muted" style="margin:4px 0">${esc(s.gwCtl.plan.warning)}</p>` : ""}<ul style="margin:6px 0;padding-left:18px">${(s.gwCtl.plan?.steps || []).map((st) => `<li>${esc(st.summary)}</li>`).join("")}</ul><div class="acts" style="margin-top:8px"><button class="btn pri sm" data-a="gw_ctl_run">${t.gw_confirm_run}</button><button class="btn sm" data-a="gw_ctl_close">${t.cancel}</button></div></div></div>` : ""}
</div>
${(h.aqara || []).length ? `<div class="card mt"><h2>${icon("router-wireless")}Aqara</h2>${h.aqara.map((a) => hubRow("router-wireless", a.name || a.model || a.host, `<code>${esc(a.host)}</code> · ${esc(a.model || "")} · ${esc(a.source)}${a.paths.length ? ` · ${esc(a.paths.join(", "))}` : ` · ${esc(a.needs === "root" ? t.not_rooted : "cloud")}`}`, a.running ? "connected" : "idle")).join("")}</div>` : ""}`;
  }

  _centralSshCard(h) {
    const t = this.t, s = this._s, c = this._ensureCssh(), busy = this._busy.has("cssh"), pr = s.csshProbe;
    const saved = (h && h.central_ssh) || {};
    const spin = busy ? icon("refresh", 16, "spin") : "";
    const hostOk = !!String(c.host || "").trim();
    const advOpen = s.csshAdv != null ? s.csshAdv : (c.mode !== "lan_direct" || !saved.enabled);
    const activePort = saved.mode === "lan_direct" ? (saved.lan_port || 18889) : (saved.port || 22);
    return `<article class="card mt">
<h2>${icon("flash")}${esc(t.ssh_title || "硬件中枢快速直连")}<span class="sp"></span>
${saved.enabled ? `<span class="pill ok"><span class="dot" aria-hidden="true"></span>${esc(this._chLabel(saved.mode))}</span>` : `<span class="pill"><span class="dot" aria-hidden="true"></span>${esc(t.state_disabled || "已停用")}</span>`}
${saved.host ? `<span class="pill"><code>${esc(saved.host)}:${esc(activePort)}</code></span>` : ""}</h2>
<p class="muted" style="margin:0 0 14px;font-size:13px">${esc(t.ssh_hint || "路由器具备 SSH 权限时，直连中枢内部回环通道以绕过外部 mTLS，压缩延迟（不写路由器闪存）。")}</p>
<fieldset class="mode-fs"><legend>${esc(t.ssh_mode || "连接模式")}</legend>
<div class="mode-grid">
<label class="mode-card"><input type="radio" name="cssh-mode" data-bind="cssh.mode" value="lan_direct" ${c.mode === "lan_direct" ? "checked" : ""}><div class="mc-body"><b>${esc(t.ch_lan_direct || "局域网直连")}<span class="pill pri">${esc(t.ssh_rec || "推荐")}</span></b><small>${esc(t.ssh_mode_direct || "秒连 <5ms · 内存转发")}</small></div></label>
<label class="mode-card"><input type="radio" name="cssh-mode" data-bind="cssh.mode" value="ssh_tunnel" ${c.mode !== "lan_direct" ? "checked" : ""}><div class="mc-body"><b>${esc(t.ch_ssh_tunnel || "SSH 隧道")}</b><small>${esc(t.ssh_mode_tunnel || "SSH 加密隧道 · 零路由器配置")}</small></div></label>
</div></fieldset>
<fieldset class="fg-fs"><legend>${esc(t.ssh_target || "连接目标")}</legend>
<div class="form-grid">
<label class="field span2"><span>${esc(t.hub_host || "地址")}</span><input data-bind="cssh.host" data-enter="cssh_probe" value="${esc(c.host)}" placeholder="10.0.0.1" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" inputmode="decimal"></label>
<label class="field"><span>${esc(t.ssh_lan_port || "直连端口")}</span><input type="text" inputmode="numeric" pattern="[0-9]*" data-bind="cssh.lan_port" value="${esc(c.lan_port ?? 18889)}" placeholder="18889"></label>
<label class="field"><span>${esc(t.ssh_port || "SSH 端口")}</span><input type="text" inputmode="numeric" pattern="[0-9]*" data-bind="cssh.port" value="${esc(c.port ?? 22)}" placeholder="22"></label>
</div></fieldset>
<details class="sub-card" data-bind="cssh.adv" ${advOpen ? "open" : ""}>
<summary>${icon("shield-key-outline", 16)}<span>${esc(t.ssh_adv || "SSH 凭据与高级选项")}</span>${c.has_password ? `<span class="pill ok">${esc(t.ssh_pwd_saved || "已保存密码")}</span>` : ""}<span class="sp"></span>${icon("chevron-down", 18, "chev")}</summary>
<div class="sub-card-body">
<div class="form-grid">
<label class="field"><span>${esc(t.ssh_user || "用户名")}</span><input data-bind="cssh.user" value="${esc(c.user)}" autocomplete="username" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
<label class="field"><span>${esc(t.ssh_pass || "密码（留空则保留已存）")}</span><div class="pwd-wrap"><input type="${s.csshShowPwd ? "text" : "password"}" data-bind="cssh.password" value="${esc(c.password)}" placeholder="${c.has_password ? "***" : ""}" autocomplete="new-password"><button type="button" class="btn sm pwd-btn" data-a="cssh_pwd_vis" aria-pressed="${!!s.csshShowPwd}">${esc(s.csshShowPwd ? (t.hide || "隐藏") : (t.show || "显示"))}</button></div></label>
<label class="field span2"><span>${esc(t.ssh_key || "私钥路径（可选）")}</span><input data-bind="cssh.key_path" value="${esc(c.key_path)}" placeholder="~/.ssh/id_ed25519" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false"></label>
</div>
<label class="tog-row"><input type="checkbox" switch role="switch" class="sw" data-bind="cssh.plaintext" ${c.plaintext !== false ? "checked" : ""}><span>${esc(t.ssh_plaintext || "优先回环明文（更低延迟，免证书）")}</span></label>
</div></details>
${pr ? `<div class="banner ${pr.reachable ? "ok" : "err"}" style="margin:0 0 12px">${icon(pr.reachable ? "check" : "alert-circle-outline")}<div>${pr.reachable ? `<b>${esc(t.ssh_probe_ok || "已连通")}</b>${pr.model ? ` · <code>${esc(pr.model)}</code>` : ""}${pr.local_mips_port ? ` · MIPS <code>:${esc(pr.local_mips_port)}</code>` : ""}${pr.has_socat ? " · socat ✓" : ""} · ${esc(this._chLabel(pr.recommended_mode))}` : esc(pr.error || t.error || "Error")}</div></div>` : ""}
<div class="card-foot">
<button type="button" class="btn sm" data-a="cssh_probe" ${busy || !hostOk ? "disabled" : ""}>${spin || icon("magnify", 16)}${esc(t.ssh_probe || "只读探测")}</button>
<button type="button" class="btn pri sm" data-a="cssh_save" ${busy || !hostOk ? "disabled" : ""}>${spin || icon("flash", 16)}${esc(t.ssh_enable || "保存并启用")}</button>
${saved.enabled || saved.host ? `<button type="button" class="btn sm danger-ghost" data-a="cssh_clear" ${busy ? "disabled" : ""}>${esc(t.ssh_clear || "清除")}</button>` : ""}
</div></article>`;
  }

  _p_root() {
    if (!this._s.wiz) this._s.wiz = this._newWiz();
    return this._wizard();
  }

  _wizard() {
    const t = this.t, w = this._s.wiz, busy = this._busy.has("wiz");
    const stepCls = (n) => (w.step === n ? "on" : w.step > n ? "done" : "");
    const spin = busy ? icon("refresh", 16, "spin") : "";
    let body = "";
    if (w.step === 1) {
      const det = w.det;
      body = `<div class="form"><label>${t.wiz_host}<input data-bind="wiz.host" data-enter="wiz_detect" value="${esc(w.host)}" placeholder="10.0.0.20" inputmode="decimal" autocomplete="off"></label>
<label>${t.wiz_model_hint}<input data-bind="wiz.model" data-enter="wiz_detect" value="${esc(w.model)}" autocomplete="off"></label>
<div><button class="btn" data-a="wiz_detect" ${busy || !w.host.trim() ? "disabled" : ""}>${spin || icon("magnify", 16)}${t.wiz_detect}</button></div></div>
${det ? `<div class="card" style="margin-top:16px"><div class="kv"><span>${t.wiz_host}</span><span><code>${esc(det.host)}</code></span><span>${t.wiz_model}</span><span><code>${esc(det.model || "–")}</code></span><span>${t.wiz_profile}</span><span>${esc(det.profile)}</span><span>${t.wiz_method}</span><span>${esc(det.method)}</span></div>
${det.recognised ? "" : `<div class="banner warn" style="margin:12px 0 0">${icon("alert-outline")}<div>${t.wiz_unrecognised}</div></div>`}
${det.mqtt_open ? `<div class="banner ok" style="margin:12px 0 0">${icon("check")}<div>${t.wiz_mqtt_open}</div></div>` : ""}
<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">${det.mqtt_open ? `<button class="btn pri" data-a="wiz_attach" ${busy ? "disabled" : ""}>${spin || icon("check", 16)}${t.wiz_attach}</button>` : ""}<button class="btn ${det.mqtt_open ? "" : "pri"}" data-a="wiz_plan" ${busy ? "disabled" : ""}>${spin}${t.wiz_make_plan}${icon("chevron-right", 16)}</button></div></div>` : ""}`;
    } else if (w.step === 2) {
      const p = w.plan || {};
      body = `<div class="banner">${icon("information-outline")}<div>${t.wiz_plan_note}</div></div>
${(p.warnings || []).map((x) => `<div class="banner warn">${icon("alert-outline")}<div>${esc(x)}</div></div>`).join("")}
<div class="card"><div class="kv" style="margin-bottom:12px"><span>${t.wiz_profile}</span><span>${esc(p.model_class)}</span><span>${t.wiz_method}</span><span>${esc(p.method)}</span></div>
<ol class="plan">${(p.steps || []).map((st) => `<li>${esc(st.description)} ${st.manual ? `<span class="pill warn">${t.wiz_manual}</span>` : ""}${st.command ? `<pre>${esc(st.command)}</pre>` : ""}</li>`).join("")}</ol></div>
<div style="display:flex;gap:8px;margin-top:16px"><button class="btn" data-a="wiz_back">${t.back}</button>
${p.auto_runnable ? `<button class="btn pri" data-a="wiz_to_confirm">${t.next}${icon("chevron-right", 16)}</button>` : `<span class="pill warn">${t.wiz_not_auto}</span>`}</div>`;
    } else {
      const p = w.plan || {}, r = w.result, ok = w.confirm === p.confirm_token;
      body = `<div class="banner err">${icon("alert-circle-outline")}<div><p style="margin:0 0 6px">${t.wiz_safety}</p>${t.wiz_confirm_hint} <code><b>${esc(p.confirm_token)}</b></code></div></div>
<div class="form"><input data-bind="wiz.confirm" value="${esc(w.confirm)}" autocomplete="off" spellcheck="false" placeholder="${esc(p.confirm_token)}">
<div style="display:flex;gap:8px"><button class="btn" data-a="wiz_back">${t.back}</button><button class="btn danger" data-a="wiz_exec" ${!ok || busy ? "disabled" : ""}>${spin || icon("console", 16)}${t.wiz_execute}</button></div></div>
${r ? `<div class="card" style="margin-top:16px"><h2>${r.executed && r.message === "ok" ? `<span class="ok">${icon("check")}</span>${t.wiz_done}` : `<span class="err">${icon("alert-circle-outline")}</span>${t.wiz_failed}`}</h2><p class="muted">${esc(r.message)}</p>
${(r.results || []).map((x) => `<div class="row" style="display:block"><b class="${x.ok ? "ok" : "err"}">${x.ok ? "✓" : "✗"} ${esc(x.description)}</b>${x.stdout || x.stderr ? `<pre>${esc(x.stdout)}${esc(x.stderr)}</pre>` : ""}</div>`).join("")}</div>` : ""}`;
    }
    return `<div class="card"><h2>${icon("router-wireless")}${t.wiz_title}<span class="sp"></span><button class="ib" data-a="wiz_close" title="${t.close}">${icon("close")}</button></h2>
<div class="steps"><span class="${stepCls(1)}">${t.wiz_step_detect}</span><span class="${stepCls(2)}">${t.wiz_step_plan}</span><span class="${stepCls(3)}">${t.wiz_step_confirm}</span></div>${body}</div>`;
  }

  _p_cloud() {
    const t = this.t, s = this._s, c = (s.status && s.status.cloud) || {}, f = s.cloud, busy = this._busy.has("cloud");
    const region = s.cloudRegion || c.region || "cn";
    let flow = "";
    if (f) {
      const left = Math.max(0, Math.round((f.expires_in || 0) - (Date.now() - f.t0) / 1000));
      if (f.state === "pending" && f.method !== "oauth") {
        flow = `<div class="qr">${f.qr_image_url ? `<img src="${esc(f.qr_image_url)}" alt="QR" referrerpolicy="no-referrer">` : `<div class="ph">${icon("qrcode", 80)}</div>`}
<div><p style="font-size:16px;margin:0 0 8px">${t.cloud_scan}</p><p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_waiting}${left ? ` <span class="num">${left}s</span>` : ""}</p>
${f.url ? `<p><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>` : ""}<button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
      } else if (f.state === "pending") {
        flow = `<p class="muted">${icon("refresh", 16, "spin")} ${t.cloud_oauth_hint}</p>${f.url ? `<p><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>` : ""}<div class="form"><input data-bind="oauthCode" value="${esc(s.oauthCode || "")}" placeholder="${esc(t.cloud_oauth_paste || "http://homeassistant.local:8123/?code=...&state=...")}" autocomplete="off" spellcheck="false"><div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn pri sm" data-a="cloud_oauth_submit" ${busy ? "disabled" : ""}>${esc(t.cloud_oauth_submit || t.save)}</button><button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
      } else if (f.state === "done") flow = `<div class="banner">${icon("check")}<div>${t.cloud_ok}</div></div>`;
      else flow = `<div class="banner err">${icon("alert-circle-outline")}<div>${f.state === "expired" ? t.cloud_expired : esc(f.error || t.error)}</div></div><button class="btn pri" data-a="cloud_start">${icon("qrcode", 16)}${t.cloud_login}</button>`;
    }
    return `<div class="grid g2"><div class="card"><h2>${icon("account-circle-outline")}${t.cloud_status}<span class="sp"></span>${c.logged_in ? `<span class="pill ok">${t.logged_in}</span>` : `<span class="pill warn">${t.not_logged_in}</span>`}</h2>
<div class="kv">${c.logged_in ? `<span>${t.cloud_user}</span><span>${esc(c.user || "–")}</span>` : ""}<span>${t.cloud_region}</span><span>${esc(c.region || region)}</span>
${c.logged_in ? `<span>${t.cloud_devices}</span><span class="num">${c.devices ?? "–"}</span><span>${t.cloud_last_sync}</span><span>${this._ago(c.last_sync)}</span>` : ""}</div>
<p class="muted" style="font-size:13px">${t.cloud_fills}</p></div>
<div class="card"><h2>${icon("qrcode")}${c.logged_in ? t.cloud_relogin : t.cloud_login}</h2>
${f ? flow : `<div class="form"><label>${t.cloud_region}<select data-bind="region">${REGIONS.map((r) => `<option ${r === region ? "selected" : ""}>${r}</option>`).join("")}</select></label>
<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn pri" data-a="cloud_start" data-method="qr" ${busy ? "disabled" : ""}>${busy ? icon("refresh", 16, "spin") : icon("qrcode", 16)}${t.cloud_login}</button>
${(c.methods || []).includes("oauth") ? `<button class="btn" data-a="cloud_start" data-method="oauth" ${busy ? "disabled" : ""}>${t.cloud_oauth}</button>` : ""}</div></div>`}
</div></div>`;
  }

  _ago(ts) {
    const t = this.t;
    if (!ts) return t.never;
    const sec = Math.max(0, Date.now() / 1000 - ts);
    if (sec < 60) return `${Math.round(sec)} ${t.ago_s}`;
    if (sec < 3600) return `${Math.round(sec / 60)} ${t.ago_m}`;
    return `${Math.round(sec / 3600)} ${t.ago_h}`;
  }

  _p_ecosystems() {
    const s = this._s, m = this._mods && this._mods.ecosystems;
    if (!m || !s.eco) return `<div class="empty">${icon("refresh", 40, "spin")}<p>${this.t.loading}</p></div>`;
    return m.renderEcosystems({
      data: s.eco, busy: this._busy, esc, icon, espDraft: s.espDraft,
      draft: s.lazyDraft && s.lazyDraft.ecosystems, haierProbe: s.haierProbe,
      lang: pickLang(s.langPref, this._hass && (this._hass.locale?.language || this._hass.language)),
    });
  }

  _p_energy() {
    const s = this._s, m = this._mods && this._mods.energy;
    if (!m || !s.energy) return `<div class="empty">${icon("refresh", 40, "spin")}<p>${this.t.loading}</p></div>`;
    return m.render({
      data: s.energy, busy: this._busy, esc, icon,
      draft: s.lazyDraft && s.lazyDraft.energy,
      lang: pickLang(s.langPref, this._hass && (this._hass.locale?.language || this._hass.language)),
    });
  }

  _p_customizes() {
    const s = this._s, m = this._mods && this._mods.customizes;
    if (!m || !s.customizes) return `<div class="empty">${icon("refresh", 40, "spin")}<p>${this.t.loading}</p></div>`;
    return m.render({
      data: s.customizes, busy: this._busy, esc, icon,
      draft: s.lazyDraft && s.lazyDraft.customizes,
      lang: pickLang(s.langPref, this._hass && (this._hass.locale?.language || this._hass.language)),
    });
  }

  _p_keys() {
    const t = this.t, s = this._s;
    const ble = (s.devices || []).filter((d) => d.protocol === "ble" || d.protocol === "mesh" || d.bindkey);
    return `<div class="banner">${icon("shield-key-outline")}<div>${t.keys_hint}</div></div>
<div class="card"><h2>${icon("bluetooth")}${t.keys_title}<span class="sp"></span><span class="muted num">${ble.filter((d) => d.bindkey === "set").length} / ${ble.length}</span></h2>
${ble.length ? ble.map((d) => {
      const has = d.bindkey === "set", v = s.keyDraft[d.mac] || "";
      return `<div class="row">${icon(deviceIcon(d), 22, "muted")}<div class="name"><b>${esc(d.name || d.did)}</b><small>${esc(d.model)} · ${t.mac} <code>${esc(d.mac || "–")}</code> · ${esc(d.protocol)}</small></div>
${has ? `<span class="pill ok">${icon("key-variant", 14)}${t.key_set} · ${d.bindkey_source === "manual" ? t.key_source_manual : t.key_source_cloud}</span>`
        : d.mac ? `<input data-bind="key.${esc(d.mac)}" value="${esc(v)}" placeholder="${t.key_input}" maxlength="32" spellcheck="false" autocomplete="off" style="width:280px;max-width:40vw;font-family:var(--code-font-family,monospace)"><button class="btn sm" data-a="key_save" data-mac="${esc(d.mac)}" ${/^[0-9a-fA-F]{32}$/.test(v) ? "" : "disabled"}>${t.save}</button>` : `<span class="pill err">${t.key_missing}</span>`}</div>`;
    }).join("") : `<div class="empty">${icon("bluetooth", 40)}<p>${t.no_ble}</p></div>`}</div>`;
  }

  _filteredLogs() {
    const s = this._s, min = LEVELS.indexOf(s.logLevel), q = s.logQ.trim().toLowerCase();
    return s.logs.filter((l) => LEVELS.indexOf(l.level) >= min && (!q || `${l.logger} ${l.msg}`.toLowerCase().includes(q)));
  }
  _p_logs() {
    const t = this.t, s = this._s, ls = this._filteredLogs().slice(-1000);
    const fmtT = (ts) => { if (!ts) return ""; const d = new Date(ts * 1000); return isNaN(d) ? esc(ts) : d.toTimeString().slice(0, 8); };
    return `<div class="toolbar"><select data-bind="logLevel" title="${t.logs_level}">${LEVELS.map((l) => `<option ${s.logLevel === l ? "selected" : ""}>${l}</option>`).join("")}</select>
<div class="search">${icon("magnify")}<input type="search" data-bind="logQ" placeholder="${t.logs_filter}" value="${esc(s.logQ)}"></div>
<button class="btn sm ${s.follow ? "pri" : ""}" data-a="log_follow">${icon("chevron-right", 16)}${t.logs_follow}</button>
<button class="btn sm" data-a="log_copy">${t.logs_copy}</button><button class="btn sm" data-a="log_reload">${icon("refresh", 16)}</button></div>
<div class="card" style="padding:0"><div class="logs">${ls.length ? ls.map((l) => `<div><span class="muted">${fmtT(l.ts)}</span><span class="lv ${esc(l.level)}">${esc(l.level)}</span><span><span class="muted">${esc(l.logger || "")}</span> ${esc(l.msg)}</span></div>`).join("") : `<p class="empty">${t.logs_empty}</p>`}</div></div>`;
  }

  _p_settings() {
    const t = this.t, s = this._s, so = s.settings, lang = pickLang(s.langPref, this._hass.locale?.language || this._hass.language);
    if (!so) return `<div class="empty">${icon("refresh", 40, "spin")}<p>${t.loading}</p></div>`;
    const sections = {};
    for (const f of s.schema) (sections[f.section || "general"] = sections[f.section || "general"] || []).push(f);
    const dirty = Object.keys(s.draft).length;
    const field = (f) => {
      const v = f.key in s.draft ? s.draft[f.key] : so[f.key] ?? f.default;
      const label = (f.label && (f.label[lang] || f.label.en || f.label.zh)) || f.key;
      const help = f.help && (f.help[lang] || f.help.en || f.help.zh);
      let input;
      if (f.type === "bool") input = `<input type="checkbox" data-bind="set.${f.key}" ${v ? "checked" : ""} style="width:20px;height:20px;min-height:0;accent-color:var(--uh-pri)">`;
      else if (f.type === "select") input = `<select data-bind="set.${f.key}">${(f.options || []).map((o) => { const ov = typeof o === "object" ? o.value : o, ol = typeof o === "object" ? (o.label && (o.label[lang] || o.label.en)) || o.value : o; return `<option value="${esc(ov)}" ${String(ov) === String(v) ? "selected" : ""}>${esc(ol)}</option>`; }).join("")}</select>`;
      else input = `<input type="${f.type === "int" || f.type === "float" ? "number" : f.secret ? "password" : "text"}" data-bind="set.${f.key}" value="${esc(v ?? "")}" ${f.min != null ? `min="${f.min}"` : ""} ${f.max != null ? `max="${f.max}"` : ""} ${f.type === "float" ? 'step="any"' : ""} ${f.placeholder ? `placeholder="${esc(f.placeholder)}"` : ""} autocomplete="off">`;
      const isDef = JSON.stringify(v) === JSON.stringify(f.default);
      return `<div class="set"><div><b>${esc(label)}${f.key in s.draft ? ' <span class="dirty">●</span>' : ""}</b>${help ? `<small>${esc(help)}</small>` : ""}</div><div>${input}</div>
<button class="ib" data-a="set_default" data-key="${f.key}" title="${t.reset_default}: ${esc(JSON.stringify(f.default))}" ${isDef ? 'style="visibility:hidden"' : ""}>${icon("refresh", 18)}</button></div>`;
    };
    const secTitle = (k) => { const f = s.schema.find((x) => (x.section || "general") === k && x.section_label); return (f && (f.section_label[lang] || f.section_label.en)) || k; };
    return `<div class="banner">${icon("information-outline")}<div>${t.settings_hint}</div></div>
<div class="grid" style="grid-template-columns:1fr">
${Object.entries(sections).map(([k, fs]) => `<div class="card"><h2>${esc(secTitle(k))}</h2>${fs.map(field).join("")}</div>`).join("")}
<div class="card"><h2>${icon("translate")}${t.settings_panel}</h2><div class="set"><div><b>${t.language}</b></div><div><select data-bind="lang"><option value="auto" ${s.langPref === "auto" ? "selected" : ""}>${t.lang_auto}</option>${LANGS.map(([code, name]) => `<option value="${code}" ${s.langPref === code ? "selected" : ""}>${name}</option>`).join("")}</select></div><span></span></div></div>
</div>
${dirty ? `<div class="card" style="position:sticky;bottom:12px;margin-top:16px;display:flex;align-items:center;gap:12px"><span class="dirty">● ${t.changed} (${dirty})</span><span style="flex:1"></span><button class="btn" data-a="set_discard">${t.cancel}</button><button class="btn pri" data-a="set_save">${t.save}</button></div>` : ""}`;
  }
}

if (!customElements.get("unihome-panel")) customElements.define("unihome-panel", UniHomePanel);
export { UniHomePanel };
