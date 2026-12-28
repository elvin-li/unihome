// Lazy-loaded device control and settings dialog view.
import { ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtEventTime, fmtLocalFullTime, fmtMs, fmtScaledValUnit, fmtUnit, fmtUptime, hasValState, isIsoTimestamp, isZhLang, lazyDraft, opt, stopAllHaWebRtc } from "./view-utils.js";
import { DRAWER_STYLES } from "./device-drawer.js";
import { TOPO_CSS, renderDeviceMiniTopology } from "./device-topology.js";
import { ACTIVE_ST, _aqKind, cleanEntName, connLabel, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isIdleCountdownEnt, loc, renderFaultPill } from "./device-view-i18n.js";
import { ctlBlock, db, entIcon, entState, fmtEventParts, haInfoBtn, initDialog, iosGroup, onPreviewInput, renderControlRow, rgbToHex, sb, srow } from "./device-view-controls.js";
import { buildHeroStrip, renderCateyeHero, renderHero, renderRtcStageBox } from "./device-view-hero.js";
import { _extractHtEntities, _renderHtChartCard, isTempHumidityDevice, renderTempHumiditySection } from "./device-view-charts.js";
import { _STATELESS_CTL_PLATFORMS, _renderControlStatusSection, _renderDeviceClipsCard, _renderDeviceLogCard, _resolveArchiveCam } from "./device-view-logs.js";
import { _collectHomeRoomCatalog, _renderDlgLayoutBtn, _roomHomeCandidates, classifyDeviceEntities, renderAirQualityStage, renderDeviceLightGroupSection, renderDevicePrefsDialog, renderDispBlock, renderLightGroupMembersControl } from "./device-view-prefs.js";
import { handleAction, handleChange, loadDeviceExtendedDetail } from "./device-view-actions.js";

export {
  classifyDeviceEntities, fmtBytes, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtScaledValUnit,
  fmtSwingMode, fmtUnit, fmtUptime, fmtWhMode, fmtWhStatus, handleAction, handleChange,
  initDialog, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isIdleCountdownEnt,
  isTempHumidityDevice, loadDeviceExtendedDetail, onPreviewInput, renderAirQualityStage,
  renderDevicePrefsDialog, renderFaultPill,
};

