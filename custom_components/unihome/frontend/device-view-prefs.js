// Air quality stage, entity classifier, light group controls, and device preferences dialog.
import { esc as _esc, fieldHtml, fmtStep, fmtUnit, hasValState, isZhLang, lazyDraft, opt } from "./view-utils.js";
import { collectLightGroupCandidates as _collectLgCands, lightGroupCandEid as _lightGroupCandEid, renderLightGroupFormBody as _renderLgFormBody, renderLightGroupMembersControl as _renderLgMembersCtl } from "./device-drawer.js";
import { _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, cleanEntName, isDiagNoiseEnt, loc } from "./device-view-i18n.js";
import { entState, haInfoBtn, iosGroup } from "./device-view-controls.js";

export function renderAirQualityStage(dev, sensEnts, ctlEnts, featEnts, panel, s, esc, icon, isZh) {
  const byKind = new Map();
  for (const e of sensEnts || []) {
    if (e.disabled) continue;
    const k = _aqKind(e);
    if (k && !byKind.has(k)) byKind.set(k, e);
  }
  const thrs = {};
  for (const e of [...(featEnts || []), ...(ctlEnts || [])]) {
    if (e.platform !== "number") continue;
    const txt = `${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`.toLowerCase();
    if (!/threshold|阈值|告警/.test(txt)) continue;
    const st = entState(panel, e);
    const rv = hasValState(st.state) ? Number(st.state) : Number(e.cur_val);
    if (isNaN(rv)) continue;
    const unit = (st.attributes && st.attributes.unit_of_measurement) || e.unit || "";
    if (/co2/.test(txt)) thrs.co2 = { val: rv, unit: unit || "ppm" };
    else if (/pm25|pm2_5/.test(txt)) thrs.pm25 = { val: rv, unit: unit || "µg/m³" };
    else if (/tvoc/.test(txt)) thrs.tvoc = { val: rv, unit: unit || "ppb" };
  }

  const upEnt = [...(sensEnts || []), ...((dev && dev.entities) || [])].find(
    (e) => !e.disabled && (e.device_class === "duration" || /\buptime\b|运行时间/i.test(`${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`))
  );
  const upSt = upEnt ? entState(panel, upEnt) : null;
  const upRaw = upSt && hasValState(upSt.state) ? upSt.state : upEnt?.cur_val;
  const upNum = hasValState(upRaw) && Number.isFinite(Number(upRaw)) ? Number(upRaw) : null;
  const upUnit = String(upSt?.attributes?.unit_of_measurement || upEnt?.unit || "s").trim().toLowerCase();
  const uptimeSec = upNum == null ? null : (
    upUnit.startsWith("min") || upUnit === "分钟" ? upNum * 60
      : upUnit.startsWith("h") || upUnit === "小时" ? upNum * 3600
        : upUnit.startsWith("d") || upUnit === "天" ? upNum * 86400
          : upNum
  );
  const co2Warming = !!dev.online && (uptimeSec == null || uptimeSec < 300);

  const order = ["co2", "pm25", "tvoc", "pm10", "pm1", "temp", "hum"];
  const usedEnts = new Set();
  const cards = [];
  let worstTier = -1, worstRec = null, okCnt = 0, issueCnt = 0, warmupCo2 = false, noDataCo2 = false;

  for (const kind of order) {
    const e = byKind.get(kind);
    if (!e) continue;
    usedEnts.add(e);
    const ss = entState(panel, e), sa = ss.attributes || {};
    const rawStr = hasValState(ss.state) ? ss.state : (e.cur_val != null ? String(e.cur_val) : ss.state);
    const valid = hasValState(rawStr) && !isNaN(Number(rawStr));
    const unit = fmtUnit(sa.unit_of_measurement || e.unit || (_AQ_SPECS[kind]?.unit || (kind === "temp" ? "°C" : "%")), isZh);
    const sp = _AQ_SPECS[kind] || (kind === "temp"
      ? { ic: "thermometer", zh: "温度", en: "Temp" }
      : { ic: "water-percent", zh: "湿度", en: "Humidity" });
    const title = isZh ? sp.zh : sp.en;
    if (!valid) {
      let missLbl = "–";
      if (kind === "co2" && dev.online) {
        if (co2Warming) {
          warmupCo2 = true;
          missLbl = isZh ? "预热中" : "Warming";
        } else {
          noDataCo2 = true;
          missLbl = isZh ? "无读数" : "No Data";
        }
      }
      cards.push({ kind, e, title, sp, valid: false, dispVal: "–", unit, evalRes: { tier: -1, lbl: missLbl, color: "var(--uh-sec)", pos: 0, env: kind === "temp" || kind === "hum" } });
      continue;
    }
    const num = Number(rawStr);
    const thr = thrs[kind];
    const ev = _aqEvalMetric(kind, num, unit, thr ? thr.val : null, isZh);
    if (ev.isPollutant) {
      if (ev.tier >= 2) issueCnt++;
      else okCnt++;
      if (ev.tier > worstTier) {
        worstTier = ev.tier;
        worstRec = { kind, title, sp, val: fmtStep(num, num >= 100 ? 1 : 0.1), unit, ev };
      }
    }
    const dispVal = fmtStep(num, kind === "co2" || kind === "tvoc" ? 1 : 0.1);
    cards.push({ kind, e, title, sp, valid: true, dispVal, unit, evalRes: ev, thr });
  }

  const gradeTier = worstTier >= 0 ? worstTier : 0;
  const gradeColor = _AQ_T_COLORS[gradeTier];
  const gradeTxt = (isZh ? ["优", "良", "偏高", "超标"] : ["Good", "Fair", "High", "Poor"])[gradeTier];
  const verdict = !dev.online
    ? (isZh ? "设备离线 · 等待重连" : "Device offline · Waiting reconnect")
    : worstTier < 0
      ? (warmupCo2 ? (isZh ? "传感器预热采集数据中…" : "Sensors warming up…")
        : (noDataCo2 ? (isZh ? "CO₂ 传感器未上报读数" : "CO₂ sensor not reporting") : (isZh ? "等待传感器上报" : "Waiting for readings")))
      : gradeTier >= 2 && worstRec
        ? (isZh ? `${worstRec.title} ${worstRec.ev.lbl} (${worstRec.val} ${worstRec.unit}) · ${worstRec.sp.advZh}` : `${worstRec.title} ${worstRec.ev.lbl} (${worstRec.val} ${worstRec.unit}) · ${worstRec.sp.advEn}`)
        : gradeTier === 1
          ? (isZh ? "空气质量良好 · 各项指标平稳" : "Air quality fair · Metrics normal")
          : (isZh ? "空气优质 · 各项指标均处于健康范围" : "Excellent air quality · All healthy");

  const ledSw = [...(ctlEnts || []), ...(featEnts || [])].find((e) => !e.disabled && e.platform === "switch" && /led|indicator|指示灯/i.test(`${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`));
  const sampleBtn = [...(ctlEnts || []), ...(featEnts || [])].find((e) => !e.disabled && e.platform === "button" && /sample_pm|立即采样|sample/i.test(`${e.key || ""} ${e.entity_id || ""} ${e.name || ""}`));
  const ledOn = ledSw ? entState(panel, ledSw).state === "on" : false;

  const quickBar = (ledSw?.entity_id || sampleBtn?.entity_id) ? `<div class="dev-presets">
    ${ledSw?.entity_id ? `<button type="button" class="btn sm ${ledOn ? "pri on" : ""}" data-a="svc" data-domain="switch" data-svc="${ledOn ? "turn_off" : "turn_on"}" data-eid="${esc(ledSw.entity_id)}">${icon("lightbulb-outline", 14)}${esc(cleanEntName(ledSw, isZh, dev.name))}: ${esc(ledOn ? s.power_on : s.power_off)}</button>` : ""}
    ${sampleBtn?.entity_id ? `<button type="button" class="btn sm" data-a="svc" data-domain="button" data-svc="press" data-eid="${esc(sampleBtn.entity_id)}">${icon("refresh", 14)}${esc(cleanEntName(sampleBtn, isZh, dev.name))}</button>` : ""}
  </div>` : "";

  const html = `<section class="aq-stage" style="--aq-c:${gradeColor}">
    <div class="aq-hero">
      <div class="aq-orb">${esc(worstTier >= 0 ? gradeTxt : "–")}</div>
      <div class="mi-stage-kpi">
        <div class="big" style="font-size:19px">${esc(verdict)}</div>
        <div class="sub">
          <span class="pill ok num">${esc(isZh ? `正常 ${okCnt}` : `${okCnt} OK`)}</span>
          ${issueCnt ? `<span class="pill warn num">${esc(isZh ? `异常 ${issueCnt}` : `${issueCnt} Alert`)}</span>` : ""}
          ${warmupCo2 ? `<span class="pill warn">${esc(isZh ? "CO₂ 预热中" : "CO₂ Warming")}</span>` : ""}
          ${noDataCo2 ? `<span class="pill err">${esc(isZh ? "CO₂ 无读数" : "CO₂ No Data")}</span>` : ""}
        </div>
      </div>
    </div>
    <div class="aq-grid">${cards.map((c) => {
      const ev = c.evalRes;
      const pillCls = !c.valid ? "" : (ev.tier === 0 ? "ok" : (ev.tier >= 2 ? (ev.tier === 3 ? "err" : "warn") : "pri"));
      return `<div class="aq-card t${ev.tier >= 0 ? ev.tier : 0}" style="--aq-mc:${ev.color}">
        <div class="aq-hd">${icon(c.sp.ic, 15)}<b>${esc(c.title)}</b>${c.valid ? `<span class="pill ${pillCls}">${esc(ev.lbl)}</span>` : `<span class="pill">${esc(ev.lbl)}</span>`}${haInfoBtn(c.e, esc, icon, s)}</div>
        <div class="aq-val num"><span>${esc(c.dispVal)}</span><small>${esc(c.unit)}</small></div>
        <div class="aq-bar ${ev.env ? "env" : ""}"><span class="aq-dot" style="--pos:${ev.pos.toFixed(1)}%"></span></div>
        <div class="aq-foot"><span>${esc(c.thr ? (isZh ? `阈值 ${c.thr.val} ${c.thr.unit}` : `Alert > ${c.thr.val} ${c.thr.unit}`) : cleanEntName(c.e, isZh, dev.name))}</span></div>
      </div>`;
    }).join("")}</div>
    ${quickBar}
  </section>`;

  return { html, usedEnts };
}


