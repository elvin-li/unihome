// Lazy-loaded multi-protocol hub, ESPHome, appliances, Haier, cameras, and Matter/Google/SmartCore bridge view.
import { renderSmartCoreCard } from "./smartcore-view.js";
import { renderBrandSetupDrawer, renderProactiveDiagnosticsCard } from "./ecosystem-wizard.js";
import { arcDraftKey, areClipUrlsFresh, bannerHtml, bumpClipCacheVersion, busyCall, COMMON_STATE_ZH, copyText, detailsBox, detailsCss, dotPill, draftOr, esc as _esc, fieldHtml, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtFloat, fmtIsoFinishTime, fmtOptionLabel, fmtScaledValUnit, fmtUnit, fmtUptime, getClipCacheVersion, handleRouterBleAction, hasValState, isClipUrlFresh, isZhLang, lazyDraft, loadingMarkup, NO_AUTO, openCameraArchive, openMoreInfo, opt, pickLocale, safeClipUrl, safeHrefUrl, safeImgSrc, safeSvgImg, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, swRow, syncHaWebRtcVideo, useCss } from "./view-utils.js";
import { ECO_STATE_ZH, L, MB_DOMAINS, PROTO_ICONS, PROTO_ORDER, ecoPillCls, fmtEcoState, loc } from "./ecosystems-view-i18n.js";
import { _cleanEcoLabel, bf, bi, bs, eb, ecoBox, fsBlock, renderEntityControl, renderEntityRow, renderHaCards, renderMetaLine, subBox } from "./ecosystems-view-ui.js";
import { buildUnifiedCameras, renderUnifiedCameras } from "./ecosystems-view-cameras.js";
import { LAN_BRAND_META, LAN_BRAND_ORDER, renderHaierSection, renderLanBrandsCard, renderPanasonicChinaSection, renderProtocolCard } from "./ecosystems-view-protocols.js";
import { renderBridgeCard, renderMeshPoolCard, renderRouterWanCard } from "./ecosystems-view-bridges.js";
import { UNHANDLED, handleEcoMediaAction } from "./ecosystems-view-actions-media.js";
import { handleEcoCuratorAction } from "./ecosystems-view-actions-curator.js";
import { handleChange, handleEcoDevicesAction } from "./ecosystems-view-actions-devices.js";

export { fmtEcoState, handleChange };

