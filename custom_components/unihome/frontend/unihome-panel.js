import { MDI } from "./mdi-icons.js";
import { LANGS, STR, langLoaded, loadLang, pickLang, strings } from "./i18n.js";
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
ECOSYSTEM_ACTION: "unihome/ecosystem_action",
ESPHOME_ACTION: "unihome/esphome_action",
SGCC_STATUS: "unihome/sgcc_status",
SGCC_SAVE: "unihome/sgcc_save",
SGCC_SYNC: "unihome/sgcc_sync",
HAIER_PROBE: "unihome/haier_probe",
HAIER_SAVE: "unihome/haier_save",
CUSTOMIZES_GET: "unihome/customizes_get",
CUSTOMIZES_SEARCH: "unihome/customizes_search",
CUSTOMIZES_SET: "unihome/customizes_set",
MIGRATION_SCAN: "unihome/migration_scan",
MIGRATION_BACKUPS: "unihome/migration_backups",
MIGRATION_BACKUP: "unihome/migration_backup",
MIGRATION_APPLY: "unihome/migration_apply",
MIGRATION_RESTORE: "unihome/migration_restore",
MIGRATION_EXPORT: "unihome/migration_export",
MIGRATION_DELETE: "unihome/migration_delete",
MIGRATION_IMPORT: "unihome/migration_import",
AI_STATUS: "unihome/ai_status",
AI_SETTINGS_GET: "unihome/ai_settings_get",
AI_SETTINGS_SET: "unihome/ai_settings_set",
AI_DETECT: "unihome/ai_detect",
AI_MODELS: "unihome/ai_models",
AI_ALLOW: "unihome/ai_allow",
AI_PLAN: "unihome/ai_plan",
AI_RUN: "unihome/ai_run",
AI_DISCARD: "unihome/ai_discard",
AI_AUDIT: "unihome/ai_audit",
AI_UNDO: "unihome/ai_undo",
AI_STOP: "unihome/ai_stop",
AI_RULES: "unihome/ai_rules",
AI_RULE_COMPILE: "unihome/ai_rule_compile",
AI_RULE_APPROVE: "unihome/ai_rule_approve",
AI_RULE_DISABLE: "unihome/ai_rule_disable",
AI_RULE_DELETE: "unihome/ai_rule_delete",
AI_VOICE_GET: "unihome/ai_voice_get",
AI_VOICE_SET: "unihome/ai_voice_set",
AI_VOICE_TEST: "unihome/ai_voice_test",
AI_PIPELINE_CREATE: "unihome/ai_pipeline_create",
XA_STATUS: "unihome/xiaoai_status",
XA_SPEAKERS: "unihome/xiaoai_speakers",
XA_SETTINGS_SET: "unihome/xiaoai_settings_set",
XA_SPEAKER_SET: "unihome/xiaoai_speaker_set",
};
const FILTER_CATS=["rooms","connection","models","devices"];
export const TYPE_ICONS={
light:"lightbulb",switch:"toggle-switch",plug:"power-socket-eu",
climate:"air-conditioner",fan:"fan",cover:"curtains",sensor:"thermometer",
binary_sensor:"motion-sensor",vacuum:"robot-vacuum",lock:"lock",
humidifier:"air-humidifier",media_player:"speaker",gateway:"router-wireless",
camera:"camera-outline",number:"tune",select:"tune",button:"gesture-tap-button",
event:"gesture-tap-button",other:"devices",
};
export const CLASS_ICONS={
temperature:"thermometer",humidity:"water-percent",illuminance:"brightness-6",
moisture:"water-percent",presence:"radar",motion:"motion-sensor",
occupancy:"motion-sensor",door:"door-open",window:"window-open-variant",
smoke:"smoke-detector",battery:"battery-60",curtain:"curtains",shade:"blinds",
outlet:"power-socket-eu",kettle:"kettle",washer:"washing-machine",
fridge:"fridge-outline",heater:"water-boiler",tv:"television",printer:"printer-3d-nozzle-outline",
};
export const KIND_ICONS={
xiaomihub:"home-import-outline",gateway_root:"router-wireless",central_mips:"hub",
miio_lan:"lan-connect",cloud_mqtt:"cloud-check-outline",cloud_http:"cloud-outline",
ble:"bluetooth",
};
const PLATFORM_TO_TYPE={
light:"light",switch:"switch",climate:"climate",fan:"fan",cover:"cover",
sensor:"sensor",binary_sensor:"binary_sensor",vacuum:"vacuum",lock:"lock",
humidifier:"humidifier",media_player:"media_player",button:"button",event:"event",
number:"other",select:"other",
};
export function deviceType(dev) {
if (dev.type&&TYPE_ICONS[dev.type]) return dev.type;
const m=(dev.model||"").toLowerCase();
if (/gateway|hub|\.gw|router|minet/.test(m)) return "gateway";
if (/occupy|presence|motion|magnet|flood|leak|sensor_smoke/.test(m)) return "binary_sensor";
if (/plug|outlet/.test(m)) return "plug";
if (/camera|\.cam/.test(m)) return "camera";
const p=primaryEntity(dev);
return (p&&PLATFORM_TO_TYPE[p.platform])||"other";
}
export function deviceIcon(dev,active=false) {
const p=primaryEntity(dev);
const t=deviceType(dev);
const m=(dev.model||"").toLowerCase();
const nm=String(dev.name||"");
if (/occupy|presence/.test(m)||/存在|人体/.test(nm)) return "radar";
if (/flood|leak/.test(m)||/浸水|漏水/.test(nm)) return "water-percent";
if (/waterpuri|pump/.test(m)||/净水|循环泵/.test(nm)) return "water-pump";
if (/cooker|health_pot/.test(m)||/电饭煲|养生壶/.test(nm)) return "pot-steam";
if (/fishbowl/.test(m)||/鱼缸/.test(nm)) return "fishbowl";
if (/cateye/.test(m)||/猫眼/.test(nm)) return "camera-outline";
if (/\.mop\.|洗地机/.test(m + nm)) return "robot-vacuum";
if (/remote/.test(m)) return "gesture-tap-button";
if (t==="light"||(t==="switch"&&/灯|走廊\d|筒灯/.test(nm))) {
if (/strip/.test(m)||/灯带|背景灯/.test(nm)) return "led-strip-variant";
if (/吊灯/.test(nm)) return "chandelier";
if (/wy0c|downlight|spot/.test(m)||/射灯|筒灯|廊灯|阳台灯|走廊\d/.test(nm)) return "ceiling-light";
if (/lamp|\.nl/.test(m)||/台灯|阅读灯|大路灯|夜灯/.test(nm)) return "floor-lamp";
return active?"lightbulb":"lightbulb-outline";
}
if (p?.device_class&&CLASS_ICONS[p.device_class]&&t!=="light") return CLASS_ICONS[p.device_class];
if (t==="lock") return active?"lock-open-variant":"lock";
if (t==="switch") return active?"toggle-switch":"toggle-switch-off-outline";
return TYPE_ICONS[t]||"devices";
}
function primaryEntity(dev) {
const es=dev.entities||[],m=(dev.model||"").toLowerCase();
const main=es.filter((e)=>e.entity_category!=="config"&&e.entity_category!=="diagnostic");
const nonBat=main.filter((e)=>e.device_class!=="battery"&&e.device_class!=="signal_strength");
const pool=nonBat.length?nonBat:main;
const pick=(fn)=>pool.find(fn);
if (/occupy|presence|motion|magnet|flood|leak/.test(m)) return pick((e)=>e.platform==="binary_sensor")||pick((e)=>e.primary)||pool[0]||es[0]||null;
if (/\.router\.|minet/.test(m)) return pick((e)=>e.platform==="sensor"&&/连接设备|connected/.test(e.name||""))||pick((e)=>e.platform==="sensor")||pool[0]||null;
if (/yeelink\.light\.nl/.test(m)) return pick((e)=>e.device_class==="illuminance"||/光照/.test(e.name||""))||pool[0]||null;
return pick((e)=>e.primary)||pool[0]||es.find((e)=>e.primary)||es[0]||null;
}
function specLink(d) {
const u=d.spec_url&&/^https:\/\/home\.miot-spec\.com\//.test(d.spec_url)?d.spec_url:"";
return u?`<a class="speclnk" href="${esc(u)}" target="_blank" rel="noopener noreferrer" title="home.miot-spec.com"><code>${esc(d.model)}</code> ↗</a>`:`<code>${esc(d.model)}</code>`;
}
export const esc=(v)=>String(v??"").replace(/[&<>"']/g,(c)=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmtMs=(v)=>(v==null||isNaN(v)?"–":v<10?Number(v).toFixed(1):Math.round(v));
export function icon(name,size=20,cls="") {
const d=MDI[name]||MDI["help-circle-outline"];
return `<svg class="mdi ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
}
export function sparkline(values,w=120,h=32) {
const v=(values||[]).filter((x)=>x!=null&&!isNaN(x));
if (v.length<2) return `<svg class="spark" width="${w}" height="${h}"></svg>`;
const max=Math.max(...v),min=Math.min(...v),span=max - min||1;
const pts=v.map((y,i)=>`${((i/(v.length - 1))*(w - 2)+ 1).toFixed(1)},${(h - 2 -((y - min)/span)*(h - 4)).toFixed(1)}`);
return `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline points="${pts.join(" ")}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/><polygon points="1,${h} ${pts.join(" ")} ${w - 1},${h}" fill="currentColor" opacity=".12"/></svg>`;
}
const TOP=[["devices","devices"],["ecosystems","hub"],["energy","flash"],["migrate","swap-horizontal"],["ai","robot-outline"],["advanced","tune"]];
const ADV=[
["paths","lan-connect"],["hubs","server-network"],["root","router-wireless"],
["cloud","cloud-outline"],["import","view-dashboard-outline"],["customizes","tune"],
["keys","shield-key-outline"],["logs","text-box-outline"],["settings","cog-outline"],
];
const ADV_KEYS=ADV.map(([p])=>p);
const TOP_VIEWS=new Set(["devices","ecosystems","energy","migrate","ai"]);
const LEGACY={overview:"paths"};
export function viewFromPath(path) {
const parts=String(path||"").replace(/^\//,"").split("/");
const p0=parts[0]||"";
if (TOP_VIEWS.has(p0)) return p0;
if (p0==="advanced") return ADV_KEYS.includes(parts[1])?parts[1]:"paths";
if (LEGACY[p0]) return LEGACY[p0];
return ADV_KEYS.includes(p0)?p0:"";
}
const CLOUD_KINDS=new Set(["cloud_mqtt","cloud_http"]);
export function localityOf(d) {
const b=d?.badge;
if (b&&b.locality) return b.locality;
if (!d||!d.path) return "none";
return CLOUD_KINDS.has(d.kind)?"cloud":"local";
}
const REGIONS=["cn","de","i2","ru","sg","us"];
const REG_ZH={cn:"中国大陆 (cn)",de:"欧洲德国 (de)",i2:"印度 (i2)",ru:"俄罗斯 (ru)",sg:"新加坡 (sg)",us:"美国 (us)"};
const PATH_ZH={xiaomihub:"本地中枢服务",central_mips:"米家中枢网关",miio_lan:"局域网直连",cloud_mqtt:"米家云端推送",cloud_http:"米家云端轮询",ble:"蓝牙直连",gateway_root:"多模网关本地",zhonghong:"中弘空调网关"};
const lsGet=(k)=>{try {return localStorage?.getItem?.(k)??null;} catch {return null;}};
const lsSet=(k,v)=>{try {localStorage?.setItem?.(k,v);} catch {}};
const LEVELS=["DEBUG","INFO","WARNING","ERROR"];
const HISTORY=60;
const leaf=(k,h,sig=h)=>({k,h,sig});
const group=(k,pre,kids,post,sep="",keyed=false)=>{
const kk=keyed?kids:kids.filter((x)=>x.kids||x.h);
return {k,pre,post,keyed,kids:kk,_h:null,get h() {
if (this._h===null) {
let h=pre;
for (let i=0;i<kk.length;i++) h +=(i?sep:"")+ kk[i].h;
this._h=h + post;
}
return this._h;
}};
};
const FOCUSABLE="button,input,select,textarea,a[href],[tabindex]";
function swapNode(el,h,ctx) {
ctx.tpl.innerHTML=h;
if (ctx.tpl.content.childElementCount!==1) return null;
const ne=ctx.tpl.content.firstElementChild,act=ctx.act;
const at=act&&el.contains(act)?[...el.querySelectorAll(FOCUSABLE)].indexOf(act):-1;
el.replaceWith(ne);
if (at>=0) {const f=ne.querySelectorAll(FOCUSABLE)[at];if (f) f.focus({preventScroll:true});}
return ne;
}
const sameNode=(a,b)=>!b.kids&&a.sig===b.sig;
function treeSame(a,b) {
if (a.k!==b.k) return false;
if (!b.kids) return!a.kids&&a.sig===b.sig;
if (!a.kids||a.pre!==b.pre||a.post!==b.post||a.kids.length!==b.kids.length) return false;
for (let i=0;i<b.kids.length;i++) if (!treeSame(a.kids[i],b.kids[i])) return false;
return true;
}
function patchKids(el,prev,next,ctx) {
const pk=prev.kids,nk=next.kids;
if (el.children.length!==pk.length) return false;
if (next.keyed) return patchKeyed(el,pk,nk,ctx);
if (pk.length!==nk.length) return false;
for (let i=0;i<nk.length;i++) if (pk[i].k!==nk[i].k) return false;
for (let i=0;i<nk.length;i++) {
const a=pk[i],b=nk[i],c=el.children[i];
if (sameNode(a,b)) {if (b.apply) b.apply(c);continue;}
if (b.kids&&a.kids&&a.pre===b.pre&&a.post===b.post) {if (!patchKids(c,a,b,ctx)) return false;continue;}
if (!swapNode(c,b.h,ctx)) return false;
}
return true;
}
function patchKeyed(el,pk,nk,ctx) {
const els=[...el.children],old=new Map();
for (let i=0;i<pk.length;i++) {if (old.has(pk[i].k)) return false;old.set(pk[i].k,i);}
const seen=new Set();
let ref=el.firstElementChild;
for (const n of nk) {
if (seen.has(n.k)) return false;
seen.add(n.k);
const i=old.get(n.k);
let c;
if (i===undefined) {
ctx.tpl.innerHTML=n.h;
if (ctx.tpl.content.childElementCount!==1) return false;
c=ctx.tpl.content.firstElementChild;
} else {
c=els[i];old.delete(n.k);
if (pk[i].sig!==n.sig) {
const ne=swapNode(c,n.h,ctx);
if (!ne) return false;
if (ref===c) ref=ne;
c=ne;
}
}
if (c===ref) ref=ref.nextElementSibling;
else el.insertBefore(c,ref);
}
for (const i of old.values()) els[i].remove();
return true;
}
const CSS = `:host{display:block;min-height:100vh;color-scheme:light dark;scrollbar-gutter:stable;--uh-s0:var(--primary-background-color,light-dark(#f4f6f9,#101318));--uh-s1:var(--ha-card-background,var(--card-background-color,light-dark(#fff,#191d24)));--uh-s2:var(--secondary-background-color,light-dark(#eaeef4,#222731));--uh-card:var(--uh-s1);--uh-radius:var(--ha-card-border-radius,16px);--uh-div:var(--divider-color,light-dark(rgba(15,23,42,.1),rgba(241,245,249,.12)));--uh-bdr:light-dark(rgba(15,23,42,.26),rgba(241,245,249,.26));--uh-pri:var(--primary-color,light-dark(#0277bd,#38bdf8));--uh-sec:var(--secondary-text-color,light-dark(#525e6b,#9aa5b4));--uh-ok:var(--success-color,light-dark(#2e7d32,#4ade80));--uh-warn:var(--warning-color,light-dark(#9a5b00,#fbbf24));--uh-err:var(--error-color,light-dark(#c62828,#f87171));--uh-soft:color-mix(in oklab,var(--uh-pri) 12%,transparent);--uh-okb:color-mix(in oklab,var(--uh-ok) 14%,transparent);--uh-warnb:color-mix(in oklab,var(--uh-warn) 16%,transparent);--uh-errb:color-mix(in oklab,var(--uh-err) 14%,transparent);--uh-elev:0 6px 20px -4px rgba(15,23,42,.10),0 2px 6px rgba(15,23,42,.05);--uh-sh:var(--ha-card-box-shadow,0 2px 10px rgba(0,0,0,.04));background:var(--uh-s0);color:var(--primary-text-color,light-dark(#1a202c,#eef1f4));font-family:var(--paper-font-body1_-_font-family,Roboto,"Noto Sans SC","PingFang SC",sans-serif)}.uh-shell{container-type:inline-size}@media (prefers-color-scheme:dark){:host{--uh-soft:color-mix(in oklab,var(--uh-pri) 18%,transparent);--uh-okb:color-mix(in oklab,var(--uh-ok) 18%,transparent);--uh-warnb:color-mix(in oklab,var(--uh-warn) 20%,transparent);--uh-errb:color-mix(in oklab,var(--uh-err) 18%,transparent);--uh-elev:0 8px 24px rgba(0,0,0,.38);--uh-sh:var(--ha-card-box-shadow,0 2px 10px rgba(0,0,0,.22))}}*{box-sizing:border-box}a{color:var(--uh-pri)}:is(button,input,select,textarea,a,summary):focus-visible{outline:2px solid var(--uh-pri,#03a9f4);outline-offset:2px;box-shadow:0 0 0 4px color-mix(in oklab,var(--uh-pri,#03a9f4) 18%,transparent)}.mdi{fill:currentColor;vertical-align:middle}:is(.mdi,.tile .ic,.dot,.dev .di,.dev .badge.local::before,.dev .st,.dev-more,.icbs,.icb,.tog,.mode-card input[type=radio],.pwd-btn,input.sw[type=checkbox],.badge){flex:none}:is(.ib,nav button,.btn,.seg button,.dev,.dev-more,.dev .br,.icb,.tog,.mode-card,.sub-card summary,.tog-row,input.sw[type=checkbox],.chips label,.chip){cursor:pointer}:is(.tile .n,.num,.seg .cnt,.kv-rows .kv span:nth-child(even),.dev .st){font-variant-numeric:tabular-nums}:is(header,.acts,.card h2,.tile,.tile .ic,.row,.toolbar,.loc-pills,.dev .top,.dev .di,.dev .t .sub,.dev .meta,.sub-card summary,section.room h2,.qr,.qr .ph){display:flex;align-items:center}:is(.ib,.pill,.btn,.seg,.seg button,.cat-tag,.dev .badge,.dev-more,.icb,.icbs,.tog-row,.chips label,.chip.scene,.legend span){display:inline-flex;align-items:center}:is(.ib,.tile .ic,.btn,.dev .di,.dev-more,.icb,.qr .ph){justify-content:center}:is(header .sub,.row .name b,.dev .t b,.dev .t .sub>span:first-child){overflow:hidden;text-overflow:ellipsis;white-space:nowrap}header{position:sticky;top:0;z-index:4;gap:8px;height:var(--header-height,56px);padding:0 16px;background:var(--app-header-background-color,color-mix(in oklab,var(--uh-pri) 92%,var(--uh-s0)));backdrop-filter:blur(12px);color:var(--app-header-text-color,#fff);border-bottom:var(--app-header-border-bottom,1px solid color-mix(in oklab,var(--uh-div) 60%,transparent))}header h1{font-size:19px;font-weight:600;margin:0 8px 0 4px;white-space:nowrap;letter-spacing:-.015em}header .sub{opacity:.85;font-size:13px}.sp{flex:1}.ib{background:none;border:0;color:inherit;width:40px;height:40px;border-radius:50%;transition:background .15s}.ib:hover{background:rgba(127,127,127,.18)}nav,.logs{scrollbar-color:color-mix(in oklab,var(--uh-sec) 45%,transparent) transparent;scrollbar-width:thin}nav{position:sticky;top:var(--header-height,56px);z-index:3;display:flex;gap:6px;overflow-x:auto;padding:8px 16px;background:color-mix(in oklab,var(--uh-s0) 86%,transparent);backdrop-filter:blur(12px);border-bottom:1px solid var(--uh-div);scrollbar-gutter:stable}nav button{position:relative;display:flex;align-items:center;gap:6px;border:1px solid transparent;background:none;color:var(--uh-sec);padding:7px 14px;border-radius:999px;font:inherit;font-size:13.5px;font-weight:500;line-height:20px;white-space:nowrap;transition:background .15s,color .15s,border-color .15s,box-shadow .15s}nav button:hover{background:var(--uh-soft);color:var(--primary-text-color)}:is(nav,.seg) button.on{background:var(--uh-s1);color:var(--uh-pri);font-weight:600;border-color:var(--uh-div);box-shadow:0 1px 3px rgba(0,0,0,.08)}nav.subnav{top:calc(var(--header-height,56px) + 52px);padding:6px 16px;background:color-mix(in oklab,var(--uh-s0) 92%,transparent)}nav.subnav button{font-size:13px;padding:5px 12px}main{max-width:1280px;margin:0 auto;padding:20px 16px}.grid{display:grid;gap:16px}.mt{margin-top:16px}.acts{gap:8px;flex-wrap:wrap}.g4{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}.g2{grid-template-columns:repeat(auto-fit,minmax(340px,1fr))}.gd{grid-template-columns:repeat(auto-fill,minmax(268px,1fr));align-items:stretch;gap:14px}.card{background:var(--uh-card);border-radius:var(--uh-radius);box-shadow:var(--uh-sh);border:1px solid var(--ha-card-border-color,var(--uh-div));padding:20px;min-inline-size:0;container-type:inline-size;transition:border-color .16s ease,box-shadow .18s ease,transform .18s ease}.card:hover{border-color:color-mix(in oklab,var(--uh-pri) 30%,var(--uh-div));box-shadow:var(--uh-elev)}.grid>.card:hover,.dev:hover{transform:translateY(-1px)}.card h2{font-size:16px;font-weight:600;margin:0 0 12px;gap:8px;flex-wrap:wrap}.tile{gap:14px}.tile .ic{width:46px;height:46px;border-radius:14px;background:var(--uh-soft);color:var(--uh-pri);border:1px solid color-mix(in oklab,var(--uh-pri) 20%,transparent);box-shadow:inset 0 1px 0 rgba(255,255,255,.18)}.tile .n{font-size:28px;font-weight:600;line-height:1;letter-spacing:-.02em}.tile .l{color:var(--uh-sec);font-size:13px;margin-top:4px}.ok{color:var(--uh-ok)}.warn{color:var(--uh-warn)}.err{color:var(--uh-err)}.muted{color:var(--uh-sec)}.row{flex-wrap:wrap;gap:10px;padding:11px 8px;margin:0 -8px;border-radius:10px;border-top:1px solid var(--uh-div);transition:background .15s ease,border-color .15s ease}.row:first-of-type{border-top:0}.row:hover{background:color-mix(in oklab,var(--uh-pri) 6%,transparent)}.row.sel{background:var(--uh-soft)}.row .name{flex:1;min-inline-size:0}.row .name b{font-weight:500;display:block}.row .name small{color:var(--uh-sec)}.pill{gap:5px;font-size:12px;font-weight:500;line-height:1;padding:5px 9px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 11%,transparent);border:1px solid color-mix(in oklab,var(--uh-sec) 18%,transparent);color:var(--uh-sec);white-space:nowrap}:is(.ic,.pill).ok{background:var(--uh-okb);color:var(--uh-ok);border-color:color-mix(in oklab,var(--uh-ok) 26%,transparent)}:is(.ic,.pill).warn{background:var(--uh-warnb);color:var(--uh-warn);border-color:color-mix(in oklab,var(--uh-warn) 28%,transparent)}:is(.ic,.pill).err{background:var(--uh-errb);color:var(--uh-err);border-color:color-mix(in oklab,var(--uh-err) 26%,transparent)}.pill.pri{background:var(--uh-soft);color:var(--uh-pri);border-color:color-mix(in oklab,var(--uh-pri) 26%,transparent)}.dot{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block}.pill.ok .dot{box-shadow:0 0 0 3px var(--uh-okb)}.num{white-space:nowrap}.spark{color:var(--uh-pri);display:block}.bar{display:flex;height:10px;border-radius:5px;overflow:hidden;background:color-mix(in oklab,var(--uh-sec) 14%,transparent);margin:8px 0 12px}.bar i{display:block;height:100%}.legend{display:flex;flex-wrap:wrap;gap:8px 16px;font-size:13px;color:var(--uh-sec)}.legend span{gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}.toolbar{flex-wrap:wrap;gap:8px;margin-bottom:16px}input,select,textarea{font:inherit;font-size:14px;color:var(--primary-text-color);background:var(--uh-s1);border:1px solid var(--uh-bdr);border-radius:10px;padding:8px 11px;min-height:38px;transition:border-color .15s,box-shadow .15s}input:focus,select:focus,textarea:focus{outline:2px solid var(--uh-pri,#03a9f4);outline-offset:-1px;border-color:transparent;box-shadow:0 0 0 3px color-mix(in oklab,var(--uh-pri,#03a9f4) 14%,transparent)}.search{flex:1;min-width:200px;position:relative}.search input{width:100%;padding-left:36px}.search .mdi{position:absolute;left:11px;top:9px;color:var(--uh-sec)}.btn{gap:6px;font:inherit;font-size:14px;font-weight:500;border-radius:10px;padding:8px 14px;min-height:36px;border:1px solid var(--uh-bdr);background:var(--uh-s1);color:var(--uh-pri);transition:background .15s ease,border-color .15s ease,box-shadow .15s ease,transform .12s ease,filter .15s ease}.btn:hover:not([disabled]){background:var(--uh-soft);border-color:color-mix(in oklab,var(--uh-pri) 48%,var(--uh-bdr));transform:translateY(-1px);box-shadow:0 2px 6px rgba(0,0,0,.06)}.btn:active:not([disabled]){transform:translateY(0)}.btn.pri{background:var(--uh-pri);color:var(--text-primary-color,#fff);border-color:transparent}.btn.pri:hover:not([disabled]){background:var(--uh-pri);border-color:transparent;filter:brightness(1.07);box-shadow:0 3px 10px color-mix(in oklab,var(--uh-pri) 30%,transparent)}.btn.danger{background:var(--uh-err);color:#fff;border-color:transparent}.btn.danger:hover:not([disabled]){background:var(--uh-err);border-color:transparent;filter:brightness(1.07)}.btn.danger-ghost{color:var(--uh-err);border-color:color-mix(in oklab,var(--uh-err) 38%,var(--uh-bdr));background:transparent;margin-inline-start:auto}.btn.danger-ghost:hover:not([disabled]){background:var(--uh-errb);border-color:color-mix(in oklab,var(--uh-err) 55%,var(--uh-bdr))}.btn[disabled]{opacity:.45;cursor:not-allowed;filter:none;transform:none;box-shadow:none}.btn.sm{padding:5px 11px;min-height:32px;font-size:13px}.seg{gap:2px;padding:3px;border-radius:12px;background:var(--uh-s2);border:1px solid var(--uh-div)}.seg button{border:1px solid transparent;background:transparent;color:var(--uh-sec);padding:5px 11px;min-height:30px;border-radius:9px;font:inherit;font-size:13px;font-weight:500;gap:6px;white-space:nowrap;transition:background .15s,color .15s,border-color .15s,box-shadow .15s}.seg button:hover{color:var(--primary-text-color)}.seg .cnt{font-size:11px;padding:2px 6px;border-radius:999px;background:color-mix(in oklab,currentColor 11%,transparent);line-height:1.15}.cat-tag{font-size:11px;font-weight:500;line-height:1.1;padding:2px 7px;border-radius:6px;background:var(--uh-s2);color:var(--uh-sec);border:1px solid var(--uh-div);vertical-align:middle}.meta-line{color:var(--uh-sec);font-size:12px;margin:-4px 0 10px;display:flex;flex-wrap:wrap;align-items:center;gap:5px}.kv-rows{display:grid;margin:4px 0 6px}.kv-rows .kv{grid-template-columns:minmax(0,1fr) auto;padding:6px 0;border-top:1px solid color-mix(in oklab,var(--uh-div) 75%,transparent);align-items:center}.kv-rows .kv:first-child{border-top:0}.kv-rows .kv span:nth-child(even){font-weight:500;text-align:right}.stat-foot{color:var(--uh-sec);font-size:11px;margin-top:10px;padding-top:8px;border-top:1px solid var(--uh-div);word-break:break-word}.dev{padding:11px 14px;min-height:66px;display:flex;flex-direction:column;justify-content:center;touch-action:manipulation;transition:border-color .16s ease,box-shadow .18s ease,background .16s ease,transform .18s ease}.dev:hover{border-color:color-mix(in oklab,var(--uh-pri) 40%,var(--uh-div));box-shadow:var(--uh-elev)}.dev.lit{background:color-mix(in oklab,var(--state-active-color,var(--uh-pri)) 7%,var(--uh-card));border-color:color-mix(in oklab,var(--state-active-color,var(--uh-pri)) 30%,var(--uh-div))}.dev.off{opacity:.6;background:color-mix(in oklab,var(--uh-s2) 55%,var(--uh-card))}.dev .top{gap:11px;min-inline-size:0}.dev .di{width:38px;height:38px;border-radius:50%;background:color-mix(in oklab,var(--uh-sec) 12%,transparent);color:var(--uh-sec);transition:background .18s,color .18s,box-shadow .18s}.dev .di.hk-light{--c:var(--uh-hkl,#f59e0b)}.dev .di.hk-clim{--c:var(--uh-hkc,#06b6d4)}.dev .di.hk-sec{--c:var(--uh-hks,#10b981)}.dev .di:is(.hk-light,.hk-clim,.hk-sec,.hk-sw){color:var(--c,var(--uh-pri));background:color-mix(in oklab,var(--c,var(--uh-pri)) 13%,transparent)}.dev .di.act{background:var(--c,var(--uh-pri));color:#fff;box-shadow:0 2px 10px color-mix(in oklab,var(--c,var(--uh-pri)) 38%,transparent)}.dev.lit.hk-light{background:color-mix(in oklab,var(--uh-hkl,#f59e0b) 8%,var(--uh-card));border-color:color-mix(in oklab,var(--uh-hkl,#f59e0b) 32%,var(--uh-div))}.dev .t{flex:1;min-inline-size:0;display:flex;flex-direction:column;gap:3px}.dev .t b{display:block;font-size:14px;font-weight:600;line-height:1.25}.dev .t .sub{gap:6px;min-inline-size:0;color:var(--uh-sec);font-size:12px;line-height:1.2}.dev .st{font-size:15px;font-weight:600;white-space:nowrap;text-align:right}.dev .meta{flex-wrap:wrap;gap:6px}.dev .badge{font-size:11px;font-weight:500;padding:1px 6px;border-radius:999px;gap:4px;align-self:center}.dev .badge.local{background:transparent;color:var(--uh-sec);padding:0 2px}.dev .badge.local::before{content:"";width:5px;height:5px;border-radius:50%;background:var(--uh-ok)}.dev .speclnk{opacity:0;font-size:11px;border-bottom:0;transition:opacity .15s}.dev:hover .speclnk,.dev:focus-within .speclnk{opacity:.75}.dev-more{width:24px;height:24px;padding:0;margin-left:-3px;border:0;border-radius:8px;background:transparent;color:var(--uh-sec);font:600 14px/1 sans-serif;opacity:0;transition:opacity .15s,background .15s,color .15s}.dev:hover .dev-more,.dev:focus-within .dev-more{opacity:.75}.dev-more:hover{opacity:1;background:var(--uh-soft);color:var(--uh-pri)}@media (hover:none){.dev-more{opacity:.42}}.dev .br{flex:1;min-width:52px;max-width:120px;min-height:0;height:14px;margin:0;padding:0;border:0;background:none;accent-color:var(--uh-hkl,var(--uh-pri))}.icbs{gap:4px}.icb{width:28px;height:28px;padding:0;border-radius:50%;border:1px solid var(--uh-div);background:var(--uh-s2);color:var(--primary-text-color);transition:background .15s,color .15s,border-color .15s}.icb:hover:not([disabled]){background:var(--uh-soft);color:var(--uh-pri);border-color:color-mix(in oklab,var(--uh-pri) 40%,var(--uh-div))}.icb[disabled]{opacity:.4;cursor:not-allowed}.dev .x{border-top:1px solid var(--uh-div);padding-top:10px;font-size:13px;display:grid;gap:6px}.kv{display:grid;grid-template-columns:auto 1fr;gap:5px 12px;font-size:13px}.kv span:nth-child(odd){color:var(--uh-sec)}.tog{position:relative;width:42px;height:23px;border-radius:999px;border:1px solid transparent;background:color-mix(in oklab,var(--uh-sec) 35%,transparent);transition:background .15s}.tog::after{content:"";position:absolute;top:2px;left:2px;width:17px;height:17px;border-radius:50%;background:#fff;transition:transform .15s;box-shadow:0 1px 2px rgba(0,0,0,.3)}.tog.on{background:var(--uh-pri)}.tog.on::after{transform:translateX(19px)}.tog[disabled]{opacity:.4;cursor:not-allowed}.empty{text-align:center;color:var(--uh-sec);padding:48px 16px}.empty .mdi{opacity:.4}.banner{display:flex;gap:10px;align-items:flex-start;padding:12px 14px;border-radius:12px;background:var(--uh-soft);color:var(--primary-text-color);font-size:13.5px;margin-bottom:16px}.banner .mdi{color:var(--uh-pri);margin-top:1px}.banner.warn{--bc:var(--uh-warn);--bb:var(--uh-warnb)}.banner.err{--bc:var(--uh-err);--bb:var(--uh-errb)}.banner.ok{--bc:var(--uh-ok);--bb:var(--uh-okb)}.banner:is(.warn,.err,.ok){background:var(--bb)}.banner:is(.warn,.err,.ok) .mdi{color:var(--bc)}.loc-pills{flex-wrap:wrap;gap:6px}.mode-fs,.fg-fs{border:0;padding:0;margin:0 0 14px;min-inline-size:0}.mode-fs legend,.fg-fs legend{font-size:12px;font-weight:600;color:var(--uh-sec);margin-bottom:8px;padding:0;letter-spacing:.02em}.mode-grid,.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px 14px}.mode-card{display:flex;align-items:flex-start;gap:10px;padding:12px 14px;border-radius:12px;border:1.5px solid var(--uh-bdr);background:var(--uh-s1);min-inline-size:0;transition:border-color .15s,background .15s,box-shadow .15s}.mode-card:hover{border-color:color-mix(in oklab,var(--uh-pri) 55%,var(--uh-bdr))}.mode-card:has(> input:checked){border-color:var(--uh-pri);background:color-mix(in oklab,var(--uh-pri) 8%,var(--uh-s1));box-shadow:0 0 0 1px color-mix(in oklab,var(--uh-pri) 30%,transparent)}.mode-card:has(> input:focus-visible){outline:2px solid var(--uh-pri);outline-offset:2px}.mode-card input[type=radio]{margin:2px 0 0;accent-color:var(--uh-pri);width:16px;height:16px;min-height:0}.mc-body{display:grid;gap:3px;min-inline-size:0}.mc-body b{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:14px;font-weight:600;color:var(--primary-text-color)}.mc-body small{font-size:12.5px;color:var(--uh-sec);line-height:1.35}.field{display:flex;flex-direction:column;gap:5px;min-inline-size:0;font-size:13px;color:var(--uh-sec)}.field>span{display:flex;align-items:center;gap:6px;font-weight:500}.field.span2{grid-column:1/-1}.field input,.field select{width:100%;min-inline-size:0}.pwd-wrap{display:flex;align-items:stretch;gap:6px}.pwd-wrap input{flex:1;min-inline-size:0}.pwd-btn{white-space:nowrap}.sub-card{border:1px solid var(--uh-div);border-radius:12px;background:var(--uh-s2);margin:0 0 14px;overflow:hidden}.sub-card summary{list-style:none;padding:11px 14px;font-size:13px;font-weight:600;gap:8px;user-select:none}.sub-card summary::-webkit-details-marker{display:none}.sub-card summary .chev{transition:transform .15s;color:var(--uh-sec)}.sub-card[open] summary .chev{transform:rotate(180deg)}.sub-card-body{padding:12px 14px 14px;border-top:1px solid var(--uh-div);display:grid;gap:12px}.tog-row{gap:10px;font-size:13px;color:var(--primary-text-color);min-height:36px}input.sw[type=checkbox]{appearance:none;position:relative;width:40px;height:22px;min-height:0;padding:0;border-radius:999px;border:1.5px solid var(--uh-bdr);background:color-mix(in oklab,var(--uh-sec) 28%,transparent);transition:background .15s,border-color .15s}input.sw[type=checkbox]::before{content:"";position:absolute;top:2px;left:2px;width:15px;height:15px;border-radius:50%;background:#fff;box-shadow:0 1px 2px rgba(0,0,0,.3);transition:transform .15s}input.sw[type=checkbox]:checked{background:var(--uh-pri);border-color:var(--uh-pri)}input.sw[type=checkbox]:checked::before{transform:translateX(18px)}.card-foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding-top:12px;margin-top:4px;border-top:1px solid var(--uh-div)}.steps{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}.steps span{font-size:13px;padding:6px 12px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 12%,transparent);color:var(--uh-sec)}.steps span.on{background:var(--uh-pri);color:var(--text-primary-color,#fff)}.steps span.done{background:var(--uh-soft);color:var(--uh-pri)}ol.plan{margin:0;padding-left:22px;display:grid;gap:10px}ol.plan li{padding-left:4px}code,pre{font-family:var(--code-font-family,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:12.5px}pre{background:color-mix(in oklab,var(--uh-sec) 11%,transparent);border-radius:10px;padding:8px 10px;margin:6px 0 0;white-space:pre-wrap;word-break:break-all;max-height:240px;overflow:auto}.form{display:grid;gap:12px;max-width:520px}.form label{display:grid;gap:4px;font-size:13px;color:var(--uh-sec)}.qr{gap:20px;flex-wrap:wrap}.qr img,.qr .ph{width:200px;height:200px;border-radius:12px;background:#fff;padding:8px;border:1px solid var(--uh-div)}.qr .ph{color:var(--uh-sec)}.logs{font-family:var(--code-font-family,ui-monospace,SFMono-Regular,Menlo,monospace);font-size:12.5px;line-height:1.55;max-height:calc(100dvh - 260px);min-height:300px;overflow:auto;scrollbar-gutter:stable;overscroll-behavior:contain;padding:8px 0}.logs div{display:grid;grid-template-columns:auto auto 1fr;gap:10px;padding:1px 12px;white-space:pre-wrap;word-break:break-word}.logs div:hover{background:color-mix(in oklab,var(--uh-sec) 8%,transparent)}.logs .lv{font-weight:600;width:58px}.lv.DEBUG{color:var(--uh-sec)}.lv.INFO{color:var(--uh-pri)}.lv.WARNING{color:var(--uh-warn)}.lv.ERROR{color:var(--uh-err)}.set{display:grid;grid-template-columns:1fr minmax(160px,260px) auto;gap:8px 12px;align-items:center;padding:10px 0;border-top:1px solid var(--uh-div)}.set:first-of-type{border-top:0}.set b{font-weight:500;font-size:14px}.set small{display:block;color:var(--uh-sec);font-size:12px;margin-top:2px}.set input:not([type=checkbox]),.set select{width:100%}.dirty{color:var(--uh-warn);font-size:13px}.chips{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 2px}.chips label{gap:4px;font-size:13px;padding:4px 10px;border-radius:999px;border:1px solid var(--uh-bdr)}.chips label.on{border-color:var(--uh-pri);color:var(--uh-pri)}.chips input{margin:0;accent-color:var(--uh-pri)}section.room{margin-bottom:22px}section.room h2{font-size:15px;font-weight:600;margin:0 0 12px;padding-bottom:8px;border-bottom:1px solid var(--uh-div);gap:8px;color:var(--primary-text-color)}section.room h2 .mdi{color:var(--uh-pri)}.chips.rooms{margin:0 0 16px}.chips.scenes{flex-wrap:nowrap;overflow-x:auto;margin:0 0 16px;padding-bottom:2px;scrollbar-width:thin}.chip{font:inherit;font-size:13px;padding:5px 12px;border-radius:999px;border:1px solid var(--uh-bdr);background:var(--uh-card);color:var(--uh-sec);transition:background .15s,border-color .15s,color .15s}.chip.on{border-color:var(--uh-pri);color:var(--uh-pri);background:var(--uh-soft)}.chip.scene{gap:5px;white-space:nowrap;color:var(--primary-text-color);font-weight:500}.chip.scene .mdi{color:var(--uh-pri)}.chip.scene:hover{border-color:var(--uh-pri);background:var(--uh-soft);color:var(--uh-pri)}.pend{opacity:.72;pointer-events:none;outline:2px solid color-mix(in oklab,var(--uh-pri) 55%,transparent);outline-offset:2px}.badge{font-size:11px;font-weight:600;line-height:1;padding:4px 7px;border-radius:6px;cursor:help;white-space:nowrap;align-self:flex-start}.badge.local{background:var(--uh-okb);color:var(--uh-ok)}.badge.cloud{background:var(--uh-warnb);color:var(--uh-warn)}.badge.none{background:var(--uh-errb);color:var(--uh-err)}.prow .badge{align-self:center}.prow .ib{width:32px;height:32px;color:var(--uh-sec)}.pdet{padding:0 0 10px 42px}.pdet .x{border-top:0;padding-top:0;font-size:13px;display:grid;gap:6px}.speclnk{color:inherit;text-decoration:none;border-bottom:1px dotted color-mix(in oklab,currentColor 45%,transparent)}.speclnk:hover{color:var(--uh-pri);border-bottom-color:var(--uh-pri)}.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#323232;color:#fff;padding:10px 18px;border-radius:10px;font-size:14px;z-index:9;box-shadow:0 4px 14px rgba(0,0,0,.3)}.spin{animation:uhspin 1s linear infinite}@keyframes uhspin{to{transform:rotate(360deg)}}@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms !important;transition-duration:.01ms !important}}@media (pointer:coarse){.chip,.btn.sm{min-height:38px;padding:6px 14px}}@media (forced-colors:active){.card,.mode-card,.sub-card{border-color:CanvasText}.mode-card:has(> input:checked){border-color:Highlight;outline:2px solid Highlight}.btn.pri{background:Highlight;color:HighlightText;border-color:Highlight}.pill,.badge,.cat-tag{border:1px solid CanvasText}nav button.on,.seg button.on{border:1px solid Highlight;color:Highlight}.tog,input.sw[type=checkbox]{border:1px solid ButtonText}.tog.on,input.sw[type=checkbox]:checked{background:Highlight;border-color:Highlight}.tog::after,input.sw[type=checkbox]::before{background:ButtonText}.tog.on::after,input.sw[type=checkbox]:checked::before{background:HighlightText}:is(button,input,select,textarea,a,summary):focus-visible{outline:2px solid Highlight;outline-offset:2px}}@container (max-width:580px){.mode-grid,.form-grid{grid-template-columns:1fr}.field.span2{grid-column:auto}}@container (max-width:640px){main{padding:12px}.card{padding:14px}.grid{gap:12px}.g2,.gd{grid-template-columns:1fr}.set{grid-template-columns:1fr auto}.set>:nth-child(2){grid-column:1/-1;grid-row:2}header .sub{display:none}}`;
const PATH_COLORS=["var(--uh-pri)","#26a69a","#7e57c2","#ef6c00","#8d6e63","#5c6bc0","#78909c"];
class UniHomePanel extends HTMLElement {
constructor() {
super();
this.attachShadow({mode:"open"});
this._s={
page:"devices",sub:"paths",status:null,devices:null,rooms:[],err:"",
q:"",home:"",room:"",online:"",loc:"",cat:"",expanded:new Set(),devDid:"",devTab:"",
hist:{},logs:[],logLevel:"INFO",logQ:"",follow:true,
settings:null,schema:[],draft:{},
wiz:null,cloud:null,keyDraft:{},cssh:null,csshProbe:null,csshAdv:null,csshShowPwd:false,zhDraft:null,eco:null,espDraft:null,toast:"",
langPref:lsGet("unihome.lang")||"auto",
};
let favs=[];
try {const f=JSON.parse(lsGet("uh_favs_v1")||"[]");if (Array.isArray(f)) favs=f.map(String);} catch (e) {}
this._favs=new Set(favs);
this._busy=new Set();
this._unsub=null;
this._raf=0;
this._scrollRaf=0;
this._pollT=0;
this._toastT=0;
this._fltT=0;
this._cloudDoneT=0;
this._initSeq=0;
this._initInFlight=false;
this._mount=null;
this._dlg=null;
this._toastEl=null;
this._lastHtml="";
this._eidStates=null;
this._lastLang="";
this.shadowRoot.addEventListener("click",(e)=>this._onClick(e));
this.shadowRoot.addEventListener("input",(e)=>this._onInput(e));
this.shadowRoot.addEventListener("compositionend",(e)=>this._onInput(e));
this.shadowRoot.addEventListener("change",(e)=>this._onChange(e));
this.shadowRoot.addEventListener("toggle",(e)=>{
const b=e.target?.dataset?.bind;
if (b==="cssh.adv") this._s.csshAdv=!!e.target.open;
else if (b&&b.startsWith("lazy.")) this._setLazy(b,!!e.target.open);
},true);
this.shadowRoot.addEventListener("keydown",(e)=>{
if (e.key==="Enter"&&e.target.dataset&&e.target.dataset.enter) {
e.preventDefault();
this._act(e.target.dataset.enter,e.target);
}
});
}
_hassLang() {return (this._hass?.locale?.language||this._hass?.language)||"";}
_effLang() {
const pref=this._s.langPref,ha=this._hassLang(),c=this._lc;
if (c&&c.pref===pref&&c.ha===ha) return c.lang;
const lang=pickLang(pref,ha);
this._lc={pref,ha,lang};
return lang;
}
_loading() {return `<div class="empty">${icon("refresh",40,"spin")}<p>${this.t.loading}</p></div>`;}
set hass(h) {
const first=!this._hass;
const oldConn=this._hass?.connection;
const lang=(h?.locale?.language||h?.language)||"";
const langChanged=!first&&lang!==this._lastLang;
this._hass=h;
if (first||(oldConn&&oldConn!==h.connection)) {this._lastLang=lang;this._init();}
else if (langChanged) {this._lastLang=lang;this._render();}
else if (this._view==="devices"||this._view==="paths"||this._s.devDid) {
const a=this.shadowRoot.activeElement;
if (a&&((a.tagName==="SELECT"||a.type==="range"||a.type==="color")||(this._dlg&&this._dlg.contains&&this._dlg.contains(a)&&(a.tagName==="INPUT"||a.tagName==="TEXTAREA")))) return;
if (!this._hassDirty(h)) return;
this._render();
}
}
get hass() {return this._hass;}
get _devs() {return (this._s.devices||[]).filter((d)=>!d.excluded);}
_hassDirty(h) {
const states=h&&h.states;
if (!states) return false;
if (!this._eidStates) return true;
for (const d of this._devs) {
for (const e of d.entities||[]) {
if (e.entity_id&&states[e.entity_id]!==this._eidStates.get(e.entity_id)) return true;
}
}
return false;
}
_snapEidStates() {
const states=this._hass?.states;
if (!states||!this._s.devices) return;
const m=new Map();
for (const d of this._devs) {
for (const e of d.entities||[]) if (e.entity_id) m.set(e.entity_id,states[e.entity_id]);
}
this._eidStates=m;
}
set narrow(v) {this._narrow=v;this._render();}
set panel(p) {this._panel=p;}
set route(r) {
const v=viewFromPath(r&&r.path);
if (v&&v!==this._view) this._go(v,false);
}
get _view() {return this._s.page==="advanced"?this._s.sub:this._s.page;}
connectedCallback() {
this._render();
if (this._hass&&!this._unsub&&!this._initInFlight) this._init();
}
disconnectedCallback() {
this._stop();
this._s.devDid="";this._s.devTab="";
this._closeDlg(true);
this._lastHtml="";
}
_closeDlg(clr) {
const d=this._dlg;if (!d) return;
if (clr) {d._lastHtml="";d.innerHTML="";}
if (d.open&&typeof d.close==="function") {try {d.close();} catch (e) {d.removeAttribute?.("open");}}
else d.removeAttribute?.("open");
}
get _zh() {return this._effLang().startsWith("zh");}
get t() {
const lang=this._effLang(),own=STR[lang],c=this._tc;
if (c&&c.lang===lang&&c.own===own&&c.en===STR.en) return c.t;
const t=strings(lang);
this._tc={lang,own,en:STR.en,t};
return t;
}
async _ws(type,extra={}) {
return this._hass.connection.sendMessagePromise({type,...extra});
}
async _refreshCore(seq=this._initSeq) {
const [st,dv]=await Promise.all([this._ws(WS.STATUS),this._ws(WS.DEVICES)]);
if (seq!==this._initSeq) return;
this._setStatus(st);this._setDevices(dv);
}
async _withBusy(k,fn) {
this._busy.add(k);this._render();
try {return await fn();} finally {this._busy.delete(k);}
}
async _init() {
this._stop();
const seq=++this._initSeq;
this._initInFlight=true;
this._busy.clear();
this._eidStates=null;
this._s.err="";
if (!(this._s.devices&&this._s.devices.length)) {
try {
const c=JSON.parse(lsGet("uh_devs_v1")||"");
if (Array.isArray(c?.devices)&&c.devices.length) {this._setDevices(c);this._render();}
} catch (e) {}
}
try {
await this._refreshCore(seq);
if (seq!==this._initSeq) return;
lsSet("uh_devs_v1",JSON.stringify({devices:this._s.devices,rooms:this._s.rooms}));
} catch (e) {
if (seq!==this._initSeq) return;
this._s.err=(e?.message||e?.code)||String(e);
} finally {
if (seq===this._initSeq) this._initInFlight=false;
}
try {
const unsub=await this._hass.connection.subscribeMessage((m)=>this._onPush(m),{type:WS.SUBSCRIBE});
if (seq!==this._initSeq) {try {Promise.resolve(unsub()).catch(()=>{});} catch (e) {} return;}
this._unsub=unsub;
} catch {}
this._render();
if (this._view!=="devices") this._loadPage(this._view);
}
_stop() {
this._initSeq++;
this._initInFlight=false;
if (this._unsub) {try {const u=this._unsub;this._unsub=null;Promise.resolve(u()).catch(()=>{});} catch (e) {}}
if (this._raf&&typeof cancelAnimationFrame==="function") {cancelAnimationFrame(this._raf);this._raf=0;}
if (this._scrollRaf&&typeof cancelAnimationFrame==="function") {cancelAnimationFrame(this._scrollRaf);this._scrollRaf=0;}
clearTimeout(this._pollT);this._pollT=0;
clearTimeout(this._toastT);this._toastT=0;
clearTimeout(this._fltT);this._fltT=0;
clearTimeout(this._cloudDoneT);this._cloudDoneT=0;
}
_setStatus(st) {
this._s.status=st||{};
if (st&&st.latency_history) {
this._s.hist={};
for (const [k,arr] of Object.entries(st.latency_history)) this._s.hist[k]=arr.slice(-HISTORY);
}
if (!this._s.cssh&&st&&st.hubs) this._syncCssh(st.hubs);
}
_syncCssh(hubs) {
const cs=(hubs?.central_ssh)||{};
const hintHost=(hubs?.central?.[0]?.host)||"";
this._s.cssh={
enabled:!!cs.enabled,
host:cs.host||hintHost||"",
port:cs.port||22,
lan_port:cs.lan_port||18889,
user:cs.user||"root",
key_path:cs.key_path||"",
password:"",
has_password:!!cs.has_password,
mode:cs.mode||"ssh_tunnel",
plaintext:cs.plaintext!==false,
};
}
_syncRooms(fallback=[]) {
const rooms=new Set();
for (const d of this._devs) if (d.room) rooms.add(d.room);
if (!this._devs.length) for (const r of fallback) rooms.add(r);
this._s.rooms=[...rooms].sort();
}
_setDevices(res) {
this._s.devices=(res?.devices)||[];
this._syncRooms((res?.rooms)||[]);
}
_onPush(m) {
if (!m) return;
const d=m.data||{};
switch (m.event) {
case "status":this._setStatus({...this._s.status,...d,latency_history:undefined});if (this._view==="devices"&&this._devs.length&&!this._s.devDid) return;break;
case "latency":{
const a=(this._s.hist[d.path]=this._s.hist[d.path]||[]);
a.push(d.p50_ms);if (a.length>HISTORY) a.shift();
if (this._view!=="paths"&&!(this._s.devDid&&this._s.devTab==="link")) return;
break;
}
case "device":{
const list=this._s.devices||(this._s.devices=[]);
const i=list.findIndex((x)=>x.did===d.did);
if (d.removed) {if (i>=0) list.splice(i,1);}
else if (i>=0) list[i]={...list[i],...d};
else list.push(d);
this._syncRooms(this._s.rooms);
break;
}
case "devices":this._setDevices(d);break;
case "log":{
this._s.logs.push(d);if (this._s.logs.length>2000) this._s.logs.splice(0,500);
if (this._s.page!=="logs") return;break;
}
case "cloud":if (this._s.status) this._s.status.cloud=d;break;
case "ai_audit":{
const ai=this._s.ai;if (!ai||!Array.isArray(ai.audit)) return;
ai.audit.unshift(d);if (ai.audit.length>200) ai.audit.length=200;
if (this._view!=="ai") return;break;
}
default:return;
}
this._render();
}
_go(view,push=true) {
if (view==="advanced") view=this._s.sub||"paths";
view=LEGACY[view]||view;
if (!TOP_VIEWS.has(view)&&!ADV_KEYS.includes(view)) view="devices";
if (TOP_VIEWS.has(view)) this._s.page=view;
else {this._s.page="advanced";this._s.sub=view;}
if (view==="root"&&!this._s.wiz) this._s.wiz=this._newWiz();
this._lastHtml="";
if (push&&this._panel?.url_path&&typeof history!=="undefined") {
history.replaceState(null,"",`/${this._panel.url_path}/${TOP_VIEWS.has(view)?view:"advanced/"+ view}`);
}
this._loadPage(view);
this._render();
const m=this.shadowRoot.querySelector("main");if (m) window.scrollTo(0,0);
}
async _lazyMod(name) {
const m=(this._mods=this._mods||{});
if (m[name]) return m[name];
const url=typeof import.meta!=="undefined"?String(import.meta.url||""):"";
const qi=url.indexOf("?");
const qs=qi>=0?url.slice(qi):"";
try {
return (m[name]=await import(`./${name}-view.js${qs}`));
} catch (e) {
return (m[name]=await import(`/unihome_static/${name}-view.js?t=${Date.now()}`));
}
}
async _loadPage(page) {
if (!this._hass) return;
try {
if (page==="logs") {
const r=await this._ws(WS.LOGS,{limit:500});
this._s.logs=(r?.lines)||[];
} else if (page==="root") {
await this._lazyMod("root");
} else if (page==="ecosystems") {
const [,eco]=await Promise.all([this._lazyMod("ecosystems"),this._ws(WS.ECOSYSTEMS)]);
this._s.eco=eco;
} else if (page==="energy") {
const [,res]=await Promise.all([this._lazyMod("energy"),this._ws(WS.SGCC_STATUS)]);
this._s.energy=res;
} else if (page==="customizes") {
const [,res]=await Promise.all([this._lazyMod("customizes"),this._ws(WS.CUSTOMIZES_GET)]);
this._s.customizes=res;
} else if (page==="migrate") {
const [,plan,backups]=await Promise.all([
this._lazyMod("migration"),
this._ws(WS.MIGRATION_SCAN),
this._ws(WS.MIGRATION_BACKUPS),
]);
this._s.migration={...(this._s.migration||{}),plan,backups};
} else if (page==="ai") {
const mod=await this._lazyMod("ai");
await mod.load(this,WS);
} else if (page==="settings"||page==="keys"||page==="hubs") {
const reqs=page==="hubs"?[this._ws(WS.SETTINGS_GET),this._ws(WS.STATUS)]:[this._ws(WS.SETTINGS_GET)];
const [r,st]=await Promise.all(reqs);
this._s.settings=(r?.options)||{};
this._s.schema=(r&&r.schema)||[];
if (st) this._setStatus(st);
if (page==="settings") this._s.draft={};
} else if (page==="import") {
const r=await this._ws(WS.FILTERS_GET);
this._s.flt={saved:r.filters,draft:JSON.parse(JSON.stringify(r.filters)),choices:r.choices,preview:r.preview};
} else if (page==="paths"||page==="devices"||page==="cloud") {
await this._refreshCore(this._initSeq);
}
} catch (e) {this._toast(this._errText(e));}
this._render();
if (page==="logs"&&this._s.follow) this._scrollLogs();
}
_errText(e) {return `${this.t.error}: ${(e?.message||e?.code)||e}`;}
_toast(msg) {
this._s.toast=msg;
if (this._toastEl) {this._toastEl.textContent=msg||"";this._toastEl.hidden=!msg;}
clearTimeout(this._toastT);
this._toastT=setTimeout(()=>{
this._s.toast="";
if (this._toastEl) {this._toastEl.textContent="";this._toastEl.hidden=true;}
},2600);
}
_onClick(e) {
const t0=e.target&&e.target.nodeType===3?e.target.parentElement:e.target;
const el=t0&&t0.closest?t0.closest("[data-a]"):null;
if (!el||el.disabled) return;
const hit=t0.closest("button,input,select,a,label");
if (hit&&hit!==el&&el.contains(hit)) return;
this._act(el.dataset.a,el);
}
_onInput(e) {
const el=e.target,k=el?.dataset?.bind;
if (el?.dataset?.preview) {
const m=this._mods?.device;
return m?.onPreviewInput&&m.onPreviewInput(el);
}
if (!k) return;
if (e.isComposing) return;
if (k==="q"||k==="logQ"||k==="oauthCode") {this._s[k]=el.value;if (k!=="oauthCode") this._render();}
else if (k.startsWith("chost.")) {const f=k.slice(6),v=f==="port"?el.value.replace(/\D/g,""):el.value;(this._s.chost||={host:"",port:18883})[f]=v;if (v!==el.value) el.value=v;}
else if (k.startsWith("wiz.")) {this._s.wiz[k.slice(4)]=el.value;this._render();}
else if (k.startsWith("key.")) {this._s.keyDraft[k.slice(4)]=el.value;this._render();}
else if (k.startsWith("cssh.")) {if (el.type==="checkbox"||el.type==="radio") return;const f=k.slice(5),v=f==="port"||f==="lan_port"?el.value.replace(/\D/g,""):el.value;this._ensureCssh()[f]=v;if (v!==el.value) el.value=v;this._render();}
else if (k.startsWith("zh.")) (this._s.zhDraft||={})[k.slice(3)]=el.value;
else if (k.startsWith("esp.")) {if (el.type==="checkbox") return;(this._s.espDraft||={})[k.slice(4)]=el.value;}
else if (k.startsWith("lazy.")) {if (el.type==="checkbox") return;this._setLazy(k,el.value);if (el.type!=="number") this._render();}
else if (k.startsWith("set.")) {if (el.type==="number") return;this._setDraft(k.slice(4),el);}
}
_setLazy(k,val) {
const [,m,f]=k.split(".");
((this._s.lazyDraft=this._s.lazyDraft||{})[m]=this._s.lazyDraft[m]||{})[f]=val;
}
_onChange(e) {
const el=e.target,k=el.dataset.bind;
if (el.dataset.ch==="dev_ctl") {const m=this._mods?.device;return m?.handleChange&&Promise.resolve(m.handleChange({el,ds:el.dataset,panel:this,WS})).catch((err)=>this._toast(this._errText(err)));}
if (el.dataset.ch==="bright") return this._act("bright",el);
if (el.dataset.ch==="pathset") return this._act("pathset",el);
if (el.dataset.ch==="dispset") return this._act("dispset",el);
if (el.dataset.ch==="lazy") return this._act("lazy",el);
if (!k) return;
if (k==="home") {this._s.home=el.value;this._s.room="";this._render();}
else if (k==="room"||k==="online"||k==="logLevel") {this._s[k]=el.value;this._render();}
else if (k==="lang") {this._s.langPref=el.value;lsSet("unihome.lang",el.value);this._render();}
else if (k==="region") {this._s.cloudRegion=el.value;}
else if (k.startsWith("cssh.")) {
const f=k.slice(5),c=this._ensureCssh();
c[f]=el.type==="checkbox"?el.checked:(f==="port"?parseInt(el.value,10)||22:f==="lan_port"?parseInt(el.value,10)||18889:el.value);
if (f==="mode") this._s.csshAdv=c.mode!=="lan_direct"||!(this._s.status?.hubs?.central_ssh?.enabled);
this._render();
}
else if (k.startsWith("flt.")) this._fltChange(k.slice(4),el);
else if (k.startsWith("zh.")) {(this._s.zhDraft||={})[k.slice(3)]=el.value;this._render();}
else if (k.startsWith("esp.")&&el.type==="checkbox") {(this._s.espDraft||={})[k.slice(4)]=!!el.checked;this._render();}
else if (k.startsWith("lazy.")) {this._setLazy(k,el.type==="checkbox"?el.checked:el.value);this._render();}
else if (k.startsWith("set.")) this._setDraft(k.slice(4),el);
}
_ensureCssh() {
if (!this._s.cssh) this._syncCssh(this._s.status?.hubs);
if (this._s.cssh.lan_port==null) this._s.cssh.lan_port=18889;
return this._s.cssh;
}
_fltChange(key,el) {
const f=this._s.flt;if (!f) return;
const d=f.draft;
if (key==="logic") d.logic=el.value;
else if (key==="home") {
const set=new Set(d.homes||[]);el.checked?set.add(el.dataset.v):set.delete(el.dataset.v);d.homes=[...set];
} else if (key.endsWith(".mode")) d[key.split(".")[0]].mode=el.value;
else if (key.endsWith(".item")) {
const c=key.split(".")[0],set=new Set(d[c].items||[]);
el.checked?set.add(el.dataset.v):set.delete(el.dataset.v);d[c].items=[...set];
}
clearTimeout(this._fltT);
this._fltT=setTimeout(async ()=>{
try {f.preview=await this._ws(WS.FILTERS_PREVIEW,{filters:d});} catch (e) {this._toast(this._errText(e));}
this._render();
},250);
this._render();
}
_setDraft(key,el) {
const f=this._s.schema.find((x)=>x.key===key)||{};
let v=el.type==="checkbox"?el.checked:el.value;
if (f.type==="int") {const n=parseInt(v,10);v=v===""||isNaN(n)?(f.default??null):n;}
if (f.type==="float") {const n=parseFloat(v);v=v===""||!isFinite(n)?(f.default??null):n;}
if (JSON.stringify(v)===JSON.stringify(this._s.settings[key])) delete this._s.draft[key];
else this._s.draft[key]=v;
this._render();
}
async _act(a,el) {
const ds=el.dataset;
const s=this._s;
try {
switch (a) {
case "nav":return this._go(ds.p);
case "menu":return this.dispatchEvent(new Event("hass-toggle-menu",{bubbles:true,composed:true}));
case "reload":return this._init();
case "home":s.home=s.home===ds.v?"":ds.v;s.room="";return this._render();
case "room":s.room=s.room===ds.v?"":ds.v;return this._render();
case "loc":s.loc=s.loc===ds.v?"":ds.v;return this._render();
case "cat":s.cat=s.cat===ds.v?"":ds.v;return this._render();
case "expand":s.expanded.has(ds.did)?s.expanded.delete(ds.did):s.expanded.add(ds.did);return this._render();
case "dev_open":{
if (ds.did&&ds.did!==s.devDid&&s.lazyDraft) s.lazyDraft.device={};
s.devDid=ds.did||"";s.devTab=ds.tab||"";
await this._lazyMod("device");
return this._render();
}
case "dev_close":s.devDid="";s.devTab="";this._closeDlg();return this._render();
case "fav":{
if (!ds.did) return;
this._favs.has(ds.did)?this._favs.delete(ds.did):this._favs.add(ds.did);
lsSet("uh_favs_v1",JSON.stringify([...this._favs]));
this._dtree=null;
return this._render();
}
case "svc":{
if (ds.confirm&&!window.confirm(this.t[ds.confirm])) return;
if (el.classList) el.classList.add("pend");
try {await this._hass.callService(ds.domain,ds.svc,{entity_id:ds.eid});}
finally {if (el.classList) el.classList.remove("pend");}
return;
}
case "bright":{
await this._hass.callService("light","turn_on",{entity_id:ds.eid,brightness_pct:Number(el.value)});
return;
}
case "pathset":{
const path=el.value||null;
await this._ws(WS.PATH_SET,{did:ds.did,path});
const d=(s.devices||[]).find((x)=>x.did===ds.did);
if (d) {d.pinned=path;if (path) d.path=path;}
this._toast(this.t.saved);return;
}
case "wiz_open":s.wiz=this._newWiz();return this._view==="root"?this._render():this._go("root");
case "wiz_close":s.wiz=null;return this._go("hubs");
case "wiz_back":s.wiz.step=Math.max(1,s.wiz.step - 1);s.wiz.confirm="";return this._render();
case "wiz_detect":{
if (!s.wiz.host.trim()) return;
const q={host:s.wiz.host.trim()};if (s.wiz.model.trim()) q.model=s.wiz.model.trim();
s.wiz.det=await this._withBusy("wiz",()=>this._ws(WS.ROOT_DETECT,q));
return this._render();
}
case "wiz_attach":{
const det=s.wiz.det||{};
if (!det.host) return;
await this._withBusy("wiz",()=>this._ws(WS.ROOT_ATTACH,{host:det.host,model:det.model||s.wiz.model||""}));
s.wiz=null;this._toast(this.t.saved);return this._go("hubs");
}
case "wiz_plan":{
s.wiz.plan=await this._withBusy("wiz",()=>this._ws(WS.ROOT_PLAN,{host:s.wiz.det.host,profile:s.wiz.det}));
s.wiz.step=2;return this._render();
}
case "wiz_to_confirm":s.wiz.step=3;s.wiz.result=null;return this._render();
case "wiz_exec":{
const p=s.wiz.plan;
if (!p||s.wiz.confirm!==p.confirm_token) return;
s.wiz.result=await this._withBusy("wiz",()=>this._ws(WS.ROOT_EXECUTE,{plan:p,confirm:s.wiz.confirm}));
return this._render();
}
case "cloud_start":{
const method=ds.method||"qr";
const r=await this._withBusy("cloud",()=>this._ws(WS.CLOUD_START,{method,region:s.cloudRegion||(s.status?.cloud?.region)||"cn"}));
s.cloud={...r,state:"pending",t0:Date.now()};s.oauthCode="";
if (method==="oauth"&&r.url) window.open(r.url,"_blank","noopener");
this._render();this._pollCloud();return;
}
case "cloud_oauth_submit":{
const f=s.cloud,v=(s.oauthCode||"").trim();
if (!f||!v) return;
const r=await this._withBusy("cloud",()=>this._ws(WS.CLOUD_OAUTH_SUBMIT,{flow_id:f.flow_id,code_or_url:v}));
if (r?.state==="done") {clearTimeout(this._pollT);this._pollT=0;s.cloud=r;s.oauthCode="";}
else {s.cloud={...f,...r};}
return this._render();
}
case "cloud_cancel":clearTimeout(this._pollT);this._pollT=0;clearTimeout(this._cloudDoneT);this._cloudDoneT=0;s.cloud=null;s.oauthCode="";return this._render();
case "key_save":{
const mac=ds.mac,v=(s.keyDraft[mac]||"").trim().toLowerCase();
if (!/^[0-9a-f]{32}$/.test(v)) return this._toast(this.t.key_invalid);
const cur=(s.settings&&s.settings.ble_bindkeys)||{};
const r=await this._ws(WS.SETTINGS_SET,{options:{ble_bindkeys:{...cur,[mac]:v}}});
s.settings=(r?.options)||s.settings;delete s.keyDraft[mac];
const d=(s.devices||[]).find((x)=>x.mac===mac);if (d) {d.bindkey="set";d.bindkey_source="manual";}
this._toast(this.t.saved);return;
}
case "gw_ctl":{
const r=await this._ws(WS.GATEWAY_CONTROL,{gateway:ds.host,action:ds.act,dry_run:true});
s.gwCtl={host:ds.host,action:ds.act,plan:r.plan};
return this._render();
}
case "gw_ctl_run":{
const g=s.gwCtl;
if (!g) return;
const r=await this._ws(WS.GATEWAY_CONTROL,{gateway:g.host,action:g.action,dry_run:false,confirm:g.action});
s.gwCtl=null;
this._toast(r.ran?this.t.gw_sent:(r.reason||this.t.error));
return this._render();
}
case "gw_ctl_close":s.gwCtl=null;return this._render();
case "cssh_pwd_vis":s.csshShowPwd=!s.csshShowPwd;return this._render();
case "cssh_probe":{
const c=this._ensureCssh();
if (!c.host.trim()) return;
c.lan_port=Number(c.lan_port||18889);
s.csshProbe=await this._withBusy("cssh",()=>this._ws(WS.CENTRAL_SSH_PROBE,{
host:c.host.trim(),port:Number(c.port)||22,lan_port:c.lan_port,
user:c.user||"root",key_path:c.key_path||"",password:c.password||"",
}));
return this._render();
}
case "cssh_save":{
const c=this._ensureCssh();
if (!c.host.trim()) return;
const r=await this._withBusy("cssh",()=>this._ws(WS.CENTRAL_SSH_SAVE,{
enabled:true,host:c.host.trim(),port:Number(c.port)||22,
lan_port: Number(c.lan_port || 18889),user:c.user||"root",
key_path:c.key_path||"",password:c.password||"",keep_password:!c.password&&!!c.has_password,
mode:c.mode||"ssh_tunnel",plaintext:c.plaintext!==false,
}));
if (r?.central_ssh) s.cssh={...r.central_ssh,lan_port:r.central_ssh.lan_port||18889,password:""};
this._toast(this.t.saved);
return this._loadPage("hubs");
}
case "cssh_clear":{
const r=await this._withBusy("cssh",()=>this._ws(WS.CENTRAL_SSH_CLEAR));
s.csshProbe=null;s.csshAdv=null;s.csshShowPwd=false;
s.cssh=r?.central_ssh?{...r.central_ssh,lan_port:r.central_ssh.lan_port||18889,password:""}:null;
this._toast(this.t.saved);
return this._loadPage("hubs");
}
case "chost_save":{
const ch=s.chost||{},host=String(ch.host||"").trim();
if (!host) return;
const port=parseInt(ch.port,10)||18883;
const r=await this._withBusy("chost",()=>this._ws(WS.CENTRAL_HOST_SAVE,{host,port}));
s.chost={host:"",port:18883};
this._toast(r?.probed_port&&r.probed_port!==port?`${this.t.saved} (:${r.probed_port})`:this.t.saved);
return this._loadPage("hubs");
}
case "chost_clear":{
await this._withBusy("chost",()=>this._ws(WS.CENTRAL_HOST_CLEAR,ds.host?{host:ds.host}:{}));
this._toast(this.t.saved);
return this._loadPage("hubs");
}
case "set_toggle":{
const isZh=ds.key==="zhonghong_enabled";
const raw=ds.key in (s.settings||{})?s.settings[ds.key]:(isZh?s.status?.hubs?.zhonghong?.enabled!==false:false);
const cur=!!raw&&raw!=="off";
const r=await this._ws(WS.SETTINGS_SET,{options:{[ds.key]:isZh?!cur:(cur?"off":"auto")}});
s.settings=r?.options||s.settings;if (isZh) s.zhDraft=null;
this._toast(this.t.saved);
return this._loadPage("hubs");
}
case "zh_save":{
const z=this._zhCfg();
const r=await this._withBusy("zh",()=>this._ws(WS.SETTINGS_SET,{options:{zhonghong_enabled:z.en,zhonghong_host:z.host.trim(),zhonghong_transport:z.tr,zhonghong_port:z.port,zhonghong_gateway_addr:z.gw}}));
s.settings=r?.options||s.settings;s.zhDraft=null;this._toast(this.t.saved);
return this._loadPage("hubs");
}
case "set_default":{
const f=s.schema.find((x)=>x.key===ds.key);
if (f) {if (JSON.stringify(f.default)===JSON.stringify(s.settings[f.key])) delete s.draft[f.key];else s.draft[f.key]=f.default;}
return this._render();
}
case "set_save":{
const r=await this._ws(WS.SETTINGS_SET,{options:s.draft});
s.settings=(r?.options)||{...s.settings,...s.draft};s.draft={};
return this._toast(this.t.saved);
}
case "set_discard":s.draft={};return this._render();
case "dispset":{
const d=(s.devices||[]).find((x)=>x.did===ds.did);
const e=d&&(d.entities||[]).find((x)=>x.key===ds.key);
if (!e) return;
const cur={...(e.display||{})};
if (ds.opt==="binary") cur.binary=el.value;
else if (ds.opt==="dead_zone") cur.dead_zone=Math.max(0,Math.min(5,parseInt(el.value,10)||0));
else if (ds.opt==="reverse") cur.reverse=!!el.checked;
else if (ds.opt==="temp_sensor") cur.temp_sensor=el.value||"";
const r=await this._ws(WS.DISPLAY_SET,{did:ds.did,key:ds.key,options:cur});
e.display=r.display;this._toast(this.t.saved);return this._render();
}
case "spec_refresh":{
const key="spec:"+(ds.did||"");
if (this._busy.has(key)) return;
const r=await this._withBusy(key,()=>this._ws(WS.SPEC_REFRESH,ds.did?{did:ds.did}:{}));
this._toast(`${this.t.spec_refreshed}: ${r.devices}${r.failed?.length?` · ${this.t.error} ${r.failed.length}`:""}`);
return this._loadPage(this._view);
}
case "flt_save":{
const r=await this._ws(WS.FILTERS_SET,{filters:s.flt.draft});
s.flt.saved=r.filters;s.flt.draft=JSON.parse(JSON.stringify(r.filters));s.flt.preview=r.preview;
await this._refreshCore(this._initSeq);
this._toast(this.t.saved);return this._loadPage("import");
}
case "flt_discard":s.flt.draft=JSON.parse(JSON.stringify(s.flt.saved));return this._loadPage("import");
case "log_follow":s.follow=!s.follow;this._render();if (s.follow) this._scrollLogs();return;
case "log_copy":{
const txt=this._filteredLogs().map((l)=>`${l.ts||""} ${l.level} ${l.logger||""} ${l.msg}`).join("\n");
await navigator.clipboard.writeText(txt);return this._toast(this.t.copied);
}
case "log_reload":return this._loadPage("logs");
case "esp_refresh":return this._loadPage("ecosystems");
case "esp_save":{
const d=s.espDraft||{},eco=s.eco?.esphome||{};
s.eco=await this._ws(WS.ESPHOME_ACTION,{
action:"save_config",
enabled:!!(d.enabled??eco.enabled??true),
yaml_dir:d.yaml_dir??eco.yaml_dir??"",
idle_ttl_s:parseInt(d.idle_ttl_s??eco.idle_ttl_s,10)||120,
persistent:!!(d.persistent??eco.persistent??true),
});
s.espDraft=null;this._toast(this.t.saved);return this._render();
}
case "esp_upgrade_core":{
if (this._busy.has("esp_core")) return;
const r=await this._withBusy("esp_core",()=>this._ws(WS.ESPHOME_ACTION,{action:"upgrade_core"}));
if (r?.payload) s.eco=r.payload;
this._toast(this.t.saved);return this._render();
}
case "esp_connect":case "esp_disconnect":case "esp_switch":case "esp_ota_update":{
const id=ds.node,bk="esp:"+ id;
if (this._busy.has(bk)) return;
const args={action:a.slice(4),node_id:id};
if (a==="esp_switch") {args.entity=ds.ent;args.state=ds.next==="1";}
const r=await this._withBusy(bk,()=>this._ws(WS.ESPHOME_ACTION,args));
const list=s.eco?.esphome?.nodes;
if (r?.node&&Array.isArray(list)) {
const i=list.findIndex((n)=>n.node_id===id);
if (i>=0) list[i]={...list[i],...r.node};
s.eco.counts.esphome_connected=list.filter((n)=>n.connected).length;
}
if (a==="esp_ota_update") this._toast(this.t.saved);
return this._render();
}
case "lazy":{
const mod=await this._lazyMod(ds.mod);
return mod.handleAction&&await mod.handleAction({fn:ds.fn,el,ds,panel:this,WS});
}
}
} catch (e) {
this._toast(this._errText(e));
}
}
_newWiz() {return {step:1,host:"",model:"",det:null,plan:null,confirm:"",result:null};}
async _pollCloud() {
clearTimeout(this._pollT);this._pollT=0;
const c=this._s.cloud,seq=this._initSeq;
if (!c||c.state!=="pending") return;
try {
const r=await this._ws(WS.CLOUD_POLL,{flow_id:c.flow_id});
if (this._s.cloud!==c||seq!==this._initSeq) return;
c.state=r.state;c.error=r.error||"";
if (r.state==="done") {clearTimeout(this._cloudDoneT);this._cloudDoneT=setTimeout(()=>{this._cloudDoneT=0;this._loadPage("cloud");},800);}
this._render();
} catch (e) {if (seq!==this._initSeq) return;c.state="error";c.error=String(e.message||e);this._render();}
if (c.state==="pending"&&seq===this._initSeq) this._pollT=setTimeout(()=>this._pollCloud(),2000);
}
_scrollLogs() {
if (this._scrollRaf&&typeof cancelAnimationFrame==="function") cancelAnimationFrame(this._scrollRaf);
this._scrollRaf=requestAnimationFrame(()=>{this._scrollRaf=0;const l=this.shadowRoot.querySelector(".logs");if (l) l.scrollTop=l.scrollHeight;});
}
_render() {
if (this._raf) return;
this._raf=requestAnimationFrame(()=>{this._raf=0;this._paint();});
}
_needLang() {
const lang=this._effLang();
if (langLoaded(lang)||this._langFailed===lang) return false;
if (this._langWait!==lang) {
this._langWait=lang;
loadLang(lang).catch(()=>{this._langFailed=lang;}).then(()=>{this._langWait="";this._lastHtml="";this._render();});
}
return true;
}
_paint() {
if (this._needLang()) return;
const root=this.shadowRoot,t=this.t,s=this._s;
const act=root.activeElement;
const focus=act?.dataset?.bind?{k:act.dataset.bind,a:act.selectionStart,b:act.selectionEnd}:null;
const logEl=root.querySelector(".logs");
const logScroll=logEl?logEl.scrollTop:0;
let body,tree=null;
if (!this._hass) body=this._loading();
else if (s.err&&!s.status) body=`<div class="banner err">${icon("alert-circle-outline")}<div>${esc(t.error)}: ${esc(s.err)} <button class="btn sm" data-a="reload">${t.retry}</button></div></div>`;
else if (this._view==="devices"&&this._devs.length) tree=this._devTree();
else if (!s.status) body=this._loading();
else if (this._view==="devices") tree=this._devTree();
else body=this[`_p_${this._view}`]();
const narrow=this._narrow;
const head=`
<header>${narrow?`<button class="ib" data-a="menu" title="menu" aria-label="menu">${icon("menu",24)}</button>`:""}
${icon("home-automation",26)}<h1>${t.title}</h1><span class="sub">${t.subtitle}</span><span class="sp"></span>
<button class="ib" data-a="reload" title="${t.refresh}" aria-label="${esc(t.refresh)}">${icon("refresh",22)}</button></header>
<nav aria-label="${esc(t.nav_devices)}">${TOP.map(([p,ic])=>`<button class="${s.page===p?"on":""}" ${s.page===p?'aria-current="page"':""} data-a="nav" data-p="${p}">${icon(ic,18)}${t["nav_"+ p]}</button>`).join("")}</nav>
${s.page==="advanced"?`<nav class="subnav" aria-label="${esc(t.nav_advanced)}">${ADV.map(([p,ic])=>`<button class="${s.sub===p?"on":""}" ${s.sub===p?'aria-current="page"':""} data-a="nav" data-p="${p}">${icon(ic,16)}${t["nav_"+ p]}</button>`).join("")}</nav>`:""}
<main>`;
const tail="</main>";
let html=null;
const full=()=>(html===null?(html=head +(tree?tree.h:body)+ tail):html);
if (typeof document!=="undefined") {
if (!this._mount) {
const st=document.createElement("style");st.textContent=CSS;
const m=document.createElement("div");m.className="uh-shell";
const dlg=document.createElement("dialog");
dlg.className="dev-dlg";dlg.setAttribute("closedby","any");dlg.setAttribute("aria-labelledby","uh-dev-title");
const toast=document.createElement("div");
toast.className="toast";toast.setAttribute("role","status");toast.setAttribute("aria-live","polite");toast.hidden=!s.toast;toast.textContent=s.toast||"";
root.replaceChildren(st,m,dlg,toast);
this._mount=m;this._dlg=dlg;this._toastEl=toast;
}
if (!tree&&full()===this._lastHtml) {this._paintDlg();this._snapEidStates();return;}
const shell=tree&&head +"\u0001"+ tail;
if (shell&&this._dtree&&this._lastHtml&&shell===this._shell) {
const main=this._mount.querySelector("main");
const ctx={tpl:this._tpl||(this._tpl=document.createElement("template")),act};
if (main?patchKids(main,this._dtree,tree,ctx):treeSame(this._dtree,tree)) {
this._lastHtml="tree";this._dtree=tree;
this._paintDlg();
this._snapEidStates();
return;
}
}
const wx=window.scrollX||0,wy=window.scrollY||0,sc=[];
for (let n=this;n;n=n.parentElement||(n.getRootNode&&n.getRootNode().host)) if (n.scrollTop) sc.push([n,n.scrollTop]);
this._lastHtml=tree?"tree":full();
this._dtree=tree;this._shell=tree?head +"\u0001"+ tail:"";
this._mount.innerHTML=full();
this._paintDlg();
for (const [n,top] of sc) n.scrollTop=top;
if (wy||wx) window.scrollTo(wx,wy);
} else {
root.innerHTML=`<style>${CSS}</style>${full()}`;
}
this._snapEidStates();
if (focus) {
const el=root.querySelector(`[data-bind="${focus.k}"]`);
if (el) {el.focus({preventScroll:true});try {if (focus.a!=null) el.setSelectionRange(focus.a,focus.b);} catch (e) {}}
} else if (act?.id&&this._dlg?.open) {
const tEl=this._dlg.querySelector(`#${act.id}`);
if (tEl?.focus) tEl.focus({preventScroll:true});
}
const nl=root.querySelector(".logs");
if (nl) nl.scrollTop=s.follow?nl.scrollHeight:logScroll;
}
_paintDlg() {
const dlg=this._dlg,s=this._s,mod=this._mods?.device;
if (!dlg) return;
const dev=s.devDid&&this._devs.find((x)=>x.did===s.devDid);
if (!dev||!mod) {this._closeDlg(true);return;}
try {
if (mod.ensureDeviceStyle) mod.ensureDeviceStyle(this.shadowRoot);
if (mod.initDialog) mod.initDialog(dlg,this);
const dhtml=mod.renderDeviceDialog({
dev,panel:this,esc,icon,sparkline,localityOf,deviceType,deviceIcon,KIND_ICONS,
lang:this._effLang(),tab:s.devTab,draft:s.lazyDraft?.device,busy:this._busy,
});
if ((dlg.open||dlg.hasAttribute?.("open"))&&dhtml===dlg._lastHtml) return;
const act=this.shadowRoot.activeElement;
const focus=act&&(!dlg.contains||dlg.contains(act))&&act.dataset?.bind
?{k:act.dataset.bind,a:act.selectionStart,b:act.selectionEnd}:null;
const body=dlg.querySelector(".dlg-body"),tabs=dlg.querySelector(".dev-tabs");
const bs=body?body.scrollTop:0,ts=tabs?tabs.scrollLeft:0;
dlg._lastHtml=dhtml;dlg.innerHTML=dhtml;
if (!dlg.open) {
if (typeof dlg.showModal==="function") {try {dlg.showModal();} catch (e) {dlg.setAttribute?.("open","");}}
else dlg.setAttribute?.("open","");
}
const nb=dlg.querySelector(".dlg-body"),nt=dlg.querySelector(".dev-tabs");
if (nb&&bs) nb.scrollTop=bs;
if (nt&&ts) nt.scrollLeft=ts;
if (focus&&dlg.querySelectorAll) {
const el=[...dlg.querySelectorAll("[data-bind]")].find((x)=>x.dataset.bind===focus.k);
if (el) {el.focus({preventScroll:true});try {if (focus.a!=null) el.setSelectionRange(focus.a,focus.b);} catch (e) {}}
} else if (act?.id&&dlg.open&&dlg.querySelectorAll) {
const tEl=[...dlg.querySelectorAll("[id]")].find((x)=>x.id===act.id);
if (tEl?.focus) tEl.focus({preventScroll:true});
}
} catch (err) {
this._toast(this._errText(err));
}
}
_stateLabel(st) {
const zh=this._zh,x={waiting_certs:zh?"等待证书":"Waiting for certs",no_hub:zh?"未发现中枢":"No hub",cert_rejected:zh?"证书被拒绝":"Cert rejected"};
return esc(this.t["state_"+ st]||x[st]||st||this.t.unknown);
}
_stateCls(st) {return {connected:"ok",error:"err",cert_rejected:"err",waiting_login:"warn",waiting_certs:"warn",no_hub:"warn",connecting:"warn",searching:"warn"}[st]||"";}
_latCls(ms) {return ms==null||isNaN(ms)?"muted":ms<=25?"ok":ms<=100?"warn":"err";}
_p_paths() {
const t=this.t,s=this._s,st=s.status,devs=this._devs;
const c=st.counts||{};
const n=c.devices??devs.length,on=c.online??devs.filter((d)=>d.online).length;
const off=c.offline??(n - on),ents=c.entities??devs.reduce((a,d)=>a +(d.entities||[]).length,0);
const tiles=[["devices",n,t.devices,""],["check",on,t.online,"ok"],["alert-outline",off,t.offline,off?"err":""],["toggle-switch",ents,t.entities,""]];
const trs=st.transports||[];
const byPath={};
for (const d of devs) {const k=d.path||"-";byPath[k]=(byPath[k]||0)+ 1;}
const order=trs.map((x)=>x.name).filter((x)=>byPath[x]).concat(Object.keys(byPath).filter((k)=>!trs.some((x)=>x.name===k)));
const total=devs.length||1;
const allHist=this._mergedHistory();
const cloud=st.cloud||{};
return `
${!cloud.logged_in?`<div class="banner warn">${icon("cloud-outline")}<div>${t.not_logged_in}. ${t.cloud_fills} <button class="btn sm" data-a="nav" data-p="cloud">${t.cloud_login}</button></div></div>`:""}
<div class="grid g4">${tiles.map(([ic,v,l,cls])=>`<div class="card tile"><div class="ic ${cls}">${icon(ic,24)}</div><div><div class="n num">${v}</div><div class="l">${l}</div></div></div>`).join("")}</div>
<div class="grid g2 mt">
<div class="card"><h2>${icon("lan-connect")}${t.path_health}</h2>
${trs.length?trs.map((x)=>{const errTip=x.last_error&&x.last_error!==x.last_error_type?[x.last_error_type,x.last_error].filter(Boolean).join(": "):(x.last_error_type||x.last_error||"");const errHtml=!x.errors?"":x.connected?` · <span title="${esc(errTip)}">${x.errors} ${t.errors}</span>`:` · <span class="err">${x.errors} ${t.errors}</span>${x.last_error_type?` · <span class="err">${esc(x.last_error_type)}</span>`:""}${x.last_error&&x.last_error!==x.last_error_type?` · ${esc(x.last_error)}`:""}`;return `<div class="row">${icon(KIND_ICONS[x.kind]||"lan-connect",22,"muted")}<div class="name"><b>${esc(this._pathLabel(x.name))}</b><small>${x.devices??0} ${t.devices}${errHtml}</small></div>
${x.kind==="central_mips"?`<button class="btn sm" data-a="nav" data-p="hubs" title="${esc(t.ssh_title)}">${icon("flash",14)}${this._zh?"直连":"SSH"}</button>`:""}<span class="muted">${sparkline(s.hist[x.name],90,28)}</span><span class="num ${this._latCls(x.rtt_ms)}" style="min-width:56px;text-align:right">${fmtMs(x.rtt_ms)} ${t.ms}</span><span class="pill ${this._stateCls(x.state)}"><span class="dot" aria-hidden="true"></span>${this._stateLabel(x.state)}</span></div>`;}).join(""):`<div class="empty">${t.no_path}</div>`}
</div>
<div class="card"><h2>${icon("timer-outline")}${t.latency_trend}<span class="sp"></span><span class="num muted">${fmtMs(allHist[allHist.length - 1])} ${t.ms}</span></h2>
${sparkline(allHist,600,90).replace('width="600"','width="100%"').replace("<svg ",'<svg preserveAspectRatio="none" ')}
<h2 class="mt">${icon("swap-horizontal")}${t.by_path}</h2>
<div class="bar">${order.map((k,i)=>`<i style="width:${(byPath[k]/total)*100}%;background:${k==="-"?"var(--uh-err)":PATH_COLORS[i % PATH_COLORS.length]}" title="${esc(k)}"></i>`).join("")}</div>
<div class="legend">${order.map((k,i)=>`<span><i style="background:${k==="-"?"var(--uh-err)":PATH_COLORS[i % PATH_COLORS.length]}"></i>${esc(k==="-"?t.no_path:this._pathLabel(k))} <b class="num">${byPath[k]}</b></span>`).join("")}</div>
</div></div>
${this._pathList()}`;
}
_homes() {return [...new Set(this._devs.map((d)=>d.home).filter(Boolean))].sort();}
_pathList() {
const t=this.t,s=this._s,list=this._filteredDevices(),homes=this._homes();
return `<div class="card mt"><h2>${icon("swap-horizontal")}${t.dev_paths}<span class="sp"></span>
<button class="btn sm" data-a="spec_refresh" title="${t.spec_refresh_all}" ${this._busy.has("spec:")?"disabled":""}>${icon("refresh",16,this._busy.has("spec:")?"spin":"")}${t.spec_refresh_all}</button></h2>
<div class="toolbar"><div class="search">${icon("magnify")}<input type="search" data-bind="q" placeholder="${t.search}" value="${esc(s.q)}"></div>
${homes.length>1?`<select data-bind="home"><option value="">${this._zh?"全部家庭":"All homes"}</option>${homes.map((h)=>`<option ${s.home===h?"selected":""} value="${esc(h)}">${esc(h)}</option>`).join("")}</select>`:""}
<select data-bind="room"><option value="">${t.all_rooms}</option>${s.rooms.map((r)=>`<option ${s.room===r?"selected":""} value="${esc(r)}">${esc(r)}</option>`).join("")}<option value="-" ${s.room==="-"?"selected":""}>${t.no_room}</option></select>
<select data-bind="online">${[["",t.all_status],["on",t.only_online],["off",t.only_offline]].map(([v,l])=>`<option value="${v}" ${s.online===v?"selected":""}>${l}</option>`).join("")}</select>
<span class="muted num">${list.length} / ${this._devs.length}</span></div>
${list.length?list.map((d)=>this._pathRow(d)).join(""):`<div class="empty">${t.no_devices}</div>`}</div>`;
}
_mergedHistory() {
const s=this._s,trs=s.status?.transports||[];
const w={};for (const d of this._devs) if (d.path) w[d.path]=(w[d.path]||0)+ 1;
const series=trs.filter((x)=>s.hist[x.name]&&s.hist[x.name].length&&w[x.name]);
const len=Math.max(0,...series.map((x)=>s.hist[x.name].length));
const out=[];
for (let i=0;i<len;i++) {
let sum=0,ws=0;
for (const x of series) {const a=s.hist[x.name],v=a[a.length - len + i];if (v!=null) {sum +=v*w[x.name];ws +=w[x.name];}}
out.push(ws?sum/ws:null);
}
return out;
}
_pathLabel(name) {
const tr=(this._s.status?.transports||[]).find((x)=>x.name===name);
if (this._zh&&name) {
const m=String(name).match(/^([^:#]+)(?:([:#])(.+))?$/);
const zh=(m&&PATH_ZH[m[1]])||(tr&&PATH_ZH[tr.kind]);
if (zh) return m&&m[3]?(m[2]==="#"?`${zh} #${m[3]}`:`${zh} · ${m[3]}`):zh;
}
return (tr&&(tr.label||tr.name))||name;
}
_filteredDevices() {
const s=this._s,q=s.q.trim().toLowerCase();
return this._devs.filter((d)=>
(!s.home||(s.home==="-"?!d.home:d.home===s.home))&&
(!s.room||(s.room==="-"?!d.room:d.room===s.room))&&
(!s.online||(s.online==="on"?d.online:!d.online))&&
(!s.loc||(s.loc==="off"?!d.online:localityOf(d)===s.loc))&&
(!s.cat||(d.category||deviceType(d))===s.cat)&&
(!q||[d.name,d.model,d.did,d.room,d.home,d.ip,d.path].some((v)=>v&&String(v).toLowerCase().includes(q))))
.sort((a,b)=>(b.online?1:0)-(a.online?1:0)||String(a.home||"~").localeCompare(String(b.home||"~"))||String(a.room||"~").localeCompare(String(b.room||"~"))||String(a.name).localeCompare(String(b.name)));
}
_devRank(d) {
if (!d.online) return [2,99,String(d.name||d.did)];
const tp=deviceType(d);
const ctrl={light:0,switch:1,plug:2,climate:3,fan:4,humidifier:5,cover:6,lock:7,vacuum:8,media_player:9,button:10};
if (tp in ctrl) return [0,ctrl[tp],String(d.name||d.did)];
const sens={sensor:0,binary_sensor:1,event:2,camera:3,gateway:4,other:5};
return [1,sens[tp]??6,String(d.name||d.did)];
}
_p_devices() {return this._devTree().h;}
_devTree() {
const t=this.t,s=this._s,all=this._devs,list=this._filteredDevices(),cloud=(s.status?.cloud)||{};
const homes=this._homes();
const scoped=homes.length>1&&s.home?all.filter((d)=>s.home==="-"?!d.home:d.home===s.home):all;
const byRank=(a,b)=>{const ra=this._devRank(a),rb=this._devRank(b);return ra[0]- rb[0]||ra[1]- rb[1]||ra[2].localeCompare(rb[2],"zh-CN");};
const groups=new Map();
for (const d of list) {
const k=homes.length>1&&!s.home?(d.home?(d.room?`${d.home} · ${d.room}`:d.home):(d.room||"")):(d.room||"");
if (!groups.has(k)) groups.set(k,[]);
groups.get(k).push(d);
}
for (const arr of groups.values()) arr.sort(byRank);
const keys=[...groups.keys()].sort((x,y)=>(x==="")-(y==="")||x.localeCompare(y));
const rooms=s.rooms.filter((r)=>scoped.some((d)=>d.room===r));
const cats=[...new Set(scoped.map((d)=>d.category||deviceType(d)).filter(Boolean))].sort();
const nLoc=scoped.filter((d)=>localityOf(d)==="local").length;
const nCld=scoped.filter((d)=>localityOf(d)==="cloud").length;
const nOff=scoped.filter((d)=>!d.online).length;
const scenes=[],hst=!s.room&&!s.q&&this._hass?.states;
if (hst) {
for (const k of Object.keys(hst).sort()) {
if (k.startsWith("scene.")&&hst[k]?.state!=="unavailable") {
scenes.push([k,(hst[k].attributes?.friendly_name)||k.slice(6)]);
if (scenes.length>=12) break;
}
}
}
const chip=(act,cur,v,lbl,n)=>`<button class="chip ${cur===v?"on":""}" aria-pressed="${cur===v}" data-a="${act}" data-v="${esc(v)}">${esc(lbl)}${n!=null?` <span class="num">${n}</span>`:""}</button>`;
const searchBox=(v)=>`<div class="search">${icon("magnify")}<input type="search" data-bind="q" placeholder="${t.search_simple}" value="${v}" aria-label="${esc(t.search_simple)}"></div>`;
const search=leaf("search",searchBox(esc(s.q)),searchBox(""));
search.apply=(el)=>{const i=el.querySelector("input");if (i&&i.value!==s.q) i.value=s.q;};
const blocks=[
leaf("banner",!cloud.logged_in&&!all.length?`<div class="banner warn">${icon("qrcode")}<div>${t.setup_hint} <button class="btn sm" data-a="nav" data-p="cloud">${t.cloud_login}</button></div></div>`:""),
group("toolbar",'<div class="toolbar">',[search,leaf("pills",scoped.length?`<div class="loc-pills">${chip("loc",s.loc,"",t.loc_all,scoped.length)}${chip("loc",s.loc,"local",t.loc_local,nLoc)}${nCld?chip("loc",s.loc,"cloud",t.loc_cloud,nCld):""}${nOff?chip("loc",s.loc,"off",t.offline,nOff):""}</div>`:"")],"</div>","\n"),
leaf("homes",homes.length>1?`<div class="chips rooms">${chip("home",s.home,"",this._zh?"全部家庭":"All homes",all.length)}${homes.map((h)=>chip("home",s.home,h,h,all.filter((d)=>d.home===h).length)).join("")}${all.some((d)=>!d.home)?chip("home",s.home,"-",this._zh?"未归属":"Unassigned",all.filter((d)=>!d.home).length):""}</div>`:""),
leaf("rooms",rooms.length>1?`<div class="chips rooms">${chip("room",s.room,"",t.all_rooms)}${rooms.map((r)=>chip("room",s.room,r,r)).join("")}${scoped.some((d)=>!d.room)?chip("room",s.room,"-",t.no_room):""}</div>`:""),
leaf("cats",cats.length>1?`<div class="chips rooms">${chip("cat",s.cat,"",t.loc_all)}${cats.map((c)=>chip("cat",s.cat,c,t["type_"+ c]||c)).join("")}</div>`:""),
leaf("scenes",scenes.length?`<div class="chips scenes">${scenes.map(([eid,nm])=>`<button type="button" class="chip scene" data-a="svc" data-domain="scene" data-svc="turn_on" data-eid="${esc(eid)}">${icon("play",14)}${esc(nm)}</button>`).join("")}</div>`:""),
];
if (!s.room&&!s.q&&this._favs.size) {
const favs=list.filter((d)=>this._favs.has(d.did)).sort(byRank);
if (favs.length) {
blocks.push(group("fav",'<section class="room fav-room">',[
leaf("head",`<h2>${icon("radiobox-marked",16)}${this._zh?"常用":"Favorites"}<span class="pill num">${favs.length}</span></h2>`),
group("grid",'<div class="grid gd devs">',favs.map((d)=>leaf(d.did,this._devCard(d))),"</div>","",true),
],"</section>","\n"));
}
}
if (list.length) {
for (const k of keys) {
blocks.push(group(`sec:${k}`,'<section class="room">',[
leaf("head",`<h2>${esc(k||t.no_room)}<span class="pill num">${groups.get(k).length}</span></h2>`),
group("grid",'<div class="grid gd">',groups.get(k).map((d)=>leaf(d.did,this._devCard(d))),"</div>","",true),
],"</section>","\n"));
}
} else blocks.push(leaf("empty",`<div class="empty">${icon("devices",48)}<p>${t.no_devices}</p></div>`));
return group("root","",blocks,"","\n");
}
_p_import() {
const t=this.t,f=this._s.flt;
if (!f) return this._loading();
const d=f.draft,ch=f.choices||{},pv=f.preview||{};
const dirty=JSON.stringify(d)!==JSON.stringify(f.saved);
const chip=(bind,v,label,on)=>`<label class="${on?"on":""}"><input type="checkbox" data-bind="${bind}" data-v="${esc(v)}" ${on?"checked":""}>${esc(label)}</label>`;
const homes=ch.homes||[],selHomes=new Set(d.homes||[]),allDevs=ch.devices||[];
const hasHome=allDevs.some((x)=>x.home);
const scoped=selHomes.size&&hasHome?allDevs.filter((x)=>!x.home||selHomes.has(x.home)):allDevs;
const countMap=(key)=>{
const m=new Map();
for (const x of scoped) if (x[key]) m.set(x[key],(m.get(x[key])||0)+ 1);
return [...m.entries()].sort((a,b)=>a[0].localeCompare(b[0])).map(([value,count])=>({value,count}));
};
const cat=(c)=>{
const sel=new Set(d[c].items||[]);
let opts;
if (c==="devices") {
const devs=selHomes.size&&hasHome?allDevs.filter((x)=>!x.home||selHomes.has(x.home)||sel.has(x.did)):allDevs;
const seen=new Set(devs.map((x)=>x.did));
opts=devs.map((x)=>({value:x.did,label:`${x.name}${x.room?" · "+ x.room:""}${homes.length>1&&x.home?` [${x.home}]`:""}`}))
.concat([...sel].filter((id)=>!seen.has(id)).map((id)=>({value:id,label:id})));
} else {
const base=selHomes.size&&hasHome?countMap(c==="rooms"?"room":c==="models"?"model":"connection"):(ch[c]||[]);
const seen=new Set(base.map((x)=>x.value));
opts=base.concat([...sel].filter((v)=>!seen.has(v)).map((v)=>({value:v,count:0})))
.map((x)=>({value:x.value,label:`${c==="connection"?(t["conn_"+ x.value]||x.value):x.value} (${x.count})`}));
}
return `<div class="set" style="grid-template-columns:1fr"><div><b>${t["flt_"+ c]}</b>
<select data-bind="flt.${c}.mode" style="margin-left:8px"><option value="exclude" ${d[c].mode==="exclude"?"selected":""}>${t.flt_exclude}</option><option value="include" ${d[c].mode==="include"?"selected":""}>${t.flt_include}</option></select></div>
<div class="chips">${opts.length?opts.map((o)=>chip(`flt.${c}.item`,o.value,o.label,sel.has(o.value))).join(""):`<span class="muted">–</span>`}</div></div>`;
};
return `<div class="banner">${icon("information-outline")}<div>${t.flt_hint}</div></div>
<div class="card"><h2>${icon("home-automation")}${t.flt_homes}</h2><div class="chips">${homes.length?homes.map((h)=>chip("flt.home",h.value,`${h.value} (${h.count})`,(d.homes||[]).includes(h.value))).join(""):`<span class="muted">${t.flt_no_homes}</span>`}</div>
<small class="muted">${t.flt_homes_hint}</small></div>
<div class="card mt"><h2>${icon("tune")}${t.flt_title}<span class="sp"></span>
<label class="muted" style="font-size:13px">${t.flt_logic} <select data-bind="flt.logic"><option value="or" ${d.logic==="or"?"selected":""}>${t.flt_or}</option><option value="and" ${d.logic==="and"?"selected":""}>${t.flt_and}</option></select></label></h2>
${FILTER_CATS.map(cat).join("")}</div>
<div class="card mt acts" style="position:sticky;bottom:12px">
<span class="num"><b>${pv.included??"–"}</b> / ${pv.total??"–"} ${t.flt_match}</span><span class="sp"></span>
${dirty?`<span class="dirty">● ${t.changed}</span><button class="btn" data-a="flt_discard">${t.cancel}</button>`:""}
<button class="btn pri" data-a="flt_save" ${dirty?"":"disabled"}>${t.save}</button></div>`;
}
_entState(e) {
const hs=e.entity_id&&this._hass.states&&this._hass.states[e.entity_id];
return hs||{state:e.state??"unknown",attributes:e.attributes||{}};
}
_hkTone(d,type) {
const s=(d.name||"")+(d.model||"");
if (/smoke|flood|magnet|occupy|门|烟|浸水|存在/.test(s)||type==="lock"||type==="camera") return "hk-sec";
if (type==="light"||(type==="switch"&&/灯|strip|lamp|走廊\d|筒灯/i.test(s))) return "hk-light";
if (type==="climate"||type==="fan"||type==="humidifier"||/waterpuri|derh|除湿|凉霸|净水/.test(s)) return "hk-clim";
if (["switch","plug","cover","vacuum","media_player","button"].includes(type)) return "hk-sw";
return "hk-sens";
}
_devCard(d) {
const t=this.t,p=primaryEntity(d),type=deviceType(d),tone=this._hkTone(d,type),zh=this._zh;
const st=p?this._entState(p):{state:"unknown",attributes:{}};
const a=st.attributes||{};
const active=["on","open","opening","cleaning","heat","cool","auto","dry","fan_only","unlocked","playing"].includes(st.state);
const stateTxt=this._stateText(p,st,d.online,d);
const rightCtl=d.online&&p?this._rightControl(p,st):"";
const br=d.online&&p&&p.platform==="light"&&st.state==="on"&&a.brightness!=null
?Math.round((a.brightness/255)*100):null;
const specHoverLink=d.spec_url&&/^https:\/\/home\.miot-spec\.com\//.test(d.spec_url)
?`<a class="speclnk" href="${esc(d.spec_url)}" target="_blank" rel="noopener noreferrer" title="Spec · home.miot-spec.com">↗</a>`:"";
let subLabel=/\.router\.|minet/.test((d.model||"").toLowerCase())?(zh?"路由器":"Router"):(t["type_"+ type]||type);
if (d.online&&p) {
if (p.platform==="vacuum"&&a.battery_level!=null) subLabel +=` · ${a.battery_level}%`;
else if (p.platform==="cover"&&a.current_position!=null) subLabel +=` · ${a.current_position}%`;
else if (p.platform==="climate"&&!["off","unavailable","unknown"].includes(st.state)&&a.temperature!=null) subLabel +=` · ${Math.round(a.temperature)}°`;
}
const subBody=br!=null
?`${this._badge(d)}<input class="br" type="range" min="1" max="100" value="${br}" data-ch="bright" data-eid="${esc(p.entity_id||"")}" aria-label="${esc(t.brightness)}" title="${esc(t.brightness)} ${br}%"><span class="num">${br}%</span>${specHoverLink}`
:`<span>${d.online?esc(subLabel):`<span class="err">${esc(t.offline)}</span>`}</span>${this._badge(d)}${specHoverLink}`;
return `<article class="card dev ${tone} ${d.online?(active?"lit":""):"off"}" data-a="dev_open" data-did="${esc(d.did)}">
<div class="top"><div class="di ${tone} ${active&&d.online?"act":""}">${icon(deviceIcon(d,active&&d.online),20)}</div>
<div class="t"><b title="${esc(d.name)}">${esc(d.name||d.did)}</b><div class="sub">${subBody}</div></div>
${stateTxt?`<span class="st">${stateTxt}</span>`:""}${rightCtl}<button type="button" class="dev-more" data-a="dev_open" data-did="${esc(d.did)}" data-tab="settings" title="${esc(t.nav_settings)}" aria-label="${esc(t.nav_settings)}">⋯</button></div>
</article>`;
}
_badge(d) {
const t=this.t,loc=localityOf(d);
return `<span class="badge ${loc}" title="${esc(this._why(d))}">${t["loc_"+ loc]}</span>`;
}
_why(d) {
const t=this.t,b=d.badge||{},path=d.path?this._pathLabel(d.path):"";
const code=b.code||(!d.path?"no_path":d.pinned?"pinned":"best");
let why=b.why||(t["why_"+ code]||"").replace("{p}",path).replace("{ms}",fmtMs(d.p50_ms));
if (b.why&&path) why=`${path}: ${why}`;
const order=(b.order?.length?b.order:d.path?[d.path,...(d.fallbacks||[])]:[]).map((n)=>this._pathLabel(n));
return order.length>1?`${why}\n${t.why_order}: ${order.join(" → ")}`:why;
}
_pathRow(d) {
const t=this.t,open=this._s.expanded.has(d.did);
return `<div class="row prow"><button class="ib" data-a="expand" data-did="${esc(d.did)}" aria-expanded="${open}" aria-label="${esc(open?t.less:t.more)}" title="${open?t.less:t.more}">${icon(open?"chevron-up":"chevron-down",18)}</button>
${icon(deviceIcon(d),20,"muted")}<div class="name"><b>${esc(d.name||d.did)}</b><small>${esc(d.room||t.no_room)} · ${specLink(d)}</small></div>
${d.path?`<span class="pill ${d.circuit==="open"?"err":d.pinned?"pri":""}">${icon(KIND_ICONS[d.kind]||"lan-connect",14)}${esc(this._pathLabel(d.path))} · <span class="num">${fmtMs(d.p50_ms)} ${t.ms}</span>${d.pinned?` · ${t.path_pinned}`:""}</span>`:`<span class="pill err">${t.no_path}</span>`}
${this._badge(d)}<button type="button" class="ib" data-a="dev_open" data-did="${esc(d.did)}" title="${esc(t.nav_settings)}" aria-label="${esc(t.nav_settings)}">${icon("tune",17)}</button></div>${open?`<div class="pdet">${this._devDetail(d)}</div>`:""}`;
}
_stateText(e,st,online=true,dev=null) {
if (!e||!online) return "";
const a=st.attributes||{},zh=this._zh,raw=st.state;
if (raw==="unknown"||raw==="unavailable") {
const b=dev&&(e.platform==="event"||/\.remote\./.test(dev.model||""))&&(dev.entities||[]).find((x)=>x.device_class==="battery"&&x.entity_id);
const bs=b&&this._entState(b);
return bs&&!isNaN(Number(bs.state))?`<small class="muted">${esc(bs.state)}%</small>`:"";
}
if (e.platform==="sensor") {
const val=zh?String(raw).replace(/^No Faults$/i,"正常").replace(/^otaing$/i,"升级中").replace(/\b(\d+)\s*Minutes?\b/gi,"$1分"):raw;
const h=dev&&e.device_class==="temperature"&&(dev.entities||[]).find((x)=>x.device_class==="humidity");
const hs=h&&this._entState(h);
const hum=hs&&!isNaN(Number(hs.state))?` <small class="muted">· ${esc(hs.state)}%</small>`:"";
const u=a.unit_of_measurement||e.unit||(zh&&/\.router\.|minet/.test((dev&&dev.model)||"")&&/连接设备/.test(e.name||"")?"台":"");
return `${esc(val)}${u?` <small class="muted">${esc(u)}</small>`:""}${hum}`;
}
if (e.platform==="binary_sensor") {
if (zh) {
const k=`${e.device_class||""} ${(dev&&dev.name)||""}`,on=raw==="on";
const pair=/presence|occupancy|motion|存在|人体/.test(k)?["ok","有人","muted","无人"]
:/door|window|门|窗/.test(k)?["warn","打开","muted","关闭"]
:/moisture|smoke|flood|浸水|烟/.test(k)?["err","告警","ok","正常"]:null;
if (pair) return `<span class="${pair[on?0:2]}">${pair[on?1:3]}</span>`;
}
return raw==="on"?`<span class="warn">${icon("alert-outline",18)}</span>`:`<span class="muted">${icon("check",18)}</span>`;
}
return e.platform==="climate"&&a.current_temperature!=null?`${esc(a.current_temperature)}°`:"";
}
_rightControl(e,st) {
const t=this.t,eid=esc(e.entity_id||""),dis=e.entity_id?"":"disabled";
if (["light","switch","fan","humidifier","media_player","climate"].includes(e.platform)) {
const on=st.state!=="off"&&st.state!=="unavailable"&&st.state!=="unknown";
return `<button class="tog ${on?"on":""}" ${dis} aria-pressed="${on}" title="${on?t.turn_off:t.turn_on}" data-a="svc" data-domain="${e.platform}" data-svc="${on?"turn_off":"turn_on"}" data-eid="${eid}"></button>`;
}
const ib=(domain,s,label,ic,extra="")=>`<button type="button" class="icb" ${dis} title="${esc(label)}" aria-label="${esc(label)}" data-a="svc" data-domain="${domain}" data-svc="${s}" data-eid="${eid}" ${extra}>${icon(ic,15)}</button>`;
switch (e.platform) {
case "cover":return `<div class="icbs">${ib("cover","open_cover",t.open,"arrow-up")}${ib("cover","stop_cover",t.stop,"stop")}${ib("cover","close_cover",t.close_cover,"arrow-down")}</div>`;
case "vacuum":return `<div class="icbs">${ib("vacuum","start",t.start,"play")}${ib("vacuum","pause",t.pause,"pause")}${ib("vacuum","return_to_base",t.dock,"home-import-outline")}</div>`;
case "lock":return st.state==="locked"?ib("lock","unlock",t.unlock,"lock-open-variant",'data-confirm="confirm_unlock"'):ib("lock","lock",t.lock,"lock");
case "button":return ib("button","press",t.press,"gesture-tap-button");
default:return "";
}
}
_devDetail(d) {
const t=this.t,paths=d.paths||[];
const opts=[`<option value="">${t.path_auto}</option>`].concat(paths.map((p)=>`<option value="${esc(p.name)}" ${d.pinned===p.name?"selected":""} ${p.available===false?"disabled":""}>${esc(this._pathLabel(p.name))} · ${fmtMs(p.p50_ms)} ${t.ms}</option>`));
return `<div class="x"><div class="kv"><span>DID</span><span><code>${esc(d.did)}</code></span><span>${t.model}</span><span>${specLink(d)}</span>
<span>${t.protocol}</span><span>${esc(t["conn_"+ d.protocol]||d.protocol||"–")}${d.ip?` · <code>${esc(d.ip)}</code>`:""}</span>
<span>${t.latency}</span><span class="num">p50 ${fmtMs(d.p50_ms)} · p95 ${fmtMs(d.p95_ms)} ${t.ms}${d.circuit==="open"?` · <span class="err">${t.circuit_open}</span>`:""}</span></div>
<label class="muted" style="display:grid;gap:4px">${t.switch_path}<select data-ch="pathset" data-did="${esc(d.did)}">${opts.join("")}</select></label>
<div class="acts"><button class="btn sm" data-a="spec_refresh" data-did="${esc(d.did)}" ${this._busy.has("spec:"+ d.did)?"disabled":""}>${icon("refresh",16,this._busy.has("spec:"+ d.did)?"spin":"")}${t.spec_refresh}</button><button class="btn sm" data-a="dev_open" data-did="${esc(d.did)}">${icon("tune",16)}${t.nav_settings}</button></div>
</div>`;
}
_chLabel(ch) {
const t=this.t;
return ch==="ssh_tunnel"?t.ch_ssh_tunnel:ch==="lan_direct"?t.ch_lan_direct:t.ch_mtls;
}
_p_hubs() {
const t=this.t,s=this._s,zh=this._zh,h=s.status?.hubs||{},xh=h.xiaomihub||{},so=s.settings||{};
const hubRow=(ic,name,sub,st,right="")=>`<div class="row">${icon(ic,22,"muted")}<div class="name"><b>${esc(name)}</b><small>${sub}</small></div>${right}<span class="pill ${this._stateCls(st)}"><span class="dot" aria-hidden="true"></span>${this._stateLabel(st)}</span></div>`;
const isOn=(v)=>!!v&&v!=="off";
const togKey=(key)=>key in so?`<button class="tog ${isOn(so[key])?"on":""}" aria-pressed="${isOn(so[key])}" data-a="set_toggle" data-key="${key}" title="${t.enabled}"></button>`:"";
const rttDev=(r)=>`${r.rtt_ms!=null?` · <span class="num ${this._latCls(r.rtt_ms)}">${fmtMs(r.rtt_ms)} ${t.ms}</span>`:""}${r.devices!=null?` · ${r.devices} ${t.devices}`:""}`;
const cen=h.central||[],chosts=h.central_hosts||[];
const needCerts=cen.some((c)=>c.state==="waiting_certs"||(chosts.length&&!c.cert_expires))||(chosts.length&&!cen.some((c)=>c.cert_expires));
return `<div class="banner">${icon("information-outline")}<div>${t.hubs_hint}</div></div>
<div class="grid g2">
<div class="card"><h2>${icon("home-import-outline")}${t.hubs_xiaomihub}</h2>
${hubRow("home-import-outline",xh.name||"xiaomihub",xh.found?`${t.hub_host}: <code>${esc(xh.host)}</code>${xh.channel?` · <span class="pill pri">${esc(xh.channel)}</span>`:""}${rttDev(xh)}`:t.hub_not_found,xh.state||"idle",togKey("xiaomihub_enabled"))}
</div>
<div class="card"><h2>${icon("hub")}${t.hubs_central}</h2>
${cen.length?cen.map((c)=>hubRow("hub",c.name||c.did||c.host,`${t.hub_host}: <code>${esc(c.host)}</code>${c.channel?` · <span class="pill pri">${esc(this._chLabel(c.channel))}</span>`:""}${rttDev(c)}${c.cert_expires?` · ${t.cert_expires} ${esc(new Date(c.cert_expires*1000).toLocaleDateString())}`:""}`,c.state)).join("")+`<div style="margin-top:6px">${togKey("central_enabled")}</div>`:`<div class="empty" style="padding:20px">${t.hub_not_found}</div>`}
${needCerts?`<div class="banner warn" style="margin:10px 0 0">${icon("shield-key-outline")}<div>${zh?"需要中枢证书，请前往云账号完成「OAuth 登录」以自动获取。":"Central hub certificate needed. Complete OAuth login on the Cloud page."} <button class="btn sm" data-a="nav" data-p="cloud">${esc(t.cloud_oauth)}</button></div></div>`:""}
${chosts.length?`<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">${chosts.map((x)=>`<span class="pill"><code>${esc(x.host)}:${esc(x.port)}</code> <button class="ib" data-a="chost_clear" data-host="${esc(x.host)}" title="${t.close}">${icon("close",14)}</button></span>`).join("")}</div>`:""}
<details class="sub-card" style="margin-top:10px"><summary><span>${esc(t.central_add_ip)}</span><span class="sp"></span>${icon("chevron-down",16,"chev")}</summary><div class="sub-card-body"><div style="display:flex;gap:8px;flex-wrap:wrap"><input style="flex:2;min-width:140px" data-bind="chost.host" data-enter="chost_save" value="${esc(s.chost?.host||"")}" placeholder="10.0.0.1" inputmode="decimal"><input style="flex:1;min-width:80px" data-bind="chost.port" data-enter="chost_save" value="${esc(s.chost?.port??18883)}" placeholder="18883" inputmode="numeric"><button class="btn pri sm" data-a="chost_save" ${this._busy.has("chost")?"disabled":""}>${t.save}</button></div><small class="muted">${zh?"8883 = 独立中枢小黑盒 · 18883 = 路由器中枢，保存时自动探测":"8883 = standalone hub · 18883 = router hub, auto-probed on save"}</small></div></details>
</div></div>
${this._centralSshCard(h)}
<div class="card mt"><h2>${icon("router-wireless")}${t.hubs_gateways}<span class="sp"></span><button class="btn pri sm" data-a="nav" data-p="root">${icon("plus",16)}${t.add_gateway}</button></h2>
${(h.gateways||[]).length?h.gateways.map((g)=>hubRow("router-wireless",g.name||g.model||g.host,`<code>${esc(g.host)}</code> · ${esc(g.model||"")} · ${g.rooted?`<span class="ok">${t.rooted}</span>`:t.not_rooted}${g.devices!=null?` · ${g.devices} ${t.devices}`:""}`,g.state,g.rooted?`<span class="acts" style="gap:4px">${["pair","force_pair","parent_scan"].map((a)=>`<button class="btn sm" data-a="gw_ctl" data-host="${esc(g.host)}" data-act="${a}">${t["gw_"+ a]}</button>`).join("")}</span>`:"")).join(""):`<div class="empty" style="padding:20px">${icon("router-wireless",36)}<p>${t.hub_not_found}</p></div>`}
${s.gwCtl?`<div class="banner" style="margin-top:12px;align-items:flex-start">${icon("information-outline")}<div style="flex:1"><b>${esc(s.gwCtl.host)} · ${esc(t["gw_"+ s.gwCtl.action]||s.gwCtl.action)}</b>${s.gwCtl.plan?.warning?`<p class="muted" style="margin:4px 0">${esc(s.gwCtl.plan.warning)}</p>`:""}<ul style="margin:6px 0;padding-left:18px">${(s.gwCtl.plan?.steps||[]).map((st)=>`<li>${esc(st.summary)}</li>`).join("")}</ul><div class="acts" style="margin-top:8px"><button class="btn pri sm" data-a="gw_ctl_run">${t.gw_confirm_run}</button><button class="btn sm" data-a="gw_ctl_close">${t.cancel}</button></div></div></div>`:""}
</div>
${(h.aqara||[]).length?`<div class="card mt"><h2>${icon("router-wireless")}Aqara</h2>${h.aqara.map((a)=>hubRow("router-wireless",a.name||a.model||a.host,`<code>${esc(a.host)}</code> · ${esc(a.model||"")} · ${esc(a.source)}${a.paths.length?` · ${esc(a.paths.join(", "))}`:` · ${esc(a.needs==="root"?t.not_rooted:"cloud")}`}`,a.running?"connected":"idle")).join("")}</div>`:""}
${this._zhonghongCard()}`;
}
_zhCfg() {
const s=this._s,hz=s.status?.hubs?.zhonghong||{},so=s.settings||{},d=s.zhDraft||{},g=(k,v)=>d[k]??hz[k]??so["zhonghong_"+ k]??v;
return {hz,en:g("enabled",true)!==false,saved:String(hz.host??so.zhonghong_host??""),host:String(g("host","")),tr:g("transport","udp"),port:Math.max(0,parseInt(g("port",0),10)||0),gw:Math.max(0,parseInt(g("gateway_addr",0),10)||0)};
}
_fld(l,b,x="") {return `<label class="field${x}"><span>${l}</span>${b}</label>`;}
_zhonghongCard() {
const t=this.t,zh=this._zh,z=this._zhCfg(),hz=z.hz,busy=this._busy.has("zh");
const zt=(this._s.status?.transports||[]).find((x)=>String(x.name||"").startsWith("zhonghong:"));
const ep=z.port||(z.tr===(hz.transport||"udp")&&hz.eff_port)||(z.tr==="tcp"?9999:43708),raw=hz.state||zt?.state||"connecting";
const conn=z.en&&!!(hz.connected||hz.state==="connected"||zt?.state==="connected"),rtt=hz.rtt_ms??zt?.rtt_ms,units=hz.units??zt?.devices;
const [cls,txt]=!z.en?["",esc(zh?"已禁用":t.state_disabled)]:!z.saved?["",esc(zh?"未配置":"Unconfigured")]:conn?["ok",esc(t.state_connected)]:[this._stateCls(raw),this._stateLabel(raw)];
return `<article class="card mt"><h2>${icon("air-conditioner")}${zh?"中弘/中宏中央空调网关":"ZhongHong VRF Gateway"}<span class="sp"></span><span class="pill"><code>${z.tr==="tcp"?"TCP":"UDP"} :${ep}</code></span>${rtt!=null?`<span class="pill num ${this._latCls(rtt)}">${fmtMs(rtt)} ${t.ms}</span>`:""}${units?`<span class="pill num">${units} ${t.devices}</span>`:""}<span class="pill ${cls}"><span class="dot"></span>${txt}</span><button class="tog ${z.en?"on":""}" aria-pressed="${z.en}" data-a="set_toggle" data-key="zhonghong_enabled" title="${t.enabled}"></button></h2><div class="form-grid">${this._fld(esc(t.hub_host),`<input data-bind="zh.host" data-enter="zh_save" value="${esc(z.host)}" placeholder="10.0.0.9">`)}${this._fld(esc(t.protocol),`<select data-bind="zh.transport"><option value="udp" ${z.tr==="udp"?"selected":""}>UDP :43708</option><option value="tcp" ${z.tr==="tcp"?"selected":""}>TCP :9999</option></select>`)}${this._fld(zh?"端口 (0 = 默认)":"Port (0 = default)",`<input type="number" min="0" max="65535" data-bind="zh.port" value="${z.port}">`)}${this._fld(zh?"网关编号 (0 = 自动)":"Gateway (0 = auto)",`<input type="number" min="0" max="255" data-bind="zh.gateway_addr" value="${z.gw}">`)}</div><div class="card-foot"><span class="sp"></span><button class="btn pri sm" data-a="zh_save" ${busy?"disabled":""}>${busy?icon("refresh",16,"spin"):""}${esc(t.save)}</button></div></article>`;
}
_centralSshCard(h) {
const t=this.t,s=this._s,c=this._ensureCssh(),busy=this._busy.has("cssh"),pr=s.csshProbe,saved=h?.central_ssh||{};
const spin=busy?icon("refresh",16,"spin"):"",hostOk=!!String(c.host||"").trim();
const advOpen=s.csshAdv??(c.mode!=="lan_direct"||!saved.enabled),activePort=saved.mode==="lan_direct"?(saved.lan_port||18889):(saved.port||22);
const noA='autocorrect="off" autocapitalize="none" spellcheck="false"';
return `<article class="card mt"><h2>${icon("flash")}${esc(t.ssh_title)}<span class="sp"></span>
${saved.enabled?`<span class="pill ok"><span class="dot"></span>${esc(this._chLabel(saved.mode))}</span>`:`<span class="pill"><span class="dot"></span>${esc(t.state_disabled)}</span>`}
${saved.host?`<span class="pill"><code>${esc(saved.host)}:${esc(activePort)}</code></span>`:""}</h2>
<p class="muted" style="margin:0 0 14px;font-size:13px">${esc(t.ssh_hint)}</p>
<fieldset class="mode-fs"><legend>${esc(t.ssh_mode)}</legend><div class="mode-grid">
<label class="mode-card"><input type="radio" name="cssh-mode" data-bind="cssh.mode" value="lan_direct" ${c.mode==="lan_direct"?"checked":""}><div class="mc-body"><b>${esc(t.ch_lan_direct)}<span class="pill pri">${esc(t.ssh_rec)}</span></b><small>${esc(t.ssh_mode_direct)}</small></div></label>
<label class="mode-card"><input type="radio" name="cssh-mode" data-bind="cssh.mode" value="ssh_tunnel" ${c.mode!=="lan_direct"?"checked":""}><div class="mc-body"><b>${esc(t.ch_ssh_tunnel)}</b><small>${esc(t.ssh_mode_tunnel)}</small></div></label>
</div></fieldset>
<fieldset class="fg-fs"><legend>${esc(t.ssh_target)}</legend><div class="form-grid">
${this._fld(esc(t.hub_host),`<input data-bind="cssh.host" data-enter="cssh_probe" value="${esc(c.host)}" placeholder="10.0.0.1" autocomplete="off" ${noA} inputmode="decimal">`," span2")}
${this._fld(esc(t.ssh_lan_port),`<input type="text" inputmode="numeric" pattern="[0-9]*" data-bind="cssh.lan_port" value="${esc(c.lan_port??18889)}" placeholder="18889">`)}
${this._fld(esc(t.ssh_port),`<input type="text" inputmode="numeric" pattern="[0-9]*" data-bind="cssh.port" value="${esc(c.port??22)}" placeholder="22">`)}
</div></fieldset>
<details class="sub-card" data-bind="cssh.adv" ${advOpen?"open":""}>
<summary>${icon("shield-key-outline",16)}<span>${esc(t.ssh_adv)}</span>${c.has_password?`<span class="pill ok">${esc(t.ssh_pwd_saved)}</span>`:""}<span class="sp"></span>${icon("chevron-down",18,"chev")}</summary>
<div class="sub-card-body"><div class="form-grid">
${this._fld(esc(t.ssh_user),`<input data-bind="cssh.user" value="${esc(c.user)}" autocomplete="username" ${noA}>`)}
${this._fld(esc(t.ssh_pass),`<div class="pwd-wrap"><input type="${s.csshShowPwd?"text":"password"}" data-bind="cssh.password" value="${esc(c.password)}" placeholder="${c.has_password?"***":""}" autocomplete="new-password"><button type="button" class="btn sm pwd-btn" data-a="cssh_pwd_vis" aria-pressed="${!!s.csshShowPwd}">${esc(s.csshShowPwd?t.hide:t.show)}</button></div>`)}
${this._fld(esc(t.ssh_key),`<input data-bind="cssh.key_path" value="${esc(c.key_path)}" placeholder="~/.ssh/id_ed25519" autocomplete="off" ${noA}>`," span2")}
</div>
<label class="tog-row"><input type="checkbox" switch role="switch" class="sw" data-bind="cssh.plaintext" ${c.plaintext!==false?"checked":""}><span>${esc(t.ssh_plaintext)}</span></label>
</div></details>
${pr?`<div class="banner ${pr.reachable?"ok":"err"}" style="margin:0 0 12px">${icon(pr.reachable?"check":"alert-circle-outline")}<div>${pr.reachable?`<b>${esc(t.ssh_probe_ok)}</b>${pr.model?` · <code>${esc(pr.model)}</code>`:""}${pr.local_mips_port?` · MIPS <code>:${esc(pr.local_mips_port)}</code>`:""}${pr.has_socat?" · socat ✓":""} · ${esc(this._chLabel(pr.recommended_mode))}`:esc(pr.error||t.error)}</div></div>`:""}
<div class="card-foot">
<button type="button" class="btn sm" data-a="cssh_probe" ${busy||!hostOk?"disabled":""}>${spin||icon("magnify",16)}${esc(t.ssh_probe)}</button>
<button type="button" class="btn pri sm" data-a="cssh_save" ${busy||!hostOk?"disabled":""}>${spin||icon("flash",16)}${esc(t.ssh_enable)}</button>
${saved.enabled||saved.host?`<button type="button" class="btn sm danger-ghost" data-a="cssh_clear" ${busy?"disabled":""}>${esc(t.ssh_clear)}</button>`:""}
</div></article>`;
  }
_p_root() {
if (!this._s.wiz) this._s.wiz=this._newWiz();
const m=this._mods?.root;
if (!m) return this._loading();
return m.render({data:this._s.wiz,busy:this._busy.has("wiz"),esc,icon,t:this.t});
}
_p_cloud() {
const t=this.t,s=this._s,c=(s.status?.cloud)||{},f=s.cloud,busy=this._busy.has("cloud");
const region=s.cloudRegion||c.region||"cn";
let flow="";
if (f) {
const left=Math.max(0,Math.round((f.expires_in||0)-(Date.now()- f.t0)/1000));
if (f.state==="pending"&&f.method!=="oauth") {
flow=`<div class="qr">${f.qr_image_url?`<img src="${esc(f.qr_image_url)}" alt="QR" referrerpolicy="no-referrer">`:`<div class="ph">${icon("qrcode",80)}</div>`}
<div><p style="font-size:16px;margin:0 0 8px">${t.cloud_scan}</p><p class="muted">${icon("refresh",16,"spin")} ${t.cloud_waiting}${left?` <span class="num">${left}s</span>`:""}</p>
${f.url?`<p><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>`:""}<button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
} else if (f.state==="pending") {
flow=`<p class="muted">${icon("refresh",16,"spin")} ${t.cloud_oauth_hint}</p>${f.url?`<p><a href="${esc(f.url)}" target="_blank" rel="noopener noreferrer">${t.cloud_open_link}</a></p>`:""}<div class="form"><input data-bind="oauthCode" value="${esc(s.oauthCode||"")}" placeholder="${esc(t.cloud_oauth_paste)}" autocomplete="off" spellcheck="false"><div class="acts"><button class="btn pri sm" data-a="cloud_oauth_submit" ${busy?"disabled":""}>${esc(t.cloud_oauth_submit)}</button><button class="btn sm" data-a="cloud_cancel">${t.cancel}</button></div></div>`;
} else if (f.state==="done") flow=`<div class="banner">${icon("check")}<div>${t.cloud_ok}</div></div>`;
else flow=`<div class="banner err">${icon("alert-circle-outline")}<div>${f.state==="expired"?t.cloud_expired:esc(f.error||t.error)}</div></div><div class="acts"><button class="btn pri" data-a="cloud_start" data-method="${esc(f.method||"qr")}">${icon("qrcode",16)}${f.method==="oauth"?t.cloud_oauth:t.cloud_login}</button><button class="btn" data-a="cloud_cancel">${t.cancel}</button></div>`;
}
return `<div class="grid g2"><div class="card"><h2>${icon("account-circle-outline")}${t.cloud_status}<span class="sp"></span>${c.logged_in?`<span class="pill ok">${t.logged_in}</span>`:`<span class="pill warn">${t.not_logged_in}</span>`}</h2>
<div class="kv">${c.logged_in?`<span>${t.cloud_user}</span><span>${esc(c.user||"–")}</span>`:""}<span>${t.cloud_region}</span><span>${esc(c.region||region)}</span>
${c.logged_in?`<span>${t.cloud_devices}</span><span class="num">${c.devices??"–"}</span><span>${t.cloud_last_sync}</span><span>${this._ago(c.last_sync)}</span>`:""}</div>
<p class="muted" style="font-size:13px">${t.cloud_fills}</p>
${c.logged_in?`<div class="acts"><button class="btn sm" data-a="nav" data-p="import">${icon("view-dashboard-outline",15)}${esc(t.nav_import)}</button></div>`:""}</div>
<div class="card"><h2>${icon("qrcode")}${c.logged_in?t.cloud_relogin:t.cloud_login}</h2>
${f?flow:`<div class="form"><label>${t.cloud_region}<select data-bind="region">${REGIONS.map((r)=>`<option value="${r}" ${r===region?"selected":""}>${esc(this._zh?(REG_ZH[r]||r):r)}</option>`).join("")}</select></label>
<div class="acts"><button class="btn pri" data-a="cloud_start" data-method="qr" ${busy?"disabled":""}>${busy?icon("refresh",16,"spin"):icon("qrcode",16)}${t.cloud_login}</button>
${(c.methods||[]).includes("oauth")?`<button class="btn" data-a="cloud_start" data-method="oauth" ${busy?"disabled":""}>${t.cloud_oauth}</button>`:""}</div></div>`}
</div></div>`;
}
_ago(ts) {
const t=this.t;
if (!ts) return t.never;
const sec=Math.max(0,Date.now()/1000 - ts);
if (sec<60) return `${Math.round(sec)} ${t.ago_s}`;
if (sec<3600) return `${Math.round(sec/60)} ${t.ago_m}`;
return `${Math.round(sec/3600)} ${t.ago_h}`;
}
_p_ecosystems() {
const s=this._s,m=this._mods?.ecosystems;
if (!m||!s.eco) return this._loading();
return m.renderEcosystems({
data:s.eco,busy:this._busy,esc,icon,espDraft:s.espDraft,
draft:s.lazyDraft?.ecosystems,haierProbe:s.haierProbe,
protoProbe:s.protoProbe||{},ecoTab:s.ecoTab||"",
lang:this._effLang(),
});
}
_lazyView(mod,key) {
const s=this._s,m=this._mods?.[mod];
if (!m||!s[key]) return this._loading();
return m.render({data:s[key],busy:this._busy,esc,icon,draft:s.lazyDraft?.[mod],lang:this._effLang()});
}
_p_energy() {return this._lazyView("energy","energy");}
_p_customizes() {return this._lazyView("customizes","customizes");}
_p_migrate() {return this._lazyView("migration","migration");}
_p_ai() {
const s=this._s,m=this._mods?.ai;
if (!m||!s.ai?.st) return this._loading();
const rooms={};
for (const d of s.devices||[]) if (d.room) rooms[d.did]=d.room;
return m.render({data:s.ai,busy:this._busy,esc,icon,draft:s.lazyDraft?.ai,lang:this._effLang(),rooms});
}
_p_keys() {
const t=this.t,s=this._s;
const ble=this._devs.filter((d)=>d.protocol==="ble"||d.protocol==="mesh"||d.bindkey);
return `<div class="banner">${icon("shield-key-outline")}<div>${t.keys_hint}</div></div>
<div class="card"><h2>${icon("bluetooth")}${t.keys_title}<span class="sp"></span><span class="muted num">${ble.filter((d)=>d.bindkey==="set").length} / ${ble.length}</span></h2>
${ble.length?ble.map((d)=>{
const has=d.bindkey==="set",v=s.keyDraft[d.mac]||"";
return `<div class="row">${icon(deviceIcon(d),22,"muted")}<div class="name"><b>${esc(d.name||d.did)}</b><small>${esc(d.model)} · ${t.mac} <code>${esc(d.mac||"–")}</code> · ${esc(t["conn_"+ d.protocol]||d.protocol||"–")}</small></div>
${has?`<span class="pill ok">${icon("key-variant",14)}${t.key_set} · ${d.bindkey_source==="manual"?t.key_source_manual:t.key_source_cloud}</span>`
:d.mac?`<input data-bind="key.${esc(d.mac)}" value="${esc(v)}" placeholder="${t.key_input}" maxlength="32" spellcheck="false" autocomplete="off" style="width:280px;max-width:40vw;font-family:var(--code-font-family,monospace)"><button class="btn sm" data-a="key_save" data-mac="${esc(d.mac)}" ${/^[0-9a-fA-F]{32}$/.test(v)?"":"disabled"}>${t.save}</button>`:`<span class="pill err">${t.key_missing}</span>`}</div>`;
}).join(""):`<div class="empty">${icon("bluetooth",40)}<p>${t.no_ble}</p></div>`}</div>`;
}
_filteredLogs() {
const s=this._s,min=LEVELS.indexOf(s.logLevel),q=s.logQ.trim().toLowerCase();
return s.logs.filter((l)=>LEVELS.indexOf(l.level)>=min&&(!q||`${l.logger} ${l.msg}`.toLowerCase().includes(q)));
}
_p_logs() {
const t=this.t,s=this._s,ls=this._filteredLogs().slice(-1000);
const fmtT=(ts)=>{if (!ts) return "";const d=new Date(ts*1000);return isNaN(d)?esc(ts):d.toTimeString().slice(0,8);};
return `<div class="toolbar"><select data-bind="logLevel" title="${t.logs_level}">${LEVELS.map((l)=>`<option ${s.logLevel===l?"selected":""}>${l}</option>`).join("")}</select>
<div class="search">${icon("magnify")}<input type="search" data-bind="logQ" placeholder="${t.logs_filter}" value="${esc(s.logQ)}"></div>
<button class="btn sm ${s.follow?"pri":""}" data-a="log_follow">${icon("chevron-right",16)}${t.logs_follow}</button>
<button class="btn sm" data-a="log_copy">${t.logs_copy}</button><button class="btn sm" data-a="log_reload">${icon("refresh",16)}</button></div>
<div class="card" style="padding:0"><div class="logs">${ls.length?ls.map((l)=>`<div><span class="muted">${fmtT(l.ts)}</span><span class="lv ${esc(l.level)}">${esc(l.level)}</span><span><span class="muted">${esc(l.logger||"")}</span> ${esc(l.msg)}</span></div>`).join(""):`<p class="empty">${t.logs_empty}</p>`}</div></div>`;
}
_p_settings() {
const t=this.t,s=this._s,so=s.settings,lang=this._effLang();
if (!so) return this._loading();
const sections={},dirty=Object.keys(s.draft).length;
for (const f of s.schema) (sections[f.section||"general"]||=[]).push(f);
const field=(f)=>{
const v=f.key in s.draft?s.draft[f.key]:so[f.key]??f.default;
const label=f.label?.[lang]||f.label?.en||f.label?.zh||f.key,help=f.help?.[lang]||f.help?.en||f.help?.zh;
let input;
if (f.type==="bool") input=`<input type="checkbox" data-bind="set.${f.key}" ${v?"checked":""} style="width:20px;height:20px;min-height:0;accent-color:var(--uh-pri)">`;
else if (f.type==="select") input=`<select data-bind="set.${f.key}">${(f.options||[]).map((o)=>{const ov=typeof o==="object"?o.value:o,ol=typeof o==="object"?o.label?.[lang]||o.label?.en||o.value:o;return `<option value="${esc(ov)}" ${String(ov)===String(v)?"selected":""}>${esc(ol)}</option>`;}).join("")}</select>`;
else input=`<input type="${f.type==="int"||f.type==="float"?"number":f.secret?"password":"text"}" data-bind="set.${f.key}" value="${esc(v??"")}" ${f.min!=null?`min="${f.min}"`:""} ${f.max!=null?`max="${f.max}"`:""} ${f.type==="float"?'step="any"':""} ${f.placeholder?`placeholder="${esc(f.placeholder)}"`:""} autocomplete="off">`;
const isDef=JSON.stringify(v)===JSON.stringify(f.default);
return `<div class="set"><div><b>${esc(label)}${f.key in s.draft?' <span class="dirty">●</span>':""}</b>${help?`<small>${esc(help)}</small>`:""}</div><div>${input}</div>
<button class="ib" data-a="set_default" data-key="${f.key}" title="${t.reset_default}: ${esc(JSON.stringify(f.default))}" ${isDef?'style="visibility:hidden"':""}>${icon("refresh",18)}</button></div>`;
};
const secTitle=(k)=>{const f=s.schema.find((x)=>(x.section||"general")===k&&x.section_label);return f?.section_label[lang]||f?.section_label.en||k;};
return `<div class="banner">${icon("information-outline")}<div>${t.settings_hint}</div></div>
<div class="grid" style="grid-template-columns:1fr">
${Object.entries(sections).map(([k,fs])=>`<div class="card"><h2>${esc(secTitle(k))}</h2>${fs.map(field).join("")}</div>`).join("")}
<div class="card"><h2>${icon("translate")}${t.settings_panel}</h2><div class="set"><div><b>${t.language}</b></div><div><select data-bind="lang"><option value="auto" ${s.langPref==="auto"?"selected":""}>${t.lang_auto}</option>${LANGS.map(([code,name])=>`<option value="${code}" ${s.langPref===code?"selected":""}>${name}</option>`).join("")}</select></div><span></span></div></div>
</div>
${dirty?`<div class="card" style="position:sticky;bottom:12px;margin-top:16px;display:flex;align-items:center;gap:12px"><span class="dirty">● ${t.changed} (${dirty})</span><span style="flex:1"></span><button class="btn" data-a="set_discard">${t.cancel}</button><button class="btn pri" data-a="set_save">${t.save}</button></div>`:""}`;
}
}
if (!customElements.get("unihome-panel")) customElements.define("unihome-panel",UniHomePanel);
export {UniHomePanel};
