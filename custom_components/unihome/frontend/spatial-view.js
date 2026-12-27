// UniHome Spatial Floorplan & Radar Studio View (<= 800 lines, Firefox/WebView safe CSS)
import "./unihome-spatial-card.js";
import { ZONE_TYPES, buildStudioHtml, drawStudioCanvas, syncStudioSidebar, syncStudioToolBar } from "./spatial-view-canvas.js";

const _MAX_UPLOAD_BYTES = 12 * 1024 * 1024;

export class UniHomeSpatialStudio extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._panel = null;
    this._ws = null;
    this._data = null;
    this._lang = "zh";
    this._mapId = "default";
    this._tool = "pan"; // pan | ruler | poly | pin | calibrate | radar_drag
    this._zoneType = "room_zones";
    this._selectedRadar = "";
    this._draftPts = [];
    this._rulerPts = [];
    this._calibPairs = [];
    this._calibResult = null;
    this._touchOffset = false;
    this._draggingRadar = false;
    this._cursor = null;
    this._historyFrames = [];
    this._replayIdx = -1;
    this._unsub = null;
    this._conn = null;
    this._subscribing = false;
    this._streamGen = 0;
    this._ro = null;
    this._drawRaf = 0;
    this._dragPointerId = null;
    this._dragStartLayout = null;
    this._imgAr = "";
    this._imgArSrc = "";
    this._built = false;
    this._docVisible = typeof document === "undefined" ? true : !document.hidden;
    this._onVis = () => {
      this._docVisible = typeof document === "undefined" ? true : !document.hidden;
      if (this._docVisible && this.isConnected && this._built && this._panel) {
        this._startLiveStream();
        this._scheduleDraw();
      } else {
        this._cancelDraw();
        this._stopLiveStream();
      }
    };
  }

  connectedCallback() {
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this._onVis);
      this._docVisible = !document.hidden;
    }
    this._ensureResizeObserver();
    if (this._built && this._panel && this._docVisible) {
      this._startLiveStream();
      this._scheduleDraw();
    }
  }

  bindContext({ data, panel, lang, WS }) {
    const nextConn = panel?._hass?.connection || null;
    if (this._conn && this._conn !== nextConn) this._stopLiveStream();
    this._data = data;
    this._panel = panel;
    this._lang = lang || "zh";
    this._ws = WS;
    const maps = data?.stream?.maps || {};
    if (!maps[this._mapId]) {
      this._mapId = maps.default ? "default" : Object.keys(maps)[0] || "default";
    }
    const radarsMap = data?.stream?.radars || {};
    if (this._selectedRadar && !radarsMap[this._selectedRadar]) {
      this._selectedRadar = "";
    }
    if (!this._selectedRadar) {
      const floorRadars = Object.keys(radarsMap).filter((k) => (radarsMap[k]?.map_group || "default") === this._mapId);
      this._selectedRadar = floorRadars[0] || Object.keys(radarsMap)[0] || "";
    }
    this._ensureBuilt();
    this._ensureResizeObserver();
    if (this._docVisible && this.isConnected) this._startLiveStream();
    this._syncSidebar();
    if (this._docVisible) this._scheduleDraw();
  }

  _cancelDraw() {
    if (this._drawRaf && typeof cancelAnimationFrame === "function") cancelAnimationFrame(this._drawRaf);
    this._drawRaf = 0;
  }

  _scheduleDraw() {
    if (!this._built || !this.isConnected || !this._docVisible || this._drawRaf) return;
    if (typeof requestAnimationFrame !== "function") { this._drawCanvas(); return; }
    this._drawRaf = requestAnimationFrame(() => {
      this._drawRaf = 0;
      if (this.isConnected && this._docVisible) this._drawCanvas();
    });
  }

  _abortRadarDrag() {
    if (!this._draggingRadar) return;
    const r = this._selectedRadar ? this._data?.stream?.radars?.[this._selectedRadar] : null;
    if (r?.layout && this._dragStartLayout) {
      r.layout.origin_x = this._dragStartLayout.origin_x;
      r.layout.origin_y = this._dragStartLayout.origin_y;
    }
    const pid = this._dragPointerId;
    this._draggingRadar = false;
    this._dragPointerId = null;
    this._dragStartLayout = null;
    if (pid != null) {
      try { this.shadowRoot?.getElementById("st-cv")?.releasePointerCapture?.(pid); } catch { /* ignore */ }
    }
  }

  _stopLiveStream() {
    this._streamGen += 1;
    this._subscribing = false;
    this._conn = null;
    const u = this._unsub;
    this._unsub = null;
    if (typeof u === "function") {
      try { Promise.resolve(u()).catch(() => {}); } catch { /* ignore */ }
    }
  }

  disconnectedCallback() {
    if (typeof document !== "undefined") document.removeEventListener("visibilitychange", this._onVis);
    this._abortRadarDrag();
    this._cancelDraw();
    if (this._ro) { this._ro.disconnect(); this._ro = null; }
    this._stopLiveStream();
  }

  _ensureResizeObserver() {
    if (!this._built || this._ro || typeof ResizeObserver === "undefined") return;
    const stg = this.shadowRoot?.getElementById("st-stage");
    if (stg) {
      this._ro = new ResizeObserver(() => this._scheduleDraw());
      this._ro.observe(stg);
    }
  }

  async _startLiveStream() {
    const conn = this._panel?._hass?.connection;
    if (this._conn && this._conn !== conn) this._stopLiveStream();
    if (!this.isConnected || !this._docVisible || !conn?.subscribeMessage) return;
    if ((this._unsub || this._subscribing) && this._conn === conn) return;
    this._conn = conn;
    this._subscribing = true;
    const gen = ++this._streamGen;
    try {
      const unsub = await conn.subscribeMessage(
        (ev) => {
          if (gen !== this._streamGen || !this.isConnected || !this._docVisible || this._panel?._hass?.connection !== conn) return;
          const st = ev?.data || ev;
          if (st?.maps && this._data) {
            this._data = { ...this._data, stream: st };
            if (this._replayIdx < 0) this._scheduleDraw();
          }
        },
        { type: "unihome/spatial_stream" }
      );
      if (gen !== this._streamGen || !this.isConnected || !this._docVisible || this._panel?._hass?.connection !== conn) {
        if (typeof unsub === "function") {
          try { Promise.resolve(unsub()).catch(() => {}); } catch { /* ignore */ }
        }
        return;
      }
      this._unsub = unsub;
    } catch {
      if (gen === this._streamGen) this._conn = null;
    } finally {
      if (gen === this._streamGen) this._subscribing = false;
    }
  }

  async _callWs(type, payload = {}) {
    if (!this._panel) return null;
    try {
      const res = await this._panel._ws(type, payload);
      if (res?.stream && this._data) {
        this._data = res;
        if (this._panel._s) this._panel._s.spatial = res;
        const maps = res.stream?.maps || {};
        if (!maps[this._mapId]) {
          this._mapId = maps.default ? "default" : Object.keys(maps)[0] || "default";
        }
        const radarsMap = res.stream?.radars || {};
        if (this._selectedRadar && !radarsMap[this._selectedRadar]) {
          const floorRadars = Object.keys(radarsMap).filter((k) => (radarsMap[k]?.map_group || "default") === this._mapId);
          this._selectedRadar = floorRadars[0] || Object.keys(radarsMap)[0] || "";
        }
        this._syncSidebar();
        this._drawCanvas();
      }
      return res;
    } catch (err) {
      this._panel?._toast?.(err?.message || String(err || "操作失败"));
      return null;
    }
  }

  _zh() {
    return String(this._lang || "zh").startsWith("zh");
  }

  _curMap() {
    return this._data?.stream?.maps?.[this._mapId] || { meta: {}, config: {}, zones: {}, tracks: [] };
  }

  _ensureBuilt() {
    if (this._built) return;
    this._built = true;
    this._uiCache = {};
    this._stageEl = null;
    this._cvEl = null;
    this.shadowRoot.innerHTML = buildStudioHtml();
    this._bindEvents();
  }

  _bindEvents() {
    const sr = this.shadowRoot;
    sr.querySelectorAll("[data-tool]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this._abortRadarDrag();
        this._tool = btn.dataset.tool;
        this._draftPts = [];
        this._rulerPts = [];
        this._syncSidebar();
        this._scheduleDraw();
      });
    });
    sr.getElementById("st-touch")?.addEventListener("click", () => {
      this._touchOffset = !this._touchOffset;
      sr.getElementById("st-touch")?.classList.toggle("on", this._touchOffset);
    });
    sr.getElementById("st-floors")?.addEventListener("click", (e) => {
      const mid = e.target?.closest?.("[data-mid]")?.dataset?.mid;
      if (mid && mid !== this._mapId) {
        this._mapId = mid;
        this._replayIdx = -1;
        this._historyFrames = [];
        this._draftPts = [];
        this._rulerPts = [];
        this._calibPairs = [];
        this._calibResult = null;
        const radarsMap = this._data?.stream?.radars || {};
        if (!radarsMap[this._selectedRadar] || (radarsMap[this._selectedRadar]?.map_group || "default") !== mid) {
          this._selectedRadar = Object.keys(radarsMap).find((k) => (radarsMap[k]?.map_group || "default") === mid) || "";
        }
        this._syncSidebar();
        this._drawCanvas();
      }
    });
    sr.getElementById("st-file")?.addEventListener("change", (e) => {
      const input = e.target;
      const file = input?.files?.[0];
      if (!file) return;
      if (file.size > _MAX_UPLOAD_BYTES) {
        this._panel?._toast?.("户型图文件不能超过 12MB");
        input.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = async () => {
        await this._callWs(this._ws.SPATIAL_FLOORPLAN_UPLOAD, {
          map_id: this._mapId,
          filename: file.name,
          data_b64: String(reader.result || ""),
        });
        input.value = "";
      };
      reader.onerror = () => {
        this._panel?._toast?.("读取户型图文件失败");
        input.value = "";
      };
      reader.readAsDataURL(file);
    });
    sr.getElementById("st-img")?.addEventListener("load", (e) => {
      const im = e.target;
      if (im?.naturalWidth > 0 && im?.naturalHeight > 0) {
        const arStr = `${(im.naturalWidth / im.naturalHeight).toFixed(4)} / 1`;
        this._imgAr = arStr;
        this._imgArSrc = im.getAttribute?.("src") || "";
        const stg = sr.getElementById("st-stage");
        if (stg && stg.style.aspectRatio !== arStr) stg.style.aspectRatio = arStr;
        this._scheduleDraw();
      }
    });
    this._ensureResizeObserver();
    sr.getElementById("st-vac-build")?.addEventListener("click", async () => {
      const source_id = sr.getElementById("st-vac-sel")?.value || "";
      const map_entity_id = sr.getElementById("st-vac-cam")?.value?.trim() || "";
      const res = await this._callWs(this._ws.SPATIAL_IMPORT_VACUUM || "unihome/spatial_import_vacuum", {
        map_id: this._mapId,
        source_id,
        map_entity_id,
        replace_rooms: true,
      });
      if (res?.vacuum_import && this._panel?._toast) {
        const vi = res.vacuum_import;
        this._panel._toast(`已从扫地机生成户型 (${vi.width_m}m × ${vi.height_m}m · ${vi.imported_rooms} 个房间)`);
      }
    });
    sr.getElementById("st-auto-svg")?.addEventListener("click", async () => {
      await this._callWs(this._ws.SPATIAL_MAP_SAVE, {
        map_id: this._mapId,
        auto_seed_rooms: true,
        auto_generate_svg: true,
      });
    });
    sr.getElementById("st-map-save")?.addEventListener("click", async () => {
      const fname = sr.getElementById("st-fname")?.value?.trim() || this._mapId;
      const dimRaw = (sr.getElementById("st-dim")?.value || "12 x 9").split(/[x×,]/i);
      const width_m = Math.max(1, parseFloat(dimRaw[0]) || 12);
      const height_m = Math.max(1, parseFloat(dimRaw[1]) || 9);
      const curBg = String(this._curMap().meta?.bg_image || this._curMap().meta?.image_url || "");
      const typedUrl = sr.getElementById("st-url")?.value?.trim() || "";
      const image_url = typedUrl || curBg;
      const meta = { floor_name: fname, width_m, height_m, aspect_ratio: Number((width_m / height_m).toFixed(4)) };
      if (image_url) meta.image_url = image_url;
      await this._callWs(this._ws.SPATIAL_MAP_SAVE, { map_id: this._mapId, meta });
    });
    sr.getElementById("st-map-new")?.addEventListener("click", async () => {
      const maps = this._data?.stream?.maps || {};
      let idx = Object.keys(maps).length + 1;
      while (maps[`floor_${idx}f`]) idx += 1;
      const mid = `floor_${idx}f`;
      this._mapId = mid;
      this._calibPairs = [];
      this._calibResult = null;
      await this._callWs(this._ws.SPATIAL_MAP_SAVE, {
        map_id: mid,
        meta: { floor_name: `${idx}F`, width_m: 12, height_m: 9, aspect_ratio: 1.3333 },
        auto_generate_svg: true,
      });
    });
    sr.getElementById("st-map-del")?.addEventListener("click", async () => {
      const maps = this._data?.stream?.maps || {};
      if (this._mapId === "default" && Object.keys(maps).length <= 1) return;
      const delId = this._mapId;
      await this._callWs(this._ws.SPATIAL_MAP_DELETE, { map_id: delId });
    });
    sr.getElementById("st-adopt")?.addEventListener("click", async () => {
      const cid = sr.getElementById("st-cand")?.value;
      const cand = (this._data?.discovery?.radar_candidates || []).find((c) => c.id === cid);
      if (!cand) return;
      this._selectedRadar = cand.radar_name;
      this._calibPairs = [];
      await this._callWs(this._ws.SPATIAL_RADAR_SAVE, {
        radar_name: cand.radar_name,
        node: {
          map_group: this._mapId,
          layout: { origin_x: 50, origin_y: 12, rotation: 180, scale_x: 10, scale_y: 10, mount_height_m: 2.2, pitch_deg: 0 },
        },
        binding: cand,
      });
    });
    sr.getElementById("st-hwsync")?.addEventListener("click", async () => {
      if (!this._selectedRadar) return;
      const res = await this._callWs(this._ws.SPATIAL_HW_SYNC, { radar_name: this._selectedRadar });
      if (res && this._panel?._toast) {
        this._panel._toast(`已编译下发 (${(res.esphome_polygons || []).length} 组 23 边形 / 0x00C2)`);
      }
    });
    sr.getElementById("st-pose-save")?.addEventListener("click", async () => {
      if (!this._selectedRadar) return;
      const curLay = this._data?.stream?.radars?.[this._selectedRadar]?.layout || {};
      const mhRaw = parseFloat(sr.getElementById("st-mh")?.value ?? "");
      const mh = Number.isFinite(mhRaw) && mhRaw >= 0.1 ? mhRaw : Number(curLay.mount_height_m ?? 2.2);
      const rotInput = String(sr.getElementById("st-rot")?.value ?? "").trim();
      let pitch_deg = Number(curLay.pitch_deg ?? 0);
      let rotation = Number(curLay.rotation ?? 0);
      if (rotInput.includes("/")) {
        const parts = rotInput.split("/");
        const p0 = parseFloat(parts[0]);
        const p1 = parseFloat(parts[1]);
        if (Number.isFinite(p0)) pitch_deg = p0;
        if (Number.isFinite(p1)) rotation = p1;
      } else if (rotInput) {
        const rOnly = parseFloat(rotInput);
        if (Number.isFinite(rOnly)) rotation = rOnly;
      }
      await this._callWs(this._ws.SPATIAL_RADAR_SAVE, {
        radar_name: this._selectedRadar,
        node: { map_group: this._mapId, layout: { mount_height_m: mh, pitch_deg, rotation } },
      });
    });
    sr.getElementById("st-calib-solve")?.addEventListener("click", async () => {
      if (!this._selectedRadar || this._calibPairs.length < 2) {
        this._panel?._toast?.("请至少采集 2 个非共线的校准点");
        return;
      }
      const res = await this._callWs(this._ws.SPATIAL_CALIBRATE, {
        mode: "pose",
        map_id: this._mapId,
        radar_name: this._selectedRadar,
        pairs: this._calibPairs,
        apply: true,
      });
      if (res?.calibration) {
        this._calibResult = res.calibration;
        this._calibPairs = [];
        this._syncSidebar();
      }
    });
    sr.getElementById("st-ztype")?.addEventListener("change", (e) => {
      this._zoneType = e.target.value;
      this._syncSidebar();
    });
    sr.getElementById("st-poly-done")?.addEventListener("click", () => this._commitPolygon());
    sr.getElementById("st-poly-cancel")?.addEventListener("click", () => {
      this._draftPts = [];
      this._syncToolBar();
      this._drawCanvas();
    });
    sr.getElementById("st-hist-load")?.addEventListener("click", async () => {
      const res = await this._callWs(this._ws.SPATIAL_HISTORY, { map_id: this._mapId, max_points: 600 });
      if (!res) return;
      this._historyFrames = res.frames || [];
      const sc = sr.getElementById("st-scrub");
      if (sc) {
        sc.max = String(Math.max(0, this._historyFrames.length - 1));
        sc.value = String(this._historyFrames.length ? this._historyFrames.length - 1 : -1);
      }
      this._replayIdx = this._historyFrames.length ? this._historyFrames.length - 1 : -1;
      const b = sr.getElementById("st-live-badge");
      if (b) {
        b.textContent =
          this._replayIdx >= 0 && this._historyFrames[this._replayIdx]
            ? `REPLAY ${new Date(this._historyFrames[this._replayIdx].ts * 1000).toLocaleTimeString()}`
            : "LIVE 10Hz";
      }
      this._drawCanvas();
    });
    sr.getElementById("st-scrub")?.addEventListener("input", (e) => {
      this._replayIdx = parseInt(e.target.value, 10);
      const b = sr.getElementById("st-live-badge");
      if (b) {
        if (this._replayIdx < 0 || !this._historyFrames[this._replayIdx]) {
          this._replayIdx = -1;
          b.textContent = "LIVE 10Hz";
        } else {
          const ts = new Date(this._historyFrames[this._replayIdx].ts * 1000).toLocaleTimeString();
          b.textContent = `REPLAY ${ts}`;
        }
      }
      this._drawCanvas();
    });
    sr.getElementById("st-copy-yaml")?.addEventListener("click", async () => {
      const yaml = `type: custom:unihome-spatial-card\nmap_group: ${this._mapId}\nrenderer: kinematic\nshow_zones: true\nshow_radars: true\nshow_pins: true\n`;
      try {
        await navigator.clipboard?.writeText?.(yaml);
        this._panel?._toast?.("已复制 Lovelace 卡片 YAML");
      } catch {
        this._panel?._toast?.("剪贴板写入受限，请手动复制");
      }
    });
    sr.getElementById("st-rmm-exp")?.addEventListener("click", async () => {
      const res = await this._callWs(this._ws.SPATIAL_EXPORT_RMM, {});
      if (res?.snapshot_json) {
        try {
          await navigator.clipboard?.writeText?.(res.snapshot_json);
          this._panel?._toast?.("已复制空间快照 JSON 到剪贴板");
        } catch {
          this._panel?._toast?.("剪贴板写入受限");
        }
      }
    });
    sr.getElementById("st-rmm-imp")?.addEventListener("click", async () => {
      const raw = typeof window !== "undefined" && typeof window.prompt === "function" ? window.prompt("粘贴 RMM config JSON:") : "";
      if (raw && raw.trim()) {
        await this._callWs(this._ws.SPATIAL_IMPORT_RMM, { config_json: raw.trim(), target_map: this._mapId });
      }
    });
    sr.getElementById("st-radars")?.addEventListener("click", async (e) => {
      const btn = e.target?.closest?.("[data-ract]");
      if (!btn) return;
      const rn = btn.dataset.rn;
      if (btn.dataset.ract === "sel") {
        if (this._selectedRadar !== rn) {
          this._selectedRadar = rn;
          this._calibPairs = [];
          this._calibResult = null;
        }
        this._syncSidebar();
        this._drawCanvas();
      } else if (btn.dataset.ract === "del") {
        if (this._selectedRadar === rn) {
          this._selectedRadar = "";
          this._calibPairs = [];
          this._calibResult = null;
        }
        await this._callWs(this._ws.SPATIAL_RADAR_DELETE, { radar_name: rn });
      }
    });
    sr.getElementById("st-zones")?.addEventListener("click", async (e) => {
      const btn = e.target?.closest?.("[data-zdel]");
      if (!btn) return;
      const zid = btn.dataset.zdel;
      const zt = btn.dataset.zt;
      const isHw = zt.startsWith("hw_");
      if (isHw && !this._selectedRadar) return;
      const curList = isHw
        ? this._data?.stream?.radars?.[this._selectedRadar]?.[zt] || []
        : this._curMap().zones?.[zt] || [];
      const next = curList.filter((z) => (z.id || z.name) !== zid);
      await this._callWs(this._ws.SPATIAL_ZONE_SAVE, {
        map_id: this._mapId,
        zone_type: zt,
        zones: next,
        radar_name: isHw ? this._selectedRadar : null,
      });
    });

    const cv = sr.getElementById("st-cv");
    cv?.addEventListener("pointerdown", (e) => this._onCanvasPointer(e));
    cv?.addEventListener("pointermove", (e) => {
      const dragging = this._tool === "radar_drag" && this._draggingRadar && this._selectedRadar;
      const sketching = this._draftPts.length > 0 || this._rulerPts.length > 0;
      if (!dragging && !sketching) return;
      if (dragging && this._dragPointerId != null && e.pointerId !== this._dragPointerId) return;
      const pt = this._eventToPct(e);
      if (!pt) return;
      this._cursor = pt;
      if (dragging && (e.pointerType !== "mouse" || (e.buttons & 1) === 1)) {
        const r = this._data?.stream?.radars?.[this._selectedRadar];
        if (r?.layout) {
          r.layout.origin_x = Number(pt[0].toFixed(2));
          r.layout.origin_y = Number(pt[1].toFixed(2));
          this._scheduleDraw();
        }
      } else if (sketching) {
        this._scheduleDraw();
      }
    });
    const finishRadarDrag = async (e) => {
      if (!this._draggingRadar) return;
      if (this._dragPointerId != null && e?.pointerId !== this._dragPointerId) return;
      const pid = this._dragPointerId;
      const rn = this._selectedRadar;
      this._draggingRadar = false;
      this._dragPointerId = null;
      this._dragStartLayout = null;
      if (pid != null) {
        try { cv?.releasePointerCapture?.(pid); } catch { /* ignore */ }
      }
      if (this._tool === "radar_drag" && rn) {
        const r = this._data?.stream?.radars?.[rn];
        if (r?.layout && Number.isFinite(r.layout.origin_x) && Number.isFinite(r.layout.origin_y)) {
          await this._callWs(this._ws.SPATIAL_RADAR_SAVE, {
            radar_name: rn,
            node: { layout: { origin_x: r.layout.origin_x, origin_y: r.layout.origin_y } },
          });
        }
      }
    };
    cv?.addEventListener("pointerup", finishRadarDrag);
    cv?.addEventListener("pointercancel", (e) => {
      if (this._dragPointerId != null && e?.pointerId !== this._dragPointerId) return;
      this._abortRadarDrag();
      this._scheduleDraw();
    });
  }

  _eventToPct(e) {
    const cv = this.shadowRoot?.getElementById("st-cv");
    if (!cv || !e || !Number.isFinite(e.clientX) || !Number.isFinite(e.clientY)) return null;
    const rect = cv.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0 || !Number.isFinite(rect.left) || !Number.isFinite(rect.top)) return null;
    const ox = ((e.clientX - rect.left) / rect.width) * 100;
    const oy = ((e.clientY - rect.top - (this._touchOffset ? 44 : 0)) / rect.height) * 100;
    if (!Number.isFinite(ox) || !Number.isFinite(oy)) return null;
    return [Math.max(0, Math.min(100, ox)), Math.max(0, Math.min(100, oy))];
  }

  async _onCanvasPointer(e) {
    if (e?.pointerType === "mouse" && e.button !== 0) return;
    const pt = this._eventToPct(e);
    if (!pt) return;
    if (this._tool === "radar_drag" && this._selectedRadar) {
      const r = this._data?.stream?.radars?.[this._selectedRadar];
      if (r?.layout) {
        this._draggingRadar = true;
        this._dragPointerId = e.pointerId ?? null;
        this._dragStartLayout = { origin_x: r.layout.origin_x, origin_y: r.layout.origin_y };
        if (e.pointerId != null) {
          try { this.shadowRoot?.getElementById("st-cv")?.setPointerCapture?.(e.pointerId); } catch { /* ignore */ }
        }
        r.layout.origin_x = Number(pt[0].toFixed(2));
        r.layout.origin_y = Number(pt[1].toFixed(2));
        this._scheduleDraw();
      }
      return;
    }
    if (this._tool === "poly") {
      this._draftPts.push([Number(pt[0].toFixed(2)), Number(pt[1].toFixed(2))]);
      this._syncToolBar();
      this._scheduleDraw();
      return;
    }
    if (this._tool === "ruler") {
      this._rulerPts.push(pt);
      if (this._rulerPts.length >= 2) {
        const [p1, p2] = this._rulerPts;
        this._rulerPts = [];
        const rawM = typeof window !== "undefined" && typeof window.prompt === "function" ? window.prompt("输入这两点之间的真实墙体长度 (米):", "4.2") : "4.2";
        const real_meters = parseFloat(rawM || "0");
        if (Number.isFinite(real_meters) && real_meters > 0.05) {
          await this._callWs(this._ws.SPATIAL_CALIBRATE, {
            mode: "ruler",
            map_id: this._mapId,
            x1: p1[0],
            y1: p1[1],
            x2: p2[0],
            y2: p2[1],
            real_meters,
            apply: true,
          });
        }
      }
      this._scheduleDraw();
      return;
    }
    if (this._tool === "pin") {
      const sel = this.shadowRoot.getElementById("st-bind-target")?.value || "";
      const dev = (this._data?.discovery?.unihome_devices || []).find((d) => d.did === sel);
      const pins = [...(this._curMap().zones?.device_pins || [])];
      pins.push({
        id: `pin_${Date.now()}`,
        name: this.shadowRoot.getElementById("st-zname")?.value?.trim() || dev?.name || "设备",
        kind: "device",
        entity_id: dev?.did || sel || null,
        x: Number(pt[0].toFixed(2)),
        y: Number(pt[1].toFixed(2)),
      });
      await this._callWs(this._ws.SPATIAL_ZONE_SAVE, { map_id: this._mapId, zone_type: "device_pins", zones: pins });
      return;
    }
    if (this._tool === "calibrate") {
      if (!this._selectedRadar) {
        this._panel?._toast?.("请先纳管并选中一台雷达");
        return;
      }
      const r = this._data?.stream?.radars?.[this._selectedRadar];
      const live = (r?.targets || r?.live_points)?.[0];
      if (!live) {
        this._panel?._toast?.("未检测到雷达实时目标点，请先站到雷达视野内再点击");
        return;
      }
      const rx_mm = Number(live.x ?? live.x_mm ?? 0);
      const ry_mm = Number(live.y ?? live.y_mm ?? 0);
      if (!Number.isFinite(rx_mm) || !Number.isFinite(ry_mm) || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) return;
      this._calibPairs.push([rx_mm, ry_mm, Number(pt[0].toFixed(2)), Number(pt[1].toFixed(2))]);
      this._syncSidebar();
      this._scheduleDraw();
    }
  }

  async _commitPolygon() {
    if (this._draftPts.length < 3) return;
    const sr = this.shadowRoot;
    const zt = this._zoneType;
    const isHw = zt.startsWith("hw_");
    if (isHw && !this._selectedRadar) {
      this._panel?._toast?.("绘制硬件下发区前请先选中一台雷达");
      return;
    }
    const name = sr.getElementById("st-zname")?.value?.trim() || `${zt}_${Date.now() % 1000}`;
    const targetId = sr.getElementById("st-bind-target")?.value || "";
    const rawHold = parseInt(sr.getElementById("st-hold-s")?.value ?? "600", 10);
    const holdSecs = Number.isFinite(rawHold) && rawHold >= 0 ? rawHold : 600;
    const color = (ZONE_TYPES.find((x) => x[0] === zt) || [])[3] || "#38bdf8";
    const curList = [
      ...(isHw ? this._data?.stream?.radars?.[this._selectedRadar]?.[zt] || [] : this._curMap().zones?.[zt] || []),
    ];
    if (zt === "room_zones") {
      const area = (this._data?.discovery?.areas || []).find((a) => a.area_id === targetId);
      curList.push({
        id: `room_${targetId || Date.now()}`,
        name: area?.name || name,
        area_id: targetId,
        color,
        door_ids: area?.door_entities || [],
        occupy_sensors: area?.occupy_dids || [],
        points: this._draftPts,
      });
    } else {
      curList.push({
        id: `z_${Date.now()}`,
        name,
        area_id: targetId,
        color,
        delay: zt === "stationary_zones" ? holdSecs : 0,
        points: this._draftPts,
      });
    }
    this._draftPts = [];
    await this._callWs(this._ws.SPATIAL_ZONE_SAVE, {
      map_id: this._mapId,
      zone_type: zt,
      zones: curList,
      radar_name: isHw ? this._selectedRadar : null,
    });
  }

  _syncToolBar() {
    syncStudioToolBar(this);
  }
  _syncSidebar() {
    syncStudioSidebar(this);
  }
  _drawCanvas() {
    drawStudioCanvas(this);
  }
}