export const ECO_CSS = `
.eco-page{font-variant-numeric:tabular-nums;min-inline-size:0;max-inline-size:100%}
.eco-page .card,.eco-cam-card,.eco-node-card,.eco-page .banner,.eco-page .row,.eco-page .name,.eco-page .fg-fs,.eco-page .form-grid,.eco-page .field{min-inline-size:0;min-width:0;max-inline-size:100%}
.eco-page .fg-fs{inline-size:100%}
.eco-page .card,.eco-page .sub-card,.eco-page .btn,.eco-page .pill,.eco-page .chip{box-shadow:none}
.eco-page .card{background:var(--uh-s1);border:1px solid var(--uh-div)}
.eco-page .sub-card{background:var(--uh-s2);border:1px solid color-mix(in oklab,var(--uh-div) 72%,transparent)}
.eco-page .card:hover,.eco-page .btn:hover:not([disabled]){box-shadow:none;transform:none}
.eco-page .card:hover{border-color:color-mix(in oklab,var(--uh-pri) 38%,var(--uh-div))}
.eco-page .pill{border:1px solid var(--uh-div);max-inline-size:100%;overflow:hidden;text-overflow:ellipsis}
.eco-page .pill.ok .dot{box-shadow:none}
.eco-page .chip{border:1px solid var(--uh-div);background:var(--uh-s0);color:var(--uh-sec)}
.eco-page .chip.on{background:color-mix(in oklab,var(--uh-pri) 12%,var(--uh-s1));color:var(--uh-pri);border-color:color-mix(in oklab,var(--uh-pri) 42%,var(--uh-div))}
.eco-page .banner{border:1px solid var(--uh-div);align-items:flex-start}
.eco-page .banner.ok{border-color:color-mix(in oklab,var(--uh-ok) 28%,var(--uh-div))}
.eco-page .banner.err{border-color:color-mix(in oklab,var(--uh-err) 28%,var(--uh-div))}
.eco-page .banner.warn{border-color:color-mix(in oklab,var(--uh-warn) 28%,var(--uh-div))}
.eco-page .banner>div{flex:1 1 0%;min-width:0;overflow-wrap:anywhere;word-break:normal;line-height:1.45}
.eco-err-msg{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;line-clamp:3;overflow:hidden;min-width:0;max-inline-size:100%;overflow-wrap:anywhere;word-break:normal;line-height:1.45}
.eco-page .row .name{flex:1 1 180px;min-width:0}
.eco-page .proto-grid>.card{background:color-mix(in oklab,var(--uh-s2) 34%,var(--uh-s1));border:1px solid var(--uh-div);padding:16px 18px}
.eco-page .proto-grid>.card.is-off{opacity:.78;background:color-mix(in oklab,var(--uh-s2) 55%,var(--uh-s1))}
.eco-page .tog-row{display:flex;align-items:center;gap:10px;width:100%;max-inline-size:100%}
.eco-page .tog-row .sw{flex:0 0 40px;inline-size:40px;min-inline-size:40px;max-inline-size:40px;block-size:22px;margin:0}
.eco-page .tog-row>span{flex:1;min-inline-size:0;white-space:normal;word-break:break-word;line-height:1.4}
.eco-page a.btn{text-decoration:none}
.eco-page a.btn.pri{color:#fff}
.eco-page .kv-rows .kv{display:flex;align-items:center;justify-content:space-between;padding:8px 0;gap:10px;min-inline-size:0}
.eco-page .kv-rows .kv>span:first-child{flex:0 1 auto;min-inline-size:0;max-inline-size:48%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-page .kv-rows .kv>span:last-child{flex:1 1 auto;min-inline-size:0;display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:nowrap;text-align:right}
.eco-page .kv-rows .kv>span:last-child>.num{min-inline-size:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-page .kv-rows .kv select{flex:0 1 auto;min-inline-size:0;width:auto;max-inline-size:min(100%,196px);min-height:32px;padding:4px 10px;font-size:13px;overflow:hidden;text-overflow:ellipsis}
.eco-page .meta-line{gap:4px 10px;font-variant-numeric:tabular-nums}
.eco-page .gd{grid-template-columns:repeat(auto-fill,minmax(min(268px,100%),1fr))}
.eco-page .proto-grid{grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));align-items:start;gap:14px}
.eco-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:10px}
.eco-cam-grid{grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));align-items:start;gap:14px}
.eco-node-grid{grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr));align-items:start;gap:14px}
.eco-proto-card,.eco-cam-card,.eco-node-card{display:flex;flex-direction:column;height:100%}
.eco-proto-card{gap:10px}
.eco-cam-card{gap:6px}
.eco-proto-card>h2,.eco-cam-card>h2,.eco-node-card>h2{flex-wrap:nowrap;gap:8px}
.eco-hd-title{flex:1 1 auto;min-inline-size:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.eco-hd-ctl{display:inline-flex;align-items:center;gap:6px;flex:none;margin-inline-start:auto}
.eco-proto-body{flex:1 1 auto;display:flex;flex-direction:column;gap:8px;min-inline-size:0}
.eco-proto-summary{padding:8px 10px;border-radius:10px;background:color-mix(in oklab,var(--uh-s2) 55%,transparent);border:1px solid var(--uh-div);display:flex;flex-direction:column;gap:6px}
.eco-card-bottom{margin-top:auto;display:flex;flex-direction:column;gap:8px;padding-top:4px}
.eco-cam-card .card-foot,.eco-node-card .card-foot{margin-top:auto}
.eco-card-bottom .card-foot{margin-top:0}
.eco-node-card .card-foot{gap:6px;flex-wrap:wrap}
.eco-node-card .card-foot .btn.sm{padding:5px 9px;font-size:12.5px;gap:4px;min-height:30px;white-space:nowrap}
.eco-node-metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin:8px 0}
.eco-nm{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:6px 10px;border-radius:9px;background:color-mix(in oklab,var(--uh-s2) 55%,transparent);border:1px solid color-mix(in oklab,var(--uh-div) 75%,transparent);font-size:12.5px;min-inline-size:0}
.eco-nm>span:first-child{color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-inline-size:0}
.eco-nm>.num{font-weight:600;white-space:nowrap;flex:none}
.cam-stat-chips{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 2px}
.cam-stat-chip{display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:8px;background:color-mix(in oklab,var(--uh-s2) 60%,transparent);border:1px solid var(--uh-div);font-size:12px;min-inline-size:0}
.cam-stat-chip>span:first-child{color:var(--uh-sec)}
.cam-stat-chip>b{font-weight:600;font-variant-numeric:tabular-nums}
.cam-stream{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;padding:8px 0;border-top:1px solid var(--uh-div)}
.cam-stream:first-child{border-top:0}
.cam-stream-top{display:flex;align-items:center;gap:8px;min-inline-size:0}
.cam-stream-name{flex:1;min-inline-size:0;font-size:13px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cam-stream-id{display:block;min-inline-size:0;font-size:11.5px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mb-qr{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:12px;border-radius:12px;background:color-mix(in oklab,var(--uh-s2) 38%,var(--uh-s1));border:1px solid var(--uh-div)}
.mb-qr-svg{width:136px;height:136px;padding:6px;border-radius:10px;background:#fff;border:1px solid var(--uh-div);flex:none;display:flex;align-items:center;justify-content:center}
.mb-qr-svg img,.mb-qr-svg svg{width:100%;height:100%;display:block}
.eco-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-bottom:12px}
.eco-strip-item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;border-radius:10px;background:var(--uh-s2);border:1px solid var(--uh-div);font-size:12.5px;min-inline-size:0}
.eco-meter{height:6px;border-radius:999px;background:var(--uh-s2);overflow:hidden;border:1px solid var(--uh-div);margin:6px 0}
.eco-meter>i{display:block;height:100%;background:var(--uh-pri);border-radius:999px}
.eco-meter.warn>i{background:var(--uh-warn)}
.eco-meter.err>i{background:var(--uh-err)}
.cur-tabs{display:flex;gap:4px;overflow-x:auto;border-bottom:1px solid var(--uh-div);margin:8px 0 12px;scrollbar-width:none}
.cur-tabs::-webkit-scrollbar{display:none}
.cur-tabs [role="tab"]{position:relative;flex:none;background:none;border:0;color:var(--uh-sec);font:inherit;font-size:13.5px;font-weight:500;padding:8px 14px;cursor:pointer;white-space:nowrap}
.cur-tabs [role="tab"]:focus-visible{outline:2px solid var(--uh-pri);outline-offset:-2px;border-radius:6px}
.cur-tabs [role="tab"][aria-selected="true"]{color:var(--uh-pri);font-weight:600}
.cur-tabs [role="tab"][aria-selected="true"]::after{content:"";position:absolute;inset:auto 10px 0;border-block-end:2.5px solid var(--uh-pri);border-radius:2px}
.cur-tabpanel[hidden]{display:none}
.cur-substeps-wrap{margin:4px 0 12px}
.cur-substeps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;list-style:none;padding:0;margin:0}
.cur-step-btn{width:100%;display:flex;align-items:center;gap:10px;padding:9px 11px;border-radius:11px;border:1px solid var(--uh-div);background:var(--uh-s2);color:inherit;font:inherit;text-align:left;cursor:pointer;transition:border-color .15s,background .15s}
.cur-step-btn:hover{border-color:var(--upb)}
.cur-step-btn[aria-current="step"]{border-color:var(--uh-pri);background:var(--us)}
.cur-step-num{flex:none;width:24px;height:24px;border-radius:999px;display:inline-flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;background:var(--um);color:var(--uh-sec)}
.cur-step-btn[aria-current="step"] .cur-step-num{background:var(--uh-pri);color:#fff}
.cur-step-btn.done .cur-step-num{background:color-mix(in oklab,var(--uh-pri) 18%,transparent);color:var(--uh-pri)}
.cur-step-txt{min-inline-size:0;display:grid;gap:2px}
.cur-step-txt b{font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cur-step-txt small{font-size:11.5px;color:var(--uh-sec);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cur-seg{display:inline-flex;flex-wrap:wrap;gap:4px;padding:3px;border-radius:10px;background:var(--uh-s2);border:1px solid var(--uh-div)}
.cur-seg .btn.sm{border:0;min-height:28px}
.eco-page .eco-details-body{padding:12px 14px 14px}
.cur-drawer-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:8px 10px;border-radius:9px;background:color-mix(in oklab,var(--uh-s2) 60%,transparent);border:1px solid color-mix(in oklab,var(--uh-div) 75%,transparent);margin-bottom:10px}
.cur-create-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;gap:10px 12px;align-items:end}
.cur-assign-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(370px,100%),1fr));gap:8px}
.cur-assign-item{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 11px;border-radius:10px;border:1px solid var(--uh-div);background:var(--uh-s1);min-inline-size:0}
.cur-assign-info{flex:1 1 0%;min-inline-size:0;display:grid;gap:3px}
.cur-assign-top{display:flex;align-items:center;gap:6px;min-inline-size:0}
.cur-assign-top b{font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-inline-size:0}
.cur-assign-top .pill{flex:none}
.cur-eid{display:block;font-size:11.5px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-inline-size:0}
.cur-assign-act{display:flex;align-items:center;gap:6px;flex:none}
.cur-assign-act select{width:104px;min-width:92px;min-height:30px;padding:3px 8px;font-size:12.5px}
.cur-ha-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(290px,100%),1fr));gap:10px;margin:10px 0;align-items:stretch}
.cur-ha-card{display:grid;grid-template-rows:auto 1fr auto;gap:10px;padding:12px 14px;border-radius:12px;border:1px solid var(--uh-div);background:var(--uh-s0);height:100%}
.cur-ha-card.dirty{border-color:color-mix(in oklab,var(--uh-warn) 55%,var(--uh-div))}
.cur-ha-head{display:grid;gap:5px;min-inline-size:0}
.cur-ha-flags{display:flex;flex-wrap:wrap;gap:4px}
.cur-eco-rows{display:grid;gap:4px;align-content:start}
.cur-eco-row{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;padding:4px 9px;border-radius:7px;border:1px solid color-mix(in oklab,var(--uh-div) 70%,transparent);background:var(--uh-s1);color:inherit;font:inherit;font-size:12px;cursor:pointer;min-inline-size:0;transition:border-color .15s,background .15s}
.cur-eco-row:hover{border-color:var(--uh-pri);background:var(--us)}
.cur-eco-row.is-custom{border-color:color-mix(in oklab,var(--uh-pri) 35%,var(--uh-div));background:color-mix(in oklab,var(--us) 55%,var(--uh-s1))}
.cur-eco-row>span{color:var(--uh-sec);flex:none}
.cur-eco-row>b{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-inline-size:0;text-align:right}
.cur-ha-foot{display:flex;align-items:center;gap:6px;padding-top:8px;border-top:1px solid color-mix(in oklab,var(--uh-div) 65%,transparent);flex-wrap:wrap}
.cur-ha-foot .danger-ghost{margin-inline-start:0}
.cur-sheet-list{display:grid;gap:6px;margin:8px 0;max-height:300px;overflow-y:auto;scrollbar-gutter:stable;overscroll-behavior:contain}
.cur-sheet-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:8px 11px;border-radius:9px;border:1px solid var(--uh-div);background:var(--uh-s0);font-size:12.5px}
.cur-rm-grid{display:grid;gap:8px;margin:10px 0;container-type:inline-size}
.cur-rm-card{display:grid;grid-template-columns:minmax(150px,1fr) auto minmax(220px,1.5fr);gap:8px 12px;align-items:center;min-height:74px;padding:10px 12px;border-radius:11px;border:1px solid var(--uh-div);background:var(--uh-s0)}
.cur-rm-card.dirty{border-color:color-mix(in oklab,var(--uh-pri) 55%,var(--uh-div))}
.cur-rm-src{min-inline-size:0;display:grid;gap:4px}
.cur-rm-title{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.cur-rm-arrow{display:inline-flex;align-items:center;justify-content:center;width:30px;height:30px;border-radius:999px;background:var(--uh-s2);border:1px solid var(--uh-div);font-weight:700;color:var(--uh-sec)}
.cur-rm-arrow.changed{background:var(--us);border-color:var(--uh-pri);color:var(--uh-pri)}
.cur-rm-dst{min-inline-size:0;display:grid;gap:5px}
.cur-rm-input-row{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.cur-rm-input-row input[type="text"]{flex:1 1 150px;min-width:120px;padding:5px 9px;font-size:13px;border:1px solid var(--uh-div);border-radius:8px;background:var(--uh-s1);color:inherit}
.cur-rm-preview{display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:11.5px;color:var(--uh-sec)}
.cur-rm-preview .btn.sm{min-height:24px;padding:2px 8px;font-size:11.5px}
.cur-toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:10px 0}
.cur-toolbar .search{flex:1 1 200px;min-width:160px}
.cur-toolbar select{width:auto;min-width:120px}
.cur-pol-top{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px 12px;align-items:end;margin-bottom:10px}
.cur-pol-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:6px 14px;margin:8px 0}
.cur-kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:8px;margin:8px 0 12px}
.cur-kpi{padding:10px 12px;border-radius:10px;border:1px solid var(--uh-div);background:var(--uh-s2);display:grid;gap:4px}
.cur-kpi small{font-size:12px;color:var(--uh-sec)}
.cur-kpi b{font-size:17px;font-variant-numeric:tabular-nums}
.cur-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-top:12px;padding-top:10px;border-top:1px solid var(--uh-div)}
.cur-foot-note{font-size:12.5px;color:var(--uh-sec)}
.table-wrapper{overflow:auto;scrollbar-gutter:stable;overscroll-behavior:contain;border:1px solid var(--uh-div);border-radius:10px;background:var(--uh-s0);container-type:inline-size}
.cur-table{width:100%;border-collapse:collapse;font-size:12.5px}
.cur-table-ents{table-layout:fixed;width:100%}
.cur-table-ents td,.cur-table-ents th{overflow:hidden}
.cur-cell-ent{display:grid;gap:2px;min-inline-size:0}
.cur-cell-ent b{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cur-code-trunc{display:inline-block;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle}
.cur-cell-type,.cur-cell-reason{display:flex;flex-wrap:wrap;align-items:center;gap:4px;min-inline-size:0}
.cur-table th{position:sticky;top:0;background:var(--uh-s2);text-align:left;padding:8px 10px;font-weight:600;border-bottom:1px solid var(--uh-div);white-space:nowrap;z-index:1}
.cur-table td{padding:7px 10px;border-bottom:1px solid color-mix(in oklab,var(--uh-div) 65%,transparent);vertical-align:middle}
.cur-table tr:last-child td{border-bottom:0}
.cur-table input[type="text"]{min-width:110px;padding:4px 8px;font-size:12.5px;border:1px solid var(--uh-div);border-radius:7px;background:var(--uh-s1);color:inherit}
.cur-crit{background:color-mix(in oklab,var(--uh-err) 14%,transparent);color:var(--uh-err);border-color:color-mix(in oklab,var(--uh-err) 40%,transparent)}
@container (max-width:600px){
  .cur-rm-card{grid-template-columns:minmax(0,1fr)}
  .cur-rm-arrow{display:none}
}
@container (max-width:560px){
  .cur-table-ents{table-layout:auto}
  .cur-table-ents colgroup{display:none}
  .cur-table thead{display:none}
  .cur-table tbody,.cur-table tr,.cur-table td{display:block;width:100%;box-sizing:border-box}
  .cur-table tr{padding:8px 10px;border-bottom:1px solid var(--uh-div)}
  .cur-table td{border:0;padding:4px 0;display:flex;align-items:center;justify-content:space-between;gap:8px}
  .cur-table td::before{content:attr(data-label);font-weight:600;color:var(--uh-sec);flex:none}
}
@media (max-width:720px){.cur-substeps{grid-template-columns:minmax(0,1fr)}}
@media (max-width:640px){.cur-create-row,.cur-pol-top{grid-template-columns:minmax(0,1fr)}.cur-foot{flex-direction:column;align-items:stretch}.cur-foot .acts{justify-content:flex-end;flex-wrap:wrap}.cur-assign-item{flex-wrap:wrap}.cur-assign-act{width:100%;justify-content:flex-end}}
.mb6{margin-bottom:6px}.mb8{margin-bottom:8px}.mb10{margin-bottom:10px}.mb12{margin-bottom:12px}.mt6{margin-top:6px}.mt8{margin-top:8px}.mt10{margin-top:10px}.mt12{margin-top:12px}.my6{margin:6px 0}.my8{margin:8px 0}.my10{margin:10px 0}.eco-note{margin:0 0 10px;font-size:13px}.eco-sub-hdr{font-weight:600;font-size:13px;margin-bottom:6px}
.cam-arc-row{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:7px 10px;border-radius:10px;background:color-mix(in oklab,var(--uh-s2) 48%,transparent);border:1px solid var(--uh-div);margin-top:4px;font-size:12.5px}
.cam-arc-meta{color:var(--uh-sec);font-size:12px;font-variant-numeric:tabular-nums}
.arc-tabs{display:inline-flex;gap:4px;background:var(--uh-s2);padding:3px;border-radius:10px;border:1px solid var(--uh-div)}
.arc-tabs [role="tab"]{border:0;background:transparent;color:var(--uh-sec);font:inherit;font-size:12.5px;font-weight:600;padding:5px 12px;border-radius:8px;cursor:pointer;white-space:nowrap}
.arc-tabs [role="tab"][aria-selected="true"]{background:var(--uh-s1);color:var(--uh-fg);box-shadow:0 1px 2px rgba(0,0,0,.08)}
.arc-dev-list{display:grid;gap:8px;margin:8px 0}
.arc-dev-card{padding:10px;border-radius:10px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s2) 32%,var(--uh-s1));display:flex;flex-direction:column;gap:8px}
.arc-dev-top{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.arc-ov-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.arc-clip-list{display:grid;gap:8px;max-height:420px;overflow:auto;margin-top:10px}
.arc-clip-row{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:10px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s2) 24%,var(--uh-s1))}
.arc-clip-thumb{width:112px;height:63px;object-fit:cover;border-radius:8px;background:var(--uh-s1);flex:none}
${detailsCss("eco-details")}
@media (max-width:640px){.eco-page .gd,.eco-cam-grid,.eco-node-grid,.eco-page .proto-grid,.eco-page .form-grid,.arc-ov-grid{grid-template-columns:minmax(0,1fr)}.eco-page .arc-clip-row{flex-wrap:wrap}.eco-page .card>h2{flex-wrap:wrap;row-gap:6px}.eco-page .card:is(.eco-proto-card,.eco-cam-card,.eco-node-card)>h2{flex-wrap:nowrap}.eco-page .card>h2 .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .row{flex-wrap:wrap;gap:8px}.eco-page .row .acts{width:100%;flex-wrap:wrap;justify-content:flex-start;gap:6px}.eco-page .btn,.eco-page .pill{white-space:nowrap}.eco-page code{overflow-wrap:anywhere}}
`;

