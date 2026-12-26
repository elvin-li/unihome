// UniHome Zero-Idle Dual-Engine Spatial Floorplan & Radar Lovelace Card (<= 800 lines, Firefox/WebView safe CSS)
const CARD_CSS = `
:host{display:block;contain:content;font-family:var(--paper-font-body1_-_font-family,system-ui,sans-serif)}
.sc-card{background:var(--ha-card-background,var(--card-background-color,#111827));color:var(--primary-text-color,#f8fafc);border-radius:var(--ha-card-border-radius,16px);border:1px solid var(--divider-color,rgba(148,163,184,.18));overflow:hidden;position:relative}
.sc-card.light{background:var(--ha-card-background,var(--card-background-color,#ffffff));color:var(--primary-text-color,#0f172a)}
.sc-hd{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 14px;border-bottom:1px solid var(--divider-color,rgba(148,163,184,.14));font-size:13px}
.sc-title{font-weight:600;display:flex;align-items:center;gap:8px}
.sc-badges{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.sc-pill{padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:rgba(14,165,233,.15);color:#38bdf8}
.sc-pill.occ{background:rgba(16,185,129,.18);color:#34d399}
.sc-pill.fall{background:rgba(239,68,68,.24);color:#fca5a5;animation:sc-pulse 1.1s infinite}
.sc-pill.idle{background:rgba(148,163,184,.14);color:var(--secondary-text-color,#94a3b8)}
.sc-btn{background:transparent;border:1px solid var(--divider-color,rgba(148,163,184,.25));color:inherit;border-radius:8px;padding:2px 8px;font-size:11px;cursor:pointer}
.sc-stage{position:relative;width:100%;background:#0b1120;overflow:hidden;user-select:none}
.sc-bg{position:absolute;inset:0;width:100%;height:100%;object-fit:fill;pointer-events:none;opacity:.92}
.sc-cv{position:absolute;inset:0;width:100%;height:100%;display:block;pointer-events:none}
.sc-gpu-layer{position:absolute;inset:0;pointer-events:none;overflow:hidden}
.sc-dot{position:absolute;left:0;top:0;width:18px;height:18px;margin-left:-9px;margin-top:-9px;border-radius:50%;background:#38bdf8;box-shadow:0 0 12px rgba(56,189,248,.85);will-change:transform;transition:transform 95ms linear;display:flex;align-items:center;justify-content:center;font-size:9px;font-weight:700;color:#082f49}
.sc-dot.hold{background:#f59e0b;box-shadow:0 0 12px rgba(245,158,11,.85);color:#451a03}
.sc-dot.fall{background:#ef4444;box-shadow:0 0 18px rgba(239,68,68,.95);color:#fff}
.sc-pins{position:absolute;inset:0;pointer-events:none}
.sc-pin{position:absolute;transform:translate(-50%,-50%);pointer-events:auto;background:rgba(15,23,42,.86);border:1px solid rgba(148,163,184,.35);color:#e2e8f0;border-radius:999px;padding:2px 7px;font-size:10px;cursor:pointer;white-space:nowrap}
.sc-pin.on{border-color:#fbbf24;color:#fde68a;background:rgba(120,53,15,.72)}
@keyframes sc-pulse{0%,100%{opacity:1}50%{opacity:.45}}
`;