if (typeof customElements !== "undefined" && !customElements.get("unihome-spatial-studio")) {
  customElements.define("unihome-spatial-studio", UniHomeSpatialStudio);
}

export function render({ data, lang, panel }) {
  if (typeof queueMicrotask === "function" && panel?.shadowRoot) {
    queueMicrotask(() => {
      const el = panel.shadowRoot.querySelector("unihome-spatial-studio");
      if (el?.bindContext) {
        const wsMap = panel.constructor?.WS || {
          SPATIAL_STATUS: "unihome/spatial_status",
          SPATIAL_MAP_SAVE: "unihome/spatial_map_save",
          SPATIAL_MAP_DELETE: "unihome/spatial_map_delete",
          SPATIAL_FLOORPLAN_UPLOAD: "unihome/spatial_floorplan_upload",
          SPATIAL_RADAR_SAVE: "unihome/spatial_radar_save",
          SPATIAL_RADAR_DELETE: "unihome/spatial_radar_delete",
          SPATIAL_ZONE_SAVE: "unihome/spatial_zone_save",
          SPATIAL_CALIBRATE: "unihome/spatial_calibrate",
          SPATIAL_HW_SYNC: "unihome/spatial_hw_sync",
          SPATIAL_IMPORT_RMM: "unihome/spatial_import_rmm",
          SPATIAL_IMPORT_VACUUM: "unihome/spatial_import_vacuum",
          SPATIAL_EXPORT_RMM: "unihome/spatial_export_rmm",
          SPATIAL_HISTORY: "unihome/spatial_history",
        };
        el.bindContext({ data, panel, lang, WS: wsMap });
      }
    });
  }
  const isZh = String(lang || "zh").startsWith("zh");
  const mapCount = Object.keys(data?.stream?.maps || {}).length;
  const radarCount = Object.keys(data?.stream?.radars || {}).length;
  return `
    <div class="banner" style="margin-bottom:14px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
      <div><b>${isZh ? "空间雷达与全屋户型工作台" : "Spatial Radar & Floorplan Studio"}</b> · <span>${isZh ? `已纳管 ${mapCount} 张楼层户型 · ${radarCount} 台毫米波/存在传感器 · 支持扫地机 SLAM 一键建图 · 零 Recorder 写入` : `${mapCount} floorplans · ${radarCount} spatial sensors · Vacuum SLAM import · Zero Recorder bloat`}</span></div>
      <button class="btn sm" data-a="lazy" data-mod="spatial" data-fn="refresh">${isZh ? "刷新发现" : "Refresh"}</button>
    </div>
    <unihome-spatial-studio></unihome-spatial-studio>
  `;
}

export async function handleAction({ fn, panel, WS }) {
  if (fn === "refresh" && panel) {
    try {
      const res = await panel._ws(WS.SPATIAL_STATUS || "unihome/spatial_status");
      if (res && panel._s) {
        panel._s.spatial = res;
        panel._render();
      }
    } catch (err) {
      panel._toast?.(err?.message || String(err || "刷新失败"));
    }
  }
}
