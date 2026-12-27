// Shared helpers for lazy-loaded panel views.
import { esc } from "./i18n.js";

export { esc };
const isZhLang = (l) => String(l || "").toLowerCase().startsWith("zh");

const _ACTIVE_RTC = new Map();
const _PANEL_IDS = new WeakMap();
let _PANEL_SEQ = 0;
const _RTC_CFG_CACHE = new Map();
const _RTC_CFG_TTL_MS = 300_000;
const _RTC_CFG_MAX = 32;

function _isLanHost(rawHost) {
  const h = String(rawHost || "").trim().toLowerCase().replace(/^\[|\]$/g, "");
  if (!h) return false;
  if (h === "localhost" || h === "127.0.0.1" || h === "::1" || h.endsWith(".local") || h.endsWith(".lan")) {
    return true;
  }
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(h);
  if (!m) return false;
  const a = Number(m[1]);
  const b = Number(m[2]);
  return a === 10 || a === 127 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31);
}

function _sanitizeLanRtcConfig(cfg) {
  if (!cfg || typeof cfg !== "object" || !Array.isArray(cfg.iceServers) || cfg.iceServers.length === 0) {
    return cfg;
  }
  if (!_isLanHost(globalThis.location?.hostname)) return cfg;
  const hasTurn = cfg.iceServers.some((srv) => {
    const raw = srv && (srv.urls ?? srv.url);
    const list = Array.isArray(raw) ? raw : (raw ? [raw] : []);
    return list.some((u) => /^turns?:/i.test(String(u || "").trim()));
  });
  return hasTurn ? cfg : { ...cfg, iceServers: [] };
}

function _panelScope(panel) {
  if (!panel || typeof panel !== "object") return "";
  if (typeof panel._uhRtcScope === "string" && panel._uhRtcScope) return panel._uhRtcScope;
  let pfx = _PANEL_IDS.get(panel);
  if (!pfx) {
    pfx = `p${++_PANEL_SEQ}:`;
    _PANEL_IDS.set(panel, pfx);
    try { panel._uhRtcScope = pfx; } catch { /* ignore non-extensible panel */ }
  }
  return pfx;
}

function _rtcKey(key, panel = null) {
  return panel && typeof panel === "object" ? `${_panelScope(panel)}${key}` : key;
}

function _findRtc(key, panel = null) {
  if (panel && typeof panel === "object") {
    return _ACTIVE_RTC.get(`${_panelScope(panel)}${key}`) || null;
  }
  const direct = _ACTIVE_RTC.get(key);
  if (direct) return direct;
  for (const rec of _ACTIVE_RTC.values()) {
    if (rec && rec.rawKey === key) return rec;
  }
  return null;
}

function _stopStreamTracks(stream) {
  if (!stream || typeof stream.getTracks !== "function") return;
  try {
    for (const tr of stream.getTracks()) tr.stop();
  } catch { /* ignore stream track cleanup */ }
}

function _attachRtcVideo(rec) {
  if (!rec || rec.closed) return null;
  const vid = typeof rec.getVideoEl === "function" ? rec.getVideoEl() : rec.videoEl;
  if (!vid) return null;
  rec.videoEl = vid;
  vid._uhRtc = rec;
  vid.autoplay = true;
  vid.playsInline = true;
  vid.disableRemotePlayback = true;
  vid.muted = rec.muted !== false;
  vid.onloadedmetadata = () => {
    rec.markLive?.();
    vid.play?.()?.catch?.(() => {});
  };
  vid.onloadeddata = () => rec.markLive?.();
  vid.onplaying = () => rec.markLive?.();
  if (rec.stream && typeof rec.stream.getTracks === "function" && rec.stream.getTracks().length > 0) {
    const attachedNew = vid.srcObject !== rec.stream;
    if (attachedNew) {
      vid.srcObject = rec.stream;
      if (vid._uhPrevStream && vid._uhPrevStream !== rec.stream) {
        _stopStreamTracks(vid._uhPrevStream);
        vid._uhPrevStream = null;
      }
    }
    if (attachedNew || vid.paused !== false) {
      const p = vid.play?.();
      if (p && typeof p.catch === "function") {
        p.catch(() => {
          if (!rec.muted) {
            rec.muted = true;
            vid.muted = true;
            vid.play?.()?.catch?.(() => {});
          }
        });
      }
    }
  }
  return vid;
}

