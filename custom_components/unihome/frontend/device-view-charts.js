// Temperature & humidity SVG trend charts and comfort composite card.
import { areClipUrlsFresh, bumpClipCacheVersion, COMMON_STATE_ZH, copyText, ensureStyle, esc as _esc, fieldHtml, fmtBytes, fmtClipBytes, fmtClipDuration, fmtClipEventType, fmtClipTime, fmtEventTime, fmtFloat, fmtIsoFinishTime, fmtLocalFullTime, fmtMs, fmtOptionLabel, fmtRelTime, fmtScaledValUnit, fmtStep, fmtUnit, fmtUptime, getClipCacheVersion, haFormatState, hasValState, isClipUrlFresh, isIsoTimestamp, isZhLang, lazyDraft, openCameraArchive, openMoreInfo, opt, pickLocale, rangeSlider, safeClipUrl, safeImgSrc, safeNum, setHaWebRtcMuted, sliderPct, startHaWebRtc, stopAllHaWebRtc, stopHaWebRtc, syncHaWebRtcVideo } from "./view-utils.js";
import { ACTIVE_ST, CONN_ZH, COUNTDOWN_RE, ENT_ZH, EVENT_TYPE_ZH, FAN_ZH, HVAC_ZH, L, LIGHT_SCENES, PRESET_ZH, RAW_ENT_DOMAIN_ZH, RGB_SWATCHES, STATE_ZH, SWING_ZH, YEELIGHT_SCENE_ZH, _AQ_KIND_RE, _AQ_SPECS, _AQ_T_COLORS, _aqEvalMetric, _aqKind, _coll, _isTempF, _toCelsius, cleanEntName, connLabel, fmtEventType, fmtFanMode, fmtHvacMode, fmtPresetMode, fmtState, fmtSwingMode, fmtWhMode, fmtWhStatus, isAirQualityMonitor, isDiagNoiseEnt, isFaultEnt, isHealthyFaultVal, isIdleCountdownEnt, loc, renderFaultPill, stripDevPrefix } from "./device-view-i18n.js";
import { ctlBlock, db, entDomain, entHint, entIcon, entState, fmtEventParts, haInfoBtn, hexToRgb, initDialog, iosGroup, miotTag, onPreviewInput, parseJsonOrPrim, pwrBtn, renderControlRow, rgbToHex, sb, segButtons, srow, togSvc } from "./device-view-controls.js";

export const _HT_CACHE = new Map();
export const _HT_INFLIGHT = new Map();
const _HT_TTL_MS = 60_000;
const _HT_MAX = 32;
const _htCacheSet = (key, val) => {
  if (_HT_CACHE.has(key)) _HT_CACHE.delete(key);
  else if (_HT_CACHE.size >= _HT_MAX) _HT_CACHE.delete(_HT_CACHE.keys().next().value);
  _HT_CACHE.set(key, val);
};

export function _extractHtEntities(sensEnts) {
  let tempEnt = null, humEnt = null, batEnt = null;
  for (const e of sensEnts || []) {
    if (e.disabled) continue;
    const k = _aqKind(e);
    if (!tempEnt && (e.device_class === "temperature" || k === "temp")) tempEnt = e;
    else if (!humEnt && (e.device_class === "humidity" || k === "hum")) humEnt = e;
    else if (!batEnt && e.device_class === "battery") batEnt = e;
  }
  return { tempEnt, humEnt, batEnt };
}

export function isTempHumidityDevice(dev, sensEnts, isAqDev, hasControls) {
  if (isAqDev) return false;
  const { tempEnt, humEnt } = _extractHtEntities(sensEnts);
  if (!tempEnt && !humEnt) return false;
  if (!hasControls) return true;
  return /sensor_ht|weather|cleargrass|qingping|miaomiaoce|cgllc|vchon/i.test(String(dev?.model || ""));
}

function _fmtHtRelTime(tsMs, isZh) {
  return fmtRelTime(tsMs, isZh, "刚刚更新");
}

function _fmtHtTick(ms, range) {
  const dt = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  if (range === "24h") return `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}${range === "7d" ? ` ${pad(dt.getHours())}:00` : ""}`;
}

function _downsampleHtSeries(pts, maxPts = 72) {
  if (pts.length <= maxPts) return pts;
  const out = [];
  const step = pts.length / maxPts;
  for (let i = 0; i < maxPts; i++) {
    const start = Math.floor(i * step);
    const end = Math.min(pts.length, Math.floor((i + 1) * step));
    const slice = pts.slice(start, Math.max(start + 1, end));
    const vals = slice.map((p) => p.val);
    const mins = slice.map((p) => (p.min != null ? p.min : p.val));
    const maxs = slice.map((p) => (p.max != null ? p.max : p.val));
    const mid = slice[Math.floor(slice.length / 2)];
    out.push({
      ts: mid.ts,
      val: vals.reduce((a, b) => a + b, 0) / vals.length,
      min: Math.min(...mins),
      max: Math.max(...maxs),
    });
  }
  return out;
}

const _MAX_DATE_MS = 8.64e15;