export function renderDispBlock(dev, s, esc, icon, isZh, panel) {
  const ents = (dev.entities || []).filter((e) => e.display);
  if (!ents.length) return "";
  const attrs = (e, opt) => `data-ch="dispset" data-did="${esc(dev.did)}" data-key="${esc(e.key)}" data-opt="${opt}"`;
  const tempUnits = new Set(["°C", "°F", "℃", "℉"]);
  const states = (panel && panel._hass && panel._hass.states) || {};
  let tempChoices = [];
  if (ents.some((e) => e.platform === "climate")) {
    const c = panel && panel._tsC;
    if (c && c.st === states && c.zh === isZh) {
      tempChoices = c.list;
    } else {
      const list = [];
      for (const [eid, st] of Object.entries(states)) {
        if (!eid.startsWith("sensor.") || !st) continue;
        const a = st.attributes || {};
        if (a.device_class !== "temperature" && !tempUnits.has(a.unit_of_measurement)) continue;
        const fn = a.friendly_name || eid;
        const valTxt = st.state != null && st.state !== "unknown" && st.state !== "unavailable"
          ? ` (${st.state}${a.unit_of_measurement || ""})` : "";
        list.push({ eid, label: `${fn}${valTxt}` });
      }
      tempChoices = list.sort((a, b) => _coll(isZh).compare(a.label, b.label));
      if (panel) panel._tsC = { st: states, zh: isZh, list: tempChoices };
    }
  }
  return `<div class="ios-group"><div class="ios-hd">${icon("tune", 15)}${esc(s.disp_title)}</div>
    ${ents.map((e) => {
      const v = e.display;
      if (e.platform === "climate") {
        const cur = v.temp_sensor || "";
        const opts = cur && !tempChoices.some((x) => x.eid === cur)
          ? [{ eid: cur, label: cur }, ...tempChoices] : tempChoices;
        return `<div class="ios-row"><div class="ios-row-top"><div class="ios-info"><b>${esc(s.disp_temp_sensor)}</b><small>${esc(cleanEntName(e, isZh, dev && dev.name))}</small></div><select ${attrs(e, "temp_sensor")} style="max-width:min(240px,46vw)"><option value="">${esc(s.disp_temp_self)}</option>${opts.map((o) => opt(o.eid, o.label, cur === o.eid, false, esc)).join("")}</select></div><small class="muted">${esc(s.disp_temp_hint)}</small></div>`;
      }
      const ctl = e.platform === "binary_sensor"
        ? `<select ${attrs(e, "binary")}>${["bool", "text", "both"].map((m) => opt(m, s["disp_" + m], v.binary === m, false, esc)).join("")}</select>`
        : `<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap"><label style="font-size:12.5px">${esc(s.disp_dead_zone)} <input type="number" min="0" max="5" value="${esc(v.dead_zone)}" ${attrs(e, "dead_zone")} style="width:60px">%</label><label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px"><input type="checkbox" role="switch" class="sw" ${v.reverse ? "checked" : ""} ${attrs(e, "reverse")}><span>${esc(s.disp_reverse)}</span></label></div>`;
      return `<div class="ios-row"><div class="ios-row-top"><div class="ios-info"><b>${esc(cleanEntName(e, isZh, dev && dev.name))}</b></div>${ctl}</div></div>`;
    }).join("")}</div>`;
}

