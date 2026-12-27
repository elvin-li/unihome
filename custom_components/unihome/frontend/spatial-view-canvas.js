// UniHome Spatial Studio Canvas & Styles (<= 800 lines, Firefox/WebView safe CSS)
export const STUDIO_CSS = `
:host{display:block;width:100%;box-sizing:border-box;color:var(--uh-fg,var(--primary-text-color,#0f172a));font-family:var(--paper-font-body1_-_font-family,system-ui,sans-serif)}
*,*::before,*::after{box-sizing:border-box}
.sp-wrap{display:grid;grid-template-columns:minmax(0,1fr) 360px;gap:16px;align-items:start;width:100%}
@media(max-width:1060px){.sp-wrap{grid-template-columns:1fr}}
.sp-side{display:grid;gap:14px;min-width:0}
.sp-card{background:var(--uh-card,var(--card-background-color,#ffffff));color:var(--uh-fg,var(--primary-text-color,#0f172a));border:1px solid var(--uh-bd,var(--divider-color,rgba(148,163,184,.26)));border-radius:16px;padding:16px;display:grid;gap:12px;box-shadow:var(--ha-card-box-shadow,0 1px 3px rgba(15,23,42,.05));min-width:0}
.sp-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.sp-tools{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.sp-chip{padding:6px 12px;border-radius:999px;border:1px solid var(--uh-bd,var(--divider-color,rgba(148,163,184,.34)));background:var(--uh-card,var(--card-background-color,#ffffff));color:var(--uh-fg,var(--primary-text-color,#0f172a));font-size:12px;font-weight:600;cursor:pointer;line-height:1.25;transition:background .15s,border-color .15s,color .15s}
.sp-chip:hover{border-color:var(--uh-pri,var(--primary-color,#0284c7))}
.sp-chip.on{background:var(--uh-pri,var(--primary-color,#0284c7));border-color:var(--uh-pri,var(--primary-color,#0284c7));color:#ffffff}
.sp-chip.pri{background:rgba(2,132,199,.1);border-color:rgba(2,132,199,.38);color:var(--uh-pri,var(--primary-color,#0284c7))}
.sp-stage{position:relative;width:100%;background:#0b1120;border-radius:14px;border:1px solid rgba(148,163,184,.28);overflow:hidden;touch-action:none;user-select:none}
.sp-stage img{position:absolute;inset:0;width:100%;height:100%;object-fit:fill;pointer-events:none;display:block}
.sp-stage canvas{position:absolute;inset:0;width:100%;height:100%;display:block;cursor:crosshair}
.sp-row{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.sp-fld{display:grid;gap:4px;font-size:12px;color:var(--uh-mut,var(--secondary-text-color,#475569))}
.sp-fld input,.sp-fld select,.sp-fld textarea{padding:7px 10px;border-radius:10px;border:1px solid var(--uh-bd,var(--divider-color,rgba(148,163,184,.36)));background:var(--uh-bg,var(--secondary-background-color,#f8fafc));color:var(--uh-fg,var(--primary-text-color,#0f172a));font-size:12px;width:100%}
.sp-list{display:grid;gap:6px;max-height:200px;overflow:auto}
.sp-item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 10px;border-radius:10px;background:var(--uh-bg,var(--secondary-background-color,rgba(148,163,184,.1)));font-size:12px}
.sp-muted{font-size:11px;color:var(--uh-mut,var(--secondary-text-color,#64748b))}
.sp-badge{padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:rgba(2,132,199,.14);color:var(--uh-pri,var(--primary-color,#0284c7))}
.sp-badge.ok{background:rgba(16,185,129,.16);color:#059669}
.sp-badge.warn{background:rgba(245,158,11,.18);color:#d97706}
.sp-vac{padding:10px;border-radius:12px;background:var(--uh-bg,var(--secondary-background-color,#f8fafc));border:1px dashed var(--uh-bd,var(--divider-color,rgba(148,163,184,.4)));display:grid;gap:8px}
.sp-scrub{display:flex;align-items:center;gap:10px;padding-top:4px;flex-wrap:wrap}
.sp-scrub input[type="range"]{flex:1;min-width:120px}
`;