export function syncHaWebRtcVideo(key, muted, panel = null) {
  const rec = _findRtc(key, panel);
  if (!rec || rec.closed) return;
  if (typeof muted === "boolean") rec.muted = muted;
  if (rec.syncQueued) return;
  rec.syncQueued = true;
  const schedule = typeof queueMicrotask === "function" ? queueMicrotask : (fn) => Promise.resolve().then(fn);
  schedule(() => {
    rec.syncQueued = false;
    if (!_attachRtcVideo(rec) && !rec.closed && typeof requestAnimationFrame === "function") {
      if (rec.syncRafId && typeof cancelAnimationFrame === "function") cancelAnimationFrame(rec.syncRafId);
      rec.syncRafId = requestAnimationFrame(() => {
        rec.syncRafId = 0;
        if (!rec.closed) _attachRtcVideo(rec);
      });
    }
  });
}

export function setHaWebRtcMuted(key, muted, panel = null) {
  const rec = _findRtc(key, panel);
  if (!rec || rec.closed) return;
  const nextMuted = !!muted;
  if (nextMuted === !!rec.hasAudio && rec.panel && rec.entityId) {
    const { panel: recPanel, entityId, getVideoEl, onState, rawKey } = rec;
    if (nextMuted) {
      const cur = (typeof getVideoEl === "function" ? getVideoEl() : null) || rec.videoEl;
      if (cur) {
        cur.muted = true;
        if (typeof cur.srcObject?.getTracks === "function") {
          for (const tr of cur.srcObject.getTracks()) {
            if (tr && tr.kind === "audio") tr.stop();
          }
        }
      }
    }
    stopHaWebRtc(rec.key, { keepVideoSrc: true });
    startHaWebRtc(recPanel, entityId, getVideoEl, onState, rawKey || key, { muted: nextMuted, audio: !nextMuted });
    return;
  }
  rec.muted = nextMuted;
  const vid = _attachRtcVideo(rec) || (typeof rec.getVideoEl === "function" ? rec.getVideoEl() : rec.videoEl);
  if (vid) {
    vid.muted = rec.muted;
    if (!rec.muted) vid.play?.()?.catch?.(() => {});
  }
}

function _clearElStreams(el, exceptStream = null) {
  if (!el) return;
  try {
    if (el._uhPrevStream && el._uhPrevStream !== exceptStream) {
      _stopStreamTracks(el._uhPrevStream);
      el._uhPrevStream = null;
    }
    const stream = el.srcObject;
    if (stream && stream !== exceptStream) _stopStreamTracks(stream);
    el.srcObject = null;
    el.onloadedmetadata = null;
    el.onloadeddata = null;
    el.onplaying = null;
  } catch { /* ignore element cleanup */ }
  el._uhRtc = null;
}