function _normHistoryRows(rawRows) {
  if (!Array.isArray(rawRows)) return [];
  const out = [];
  for (const r of rawRows) {
    if (!r || typeof r !== "object") continue;
    const rawS = r.s !== undefined ? r.s : r.state;
    if (!hasValState(rawS)) continue;
    const num = Number(rawS);
    if (!Number.isFinite(num)) continue;
    let ts = null;
    if (typeof r.lu === "number" && Number.isFinite(r.lu) && Math.abs(r.lu * 1000) <= _MAX_DATE_MS) ts = r.lu * 1000;
    else if (typeof r.lc === "number" && Number.isFinite(r.lc) && Math.abs(r.lc * 1000) <= _MAX_DATE_MS) ts = r.lc * 1000;
    else if (r.last_updated || r.last_changed) {
      const parsed = Date.parse(r.last_updated || r.last_changed);
      if (Number.isFinite(parsed) && Math.abs(parsed) <= _MAX_DATE_MS) ts = parsed;
    }
    if (ts != null) out.push({ ts, val: num });
  }
  out.sort((a, b) => a.ts - b.ts);
  return _downsampleHtSeries(out, 72);
}

function _normStatsRows(rawRows) {
  if (!Array.isArray(rawRows)) return [];
  const out = [];
  for (const r of rawRows) {
    if (!r || typeof r !== "object") continue;
    const ts = typeof r.start === "number" ? r.start : Date.parse(r.start || "");
    if (!Number.isFinite(ts) || Math.abs(ts) > _MAX_DATE_MS) continue;
    const val = r.mean != null ? Number(r.mean) : (r.state != null ? Number(r.state) : NaN);
    if (!Number.isFinite(val)) continue;
    const mn = r.min != null && Number.isFinite(Number(r.min)) ? Number(r.min) : val;
    const mx = r.max != null && Number.isFinite(Number(r.max)) ? Number(r.max) : val;
    out.push({ ts, val, min: mn, max: mx });
  }
  out.sort((a, b) => a.ts - b.ts);
  return _downsampleHtSeries(out, 84);
}

function _ensureHtHistory(panel, did, tempEid, humEid, range) {
  let eids, effRange;
  if (Array.isArray(tempEid)) {
    eids = tempEid.filter(Boolean);
    effRange = humEid;
  } else {
    eids = [tempEid, humEid].filter(Boolean);
    effRange = range;
  }
  range = effRange;
  if (!panel || typeof panel._ws !== "function" || !eids.length) return { status: "empty", series: {} };
  const key = `${did}:${range}:${eids.join(",")}`;
  const cached = _HT_CACHE.get(key);
  if (cached && (Date.now() - cached.at) < _HT_TTL_MS) {
    _HT_CACHE.delete(key);
    _HT_CACHE.set(key, cached);
    return { status: "ready", series: cached.series };
  }
  if (_HT_INFLIGHT.has(key)) return { status: cached ? "ready" : "loading", series: cached ? cached.series : {} };

  const now = new Date();
  const msBack = range === "30d" ? 30 * 86400e3 : (range === "7d" ? 7 * 86400e3 : 24 * 3600e3);
  const startIso = new Date(now.getTime() - msBack).toISOString();
  const endIso = now.toISOString();

  const p = (async () => {
    const series = {};
    if (range === "24h") {
      const res = await panel._ws("history/history_during_period", {
        start_time: startIso,
        end_time: endIso,
        entity_ids: eids,
        include_start_time_state: true,
        significant_changes_only: false,
        minimal_response: true,
        no_attributes: true,
      }).catch(() => ({}));
      for (const eid of eids) series[eid] = _normHistoryRows(res?.[eid]);
    } else {
      const statRes = await panel._ws("recorder/statistics_during_period", {
        start_time: startIso,
        end_time: endIso,
        statistic_ids: eids,
        period: range === "7d" ? "hour" : "day",
        types: ["mean", "min", "max", "state"],
      }).catch(() => ({}));
      const missing = [];
      for (const eid of eids) {
        const pts = _normStatsRows(statRes?.[eid]);
        series[eid] = pts;
        if (!pts.length) missing.push(eid);
      }
      if (missing.length) {
        const fbRes = await panel._ws("history/history_during_period", {
          start_time: startIso,
          end_time: endIso,
          entity_ids: missing,
          include_start_time_state: true,
          significant_changes_only: false,
          minimal_response: true,
          no_attributes: true,
        }).catch(() => ({}));
        for (const eid of missing) series[eid] = _normHistoryRows(fbRes?.[eid]);
      }
    }
    _htCacheSet(key, { at: Date.now(), series });
  })().catch(() => {
    _htCacheSet(key, { at: Date.now() - (_HT_TTL_MS - 10_000), series: {} });
  }).finally(() => {
    _HT_INFLIGHT.delete(key);
    if (panel?._s?.devDid === did) {
      if (typeof panel._renderDlg === "function") panel._renderDlg();
      else if (typeof panel._render === "function") panel._render(1);
    }
  });
  _HT_INFLIGHT.set(key, p);
  return { status: cached ? "ready" : "loading", series: cached ? cached.series : {} };
}

function _computeTrendDelta(pts, range, stepEps) {
  if (!pts || pts.length < 2) return null;
  const last = pts[pts.length - 1];
  let ref = pts[0];
  if (range === "24h") {
    const targetTs = last.ts - 3600_000;
    let bestDiff = Infinity;
    for (let i = pts.length - 2; i >= 0; i--) {
      const diff = Math.abs(pts[i].ts - targetTs);
      if (diff <= bestDiff) { bestDiff = diff; ref = pts[i]; }
    }
  }
  const delta = last.val - ref.val;
  const dir = Math.abs(delta) < stepEps ? "flat" : (delta > 0 ? "up" : "down");
  return { delta, dir };
}