export const STYLES = `
.dlg-scrim{position:fixed;inset:0;z-index:9998;background:light-dark(rgba(15,23,42,.38),rgba(2,6,23,.68));backdrop-filter:blur(4px);touch-action:none}
.dlg-scrim[hidden]{display:none !important}
dialog.dev-dlg{padding:0;border:1px solid color-mix(in oklab,var(--uh-div) 92%,transparent);border-radius:24px;background:#f4f6f9;background:var(--primary-background-color,var(--uh-s0,#f4f6f9));color:#1a202c;color:var(--primary-text-color,var(--uh-pt,#1a202c));width:min(94vw,600px);max-width:600px;height:fit-content;max-height:min(90vh,860px);max-height:min(90dvh,860px);box-shadow:0 8px 24px rgba(15,23,42,.14);margin:auto;overflow:hidden;overscroll-behavior:contain}
dialog.dev-dlg[open]{display:flex;flex-direction:column;opacity:1;transform:none;animation:uhDlgIn .18s cubic-bezier(.22,1,.36,1)}
dialog.dev-dlg[open]:empty{display:none !important}
dialog.dev-dlg[open]:not(:modal){position:fixed;inset:0;z-index:9999;margin:auto}
dialog.dev-dlg.ios-sheet[open]{position:fixed;top:auto;left:0;right:0;bottom:0;z-index:9999;width:100%;max-width:100%;height:85vh;height:85dvh;max-height:92vh;max-height:92dvh;margin:0;border-radius:24px 24px 0 0;border-bottom:0;box-shadow:none;display:flex !important;flex-direction:column !important;opacity:1 !important;transform:none !important;animation:none !important;visibility:visible !important;-webkit-transform:translateZ(0)}
dialog.dev-dlg.ios-sheet .dlg-grab{display:block;width:40px;height:4px;margin:10px auto 0}
@keyframes uhDlgIn{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
dialog.dev-dlg:modal{overscroll-behavior:contain}
dialog.dev-dlg::backdrop{background:rgba(15,23,42,.38);backdrop-filter:blur(4px);overflow:hidden;overscroll-behavior:contain}
.dlg-shell{--dlg-acc:var(--uh-pri);display:flex;flex-direction:column;flex:1 1 auto;min-height:0;max-height:100%;width:100%;font-variant-numeric:tabular-nums}
.dlg-grab{display:none;width:36px;height:4px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 30%,transparent);margin:8px auto -2px;flex:none}
.mi-topbar{display:flex;align-items:center;gap:12px;padding:15px 16px 12px;background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border-bottom:1px solid var(--uh-div);flex:none}
.dlg-shell.lit .mi-topbar{background:color-mix(in oklab,var(--dlg-acc) 6%,var(--uh-s1))}
.dlg-ic{width:44px;height:44px;border-radius:14px;display:flex;align-items:center;justify-content:center;background:color-mix(in oklab,var(--dlg-acc) 13%,transparent);color:var(--dlg-acc);border:1px solid color-mix(in oklab,var(--dlg-acc) 22%,transparent);flex:none;transition:background .2s,color .2s,border-color .2s}
.dlg-ic.act{background:var(--dlg-acc);color:#fff;border-color:transparent}
.dlg-hd-txt{flex:1;min-inline-size:0}
.dlg-hd-txt h1{font-size:17px;font-weight:650;margin:0;line-height:1.22;letter-spacing:-.015em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dlg-sub{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:4px;font-size:11.5px;color:var(--uh-sec)}
.dlg-sub :is(.pill,.badge){align-self:center;display:inline-flex;align-items:center;min-height:22px;padding:2px 9px;border-radius:999px;font-size:11.5px;line-height:1.2}
.dlg-close,.dlg-fav,.dlg-layout{width:32px;height:32px;border-radius:50%;border:0;background:color-mix(in oklab,var(--uh-sec) 11%,transparent);color:var(--uh-sec);display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:none;transition:background .15s,color .15s,transform .12s}
.dlg-close:hover,.dlg-fav:hover,.dlg-layout:hover{background:color-mix(in oklab,var(--uh-sec) 20%,transparent);color:var(--primary-text-color,var(--uh-pt))}
.dlg-fav.on,.dlg-layout.on{background:color-mix(in oklab,var(--dlg-acc) 18%,transparent);color:var(--dlg-acc)}
@media (max-width:859px){.dlg-layout{display:none}}
.dev-tabs{display:flex;align-items:stretch;gap:4px;padding:0 14px;background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border-bottom:1px solid var(--uh-div);overflow-x:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch;flex:none;scrollbar-width:none}.dev-tabs::-webkit-scrollbar{display:none}
.dev-tabs [role="tab"]{position:relative;flex:1 1 auto;justify-content:center;display:inline-flex;align-items:center;gap:5px;background:none;border:0;color:var(--uh-sec);font:inherit;font-size:13px;font-weight:500;min-height:42px;padding:10px 9px;cursor:pointer;white-space:nowrap;transition:color .15s,background .15s}
.dev-tabs [role="tab"]:hover{color:var(--primary-text-color,var(--uh-pt))}
.dev-tabs [role="tab"][aria-selected="true"]{color:var(--uh-pri);font-weight:600}
.dev-tabs [role="tab"][aria-selected="true"]::after{content:"";position:absolute;inset-inline:10px;bottom:0;border-block-end:2.5px solid currentColor;border-radius:2px}
.dev-tabs .tcnt{font-size:10.5px;padding:1px 6px;border-radius:999px;background:color-mix(in oklab,currentColor 12%,transparent)}
.dlg-body{flex:1 1 auto;min-height:0;overflow-y:auto;scrollbar-gutter:stable;-webkit-overflow-scrolling:touch;padding:15px 16px calc(22px + env(safe-area-inset-bottom,0px));display:flex;flex-direction:column;gap:12px;touch-action:pan-y;overscroll-behavior:contain}
.dlg-body>*{flex:none}
.dlg-foot{display:flex;justify-content:flex-end;align-items:center;gap:8px;padding:12px 16px calc(12px + env(safe-area-inset-bottom,0px));background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border-top:1px solid var(--uh-div);flex:none}
.prefs-rooms .ios-row{padding:8px 14px}
.lg-list{max-height:240px;overflow-y:auto;border:1px solid var(--uh-div);border-radius:12px;background:color-mix(in oklab,var(--uh-s0) 76%,var(--uh-s1))}
.lg-pick-row{display:flex;align-items:center;gap:6px;padding-inline-end:8px;border-bottom:1px solid color-mix(in oklab,var(--uh-div) 70%,transparent)}
.lg-pick-row:last-child{border-bottom:none}
.lg-pick{display:flex;align-items:center;gap:10px;padding:8px 12px;cursor:pointer;border-bottom:1px solid color-mix(in oklab,var(--uh-div) 70%,transparent);font-size:13px}
.lg-pick-row .lg-pick{flex:1;min-width:0;border-bottom:none}
.lg-pick:last-child{border-bottom:none}
.lg-pick:hover{background:color-mix(in oklab,var(--dlg-acc) 7%,transparent)}
.lg-pick input[type=checkbox]{width:17px;height:17px;accent-color:var(--dlg-acc);flex:none;cursor:pointer}
.lg-meta{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.lg-meta b{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lg-chips{display:flex;flex-wrap:wrap;gap:6px}
.lg-mem-acts{display:flex;align-items:center;gap:6px;flex:none}
.lg-set-btn{flex:none;white-space:nowrap}
.lg-sel-extra{display:grid;gap:6px}
.dlg-backbar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:8px 16px;background:color-mix(in oklab,var(--dlg-acc) 7%,var(--uh-s1));border-bottom:1px solid var(--uh-div);flex:none}
.dlg-back-btn{max-width:100%;min-width:0;display:inline-flex;align-items:center;gap:4px}
.dlg-back-btn span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lg-back-ic{transform:scaleX(-1);flex:none}
:dir(rtl) .lg-back-ic{transform:none}
.dlg-back-eid{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px}
@supports (container-type:scroll-state){
  .dlg-body{container-type:scroll-state}
  .dlg-body::before,.dlg-body::after{content:"";display:block;position:sticky;flex:none;height:10px;z-index:2;pointer-events:none;opacity:0;transition:opacity .2s}
  .dlg-body::before{top:-15px;margin:-15px -16px -10px;background:radial-gradient(farthest-side at 50% 0,rgba(15,23,42,.12),transparent)}
  .dlg-body::after{bottom:-22px;margin:-10px -16px -22px;background:radial-gradient(farthest-side at 50% 100%,rgba(15,23,42,.12),transparent)}
  @container scroll-state(scrollable:block-start){.dlg-body::before{opacity:1}}
  @container scroll-state(scrollable:block-end){.dlg-body::after{opacity:1}}
}
.mi-stage,.ios-group,.bento-tile,.dev-fold{background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border:1px solid color-mix(in oklab,var(--uh-div) 92%,transparent);overflow:hidden}
.mi-stage{position:relative;border-radius:20px;padding:18px;display:grid;gap:14px}
.mi-stage.lit{background:color-mix(in oklab,var(--orb-c,var(--dlg-acc)) 6%,var(--uh-s1));border-color:color-mix(in oklab,var(--orb-c,var(--dlg-acc)) 28%,var(--uh-div))}
.mi-stage-top{display:flex;align-items:center;gap:15px}
.mi-lamp-orb{width:68px;height:68px;border-radius:50%;display:flex;align-items:center;justify-content:center;background:color-mix(in oklab,var(--uh-sec) 10%,var(--uh-s1));color:var(--uh-sec);border:1px solid color-mix(in oklab,var(--uh-div) 92%,transparent);flex:none;transition:background .2s,color .2s,border-color .2s}
.mi-lamp-orb.on{background:color-mix(in oklab,var(--orb-c,var(--dlg-acc)) 16%,var(--uh-s1));color:color-mix(in oklab,var(--orb-c,var(--dlg-acc)) 80%,var(--primary-text-color,var(--uh-pt)));border-color:color-mix(in oklab,var(--orb-c,var(--dlg-acc)) 36%,var(--uh-div))}
.mi-stage-kpi{flex:1;min-inline-size:0}
.mi-stage-kpi .big{font-size:28px;font-weight:700;letter-spacing:-.025em;line-height:1.1}
.mi-stage-kpi .sub{font-size:12.5px;color:var(--uh-sec);margin-top:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.mi-pwr{width:46px;height:46px;border-radius:50%;border:1px solid var(--uh-div);background:var(--uh-s2);color:var(--uh-sec);font-size:18px;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:none;transition:background .15s,color .15s,border-color .15s}
.mi-pwr:hover:not([disabled]){border-color:color-mix(in oklab,var(--dlg-acc) 45%,var(--uh-div));color:var(--primary-text-color,var(--uh-pt))}
.mi-pwr.on{background:var(--dlg-acc);border-color:transparent;color:#fff;box-shadow:0 2px 8px color-mix(in oklab,var(--dlg-acc) 32%,transparent)}
.mi-scenes{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
.mi-scene{display:flex;flex-direction:column;align-items:center;gap:5px;padding:10px 6px;border-radius:14px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s0) 78%,var(--uh-s1));color:var(--primary-text-color,var(--uh-pt));font:inherit;font-size:12px;font-weight:500;cursor:pointer;transition:background .15s,color .15s,border-color .15s}
.mi-scene:hover{border-color:color-mix(in oklab,var(--dlg-acc) 45%,var(--uh-div));background:color-mix(in oklab,var(--dlg-acc) 9%,var(--uh-s1))}
.mi-scene.on{border-color:var(--dlg-acc);background:color-mix(in oklab,var(--dlg-acc) 14%,var(--uh-s1));color:var(--dlg-acc);font-weight:600}
.uh-ctl-block{display:grid;gap:7px}
.uh-ctl-hd{display:flex;align-items:center;gap:7px;font-size:13px;font-weight:500;color:var(--primary-text-color,var(--uh-pt))}
.uh-ctl-hd output{margin-inline-start:auto;flex:none;white-space:nowrap;font-weight:600;font-size:12.5px;color:var(--dlg-acc)}
.uh-slider{-webkit-appearance:none;appearance:none;box-sizing:border-box;width:100%;height:34px;min-height:0;padding:0 5px;border-radius:12px;border:1px solid color-mix(in oklab,var(--uh-div) 86%,transparent);background-origin:padding-box;background-clip:padding-box;background-repeat:no-repeat;overflow:hidden;background-image:linear-gradient(90deg,color-mix(in oklab,var(--dlg-acc) 76%,transparent) calc(16px + (100% - 32px) * var(--p,.5)),color-mix(in oklab,var(--uh-sec) 12%,transparent) calc(16px + (100% - 32px) * var(--p,.5)));cursor:pointer}
.uh-slider.kt{background-image:linear-gradient(90deg,hsl(30 95% 68%),hsl(42 85% 95%) 50%,hsl(206 92% 76%))}
.uh-slider::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:22px;height:22px;border-radius:50%;background:#fff;border:1.5px solid color-mix(in oklab,var(--uh-div) 75%,var(--primary-text-color,var(--uh-pt)))}
.uh-slider::-moz-range-track{background:transparent;border:none}
.uh-slider::-moz-range-thumb{width:22px;height:22px;border-radius:50%;background:#fff;border:1.5px solid color-mix(in oklab,var(--uh-div) 75%,var(--primary-text-color,var(--uh-pt)))}
.uh-slider.kt::-webkit-slider-thumb,.uh-slider.kt::-moz-range-thumb{box-shadow:0 1px 3px rgba(0,0,0,.35)}
.uh-slider:focus-visible{outline:2px solid var(--dlg-acc);outline-offset:2px}
:dir(rtl) .uh-slider:not(.kt){background-image:linear-gradient(-90deg,color-mix(in oklab,var(--dlg-acc) 76%,transparent) calc(16px + (100% - 32px) * var(--p,.5)),color-mix(in oklab,var(--uh-sec) 12%,transparent) calc(16px + (100% - 32px) * var(--p,.5)))}
:dir(rtl) .mi-rtl-flip{transform:scaleX(-1)}
.ios-row select,.uh-ctl-block select{min-inline-size:0;max-inline-size:min(196px,48%);min-height:34px;padding:5px 10px;font-size:13px;overflow:hidden;text-overflow:ellipsis}
.dev-srow select{flex:1 1 0%;min-inline-size:0;max-inline-size:100%}
.swatch.on{outline:2px solid var(--dlg-acc);outline-offset:2px}
.mi-cam-wrap{position:relative;border-radius:14px;overflow:hidden;border:1px solid var(--uh-div);background:#0b1220;aspect-ratio:16/9;display:flex;align-items:center;justify-content:center}
.mi-cam-img,.mi-cam-video{width:100%;height:100%;flex:none;object-fit:cover;display:block;cursor:pointer;background:#0b1220}
.mi-cam-overlay{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;padding:12px;text-align:center;color:#e2e8f0;background:linear-gradient(180deg,rgba(15,23,42,.35),rgba(15,23,42,.72))}
.mi-cam-badge{position:absolute;top:10px;inset-inline-start:10px;z-index:2;padding:3px 9px;border-radius:999px;font-size:11px;font-weight:600;background:rgba(15,23,42,.74);color:#f8fafc;backdrop-filter:blur(4px);pointer-events:none}
.mi-cam-badge[hidden]{display:none !important}
.mi-ptz{display:grid;grid-template-columns:repeat(3,36px);gap:4px;justify-content:center}
.mi-resn-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px}
.mi-resn{border:1px solid var(--uh-div);border-radius:12px;padding:10px 12px;background:color-mix(in oklab,var(--uh-s0) 72%,var(--uh-s1));display:grid;gap:8px}
.mi-chip-row{display:flex;flex-wrap:wrap;gap:6px}
.swatches{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.swatch{width:28px;height:28px;border-radius:50%;border:2px solid color-mix(in oklab,var(--uh-div) 82%,transparent);cursor:pointer;padding:0;transition:transform .14s}
.swatch:hover{transform:scale(1.1)}
.dev-color{width:34px;height:28px;min-height:0;padding:2px;border-radius:8px;cursor:pointer}
.mi-curtain-box{position:relative;height:84px;border-radius:14px;background:color-mix(in oklab,var(--uh-sec) 10%,transparent);border:1px solid var(--uh-div);overflow:hidden;display:flex;justify-content:space-between;align-items:stretch}
.mi-curt-l,.mi-curt-r{height:100%;background:repeating-linear-gradient(90deg,color-mix(in oklab,var(--dlg-acc) 26%,var(--uh-s1)) 0 10px,color-mix(in oklab,var(--dlg-acc) 40%,var(--uh-s1)) 10px 18px);transition:width .25s ease}
.mi-curt-val{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:20px;font-weight:700;pointer-events:none}
.mi-paddles{display:grid;grid-template-columns:repeat(auto-fit,minmax(108px,1fr));gap:10px}
.mi-paddle{display:flex;flex-direction:column;align-items:center;justify-content:space-between;min-height:112px;padding:12px 10px;border-radius:16px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s0) 75%,var(--uh-s1));cursor:pointer;transition:background .15s,border-color .15s}
.mi-paddle.on{border-color:color-mix(in oklab,var(--dlg-acc) 55%,var(--uh-div));background:color-mix(in oklab,var(--dlg-acc) 11%,var(--uh-s1))}
.mi-paddle-led{width:28px;height:4px;border-radius:999px;background:color-mix(in oklab,var(--uh-sec) 26%,transparent)}
.mi-paddle.on .mi-paddle-led{background:var(--dlg-acc)}
.mi-metric-strip{display:flex;flex-wrap:wrap;gap:8px}
.mi-metric-strip.cols2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.mi-metric{display:inline-flex;align-items:center;gap:6px;padding:6px 10px;border-radius:11px;background:color-mix(in oklab,var(--uh-s0) 76%,var(--uh-s1));border:1px solid var(--uh-div);font-size:12px;min-width:0}
.mi-metric span:nth-child(2){flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mi-metric.pri{background:color-mix(in oklab,var(--dlg-acc) 9%,var(--uh-s1));border-color:color-mix(in oklab,var(--dlg-acc) 32%,var(--uh-div))}
.mi-seg-grid{display:flex;flex-wrap:wrap;gap:6px}
.mi-seg-btn{border-radius:999px;padding:5px 12px;min-height:30px;font-size:12.5px;font-weight:500;border-color:color-mix(in oklab,var(--uh-div) 92%,var(--uh-bdr));background:color-mix(in oklab,var(--uh-s0) 72%,var(--uh-s2));color:var(--primary-text-color,var(--uh-pt))}
.mi-seg-btn:hover:not([disabled]){border-color:color-mix(in oklab,var(--dlg-acc) 50%,var(--uh-div));background:color-mix(in oklab,var(--dlg-acc) 12%,var(--uh-s1));color:var(--dlg-acc)}
.mi-seg-btn.on,.mi-seg-btn.pri{background:var(--dlg-acc);color:#fff;border-color:transparent;font-weight:600}
.mi-seg-btn.on:hover:not([disabled]),.mi-seg-btn.pri:hover:not([disabled]){background:var(--dlg-acc);color:#fff;filter:brightness(1.06)}
.ios-group{border-radius:18px}
.ios-hd{padding:12px 16px 6px;font-size:12px;font-weight:600;color:var(--uh-sec);letter-spacing:.02em;display:flex;align-items:center;gap:6px}
.ios-row{display:grid;gap:8px;padding:11px 16px;border-top:1px solid color-mix(in oklab,var(--uh-div) 84%,transparent);transition:background .14s ease}
.ios-row[data-a]:hover{background:color-mix(in oklab,var(--dlg-acc) 6%,transparent)}
.ios-group>.ios-row:first-of-type{border-top:0}
.ios-row-top{display:flex;align-items:center;gap:11px;min-inline-size:0}
.ios-ic{width:32px;height:32px;border-radius:9px;display:flex;align-items:center;justify-content:center;background:color-mix(in oklab,var(--dlg-acc) 12%,transparent);color:var(--dlg-acc);flex:none}
.ios-info{flex:1;min-inline-size:0;display:grid;gap:2px}
.ios-info b{font-size:13.5px;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ios-info small{font-size:11.5px;color:var(--uh-sec);display:flex;align-items:center;gap:5px;flex-wrap:wrap}
.bento-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.bento-grid>:last-child:nth-child(odd),.aq-grid>:last-child:nth-child(odd){grid-column:1 / -1}
.bento-tile{border-radius:16px;padding:12px 14px;display:grid;gap:8px;min-width:0}
.bento-top{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.bento-lbl{font-size:12px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0}
.bento-val{font-size:20px;font-weight:700;line-height:1.2;display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;overflow-wrap:anywhere}
.route-flow{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 14px;border-radius:14px;background:color-mix(in oklab,var(--uh-s0) 76%,var(--uh-s1));border:1px solid var(--uh-div);font-size:12px}
.route-flow>span:first-child,.route-flow>span:last-child{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:34%}
.route-flow .pill{max-width:56%;overflow:hidden;text-overflow:ellipsis}
.route-flow .line{flex:1;height:2px;background:color-mix(in oklab,var(--uh-ok) 55%,var(--uh-div));position:relative}
.aq-stage{background:color-mix(in oklab,var(--aq-c,var(--uh-ok)) 7%,var(--uh-s1));border:1px solid color-mix(in oklab,var(--aq-c,var(--uh-ok)) 28%,var(--uh-div));border-radius:20px;padding:16px;display:grid;gap:14px}
.aq-hero{display:flex;align-items:center;gap:14px}
.aq-orb{width:64px;height:64px;border-radius:50%;display:flex;flex-direction:column;align-items:center;justify-content:center;background:color-mix(in oklab,var(--aq-c,var(--uh-ok)) 16%,var(--uh-s1));color:color-mix(in oklab,var(--aq-c,var(--uh-ok)) 82%,var(--primary-text-color,var(--uh-pt)));border:2px solid color-mix(in oklab,var(--aq-c,var(--uh-ok)) 45%,transparent);flex:none;font-weight:750;font-size:20px;line-height:1}
.aq-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.aq-card{background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border:1px solid color-mix(in oklab,var(--uh-div) 90%,transparent);border-radius:16px;padding:12px 13px;display:grid;gap:8px;min-width:0}
.aq-card.t2,.aq-card.t3{border-color:color-mix(in oklab,var(--aq-mc,#f59e0b) 42%,var(--uh-div));background:color-mix(in oklab,var(--aq-mc,#f59e0b) 5%,var(--uh-s1))}
.aq-hd{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--uh-sec);min-width:0}
.aq-hd b{color:var(--primary-text-color,var(--uh-pt));font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1}
.aq-val{display:flex;align-items:baseline;gap:4px;font-size:24px;font-weight:750;line-height:1.1;letter-spacing:-.02em}
.aq-val small{font-size:12px;font-weight:500;color:var(--uh-sec)}
.aq-bar{position:relative;height:7px;border-radius:999px;background:linear-gradient(90deg,#10b981 0 28%,#0ea5e9 34% 55%,#f59e0b 62% 80%,#ef4444 86% 100%);margin:2px 0}
.aq-bar.env{background:linear-gradient(90deg,#38bdf8 0 22%,#10b981 30% 70%,#f59e0b 78% 100%)}
.aq-dot{position:absolute;top:50%;left:clamp(4%,var(--pos,0%),96%);width:13px;height:13px;border-radius:50%;background:var(--aq-mc,#10b981);border:2.5px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.35);transform:translate(-50%,-50%)}
.aq-foot{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11px;color:var(--uh-sec)}
.ht-stage{background:color-mix(in oklab,var(--ht-c,#10b981) 7%,var(--uh-s1));border:1px solid color-mix(in oklab,var(--ht-c,#10b981) 26%,var(--uh-div));border-radius:20px;padding:16px 18px;display:grid;gap:14px}
.ht-top{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.ht-comfort{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;background:color-mix(in oklab,var(--ht-c,#10b981) 15%,transparent);color:color-mix(in oklab,var(--ht-c,#10b981) 86%,var(--primary-text-color,var(--uh-pt)))}
.ht-meta-r{display:inline-flex;align-items:center;gap:8px;font-size:11.5px;color:var(--uh-sec)}
.ht-hero-pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0;background:color-mix(in oklab,var(--uh-s0) 64%,var(--uh-s1));border:1px solid color-mix(in oklab,var(--uh-div) 86%,transparent);border-radius:16px;overflow:hidden}
.ht-hero-pair.single{grid-template-columns:minmax(0,1fr)}
.ht-hero-col{padding:14px 16px;display:grid;gap:6px;cursor:pointer;text-align:start;background:none;border:0;color:inherit;font:inherit;transition:background .15s;min-inline-size:0}
.ht-hero-col+.ht-hero-col{border-inline-start:1px solid var(--uh-div)}
.ht-hero-col:hover{background:color-mix(in oklab,var(--uh-sec) 7%,transparent)}
.ht-hero-col[aria-pressed="true"]{background:color-mix(in oklab,var(--ht-col-c,var(--dlg-acc)) 9%,transparent)}
.ht-kpi-hd{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--uh-sec);min-inline-size:0}
.ht-kpi-hd .sp{flex:1}
.ht-kpi-val{display:flex;align-items:baseline;gap:4px;font-size:36px;font-weight:750;line-height:1.05;letter-spacing:-.03em}
.ht-kpi-val small{font-size:14px;font-weight:600;color:var(--uh-sec)}
.ht-kpi-foot{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-height:22px}
.ht-trend{display:inline-flex;align-items:center;gap:3px;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:600;background:color-mix(in oklab,var(--uh-sec) 12%,transparent);color:var(--uh-sec)}
.ht-trend.up{background:color-mix(in oklab,#f97316 14%,transparent);color:#ea580c}
.ht-trend.down{background:color-mix(in oklab,#0ea5e9 14%,transparent);color:#0284c7}
.ht-chart-card{background:color-mix(in oklab,var(--uh-s1) 96%,var(--uh-s2));border:1px solid color-mix(in oklab,var(--uh-div) 92%,transparent);border-radius:18px;padding:14px 16px;display:grid;gap:12px}
.ht-chart-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.ht-seg{display:inline-flex;align-items:center;padding:2px;border-radius:10px;background:color-mix(in oklab,var(--uh-sec) 10%,transparent);gap:2px}
.ht-seg button{border:0;background:none;color:var(--uh-sec);font:inherit;font-size:12px;font-weight:500;padding:4px 10px;min-height:28px;border-radius:8px;cursor:pointer;transition:background .15s,color .15s}
.ht-seg button[aria-pressed="true"]{background:var(--uh-s1);color:var(--primary-text-color,var(--uh-pt));font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.ht-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.ht-stat{padding:8px 10px;border-radius:12px;background:color-mix(in oklab,var(--uh-s0) 72%,var(--uh-s1));border:1px solid color-mix(in oklab,var(--uh-div) 80%,transparent);display:grid;gap:2px;min-inline-size:0}
.ht-stat small{font-size:11px;color:var(--uh-sec)}
.ht-stat b{font-size:13.5px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ht-svg-wrap{position:relative;touch-action:pan-y;user-select:none}
.ht-svg{display:block;width:100%;height:auto;overflow:visible}
.ht-tooltip{position:absolute;top:6px;inset-inline-start:10px;z-index:3;pointer-events:none;padding:4px 9px;border-radius:9px;font-size:11.5px;font-weight:500;background:color-mix(in oklab,var(--uh-s1) 94%,var(--uh-s0));border:1px solid var(--uh-div);box-shadow:0 3px 10px rgba(15,23,42,.12);white-space:nowrap}
.ht-tooltip[hidden],.ht-svg [hidden]{display:none !important}
.ht-note{margin:2px 0 0;font-size:11.5px;text-align:center;color:var(--uh-sec)}
.ht-stat-pair{display:grid;gap:3px;margin-top:2px}
.ht-sv{display:flex;align-items:baseline;gap:4px;min-inline-size:0;flex-wrap:wrap}
.ht-sv b{font-size:12.5px}
.ht-sv em{font-style:normal;font-size:10.5px;color:var(--uh-sec);margin-inline-start:auto}
.ht-dot{width:6px;height:6px;border-radius:50%;flex:none;align-self:center}
.ht-ax-t{fill:light-dark(#c2410c,#fb923c)}
.ht-ax-h{fill:light-dark(#0369a1,#38bdf8)}
.ht-shimmer{height:152px;border-radius:12px;background:linear-gradient(90deg,color-mix(in oklab,var(--uh-sec) 8%,transparent) 25%,color-mix(in oklab,var(--uh-sec) 15%,transparent) 50%,color-mix(in oklab,var(--uh-sec) 8%,transparent) 75%);background-size:200% 100%;animation:htShimmer 1.3s infinite linear}
@keyframes htShimmer{0%{background-position:200% 0}100%{background-position:-200% 0}}
.ht-empty{min-height:110px;display:flex;align-items:center;justify-content:center;font-size:12.5px;color:var(--uh-sec);border-radius:12px;border:1px dashed var(--uh-div)}
.dev-fold{border-radius:16px}
.dev-fold summary{list-style:none;cursor:pointer;padding:12px 16px;font-size:13px;font-weight:500;display:flex;align-items:center;gap:8px}
.dev-fold summary::-webkit-details-marker{display:none}
.dev-fold-body{padding:12px 16px 16px;border-top:1px solid var(--uh-div);display:grid;gap:10px}
.raw-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.dev-presets{display:flex;flex-wrap:wrap;gap:6px}
.dev-srow{display:flex;align-items:center;gap:10px;font-size:13px}
.dev-srow .uh-slider{flex:1;min-width:0}
.dev-srow output{flex:none;white-space:nowrap;min-width:56px;text-align:end;font-weight:600;font-size:12.5px}
.dev-val{font-size:14px;font-weight:600;white-space:nowrap}
.bento-top .ios-ic{width:28px;height:28px;border-radius:8px}
.dev-fold-body.p0{padding:0}
.ios-row.ptr{cursor:pointer}
.ios-row.hint{padding-top:4px;padding-bottom:8px}
.mi-ev-txt{font-size:15px;font-weight:600;line-height:1.3}
.dev-presets.ctr{justify-content:center}
.mi-copy-btn{min-height:24px;padding:2px 8px;font-size:11.5px;text-transform:none;letter-spacing:0}
.f1{flex:1}
.ios-ic.on{background:color-mix(in oklab,var(--dlg-acc) 20%,transparent);color:var(--dlg-acc)}
.bento-sub{font-size:11px;color:var(--uh-sec);margin-top:-2px}
.dev-log-hd{flex-wrap:wrap;gap:6px}
.dev-log-acts{margin-inline-start:auto;display:inline-flex;align-items:center;gap:6px}
.dev-log-list{list-style:none;margin:0;padding:0}
.dev-log-item{display:flex;align-items:flex-start;gap:10px;padding:10px 16px;border-top:1px solid color-mix(in oklab,var(--uh-div) 84%,transparent)}
.dev-log-item:first-child{border-top:0}
.dev-log-dot{width:8px;height:8px;border-radius:50%;margin-top:6px;flex:none;background:color-mix(in oklab,var(--uh-sec) 45%,transparent)}
.dev-log-dot.ok{background:var(--uh-ok,#10b981)}
.dev-log-dot.warn{background:var(--uh-warn,#f59e0b)}
.dev-log-dot.err{background:var(--uh-err,#ef4444)}
.dev-log-main{flex:1;min-inline-size:0;display:grid;gap:2px}
.dev-log-top{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:13px}
.dev-log-top b{font-weight:550;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev-log-src{font-size:11.5px;color:var(--uh-sec);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev-log-time{flex:none;font-size:11.5px;color:var(--uh-sec);white-space:nowrap;margin-top:2px}
.dev-log-foot{padding:8px 16px 12px;border-top:1px solid color-mix(in oklab,var(--uh-div) 84%,transparent);display:flex;justify-content:center}
.dev-log-empty{padding:16px;text-align:center;font-size:12.5px;color:var(--uh-sec)}
.dev-log-shimmer{padding:12px 16px;display:grid;gap:8px}
.dev-log-shimmer i{display:block;height:14px;border-radius:6px;background:linear-gradient(90deg,color-mix(in oklab,var(--uh-sec) 8%,transparent) 25%,color-mix(in oklab,var(--uh-sec) 15%,transparent) 50%,color-mix(in oklab,var(--uh-sec) 8%,transparent) 75%);background-size:200% 100%;animation:htShimmer 1.3s infinite linear}
.dev-clip-list{display:grid;gap:8px;padding:10px 14px}
.dev-clip-row{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:10px;border:1px solid var(--uh-div);background:color-mix(in oklab,var(--uh-s2) 32%,var(--uh-s1))}
.dev-clip-thumb{width:96px;height:54px;object-fit:cover;border-radius:8px;background:var(--uh-s1);flex:none}
.dev-clip-player{padding:10px 14px;border-bottom:1px solid var(--uh-div)}
.dev-clip-player video{width:100%;max-height:300px;border-radius:10px;background:#000;display:block}
@media (max-width:600px){
  dialog.dev-dlg{width:100%;max-width:100%;height:85vh;height:85dvh;max-height:92vh;max-height:92dvh;margin:auto 0 0;border-radius:24px 24px 0 0}
  dialog.dev-dlg[open]{animation:none}
  dialog.dev-dlg::backdrop{backdrop-filter:none;-webkit-backdrop-filter:none}
  dialog.dev-dlg[open]:not(:modal){inset:auto 0 0 0;margin:0}
  .dlg-grab{display:block}
  .mi-scenes{grid-template-columns:repeat(2,minmax(0,1fr))}
  .bento-grid,.raw-grid,.aq-grid{grid-template-columns:1fr}
  .dev-clip-row{flex-wrap:wrap}
  .route-flow{flex-wrap:wrap;gap:6px}
  .route-flow .line{min-width:12px}
  .ios-row-top .spark{display:none}
  .lg-mem-top{flex-wrap:wrap}
  .lg-mem-acts{flex:1 0 100%;justify-content:flex-end;flex-wrap:wrap;padding-inline-start:42px}
  .lg-pick-row{flex-wrap:wrap;padding-bottom:6px}
  .lg-pick-row .lg-pick{flex:1 1 180px}
  .lg-pick-row .lg-set-btn{margin-inline-start:auto}
}
@media (pointer:coarse){.mi-seg-btn{min-height:38px;padding:7px 14px}}
@media (prefers-reduced-motion:reduce){dialog.dev-dlg[open],.mi-lamp-orb,.mi-curt-l,.mi-curt-r,.dev-log-shimmer i,.ht-shimmer{transition:none !important;animation:none !important}}
@media (forced-colors:active){
  dialog.dev-dlg,.mi-stage,.ios-group,.bento-tile,.dev-fold{border:1.5px solid CanvasText}
  .dev-log-dot{border:1px solid CanvasText}
  .dev-tabs [role="tab"][aria-selected="true"]{color:Highlight}
  .dev-tabs [role="tab"][aria-selected="true"]::after{border-block-end:3px solid Highlight}
}
${DRAWER_STYLES}
${TOPO_CSS}
`;