export function stopHaWebRtc(keyOrEl, opts = {}, panel = null) {
  if (!keyOrEl) return;
  const rec = typeof keyOrEl === "string" ? _findRtc(keyOrEl, panel) : keyOrEl._uhRtc;
  if (!rec) return;
  const keepVideoSrc = !!(opts && opts.keepVideoSrc);
  _ACTIVE_RTC.delete(rec.key);
  rec.closed = true;
  if (rec.retryTimer) {
    clearTimeout(rec.retryTimer);
    rec.retryTimer = 0;
  }
  if (rec.connectTimer) {
    clearTimeout(rec.connectTimer);
    rec.connectTimer = 0;
  }
  if (rec.syncRafId) {
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(rec.syncRafId);
    rec.syncRafId = 0;
  }
  const unsub = rec.unsub;
  const pc = rec.pc;
  const getVideoEl = rec.getVideoEl;
  const recStream = rec.stream;
  const recVideoEl = rec.videoEl;
  rec.unsub = null;
  rec.pc = null;
  rec.markLive = null;
  rec.onState = null;
  rec.getVideoEl = null;
  rec.panel = null;
  if (typeof unsub === "function") {
    try { Promise.resolve(unsub()).catch(() => {}); } catch { /* ignore teardown error */ }
  }
  if (pc) {
    try {
      pc.ontrack = null;
      pc.onicecandidate = null;
      pc.oniceconnectionstatechange = null;
      pc.onconnectionstatechange = null;
      pc.close();
    } catch { /* ignore close error */ }
  }
  const curEl = typeof getVideoEl === "function" ? getVideoEl() : null;
  if (keepVideoSrc) {
    const vid = curEl || recVideoEl;
    const hasTracks = !!(recStream && typeof recStream.getTracks === "function" && recStream.getTracks().length > 0);
    rec.stream = null;
    rec.videoEl = null;
    if (vid && vid.isConnected !== false) {
      if (hasTracks && vid.srcObject === recStream) {
        if (vid._uhPrevStream && vid._uhPrevStream !== recStream) _stopStreamTracks(vid._uhPrevStream);
        vid._uhPrevStream = recStream;
      } else {
        if (vid._uhPrevStream && vid._uhPrevStream !== recStream && vid._uhPrevStream !== vid.srcObject) {
          _stopStreamTracks(vid._uhPrevStream);
          vid._uhPrevStream = null;
        }
        if (hasTracks && !vid._uhPrevStream) vid._uhPrevStream = recStream;
        if (recStream && recStream !== vid._uhPrevStream && recStream !== vid.srcObject) _stopStreamTracks(recStream);
      }
      vid.onloadedmetadata = null;
      vid.onloadeddata = null;
      vid.onplaying = null;
      vid._uhRtc = null;
    } else {
      _stopStreamTracks(recStream);
      if (vid) _clearElStreams(vid);
    }
    return;
  }
  rec.stream = null;
  rec.videoEl = null;
  _stopStreamTracks(recStream);
  for (const el of new Set([recVideoEl, curEl])) {
    _clearElStreams(el, recStream);
  }
}

export function stopAllHaWebRtc(prefix = "", panel = null) {
  const scope = panel && typeof panel === "object" ? _panelScope(panel) : "";
  for (const [scopedKey, rec] of [..._ACTIVE_RTC.entries()]) {
    if (scope && rec?.scope !== scope) continue;
    const raw = rec?.rawKey ?? scopedKey;
    if (!prefix || raw.startsWith(prefix) || scopedKey.startsWith(prefix)) stopHaWebRtc(scopedKey);
  }
}