function _htTrendBadge(trend, unit, isZh, esc) {
  if (!trend) return "";
  const txt = trend.dir === "flat"
    ? (isZh ? "持平" : "Steady")
    : `${trend.delta > 0 ? "+" : ""}${trend.delta.toFixed(1)}${unit}`;
  const arrowSvg = trend.dir === "up"
    ? '<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 2.5 10 7H7.3v2.8H4.7V7H2z" fill="currentColor"/></svg>'
    : trend.dir === "down"
      ? '<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 9.5 2 5h2.7V2.2h2.6V5H10z" fill="currentColor"/></svg>'
      : '<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><path d="M2 6h8M7.5 3.5 10 6l-2.5 2.5" stroke="currentColor" stroke-width="1.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  return `<span class="ht-trend ${trend.dir} num">${arrowSvg}<span>${esc(txt)}</span></span>`;
}

function _smoothSvgPath(coords) {
  if (!coords.length) return "";
  if (coords.length === 1) return `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
  let d = `M ${coords[0].x.toFixed(1)} ${coords[0].y.toFixed(1)}`;
  for (let i = 0; i < coords.length - 1; i++) {
    const p0 = coords[Math.max(0, i - 1)];
    const p1 = coords[i];
    const p2 = coords[i + 1];
    const p3 = coords[Math.min(coords.length - 1, i + 2)];
    let cp1x = p1.x + (p2.x - p0.x) / 6;
    let cp1y = p1.y + (p2.y - p0.y) / 6;
    let cp2x = p2.x - (p3.x - p1.x) / 6;
    let cp2y = p2.y - (p3.y - p1.y) / 6;
    const minY = Math.min(p1.y, p2.y), maxY = Math.max(p1.y, p2.y);
    cp1y = Math.max(minY, Math.min(maxY, cp1y));
    cp2y = Math.max(minY, Math.min(maxY, cp2y));
    cp1x = Math.max(p1.x, Math.min(p2.x, cp1x));
    cp2x = Math.max(p1.x, Math.min(p2.x, cp2x));
    d += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)}, ${cp2x.toFixed(1)} ${cp2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

export function _evalComfortComposite(tVal, hVal, isZh, tempUnit = "°C") {
  const tC = tVal != null ? _toCelsius(tVal, tempUnit) : null;
  if (tC == null && hVal == null) {
    return { color: "var(--uh-sec)", label: isZh ? "暂无数据" : "No Data", adv: isZh ? "等待传感器上报" : "Waiting for sensor readings" };
  }
  const cold = tC != null && tC < 18, hot = tC != null && tC > 26;
  const dry = hVal != null && hVal < 40, wet = hVal != null && hVal > 60;
  if (!cold && !hot && !dry && !wet) {
    return { color: "#10b981", label: isZh ? "舒适" : "Comfortable", adv: isZh ? "温湿度处于适宜范围" : "Ideal temperature & humidity" };
  }
  if (cold && dry) return { color: "#38bdf8", label: isZh ? "干冷" : "Cold & Dry", adv: isZh ? "偏冷且干燥，注意保暖保湿" : "Cold & dry air" };
  if (cold && wet) return { color: "#0284c7", label: isZh ? "湿冷" : "Cold & Damp", adv: isZh ? "体感湿冷，注意除湿保暖" : "Chilly and damp" };
  if (hot && wet) return { color: "#ef4444", label: isZh ? "闷热" : "Hot & Humid", adv: isZh ? "温湿度偏高，建议制冷除湿" : "Warm & humid air" };
  if (hot && dry) return { color: "#f97316", label: isZh ? "干热" : "Hot & Dry", adv: isZh ? "气温偏高且干燥，建议通风降温" : "Warm & dry air" };
  if (dry) return { color: "#f59e0b", label: isZh ? "偏干" : "Dry", adv: isZh ? "空气偏干燥，建议开启加湿" : "Low humidity, consider humidifying" };
  if (wet) return { color: "#0ea5e9", label: isZh ? "偏湿" : "Humid", adv: isZh ? "空气偏潮湿，注意通风防潮" : "High humidity, ventilate room" };
  if (cold) return { color: "#38bdf8", label: isZh ? "偏凉" : "Cool", adv: isZh ? "室内偏凉，注意适度保暖" : "Slightly cool indoors" };
  return { color: "#f97316", label: isZh ? "偏热" : "Warm", adv: isZh ? "气温偏高，建议适度降温" : "Warm indoors" };
}

function _buildHtSeriesStats(pts) {
  if (!pts || !pts.length) return null;
  let hi = pts[0], lo = pts[0], sum = 0;
  for (const p of pts) {
    sum += p.val;
    const pMax = p.max != null ? p.max : p.val;
    const pMin = p.min != null ? p.min : p.val;
    if (pMax >= (hi.max != null ? hi.max : hi.val)) hi = { ts: p.ts, val: pMax };
    if (pMin <= (lo.min != null ? lo.min : lo.val)) lo = { ts: p.ts, val: pMin };
  }
  return { max: hi.val, maxTs: hi.ts, min: lo.val, minTs: lo.ts, avg: sum / pts.length };
}

export function _renderHtChartCard(dev, tempEnt, humEnt, panel, draft, s, esc, icon, isZh, extraMetrics = null) {
  const hasAq = Array.isArray(extraMetrics) && extraMetrics.length > 0;
  if (!hasAq && !tempEnt && !humEnt) return "";
  const range = ["24h", "7d", "30d"].includes(draft.ht_range) ? draft.ht_range : "24h";
  const hasBoth = !!(tempEnt && humEnt);
  const aqById = new Map();
  if (hasAq) {
    for (const m of extraMetrics) {
      if (m && m.id && m.ent && !aqById.has(m.id)) aqById.set(m.id, m);
    }
  }
  const aqTabsList = hasAq
    ? [
        ...extraMetrics.filter((m) => m && m.id && m.ent && aqById.get(m.id) === m).map((m) => [m.id, m.label]),
        ...(hasBoth ? [["both", isZh ? "温湿度" : "T+H"]] : []),
      ]
    : [];
  const validAqIds = new Set(aqTabsList.map(([id]) => id));
  let metric;
  if (hasAq) {
    metric = validAqIds.has(draft.ht_metric)
      ? draft.ht_metric
      : (aqById.has("co2") ? "co2" : (aqById.has("pm25") ? "pm25" : (hasBoth ? "both" : aqTabsList[0][0])));
  } else {
    metric = ["temp", "hum", "both"].includes(draft.ht_metric) ? draft.ht_metric : (hasBoth ? "both" : (tempEnt ? "temp" : "hum"));
    if (!hasBoth) metric = tempEnt ? "temp" : "hum";
  }

  const activeAq = hasAq && metric !== "both" ? aqById.get(metric) : null;
  const isPollutant = !!(activeAq && activeAq.id !== "temp" && activeAq.id !== "hum");
  const tempUnit = tempEnt ? fmtUnit((entState(panel, tempEnt).attributes || {}).unit_of_measurement || tempEnt.unit || "°C", isZh) : "°C";
  const humUnit = humEnt ? fmtUnit((entState(panel, humEnt).attributes || {}).unit_of_measurement || humEnt.unit || "%", isZh) : "%";
  const hist = isPollutant
    ? _ensureHtHistory(panel, dev.did, [activeAq.ent?.entity_id || ""], range)
    : _ensureHtHistory(panel, dev.did, tempEnt?.entity_id || "", humEnt?.entity_id || "", range);
  const tPts = tempEnt?.entity_id ? (hist.series[tempEnt.entity_id] || []) : [];
  const hPts = humEnt?.entity_id ? (hist.series[humEnt.entity_id] || []) : [];
  const aqPts = isPollutant && activeAq.ent?.entity_id ? (hist.series[activeAq.ent.entity_id] || []) : [];

  const activePts = isPollutant ? aqPts : (metric === "hum" ? hPts : tPts);
  const activeUnit = isPollutant
    ? fmtUnit((entState(panel, activeAq.ent).attributes || {}).unit_of_measurement || activeAq.ent.unit || activeAq.unit || "", isZh)
    : (metric === "hum" ? humUnit : tempUnit);
  const isBoth = metric === "both" && hasBoth;
  const fmtHum = (v) => { const r = Number(v.toFixed(1)); return Number.isInteger(r) ? String(r) : r.toFixed(1); };
  const fmtActive = (v) => (isPollutant && activeAq.isInt ? String(Math.round(v)) : (metric === "hum" ? fmtHum(v) : v.toFixed(1)));
  const tSt = _buildHtSeriesStats(tPts);
  const hSt = _buildHtSeriesStats(hPts);
  const st = isPollutant ? _buildHtSeriesStats(aqPts) : (metric === "hum" ? hSt : tSt);

  const metricTabs = hasAq
    ? `<div class="ht-seg" role="group" aria-label="${esc(isZh ? "图表指标" : "Chart metric")}">
        ${aqTabsList.map(([id, lbl]) => `<button type="button" aria-pressed="${metric === id}" data-a="lazy" data-mod="device" data-fn="ht_metric" data-val="${esc(id)}">${esc(lbl)}</button>`).join("")}
      </div>`
    : (hasBoth
      ? `<div class="ht-seg" role="group" aria-label="${esc(isZh ? "图表指标" : "Chart metric")}">
          ${[["temp", isZh ? "温度" : "Temp"], ["hum", isZh ? "湿度" : "Humidity"], ["both", isZh ? "双轴" : "Both"]].map(([id, lbl]) => `<button type="button" aria-pressed="${metric === id}" data-a="lazy" data-mod="device" data-fn="ht_metric" data-val="${id}">${esc(lbl)}</button>`).join("")}
        </div>`
      : `<span style="font-size:13px;font-weight:600">${esc(tempEnt ? (isZh ? "温度趋势日志" : "Temperature Log") : (isZh ? "湿度趋势日志" : "Humidity Log"))}</span>`);

  const rangeTabs = `<div class="ht-seg" role="group" aria-label="${esc(isZh ? "时间范围" : "Time range")}">
    ${[["24h", isZh ? "24小时" : "24h"], ["7d", isZh ? "7天" : "7d"], ["30d", isZh ? "30天" : "30d"]].map(([id, lbl]) => `<button type="button" aria-pressed="${range === id}" data-a="lazy" data-mod="device" data-fn="ht_range" data-val="${id}">${esc(lbl)}</button>`).join("")}
  </div>`;

  const svRow = (color, valTxt, unitTxt, noteTxt) => `<div class="ht-sv"><span class="ht-dot" style="background:${color}"></span><b class="num">${valTxt}${esc(unitTxt)}</b><em>${esc(noteTxt)}</em></div>`;
  const statsHtml = isBoth && (tSt || hSt) ? `<div class="ht-stats">
    <div class="ht-stat"><small>${esc(isZh ? "最高" : "High")}</small><div class="ht-stat-pair">${tSt ? svRow("#f97316", tSt.max.toFixed(1), tempUnit, _fmtHtTick(tSt.maxTs, range)) : ""}${hSt ? svRow("#0ea5e9", fmtHum(hSt.max), humUnit, _fmtHtTick(hSt.maxTs, range)) : ""}</div></div>
    <div class="ht-stat"><small>${esc(isZh ? "平均" : "Avg")}</small><div class="ht-stat-pair">${tSt ? svRow("#f97316", tSt.avg.toFixed(1), tempUnit, isZh ? "温度" : "Temp") : ""}${hSt ? svRow("#0ea5e9", fmtHum(hSt.avg), humUnit, isZh ? "湿度" : "Hum") : ""}</div></div>
    <div class="ht-stat"><small>${esc(isZh ? "最低" : "Low")}</small><div class="ht-stat-pair">${tSt ? svRow("#f97316", tSt.min.toFixed(1), tempUnit, _fmtHtTick(tSt.minTs, range)) : ""}${hSt ? svRow("#0ea5e9", fmtHum(hSt.min), humUnit, _fmtHtTick(hSt.minTs, range)) : ""}</div></div>
  </div>` : (st ? `<div class="ht-stats">
    <div class="ht-stat"><small>${esc(isZh ? "最高" : "High")}</small><b class="num">${fmtActive(st.max)}${esc(activeUnit)}</b><small class="num">${esc(_fmtHtTick(st.maxTs, range))}</small></div>
    <div class="ht-stat"><small>${esc(isZh ? "平均" : "Avg")}</small><b class="num">${fmtActive(st.avg)}${esc(activeUnit)}</b><small>${esc(isPollutant ? activeAq.label : (metric === "hum" ? (isZh ? "相对湿度" : "Humidity") : (isZh ? "均值" : "Mean")))}</small></div>
    <div class="ht-stat"><small>${esc(isZh ? "最低" : "Low")}</small><b class="num">${fmtActive(st.min)}${esc(activeUnit)}</b><small class="num">${esc(_fmtHtTick(st.minTs, range))}</small></div>
  </div>` : "");

  let chartBody;
  if (hist.status === "loading" && (isPollutant ? !aqPts.length : (!tPts.length && !hPts.length))) {
    chartBody = `<div class="ht-shimmer" aria-label="${esc(isZh ? "加载历史记录…" : "Loading history…")}"></div>`;
  } else if ((isBoth && !tPts.length && !hPts.length) || (!isBoth && !activePts.length)) {
    chartBody = `<div class="ht-empty">${esc(isZh ? "暂无历史记录" : "No history recorded yet")}</div>`;
  } else {
    const W = 480, H = isBoth ? 176 : 168, padL = 48, padR = isBoth ? 44 : 14, padT = isBoth ? 24 : 14, padB = 24;
    const plotW = W - padL - padR, plotH = H - padT - padB;
    const isF = _isTempF(tempUnit);
    const tComfLo = isF ? 64.4 : 18, tComfHi = isF ? 78.8 : 26;
    const timePts = isBoth ? [...tPts, ...hPts] : activePts;
    let minTs = Infinity, maxTs = -Infinity;
    for (const p of timePts) {
      if (p.ts < minTs) minTs = p.ts;
      if (p.ts > maxTs) maxTs = p.ts;
    }
    if (!Number.isFinite(minTs)) { minTs = 0; maxTs = 1; }
    maxTs = Math.max(minTs + 1, maxTs);
    const singleTs = timePts.every((p) => p.ts === minTs);
    const xOf = (ts) => singleTs ? padL + plotW / 2 : padL + ((ts - minTs) / (maxTs - minTs)) * plotW;

    const boundsFor = (pts, comfortMin, comfortMax, clampPct = false) => {
      if (!pts.length) return { lo: comfortMin, hi: comfortMax };
      let lo = Infinity, hi = -Infinity;
      for (const p of pts) {
        lo = Math.min(lo, p.min != null ? p.min : p.val);
        hi = Math.max(hi, p.max != null ? p.max : p.val);
      }
      if (hi - lo < 2) { const mid = (lo + hi) / 2; lo = mid - 2; hi = mid + 2; }
      const pad = (hi - lo) * 0.14;
      let outLo = lo - pad, outHi = hi + pad;
      if (clampPct) {
        outLo = Math.max(0, outLo);
        outHi = Math.min(100, outHi);
        if (outHi - outLo < 2) {
          outLo = Math.max(0, outHi - 4);
          outHi = Math.min(100, outLo + 4);
        }
      } else if (isPollutant) {
        outLo = Math.max(0, outLo);
        if (outHi - outLo < 2) outHi = outLo + 4;
      }
      if (!Number.isFinite(outLo) || !Number.isFinite(outHi)) return { lo: comfortMin, hi: comfortMax };
      if (outHi <= outLo) outHi = outLo + 4;
      return { lo: outLo, hi: outHi };
    };
    const humOnlyBoth = isBoth && !tPts.length && hPts.length > 0;
    const b1 = boundsFor(activePts, metric === "hum" ? 40 : (isPollutant ? 0 : tComfLo), metric === "hum" ? 60 : (isPollutant ? 100 : tComfHi), metric === "hum");
    const b2 = boundsFor(hPts, 40, 60, true);
    const yOf = (v, b) => Math.max(padT, Math.min(padT + plotH, padT + plotH - ((v - b.lo) / Math.max(0.01, b.hi - b.lo)) * plotH));

    const isHumMain = metric === "hum";
    const mainColor = isPollutant ? activeAq.color : (isHumMain ? "#0ea5e9" : "#f97316");
    const secColor = "#0ea5e9";
    const gradId = `ht-grad-${metric}-${range}`;

    const cBand = isPollutant ? "" : (() => {
      const cLo = isHumMain ? 40 : tComfLo, cHi = isHumMain ? 60 : tComfHi;
      const top = Math.max(padT, Math.min(padT + plotH, yOf(cHi, b1)));
      const bot = Math.max(padT, Math.min(padT + plotH, yOf(cLo, b1)));
      return bot > top + 2 ? `<rect x="${padL}" y="${top.toFixed(1)}" width="${plotW}" height="${(bot - top).toFixed(1)}" fill="rgba(16,185,129,0.08)" rx="2"/>` : "";
    })();

    const axisHeaders = isBoth
      ? `${humOnlyBoth ? "" : `<text x="${padL}" y="11" text-anchor="start" font-size="10" font-weight="600" class="ht-ax-t">${esc(`${isZh ? "温度" : "Temp"}(${tempUnit})`)}</text>`}<text x="${W - padR}" y="11" text-anchor="end" font-size="10" font-weight="600" class="ht-ax-h">${esc(`${isZh ? "湿度" : "Hum"}(${humUnit})`)}</text>`
      : "";

    const gridLines = [0, 0.5, 1].map((f) => {
      const y = padT + f * plotH;
      const v = b1.hi - f * (b1.hi - b1.lo);
      const lTxt = `${(isHumMain || (isPollutant && activeAq.isInt)) ? Math.round(v) : v.toFixed(1)}${esc(activeUnit)}`;
      const lAttr = isBoth ? `class="ht-ax-t" fill-opacity="0.9"` : `fill="currentColor" fill-opacity="0.55"`;
      let rLbl = "";
      if (isBoth) {
        const v2 = b2.hi - f * (b2.hi - b2.lo);
        rLbl = `<text x="${W - padR + 5}" y="${(y + 3.5).toFixed(1)}" text-anchor="start" font-size="9.5" class="ht-ax-h" fill-opacity="0.9">${Math.round(v2)}${esc(humUnit)}</text>`;
      }
      const lEl = humOnlyBoth ? "" : `<text x="${padL - 5}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" ${lAttr}>${lTxt}</text>`;
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3 3"/>${lEl}${rLbl}`;
    }).join("");

    const c1 = activePts.map((p) => ({ x: xOf(p.ts), y: yOf(p.val, b1), p }));
    const path1 = _smoothSvgPath(c1);
    const area1 = c1.length >= 2 ? `${path1} L ${c1[c1.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${c1[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z` : "";

    let ribbon = "";
    if (range !== "24h" && c1.length >= 2 && activePts.some((p) => p.min != null && p.max != null)) {
      const topLine = c1.map((c) => `${c.x.toFixed(1)},${yOf(c.p.max ?? c.p.val, b1).toFixed(1)}`).join(" ");
      const botLine = [...c1].reverse().map((c) => `${c.x.toFixed(1)},${yOf(c.p.min ?? c.p.val, b1).toFixed(1)}`).join(" ");
      ribbon = `<polygon points="${topLine} ${botLine}" fill="${mainColor}" fill-opacity="0.12"/>`;
    }

    let secSvg = "";
    const c2 = isBoth ? hPts.map((p) => ({ x: xOf(p.ts), y: yOf(p.val, b2), p })) : [];
    const overlapSingle = isBoth && c1.length === 1 && c2.length === 1 && Math.abs(c1[0].y - c2[0].y) <= 4;
    if (c2.length >= 2) {
      secSvg = `<path d="${_smoothSvgPath(c2)}" fill="none" stroke="${secColor}" stroke-width="2" stroke-linecap="round" stroke-dasharray="5 3"/>`;
    } else if (c2.length === 1) {
      const secGuide = (!c1.length || Math.abs(c2[0].y - c1[0].y) > 4)
        ? `<line x1="${padL}" y1="${c2[0].y.toFixed(1)}" x2="${W - padR}" y2="${c2[0].y.toFixed(1)}" stroke="${secColor}" stroke-opacity="0.32" stroke-dasharray="4 4" stroke-width="1.5"/>`
        : "";
      const c2x = overlapSingle ? c2[0].x + 5 : c2[0].x;
      secSvg = `${secGuide}<circle cx="${c2x.toFixed(1)}" cy="${c2[0].y.toFixed(1)}" r="${overlapSingle ? "4.5" : "3.5"}" fill="${secColor}"${overlapSingle ? ' stroke="#fff" stroke-width="1.4"' : ""}/>`;
    }

    const tickFracs = singleTs ? [0.5] : [0, 0.5, 1];
    const xTicks = tickFracs.map((f) => {
      const ts = singleTs ? minTs : minTs + f * (maxTs - minTs);
      const anchor = f === 0 ? "start" : (f === 1 ? "end" : "middle");
      const tx = f === 0 ? padL : (f === 1 ? W - padR : padL + f * plotW);
      return `<text x="${tx.toFixed(1)}" y="${H - 5}" text-anchor="${anchor}" font-size="10" fill="currentColor" fill-opacity="0.55">${esc(_fmtHtTick(ts, range))}</text>`;
    }).join("");

    const scrubPts = humOnlyBoth
      ? c2.map((c) => {
        const tStr = _fmtHtTick(c.p.ts, range);
        const lbl = `${tStr} · ${fmtHum(c.p.val)}${humUnit}${c.p.min != null && c.p.max != null && range !== "24h" ? ` (${fmtHum(c.p.min)}–${fmtHum(c.p.max)})` : ""}`;
        return { x: Number(c.x.toFixed(1)), y1: null, y2: Number(c.y.toFixed(1)), label: lbl };
      })
      : c1.map((c) => {
        let near2 = null;
        if (c2.length) {
          let bestD = Infinity;
          for (const cand of c2) {
            const d = Math.abs(cand.p.ts - c.p.ts);
            if (d < bestD) { bestD = d; near2 = cand; }
          }
        }
        const tStr = _fmtHtTick(c.p.ts, range);
        const lbl = isBoth && near2
          ? `${tStr} · ${c.p.val.toFixed(1)}${tempUnit} / ${fmtHum(near2.p.val)}${humUnit}`
          : `${tStr} · ${fmtActive(c.p.val)}${activeUnit}${c.p.min != null && c.p.max != null && range !== "24h" ? ` (${fmtActive(c.p.min)}–${fmtActive(c.p.max)})` : ""}`;
        return { x: Number(c.x.toFixed(1)), y1: Number(c.y.toFixed(1)), y2: near2 ? Number(near2.y.toFixed(1)) : null, label: lbl };
      });

    const ttlId = `uh-ht-ttl-${String(dev.did || "").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
    const singleNote = singleTs ? `<p class="ht-note">${esc(isZh ? "当前仅 1 条记录，待下次数值变化后自动连成曲线" : "Only 1 data point so far; a line will appear after the next reading.")}</p>` : "";
    const c1x = overlapSingle ? c1[0].x - 5 : (c1.length === 1 ? c1[0].x : 0);
    chartBody = `<div class="ht-svg-wrap" data-pts="${esc(JSON.stringify(scrubPts))}">
      <div class="ht-tooltip" hidden></div>
      <svg class="ht-svg" role="img" viewBox="0 0 ${W} ${H}" aria-labelledby="${ttlId}">
        <title id="${ttlId}">${esc(`${dev.name || dev.did} ${isZh ? "历史趋势" : "History"}`)}</title>
        <defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${mainColor}" stop-opacity="0.24"/><stop offset="100%" stop-color="${mainColor}" stop-opacity="0.01"/></linearGradient></defs>
        ${!isBoth ? cBand : ""}
        ${axisHeaders}${gridLines}${ribbon}
        ${area1 ? `<path d="${area1}" fill="url(#${gradId})"/>` : ""}
        ${c1.length >= 2 ? `<path d="${path1}" fill="none" stroke="${mainColor}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
        ${c1.length === 1 ? `<line x1="${padL}" y1="${c1[0].y.toFixed(1)}" x2="${W - padR}" y2="${c1[0].y.toFixed(1)}" stroke="${mainColor}" stroke-opacity="0.32" stroke-dasharray="4 4" stroke-width="1.5"/><circle cx="${c1x.toFixed(1)}" cy="${c1[0].y.toFixed(1)}" r="${overlapSingle ? "4.5" : "4"}" fill="${mainColor}"${overlapSingle ? ' stroke="#fff" stroke-width="1.4"' : ""}/>` : ""}
        ${secSvg}
        <line data-ht-cross x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="currentColor" stroke-opacity="0.28" stroke-dasharray="2 2" hidden/>
        <circle data-ht-dot1 cx="0" cy="0" r="4" fill="${mainColor}" stroke="#fff" stroke-width="1.5" hidden/>
        <circle data-ht-dot2 cx="0" cy="0" r="3.5" fill="${secColor}" stroke="#fff" stroke-width="1.5" hidden/>
        ${xTicks}
      </svg>
    </div>${singleNote}`;
  }

  const primaryMoreEid = (activeAq?.ent?.entity_id) || (metric === "hum" && humEnt?.entity_id) || tempEnt?.entity_id || humEnt?.entity_id || "";
  return `<section class="ht-chart-card">
    <div class="ht-chart-hd">${metricTabs}<div style="display:flex;align-items:center;gap:6px">${rangeTabs}${primaryMoreEid ? `<button type="button" class="icb" data-a="lazy" data-mod="device" data-fn="more_info" data-eid="${esc(primaryMoreEid)}" title="${esc(s.ha_more)}" aria-label="${esc(s.ha_more)}">${icon("information-outline", 14)}</button>` : ""}</div></div>
    ${statsHtml}
    ${chartBody}
  </section>`;
}