function escHtml(v) {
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
function safeUnsub(u) {
  if (typeof u !== "function") return;
  try { Promise.resolve(u()).catch(() => {}); } catch { /* ignore */ }
}

export class UniHomeSpatialCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement("unihome-spatial-card-editor");
  }

  static getStubConfig() {
    return { map_group: "default", renderer: "kinematic", show_zones: true, show_radars: true, show_pins: true };
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {
      map_group: "default",
      renderer: "kinematic",
      show_zones: true,
      show_radars: true,
      show_fov: true,
      show_trails: true,
      show_pins: true,
      dark_mode: true,
    };
    this._hass = null;
    this._conn = null;
    this._payload = null;
    this._unsub = null;
    this._subscribing = false;
    this._streamGen = 0;
    this._inView = true;
    this._docVisible = typeof document === "undefined" ? true : !document.hidden;
    this._io = null;
    this._ro = null;
    this._rafId = 0;
    this._decayTimer = 0;
    this._trails = new Map();
    this._gpuDots = new Map();
    this._pinSig = "";
    this._staticSig = "";
    this._stageSize = null;
    this._imgAr = "";
    this._imgArSrc = "";
    this._built = false;
    this._onVis = () => {
      this._docVisible = typeof document === "undefined" ? true : !document.hidden;
      this._syncLifecycle();
    };
  }

  setConfig(config) {
    if (!config || typeof config !== "object") throw new Error("Invalid configuration");
    const nextMap = String(config.map_group || config.map_id || config.floor_id || "default");
    if (this._config.map_group !== nextMap) {
      this._trails.clear();
      this._pinSig = "";
    }
    this._config = {
      map_group: nextMap,
      title: config.title || "",
      renderer: config.renderer === "gpu" ? "gpu" : "kinematic",
      lod: config.lod || "normal",
      show_zones: config.show_zones !== false,
      show_radars: config.show_radars !== false,
      show_fov: config.show_fov !== false,
      show_trails: config.show_trails !== false,
      show_pins: config.show_pins !== false,
      dark_mode: config.dark_mode !== false,
      height: config.height || "",
      stream_source: config.stream_source || "unihome/spatial_stream",
    };
    this._ensureDom();
    this._paintStatic();
    this._scheduleFrame();
  }

  set hass(hass) {
    const prevConn = this._conn;
    const nextConn = hass?.connection || null;
    this._hass = hass;
    this._conn = nextConn;
    this._ensureDom();
    if (prevConn !== nextConn) {
      this._stopStream();
      this._syncLifecycle();
    }
    this._updateDevicePinStates();
  }

  getCardSize() {
    return 5;
  }

  connectedCallback() {
    this._ensureDom();
    if (typeof document !== "undefined") { document.addEventListener("visibilitychange", this._onVis); this._docVisible = !document.hidden; }
    if (typeof IntersectionObserver !== "undefined" && !this._io) {
      this._io = new IntersectionObserver((es) => { for (const e of es) this._inView = e.isIntersecting; this._syncLifecycle(); }, { threshold: 0.01 });
      this._io.observe(this);
    }
    if (typeof ResizeObserver !== "undefined" && !this._ro) {
      const stg = this.shadowRoot?.getElementById("sc-stage");
      if (stg) {
        this._ro = new ResizeObserver((es) => { const cr = es?.[0]?.contentRect; this._stageSize = cr ? { w: cr.width, h: cr.height } : null; this._scheduleFrame(); });
        this._ro.observe(stg);
      }
    }
    this._syncLifecycle();
  }

  disconnectedCallback() {
    if (typeof document !== "undefined") document.removeEventListener("visibilitychange", this._onVis);
    if (this._io) { this._io.disconnect(); this._io = null; }
    if (this._ro) { this._ro.disconnect(); this._ro = null; }
    this._stageSize = null;
    this._stopStream();
    this._cancelRaf();
  }

  _isActive() {
    return Boolean(this.isConnected && this._inView && this._docVisible && this._hass?.connection);
  }

  _syncLifecycle() {
    if (this._isActive()) {
      this._startStream();
      this._scheduleFrame();
    } else {
      this._stopStream();
      this._cancelRaf();
    }
  }

  async _startStream() {
    const conn = this._hass?.connection;
    if (this._unsub || this._subscribing || !conn) return;
    this._subscribing = true;
    const gen = ++this._streamGen;
    const cmdType = this._config.stream_source || "unihome/spatial_stream";
    try {
      if (typeof conn.sendMessagePromise === "function" && cmdType === "unihome/spatial_stream") {
        try {
          const st = await conn.sendMessagePromise({ type: "unihome/spatial_status" });
          if (gen === this._streamGen && this._isActive() && this._hass?.connection === conn && st?.stream) this._ingestPayload(st.stream);
        } catch {
          // Non-admin tablet users fall through directly to unihome/spatial_stream or rmm/stream
        }
      }
      if (gen !== this._streamGen || !this._isActive() || this._hass?.connection !== conn) return;
      if (typeof conn.subscribeMessage === "function") {
        const unsub = await conn.subscribeMessage(
          (ev) => {
            if (gen !== this._streamGen || !this._isActive() || this._hass?.connection !== conn) return;
            const d = ev?.data || ev;
            if (d && typeof d === "object") this._ingestPayload(d);
          },
          { type: cmdType }
        );
        if (gen !== this._streamGen || !this._isActive() || this._hass?.connection !== conn) {
          safeUnsub(unsub);
          return;
        }
        this._unsub = unsub;
      }
    } catch {
      if (gen === this._streamGen && this._isActive() && this._hass?.connection === conn && cmdType !== "rmm/stream" && typeof conn.subscribeMessage === "function") {
        try {
          const unsub = await conn.subscribeMessage(
            (ev) => {
              if (gen !== this._streamGen || !this._isActive() || this._hass?.connection !== conn) return;
              const d = ev?.data || ev;
              if (d && typeof d === "object") this._ingestPayload(d);
            },
            { type: "rmm/stream" }
          );
          if (gen !== this._streamGen || !this._isActive() || this._hass?.connection !== conn) {
            safeUnsub(unsub);
            return;
          }
          this._unsub = unsub;
        } catch {
          // leave offline until next visibility wake
        }
      }
    } finally {
      if (gen === this._streamGen) this._subscribing = false;
      if (!this._isActive()) this._stopStream();
    }
  }

  _stopStream() {
    this._streamGen += 1;
    this._subscribing = false;
    const u = this._unsub;
    this._unsub = null;
    safeUnsub(u);
  }

  _cancelRaf() {
    if (this._rafId && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(this._rafId);
    }
    this._rafId = 0;
    if (this._decayTimer) {
      clearTimeout(this._decayTimer);
      this._decayTimer = 0;
    }
  }

  _ensureDom() {
    if (this._built) return;
    this._built = true;
    this.shadowRoot.innerHTML = `
      <style>${CARD_CSS}</style>
      <div class="sc-card" id="sc-root">
        <div class="sc-hd">
          <div class="sc-title"><span id="sc-t">UniHome Spatial</span></div>
          <div class="sc-badges">
            <span class="sc-pill idle" id="sc-occ">0</span>
            <span class="sc-pill fall" id="sc-fall" hidden>3D FALL</span>
            <button class="sc-btn" id="sc-mode" type="button" title="Toggle GPU / Kinematic">2D</button>
          </div>
        </div>
        <div class="sc-stage" id="sc-stage" style="aspect-ratio: 4 / 3;">
          <img class="sc-bg" id="sc-bg" alt="" hidden />
          <canvas class="sc-cv" id="sc-cv"></canvas>
          <div class="sc-gpu-layer" id="sc-gpu" hidden></div>
          <div class="sc-pins" id="sc-pins"></div>
        </div>
      </div>
    `;
    this.shadowRoot.getElementById("sc-mode")?.addEventListener("click", () => {
      this._config.renderer = this._config.renderer === "gpu" ? "kinematic" : "gpu";
      this._paintStatic();
      this._scheduleFrame();
    });
    this.shadowRoot.getElementById("sc-bg")?.addEventListener("load", (e) => {
      const im = e.target;
      if (im?.naturalWidth > 0 && im?.naturalHeight > 0 && !this._config.height) {
        const arStr = `${(im.naturalWidth / im.naturalHeight).toFixed(4)} / 1`;
        this._imgAr = arStr;
        this._imgArSrc = im.getAttribute?.("src") || "";
        const stg = this.shadowRoot.getElementById("sc-stage");
        if (stg && stg.style.aspectRatio !== arStr) { stg.style.aspectRatio = arStr; this._stageSize = null; }
        this._scheduleFrame();
      }
    });
    this.shadowRoot.getElementById("sc-pins")?.addEventListener("click", (e) => {
      const btn = e.target?.closest?.(".sc-pin");
      const eid = btn?.dataset?.eid;
      if (!eid || !this._hass) return;
      const ev = new CustomEvent("hass-more-info", { bubbles: true, composed: true, detail: { entityId: eid } });
      this.dispatchEvent(ev);
    });
  }

  _mapKey() {
    const maps = this._payload?.maps || {};
    if (maps[this._config.map_group]) return this._config.map_group;
    if (maps.default) return "default";
    return Object.keys(maps)[0] || this._config.map_group || "default";
  }

  _mapData() {
    const maps = this._payload?.maps || {};
    return maps[this._mapKey()] || null;
  }

  _ingestPayload(payload) {
    this._payload = payload;
    const m = this._mapData();
    const now = Date.now();
    const tracks = m?.tracks || m?.targets || [];
    const seen = new Set();
    if (this._config.show_trails !== false) {
      for (const t of tracks) {
        const id = String(t.id ?? t.track_id ?? "1").replace(/^target_/, "");
        const x = Number(t.x ?? t.map_x ?? 0);
        const y = Number(t.y ?? t.map_y ?? 0);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        seen.add(id);
        let arr = this._trails.get(id);
        if (!arr) {
          arr = [];
          this._trails.set(id, arr);
        }
        const last = arr[arr.length - 1];
        if (!last || Math.hypot(x - last.x, y - last.y) > 0.15 || now - last.ts > 400) {
          arr.push({ x, y, ts: now });
          if (arr.length > 26) arr.shift();
        }
      }
      for (const [id, arr] of this._trails.entries()) {
        if (!seen.has(id) && (!arr.length || now - arr[arr.length - 1].ts > 3500)) {
          this._trails.delete(id);
        }
      }
    } else {
      this._trails.clear();
    }
    this._paintStatic();
    this._scheduleFrame();
  }

  _paintStatic() {
    if (!this._built) return;
    const m = this._mapData();
    const meta = m?.meta || {};
    const rootEl = this.shadowRoot.getElementById("sc-root");
    const titleEl = this.shadowRoot.getElementById("sc-t");
    const stageEl = this.shadowRoot.getElementById("sc-stage");
    const bgEl = this.shadowRoot.getElementById("sc-bg");
    const occEl = this.shadowRoot.getElementById("sc-occ");
    const fallEl = this.shadowRoot.getElementById("sc-fall");
    const modeBtn = this.shadowRoot.getElementById("sc-mode");
    const gpuEl = this.shadowRoot.getElementById("sc-gpu");

    if (rootEl) rootEl.classList.toggle("light", this._config.dark_mode === false);
    if (titleEl) titleEl.textContent = this._config.title || meta.title || meta.floor_name || this._config.map_group;
    if (modeBtn) modeBtn.textContent = this._config.renderer === "gpu" ? "GPU" : "KIN";
    if (gpuEl) {
      const isGpu = this._config.renderer === "gpu";
      gpuEl.hidden = !isGpu;
      if (!isGpu && this._gpuDots.size) {
        gpuEl.replaceChildren();
        this._gpuDots.clear();
      }
    }

    const imgUrl = safeFloorplanUrl(meta.bg_image || meta.image_url || "");
    if (this._imgArSrc !== imgUrl) { this._imgAr = ""; this._imgArSrc = imgUrl; }
    const wM = Number(meta.physical_width_m || meta.width_m || 12);
    const hM = Number(meta.physical_height_m || meta.height_m || 9);
    const ar = Number(meta.aspect_ratio || (wM > 0 && hM > 0 ? wM / hM : 1.3333));
    if (stageEl) {
      const nextH = this._config.height ? (typeof this._config.height === "number" ? `${this._config.height}px` : String(this._config.height)) : "";
      const nextAr = nextH ? "" : this._imgAr && this._imgArSrc === imgUrl ? this._imgAr : Number.isFinite(ar) && ar > 0.2 ? `${ar.toFixed(4)} / 1` : "";
      if (stageEl.style.height !== nextH) { stageEl.style.height = nextH; this._stageSize = null; }
      if (nextAr ? stageEl.style.aspectRatio !== nextAr : nextH && stageEl.style.aspectRatio !== "") {
        stageEl.style.aspectRatio = nextAr;
        this._stageSize = null;
      }
    }
    if (bgEl) {
      if (imgUrl) {
        if (bgEl.getAttribute("src") !== imgUrl) bgEl.setAttribute("src", imgUrl);
        bgEl.hidden = false;
      } else {
        bgEl.removeAttribute?.("src");
        bgEl.hidden = true;
      }
    }

    const tracks = m?.tracks || m?.targets || [];
    const fallen = isFallActive(tracks);
    if (occEl) {
      occEl.textContent = tracks.length > 0 ? `${tracks.length} 人在场` : "空闲 · 0% 休眠";
      occEl.className = `sc-pill ${tracks.length > 0 ? "occ" : "idle"}`;
    }
    if (fallEl) fallEl.hidden = !fallen;
    this._renderPins(m);
  }

  _renderPins(m) {
    const pinsEl = this.shadowRoot.getElementById("sc-pins");
    if (!pinsEl) return;
    if (!this._config.show_pins) {
      this._pinSig = "";
      pinsEl.innerHTML = "";
      return;
    }
    const pins = m?.zones?.device_pins || [];
    const sig = JSON.stringify(pins);
    if (this._pinSig === sig) {
      this._updateDevicePinStates();
      return;
    }
    this._pinSig = sig;
    pinsEl.innerHTML = pins
      .map((p) => {
        if (!p || typeof p !== "object") return "";
        const px = finNum(p.x, 50);
        const py = finNum(p.y, 50);
        return `<button type="button" class="sc-pin" data-eid="${escHtml(p.entity_id || "")}" style="left:${px}%;top:${py}%">${escHtml(p.name || p.label || p.did || "设备")}</button>`;
      })
      .join("");
    this._updateDevicePinStates();
  }

  _updateDevicePinStates() {
    if (!this._built || !this._isActive() || !this._config.show_pins || !this._pinSig || this._pinSig === "[]" || !this._hass?.states) {
      return;
    }
    const btns = this.shadowRoot.querySelectorAll(".sc-pin");
    for (const b of btns) {
      const eid = b.dataset?.eid;
      const st = eid ? this._hass.states[eid]?.state : "";
      b.classList.toggle("on", st === "on" || st === "open" || st === "playing" || st === "cleaning");
    }
  }

  _scheduleFrame() {
    if (!this._built || !this._isActive() || this._rafId) return;
    if (this._decayTimer) {
      clearTimeout(this._decayTimer);
      this._decayTimer = 0;
    }
    if (typeof requestAnimationFrame !== "function") {
      this._drawFrame();
      return;
    }
    this._rafId = requestAnimationFrame(() => {
      this._rafId = 0;
      if (!this._isActive()) return;
      const nextMode = this._drawFrame();
      if (!nextMode || !this._isActive()) return;
      if (nextMode === "raf") {
        this._scheduleFrame();
      } else if (!this._decayTimer) {
        this._decayTimer = setTimeout(() => {
          this._decayTimer = 0;
          this._scheduleFrame();
        }, 90);
      }
    });
  }

  _drawFrame() {
    const stageEl = this.shadowRoot.getElementById("sc-stage");
    const cv = this.shadowRoot.getElementById("sc-cv");
    const gpuEl = this.shadowRoot.getElementById("sc-gpu");
    if (!stageEl || !cv) return false;

    const sz = this._stageSize || stageEl.getBoundingClientRect();
    const rawW = sz?.w ?? sz?.width ?? 0;
    const rawH = sz?.h ?? sz?.height ?? 0;
    if (rawW <= 0 || rawH <= 0) return false;
    const w = Math.max(1, Math.round(rawW));
    const h = Math.max(1, Math.round(rawH));
    const dpr = typeof window !== "undefined" ? Math.min(window.devicePixelRatio || 1, 2) : 1;

    const m = this._mapData();
    if (!m) return false;
    const activeMapKey = this._mapKey();
    const zones = m.zones || {};
    const tracks = m.tracks || m.targets || [];
    const radars = this._payload?.radars || {};
    const now = Date.now();
    const isGpu = this._config.renderer === "gpu" && Boolean(gpuEl);
    const zoneSig = this._config.show_zones && this._config.lod !== "clean" ? zones : null;
    const radarSig = this._config.show_radars
      ? Object.entries(radars)
          .filter(([, r]) => r && (r.map_group || "default") === activeMapKey)
          .map(([n, r]) => [n, r.layout?.origin_x, r.layout?.origin_y, r.layout?.rotation, r.paused, r.online, r.sector_mask])
      : null;
    const staticSig = isGpu ? JSON.stringify([w, h, dpr, activeMapKey, this._config.show_fov !== false, zoneSig, radarSig]) : "";
    const drawStatic = !isGpu || this._staticSig !== staticSig;
    if (drawStatic) {
      this._staticSig = isGpu ? staticSig : "";
      if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
      const ctx = cv.getContext("2d");
      if (!ctx) return false;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      if (this._config.show_zones && this._config.lod !== "clean") this._drawZones(ctx, zones, w, h);
      if (this._config.show_radars) this._drawRadars(ctx, radars, activeMapKey, w, h);
      if (!isGpu) this._drawKinematic(ctx, tracks, w, h, now);
    }

    if (isGpu) {
      const liveIds = new Set();
      tracks.forEach((t, idx) => {
        if (!t) return;
        const tx = finNum(t.x ?? t.map_x), ty = finNum(t.y ?? t.map_y);
        if (tx === null || ty === null) return;
        const rawId = String(t.id ?? t.track_id ?? idx + 1).replace(/^target_/, "");
        const key = `${rawId}#${idx}`;
        liveIds.add(key);
        let dot = this._gpuDots.get(key);
        if (!dot) { dot = document.createElement("div"); this._gpuDots.set(key, dot); gpuEl.appendChild(dot); }
        const fstate = t.fall_state || t.posture || "normal";
        const isFall = fstate === "fallen" || fstate === "suspected";
        const nextCls = isFall ? "sc-dot fall" : t.stationary_hold ? "sc-dot hold" : "sc-dot";
        if (dot.className !== nextCls) dot.className = nextCls;
        if (dot.textContent !== rawId) dot.textContent = rawId;
        dot.style.transform = `translate3d(${((tx / 100) * w).toFixed(1)}px,${((ty / 100) * h).toFixed(1)}px,0)`;
      });
      for (const [k, dot] of this._gpuDots.entries()) { if (!liveIds.has(k)) { dot.remove(); this._gpuDots.delete(k); } }
      return false;
    }

    // Zero-idle guarantee: 60fps RAF during active 3D fall pulse, 90ms timer during trail decay, 0% idle otherwise!
    if (isFallActive(tracks)) return "raf";
    if (tracks.length > 0 && this._hasShockwave) return "decay";
    return false;
  }

  _drawZones(ctx, zones, w, h) {
    const drawPolys = (list, stroke, fill, dashed = false) => {
      for (const z of list || []) {
        if (!z || !Array.isArray(z.points)) continue;
        const pts = z.points.filter((p) => Array.isArray(p) && finNum(p[0]) !== null && finNum(p[1]) !== null).map((p) => [Number(p[0]), Number(p[1])]);
        if (pts.length < 3) continue;
        ctx.save();
        ctx.beginPath();
        pts.forEach((p, i) => (i === 0 ? ctx.moveTo((p[0] / 100) * w, (p[1] / 100) * h) : ctx.lineTo((p[0] / 100) * w, (p[1] / 100) * h)));
        ctx.closePath();
        ctx.fillStyle = fill; ctx.fill();
        if (dashed) ctx.setLineDash([5, 4]);
        ctx.strokeStyle = z.color || stroke; ctx.lineWidth = 1.6; ctx.stroke();
        if (z.name) {
          const cx = (pts.reduce((a, p) => a + p[0], 0) / pts.length / 100) * w;
          const cy = (pts.reduce((a, p) => a + p[1], 0) / pts.length / 100) * h;
          ctx.font = "600 11px system-ui, sans-serif";
          const tw = ctx.measureText(String(z.name)).width + 14;
          ctx.beginPath();
          if (typeof ctx.roundRect === "function") ctx.roundRect(cx - tw / 2, cy - 10, tw, 20, 10);
          else ctx.rect(cx - tw / 2, cy - 10, tw, 20);
          ctx.fillStyle = "rgba(15,23,42,0.80)"; ctx.fill();
          ctx.fillStyle = "#f8fafc"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
          ctx.fillText(String(z.name), cx, cy);
        }
        ctx.restore();
      }
    };
    drawPolys(zones.room_zones, "rgba(56,189,248,0.55)", "rgba(56,189,248,0.06)");
    drawPolys(zones.include_zones, "rgba(16,185,129,0.8)", "rgba(16,185,129,0.12)");
    drawPolys(zones.stationary_zones, "rgba(245,158,11,0.85)", "rgba(245,158,11,0.12)", true);
    drawPolys(zones.entrance_zones, "rgba(168,85,247,0.85)", "rgba(168,85,247,0.14)");
    drawPolys(zones.exclude_zones, "rgba(239,68,68,0.75)", "rgba(239,68,68,0.12)", true);
  }

  _drawRadars(ctx, radars, activeMapKey, w, h) {
    for (const [rname, r] of Object.entries(radars)) {
      if (!r || (r.map_group || "default") !== activeMapKey) continue;
      const lay = r.layout || {};
      const ox = (finNum(lay.origin_x, 50) / 100) * w, oy = (finNum(lay.origin_y, 50) / 100) * h;
      const rot = ((finNum(lay.rotation, 0) - 90) * Math.PI) / 180, fovR = Math.min(w, h) * 0.22;
      ctx.save();
      if (this._config.show_fov !== false) {
        ctx.beginPath(); ctx.moveTo(ox, oy); ctx.arc(ox, oy, fovR, rot - Math.PI / 3, rot + Math.PI / 3); ctx.closePath();
        ctx.fillStyle = r.paused ? "rgba(148,163,184,0.06)" : "rgba(56,189,248,0.08)"; ctx.fill();
        const mask = finNum(r.sector_mask, 0);
        if (mask > 0) {
          for (let ring = 0; ring < 8; ring++) {
            if (!(mask & (1 << ring))) continue;
            const rIn = ((ring + 0.2) / 8) * fovR * 1.5, rOut = ((ring + 1) / 8) * fovR * 1.5;
            ctx.beginPath();
            ctx.arc(ox, oy, rOut, rot - Math.PI / 3, rot + Math.PI / 3);
            ctx.arc(ox, oy, rIn, rot + Math.PI / 3, rot - Math.PI / 3, true);
            ctx.closePath(); ctx.fillStyle = "rgba(52,211,153,0.18)"; ctx.fill();
          }
        }
      }
      ctx.beginPath(); ctx.arc(ox, oy, 5.5, 0, Math.PI * 2);
      ctx.fillStyle = r.online === false ? "#ef4444" : r.paused ? "#94a3b8" : "#38bdf8"; ctx.fill();
      ctx.fillStyle = "#e2e8f0"; ctx.font = "600 10px system-ui, sans-serif"; ctx.fillText(rname, ox + 8, oy + 3);
      ctx.restore();
    }
  }

  _drawKinematic(ctx, tracks, w, h, now) {
    let hasShockwave = false;
    if (this._config.show_trails !== false) {
      for (const [, arr] of this._trails.entries()) {
        if (arr.length < 2) continue;
        ctx.save();
        ctx.beginPath();
        let started = false;
        for (const pt of arr) {
          const x = finNum(pt?.x);
          const y = finNum(pt?.y);
          if (x === null || y === null) continue;
          const px = (x / 100) * w;
          const py = (y / 100) * h;
          if (!started) { ctx.moveTo(px, py); started = true; } else ctx.lineTo(px, py);
        }
        if (started) {
          ctx.strokeStyle = "rgba(56,189,248,0.42)";
          ctx.lineWidth = 2.4;
          ctx.lineCap = "round";
          ctx.stroke();
        }
        ctx.restore();
        if (now - arr[arr.length - 1].ts < 1200) hasShockwave = true;
      }
    }
    for (const t of tracks) {
      if (!t) continue;
      const tx = finNum(t.x ?? t.map_x);
      const ty = finNum(t.y ?? t.map_y);
      if (tx === null || ty === null) continue;
      const id = String(t.id ?? t.track_id ?? "1").replace(/^target_/, "");
      const px = (tx / 100) * w;
      const py = (ty / 100) * h;
      const spd = finNum(t.speed_mps ?? t.speed, 0);
      const hdg = (finNum(t.heading_deg, 0) * Math.PI) / 180;
      const fstate = t.fall_state || t.posture || "normal";
      const isFall = fstate === "fallen" || fstate === "suspected";
      const isHold = Boolean(t.stationary_hold);
      ctx.save();
      if (isFall) {
        hasShockwave = true;
        const pulse = 12 + ((now % 1100) / 1100) * 24;
        ctx.beginPath();
        ctx.arc(px, py, pulse, 0, Math.PI * 2);
        ctx.strokeStyle = `rgba(239,68,68,${1 - (now % 1100) / 1100})`;
        ctx.lineWidth = 2.5;
        ctx.stroke();
      }
      if (spd > 0.12) {
        const vx = finNum(t.vx, Math.cos(hdg) * spd);
        const vy = finNum(t.vy, Math.sin(hdg) * spd);
        const ang = Math.atan2(vy, vx);
        if (Number.isFinite(ang)) {
          const len = Math.min(28, 12 + spd * 12);
          ctx.beginPath();
          ctx.moveTo(px, py);
          ctx.lineTo(px + Math.cos(ang) * len, py + Math.sin(ang) * len);
          ctx.strokeStyle = "#38bdf8";
          ctx.lineWidth = 2;
          ctx.stroke();
        }
      }
      ctx.beginPath();
      ctx.arc(px, py, 8.5, 0, Math.PI * 2);
      ctx.fillStyle = isFall ? "#ef4444" : isHold ? "#f59e0b" : "#38bdf8";
      ctx.fill();
      ctx.fillStyle = isFall ? "#ffffff" : "#0f172a";
      ctx.font = "700 10px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(id), px, py);
      ctx.restore();
    }
    this._hasShockwave = hasShockwave;
  }
}