const _NOISE_ENT_RE = /字节\s*\[?\d|byte\s*\[?\d|bitmask|位掩码|1-4类型|5-8类型|预留|remote-[a-h]\b|-(?:ltype|htype)\b|auth[_-]?or[_-]?not|recipe[_-]?(?:id|command)|remote[_-]?del/i;
const _DEV_BTN_RE = /\b(?:reset|reboot|restart|calibrate|calibration|factory|restore)\b|重置|复位|重启|校准|恢复出厂|滤芯复位/i;
const _DEV_SET_RE = /power[_-]?on[_-]?state|default[_-]?power|power[_-]?memory|power memory|default[_-]?state|indicator[_-]?light|\bled(?:[_-]switch)?\b|child[_-]?lock|physical[-_]?controls?[-_]?locked|flex[-_]?switch|flex[-_ ]mode|wireless[-_]?switch|intel+igent[-_]?switch|inching|\bjog\b|interlock|switch[-_]?mode|button[-_]?mode|motor[-_]?reverse|\bbeep\b|buzzer|button[-_]?tone|prompt[-_]?sound|screen[-_]?(?:on|switch)|auto[-_]?screen|device[-_]?time|remote[-_]?(?:switch|add)|上电默认|通电默认|默认状态|断电记忆|指示灯|状态灯|童锁|按键锁|凌动|灵动|转无线|无线开关|点动|互锁|电机反转|提示音|蜂鸣|按键音|息屏|计量校准|\bflash\b|硬件保护|过载保护|二次确认|遥控开关|添加遥控/i;
const _FEAT_SET_RE = /delay[-_]?time|delaytime|off[-_]?delay|delay off|start[-_]?in[-_]?relative|no[-_]?disturb|\bdnd\b|sensitivity|detection[-_]?distance|no[-_]?one[-_]?determine|quick[-_]?mode|fast[-_]?mode|fade[-_]?|gradient|night[-_]?light|sleep[-_]?config|wake[-_]?config|auto[-_]?keep[-_]?warm|keep[-_]?warm|pot[-_]?lift|flipcover|boiling[-_]?point|winter[-_]?mode|cup[-_]?volume|feed[-_]?plan|feeding|pump[-_]?flux|silence[-_]?on[-_]?demand|extra[-_]?dry|hygiene[-_]?plus|intensiv[-_]?zone|standby|延时关|预约延时|勿扰|灵敏度|感应距离|无人判定|极速模式|缓亮|缓灭|渐变|夜灯|助眠|唤醒|自动保温|提壶记忆|翻盖|沸点|冬季模式|杯量|喂食|流光|超干|卫生\s*\+|强化区|按需静音|待机节能/i;

export function _roomHomeCandidates(panel, roomName) {
  const list = (panel && (panel._devs || (panel._s && panel._s.devices))) || [];
  const want = String(roomName || "").trim().toLowerCase();
  const matched = new Set();
  const allHomesSet = new Set(typeof panel?._homes === "function" ? panel._homes() : []);
  for (const x of list) {
    const h = String((x && x.home) || "").trim();
    if (!h) continue;
    allHomesSet.add(h);
    if (want && String((x && x.room) || "").trim().toLowerCase() === want) matched.add(h);
  }
  return { matched: [...matched], allHomes: [...allHomesSet].sort() };
}

const _HR_CAT_CACHE = new WeakMap();

export function _collectHomeRoomCatalog(panel) {
  const devs = Array.isArray(panel?._devs) ? panel._devs : null;
  const v = panel?._3 ?? 0;
  const rooms = panel?._s?.rooms;
  const cloudHomes = panel?._s?.status?.cloud?.account?.homes || panel?._s?.cloud?.homes;
  const hit = panel && typeof panel === "object" ? _HR_CAT_CACHE.get(panel) : null;
  if (devs && hit && hit.devs === devs && hit.v === v && hit.rooms === rooms && hit.cloudHomes === cloudHomes) {
    return hit.val;
  }
  const allDevs = devs || (panel?._s?.devices) || [];
  const baseHomes = typeof panel?._homes === "function" ? panel._homes() : [];
  const byHome = new Map();
  for (const h of baseHomes) {
    const hs = String(h || "").trim();
    if (hs) byHome.set(hs, new Set());
  }
  if (Array.isArray(cloudHomes)) {
    for (const hm of cloudHomes) {
      const hname = String(hm?.name || "").trim();
      if (!hname) continue;
      if (!byHome.has(hname)) byHome.set(hname, new Set());
      for (const r of hm.rooms || hm.roomlist || []) {
        const rname = String((typeof r === "string" ? r : r?.name) || "").trim();
        if (rname) byHome.get(hname).add(rname);
      }
    }
  }
  const unassignedRooms = new Set();
  for (const x of allDevs) {
    const h = String(x?.home || "").trim();
    const r = String(x?.room || "").trim();
    if (h && !byHome.has(h)) byHome.set(h, new Set());
    if (h && r) byHome.get(h).add(r);
    else if (r) unassignedRooms.add(r);
  }
  const coveredRooms = new Set();
  for (const rs of byHome.values()) for (const r of rs) coveredRooms.add(r);
  for (const r of rooms || []) {
    const rs = String(r || "").trim();
    if (rs && !coveredRooms.has(rs)) unassignedRooms.add(rs);
  }
  const val = {
    homes: [...byHome.keys()].sort((a, b) => a.localeCompare(b, "zh-CN")),
    byHome,
    unassignedRooms,
  };
  if (devs && panel && typeof panel === "object") {
    _HR_CAT_CACHE.set(panel, { devs, v, rooms, cloudHomes, val });
  }
  return val;
}

export function classifyDeviceEntities(dev, ents, panel) {
  const isRouterDev = /\.router\.|minet/i.test((dev && dev.model) || "");
  const isRouterKpi = (e) => isRouterDev && e.platform === "sensor" && /连接设备|下载|上传|connected|download|upload/i.test(`${e.key || ""} ${e.name || ""}`);
  const sensEnts = [];
  const diagEnts = [];
  const ctlEnts = [];
  const featEnts = [];
  const devSetEnts = [];
  const noiseEnts = [];
  const list = ents || [];
  const isSpkDev = /wifispeaker|speaker|soundbox/i.test((dev && dev.model) || "") || list.some((e) => e.platform === "media_player");

  for (const e of list) {
    if (["sensor", "binary_sensor", "event"].includes(e.platform)) {
      if (e.entity_category === "diagnostic" && !isRouterKpi(e)) {
        diagEnts.push(e);
        continue;
      }
      const ss = entState(panel, e);
      const rawVal = hasValState(ss.state) ? ss.state : e.cur_val;
      if (!isRouterKpi(e) && isDiagNoiseEnt(e, rawVal)) diagEnts.push(e);
      else sensEnts.push(e);
      continue;
    }
    const txt = `${e.key || ""} ${e.entity_id || ""} ${e.name || ""} ${e.translation_key || ""} ${e.device_class || ""}`;
    if (e.disabled) {
      if (e.settings_group === "noise") { noiseEnts.push(e); continue; }
      const vr = Array.isArray(e.vrange) ? e.vrange : null;
      const hugeRange = vr && !e.unit && (Number(vr[1]) >= 2147483647 || Number(vr[0]) <= -2147483647);
      if (hugeRange || _NOISE_ENT_RE.test(txt) || (e.platform === "notify" && !isSpkDev && !/virtual|虚拟事件/i.test(txt))) {
        noiseEnts.push(e);
        continue;
      }
    }
    if (e.settings_group === "device") { devSetEnts.push(e); continue; }
    if (e.settings_group === "feature") { featEnts.push(e); continue; }
    if (e.platform === "update" || (e.platform === "button" && (e.device_class === "restart" || _DEV_BTN_RE.test(txt)))) {
      devSetEnts.push(e);
      continue;
    }
    if (!e.primary && !/dual_heater/i.test(txt) && _DEV_SET_RE.test(txt)) {
      devSetEnts.push(e);
      continue;
    }
    const isDirectG2hIr = e.key === "ir_led" && !!e.video_sid;
    if (
      e.entity_category === "config"
      || (e.disabled && !isDirectG2hIr)
      || (!e.primary && !/dual_heater/i.test(txt) && !/^resn\d+/i.test(e.key || "") && _FEAT_SET_RE.test(txt))
    ) {
      featEnts.push(e);
      continue;
    }
    ctlEnts.push(e);
  }
  return { ctlEnts, featEnts, devSetEnts, noiseEnts, sensEnts, diagEnts, isRouterDev };
}


export function _renderDlgLayoutBtn(panel, isZh, esc) {
  const isSide = panel?._dp?.dl === "side";
  const tip = isSide
    ? (isZh ? "切换为居中卡片（毛玻璃背景）" : "Switch to centered card (frosted backdrop)")
    : (isZh ? "切换为侧边弹出（主界面无毛玻璃）" : "Switch to side drawer (clear main view)");
  const svg = isSide
    ? '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><rect x="7.5" y="7.5" width="9" height="9" rx="1.8" fill="currentColor" fill-opacity=".22"/></svg>'
    : '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><line x1="14.5" y1="4.5" x2="14.5" y2="19.5"/><rect x="15" y="5" width="5.5" height="14" rx="1.5" fill="currentColor" fill-opacity=".24" stroke="none"/></svg>';
  return `<button type="button" class="dlg-layout ${isSide ? "on" : ""}" data-a="lazy" data-mod="device" data-fn="prefs_dlg_layout" aria-pressed="${isSide}" title="${esc(tip)}" aria-label="${esc(tip)}">${svg}</button>`;
}


export function _orderedPrefsRooms(panel) {
  const dp = panel?._dp || {};
  const { homes, byHome, unassignedRooms } = _collectHomeRoomCatalog(panel);
  if (homes.length > 1) {
    const items = [];
    for (const h of homes) {
      for (const r of [...(byHome.get(h) || [])]) items.push(`${h} · ${r}`);
    }
    const covered = new Set();
    for (const rs of byHome.values()) for (const r of rs) covered.add(r);
    for (const r of [...unassignedRooms]) {
      if (!covered.has(r)) items.push(r);
    }
    if (typeof panel?._rmCmp === "function") return items.sort((a, b) => panel._rmCmp(a, b, ""));
    const ro = Array.isArray(dp.ro) ? dp.ro : [];
    return items.sort((a, b) => {
      const ia = ro.indexOf(a), ib = ro.indexOf(b);
      if ((ia >= 0 || ib >= 0) && ia !== ib) return (ia < 0 ? 1e9 : ia) - (ib < 0 ? 1e9 : ib);
      return a.localeCompare(b, "zh-CN");
    });
  }
  const rooms = [...(panel?._s?.rooms || [])];
  if (typeof panel?._rmCmp === "function") return rooms.sort((a, b) => panel._rmCmp(a, b));
  const ro = Array.isArray(dp.ro) ? dp.ro : [];
  return rooms.sort((a, b) => {
    const ia = ro.indexOf(a), ib = ro.indexOf(b);
    if ((ia >= 0 || ib >= 0) && ia !== ib) return (ia < 0 ? 1e9 : ia) - (ib < 0 ? 1e9 : ib);
    return a.localeCompare(b, "zh-CN");
  });
}

export function collectLightGroupCandidates(panel, isZh = true) {
  return _collectLgCands(panel, isZh, cleanEntName);
}

export function renderLightGroupMembersControl(dev, panel, esc, icon, isZh, mode = "control") {
  return _renderLgMembersCtl(dev, panel, esc, icon, isZh, mode, { s: loc(isZh ? "zh" : "en"), cleanEntName, iosGroup });
}

export function renderLightGroupFormBody(opts) {
  return _renderLgFormBody({ ...opts, s: loc(opts.isZh ? "zh" : "en"), cleanEntName });
}

export function renderDeviceLightGroupSection(dev, panel, d, esc, icon, isZh) {
  const isGroup = dev.protocol === "light_group" || String(dev.did || "").startsWith("group.uh_");
  if (isGroup) {
    const candidates = collectLightGroupCandidates(panel, isZh);
    const rooms = _orderedPrefsRooms(panel);
    const gid = String(dev.light_group_id || String(dev.did || "").replace(/^group\.uh_/, ""));
    if (d.lg_id !== gid) {
      Object.assign(d, {
        lg_id: gid,
        lg_name: dev.name || gid,
        lg_room: dev.room || "",
        lg_all_mode: !!dev.light_group_all_mode,
        lg_sync_on_off: !!dev.light_group_sync_on_off,
        lg_hide_members: !!dev.light_group_hide_members,
        lg_filter_room: dev.room || "",
        lg_selected: Array.isArray(dev.light_group_entities) ? [...dev.light_group_entities] : [],
      });
    }
    return iosGroup(
      icon("lightbulb", 15),
      esc(isZh ? "灯组成员与联动规则" : "Light Group Members & Mode"),
      renderLightGroupFormBody({ draft: d, candidates, rooms, esc, icon, isZh, gid, showCancel: false, panel }),
    );
  }
  if (dev.excluded || String(dev.did || "").startsWith("group.") || dev.protocol === "light_group" || dev.protocol === "mesh_group") return "";
  const devEids = new Set();
  let isCand = false;
  for (const e of dev.entities || []) {
    if (e.disabled) continue;
    const eid = String(e.entity_id || "").trim().toLowerCase();
    if (!eid || (!eid.startsWith("light.") && !eid.startsWith("switch."))) continue;
    devEids.add(eid);
    if (!isCand && _lightGroupCandEid(dev, e)) isCand = true;
  }
  if (!isCand) return "";
  const allDevs = panel?._devs || panel?._s?.devices || [];
  const joinedGroups = allDevs.filter((x) => {
    if (x.protocol !== "light_group" && !String(x.did || "").startsWith("group.uh_")) return false;
    const ms = new Set((x.group_members || []).map(String));
    const es = new Set((x.light_group_entities || []).map((e) => String(e).toLowerCase()));
    return ms.has(dev.did) || [...devEids].some((eid) => es.has(eid));
  });
  const rowsHtml = joinedGroups.map((g) => `<div class="ios-row ptr" data-a="lazy" data-mod="device" data-fn="open_did" data-did="${esc(g.did)}"><div class="ios-row-top"><div class="ios-ic">${icon("lightbulb", 16, "pri")}</div><div class="ios-info"><b>${esc(g.name || g.did)}</b><small>${esc(g.room || (isZh ? "未分配房间" : "No room"))} · ${(g.light_group_entities || g.group_members || []).length} ${esc(isZh ? "盏灯" : "lights")}${g.light_group_sync_on_off ? ` · ${isZh ? "共同开关" : "Joint Sync"}` : ""}${g.light_group_hide_members ? ` · ${isZh ? "仅暴露灯组" : "HA Group-Only"}` : ""}</small></div>${icon("chevron-right", 16, "muted mi-rtl-flip")}</div></div>`).join("");
  return iosGroup(
    icon("lightbulb", 15),
    esc(isZh ? "联动灯组" : "Light Groups"),
    `${rowsHtml}<div class="ios-row"><div class="acts"><button type="button" class="btn sm pri" data-a="lazy" data-mod="device" data-fn="lg_open_from_dev" data-did="${esc(dev.did)}">${icon("plus", 14)}${esc(isZh ? "以此灯创建 / 管理灯组" : "Create / Manage Light Group")}</button></div></div>`,
  );
}

export const _SUPPORTED_HA_ENT_DOMAINS = new Set([
  "cover", "switch", "light", "fan", "climate", "water_heater", "lock", "button",
  "vacuum", "humidifier", "media_player", "valve", "sensor", "binary_sensor",
  "number", "select", "input_boolean", "input_button",
]);

export function _collectExistingHaEntityCandidates(panel, isZh, draft) {
  const states = panel?._hass?.states || {};
  const allDevs = panel?._devs || panel?._s?.devices || [];
  const nativeEids = new Set();
  const pinnedMap = new Map();
  for (const dev of allDevs) {
    const isCard = Boolean(dev && (dev.ha_entity_card || dev.protocol === "ha_entity"));
    if (isCard) {
      const eid = String(dev.ha_entity_id || String(dev.did || "").replace(/^ha_ent:/, "")).trim().toLowerCase();
      if (eid) pinnedMap.set(eid, dev);
      continue;
    }
    for (const ent of dev?.entities || []) {
      const eid = String(ent?.entity_id || "").trim().toLowerCase();
      if (eid) nativeEids.add(eid);
    }
  }
  const q = String(draft?.ha_ent_q || "").trim().toLowerCase();
  const domFilter = String(draft?.ha_ent_dom || "all").trim().toLowerCase();
  const mainDoms = new Set(["cover", "switch", "light", "fan", "climate", "lock", "button", "sensor", "binary_sensor"]);
  const domainRank = (dom) => (dom === "cover" ? 0 : (dom === "switch" || dom === "light" || dom === "lock" || dom === "climate" ? 1 : 2));
  const out = [];
  for (const [rawEid, st] of Object.entries(states)) {
    const eid = String(rawEid || "").trim().toLowerCase();
    if (!eid || nativeEids.has(eid)) continue;
    const dot = eid.indexOf(".");
    if (dot <= 0) continue;
    const dom = eid.slice(0, dot);
    if (!_SUPPORTED_HA_ENT_DOMAINS.has(dom)) continue;
    if (domFilter !== "all") {
      if (domFilter === "other") {
        if (mainDoms.has(dom)) continue;
      } else if (dom !== domFilter) {
        continue;
      }
    }
    const name = String(st?.attributes?.friendly_name || "").trim() || eid;
    if (q && !eid.includes(q) && !name.toLowerCase().includes(q)) continue;
    out.push({
      entity_id: eid,
      domain: dom,
      name,
      state: String(st?.state ?? "unknown"),
      assumed: Boolean(st?.attributes?.assumed_state),
      pinned: pinnedMap.has(eid),
      pinnedDev: pinnedMap.get(eid) || null,
    });
  }
  out.sort((a, b) => (a.pinned !== b.pinned ? (a.pinned ? 1 : -1) : domainRank(a.domain) - domainRank(b.domain) || a.name.localeCompare(b.name, isZh ? "zh-CN" : "en")));
  return { items: out, pinned: [...pinnedMap.values()] };
}

export function renderDevicePrefsDialog({ panel, esc = _esc, icon, lang }) {
  const isZh = isZhLang(lang);
  const dp = panel?._dp || { dh: "", lg: 0, hs: 0, ro: [] };
  const draft = lazyDraft(panel, "device");
  const homes = typeof panel?._homes === "function" ? panel._homes() : [];
  const rooms = _orderedPrefsRooms(panel);
  const allDevs = panel?._devs || panel?._s?.devices || [];
  const lgGroups = allDevs.filter((x) => String(x.did || "").startsWith("group.uh_") || x.protocol === "light_group");
  const candidates = collectLightGroupCandidates(panel, isZh);
  const byRoom = new Map();
  for (const c of candidates) {
    if (!c.room) continue;
    const arr = byRoom.get(c.room) || [];
    arr.push(c);
    byRoom.set(c.room, arr);
  }
  const quickRooms = [...byRoom.entries()].filter(([, arr]) => arr.length >= 2).sort((a, b) => b[1].length - a[1].length);
  const lgListHtml = lgGroups.length
    ? lgGroups.map((g) => {
        const gid = String(g.light_group_id || String(g.did || "").replace(/^group\.uh_/, ""));
        const mCnt = (g.light_group_entities || g.group_members || []).length;
        return `<div class="ios-row"><div class="ios-row-top">
          <div class="ios-ic">${icon("lightbulb", 17, g.online ? "pri" : "muted")}</div>
          <div class="ios-info"><b>${esc(g.name || g.did)}</b><small>${esc(g.room || (isZh ? "自动房间" : "Auto room"))} · ${mCnt} ${esc(isZh ? "盏灯" : "lights")}${g.light_group_all_mode ? ` · ${isZh ? "全开判定" : "All-On"}` : ""}${g.light_group_sync_on_off ? ` · ${isZh ? "共同开关" : "Joint Sync"}` : ""}${g.light_group_hide_members ? ` · ${isZh ? "仅暴露灯组" : "HA Group-Only"}` : ""}</small></div>
          <div class="acts" style="display:flex;gap:4px">
            <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="open_did" data-did="${esc(g.did)}">${esc(isZh ? "控制" : "Control")}</button>
            <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="lg_edit" data-gid="${esc(gid)}">${esc(isZh ? "编辑" : "Edit")}</button>
            <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="device" data-fn="lg_delete" data-gid="${esc(gid)}">${icon("delete-outline", 14)}</button>
          </div>
        </div></div>`;
      }).join("")
    : `<div class="ios-row"><div class="ios-info"><small>${esc(isZh ? "暂未创建自定义灯组，点右侧「+ 新建灯组」或下方同房间快捷建组。" : "No custom light groups yet. Use '+ New Group' or a room preset below.")}</small></div></div>`;
  const quickRoomHtml = quickRooms.length
    ? `<div class="ios-row"><div style="display:grid;gap:6px"><small class="muted">${esc(isZh ? "同房间一键建组：" : "1-click room presets:")}</small><div class="lg-chips">${quickRooms.map(([rm, items]) => `<button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="lg_room_quick" data-room="${esc(rm)}">${icon("plus", 13)}${esc(rm)} (${items.length})</button>`).join("")}</div></div></div>`
    : "";
  const lgEditorHtml = draft.lg_editing ? renderLightGroupFormBody({ draft, candidates, rooms, esc, icon, isZh, gid: String(draft.lg_id || ""), showCancel: true, panel }) : "";
  const { items: haEntItems, pinned: haPinned } = _collectExistingHaEntityCandidates(panel, isZh, draft);
  const haDomTabs = [
    ["all", isZh ? "全部" : "All"],
    ["cover", isZh ? "门控 / 窗帘" : "Cover"],
    ["switch", isZh ? "开关" : "Switch"],
    ["light", isZh ? "灯光" : "Light"],
    ["climate", isZh ? "空调" : "Climate"],
    ["fan", isZh ? "风扇" : "Fan"],
    ["lock", isZh ? "门锁" : "Lock"],
    ["button", isZh ? "按钮" : "Button"],
    ["sensor", isZh ? "传感器" : "Sensor"],
    ["other", isZh ? "其他" : "Other"],
  ];
  const curHaDom = String(draft.ha_ent_dom || "all");
  const haPinnedHtml = haPinned.length
    ? haPinned.map((g) => {
        const eid = String(g.ha_entity_id || String(g.did || "").replace(/^ha_ent:/, ""));
        return `<div class="ios-row"><div class="ios-row-top">
          <div class="ios-ic">${icon("plus", 16, g.online ? "pri" : "muted")}</div>
          <div class="ios-info"><b>${esc(g.name || eid)}</b><small><code>${esc(eid)}</code>${g.room ? ` · ${esc(g.room)}` : ""}</small></div>
          <div class="acts" style="display:flex;gap:4px">
            <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="open_did" data-did="${esc(g.did)}">${esc(isZh ? "控制" : "Control")}</button>
            <button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="device" data-fn="ha_ent_delete" data-eid="${esc(eid)}" aria-label="${esc(isZh ? "移除卡片" : "Remove")}">${icon("delete-outline", 14)}</button>
          </div>
        </div></div>`;
      }).join("")
    : "";
  const haCandRows = haEntItems.slice(0, 40).map((it) => {
    const stateDesc = it.assumed
      ? (isZh ? `估算 · ${it.state}` : `Assumed · ${it.state}`)
      : (it.state === "unknown" ? (isZh ? "未确认" : "Unconfirmed") : it.state);
    return `<div class="ios-row"><div class="ios-row-top">
      <div class="ios-info"><b>${esc(it.name)}</b><small><code>${esc(it.entity_id)}</code> · ${esc(stateDesc)}</small></div>
      ${it.pinned
        ? `<button type="button" class="btn sm danger-ghost" data-a="lazy" data-mod="device" data-fn="ha_ent_delete" data-eid="${esc(it.entity_id)}">${esc(isZh ? "移除" : "Remove")}</button>`
        : `<button type="button" class="btn sm pri" data-a="lazy" data-mod="device" data-fn="ha_ent_add" data-eid="${esc(it.entity_id)}">${icon("plus", 14)}${esc(isZh ? "添加" : "Add")}</button>`}
    </div></div>`;
  }).join("");
  const haEntGroupHtml = `<div class="ios-group">
    <div class="ios-hd">${icon("plus", 15)}${esc(isZh ? "添加已有 HA 实体卡片" : "Add Existing HA Entity Cards")}<span style="flex:1"></span><span class="muted num">${haEntItems.length}</span></div>
    <div class="ios-row hint"><small class="muted">${esc(isZh ? "搜索并添加其他集成或 YAML（如 MQTT cover）创建的已有实体，无需关联设备；直接复用原实体，不产生重复实体或 HomeKit 桥接，移除不影响原自动化。" : "Search & pin existing HA entities (including YAML/MQTT entities without device_id). Reuses original entities with no duplicates or extra HomeKit bridges.")}</small></div>
    ${haPinnedHtml}
    <div class="ios-row"><div class="raw-grid">
      ${fieldHtml(esc(isZh ? "搜索名称 / 实体 ID" : "Search name or entity_id"), `<input type="search" data-bind="lazy.device.ha_ent_q" value="${esc(draft.ha_ent_q || "")}" placeholder="${esc(isZh ? "例如：cover.garage 或 车库门" : "e.g. cover.garage")}">`)}
      ${fieldHtml(esc(isZh ? "指定房间（可选）" : "Assign room (optional)"), `<input type="text" list="uh-ha-ent-rooms" data-bind="lazy.device.ha_ent_room" value="${esc(draft.ha_ent_room || "")}" placeholder="${esc(isZh ? "留空则按 HA 区域" : "Auto from HA area")}"><datalist id="uh-ha-ent-rooms">${rooms.map((r) => `<option value="${esc(r.includes(" · ") ? r.split(" · ").pop() : r)}"></option>`).join("")}</datalist>`)}
    </div><div class="lg-chips" style="margin-top:8px">${haDomTabs.map(([dm, lb]) => `<button type="button" class="btn sm ${curHaDom === dm ? "pri" : ""}" data-a="lazy" data-mod="device" data-fn="ha_ent_filter_dom" data-dom="${esc(dm)}">${esc(lb)}</button>`).join("")}</div></div>
    ${haCandRows || `<div class="ios-row"><div class="ios-info"><small>${esc(isZh ? "没有匹配的 HA 实体，请尝试清空筛选条件或更换关键词。" : "No matching HA entities found.")}</small></div></div>`}
  </div>`;
  const lgModes = [
    [0, isZh ? "全部灯光" : "All lights"],
    [1, isZh ? "隐藏灯组内单灯" : "Hide grouped lights"],
    [2, isZh ? "只显示灯组" : "Light groups only"],
  ];
  const homeSelect = homes.length > 0
    ? `<div class="ios-row"><div class="ios-row-top"><div class="ios-ic">${icon("home-automation", 18)}</div><div class="ios-info"><b>${isZh ? "默认显示家庭" : "Default Home"}</b><small>${isZh ? "多家庭时打开设备页默认选中该家庭" : "Selected automatically on Devices view"}</small></div><select data-ch="dev_ctl" data-mode="prefs_home">${opt("", isZh ? "全部家庭" : "All homes", !dp.dh, false, esc)}${homes.map((h) => opt(h, h, dp.dh === h, false, esc)).join("")}</select></div></div>`
    : `<div class="ios-row"><div class="ios-row-top"><div class="ios-ic">${icon("home-automation", 18)}</div><div class="ios-info"><b>${isZh ? "默认显示家庭" : "Default Home"}</b><small>${isZh ? "仅单个家庭时无需切换，已自动显示当前家庭" : "Single home detected; auto-selected"}</small></div></div></div>`;
  const roomRows = rooms.length
    ? rooms.map((rm, idx) => {
        const dispRm = homes.length > 1 && rm.includes(" · ") ? rm.replace(" · ", " - ") : rm;
        return `<div class="ios-row"><div class="ios-row-top"><div class="ios-info"><b>${esc(dispRm)}</b></div><div class="acts" style="display:flex;gap:4px">
        <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="prefs_room_move" data-room="${esc(rm)}" data-dir="top" ${idx === 0 ? "disabled" : ""} title="${isZh ? "置顶" : "Top"}">${isZh ? "置顶" : "Top"}</button>
        <button type="button" class="ib" data-a="lazy" data-mod="device" data-fn="prefs_room_move" data-room="${esc(rm)}" data-dir="up" ${idx === 0 ? "disabled" : ""} aria-label="${isZh ? "上移" : "Move up"}">${icon("arrow-up", 16)}</button>
        <button type="button" class="ib" data-a="lazy" data-mod="device" data-fn="prefs_room_move" data-room="${esc(rm)}" data-dir="down" ${idx === rooms.length - 1 ? "disabled" : ""} aria-label="${isZh ? "下移" : "Move down"}">${icon("arrow-down", 16)}</button>
      </div></div></div>`;
      }).join("")
    : `<div class="ios-row"><div class="ios-info"><small>${isZh ? "暂无已分配房间" : "No rooms found"}</small></div></div>`;

  return `<div class="dlg-shell">
    <div class="dlg-grab" aria-hidden="true"></div>
    <div class="mi-topbar">
      <div class="dlg-ic act">${icon("tune", 22)}</div>
      <div class="dlg-hd-txt">
        <h1 id="uh-dev-title">${isZh ? "设备页显示配置" : "Devices View Preferences"}</h1>
        <div class="dlg-sub"><span>${isZh ? "本地保存于当前浏览器，随时可调整" : "Saved locally in this browser"}</span></div>
      </div>
      ${_renderDlgLayoutBtn(panel, isZh, esc)}
      <button type="button" class="dlg-close" data-a="dev_close" title="${isZh ? "关闭" : "Close"}" aria-label="${isZh ? "关闭" : "Close"}">${icon("close", 18)}</button>
    </div>
    <div class="dlg-body">
      ${draft.ha_ent_picker ? haEntGroupHtml : ""}
      <div class="ios-group">
        <div class="ios-hd">${icon("tune", 15)}${isZh ? "卡片弹出样式与显示过滤" : "Popup Layout & Display Filters"}</div>
        <div class="ios-row"><div class="ios-row-top" style="flex-wrap:wrap;gap:10px"><div class="ios-info"><b>${isZh ? "设备详情弹出样式" : "Device Card Layout"}</b><small>${isZh ? "居中毛玻璃弹窗，或右侧抽屉（主界面保持清晰无毛玻璃）" : "Centered card with frosted blur, or right drawer without blurring main view"}</small></div><div class="mi-seg" role="group" aria-label="${isZh ? "设备详情弹出样式" : "Device Card Layout"}"><button type="button" class="mi-seg-btn ${dp.dl !== "side" ? "on" : ""}" data-a="lazy" data-mod="device" data-fn="prefs_dlg_layout" data-val="center">${isZh ? "居中毛玻璃" : "Center Blur"}</button><button type="button" class="mi-seg-btn ${dp.dl === "side" ? "on" : ""}" data-a="lazy" data-mod="device" data-fn="prefs_dlg_layout" data-val="side">${isZh ? "侧边无毛玻璃" : "Side Clear"}</button></div></div></div>
        ${homeSelect}
        <div class="ios-row"><div class="ios-row-top"><div class="ios-ic">${icon("lightbulb", 18)}</div><div class="ios-info"><b>${isZh ? "灯组与单灯显示" : "Light Group Display"}</b><small>${isZh ? "隐藏已加入灯组或同房间灯组内的单灯，或只显示灯组" : "Hide member lights or show light groups only"}</small></div></div>
          <div class="mi-seg-grid">${lgModes.map(([val, lbl]) => `<button type="button" class="mi-seg-btn ${Number(dp.lg || 0) === val ? "on" : ""}" data-a="lazy" data-mod="device" data-fn="prefs_lg" data-val="${val}">${esc(lbl)}</button>`).join("")}</div>
        </div>
        <div class="ios-row"><div class="ios-row-top"><div class="ios-ic">${icon("toggle-switch", 18)}</div><div class="ios-info"><b>${isZh ? "隐藏「开关」类设备" : "Hide Switch Devices"}</b><small>${isZh ? "默认隐藏开关卡片，点击分类标签仍可查看" : "Hide switch cards in room list; category filter still works"}</small></div>
          <label><input type="checkbox" role="switch" class="sw" data-ch="dev_ctl" data-mode="prefs_hs" ${dp.hs ? "checked" : ""}></label>
        </div></div>
      </div>
      ${!draft.ha_ent_picker ? haEntGroupHtml : ""}
      <div class="ios-group">
        <div class="ios-hd">${icon("lightbulb", 15)}${esc(isZh ? "灯组配置与管理" : "Light Group Manager")}<span style="flex:1"></span><button type="button" class="btn sm pri" data-a="lazy" data-mod="device" data-fn="lg_new">${icon("plus", 14)}${esc(isZh ? "新建灯组" : "New Group")}</button></div>
        ${lgListHtml}
        ${quickRoomHtml}
        ${lgEditorHtml}
      </div>
      <div class="ios-group prefs-rooms">
        <div class="ios-hd">${icon("view-dashboard-outline", 15)}${isZh ? (homes.length > 1 ? "房间排序（家庭 - 房间）" : "房间排序") : (homes.length > 1 ? "Room Order (Home - Room)" : "Room Order")}<span style="flex:1"></span><button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="prefs_room_reset">${isZh ? "恢复默认排序" : "Reset order"}</button></div>
        ${roomRows}
      </div>
    </div>
    <div class="dlg-foot">
      <button type="button" class="btn sm" data-a="lazy" data-mod="device" data-fn="prefs_reset_all">${isZh ? "重置全部配置" : "Reset All"}</button>
      <button type="button" class="btn sm pri" data-a="dev_close">${isZh ? "完成" : "Done"}</button>
    </div>
  </div>`;
}