export function renderEcosystems({ data, busy, esc = _esc, icon, lang, espDraft, draft, haierProbe, protoProbe, ecoTab, panel }) {
  const isZh = isZhLang(lang);
  const s = { ...(isZh ? { hk_acc_mode_ok: "已使用独立配件模式" } : { hk_acc_mode_ok: "Accessory Mode active" }), ...loc(lang) };
  if (!data) {
    return loadingMarkup(icon, s.loading, esc);
  }
  const cssHtml = useCss(panel, "data-uh-ecosystems-css", ECO_CSS);
  const hd = draft || {};
  const counts = data.counts || {};
  const protos = data.protocols || {};
  const hasProtos = Object.keys(protos).length > 0;
  const tab = ecoTab || "";
  const show = (k) => !tab || tab === k;
  const protoTotal = (counts.thread || 0) + (counts.zigbee || 0) + (counts.aqara || 0) + (counts.matter || 0) + (counts.homekit || 0) + (counts.ble || 0) + (counts.lan_iot || 0);

  const tabBtn = (val, label, cnt) => `<button type="button" class="chip ${tab === val ? "on" : ""}" aria-pressed="${tab === val}" data-a="lazy" data-mod="ecosystems" data-fn="eco_tab" data-tab="${esc(val)}">${esc(label)}${cnt != null ? ` <span class="num">${esc(cnt)}</span>` : ""}</button>`;

  const lanBrandsCard = show("lan_brands") ? `${renderLanBrandsCard(data, hd, busy, s, esc, icon, isZh)}${renderRouterWanCard(data, hd, busy, s, esc, icon, isZh)}` : "";

  const protoCards = show("protocols") && hasProtos ? `
<article class="card">
  <h2>${icon("hub", 20)}<span>${esc(s.proto_title)}</span><span class="sp"></span><span class="pill pri num">${esc(protoTotal)} ${esc(s.devices)}</span></h2>
  <p class="muted" style="margin:0 0 12px;font-size:13px">${esc(s.proto_hint)}</p>
  <div class="grid g2 proto-grid">${PROTO_ORDER.filter((pid) => protos[pid]).map((pid) => renderProtocolCard(pid, protos[pid], s, { busy, draft: hd, protoProbe, esc, icon, isZh })).join("")}</div>
</article>` : "";

  const espCard = show("esphome") ? (() => {
    const esp = data.esphome || { enabled: true, yaml_dir: "", idle_ttl_s: 120, persistent: true, versions: {}, nodes: [] };
    const nodes = esp.nodes || [];
    const vers = esp.versions || {};
    const enabled = espDraft && espDraft.enabled !== undefined ? !!espDraft.enabled : (esp.enabled !== undefined ? !!esp.enabled : true);
    const yamlDir = espDraft && espDraft.yaml_dir !== undefined ? espDraft.yaml_dir : (esp.yaml_dir || "");
    const idleTtl = espDraft && espDraft.idle_ttl_s !== undefined ? espDraft.idle_ttl_s : (esp.idle_ttl_s || 120);
    const persistent = espDraft && espDraft.persistent !== undefined ? !!espDraft.persistent : (esp.persistent !== undefined ? !!esp.persistent : true);
    const coreBusy = busy && busy.has("esp_core");
    const nodeCards = enabled ? (nodes.length ? `<div class="grid eco-node-grid">${nodes.map((n) => {
      const isBusy = busy && busy.has(`esp:${n.node_id}`);
      const metricItems = Object.entries(n.metrics || {}).map(([k, m]) => {
        const label = s.metrics[k] || (m && m.name) || k;
        const raw = m && m.value !== undefined ? m.value : null;
        const rawUnit = (m && m.unit) || "";
        const scaled = hasValState(raw) ? fmtScaledValUnit(raw, rawUnit, { key: k, name: label, unit: rawUnit }, isZh) : null;
        const unit = scaled ? scaled.unit : (hasValState(raw) ? fmtUnit(rawUnit, isZh) : "");
        const val = k === "uptime" ? fmtUptime(raw, isZh) : `${raw == null || raw === "" ? "–" : (scaled ? scaled.val : fmtEcoState(raw, isZh))}${unit ? ` ${unit}` : ""}`;
        return { label, val };
      });
      if (!metricItems.length && (n.ha_entities || []).length) {
        for (const e of n.ha_entities.slice(0, 6)) {
          const scaled = hasValState(e.state) ? fmtScaledValUnit(e.state, e.unit, e, isZh) : null;
          const unit = scaled ? scaled.unit : (hasValState(e.state) ? fmtUnit(e.unit, isZh) : "");
          const val = `${scaled ? scaled.val : fmtEcoState(e.state, isZh)}${unit ? ` ${unit}` : ""}`;
          metricItems.push({ label: e.name || "–", val });
        }
      }
      const swList = n.switches || [];
      const sws = swList.map((sw) => {
        const actLbl = sw.state ? s.power_off : s.power_on;
        const shortName = String(sw.name || "").replace(/^[A-Z]\d+[a-z]?\.\s*/, "").trim();
        const btnLbl = swList.length > 1 && shortName ? `${shortName}·${actLbl}` : actLbl;
        return `<button type="button" class="btn sm ${sw.state ? "pri" : ""}" title="${esc(sw.name || "")}" data-a="lazy" data-mod="ecosystems" data-fn="esp_switch" data-node="${esc(n.node_id)}" data-ent="${esc(sw.name)}" data-next="${sw.state ? "0" : "1"}" ${isBusy ? "disabled" : ""}>${icon("power-socket-eu", 15)}${esc(btnLbl)}</button>`;
      }).join("");
      const roleSpec = n.mesh_role === "primary"
        ? { cls: "pri", lbl: isZh ? "主代理" : "Primary Proxy" }
        : (n.mesh_role === "secondary"
          ? { cls: "ok", lbl: isZh ? "备代理" : "Secondary Proxy" }
          : (n.mesh_role === "follower"
            ? { cls: "ok", lbl: isZh ? "备代理 · 协作" : "Backup Proxy" }
            : ((n.mesh_role === "standby" && n.connected) ? { cls: "", lbl: isZh ? "待命代理" : "Standby Proxy" } : null)));
      const meta = renderMetaLine([
        n.host ? `<code>${esc(n.host)}${n.port != null ? `:${esc(n.port)}` : ""}</code>` : "",
        n.esphome_version ? `<span class="num">v${esc(n.esphome_version)}</span>` : "",
        n.ble_proxy_capable ? `<span class="pill ok">${esc(s.esp_ble_proxy)}${n.ble_slots_free != null ? ` ${esc(n.ble_slots_free)}` : ""}</span>` : "",
        (n.ble_proxy_capable && roleSpec) ? `<span class="pill ${roleSpec.cls}">${esc(roleSpec.lbl)}</span>` : "",
        n.supports_mesh_service ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : "",
        n.project ? esc(n.project) : "",
        n.ha_entity_count ? `<span class="num">${esc(n.ha_entity_count)} ${esc(s.entities)}</span>` : "",
      ]);
      const rows = metricItems.length >= 4
        ? `<div class="eco-node-metrics">${metricItems.map(({ label, val }) => `<div class="eco-nm"><span title="${esc(label)}">${esc(label)}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`).join("")}</div>`
        : (metricItems.length
          ? `<div class="kv-rows">${metricItems.map(({ label, val }) => `<div class="kv"><span title="${esc(label)}">${esc(label)}</span><span class="num" title="${esc(val)}">${esc(val)}</span></div>`).join("")}</div>`
          : "");
      const nodeTitle = n.friendly_name || n.name || "–";
      return `<article class="card eco-node-card">
        <h2>${icon(n.ble_proxy_capable ? "access-point-network" : "power-socket-eu", 20)}<span class="eco-hd-title" title="${esc(nodeTitle)}">${esc(nodeTitle)}</span><span class="eco-hd-ctl"><span class="pill ${n.connected ? "ok" : ""}"><span class="dot" aria-hidden="true"></span>${esc(n.connected ? s.connected : s.idle)}</span></span></h2>
        ${meta}
        ${n.last_error ? bannerHtml(icon, "err", esc(n.last_error), { style: "margin:6px 0 8px", cls: "eco-err-msg", title: esc(n.last_error) }) : ""}
        ${rows}
        <div class="card-foot">
          ${eb(n.connected ? "esp_disconnect" : "esp_connect", esc(n.connected ? s.disconnect : s.connect), { cls: n.connected ? "" : "pri", ic: n.connected ? icon("lan-disconnect", 14) : (isBusy ? icon("refresh", 14, "spin") : icon("lan-connect", 14)), attrs: `data-node="${esc(n.node_id)}"`, dis: isBusy })}
          ${sws}
          ${n.yaml_path ? eb("esp_ota_update", esc(s.ota_update), { attrs: `data-node="${esc(n.node_id)}"`, dis: isBusy }) : ""}
          ${n.removable ? eb("esp_remove_node", esc(s.esp_remove), { cls: "danger-ghost", ic: icon("delete-outline", 14), attrs: `data-node="${esc(n.node_id)}" data-host="${esc(n.host || "")}"`, dis: isBusy }) : ""}
        </div>
      </article>`;
    }).join("")}</div>` : `<p class="muted">${esc(s.no_esp)}</p>`) : "";
    const scanCands = Array.isArray(hd.esp_scan_cands) ? hd.esp_scan_cands : null;
    const scanPanel = enabled ? ecoBox(icon, "plus", 15, esc(s.esp_add_title), `
        <div class="acts my8">${eb("esp_scan_nodes", esc(s.esp_scan), { cls: "pri", ic: coreBusy ? icon("refresh", 14, "spin") : icon("magnify", 14), dis: coreBusy })}</div>
        ${scanCands ? (scanCands.length ? `<div class="sub-card mb10"><div class="sub-card-body">
          <div class="eco-sub-hdr">${esc(s.esp_cand_title)} (${esc(scanCands.length)})</div>
          ${scanCands.map((c) => `<div class="row"><div class="name"><b>${esc(c.name || c.node_id || c.host)}</b>${c.ble_proxy_capable ? `<span class="pill ok">${esc(s.esp_ble_proxy)}</span>` : ""}${c.supports_mesh_service ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : ""}<small><code>${esc(c.host)}:${esc(c.port ?? 6053)}</code>${c.mac ? ` · <code>${esc(c.mac)}</code>` : ""}${c.project ? ` · ${esc(c.project)}` : ""}</small></div>${c.already_added ? `<span class="pill ok">${esc(s.esp_added)}</span>` : eb("esp_add_cand", esc(s.esp_add_quick), { cls: "pri", ic: icon("plus", 14), attrs: `data-host="${esc(c.host)}" data-port="${esc(c.port ?? 6053)}" data-nid="${esc(c.node_id || "")}" data-name="${esc(c.name || "")}" data-mac="${esc(c.mac || "")}"` })}</div>`).join("")}
        </div></div>` : bannerHtml(icon, "", esc(s.probe_fail), { style: "margin-bottom:10px" })) : ""}
        <div class="form-grid">
          ${bf(esc, s.mp_host_ph, "esp_add_host", hd.esp_add_host || "", { ph: "10.0.0.60", attrs: `${NO_AUTO} inputmode="decimal"` })}
          ${bf(esc, s.haier_port, "esp_add_port", draftOr(hd, "esp_add_port", 6053), { type: "number", attrs: 'min="1" max="65535" inputmode="numeric"' })}
          ${bf(esc, s.mp_name_ph, "esp_add_name", hd.esp_add_name || "", { attrs: 'autocomplete="off"' })}
          ${bf(esc, s.mp_psk_ph, "esp_add_psk", hd.esp_add_psk || "", { type: "password", attrs: 'autocomplete="new-password"' })}
        </div>
        <div class="card-foot mt8">${eb("esp_add_node", esc(s.esp_add_btn), { cls: "pri", ic: icon("plus", 14), dis: coreBusy })}</div>`,
      { bind: "lazy.ecosystems.esp_add_open", open: !!(hd.esp_add_open || scanCands), style: "margin:12px 0" }) : "";
    const yamlFiles = Array.isArray(hd.esp_yaml_files) ? hd.esp_yaml_files : null;
    const yamlCur = String(hd.esp_yaml_file || "").trim();
    const yamlBusy = !!(busy && busy.has("esp_yaml"));
    const yamlV = hd.esp_yaml_val || null;
    const yamlTpls = isZh
      ? [["esp32_ble_mesh", "ESP32 蓝牙 Mesh 代理"], ["esp32_sensor", "ESP32 传感器"], ["esp8266_switch", "ESP8266 开关"]]
      : [["esp32_ble_mesh", "ESP32 BLE Mesh Proxy"], ["esp32_sensor", "ESP32 Sensor"], ["esp8266_switch", "ESP8266 Switch"]];
    const yamlPanel = enabled && yamlDir ? ecoBox(icon, "text-box-outline", 15, esc(s.esp_yaml_title), `
        <div class="acts my8">
          ${eb("esp_yaml_list", esc(s.esp_yaml_refresh), { cls: "pri", ic: icon("refresh", 14, yamlBusy ? "spin" : ""), dis: yamlBusy })}
        </div>
        <div class="form-grid mb8">
          ${bf(esc, s.esp_yaml_file, "esp_yaml_new_name", hd.esp_yaml_new_name || "", { ph: "living-sensor.yaml", attrs: NO_AUTO })}
          ${bs(esc, s.esp_yaml_tpl, "esp_yaml_tpl", draftOr(hd, "esp_yaml_tpl", "esp32_ble_mesh"), yamlTpls)}
        </div>
        <div class="acts mb8">
          ${eb("esp_yaml_create", esc(s.esp_yaml_create), { cls: "pri", ic: icon("plus", 14), dis: yamlBusy })}
        </div>
        ${hd.esp_yaml_err ? bannerHtml(icon, "err", esc(hd.esp_yaml_err), { style: "margin:0 0 8px" }) : ""}
        ${yamlFiles ? (yamlFiles.length ? `<div class="sub-card mb10"><div class="sub-card-body">
          ${yamlFiles.map((f) => `<div class="row"><div class="name"><b><code>${esc(f.filename)}</code></b>
            ${f.is_secret ? `<span class="pill warn">${esc(s.esp_yaml_secret)}</span>` : ""}
            ${f.is_include ? `<span class="pill">${esc(s.esp_yaml_inc)}</span>` : ""}
            ${f.has_ble_proxy ? `<span class="pill ok">${esc(s.esp_ble_proxy)}</span>` : ""}
            ${f.has_mesh_adv ? `<span class="pill ok">${esc(s.esp_mesh_adv)}</span>` : ""}
            <small>${f.friendly_name ? `${esc(f.friendly_name)} · ` : ""}${f.host ? `<code>${esc(f.host)}</code> · ` : ""}<span class="num">${esc(f.size ?? 0)} B</span></small></div>
            <span class="acts">
              ${!f.is_secret ? eb("esp_yaml_open", esc(s.esp_yaml_edit), { ic: icon("tune", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
              ${!f.is_secret && !f.is_include ? eb("esp_yaml_validate", esc(s.esp_yaml_validate), { ic: icon("check", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
              ${!f.is_secret && !f.is_include ? eb("esp_yaml_delete", "", { cls: "danger-ghost", ic: icon("delete-outline", 14), attrs: `data-file="${esc(f.filename)}"`, dis: yamlBusy }) : ""}
            </span></div>`).join("")}
        </div></div>` : `<p class="muted" style="margin:6px 0;font-size:12px">${esc(s.esp_yaml_none)}</p>`) : ""}
        ${yamlCur ? `<div class="sub-card"><div class="sub-card-body">
          <div class="eco-sub-hdr" style="display:flex;align-items:center;gap:8px"><code>${esc(yamlCur)}</code><span class="sp"></span>
            ${eb("esp_yaml_save", esc(s.save), { cls: "pri", ic: icon("check", 14), dis: yamlBusy })}
            ${eb("esp_yaml_validate", esc(s.esp_yaml_validate), { ic: icon("tune", 14), attrs: `data-file="${esc(yamlCur)}"`, dis: yamlBusy })}
            ${eb("esp_yaml_close", esc(s.esp_yaml_close), { dis: yamlBusy })}
          </div>
          <label class="field span2"><textarea class="mono" rows="16" spellcheck="false" data-bind="lazy.ecosystems.esp_yaml_content" style="width:100%;font-size:12px;line-height:1.45">${esc(hd.esp_yaml_content || "")}</textarea></label>
        </div></div>` : ""}
        ${yamlV ? bannerHtml(icon, yamlV.ok ? "ok" : "err", `${esc(yamlV.ok ? s.esp_yaml_valid_ok : (yamlV.error || s.esp_yaml_valid_fail))}${yamlV.output ? `<pre style="margin:6px 0 0;max-height:180px;overflow:auto">${esc(yamlV.output)}</pre>` : ""}`, { style: "margin-top:8px" }) : ""}`,
      { bind: "lazy.ecosystems.esp_yaml_open", open: !!(hd.esp_yaml_open || yamlFiles || yamlCur), style: "margin:12px 0" }) : "";
    const refreshBusy = !!(busy && busy.has("esp_refresh"));
    const upRes = hd.esp_upgrade_res || null;
    const upBanner = upRes ? bannerHtml(icon, upRes.ok ? "ok" : "err", esc(upRes.msg || ""), { style: "margin:0 0 12px" }) : "";
    return `
<article class="card ${tab ? "" : "mt"}">
  <h2>${icon("power-socket-eu", 20)}<span>${esc(s.esp_title)}</span>
    ${enabled
      ? `<span class="pill pri num">${counts.esphome_connected || 0} / ${counts.esphome || 0}</span>`
      : dotPill(esc(s.disabled_badge), "warn")}
    ${enabled && vers.cli_version ? `<span class="pill num">CLI ${esc(vers.cli_version)}</span>` : ""}
    ${enabled && vers.api_version ? `<span class="pill num">API ${esc(vers.api_version)}</span>` : ""}
    <span class="sp"></span>
    <span class="acts">
      ${enabled ? eb("esp_upgrade_core", esc(s.upgrade_core), { ic: coreBusy ? icon("refresh", 14, "spin") : "", dis: coreBusy }) : ""}
      ${eb("esp_refresh", esc(s.refresh), { ic: icon("refresh", 15, refreshBusy ? "spin" : ""), dis: refreshBusy })}
    </span>
  </h2>
  <p class="muted mb12" style="margin-top:0;font-size:13px">${esc(s.esp_hint)}</p>
  <div class="form-grid mb12">
    <div class="field span2">${swRow('data-bind="esp.enabled"', enabled, s.esp_enabled, esc)}</div>
    ${enabled ? `
    ${fieldHtml(esc(s.yaml_dir), `<input data-bind="esp.yaml_dir" value="${esc(yamlDir)}" placeholder="${esc(s.yaml_ph)}" ${NO_AUTO}>`)}
    ${fieldHtml(esc(s.idle_ttl), `<input type="number" data-bind="esp.idle_ttl_s" value="${esc(idleTtl)}" min="10" max="3600" inputmode="numeric">`)}
    <div class="field span2">${swRow('data-bind="esp.persistent"', persistent, s.persistent, esc)}</div>` : ""}
  </div>
  ${enabled ? `<p class="muted mb12" style="margin-top:0;font-size:12px">${esc(s.esp_arm_hint)}</p>` : `<p class="muted mb12" style="margin-top:0;font-size:13px">${esc(s.esp_disabled_hint)}</p>`}
  ${upBanner}
  <div class="card-foot" style="margin-bottom:${enabled ? "14px" : "0"}">
    <button type="button" class="btn sm pri" data-a="esp_save">${icon("check", 15)}${esc(s.save)}</button>
  </div>
  ${scanPanel}
  ${yamlPanel}
  ${nodeCards}
</article>${tab === "esphome" ? renderMeshPoolCard(data, hd, busy, s, esc, icon) : ""}`;
  })() : "";

  const appCard = show("appliances") ? (() => {
    const appSources = data.appliance_sources || {};
    const hcSrc = appSources.home_connect || {};
    const stSrc = appSources.smartthings || {};
    const haierSrc = appSources.haier || {};
    const haierCount = Number(haierSrc.count || (data.haier_lan || []).length || 0);
    const hcLanCnt = ((data.lan_brands?.brands?.homeconnect?.devices) || []).length;
    const srcPill = (src, count) => src.configured
      ? `<span class="pill ok num">${esc(s.app_ready)}${count ? ` (${count})` : ""}</span>`
      : `<span class="pill">${esc(s.app_via_ha)}</span>`;
    const appSourcesRow = `${bannerHtml(icon, "", esc(s.app_sources_hint), { style: "margin-bottom:10px" })}
    <div class="eco-grid mb12">
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_hc_name)}</b>${hcLanCnt > 0 ? `<span class="pill ok num">${esc(isZh ? `LAN 直连 (${hcLanCnt})` : `LAN Direct (${hcLanCnt})`)}</span>` : ""}${srcPill(hcSrc, hcSrc.count || 0)}<span class="sp"></span>
        <a class="btn sm" href="/config/integrations/dashboard/add?domain=home_connect" target="_top" rel="noopener noreferrer">${icon("plus", 14)}${esc(s.app_hc_add)}</a>
      </div>
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_st_name)}</b>${srcPill(stSrc, stSrc.count || 0)}<span class="sp"></span>
        <a class="btn sm" href="/config/integrations/dashboard/add?domain=smartthings" target="_top" rel="noopener noreferrer">${icon("plus", 14)}${esc(s.app_st_add)}</a>
      </div>
      <div class="sub-card" style="padding:10px 12px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <b>${esc(s.app_haier_name)}</b>${srcPill(haierSrc, haierCount)}<span class="sp"></span>
        <span class="muted" style="font-size:12px">${esc(s.app_haier_desc)}</span>
      </div>
    </div>`;

    const hcBusy = busy && busy.has("hc_lan");
    const hcOauthUrl = safeHrefUrl(hd.hc_oauth_url);
    const hcRes = hd.hc_res || null;
    const hcLanSec = ecoBox(icon, "lan-connect", 15, esc(s.hc_lan_title), `
        <div class="form-grid my10">
          ${bs(esc, s.hc_region, "hc_region", hd.hc_region || "cn", [["cn", "中国大陆 (api.home-connect.cn)"], ["eu", "Europe (EU)"], ["na", "North America (NA)"]])}
          ${bf(esc, s.hc_oauth_code, "hc_oauth_code", hd.hc_oauth_code || "", { fCls: "span2", ph: "hcauth://auth/prod?code=...", attrs: 'autocomplete="off"' })}
        </div>
        <div class="acts mb8">
          ${eb("hc_oauth_start", esc(s.hc_oauth_start), { ic: icon("lan-connect", 14), dis: hcBusy })}
          ${hcOauthUrl ? `<a class="btn sm pri" href="${esc(hcOauthUrl)}" target="_blank" rel="noopener noreferrer">${esc(s.hc_oauth_open)} ↗</a>` : ""}
          ${eb("hc_oauth_submit", esc(s.hc_oauth_submit), { cls: "pri", ic: icon("check", 14), dis: hcBusy || !hd.hc_oauth_code })}
        </div>
        <div class="form-grid mt8">
          ${fieldHtml(esc(s.hc_import_lbl), `<textarea rows="2" data-bind="lazy.ecosystems.hc_profile_raw" placeholder="{ ... } 或 Base64 .zip" spellcheck="false">${esc(hd.hc_profile_raw || "")}</textarea>`, "span2")}
        </div>
        <div class="acts mt8">
          ${eb("hc_import_profile", esc(s.hc_import_btn), { ic: icon("home-import-outline", 14), dis: hcBusy })}
          ${eb("eco_tab", `${esc(isZh ? "查看已配置的局域网直连设备" : "Manage Configured LAN Devices")}${hcLanCnt > 0 ? ` (${hcLanCnt})` : ""}`, { ic: icon("lan-connect", 14), attrs: 'data-tab="lan_brands"' })}
        </div>
        ${hcRes ? bannerHtml(icon, hcRes.ok ? "ok" : "err", `${esc(hcRes.msg || (hcRes.ok ? s.hc_oauth_ok : s.probe_fail))}${hcRes.ok && hcOauthUrl ? ` <a href="${esc(hcOauthUrl)}" target="_blank" rel="noopener noreferrer" style="text-decoration:underline;font-weight:600;margin-inline-start:6px">${esc(s.hc_oauth_open)} ↗</a>` : ""}`, { style: "margin-top:8px" }) : ""}`,
      { bind: "lazy.ecosystems.hc_open", open: !!hd.hc_open, pill: hcLanCnt > 0 ? `<span class="pill ok num">${hcLanCnt}</span>` : "", style: "margin-top:12px" });

    return `
<article class="card mt">
  <h2>${icon("home-automation", 20)}<span>${esc(s.appliances_title)}</span><span class="sp"></span><span class="pill pri num">${(data.appliances || []).length}</span></h2>
  ${appSourcesRow}
  ${renderHaCards(data.appliances || [], s.no_appliances, "home-automation", s, { esc, icon, isZh })}
  ${hcLanSec}
  ${renderPanasonicChinaSection(data, hd, busy, s, esc, icon, isZh)}
  ${renderHaierSection(data, hd, haierProbe, busy, s, esc, icon)}
</article>`;
  })() : "";

  const unifiedCams = buildUnifiedCameras(data);
  const camCard = show("cameras") ? (() => {
    const hkGuide = subBox(icon, false, `${icon("information-outline", 16)}<span>${esc(s.hk_guide_title)}</span>`, `<ul style="margin:0;padding-inline-start:18px;font-size:12.5px;display:grid;gap:6px">${(s.hk_guide_steps || []).map((step) => `<li>${esc(step)}</li>`).join("")}</ul>`, "", "margin-top:12px");
    const camGrid = renderUnifiedCameras(data, hd, busy, s, { esc, icon, isZh, rtcEid: hd.eco_rtc_eid || "", rtcSt: hd.eco_rtc_st || "", rtcErr: hd.eco_rtc_err || "", unified: unifiedCams, panel });
    return `
<article class="card mt">
  <h2>${icon("camera-outline", 20)}<span>${esc(s.cameras_title)}</span><span class="sp"></span><span class="pill pri num">${unifiedCams.length}</span></h2>
  ${camGrid}
  ${hkGuide}
</article>${!hasProtos && (data.ble || []).length ? `
<article class="card mt">
  <h2>${icon("bluetooth", 20)}<span>${esc(s.ble_title)}</span><span class="sp"></span><span class="pill pri num">${data.ble.length}</span></h2>
  ${renderHaCards(data.ble, s.no_ble, "bluetooth", s, { esc, icon, isZh })}
</article>` : ""}`;
  })() : "";

  const bridgeCard = show("bridge") ? `${renderSmartCoreCard({ busy, esc, icon, lang, panel })}${renderBridgeCard(data, hd, busy, s, esc, icon, tab, isZh)}` : "";

  return `${cssHtml}<div class="eco-page">${bannerHtml(icon, "", esc(s.zero_banner), { size: undefined })}
<div class="chips rooms">${tabBtn("", s.tab_all, null)}${tabBtn("lan_brands", s.tab_lan_brands, counts.lan_brands || 0)}${hasProtos ? tabBtn("protocols", s.tab_protocols, protoTotal) : ""}${tabBtn("esphome", s.tab_esphome, counts.esphome || 0)}${tabBtn("appliances", s.tab_appliances, counts.appliances || 0)}${tabBtn("cameras", s.tab_cameras, Math.max(counts.cameras || 0, unifiedCams.length))}${tabBtn("bridge", s.tab_bridge, null)}</div>
${(!tab || tab === "esphome" || tab === "bridge") ? renderProactiveDiagnosticsCard({ diag: hd.proactive_diag || data.proactive_diag || null, busy, esc, icon, lang, panel }) : ""}
${lanBrandsCard}
${protoCards}
${espCard}
${appCard}
${camCard}
${bridgeCard}${renderBrandSetupDrawer({ hd, brandOrder: LAN_BRAND_ORDER, brandMeta: LAN_BRAND_META, busy, esc, icon, lang, panel })}</div>`;
}