function isFallActive(tracks) {
  return (
    Array.isArray(tracks) &&
    tracks.some((t) => {
      const fs = t?.fall_state || t?.posture;
      return fs === "fallen" || fs === "suspected";
    })
  );
}

export class UniHomeSpatialCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  _render() {
    const c = this._config || {};
    this.innerHTML = `
      <div style="display:grid;gap:10px;padding:8px 0">
        <label style="display:grid;gap:4px;font-size:13px">
          <span>楼层户型 ID (map_group)</span>
          <input id="ed-map" value="${escHtml(c.map_group || "default")}" style="padding:6px 8px;border-radius:6px;border:1px solid #475569;background:transparent;color:inherit"/>
        </label>
        <label style="display:grid;gap:4px;font-size:13px">
          <span>渲染引擎 (renderer)</span>
          <select id="ed-ren" style="padding:6px 8px;border-radius:6px;border:1px solid #475569;background:transparent;color:inherit">
            <option value="kinematic" ${c.renderer !== "gpu" ? "selected" : ""}>Kinematic 2D Canvas (轨迹+速度矢量+扇区环)</option>
            <option value="gpu" ${c.renderer === "gpu" ? "selected" : ""}>CSS GPU Compositor (低功耗墙面平板极简模式)</option>
          </select>
        </label>
      </div>
    `;
    const emit = () => {
      const next = {
        ...this._config,
        map_group: this.querySelector("#ed-map")?.value || "default",
        renderer: this.querySelector("#ed-ren")?.value || "kinematic",
      };
      this.dispatchEvent(new CustomEvent("config-changed", { bubbles: true, composed: true, detail: { config: next } }));
    };
    this.querySelector("#ed-map")?.addEventListener("change", emit);
    this.querySelector("#ed-ren")?.addEventListener("change", emit);
  }
}

if (typeof customElements !== "undefined") {
  if (!customElements.get("unihome-spatial-card")) {
    customElements.define("unihome-spatial-card", UniHomeSpatialCard);
  }
  if (!customElements.get("unihome-spatial-card-editor")) {
    customElements.define("unihome-spatial-card-editor", UniHomeSpatialCardEditor);
  }
  if (!customElements.get("radar-map-card")) {
    customElements.define("radar-map-card", class RadarMapCompatCard extends UniHomeSpatialCard {});
  }
}

if (typeof window !== "undefined") {
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "unihome-spatial-card")) {
    window.customCards.push({
      type: "unihome-spatial-card",
      name: "UniHome Spatial Floorplan & Radar Card",
      description: "Zero-idle dual-engine multi-floor spatial radar & smart home floorplan card",
      preview: true,
    });
  }
}
