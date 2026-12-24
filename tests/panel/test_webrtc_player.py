"""Regression tests for frontend WebRTC player deferred mount, ICE queueing, zero-RTT/audio upgrade, and re-render survival."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
SHIM = Path(__file__).resolve().parent / "dom_shim.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_webrtc_player_async_render_ice_queue_and_rerender_survival():
    script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const feDir = process.argv[1];
const Dev = await import(pathToFileURL(`${feDir}/device-view.js`).href);
const Eco = await import(pathToFileURL(`${feDir}/ecosystems-view.js`).href);
const VU = await import(pathToFileURL(`${feDir}/view-utils.js`).href);

// Stub MediaStream & RTCPeerConnection
class FakeTrack {
  constructor(kind) { this.kind = kind; this.stopped = false; }
  stop() { this.stopped = true; }
}
class FakeMediaStream {
  constructor(tracks = []) { this._tracks = [...tracks]; }
  getTracks() { return this._tracks; }
  addTrack(t) { this._tracks.push(t); }
}
globalThis.MediaStream = FakeMediaStream;

const peerInstances = [];
class FakeRTCPeerConnection {
  constructor(cfg) {
    this.cfg = cfg;
    this.remoteDescription = null;
    this.addedCandidates = [];
    this.transceivers = [];
    this.connectionState = "new";
    this.iceConnectionState = "new";
    this.closed = false;
    peerInstances.push(this);
  }
  addTransceiver(kind) {
    const r = { playoutDelayHint: -1 };
    this.transceivers.push({ kind, receiver: r });
    return { receiver: r };
  }
  async createOffer() { return { type: "offer", sdp: "v=0\r\nm=video 9\r\n" }; }
  async setLocalDescription(d) { this.localDescription = d; }
  async setRemoteDescription(d) {
    await new Promise((r) => setTimeout(r, 15));
    this.remoteDescription = d;
  }
  async addIceCandidate(c) {
    if (!this.remoteDescription) throw new Error("InvalidStateError: no remoteDescription");
    this.addedCandidates.push(c);
  }
  close() { this.closed = true; }
}
globalThis.RTCPeerConnection = FakeRTCPeerConnection;

function makeVideoEl(eid) {
  return {
    dataset: { rtcEid: eid },
    muted: true,
    autoplay: false,
    playsInline: false,
    disableRemotePlayback: false,
    srcObject: null,
    playCalls: 0,
    play() { this.playCalls++; return Promise.resolve(); },
  };
}

// 1. Test device-view.js async render + zero-RTT get_client_config skip + video-only muted start + early ICE + audio upgrade
let dlgVid = null;
let dlgBadge = { textContent: "正在唤醒并建立 P2P/WebRTC 直通...", hidden: false };
let dlgMuteBtn = { lastChild: { nodeType: 3, nodeValue: "开启声音" } };
let dlgInnerHtml = "initial";
const dlgObj = {
  _lastHtml: "",
  get innerHTML() { return dlgInnerHtml; },
  set innerHTML(v) { dlgInnerHtml = v; },
  contains(el) { return el === dlgMuteBtn; },
  querySelector(sel) {
    if (sel === "#uh-dlg-rtc-video") return dlgVid;
    if (sel === ".mi-cam-badge") return dlgBadge;
    return null;
  },
};
const wsCalls = [];
let subCb = null;
let unsubCount = 0;
const devDraft = {};
const panel = {
  _s: { lazyDraft: { device: devDraft, ecosystems: {} }, eco: {} },
  _dlg: dlgObj,
  _effLang: () => "zh-Hans",
  _entState(e) {
    return (this._hass && this._hass.states && e && e.entity_id && this._hass.states[e.entity_id]) || { state: e?.cur_val != null ? String(e.cur_val) : "unknown", attributes: {} };
  },
  _hass: {
    states: {
      "camera.aqara_g2h_f30a": { state: "idle", attributes: { video_mode: "webrtc_passthrough" } },
    },
    connection: {
      async subscribeMessage(cb, msg) {
        subCb = cb;
        wsCalls.push(msg);
        return () => { unsubCount++; };
      },
    },
  },
  async _ws(type, extra = {}) {
    wsCalls.push({ type, ...extra });
    if (type === "camera/webrtc/get_client_config") return { configuration: { iceServers: [] } };
    return {};
  },
  _render() {
    setTimeout(() => {
      dlgVid = makeVideoEl("camera.aqara_g2h_f30a");
      dlgVid.closest = () => ({ querySelector: () => dlgBadge });
    }, 5);
  },
};

await Dev.handleAction({ fn: "rtc_start", ds: { eid: "camera.aqara_g2h_f30a" }, panel });
assert.equal(devDraft.rtc_eid, "camera.aqara_g2h_f30a");

await new Promise((r) => setTimeout(r, 30));
assert.ok(wsCalls.some((m) => m.type === "camera/webrtc/offer"), "offer must be sent even when video mounts asynchronously");
assert.equal(wsCalls.filter((m) => m.type === "camera/webrtc/get_client_config").length, 0, "local direct camera must skip get_client_config round-trip");
assert.equal(peerInstances.length, 1);
const pc1 = peerInstances[0];
assert.deepEqual(pc1.transceivers.map((t) => t.kind), ["video"], "default muted playback must negotiate video-only (0 ffmpeg)");
assert.equal(pc1.transceivers[0].receiver.playoutDelayHint, 0);
assert.equal(dlgVid.srcObject, null);

// Early candidate before setRemoteDescription resolves
subCb({ type: "session", session_id: "sess1" });
subCb({ type: "answer", answer: "v=0\r\nm=video 9\r\n" });
subCb({ type: "candidate", candidate: { candidate: "candidate:1 1 udp 2130706431 192.0.2.10 50000 typ host", sdpMLineIndex: 0 } });

await new Promise((r) => setTimeout(r, 35));
assert.equal(pc1.addedCandidates.length, 1, "early remote candidate must be queued until setRemoteDescription resolves");

const vt1 = new FakeTrack("video");
pc1.ontrack({ track: vt1, streams: [new FakeMediaStream([vt1])], receiver: pc1.transceivers[0].receiver });
pc1.iceConnectionState = "connected";
pc1.oniceconnectionstatechange();

assert.ok(dlgVid.srcObject, "srcObject attached");
assert.equal(dlgVid.srcObject.getTracks().length, 1);
assert.equal(dlgVid.disableRemotePlayback, true);
assert.equal(dlgBadge.textContent, "");
assert.equal(dlgBadge.hidden, true, "live WebRTC video badge must hide so camera timestamp is unobstructed");
const liveDlgHtml = Dev.renderDeviceDialog({
  dev: {
    did: "video_g2h",
    name: "主卧G2H",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.aqara_g2h_f30a", platform: "camera", primary: true }],
  },
  panel: { ...panel, _devs: [] },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: { ...devDraft, rtc_eid: "camera.aqara_g2h_f30a", rtc_state: "live" },
});
assert.ok(liveDlgHtml.includes('<span class="mi-cam-badge" hidden></span>'), "live dialog markup must keep badge hidden");
assert.ok(!liveDlgHtml.includes("WebRTC 原画直通"), "live dialog markup must not render top-left overlay text");
const firstStream = dlgVid.srcObject;

// Simulate a background panel re-render replacing <video> DOM element
const newDlgVid = makeVideoEl("camera.aqara_g2h_f30a");
dlgVid = newDlgVid;
Dev.renderDeviceDialog({
  dev: {
    did: "video_g2h",
    name: "主卧G2H",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.aqara_g2h_f30a", platform: "camera", primary: true }],
  },
  panel: { ...panel, _devs: [] },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: devDraft,
});
await new Promise((r) => setTimeout(r, 15));
assert.equal(newDlgVid.srcObject, firstStream, "re-render must reattach existing live MediaStream without dropping video");

// Unmute upgrades seamlessly to video+audio while keeping firstStream visible until new tracks arrive
await Dev.handleAction({ fn: "rtc_mute", el: dlgMuteBtn, ds: { eid: "camera.aqara_g2h_f30a" }, panel });
assert.equal(pc1.closed, true, "old video-only peer closed");
assert.equal(newDlgVid.srcObject, firstStream, "previous stream kept visible during upgrade");
assert.equal(dlgMuteBtn.lastChild.nodeValue, "静音");
await new Promise((r) => setTimeout(r, 20));
assert.equal(peerInstances.length, 2, "unmute must negotiate a video+audio peer");
const pc2 = peerInstances[1];
assert.deepEqual(pc2.transceivers.map((t) => t.kind), ["video", "audio"]);

const vt2 = new FakeTrack("video");
const at2 = new FakeTrack("audio");
pc2.ontrack({ track: vt2, streams: [new FakeMediaStream([vt2, at2])], receiver: pc2.transceivers[0].receiver });
assert.equal(vt1.stopped, true, "old stream stopped once new video+audio stream attaches");
assert.equal(newDlgVid.srcObject.getTracks().length, 2);

// Mute again downgrades back to video-only to reclaim audio resources
await Dev.handleAction({ fn: "rtc_mute", el: dlgMuteBtn, ds: { eid: "camera.aqara_g2h_f30a" }, panel });
assert.equal(pc2.closed, true);
assert.equal(dlgMuteBtn.lastChild.nodeValue, "开启声音");
await new Promise((r) => setTimeout(r, 20));
assert.equal(peerInstances.length, 3);
const pc3 = peerInstances[2];
assert.deepEqual(pc3.transceivers.map((t) => t.kind), ["video"], "re-muting downgrades back to video-only");

// Stop cleanly closes peer and tracks
await Dev.handleAction({ fn: "rtc_stop", ds: { eid: "camera.aqara_g2h_f30a" }, panel });
assert.equal(pc3.closed, true);
assert.equal(vt2.stopped, true);
assert.equal(at2.stopped, true);
assert.equal(unsubCount, 3);

// 2. Test ecosystems-view.js async render (vid mounts after _render)
let ecoVid = null;
const ecoPill = { textContent: "", hidden: false, style: {} };
const ecoPanel = {
  _s: {
    lazyDraft: panel._s.lazyDraft,
    eco: { video: { sources: [{ id: "g2h_1", kind: "g2h_ram", name: "主卧G2H", entity_id: "camera.aqara_g2h_f30a", host: "10.0.0.76", port: 554 }], engine: {}, xiaomi_auth: {} }, cameras: [] },
  },
  shadowRoot: {
    querySelector(sel) {
      if (sel === "#uh-eco-rtc-video") return ecoVid;
      return null;
    },
  },
  _effLang: () => "zh-Hans",
  _hass: panel._hass,
  _ws: panel._ws,
  _render() {
    setTimeout(() => {
      ecoVid = makeVideoEl("camera.aqara_g2h_f30a");
      ecoVid.parentElement = { querySelector: () => ecoPill };
    }, 5);
  },
};
await Eco.handleAction({ fn: "vid_rtc_start", ds: { eid: "camera.aqara_g2h_f30a" }, panel: ecoPanel });
await new Promise((r) => setTimeout(r, 30));
assert.equal(peerInstances.length, 4, "ecosystems-view must launch WebRTC even when video mounts asynchronously");
assert.deepEqual(peerInstances[3].transceivers.map((t) => t.kind), ["video"]);

// 3. Camera power button checks CameraEntityFeature.ON_OFF (bit 1, not bit 2)
const camStageHtml = Dev.renderDeviceDialog({
  dev: {
    did: "video_kitchen",
    name: "厨房摄像头",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.chu_fang_she_xiang_tou", platform: "camera", primary: true }],
  },
  panel: {
    ...panel,
    _devs: [],
    _hass: {
      ...panel._hass,
      states: { "camera.chu_fang_she_xiang_tou": { state: "idle", attributes: { supported_features: 2 } } },
    },
  },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: {},
});
assert.ok(!camStageHtml.includes('data-svc="turn_off"'), "STREAM-only camera (sf=2) must not render turn_off power button");

const camOnOffHtml = Dev.renderDeviceDialog({
  dev: {
    did: "cam_pwr",
    name: "可开关摄像头",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.pwr_cam", platform: "camera", primary: true }],
  },
  panel: {
    ...panel,
    _devs: [],
    _hass: {
      ...panel._hass,
      states: { "camera.pwr_cam": { state: "idle", attributes: { supported_features: 3 } } },
    },
  },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: {},
});
assert.ok(camOnOffHtml.includes('data-svc="turn_off"'), "ON_OFF camera (sf&1) must render power button");

// 4. Opening native More-Info stops inline dialog/ecosystem camera WebRTC stream cleanly
devDraft.rtc_eid = "camera.aqara_g2h_f30a";
devDraft.rtc_state = "live";
const moreInfoEvents = [];
panel.dispatchEvent = (ev) => moreInfoEvents.push(ev);
await Dev.handleAction({ fn: "more_info", ds: { eid: "camera.aqara_g2h_f30a" }, panel });
assert.equal(devDraft.rtc_eid, "", "more_info on camera must release inline dlg WebRTC stream");
assert.equal(moreInfoEvents.length, 1);

ecoPanel._s.lazyDraft.ecosystems.eco_rtc_eid = "camera.aqara_g2h_f30a";
ecoPanel.dispatchEvent = (ev) => moreInfoEvents.push(ev);
await Eco.handleAction({ fn: "open_entity", ds: { eid: "camera.aqara_g2h_f30a" }, panel: ecoPanel });
assert.equal(ecoPanel._s.lazyDraft.ecosystems.eco_rtc_eid, "", "open_entity on camera must release inline eco WebRTC stream");
assert.equal(moreInfoEvents.length, 2);

// 5. Switching from cam_a to cam_b closes previous RTCPeerConnection and leaves only 1 open peer
const peersBeforeSwitch = peerInstances.length;
await Eco.handleAction({ fn: "vid_rtc_start", ds: { eid: "camera.cam_a" }, panel: ecoPanel });
await new Promise((r) => setTimeout(r, 20));
const peerA = peerInstances[peersBeforeSwitch];
assert.equal(peerA.closed, false, "cam_a peer active");
await Eco.handleAction({ fn: "vid_rtc_start", ds: { eid: "camera.cam_b" }, panel: ecoPanel });
assert.equal(peerA.closed, true, "switching to cam_b must close cam_a RTCPeerConnection");
await new Promise((r) => setTimeout(r, 20));
assert.equal(peerInstances.filter((p) => !p.closed).length, 1, "only 1 active WebRTC peer remains after camera switch");

// 6. Multi-lens camera secondary stream mounts <video data-rtc-eid="camera.duo_sub">
const duoHtml = Eco.renderEcosystems({
  data: {
    video: { enabled: true, engine: {}, xiaomi_auth: {}, sources: [] },
    cameras: [{
      id: "cam_duo",
      name: "Reolink Duo",
      domain: "reolink",
      entity_id: "camera.duo_main",
      state: "idle",
      streams: [
        { entity_id: "camera.duo_main", name: "Main", domain: "camera", state: "idle" },
        { entity_id: "camera.duo_sub", name: "Sub", domain: "camera", state: "idle" },
      ],
      entities: [],
    }],
    appliances: [],
    counts: { esphome: 0, esphome_connected: 0, appliances: 0, ble: 0, cameras: 1 },
  },
  busy: new Set(),
  esc: (v) => String(v ?? ""),
  icon: () => "<svg/>",
  lang: "en",
  draft: { eco_rtc_eid: "camera.duo_sub", eco_rtc_st: "connecting" },
});
assert.match(duoHtml, /id="uh-eco-rtc-video"[^>]*data-rtc-eid="camera\.duo_sub"/, "secondary stream selection must mount <video> element");

// 7. Home Connect SingleKey login link opens popup and renders clickable link
const openedPopups = [];
const prevOpen = globalThis.open;
globalThis.open = (url, target) => {
  const rec = { initial: url, target, closed: false, opener: "panel", navigated: "", close() { this.closed = true; }, location: { replace(u) { rec.navigated = u; } } };
  openedPopups.push(rec);
  return rec;
};
const hcPanel = {
  _s: {
    eco: { lan_brands: {}, appliances: [], cameras: [], counts: { appliances: 0, cameras: 0 } },
    lazyDraft: { ecosystems: { hc_region: "cn" } },
  },
  _busy: new Set(),
  _effLang: () => "zh-Hans",
  _render: () => {},
  _ws: async () => ({
    ok: true,
    region: "CN",
    authorize_url: "https://api.home-connect.cn/security/oauth/authorize?client_id=test",
    state: "st_1",
  }),
};
await Eco.handleAction({ fn: "hc_oauth_start", panel: hcPanel, WS: { ECOSYSTEM_ACTION: "unihome/ecosystem_action" } });
globalThis.open = prevOpen;
assert.equal(openedPopups.length, 1);
assert.equal(openedPopups[0].navigated, "https://api.home-connect.cn/security/oauth/authorize?client_id=test");
assert.equal(hcPanel._s.lazyDraft.ecosystems.hc_oauth_url, "https://api.home-connect.cn/security/oauth/authorize?client_id=test");
const hcHtml = Eco.renderEcosystems({
  data: { appliances: [], appliances_sources: {}, lan_brands: {}, counts: { appliances: 0, cameras: 0 } },
  busy: new Set(),
  esc: (v) => String(v ?? ""),
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: hcPanel._s.lazyDraft.ecosystems,
});
assert.match(hcHtml, /<a class="btn sm pri" href="https:\/\/api\.home-connect\.cn\/security\/oauth\/authorize\?client_id=test"/);

// 8. Pre-offer cancellation stops startHaWebRtc cleanly before RTCPeerConnection is created
const peersBeforeAbort = peerInstances.length;
const preVid = makeVideoEl("camera.cloud_cam_abort");
let resolveCfg;
const prePanel = {
  _hass: { connection: { subscribeMessage: async () => () => {} }, states: { "camera.cloud_cam_abort": { state: "idle", attributes: {} } } },
  _ws: () => new Promise((res) => { resolveCfg = res; }),
};
const preStartProm = VU.startHaWebRtc(prePanel, "camera.cloud_cam_abort", () => preVid, () => {}, "pre_abort_key");
VU.stopHaWebRtc("pre_abort_key");
resolveCfg({ configuration: { iceServers: [] } });
await preStartProm;
assert.equal(peerInstances.length, peersBeforeAbort, "stopping during get_client_config must abort peer creation");

// 9. xiaomi_p2p_webrtc skips get_client_config WS RTT & passes empty iceServers
const p2pWsCalls = [];
const p2pVid = makeVideoEl("camera.xiaomi_cw500");
const p2pPanel = {
  _hass: {
    connection: { subscribeMessage: async () => () => {} },
    states: { "camera.xiaomi_cw500": { state: "idle", attributes: { video_mode: "xiaomi_p2p_webrtc" } } },
  },
  async _ws(type, extra = {}) {
    p2pWsCalls.push({ type, ...extra });
    return { configuration: { iceServers: [{ urls: ["stun" + ":192.0.2.1"] }] } };
  },
};
await VU.startHaWebRtc(p2pPanel, "camera.xiaomi_cw500", () => p2pVid, () => {}, "p2p_direct_key");
assert.equal(p2pWsCalls.filter((c) => c.type === "camera/webrtc/get_client_config").length, 0, "xiaomi_p2p_webrtc must skip get_client_config");
assert.deepEqual(peerInstances[peerInstances.length - 1].cfg, { iceServers: [] });
VU.stopHaWebRtc("p2p_direct_key");

// 10. _sanitizeLanRtcConfig strips STUN-only iceServers on LAN hosts while preserving TURN and remote STUN
const prevLoc = globalThis.location;
const stunU = "stun" + ":192.0.2.10";
const turnU = "turn" + ":192.0.2.20";
try {
  globalThis.location = { hostname: "192.168.31.10" };
  const lanPanel = {
    _hass: {
      connection: { subscribeMessage: async () => () => {} },
      states: {
        "camera.lan_stun_only": { state: "idle", attributes: {} },
        "camera.lan_with_turn": { state: "idle", attributes: {} },
        "camera.wan_stun_only": { state: "idle", attributes: {} },
      },
    },
    async _ws(type, extra = {}) {
      if (type === "camera/webrtc/get_client_config") {
        if (extra.entity_id === "camera.lan_with_turn") {
          return { configuration: { iceServers: [{ urls: [stunU] }, { urls: [turnU] }] } };
        }
        return { configuration: { iceServers: [{ urls: [stunU] }] } };
      }
      return {};
    },
  };
  await VU.startHaWebRtc(lanPanel, "camera.lan_stun_only", () => makeVideoEl("camera.lan_stun_only"), () => {}, "lan_stun_key");
  assert.deepEqual(peerInstances[peerInstances.length - 1].cfg, { iceServers: [] }, "LAN host must strip STUN-only config");
  VU.stopHaWebRtc("lan_stun_key");

  await VU.startHaWebRtc(lanPanel, "camera.lan_with_turn", () => makeVideoEl("camera.lan_with_turn"), () => {}, "lan_turn_key");
  assert.equal(peerInstances[peerInstances.length - 1].cfg.iceServers.length, 2, "LAN host must preserve TURN config");
  VU.stopHaWebRtc("lan_turn_key");

  globalThis.location = { hostname: "ha-remote-host" };
  await VU.startHaWebRtc(lanPanel, "camera.wan_stun_only", () => makeVideoEl("camera.wan_stun_only"), () => {}, "wan_stun_key");
  assert.equal(peerInstances[peerInstances.length - 1].cfg.iceServers.length, 1, "Remote host must keep STUN config");
  VU.stopHaWebRtc("wan_stun_key");
} finally {
  globalThis.location = prevLoc;
}

// 11. Live dialog <video> omits uncached poster URL unless draft.cam_ts was explicitly fetched, and onloadedmetadata marks live immediately
const camPosterStates = {
  "camera.poster_test": { state: "idle", attributes: { access_token: "abcdef1234567890" } },
};
const noPosterLiveHtml = Dev.renderDeviceDialog({
  dev: {
    did: "video_poster",
    name: "门厅摄像头",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.poster_test", platform: "camera", primary: true }],
  },
  panel: { ...panel, _devs: [], _hass: { ...panel._hass, states: camPosterStates } },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: { rtc_eid: "camera.poster_test", rtc_state: "connecting" },
});
assert.ok(!noPosterLiveHtml.includes("poster="), "live <video> without explicit cam_ts must omit poster to abort slow cold snapshot");

const explicitPosterLiveHtml = Dev.renderDeviceDialog({
  dev: {
    did: "video_poster",
    name: "门厅摄像头",
    online: true,
    entities: [{ key: "cam", entity_id: "camera.poster_test", platform: "camera", primary: true }],
  },
  panel: { ...panel, _devs: [], _hass: { ...panel._hass, states: camPosterStates } },
  icon: () => "<svg/>",
  lang: "zh-Hans",
  draft: { rtc_eid: "camera.poster_test", rtc_state: "connecting", cam_ts: 1735000000 },
});
assert.ok(explicitPosterLiveHtml.includes('poster="/api/camera_proxy/camera.poster_test'), "explicit cam_ts must retain poster on live <video>");

const metaVid = makeVideoEl("camera.aqara_g2h_f30a");
const metaStates = [];
await VU.startHaWebRtc(panel, "camera.aqara_g2h_f30a", () => metaVid, (st) => metaStates.push(st), "meta_live_key");
assert.equal(typeof metaVid.onloadedmetadata, "function");
metaVid.onloadedmetadata();
assert.ok(metaStates.includes("live"), "onloadedmetadata must transition stream to live without waiting for iceConnectionState");
assert.ok(metaVid.playCalls >= 1, "onloadedmetadata must trigger immediate video.play()");
VU.stopHaWebRtc("meta_live_key");
assert.equal(metaVid.onloadedmetadata, null, "stopHaWebRtc must clear onloadedmetadata handler");

VU.stopAllHaWebRtc("eco:");
console.log(JSON.stringify({ ok: true }));
"""
    r = subprocess.run(
        ["node", "--import", str(SHIM), "--input-type=module", "-e", script, str(FE)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert json.loads(r.stdout.strip().splitlines()[-1]) == {"ok": True}