export async function startHaWebRtc(panel, entityId, videoElOrGetter, onState, key = entityId, opts = {}) {
  const rawKey = key;
  const scope = _panelScope(panel);
  const scopedKey = _rtcKey(rawKey, panel);
  stopHaWebRtc(scopedKey);
  if (!videoElOrGetter || !entityId || !panel || !panel._hass?.connection?.subscribeMessage) {
    const fallbackEl = typeof videoElOrGetter === "function" ? videoElOrGetter() : videoElOrGetter;
    _clearElStreams(fallbackEl);
    onState?.("error", "WebRTC unsupported");
    return;
  }
  if (typeof RTCPeerConnection === "undefined") {
    const fallbackEl = typeof videoElOrGetter === "function" ? videoElOrGetter() : videoElOrGetter;
    _clearElStreams(fallbackEl);
    onState?.("error", "RTCPeerConnection unavailable");
    return;
  }
  panel._stopRtc = (prefix = "") => stopAllHaWebRtc(prefix, panel);
  const getVideoEl = typeof videoElOrGetter === "function" ? videoElOrGetter : () => videoElOrGetter;
  const pre = { key: scopedKey, rawKey, scope, panel, getVideoEl, closed: false };
  _ACTIVE_RTC.set(scopedKey, pre);
  const stream = typeof MediaStream !== "undefined"
    ? new MediaStream()
    : { _tracks: [], getTracks() { return this._tracks; }, addTrack(t) { this._tracks.push(t); } };
  const haSt = panel._hass?.states?.[entityId];
  const vm = haSt?.attributes?.video_mode;
  const isLocalDirect = vm === "webrtc_passthrough" || vm === "xiaomi_p2p_webrtc";
  let rtcCfg = isLocalDirect ? { iceServers: [] } : null;
  if (!rtcCfg) {
    const hit = _RTC_CFG_CACHE.get(entityId);
    if (hit && (Date.now() - hit.at) < _RTC_CFG_TTL_MS) {
      _RTC_CFG_CACHE.delete(entityId);
      _RTC_CFG_CACHE.set(entityId, hit);
      rtcCfg = hit.cfg;
    } else if (hit) {
      _RTC_CFG_CACHE.delete(entityId);
    }
  }
  if (!rtcCfg) {
    rtcCfg = {};
    try {
      const res = await panel._ws("camera/webrtc/get_client_config", { entity_id: entityId });
      if (res && res.configuration) rtcCfg = _sanitizeLanRtcConfig(res.configuration);
      if (!_RTC_CFG_CACHE.has(entityId) && _RTC_CFG_CACHE.size >= _RTC_CFG_MAX) {
        _RTC_CFG_CACHE.delete(_RTC_CFG_CACHE.keys().next().value);
      }
      _RTC_CFG_CACHE.set(entityId, { at: Date.now(), cfg: rtcCfg });
    } catch { /* proceed with default ICE configuration */ }
  }
  if (pre.closed || _ACTIVE_RTC.get(scopedKey) !== pre) {
    if (!_ACTIVE_RTC.has(scopedKey)) _clearElStreams(getVideoEl());
    return;
  }
  const curStartEl = getVideoEl();
  if (curStartEl && curStartEl.isConnected === false) {
    _clearElStreams(curStartEl);
    if (_ACTIVE_RTC.get(scopedKey) === pre) _ACTIVE_RTC.delete(scopedKey);
    return;
  }

  const muted = opts.muted !== false;
  const wantAudio = opts.audio === true || muted === false;
  const retryCount = Number(opts._retryCount || 0);
  const isZh = isZhLang(panel?._effLang?.());
  const timeoutMs = retryCount > 0 ? 20000 : 25000;
  let rec = null;
  const emit = (state, msg = "") => { if (rec ? !rec.closed : !pre.closed) onState?.(state, msg); };
  const stopIfActive = () => {
    if (rec) {
      if (!rec.closed && _ACTIVE_RTC.get(scopedKey) === rec) stopHaWebRtc(scopedKey);
    } else if (!pre.closed && _ACTIVE_RTC.get(scopedKey) === pre) {
      stopHaWebRtc(scopedKey);
    }
  };
  try {
  const pc = new RTCPeerConnection(rtcCfg);
  rec = {
    key: scopedKey,
    rawKey,
    scope,
    panel,
    entityId,
    onState,
    hasAudio: wantAudio,
    pc,
    videoEl: null,
    getVideoEl,
    stream,
    muted,
    unsub: null,
    closed: false,
    isLive: false,
    syncQueued: false,
    connectTimer: 0,
    retryTimer: 0,
    sessionId: "",
    pendingCand: [],
    remoteReady: false,
    pendingRemoteCand: [],
    sigChain: Promise.resolve(),
    markLive: null,
  };
  _ACTIVE_RTC.set(scopedKey, rec);
  const tryAutoRetry = () => {
    if (retryCount >= 1 || rec.closed || rec.isLive) return false;
    const curEl = getVideoEl();
    if (!curEl || curEl.isConnected === false) return false;
    emit("connecting", isZh ? "正在重连…" : "Reconnecting…");
    stopHaWebRtc(scopedKey);
    const pendingEntry = {
      key: scopedKey,
      rawKey,
      scope,
      panel,
      closed: false,
      retryTimer: 0,
      connectTimer: 0,
      pc: null,
      unsub: null,
    };
    pendingEntry.retryTimer = setTimeout(() => {
      if (pendingEntry.closed || _ACTIVE_RTC.get(scopedKey) !== pendingEntry) return;
      _ACTIVE_RTC.delete(scopedKey);
      startHaWebRtc(panel, entityId, videoElOrGetter, onState, rawKey, { ...opts, _retryCount: retryCount + 1 });
    }, 250);
    _ACTIVE_RTC.set(scopedKey, pendingEntry);
    return true;
  };
  const markLive = () => {
    if (rec.closed) return;
    if (rec.connectTimer) {
      clearTimeout(rec.connectTimer);
      rec.connectTimer = 0;
    }
    if (!rec.isLive) rec.isLive = true;
    emit("live");
  };
  rec.markLive = markLive;
  rec.connectTimer = setTimeout(() => {
    if (!rec.closed && !rec.isLive && !tryAutoRetry()) {
      emit("error", isZh ? "WebRTC 连接超时" : "WebRTC connection timed out");
      stopIfActive();
    }
  }, timeoutMs);
  _attachRtcVideo(rec);
  syncHaWebRtcVideo(scopedKey, rec.muted);

  const sendCand = (cand) => {
    if (!rec.sessionId || rec.closed || !cand) return;
    panel._ws("camera/webrtc/candidate", {
      entity_id: entityId,
      session_id: rec.sessionId,
      candidate: typeof cand.toJSON === "function" ? cand.toJSON() : cand,
    }).catch(() => {});
  };

  const lowLatency = (receiver) => {
    try {
      if (receiver && "playoutDelayHint" in receiver) receiver.playoutDelayHint = 0;
    } catch { /* optional browser hint */ }
  };
  const vTrans = pc.addTransceiver("video", { direction: "recvonly" });
  lowLatency(vTrans && vTrans.receiver);
  if (wantAudio) {
    const aTrans = pc.addTransceiver("audio", { direction: "recvonly" });
    lowLatency(aTrans && aTrans.receiver);
  }
  pc.ontrack = (ev) => {
    if (rec.closed) return;
    lowLatency(ev.receiver);
    const incoming = (ev.streams && ev.streams[0] && typeof ev.streams[0].getTracks === "function")
      ? ev.streams[0].getTracks()
      : (ev.track ? [ev.track] : []);
    for (const tr of incoming) {
      if (tr && !rec.stream.getTracks().includes(tr)) rec.stream.addTrack(tr);
    }
    if (!_attachRtcVideo(rec)) syncHaWebRtcVideo(scopedKey, rec.muted);
  };
  pc.onicecandidate = (ev) => {
    if (rec.closed) return;
    if (!ev.candidate) return;
    if (rec.sessionId) sendCand(ev.candidate);
    else if (rec.pendingCand.length < 64) rec.pendingCand.push(ev.candidate);
  };
  pc.oniceconnectionstatechange = () => {
    if (rec.closed) return;
    const st = pc.iceConnectionState;
    if (st === "connected" || st === "completed") markLive();
    else if (st === "failed" && !tryAutoRetry()) {
      emit("error", isZh ? "ICE 连接失败" : "ICE connection failed");
      stopIfActive();
    }
  };
  pc.onconnectionstatechange = () => {
    if (rec.closed) return;
    const st = pc.connectionState;
    if (st === "connected") markLive();
    else if (st === "failed") {
      if (!tryAutoRetry()) {
        emit("error", st);
        stopIfActive();
      }
    } else if (st === "closed") {
      emit("error", st);
      stopIfActive();
    }
  };

  emit("connecting");
  const offer = await pc.createOffer();
    if (rec.closed) return;
    await pc.setLocalDescription(offer);
    if (rec.closed) return;
    const unsub = await panel._hass.connection.subscribeMessage(
      (msg) => {
        if (rec.closed || !msg) return;
        rec.sigChain = rec.sigChain.then(async () => {
          if (rec.closed) return;
          if (msg.type === "session" && msg.session_id) {
            rec.sessionId = msg.session_id;
            while (rec.pendingCand.length) sendCand(rec.pendingCand.shift());
          } else if (msg.type === "answer" && msg.answer) {
            await pc.setRemoteDescription({ type: "answer", sdp: msg.answer });
            rec.remoteReady = true;
            while (rec.pendingRemoteCand.length) {
              const c = rec.pendingRemoteCand.shift();
              if (c && c.candidate) {
                try { await pc.addIceCandidate(c); } catch { /* ignore invalid candidate */ }
              }
            }
            _attachRtcVideo(rec);
          } else if (msg.type === "candidate" && msg.candidate) {
            if (!rec.remoteReady) {
              if (rec.pendingRemoteCand.length < 64) rec.pendingRemoteCand.push(msg.candidate);
            } else if (msg.candidate.candidate) {
              try { await pc.addIceCandidate(msg.candidate); } catch { /* ignore invalid candidate */ }
            }
          } else if (msg.type === "error") {
            emit("error", msg.message || msg.code || "WebRTC failed");
            stopIfActive();
          }
        }).catch((err) => {
          if (rec.closed) return;
          emit("error", (err && err.message) || "WebRTC signaling failed");
          stopIfActive();
        });
      },
      { type: "camera/webrtc/offer", entity_id: entityId, offer: offer.sdp },
    );
    if (rec.closed) { Promise.resolve(unsub?.()).catch(() => {}); return; }
    rec.unsub = unsub;
  } catch (err) {
    emit("error", (err && err.message) || "WebRTC offer failed");
    stopIfActive();
  }
}