export async function handleAction({ fn, el, ds, panel, WS }) {
  const s = panel._s;
  const d = lazyDraft(panel, "ecosystems");
  const eco = (s.eco = s.eco || {});
  const locStr = loc(panel._effLang && panel._effLang());
  const ecoWs = (protocol, action, extra) => panel._ws(WS.ECOSYSTEM_ACTION, { protocol, action, ...extra });
  const espWs = (action, extra) => panel._ws(WS.ESPHOME_ACTION, { action, ...extra });
  const ctx = { fn, el, ds, panel, WS, s, d, eco, locStr, ecoWs, espWs };
  let res = await handleEcoMediaAction(ctx);
  if (res !== UNHANDLED) return res;
  res = await handleEcoCuratorAction(ctx);
  if (res !== UNHANDLED) return res;
  return handleEcoDevicesAction(ctx);
}

export function renderHomekitAccModeBanner(b, needAcc, s, icon, esc, bannerHtml) {
  const isAccMode = String(b.mode || "bridge").toLowerCase() === "accessory";
  return isAccMode
    ? `<div class="banner ok" style="margin:6px 0">${icon("check", 16)}<div><b>${esc(s.hk_acc_mode_ok)}</b></div></div>`
    : (needAcc.length ? bannerHtml(icon, "warn", `<b>${esc(s.hk_need_acc_mode)} (${needAcc.length}):</b> <code>${esc(needAcc.slice(0, 6).join(", "))}${needAcc.length > 6 ? "…" : ""}</code>`, { style: "margin:6px 0" }) : "");
}