export function ensureDeviceStyle(root) {
  ensureStyle(root, "data-uh-dev", STYLES);
}


export function renderDeviceDialog({ dev, panel, esc = _esc, icon, sparkline, localityOf, deviceType, deviceIcon, KIND_ICONS, lang, tab, draft, busy }) {
  const s = loc(lang);
  const isZh = isZhLang(lang);
  const d = draft || lazyDraft(panel, "device");
  if (d._did && d._did !== dev.did) {
    stopAllHaWebRtc("dlg:", panel);
    d.rtc_eid = "";
    d.rtc_state = "";
    d.rtc_err = "";
  }
  d._did = dev.did;
  const ents = dev.entities || [];
  const { ctlEnts, featEnts, devSetEnts, noiseEnts, sensEnts, diagEnts, isRouterDev } = classifyDeviceEntities(dev, ents, panel);
  const isSpeaker = /wifispeaker|speaker|soundbox/i.test(dev.model || "") || ctlEnts.some((e) => e.platform === "media_player");
  const isAqDev = isAirQualityMonitor(dev, sensEnts);
  const dispCount = ents.filter((e) => e.display).length;

  const devs = panel && panel._devs ? panel._devs : [];
  const children = devs.filter((x) => x.parent_did === dev.did);
  const parent = dev.parent_did ? devs.find((x) => x.did === dev.parent_did) : null;

  const _HERO_PLATS = new Set([
    "light", "climate", "water_heater", "cover", "fan", "humidifier",
    "vacuum", "lock", "media_player", "alarm_control_panel", "switch", "input_boolean", "valve",
  ]);
  const _isPwrSw = (e) => (e.platform === "switch" || e.platform === "input_boolean") && !e.disabled && (
    /^(?:power|on|on_off|on_off_status|power_status|power_switch|main_switch|switch)$/i.test(e.key || "")
    || (/电源|开关|on_?off|power/i.test(`${e.key || ""} ${e.name || ""}`)
      && !/lock|童锁|alarm|报警|door|开门|light|灯|mute|静音|beep|蜂鸣|appoint|预约|resn|heat|烘干|dry|uv|杀菌|steriliz|dispense|投放/i.test(`${e.key || ""} ${e.name || ""}`))
  );
  const prim = ctlEnts.find((e) => e.primary && !e.disabled && _HERO_PLATS.has(e.platform))
    || ctlEnts.find(_isPwrSw)
    || ctlEnts.find((e) => e.primary && !e.disabled)
    || ctlEnts.find((e) => !e.disabled && _HERO_PLATS.has(e.platform))
    || ctlEnts.find((e) => !e.disabled)
    || ctlEnts[0]
    || null;
  const primSt = prim ? entState(panel, prim) : { state: "unknown", attributes: {} };
  const active = dev.online && !(prim && prim.platform === "cover" && primSt.attributes?.assumed_state) && (prim && (prim.platform === "climate" || prim.platform === "water_heater")
    ? !["off", "unavailable", "unknown", ""].includes(primSt.state)
    : ACTIVE_ST.has(primSt.state));
  const type = deviceType ? deviceType(dev) : "other";
  const tone = panel && typeof panel._hkTone === "function" ? panel._hkTone(dev, type) : "hk-sw";
  const accVar = tone === "hk-light" ? "var(--uh-hkl,#f59e0b)" : tone === "hk-clim" ? "var(--uh-hkc,#06b6d4)" : tone === "hk-sec" ? "var(--uh-hks,#10b981)" : "var(--uh-pri,#0277bd)";
  const locCode = localityOf ? localityOf(dev) : (dev.path ? "local" : "none");
  const whyText = panel && typeof panel._why === "function" ? panel._why(dev) : "";
  const pathLabel = (n) => {
    if (n === "home_connect") return isZh ? "Home Connect 云端" : "Home Connect Cloud";
    if (n === "light_group") return isZh ? "本地联动灯组" : "Local Light Group";
    if (n === "ha_entity") return isZh ? "HA 现有实体" : "HA Entity";
    return panel && typeof panel._pathLabel === "function" ? panel._pathLabel(n) : n;
  };

  const isLiveCtl = (e) => !e.disabled || (e.key === "ir_led" && !!e.video_sid);
  const activeCtlCount = ctlEnts.filter(isLiveCtl).length;
  const statusEnts = ctlEnts.filter((e) => isLiveCtl(e) && !_STATELESS_CTL_PLATFORMS.has(e.platform));
  const hasControls = Boolean(activeCtlCount || isSpeaker || children.length);
  const sensCount = sensEnts.length + diagEnts.length;
  const sensTabCount = statusEnts.length + sensCount;
  const featTabCount = featEnts.length + dispCount;
  const devSetTabCount = devSetEnts.length + noiseEnts.length;
  let activeTab = tab || ((isAqDev && sensCount) ? "sensors" : (hasControls ? "control" : (sensCount ? "sensors" : (featTabCount ? "settings" : "link"))));
  if (!["control", "settings", "sensors", "link"].includes(activeTab)) activeTab = hasControls ? "control" : "sensors";

  const tabs = hasControls || activeTab === "control"
    ? [
        ["control", "tune", s.tab_control, activeCtlCount + children.length],
        ["settings", "tune", s.tab_settings, featTabCount],
        ["sensors", "thermometer", s.tab_sensors, sensTabCount],
        ["link", "cog-outline", s.tab_link, devSetTabCount],
      ]
    : [
        ["sensors", "thermometer", s.tab_sensors, sensTabCount],
        ["settings", "tune", s.tab_settings, featTabCount],
        ["link", "cog-outline", s.tab_link, devSetTabCount],
      ];

  const ctlRow = (e) => renderControlRow(dev, e, entState(panel, e), s, esc, icon, isZh, panel);
  const disabledFold = (list, ic, rowFn, bindKey = "disabled_open", title = s.hidden_disabled) => (list.length ? `<details class="dev-fold" data-bind="lazy.device.${bindKey}" ${d[bindKey] ? "open" : ""}><summary>${icon(ic, 15)}<span>${esc(title)} (${list.length})</span><span class="f1"></span>${icon("chevron-down", 18, "muted")}</summary><div class="dev-fold-body p0">${list.map(rowFn).join("")}</div></details>` : "");
  const isSchedEnt = (e) => /预约\d|定时\d|定时器|resn\d|schedule|timer|start_in_relative/i.test(`${e.name || ""} ${e.key || ""} ${e.entity_id || ""}`);
  const splitEnts = (list) => {
    const main = [], sched = [], dis = [];
    for (const e of list) ((e.disabled && !(e.key === "ir_led" && e.video_sid)) ? dis : isSchedEnt(e) ? sched : main).push(e);
    return { main, sched, dis };
  };
  const schedFold = (list, bindKey = "sched_open") => {
    if (!list.length) return "";
    const resnGroups = new Map(), otherSched = [];
    for (const e of list) {
      const m = /^(resn\d+)_(.+)$/i.exec(String(e.key || ""));
      if (m) {
        const g = resnGroups.get(m[1]) || [];
        g.push(e);
        resnGroups.set(m[1], g);
      } else otherSched.push(e);
    }
    const resnHtml = resnGroups.size ? `<div class="mi-resn-grid" style="padding:12px 16px">${[...resnGroups.entries()].map(([, items], idx) => `<div class="mi-resn"><div class="uh-ctl-hd">${icon("timer-outline", 14)}<span>${esc(s.resn_slot)} ${idx + 1}</span></div>${items.map(ctlRow).join("")}</div>`).join("")}</div>` : "";
    return `<details class="dev-fold" data-bind="lazy.device.${bindKey}" ${d[bindKey] ? "open" : ""}><summary>${icon("timer-outline", 15)}<span>${esc(s.sched_title)}</span><span class="pill" style="font-size:11px;padding:1px 7px">${list.length}</span><span class="f1"></span>${icon("chevron-down", 18, "muted")}</summary><div class="dev-fold-body p0">${resnHtml}${otherSched.map(ctlRow).join("")}</div></details>`;
  };
  const isLockDev = dev.category === "lock" || /\.lock\./i.test(dev.model || "") || /:lock:/i.test(dev.urn || "");
  let activeBody = "";

  if (activeTab === "control") {
    const swPool = ctlEnts.filter((e) => !e.disabled && e.platform === "switch");
    const swPrim = swPool.filter((e) => e.primary);
    const gangSwitches = swPrim.length >= 2 && swPrim.length <= 4
      ? swPrim
      : (swPrim.length <= 1 && swPool.length >= 2 && swPool.length <= 4 && ctlEnts.every((e) => e.platform === "switch")
        && !swPool.some((e) => /lock|led|indicator|wireless|flex|inching|童锁|指示灯|无线|凌动/i.test(`${e.key || ""} ${e.name || ""}`))
        ? swPool : []);
    if (gangSwitches.length >= 2) {
      const anyOn = gangSwitches.some((sw) => entState(panel, sw).state === "on");
      const allEids = gangSwitches.map((sw) => sw.entity_id).filter(Boolean);
      const gangSet = new Set(gangSwitches);
      const { main: restMain, sched: restSched, dis: restDisabled } = splitEnts(ctlEnts.filter((e) => !gangSet.has(e)));
      activeBody += `<section class="mi-stage ${anyOn ? "lit" : ""}">
        <div class="mi-paddles">${gangSwitches.map((sw) => {
          const on = entState(panel, sw).state === "on";
          return sb("switch", on ? "turn_off" : "turn_on", sw.entity_id || "", `<span class="mi-paddle-led"></span><b>${esc(cleanEntName(sw, isZh, dev.name))}</b><span class="muted" style="font-size:12px">${esc(on ? s.power_on : s.power_off)}</span>`, { cls: `mi-paddle ${on ? "on" : ""}`, dis: sw.entity_id ? "" : "disabled" }, esc);
        }).join("")}</div>
        ${gangSwitches.length >= 3 && allEids.length ? `<div class="dev-presets ctr">${db("sw_all", esc(s.all_on), { cls: "btn sm pri", attrs: `data-svc="turn_on" data-eids="${esc(allEids.join(","))}"` })}${db("sw_all", esc(s.all_off), { attrs: `data-svc="turn_off" data-eids="${esc(allEids.join(","))}"` })}</div>` : ""}
        <div class="muted" style="text-align:center;font-size:11.5px">${esc(s.paddles_hint)}</div>
        ${buildHeroStrip(dev, sensEnts, panel, esc, icon, isZh, true, "switch")}
      </section>`;
      if (restMain.length) activeBody += iosGroup(icon("tune", 15), esc(s.other_ctl), restMain.map(ctlRow).join(""));
      activeBody += schedFold(restSched, "sched_open") + disabledFold(restDisabled, "tune", ctlRow, "ctl_dis_open", s.hidden_ctl_disabled);
    } else if (prim) {
      const heroHtml = renderHero(dev, prim, primSt, sensEnts, panel, s, esc, icon, lang, ctlEnts, d, deviceIcon);
      if (heroHtml) activeBody += heroHtml;
      const arcCamCtl = _resolveArchiveCam(dev, panel);
      if (arcCamCtl.did) activeBody += _renderDeviceClipsCard(dev, arcCamCtl, panel, d, s, esc, icon, isZh);
      if (dev.protocol === "light_group" || (Array.isArray(dev.light_group_entities) && dev.light_group_entities.length)) {
        activeBody += renderLightGroupMembersControl(dev, panel, esc, icon, isZh);
      }
      const { main: restMain, sched: restSched, dis: restDisabled } = splitEnts(heroHtml ? ctlEnts.filter((e) => e !== prim) : ctlEnts);
      if (restMain.length) activeBody += iosGroup(icon("tune", 15), esc(s.other_ctl), restMain.map(ctlRow).join(""));
      activeBody += schedFold(restSched, "sched_open") + disabledFold(restDisabled, "tune", ctlRow, "ctl_dis_open", s.hidden_ctl_disabled);
    }
    if (isSpeaker) {
      activeBody += iosGroup(icon("speaker", 15), esc(s.speaker_title), `<div class="ios-row">
        <div class="raw-grid">
          ${fieldHtml(esc(s.speaker_text), `<input type="text" data-bind="lazy.device.spk_text" value="${esc(d.spk_text || "")}" placeholder="${esc(s.speaker_text)}">`, "span2")}
          ${fieldHtml(esc(s.op_mode), `<select data-bind="lazy.device.spk_mode">${opt("play", s.speaker_play, d.spk_mode !== "execute" && d.spk_mode !== "wake_up", false, esc)}${opt("execute", s.speaker_exec, d.spk_mode === "execute", false, esc)}${opt("wake_up", s.speaker_wake, d.spk_mode === "wake_up", false, esc)}</select>`)}
          <label class="tog-row" style="align-self:end"><input type="checkbox" class="sw" data-bind="lazy.device.spk_silent" ${d.spk_silent ? "checked" : ""}><span>${esc(s.speaker_silent)}</span></label>
        </div>
        <div class="acts">${db("spk_send", `${icon("play", 15)}${esc(s.speaker_send)}`, { cls: "btn pri sm", attrs: `data-did="${esc(dev.did)}"` })}${db("spk_copy_yaml", `${icon("text-box-outline", 15)}${esc(s.speaker_copy_yaml)}`, { cls: "btn sm", attrs: `data-did="${esc(dev.did)}" data-name="${esc(dev.name || dev.did)}"` })}</div>
      </div>`);
    }
    if (children.length) {
      activeBody += iosGroup(icon("hub", 15), `${esc(s.children_title)} (${children.length})`, children.map((ch) => `<div class="ios-row ptr" data-a="lazy" data-mod="device" data-fn="open_did" data-did="${esc(ch.did)}"><div class="ios-row-top"><div class="ios-ic">${icon(deviceIcon ? deviceIcon(ch, ch.online) : "devices", 17)}</div><div class="ios-info"><b>${esc(ch.name || ch.did)}</b><small>${esc(ch.room || s.room_none)} · ${esc(ch.model || "")}</small></div><span class="pill ${ch.online ? "ok" : "err"}">${esc(ch.online ? s.online : s.offline)}</span>${icon("chevron-right", 16, "muted mi-rtl-flip")}</div></div>`).join(""));
    }
    if (parent) {
      activeBody += `<div class="ios-group"><div class="ios-row ptr" data-a="lazy" data-mod="device" data-fn="open_did" data-did="${esc(parent.did)}"><div class="ios-row-top"><div class="ios-ic">${icon("router-wireless", 17)}</div><div class="ios-info"><b>${esc(s.parent_gw)}: ${esc(parent.name || parent.did)}</b><small>${esc(parent.model || "")}</small></div>${icon("chevron-right", 16, "muted mi-rtl-flip")}</div></div></div>`;
    }
    if (!activeBody) activeBody = `<div class="empty" style="padding:32px 16px">${icon("tune", 36)}<p>${esc(s.no_controls)}</p></div>`;
  } else if (activeTab === "settings") {
    const isLightGroup = dev.protocol === "light_group" || (Array.isArray(dev.light_group_entities) && dev.light_group_entities.length > 0);
    const lgMembersHtml = isLightGroup ? renderLightGroupMembersControl(dev, panel, esc, icon, isZh, "settings") : "";
    const { main: featMain, sched: featSched, dis: featDisabled } = splitEnts(featEnts);
    const featBody = featMain.length
      ? `<div class="ios-row hint"><small class="muted">${esc(s.cfg_hint)}</small></div>${featMain.map(ctlRow).join("")}`
      : (!featSched.length && !featDisabled.length && !dispCount && !lgMembersHtml ? `<div class="ios-row"><span class="muted" style="font-size:13px">${esc(s.cfg_empty)}</span><div class="acts" style="margin-top:4px">${db("tab", `${icon("cog-outline", 14)}${esc(s.tab_link)}${devSetTabCount ? ` (${devSetTabCount})` : ""}`, { cls: "btn sm pri", attrs: 'data-tab="link"' })}${hasControls ? db("tab", `${icon("tune", 14)}${esc(s.tab_control)}`, { attrs: 'data-tab="control"' }) : ""}</div></div>` : "");
    activeBody = `${lgMembersHtml}${featBody ? iosGroup(icon("tune", 15), esc(s.cfg_title), featBody) : ""}${schedFold(featSched, "cfg_sched_open")}${disabledFold(featDisabled, "tune", ctlRow, "cfg_dis_open", s.hidden_feat_disabled)}${renderDispBlock(dev, s, esc, icon, isZh, panel)}`;
  } else if (activeTab === "sensors") {
    const sensActive = sensEnts.filter((e) => !e.disabled), sensDisabled = sensEnts.filter((e) => e.disabled);
    const diagActive = diagEnts.filter((e) => !e.disabled), diagDisabled = diagEnts.filter((e) => e.disabled);
    const tileHtml = (e) => {
      const ss = entState(panel, e), sa = ss.attributes || {};
      const rawVal = ss.state !== "unknown" && ss.state !== "unavailable" ? ss.state : (e.cur_val != null ? String(e.cur_val) : ss.state);
      const lbl = cleanEntName(e, isZh, dev.name);
      const faultPill = isFaultEnt(e) ? renderFaultPill(rawVal, isZh, esc) : "";
      let body;
      if (faultPill) body = faultPill;
      else if (e.platform === "event" || isIsoTimestamp(rawVal)) {
        const { evTxt, fullTitle, evBadge } = fmtEventParts(rawVal, sa, isZh, esc);
        body = `<span class="mi-ev-txt"${fullTitle ? ` title="${esc(fullTitle)}"` : ""}>${esc(evTxt)}</span>${evBadge}`;
      } else {
        const rawUnit = sa.unit_of_measurement || e.unit || "";
        const scaled = fmtScaledValUnit(rawVal, rawUnit, e, isZh);
        const isFan = /fan|wind|风速|风量|风档/i.test(`${e.key || ""} ${e.name || ""}`);
        let val = scaled ? scaled.val : (isFan ? fmtFanMode(rawVal, isZh, panel, e.entity_id) : fmtState(rawVal, isZh, e.option_labels || null, panel, e.entity_id));
        let unit = scaled ? scaled.unit : (hasValState(rawVal) ? fmtUnit(rawUnit, isZh) : "");
        if (!scaled && isZh && isRouterDev && !unit && hasValState(rawVal) && /连接设备/.test(e.name || "")) unit = "台";
        const unitSuffix = unit && !String(val).trim().endsWith(unit) ? ` <small class="muted" style="font-size:13px;font-weight:500">${esc(unit)}</small>` : "";
        body = `${esc(val)}${unitSuffix}`;
      }
      const chRaw = e.platform === "binary_sensor" ? (ss.last_changed || "") : "";
      const chStr = chRaw ? fmtEventTime(chRaw, isZh) : "";
      const subTime = chStr ? `<div class="bento-sub"><time datetime="${esc(chRaw)}" title="${esc(fmtLocalFullTime(chRaw))}">${esc(s.changed_at)} ${esc(chStr)}</time></div>` : "";
      return `<div class="bento-tile"><div class="bento-top"><div class="ios-ic">${icon(entIcon(e), 15)}</div><span class="bento-lbl" title="${esc(e.name)}">${esc(lbl)}</span>${haInfoBtn(e, esc, icon, s)}</div><div class="bento-val">${body}</div>${subTime}</div>`;
    };
    const diagRow = (e) => {
      const ss = entState(panel, e), sa = ss.attributes || {};
      const rawVal = hasValState(ss.state) ? ss.state : (e.cur_val != null ? String(e.cur_val) : ss.state);
      const rawUnit = sa.unit_of_measurement || e.unit || "";
      const scaled = fmtScaledValUnit(rawVal, rawUnit, e, isZh);
      const unit = scaled ? scaled.unit : (hasValState(rawVal) ? fmtUnit(rawUnit, isZh) : "");
      const faultPill = isFaultEnt(e) ? renderFaultPill(rawVal, isZh, esc) : "";
      let rightVal = "";
      if (faultPill) rightVal = faultPill;
      else if (e.platform === "event" || isIsoTimestamp(rawVal)) {
        const { evTxt, fullTitle, evBadge } = fmtEventParts(rawVal, sa, isZh, esc);
        rightVal = `${evBadge}<span class="dev-val num mi-ev-txt"${fullTitle ? ` title="${esc(fullTitle)}"` : ""}>${esc(evTxt)}</span>`;
      } else {
        const valTxt = scaled ? scaled.val : fmtState(rawVal, isZh, e.option_labels || null, panel, e.entity_id);
        const unitSuffix = unit && !String(valTxt).trim().endsWith(unit) ? ` ${esc(unit)}` : "";
        rightVal = `<span class="dev-val num">${esc(valTxt)}${unitSuffix}</span>`;
      }
      return `<div class="ios-row"><div class="ios-row-top"><div class="ios-ic">${icon(entIcon(e), 16)}</div><div class="ios-info"><b title="${esc(e.name)}">${esc(cleanEntName(e, isZh, dev.name))}</b></div>${rightVal}${e.disabled && e.entity_id ? db("enable_ent", esc(s.enable_ent), { attrs: `data-eid="${esc(e.entity_id)}"` }) : ""}${haInfoBtn(e, esc, icon, s)}</div></div>`;
    };
    const arcCamSens = _resolveArchiveCam(dev, panel);
    const cateyeHero = !hasControls && /cateye|doorbell/i.test(dev.model || "") ? renderCateyeHero(dev, sensEnts, diagEnts, panel, s, esc, icon, isZh, d, arcCamSens.did) : "";
    const lockDoorHero = !hasControls && dev.lock_camera_eid && isLockDev ? `<section class="mi-stage lit"><div class="uh-ctl-block"><div class="uh-ctl-hd">${icon("camera-outline", 15)}<span>${esc(s.lock_cam_title)}</span><span class="sp"></span><code>${esc(dev.lock_camera_eid)}</code></div>${renderRtcStageBox(dev.lock_camera_eid, dev.name, d, panel, s, esc, icon, { isZh, archiveDid: arcCamSens.did })}</div></section>` : "";
    const devClipsCard = !hasControls && arcCamSens.did ? _renderDeviceClipsCard(dev, arcCamSens, panel, d, s, esc, icon, isZh) : "";
    const aqRes = isAqDev ? renderAirQualityStage(dev, sensEnts, ctlEnts, featEnts, panel, s, esc, icon, isZh) : null;
    const isHtDev = !aqRes && !cateyeHero && !lockDoorHero && !isLockDev && isTempHumidityDevice(dev, sensEnts, isAqDev, hasControls);
    const htRes = isHtDev ? renderTempHumiditySection(dev, sensEnts, panel, d, s, esc, icon, isZh) : null;
    let aqChartHtml = "";
    if (aqRes) {
      const { tempEnt: aqT, humEnt: aqH } = _extractHtEntities(sensEnts);
      const aqByKind = new Map();
      for (const e of sensEnts || []) {
        if (e.disabled) continue;
        const k = _aqKind(e);
        if (k && !aqByKind.has(k)) aqByKind.set(k, e);
      }
      const aqDefs = [
        ["co2", "CO₂", "#10b981", "ppm", true],
        ["pm25", "PM2.5", "#8b5cf6", "µg/m³", true],
        ["tvoc", "TVOC", "#ec4899", "ppb", true],
        ["pm10", "PM10", "#6366f1", "µg/m³", true],
        ["temp", isZh ? "温度" : "Temp", "#f97316", "°C", false],
        ["hum", isZh ? "湿度" : "Humidity", "#0ea5e9", "%", false],
      ];
      const aqMetrics = aqDefs
        .filter(([id]) => aqByKind.has(id))
        .map(([id, label, color, unit, isInt]) => ({ id, label, ent: aqByKind.get(id), color, unit, isInt }));
      if (aqMetrics.length || aqT || aqH) {
        aqChartHtml = _renderHtChartCard(dev, aqT, aqH, panel, d, s, esc, icon, isZh, aqMetrics);
      }
    }
    const aqHero = aqRes ? `${aqRes.html}${aqChartHtml}` : "";
    const htHero = htRes ? htRes.html : "";
    const usedSet = aqRes ? aqRes.usedEnts : (htRes ? htRes.usedEnts : null);
    const remSensActive = usedSet ? sensActive.filter((e) => !usedSet.has(e)) : sensActive;
    const statusGroup = _renderControlStatusSection(dev, statusEnts, panel, s, esc, icon, isZh);
    const sensGrid = remSensActive.length ? `<div class="bento-grid">${remSensActive.map(tileHtml).join("")}</div>` : "";
    const logCard = _renderDeviceLogCard(dev, ctlEnts, sensEnts, panel, d, s, esc, icon, isZh);
    const diagGroup = diagActive.length ? iosGroup(icon("information-outline", 15), esc(s.diag_title), diagActive.map(diagRow).join("")) : "";
    const sensFold = disabledFold([...sensDisabled, ...diagDisabled], "information-outline", diagRow, "sens_dis_open", s.hidden_sens_disabled);
    const quickActs = !hasControls && !aqRes && !htRes ? `<div class="acts" style="margin-top:12px">${featTabCount > 0 ? db("tab", `${icon("tune", 14)}${esc(s.tab_settings)} (${featTabCount})`, { attrs: 'data-tab="settings"' }) : ""}${db("tab", `${icon("cog-outline", 14)}${esc(s.tab_link)}`, { attrs: 'data-tab="link"' })}</div>` : "";
    activeBody = aqHero || htHero || cateyeHero || lockDoorHero || devClipsCard || statusGroup || sensGrid || logCard || diagGroup || sensFold
      ? `${aqHero}${htHero}${cateyeHero}${lockDoorHero}${devClipsCard}${statusGroup}${sensGrid}${logCard}${diagGroup}${sensFold}${quickActs}`
      : `<div class="empty" style="padding:32px 16px">${icon("thermometer", 36)}<p>${esc(s.sens_empty)}</p></div>${quickActs}`;
  } else {
    const specBusy = busy && busy.has("spec:" + dev.did);
    const { main: devSetMain, sched: devSetSched, dis: devSetDisabled } = splitEnts(devSetEnts);
    const devSetGroup = (devSetMain.length || devSetSched.length || devSetDisabled.length)
      ? `${iosGroup(icon("cog-outline", 15), esc(s.dev_cfg_title), `<div class="ios-row hint"><small class="muted">${esc(s.dev_cfg_hint)}</small></div>${devSetMain.map(ctlRow).join("")}`)}${schedFold(devSetSched, "dev_sched_open")}${disabledFold(devSetDisabled, "cog-outline", ctlRow, "dev_dis_open", s.hidden_dev_disabled)}`
      : "";
    const noiseFold = disabledFold(noiseEnts, "console", ctlRow, "noise_dis_open", s.hidden_noise_disabled);
    const isHaCard = Boolean(dev.ha_entity_card || dev.protocol === "ha_entity");
    const isNonMiotProto = isHaCard || dev.bridged_ha || ["zhonghong", "homeconnect", "haier", "haier_lan", "esphome", "sgcc"].includes(String(dev.protocol || "").toLowerCase());
    const toolsGroup = !isNonMiotProto ? iosGroup(icon("swap-horizontal", 15), esc(s.tools_title), `<div class="ios-row"><div class="acts"><button type="button" class="btn sm" data-a="spec_refresh" data-did="${esc(dev.did)}" ${specBusy ? "disabled" : ""}>${icon("refresh", 15, specBusy ? "spin" : "")}${esc(s.spec_refresh)}</button>${dev.model ? db("go_customizes", `${icon("tune", 15)}${esc(s.customizes_btn)}`, { cls: "btn pri sm", attrs: `data-model="${esc(dev.model)}"` }) : ""}</div></div>`) : "";
    const rawFold = !isNonMiotProto ? `<details class="dev-fold" data-bind="lazy.device.raw_open" ${d.raw_open ? "open" : ""}>
      <summary>${icon("console", 16)}<span>${esc(s.raw_title)}</span><span class="f1"></span>${icon("chevron-down", 18, "muted")}</summary>
      <div class="dev-fold-body">
        <div class="raw-grid">
          ${fieldHtml(esc(s.raw_siid), `<input type="number" min="1" max="999" data-bind="lazy.device.raw_siid" value="${esc(d.raw_siid ?? 2)}">`)}
          ${fieldHtml(esc(s.raw_piid), `<input type="number" min="1" max="999" data-bind="lazy.device.raw_piid" value="${esc(d.raw_piid ?? 1)}">`)}
          ${fieldHtml(esc(s.raw_val), `<input type="text" data-bind="lazy.device.raw_val" value="${esc(d.raw_val ?? "")}" placeholder="true / 50 / []">`, "span2")}
        </div>
        <div class="acts">${db("raw_get", esc(s.raw_read), { attrs: `data-did="${esc(dev.did)}"` })}${db("raw_set", esc(s.raw_write), { cls: "btn pri sm", attrs: `data-did="${esc(dev.did)}"` })}${db("raw_act", esc(s.raw_action), { attrs: `data-did="${esc(dev.did)}"` })}</div>
        ${d.raw_out ? `<pre>${esc(d.raw_out)}</pre>` : ""}
      </div></details>` : "";
    const roomsList = (panel && panel._s && panel._s.rooms) || [];
    const catalog = _collectHomeRoomCatalog(panel);
    const homesList = catalog.homes;
    const curRoomVal = String(d.edit_room !== undefined ? d.edit_room : (dev.room || "")).trim();
    const curHomeVal = String(d.edit_home !== undefined ? d.edit_home : (dev.home || "")).trim();
    const homeChoices = curHomeVal && !homesList.includes(curHomeVal) ? [...homesList, curHomeVal] : homesList;
    const dlEntries = [];
    if (homeChoices.length > 1) {
      const seenDl = new Set();
      for (const h of homeChoices) {
        const hrs = new Set(catalog.byHome.get(h) || []);
        if (!hrs.size) for (const r of roomsList) if (r) hrs.add(r);
        for (const r of [...hrs].sort((a, b) => a.localeCompare(b, "zh-CN"))) {
          const val = `${h} - ${r}`;
          if (!seenDl.has(val)) { seenDl.add(val); dlEntries.push(val); }
        }
      }
      for (const r of roomsList) {
        if (r && !seenDl.has(r)) { seenDl.add(r); dlEntries.push(r); }
      }
    } else {
      for (const r of roomsList) if (r) dlEntries.push(r);
    }
    const homeRoomField = homeChoices.length > 1
      ? (() => {
          const optGroups = homeChoices.map((h) => {
            const hrs = new Set(catalog.byHome.get(h) || []);
            if (curHomeVal === h && curRoomVal) hrs.add(curRoomVal);
            if (!hrs.size) for (const r of roomsList) if (r) hrs.add(r);
            const sortedHrs = [...hrs].sort((a, b) => a.localeCompare(b, "zh-CN"));
            if (!sortedHrs.length) return "";
            return `<optgroup label="${esc(h)}">${sortedHrs.map((r) => opt(`${h}\t${r}`, `${h} - ${r}`, curHomeVal === h && curRoomVal === r, false, esc)).join("")}</optgroup>`;
          }).join("");
          const ambigOpt = (!curHomeVal && curRoomVal)
            ? `<option value="__ambig__" selected disabled>${esc((isZh ? "未归属 - " : "Unassigned - ") + curRoomVal)}</option>`
            : "";
          return fieldHtml(
            esc(isZh ? "家庭 - 所在房间" : "Home - Room"),
            `<select data-ch="dev_ctl" data-mode="dev_home_room" data-did="${esc(dev.did)}"><option value="" ${!curHomeVal && !curRoomVal ? "selected" : ""}>${esc(s.room_none)}</option>${ambigOpt}${optGroups}</select>`,
            "span2",
          );
        })()
      : "";
    const homeSelectField = homeChoices.length
      ? fieldHtml(esc(s.dev_home), `<select data-bind="lazy.device.edit_home"><option value="">${esc(s.home_auto)}</option>${homeChoices.map((h) => opt(h, h, curHomeVal === h, false, esc)).join("")}</select>`, "span2")
      : "";
    const ambigHint = (!curHomeVal && curRoomVal && homesList.length > 1 && _roomHomeCandidates(panel, curRoomVal).matched.length > 1)
      ? `<div><small class="muted">${esc(s.home_ambig_hint)}</small></div>`
      : "";
    const lockCamChoices = Array.isArray(dev.camera_choices) ? dev.camera_choices : [];
    const lockCamGroup = isLockDev ? iosGroup(icon("camera-outline", 15), esc(s.lock_cam_title), `<div class="ios-row">${fieldHtml(esc(s.lock_cam_bind), `<select data-ch="dev_ctl" data-mode="lock_cam" data-did="${esc(dev.did)}"><option value="">${esc(s.lock_cam_none)}</option>${lockCamChoices.map((c) => opt(c.entity_id, `${c.name || c.entity_id} (${c.entity_id})`, dev.lock_camera_eid === c.entity_id, false, esc)).join("")}</select>`)}</div>`) : "";
    const genGroup = iosGroup(icon("home-import-outline", 15), esc(s.general_title), `<div class="ios-row"><div class="raw-grid">${fieldHtml(esc(s.dev_name), `<input type="text" data-bind="lazy.device.edit_name" value="${esc(d.edit_name !== undefined ? d.edit_name : (dev.name || ""))}">`)}${fieldHtml(esc(s.dev_room), `<input type="text" list="uh-rooms-dl" data-bind="lazy.device.edit_room" value="${esc(curRoomVal)}" placeholder="${esc(s.room_none)}"><datalist id="uh-rooms-dl">${dlEntries.map((r) => `<option value="${esc(r)}"></option>`).join("")}</datalist>`)}${homeRoomField}${homeSelectField}</div>${ambigHint}<div>${db("save_general", esc(s.save_general), { cls: "btn pri sm", attrs: `data-did="${esc(dev.did)}"` })}</div></div>`) + lockCamGroup;
    const lgDevGroup = renderDeviceLightGroupSection(dev, panel, d, esc, icon, isZh);

    const paths = dev.paths || [], fbSuffix = isZh ? " · 云端备用" : " · fallback";
    const pathOpts = [`<option value="">${esc(s.path_auto)}</option>`].concat(paths.map((p) => opt(p.name, `${pathLabel(p.name)}${p.routable === false ? fbSuffix : ""}${p.p50_ms != null ? ` · ${fmtMs(p.p50_ms)} ${s.ms}` : ""}`, dev.pinned === p.name, p.routable === false || (p.available === false && !p.configured && dev.pinned !== p.name), esc)));
    const _allTopoDevs = panel?._devs || panel?._s?.devices || [];
    const _parentDev = dev.parent_did ? _allTopoDevs.find((x) => x && x.did === dev.parent_did) : null;
    const _childCnt = _allTopoDevs.filter((x) => x && x.parent_did === dev.did).length;
    const _miniTopo = renderDeviceMiniTopology({ dev, parent: _parentDev, childrenCount: _childCnt, pathLabel: pathLabel(dev.path || ""), esc, lang: isZh ? "zh" : "en" });
    const netGroup = iosGroup(icon("lan-connect", 15), esc(s.route_title), `<div class="ios-row">${_miniTopo}<div class="route-flow"><span>${esc(dev.name || dev.did)}</span><span class="line"></span><span class="pill ok">${esc(pathLabel(dev.path || "–"))}${dev.p50_ms != null ? ` · ${fmtMs(dev.p50_ms)} ${esc(s.ms)}` : ""}</span><span class="line"></span><span>${esc(s.ha_hub)}</span></div>${fieldHtml(esc(s.path_select), `<select data-ch="pathset" data-did="${esc(dev.did)}">${pathOpts.join("")}</select>`)}</div>${paths.map((p) => {
      const icName = (p.name === "home_connect" || p.kind === "ha_cloud" || p.kind === "cloud_http") ? "cloud-outline" : ((KIND_ICONS && KIND_ICONS[p.kind]) || "lan-connect");
      const pillHtml = p.name === dev.path ? `<span class="pill ok">${icon("radiobox-marked", 12)}${esc(s.path_cur)}</span>` : (p.routable === false ? `<span class="pill">${esc(isZh ? "HA 云端备用" : "HA Cloud Fallback")}</span>` : "");
      return `<div class="ios-row"><div class="ios-row-top">${icon(icName, 18, "muted")}<div class="ios-info"><b>${esc(pathLabel(p.name))}</b></div><span>${sparkline ? sparkline(p.history, 64, 18) : ""}</span><span class="num">${fmtMs(p.p50_ms)} ${esc(s.ms)}</span>${pillHtml}</div></div>`;
    }).join("")}`);

    const specUrl = dev.spec_url && /^https:\/\/home\.miot-spec\.com\//.test(dev.spec_url) ? dev.spec_url : "";
    const bkPill = dev.bindkey === "set" ? `<span class="pill ok">${icon("key-variant", 13)}${esc(s.key_set)}</span>` : (dev.protocol === "ble" || dev.protocol === "mesh" || dev.bindkey ? db("go_keys", `${icon("shield-key-outline", 14)}${esc(s.key_missing)}`) : "");
    const diagSummary = JSON.stringify({
      name: dev.name || "",
      did: dev.did || "",
      model: dev.model || "",
      urn: dev.urn || "",
      fw: dev.fw_version || "",
      protocol: dev.protocol || "",
      path: dev.path || "",
      p50_ms: dev.p50_ms ?? null,
      home: dev.home || "",
      room: dev.room || "",
      paths: paths.map((p) => ({ name: p.name, p50_ms: p.p50_ms ?? null, avail: p.available !== false })),
    });
    const infoGroup = iosGroup(icon("information-outline", 15), esc(s.info_title), `<div class="ios-row"><div class="kv">
      <span>${esc(s.did)}</span><span><code>${esc(dev.did)}</code> ${db("copy_txt", esc(s.copy), { cls: "btn sm mi-copy-btn", attrs: `data-txt="${esc(dev.did)}"` })}</span>
      ${dev.home ? `<span>${esc(s.home)}</span><span>${esc(dev.home)}</span>` : ""}
      <span>${esc(s.model)}</span><span>${dev.model_name ? `${esc(dev.model_name)} · ` : ""}${specUrl ? `<a class="speclnk" href="${esc(specUrl)}" target="_blank" rel="noopener noreferrer"><code>${esc(dev.model)}</code> · ${esc(s.spec)} ↗</a>` : `<code>${esc(dev.model || "–")}</code>`}</span>
      ${dev.urn ? `<span>${esc(s.urn)}</span><span><code style="word-break:break-all">${esc(dev.urn)}</code></span>` : ""}
      ${dev.fw_version ? `<span>${esc(s.fw)}</span><span><code>${esc(dev.fw_version)}</code></span>` : ""}
      <span>${esc(s.protocol)}</span><span>${esc(connLabel(dev.protocol, isZh))}</span>
      ${dev.ip ? `<span>${esc(s.ip)}</span><span><code>${esc(dev.ip)}</code></span>` : ""}
      ${dev.mac ? `<span>${esc(s.mac)}</span><span><code>${esc(dev.mac)}</code></span>` : ""}
      ${bkPill ? `<span>${esc(s.bindkey)}</span><span>${bkPill}</span>` : ""}
      <span>${esc(s.latency)}</span><span class="num">p50 ${fmtMs(dev.p50_ms)} · p95 ${fmtMs(dev.p95_ms)} ${esc(s.ms)}${dev.circuit === "open" ? ` · <span class="err">${esc(s.circuit_open)}</span>` : ""}</span>
      ${(dev.fallbacks || []).length ? `<span>${esc(s.fallbacks)}</span><span>${dev.fallbacks.map((f) => esc(pathLabel(f))).join(" → ")}</span>` : ""}
    </div></div>`, `<span class="f1"></span>${db("copy_txt", `${icon("text-box-outline", 13)}${esc(s.copy_summary)}`, { cls: "btn sm mi-copy-btn", attrs: `data-txt="${esc(diagSummary)}"` })}`);
    const haCardGroup = isHaCard ? iosGroup(icon("plus", 15), esc(isZh ? "已有 HA 实体卡片" : "Pinned HA Entity Card"), `<div class="ios-row"><div class="ios-info"><b><code>${esc(dev.ha_entity_id || "")}</code></b><small>${esc(isZh ? "直接复用原有 HA 实体与服务，不新建重复实体或 HomeKit 桥接。" : "Reuses existing HA entity & services without duplicates or extra HomeKit bridges.")}</small></div></div><div class="ios-row"><div class="acts"><button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="device" data-fn="ha_ent_delete" data-eid="${esc(dev.ha_entity_id || String(dev.did || "").replace(/^ha_ent:/, ""))}">${icon("delete-outline", 14)}${esc(isZh ? "从 UniHome 主页移除卡片（保留原实体）" : "Remove Card from UniHome (Keep HA Entity)")}</button></div></div>`) : "";
    activeBody = `${devSetGroup}${noiseFold}${haCardGroup}${lgDevGroup}${genGroup}${netGroup}${infoGroup}${toolsGroup}${rawFold}`;
  }

  const isFav = !!(panel && panel._favs && panel._favs.has(dev.did));
  const lgRet = d.lg_return && (d.lg_return.devDid || d.lg_return.devCfg) ? d.lg_return : null;
  const lgBackTitle = lgRet
    ? (lgRet.devCfg
        ? `${s.lg_return_editor}${lgRet.label ? ` · ${lgRet.label}` : ""}`
        : `${s.lg_return_group}${lgRet.label ? ` · ${lgRet.label}` : ""}`)
    : "";
  const lgBackBar = lgRet
    ? `<div class="dlg-backbar"><button type="button" class="btn sm dlg-back-btn" data-a="lazy" data-mod="device" data-fn="lg_return">${icon("chevron-right", 15, "lg-back-ic")}<span>${esc(lgBackTitle)}</span></button>${lgRet.memberEid ? `<small class="dlg-back-eid muted"><code>${esc(lgRet.memberEid)}</code></small>` : ""}</div>`
    : "";

  return `<div class="dlg-shell ${active ? "lit" : ""}" style="--dlg-acc:${accVar}">
    <div class="dlg-grab" aria-hidden="true"></div>
    <div class="mi-topbar">
      <div class="dlg-ic ${active ? "act" : ""}">${icon(deviceIcon ? deviceIcon(dev, active) : "devices", 23)}</div>
      <div class="dlg-hd-txt">
        <h1 id="uh-dev-title">${esc(dev.name || dev.did)}</h1>
        <div class="dlg-sub">
          <span>${esc(dev.room || s.room_none)}</span>
          <span class="pill ${dev.online ? "ok" : (dev.pending_reset ? "warn" : "err")}">${esc(dev.online ? s.online : (dev.pending_reset ? (isZh ? "已重置 · 待重绑自愈" : "Reset · Pending Rebind") : s.offline))}</span>
          ${dev.path && !dev.pending_reset ? `<span class="badge ${locCode}" title="${esc(whyText)}">${esc(pathLabel(dev.path))}${dev.p50_ms != null ? ` · ${fmtMs(dev.p50_ms)} ${esc(s.ms)}` : ""}</span>` : ""}
        </div>
      </div>
      ${_renderDlgLayoutBtn(panel, isZh, esc)}
      <button type="button" id="uh-dev-fav" class="dlg-fav ${isFav ? "on" : ""}" data-a="fav" data-did="${esc(dev.did)}" aria-pressed="${isFav}" title="${esc(s.fav)}" aria-label="${esc(s.fav)}">${isFav ? icon("check", 17) : icon("plus", 17)}</button>
      <button type="button" class="dlg-close" data-a="dev_close" title="${esc(s.close)}" aria-label="${esc(s.close)}">${icon("close", 18)}</button>
    </div>
    ${lgBackBar}
    <div class="dev-tabs" role="tablist" aria-label="${esc(dev.name || dev.did)}">
      ${tabs.map(([id, ic, label, cnt]) => {
        const sel = id === activeTab;
        return `<button type="button" role="tab" id="uh-tab-${id}" aria-selected="${sel}" aria-controls="uh-tp-${id}" tabindex="${sel ? "0" : "-1"}" data-a="lazy" data-mod="device" data-fn="tab" data-tab="${id}">${icon(ic, 15)}<span>${esc(label)}</span>${cnt ? `<span class="tcnt">${cnt}</span>` : ""}</button>`;
      }).join("")}
    </div>
    <div class="dlg-body">
      ${dev.pending_reset ? `<div class="banner warn" style="margin:0;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap"><span>${esc(isZh ? "已检测到设备恢复出厂并冻结保存名称、房间、实体 ID 与开关设置。请在米家 App 同账号重新添加，系统将自动完成自愈恢复。" : "Factory reset detected; name, room, entity IDs, and switch settings are frozen. Re-add in Mi Home under the same account to auto-restore.")}</span><button type="button" class="btn sm pri" data-a="lazy" data-mod="root" data-fn="ble_self_heal">${icon("refresh", 14)}${esc(isZh ? "立即同步恢复" : "Sync & Restore")}</button></div>` : ""}
      ${tabs.map(([id]) => `<div role="tabpanel" id="uh-tp-${id}" aria-labelledby="uh-tab-${id}" ${id === activeTab ? "" : "hidden"}>${id === activeTab ? activeBody : ""}</div>`).join("")}
    </div>
  </div>`;
}

export { renderLightEffectsControl, renderLightRgbControl } from "./device-view-hero.js";