export const ZONE_TYPES = [
  ["room_zones", "房间轮廓 (HA 区域)", "Rooms (HA Areas)", "#38bdf8"],
  ["include_zones", "有效检测区 (实体)", "Detect Zone", "#10b981"],
  ["stationary_zones", "家具静坐锁存区", "Furniture Hold", "#f59e0b"],
  ["entrance_zones", "出入口极速触发", "Entrance 0ms", "#a855f7"],
  ["exclude_zones", "软件干扰屏蔽区", "Exclude Mask", "#ef4444"],
  ["hw_detect_zones", "硬件 23 边形下发区", "ESPHome 23-Gon HW", "#14b8a6"],
];

export function _esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function safeFloorplanUrl(u) {
  const s = String(u || "").trim();
  if (!s || /[\x00-\x1f\x7f<>]/.test(s)) return "";
  if (s.startsWith("/") && !/^\/[\/\\]/.test(s)) return s;
  if (/^https?:\/\//i.test(s) || /^data:image\/[a-z0-9.+-]+;base64,/i.test(s) || /^data:image\/svg\+xml[,;]/i.test(s)) return s;
  return "";
}

function finNum(v, fb = null) {
  if (v === null || v === undefined || v === "") return fb;
  const n = Number(v);
  return Number.isFinite(n) ? n : fb;
}

function drawPillLabel(ctx, text, cx, cy, borderCol) {
  if (!text) return;
  ctx.save();
  ctx.font = "600 12px system-ui, -apple-system, sans-serif";
  const tw = ctx.measureText(text).width;
  const pw = tw + 16;
  const ph = 22;
  const rx = cx - pw / 2;
  const ry = cy - ph / 2;
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") {
    ctx.roundRect(rx, ry, pw, ph, 11);
  } else {
    ctx.rect(rx, ry, pw, ph);
  }
  ctx.fillStyle = "rgba(15, 23, 42, 0.80)";
  ctx.fill();
  ctx.strokeStyle = borderCol || "rgba(148, 163, 184, 0.45)";
  ctx.lineWidth = 1.2;
  ctx.stroke();
  ctx.fillStyle = "#f8fafc";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, cx, cy);
  ctx.restore();
}