export function renderTempHumiditySection(dev, sensEnts, panel, draft, s, esc, icon, isZh) {
  const { tempEnt, humEnt, batEnt } = _extractHtEntities(sensEnts);
  const usedEnts = new Set([tempEnt, humEnt].filter(Boolean));
  const readNum = (e) => {
    if (!e) return { valid: false, num: null, unit: "", ts: null };
    const ss = entState(panel, e), sa = ss.attributes || {};
    const raw = hasValState(ss.state) ? ss.state : (e.cur_val != null ? String(e.cur_val) : "");
    const num = hasValState(raw) && !isNaN(Number(raw)) ? Number(raw) : null;
    const unit = fmtUnit(sa.unit_of_measurement || e.unit || (e === tempEnt ? "°C" : "%"), isZh);
    const tsRaw = ss.last_updated || ss.last_changed || "";
    const ts = tsRaw ? Date.parse(tsRaw) : null;
    return { valid: num != null, num, unit, ts: Number.isFinite(ts) ? ts : null };
  };
  const tInfo = readNum(tempEnt), hInfo = readNum(humEnt), bInfo = readNum(batEnt);
  const range = ["24h", "7d", "30d"].includes(draft.ht_range) ? draft.ht_range : "24h";
  const metric = ["temp", "hum", "both"].includes(draft.ht_metric) ? draft.ht_metric : (tempEnt && humEnt ? "both" : (tempEnt ? "temp" : "hum"));
  const hist = _ensureHtHistory(panel, dev.did, tempEnt?.entity_id || "", humEnt?.entity_id || "", range);
  const tDelta = tempEnt?.entity_id ? _computeTrendDelta(hist.series[tempEnt.entity_id], range, 0.2) : null;
  const hDelta = humEnt?.entity_id ? _computeTrendDelta(hist.series[humEnt.entity_id], range, 1.0) : null;

  const comfort = _evalComfortComposite(tInfo.num, hInfo.num, isZh, tInfo.unit);
  const latestTs = Math.max(tInfo.ts || 0, hInfo.ts || 0);
  const relTs = latestTs > 0 ? _fmtHtRelTime(latestTs, isZh) : "";
  const batCls = !bInfo.valid ? "muted" : (bInfo.num <= 15 ? "err" : (bInfo.num <= 30 ? "warn" : ""));
  const batHtml = batEnt
    ? `<button type="button" class="pill ${batCls} num" data-a="lazy" data-mod="device" data-fn="more_info" data-eid="${esc(batEnt.entity_id)}" title="${esc(s.ha_more)}">${icon("battery-60", 13)}${bInfo.valid ? `${Math.round(bInfo.num)}%` : "–"}</button>`
    : "";

  const colHtml = (e, info, kind, delta) => {
    if (!e) return "";
    const isT = kind === "temp";
    const ev = info.valid ? _aqEvalMetric(kind, info.num, info.unit, null, isZh) : null;
    const valStr = info.valid ? fmtStep(info.num, isT ? 0.1 : 1) : "–";
    const colC = isT ? "#f97316" : "#0ea5e9";
    const sel = !tempEnt || !humEnt ? false : metric === kind;
    return `<button type="button" class="ht-hero-col" style="--ht-col-c:${colC}" aria-pressed="${sel}" data-a="lazy" data-mod="device" data-fn="ht_metric" data-val="${kind}">
      <div class="ht-kpi-hd">${icon(isT ? "thermometer" : "water-percent", 15)}<span>${esc(isT ? (isZh ? "温度" : "Temperature") : (isZh ? "湿度" : "Humidity"))}</span><span class="sp"></span>${ev ? `<span class="pill ${ev.tier === 0 ? "ok" : (ev.tier >= 2 ? "warn" : "pri")}">${esc(ev.lbl)}</span>` : ""}</div>
      <div class="ht-kpi-val num"><span>${esc(valStr)}</span><small>${esc(info.unit)}</small></div>
      <div class="ht-kpi-foot">${_htTrendBadge(delta, info.unit, isZh, esc)}${!delta ? `<span class="muted" style="font-size:11.5px">${esc(cleanEntName(e, isZh, dev.name))}</span>` : ""}</div>
    </button>`;
  };

  const single = !(tempEnt && humEnt);
  const heroHtml = `<section class="ht-stage" style="--ht-c:${comfort.color}">
    <div class="ht-top">
      <div class="ht-comfort">${icon(tempEnt ? "thermometer" : "water-percent", 14)}<span>${esc(comfort.label)}</span><span style="font-weight:400;opacity:.85">· ${esc(comfort.adv)}</span></div>
      <div class="ht-meta-r">${batHtml}${relTs ? `<span>${esc(relTs)}</span>` : ""}</div>
    </div>
    <div class="ht-hero-pair ${single ? "single" : ""}">
      ${colHtml(tempEnt, tInfo, "temp", tDelta)}
      ${colHtml(humEnt, hInfo, "hum", hDelta)}
    </div>
  </section>`;

  const chartHtml = _renderHtChartCard(dev, tempEnt, humEnt, panel, draft, s, esc, icon, isZh);
  return { html: `${heroHtml}${chartHtml}`, usedEnts };
}