export function drawStudioCanvas(st) {
  if (!st._built) return;
  const stageEl = st._stageEl?.isConnected ? st._stageEl : (st._stageEl = st.shadowRoot.getElementById("st-stage"));
  const cv = st._cvEl?.isConnected ? st._cvEl : (st._cvEl = st.shadowRoot.getElementById("st-cv"));
  if (!stageEl || !cv) return;
  const rect = stageEl.getBoundingClientRect();
  if (!rect || rect.width <= 0 || rect.height <= 0) return;
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  const dpr = typeof window !== "undefined" ? Math.min(window.devicePixelRatio || 1, 2) : 1;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }
  const ctx = cv.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const m = st._curMap();
  const zones = m.zones || {};
  const radars = st._data?.stream?.radars || {};

  for (const [zt, , , defCol] of ZONE_TYPES) {
    const list = zt.startsWith("hw_") ? radars[st._selectedRadar]?.[zt] || [] : zones[zt] || [];
    for (const z of list) {
      if (!z || !Array.isArray(z.points)) continue;
      const pts = [];
      for (const p of z.points) {
        if (!Array.isArray(p)) continue;
        const px = finNum(p[0]);
        const py = finNum(p[1]);
        if (px !== null && py !== null) pts.push([px, py]);
      }
      if (pts.length < 3) continue;
      const col = z.color || defCol;
      ctx.save();
      ctx.beginPath();
      pts.forEach((p, idx) => {
        const px = (p[0] / 100) * w;
        const py = (p[1] / 100) * h;
        if (idx === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = col;
      ctx.globalAlpha = 0.14;
      ctx.fill();
      ctx.globalAlpha = 1;
      ctx.strokeStyle = col;
      ctx.lineWidth = 2;
      ctx.stroke();
      ctx.restore();
      const cx = (pts.reduce((a, p) => a + p[0], 0) / pts.length / 100) * w;
      const cy = (pts.reduce((a, p) => a + p[1], 0) / pts.length / 100) * h;
      drawPillLabel(ctx, String(z.name || z.id || ""), cx, cy, col);
    }
  }

  for (const p of zones.device_pins || []) {
    if (!p) continue;
    const rawX = finNum(p.x);
    const rawY = finNum(p.y);
    if (rawX === null || rawY === null) continue;
    const px = (rawX / 100) * w;
    const py = (rawY / 100) * h;
    ctx.save();
    ctx.beginPath();
    ctx.arc(px, py, 6, 0, Math.PI * 2);
    ctx.fillStyle = "#fbbf24";
    ctx.fill();
    ctx.restore();
    drawPillLabel(ctx, String(p.name || p.label || ""), px, Math.max(14, py - 16), "#fbbf24");
  }

  for (const [rn, r] of Object.entries(radars)) {
    if (!r || (r.map_group || "default") !== st._mapId) continue;
    const oxPct = finNum(r.layout?.origin_x, 50);
    const oyPct = finNum(r.layout?.origin_y, 50);
    const ox = (oxPct / 100) * w;
    const oy = (oyPct / 100) * h;
    const rot = ((finNum(r.layout?.rotation, 0) - 90) * Math.PI) / 180;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(ox, oy);
    ctx.arc(ox, oy, Math.min(w, h) * 0.2, rot - Math.PI / 3, rot + Math.PI / 3);
    ctx.closePath();
    ctx.fillStyle = rn === st._selectedRadar ? "rgba(14,165,233,0.18)" : "rgba(148,163,184,0.10)";
    ctx.fill();
    ctx.beginPath();
    ctx.arc(ox, oy, 7, 0, Math.PI * 2);
    ctx.fillStyle = r.online === false ? "#ef4444" : rn === st._selectedRadar ? "#38bdf8" : "#94a3b8";
    ctx.fill();
    ctx.restore();
    drawPillLabel(ctx, rn, ox, Math.min(h - 14, oy + 18), "#38bdf8");
  }

  const activeTracks =
    st._replayIdx >= 0 && st._historyFrames[st._replayIdx]
      ? st._historyFrames[st._replayIdx].tracks || []
      : m.tracks || m.targets || [];
  for (const t of activeTracks) {
    if (!t) continue;
    const tx = finNum(t.x ?? t.map_x);
    const ty = finNum(t.y ?? t.map_y);
    if (tx === null || ty === null) continue;
    const px = (tx / 100) * w;
    const py = (ty / 100) * h;
    const fstate = t.fall || t.fall_state || t.posture || "normal";
    const isFall = fstate === "fallen" || fstate === "suspected";
    ctx.save();
    ctx.beginPath();
    ctx.arc(px, py, 9, 0, Math.PI * 2);
    ctx.fillStyle = isFall ? "#ef4444" : t.hold || t.stationary_hold ? "#f59e0b" : "#34d399";
    ctx.fill();
    ctx.fillStyle = isFall ? "#ffffff" : "#064e3b";
    ctx.font = "700 10px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(String(t.id ?? t.track_id ?? "1").replace(/^target_/, ""), px, py);
    ctx.restore();
  }

  if (st._draftPts.length) {
    ctx.save();
    ctx.beginPath();
    st._draftPts.forEach((p, idx) => {
      const px = (p[0] / 100) * w;
      const py = (p[1] / 100) * h;
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    if (st._cursor) ctx.lineTo((st._cursor[0] / 100) * w, (st._cursor[1] / 100) * h);
    ctx.strokeStyle = "#38bdf8";
    ctx.setLineDash([6, 4]);
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.restore();
  }

  if (st._rulerPts.length === 1 && st._cursor) {
    ctx.save();
    ctx.beginPath();
    ctx.moveTo((st._rulerPts[0][0] / 100) * w, (st._rulerPts[0][1] / 100) * h);
    ctx.lineTo((st._cursor[0] / 100) * w, (st._cursor[1] / 100) * h);
    ctx.strokeStyle = "#facc15";
    ctx.lineWidth = 2.5;
    ctx.stroke();
    ctx.restore();
  }

  for (const [, , mx, my] of st._calibPairs) {
    ctx.save();
    ctx.beginPath();
    ctx.arc((mx / 100) * w, (my / 100) * h, 6, 0, Math.PI * 2);
    ctx.strokeStyle = "#a855f7";
    ctx.lineWidth = 2.5;
    ctx.stroke();
    ctx.restore();
  }
}

export function buildStudioHtml() {
  return `
      <style>${STUDIO_CSS}</style>
      <div class="sp-wrap">
        <div class="sp-card">
          <div class="sp-bar">
            <div class="sp-tools" id="st-floors"></div>
            <div class="sp-tools">
              <button class="sp-chip" data-tool="pan" type="button">浏览</button>
              <button class="sp-chip" data-tool="ruler" type="button">标尺定标</button>
              <button class="sp-chip" data-tool="poly" type="button">绘制分区</button>
              <button class="sp-chip" data-tool="pin" type="button">放置设备</button>
              <button class="sp-chip" data-tool="radar_drag" type="button">摆放雷达</button>
              <button class="sp-chip" data-tool="calibrate" type="button">我在这里校准</button>
              <button class="sp-chip" id="st-touch" type="button" title="触屏防手指遮挡偏移手柄">触屏偏移</button>
            </div>
          </div>
          <div class="sp-stage" id="st-stage" style="aspect-ratio: 4 / 3;">
            <img id="st-img" alt="" hidden />
            <canvas id="st-cv"></canvas>
          </div>
          <div class="sp-scrub">
            <span class="sp-badge" id="st-live-badge">LIVE 10Hz</span>
            <input type="range" id="st-scrub" min="-1" max="0" value="-1" />
            <button class="sp-chip" id="st-hist-load" type="button">加载 48h 轨迹</button>
            <button class="sp-chip" id="st-poly-done" type="button" hidden>完成多边形</button>
            <button class="sp-chip" id="st-poly-cancel" type="button" hidden>取消</button>
          </div>
        </div>

        <div class="sp-side">
          <div class="sp-card">
            <div class="sp-bar">
              <b>户型底图与比例尺</b>
              <span class="sp-badge ok" id="st-kernel-badge">Rust spatial-core</span>
            </div>
            <div class="sp-row">
              <label class="sp-fld"><span>楼层名称</span><input id="st-fname" placeholder="1F 客厅层"/></label>
              <label class="sp-fld"><span>物理宽 × 高 (m)</span><input id="st-dim" placeholder="12.0 x 9.0"/></label>
            </div>
            <label class="sp-fld"><span>底图 URL (留空则保留当前上传/蓝图底图)</span><input id="st-url" placeholder="/local/floorplan.png"/></label>
            <div class="sp-tools">
              <label class="sp-chip pri" style="cursor:pointer">上传户型图<input type="file" id="st-file" accept=".png,.jpg,.jpeg,.webp,.svg" hidden/></label>
              <button class="sp-chip" id="st-auto-svg" type="button">自动房间蓝图</button>
              <button class="sp-chip" id="st-map-save" type="button">保存户型</button>
              <button class="sp-chip" id="st-map-new" type="button">+ 新楼层</button>
              <button class="sp-chip" id="st-map-del" type="button" hidden>删除楼层</button>
            </div>
            <div class="sp-vac">
              <div class="sp-bar"><b>🤖 从扫地机器人建图 (SLAM)</b><span class="sp-muted">自动提取地图 + 比例尺 + 房间</span></div>
              <div class="sp-fld"><select id="st-vac-sel"></select></div>
              <div class="sp-row">
                <label class="sp-fld"><span>可选指定地图相机实体</span><input id="st-vac-cam" placeholder="camera.roborock_map"/></label>
                <div style="display:flex;align-items:end"><button class="sp-chip on" id="st-vac-build" type="button" style="width:100%">一键从扫地机生成户型</button></div>
              </div>
            </div>
          </div>

          <div class="sp-card">
            <div class="sp-bar"><b>雷达节点与五点校准</b><span class="sp-muted" id="st-rmse"></span></div>
            <label class="sp-fld"><span>发现的雷达候选 (一键纳管)</span><select id="st-cand"></select></label>
            <div class="sp-tools">
              <button class="sp-chip" id="st-adopt" type="button">纳管所选雷达</button>
              <button class="sp-chip" id="st-hwsync" type="button">下发 23 边形硬件区</button>
            </div>
            <div class="sp-list" id="st-radars"></div>
            <div class="sp-row">
              <label class="sp-fld"><span>安装高度 (m)</span><input id="st-mh" type="number" step="0.1" value="2.2"/></label>
              <label class="sp-fld"><span>俯仰角 / 旋转角 (°)</span><input id="st-rot" placeholder="0 / 180"/></label>
            </div>
            <div class="sp-tools">
              <button class="sp-chip" id="st-pose-save" type="button">更新位姿</button>
              <button class="sp-chip" id="st-calib-solve" type="button">求解最小二乘位姿</button>
            </div>
          </div>

          <div class="sp-card">
            <div class="sp-bar"><b>房间、防区与设备图钉</b></div>
            <div class="sp-row">
              <label class="sp-fld"><span>分区类型</span>
                <select id="st-ztype">${ZONE_TYPES.map(([k, zh]) => `<option value="${k}">${zh}</option>`).join("")}</select>
              </label>
              <label class="sp-fld"><span>名称 / 家具驻留预设</span><input id="st-zname" placeholder="主卧 / 沙发"/></label>
            </div>
            <div class="sp-row">
              <label class="sp-fld"><span>绑定 HA 区域 / 设备</span><select id="st-bind-target"></select></label>
              <label class="sp-fld"><span>静坐锁存延时 (秒)</span>
                <select id="st-hold-s">
                  <option value="300">书桌 300s (5m)</option>
                  <option value="600" selected>沙发 600s (10m)</option>
                  <option value="3600">床铺 3600s (1h)</option>
                </select>
              </label>
            </div>
            <div class="sp-list" id="st-zones"></div>
            <div class="sp-tools">
              <button class="sp-chip" id="st-copy-yaml" type="button">复制 Lovelace 卡片 YAML</button>
              <button class="sp-chip" id="st-rmm-imp" type="button">导入 RMM JSON</button>
              <button class="sp-chip" id="st-rmm-exp" type="button">导出快照</button>
            </div>
          </div>
        </div>
      </div>
    `;
}

export function syncStudioToolBar(st) {
  if (!st._built) return;
  const sr = st.shadowRoot;
  sr.querySelectorAll("[data-tool]").forEach((b) => b.classList.toggle("on", b.dataset.tool === st._tool));
  const doneBtn = sr.getElementById("st-poly-done");
  if (doneBtn) doneBtn.hidden = st._draftPts.length < 3;
  const cancelBtn = sr.getElementById("st-poly-cancel");
  if (cancelBtn) cancelBtn.hidden = st._draftPts.length === 0;
}

export function syncStudioSidebar(st) {
    if (!st._built || !st._data) return;
    const sr = st.shadowRoot;
    const cache = (st._uiCache ||= {});
    const setHtml = (el, key, html) => {
      if (!el || cache[key] === html) return;
      cache[key] = html;
      el.innerHTML = html;
    };
    const active = sr.activeElement || (typeof document !== "undefined" ? document.activeElement : null);
    const maps = st._data.stream?.maps || {};
    const m = st._curMap();
    const meta = m.meta || {};

    syncStudioToolBar(st);
    const delBtn = sr.getElementById("st-map-del");
    if (delBtn) delBtn.hidden = st._mapId === "default" && Object.keys(maps).length <= 1;

    setHtml(
      sr.getElementById("st-floors"),
      "floors",
      Object.entries(maps)
        .map(
          ([mid, md]) =>
            `<button type="button" class="sp-chip ${mid === st._mapId ? "on" : ""}" data-mid="${_esc(mid)}">${_esc(md?.meta?.title || md?.meta?.floor_name || mid)}</button>`
        )
        .join("")
    );
    const kb = sr.getElementById("st-kernel-badge");
    if (kb) kb.textContent = st._data.native_rust ? "Rust spatial-core" : "Python Fallback";

    const fnIn = sr.getElementById("st-fname");
    if (fnIn && active !== fnIn) fnIn.value = meta.title || meta.floor_name || st._mapId;
    const _fin = (v, fb) => { const n = Number(v); return Number.isFinite(n) ? n : fb; };
    const dimIn = sr.getElementById("st-dim");
    if (dimIn && active !== dimIn) {
      dimIn.value = `${_fin(meta.physical_width_m || meta.width_m, 12).toFixed(1)} x ${_fin(meta.physical_height_m || meta.height_m, 9).toFixed(1)}`;
    }
    const bgStr = safeFloorplanUrl(meta.bg_image || meta.image_url || "");
    if (st._imgArSrc !== bgStr) {
      st._imgAr = "";
      st._imgArSrc = bgStr;
    }
    const urlIn = sr.getElementById("st-url");
    if (urlIn && active !== urlIn) urlIn.value = /^data:/i.test(bgStr) ? "" : bgStr;

    const stageEl = sr.getElementById("st-stage");
    const imgEl = sr.getElementById("st-img");
    const ar = Number(meta.aspect_ratio || (meta.width_m && meta.height_m ? meta.width_m / meta.height_m : 1.3333));
    const nextAr = st._imgAr && st._imgArSrc === bgStr ? st._imgAr : Number.isFinite(ar) && ar > 0.2 ? `${ar.toFixed(4)} / 1` : "";
    if (stageEl && nextAr && stageEl.style.aspectRatio !== nextAr) stageEl.style.aspectRatio = nextAr;
    if (imgEl) {
      if (bgStr) {
        if (imgEl.getAttribute("src") !== bgStr) imgEl.setAttribute("src", bgStr);
        imgEl.hidden = false;
      } else {
        imgEl.removeAttribute?.("src");
        imgEl.hidden = true;
      }
    }

    const setSelectKeepVal = (sel, key, html) => {
      if (!sel || active === sel || cache[key] === html) return;
      cache[key] = html;
      const prev = sel.value;
      sel.innerHTML = html;
      if (prev && Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    };

    const vacs = st._data.discovery?.vacuum_candidates || [];
    setSelectKeepVal(
      sr.getElementById("st-vac-sel"),
      "vac_sel",
      vacs.length
        ? vacs.map((v) => `<option value="${_esc(v.id)}">${_esc(v.name)} (${v.map_entity_id ? _esc(v.map_entity_id) : "无地图相机"}${v.has_calibration ? " · SLAM激光标定" : ""}${v.room_count ? ` · ${_esc(v.room_count)}房间` : ""})</option>`).join("")
        : `<option value="">未自动发现扫地机 (可在下方直接填 camera.* 地图实体)</option>`
    );

    const cands = st._data.discovery?.radar_candidates || [];
    setSelectKeepVal(
      sr.getElementById("st-cand"),
      "cand",
      cands.length
        ? cands.map((c) => `<option value="${_esc(c.id)}">${_esc(c.radar_name)} (${_esc(c.kind)} · ${_esc(c.model)})</option>`).join("")
        : `<option value="">未发现待纳管雷达 (支持手动添加或 UDP :18888)</option>`
    );

    const radars = st._data.stream?.radars || {};
    const curRadarLay = radars[st._selectedRadar]?.layout;
    const mhIn = sr.getElementById("st-mh");
    if (mhIn && active !== mhIn && curRadarLay) mhIn.value = String(_fin(curRadarLay.mount_height_m, 2.2));
    const rotIn = sr.getElementById("st-rot");
    if (rotIn && active !== rotIn && curRadarLay) {
      rotIn.value = `${_fin(curRadarLay.pitch_deg, 0).toFixed(0)} / ${_fin(curRadarLay.rotation, 0).toFixed(0)}`;
    }

    setHtml(
      sr.getElementById("st-radars"),
      "radars",
      Object.entries(radars)
        .filter(([, r]) => (r.map_group || "default") === st._mapId)
        .map(
          ([rn, r]) => `
          <div class="sp-item">
            <div>
              <b>${_esc(rn)}</b>
              <div class="sp-muted">(${_fin(r.layout?.origin_x, 50).toFixed(1)}%, ${_fin(r.layout?.origin_y, 50).toFixed(1)}%) · ${_fin(r.layout?.rotation, 0).toFixed(0)}°</div>
            </div>
            <div class="sp-tools">
              <button class="sp-chip ${rn === st._selectedRadar ? "on" : ""}" data-ract="sel" data-rn="${_esc(rn)}" type="button">选中</button>
              <button class="sp-chip" data-ract="del" data-rn="${_esc(rn)}" type="button">移除</button>
            </div>
          </div>`
        )
        .join("")
    );

    const rmseEl = sr.getElementById("st-rmse");
    if (rmseEl) {
      if (st._calibPairs.length) {
        rmseEl.textContent = `已采点 ${st._calibPairs.length} 个`;
      } else if (st._calibResult) {
        const _rm = Number(st._calibResult.rmse_m);
        rmseEl.textContent = `RMSE ${Number.isFinite(_rm) ? (_rm * 100).toFixed(1) : "–"} cm${st._calibResult.high_residual_warning ? " ⚠" : " ✓"}`;
      } else {
        rmseEl.textContent = "";
      }
    }

    const bindSel = sr.getElementById("st-bind-target");
    if (st._tool === "pin") {
      const devs = st._data.discovery?.unihome_devices || [];
      setSelectKeepVal(bindSel, "bind_target", devs.map((d) => `<option value="${_esc(d.did)}">${_esc(d.name)} (${_esc(d.room || d.model)})</option>`).join(""));
    } else {
      const areas = st._data.discovery?.areas || [];
      setSelectKeepVal(
        bindSel,
        "bind_target",
        `<option value="">-- 可选绑定 HA 区域 --</option>` + areas.map((a) => `<option value="${_esc(a.area_id)}">${_esc(a.name)} (门磁:${(a.door_entities || []).length})</option>`).join("")
      );
    }

    const zList = sr.getElementById("st-zones");
    if (zList) {
      const rows = [];
      for (const [zt, zh] of ZONE_TYPES) {
        const arr = zt.startsWith("hw_") ? radars[st._selectedRadar]?.[zt] || [] : m.zones?.[zt] || [];
        for (const z of arr) {
          const zid = z.id || z.name;
          rows.push(`<div class="sp-item"><span><span class="sp-badge">${_esc(zh.split(" ")[0])}</span> ${_esc(z.name || zid)}</span><button class="sp-chip" data-zdel="${_esc(zid)}" data-zt="${_esc(zt)}" type="button">删除</button></div>`);
        }
      }
      for (const p of m.zones?.device_pins || []) {
        rows.push(`<div class="sp-item"><span><span class="sp-badge">图钉</span> ${_esc(p.name || p.label || "")}</span><button class="sp-chip" data-zdel="${_esc(p.id)}" data-zt="device_pins" type="button">删除</button></div>`);
      }
      setHtml(zList, "zones", rows.join("") || `<div class="sp-muted">点击顶部「绘制分区」或「放置设备」在户型图上点选顶点</div>`);
    }

}
