"""Regression tests for powered-off Wi-Fi appliances across HA / UniHome restarts.

Covers the forum-reported failure chain:
1. Wi-Fi appliance (e.g. ``xiaomi.fan.p45``) is powered off when HA / UniHome restarts.
2. ``central_mips`` times out on ``proxy/getDevList`` and seeds devices from cloud at ~1.6 ms ping RTT,
   while ``miio_lan`` fails its cold-boot probe.
3. ``_device_route_state`` must keep configured ``miio_lan`` visible and selectable in ``paths``
   (``configured: True``), preserve saved ``miio_lan`` pins across restart via ``pending_pins``,
   keep unconfirmed cloud-seeded ``central_mips`` in ``is_standby_for`` behind live ``miio_lan``,
   demote phantom ``central_mips`` reachability on RPC timeout/offline/unsupported errors,
   and wake ``miio_lan`` immediately on first ``Hub.set_props`` / ``ws_path_set`` once powered on.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome.runtime import UniHomeRuntime
from custom_components.unihome.ws.panel import ws_path_set
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router.router import TransportRouter
from unihome.transports.base import AmbiguousTransportError, NotSupported, TransportError
from unihome.transports.central_mips.transport import CentralMipsTransport
from unihome.transports.miio_lan.transport import MiioLanTransport

FAKE_TOKEN = "a" * 32
FAN_DID = "824346164"


class _WsConn:
    def __init__(self) -> None:
        self.results: list[tuple[int, Any]] = []
        self.errors: list[tuple[int, str, str]] = []

    def send_result(self, mid: int, payload: Any = None) -> None:
        self.results.append((mid, payload))

    def send_error(self, mid: int, code: str, msg: str) -> None:
        self.errors.append((mid, code, msg))


def _make_seeded_central(bus: EventBus, fan: DeviceInfo) -> CentralMipsTransport:
    cm = CentralMipsTransport(
        bus,
        {"host": "127.0.0.1", "port": 18883},
        seed_devices=lambda: [fan],
    )
    cm._mqtt = SimpleNamespace(connected=True, disconnect=AsyncMock())  # type: ignore[assignment]
    cm.state = "connected"
    cm.health.connected = True
    cm.health.rtt_ms_ewma = 1.6
    cm._devices = cm._seed_from_cloud()
    cm._devlist_known = False
    cm._seeded_fallback_active = True
    return cm


@pytest.mark.asyncio
async def test_powered_off_wifi_fan_keeps_miio_lan_selectable_and_preserves_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    fan = DeviceInfo(
        did=FAN_DID,
        model="xiaomi.fan.p45",
        name="小米智能直流变频塔扇2",
        ip="192.0.2.167",
        token=FAKE_TOKEN,
        protocol="wifi",
        online=True,
    )
    miio = MiioLanTransport(bus, [fan], bind_host="127.0.0.1", subscribe=True, timeout=0.05, retries=0)
    monkeypatch.setattr(miio, "_start_keepalive", lambda *_a, **_kw: None)
    await miio.start()
    try:
        # Simulate cold boot while appliance power is switched off.
        dev = miio._devs[FAN_DID]
        dev.online = False
        assert miio.can_reach(FAN_DID) is False
        assert miio.has_configured_device(FAN_DID) is True

        cm = _make_seeded_central(bus, fan)
        assert cm.can_reach(FAN_DID) is True
        assert cm.is_standby_for(FAN_DID) is True

        router = TransportRouter([miio, cm], bus)
        hub = Hub(bus, router, validate=False)
        hub.start()
        hub.merge_devices(TransportKind.CLOUD_HTTP, [fan])

        entry = SimpleNamespace(
            entry_id="e1",
            data={"mode": "cloud"},
            options={"pins": {FAN_DID: "miio_lan"}},
            runtime_data=None,
        )
        hass = SimpleNamespace(
            config=SimpleNamespace(language="zh-Hant"),
            config_entries=SimpleNamespace(
                async_update_entry=lambda ent, *, options=None: setattr(ent, "options", options or ent.options),
                async_entries=lambda *_a: [entry],
            ),
            data={"unihome": {"e1": None}},
        )
        rt = UniHomeRuntime.__new__(UniHomeRuntime)
        rt.hass = hass
        rt.entry = entry
        rt.stack = SimpleNamespace(transports=[miio, cm], router=router, ble=None)
        rt.hub = hub
        rt.pins = {}
        rt.pending_pins = {}
        rt.applied_options = {}
        rt.excluded = set()
        rt.option = lambda k, default=None: entry.options.get(k, default)
        spawned: list[Any] = []

        def _spawn(coro: Any) -> None:
            spawned.append(coro)
            coro.close()

        rt._spawn = _spawn
        entry.runtime_data = rt
        hass.data["unihome"]["e1"] = rt

        # 1. Saved miio_lan pin stays in pending_pins while power is off, AND UI preserves pinned="miio_lan"
        #    with miio_lan present in paths (configured=True, available=False, no borrowed hub RTT).
        rt.apply_pins()
        assert rt.pins == {}
        assert rt.pending_pins == {FAN_DID: "miio_lan"}

        state_row, _ = rt._device_route_state(FAN_DID, hub.device(FAN_DID), _skip_ha_merge=True)
        by_name = {p["name"]: p for p in state_row["paths"]}
        assert "miio_lan" in by_name
        assert "central_mips" in by_name
        assert by_name["miio_lan"]["available"] is False
        assert by_name["miio_lan"]["configured"] is True
        assert by_name["miio_lan"]["p50_ms"] is None
        assert state_row["pinned"] == "miio_lan"

        # 2. Even if unpinned initially, user can select & pin miio_lan via ws_path_set while powered off,
        #    which triggers an immediate background wake probe.
        entry.options["pins"] = {}
        rt.apply_pins()
        assert rt.pending_pins == {}
        unpinned_row, _ = rt._device_route_state(FAN_DID, hub.device(FAN_DID), _skip_ha_merge=True)
        assert "miio_lan" in {p["name"] for p in unpinned_row["paths"]}

        conn = _WsConn()
        ws_path_set.__wrapped__(hass, conn, {"id": 11, "did": FAN_DID, "path": "miio_lan"})
        assert conn.errors == []
        assert conn.results == [(11, {"did": FAN_DID, "path": "miio_lan"})]
        assert rt.pending_pins == {FAN_DID: "miio_lan"}
        assert len(spawned) == 1
    finally:
        await miio.stop()


@pytest.mark.asyncio
async def test_cloud_seeded_central_mips_yields_to_miio_lan_and_demotes_on_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    fan = DeviceInfo(
        did=FAN_DID,
        model="xiaomi.fan.p45",
        name="小米智能直流变频塔扇2",
        ip="192.0.2.167",
        token=FAKE_TOKEN,
        protocol="wifi",
        online=True,
    )
    miio = MiioLanTransport(bus, [fan], bind_host="127.0.0.1", subscribe=True, timeout=0.05, retries=0)
    monkeypatch.setattr(miio, "_start_keepalive", lambda *_a, **_kw: None)
    await miio.start()
    try:
        dev = miio._devs[FAN_DID]
        dev.online = False

        cm = _make_seeded_central(bus, fan)
        router = TransportRouter([miio, cm], bus)
        hub = Hub(bus, router, validate=False)
        hub.start()
        hub.merge_devices(TransportKind.CLOUD_HTTP, [fan])

        # Case A: Appliance turns on right before user clicks Turn On in HA -> Hub wakes miio_lan
        # immediately, and miio_lan (13 ms) beats unconfirmed cloud-seeded central_mips (1.6 ms)!
        async def _wake_now(did: str, *, timeout: float = 1.5, attempts: int = 2) -> bool:
            assert did == FAN_DID
            miio._rtt(0.013, dev)
            dev.last_seen = 100.0
            miio._mark(dev, True)
            return True

        miio_writes: list[list[PropValue]] = []

        async def _miio_set(vals: list[PropValue]) -> list[PropValue]:
            miio_writes.append(list(vals))
            return [PropValue(v.key, v.value, 0, source=TransportKind.MIIO_LAN) for v in vals]

        monkeypatch.setattr(miio, "probe_device_now", _wake_now)
        monkeypatch.setattr(miio, "set_props", _miio_set)

        res = await hub.set_props(FAN_DID, {(2, 1): True})
        assert len(miio_writes) == 1
        assert res[0].code == 0
        assert res[0].source is TransportKind.MIIO_LAN

        snap = router.snapshot([FAN_DID])[FAN_DID]
        assert snap["path"] == "miio_lan"

        # Case B: If central_mips is invoked while appliance is still powered off and times out,
        # unconfirmed cloud-seeded central_mips immediately marks it offline (can_reach -> False).
        async def _timeout_req(*_a: Any, **_kw: Any) -> Any:
            raise AmbiguousTransportError("proxy/set timed out") from TimeoutError("wire timeout")

        monkeypatch.setattr(cm, "_request", _timeout_req)
        with pytest.raises(AmbiguousTransportError):
            await cm.set_props([PropValue(PropKey(FAN_DID, 2, 1), True)])
        assert cm.can_reach(FAN_DID) is False

        # Re-seed and verify get_props timeout also demotes unconfirmed cloud-seeded entry.
        cm._devices = cm._seed_from_cloud()
        assert cm.can_reach(FAN_DID) is True
        with pytest.raises(TransportError):
            await cm.get_props([PropKey(FAN_DID, 2, 1)])
        assert cm.can_reach(FAN_DID) is False

        # Re-seed and verify -4004 unsupported code clears specV2Access on unconfirmed seeded entry.
        cm._devices = cm._seed_from_cloud()
        assert cm.can_reach(FAN_DID) is True

        async def _unsupported_req(*_a: Any, **_kw: Any) -> Any:
            return {"result": [{"did": FAN_DID, "siid": 2, "piid": 1, "code": -4004}]}

        monkeypatch.setattr(cm, "_request", _unsupported_req)
        with pytest.raises(NotSupported):
            await cm.get_props([PropKey(FAN_DID, 2, 1)])
        assert cm.can_reach(FAN_DID) is False
        assert topics.AVAILABILITY is not None
    finally:
        hub.stop()
        await miio.stop()


def test_frontend_pathset_allows_configured_offline_lan_selection() -> None:
    fe_dir = Path(__file__).resolve().parents[2] / "custom_components" / "unihome" / "frontend"
    panel_js = (fe_dir / "unihome-panel.js").read_text(encoding="utf-8")
    dev_js = (fe_dir / "device-view.js").read_text(encoding="utf-8")
    assert "p.routable===!1||(p.available===!1&&!p.configured&&d.pinned!==p.name)" in panel_js
    assert "d.pinned===d.path?` · ${t.path_pinned}`" in panel_js
    assert "p.routable === false || (p.available === false && !p.configured && dev.pinned !== p.name)" in dev_js


@pytest.mark.asyncio
async def test_real_devlist_central_mips_wifi_standby_and_demotion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even when requestDevList succeeded (_devlist_known=True), unconfirmed top-level Wi-Fi appliances
    yield auto-routing to live miio_lan and immediately demote stale online/specV2Access on failure."""
    bus = EventBus()
    fan = DeviceInfo(
        did=FAN_DID,
        model="xiaomi.fan.p45",
        name="小米智能直流变频塔扇2",
        ip="192.0.2.167",
        token=FAKE_TOKEN,
        protocol="wifi",
        online=True,
        extra={"specV2Access": True, "pushAvailable": True},
    )
    zigbee_sub = DeviceInfo(
        did="lumi.158d0001",
        model="lumi.switch.b1lacn02",
        parent_did="central.gw1",
        protocol="zigbee",
        online=True,
        extra={"specV2Access": True, "pushAvailable": True},
    )
    cm = CentralMipsTransport(bus, {"host": "127.0.0.1", "port": 18883})
    cm._mqtt = SimpleNamespace(connected=True, disconnect=AsyncMock())  # type: ignore[assignment]
    cm.state = "connected"
    cm.health.connected = True
    cm.health.rtt_ms_ewma = 1.6
    cm._apply_devices({fan.did: fan, zigbee_sub.did: zigbee_sub}, publish=False)
    assert cm._devlist_known is True
    assert cm._seeded_fallback_active is False

    # Zigbee child subdevice is NOT standby, whereas unconfirmed top-level Wi-Fi fan IS standby.
    assert cm.is_standby_for(zigbee_sub.did) is False
    assert cm.is_standby_for(FAN_DID) is True

    miio = MiioLanTransport(bus, [fan], bind_host="127.0.0.1", subscribe=True, timeout=0.05, retries=0)
    monkeypatch.setattr(miio, "_start_keepalive", lambda *_a, **_kw: None)
    await miio.start()
    try:
        dev = miio._devs[FAN_DID]
        miio._rtt(0.013, dev)
        dev.last_seen = 100.0
        miio._mark(dev, True)

        router = TransportRouter([cm, miio], bus)
        snap = router.snapshot([FAN_DID, zigbee_sub.did])
        # Direct miio_lan (13 ms) automatically beats unconfirmed Central Hub MQTT EWMA (1.6 ms) for Wi-Fi fan!
        assert snap[FAN_DID]["path"] == "miio_lan"
        assert snap[zigbee_sub.did]["path"] == "central_mips"

        # If miio_lan goes offline (fan unplugged) and Central Hub times out, stale Wi-Fi online=True clears immediately.
        dev.online = False

        async def _hub_timeout(*_a: Any, **_kw: Any) -> Any:
            return {"error": {"code": -10006, "message": "hub timeout"}}

        monkeypatch.setattr(cm, "_request", _hub_timeout)
        with pytest.raises(TransportError):
            await cm.get_props([PropKey(FAN_DID, 2, 1)])
        assert cm.can_reach(FAN_DID) is False
    finally:
        await miio.stop()


@pytest.mark.asyncio
async def test_wave2_and_wave3_memory_singleflight_and_antiflap_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Wave-2/3 memory, singleflight UDP wake, central anti-flapping, BLE ring wrap, and WebRTC unsub."""
    import asyncio as _aio
    from custom_components.unihome.__init__ import _preload_assist_pipeline
    from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
    from custom_components.unihome.runtime import _spec_loader_of
    from custom_components.unihome.video.go2rtc import _FallbackGo2RtcWsClient
    import custom_components.unihome.video as vid_mod
    from unihome.ble.adapter import BleAdapter
    from unihome.stack import Stack

    # 1. _spec_loader_of resolves hub.specs or stack.providers.spec_loader.
    trimmed: list[str] = []
    fake_loader = SimpleNamespace(trim_caches=lambda: trimmed.append("trimmed"))
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hub = SimpleNamespace(specs=None)
    rt.stack = SimpleNamespace(providers=SimpleNamespace(spec_loader=fake_loader))
    rt.manager = None
    assert _spec_loader_of(rt) is fake_loader
    rt.trim_runtime_caches()
    assert trimmed == ["trimmed"]

    # 2. Lazy VideoManager auto-starts on first rt.video access after rt._started_at > 0.
    rt_vid = UniHomeRuntime.__new__(UniHomeRuntime)
    rt_vid.hass = SimpleNamespace(data={})
    rt_vid.entry = SimpleNamespace(entry_id="e_vid", data={}, options={"video": {"enabled": True}})
    rt_vid._pending_switch_adder = None
    rt_vid._started_at = 123.0
    rt_vid._stopped = False
    rt_vid.option = lambda k, default=None: rt_vid.entry.options.get(k, default)
    started_calls: list[str] = []

    class _FakeVidMgr:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def start(self) -> None:
            started_calls.append("start")

    monkeypatch.setattr(vid_mod, "VideoManager", _FakeVidMgr)
    assert rt_vid.attached_video is None
    assert isinstance(rt_vid.video, _FakeVidMgr)
    assert started_calls == ["start"]

    # 3. Stack._needs_ble_templates_preload & _preload_assist_pipeline guards.
    st = Stack.__new__(Stack)
    st.ble_source = None
    st.transports = []
    wifi_dev = DeviceInfo(did=FAN_DID, model="xiaomi.fan.p45", protocol="wifi")
    st.providers = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [wifi_dev]))
    assert st._needs_ble_templates_preload() is False
    ble_dev = DeviceInfo(did="blt.3.abc123", model="miaomiaoce.sensor_ht.t2", protocol="ble")
    st.providers = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [wifi_dev, ble_dev]))
    assert st._needs_ble_templates_preload() is True
    await _preload_assist_pipeline(SimpleNamespace(config=SimpleNamespace(components={"http"})))  # type: ignore[arg-type]

    # 4. CentralMipsTransport demoted Wi-Fi anti-flapping across stale getDevList + deduplicated AvailEvent(False).
    bus = EventBus()
    avail_events: list[tuple[str, bool]] = []
    bus.subscribe(topics.AVAILABILITY, lambda ev: avail_events.append((ev[0], ev[1])))
    cm = CentralMipsTransport(bus, {"host": "127.0.0.1", "port": 18883})
    cm._mqtt = SimpleNamespace(connected=True, disconnect=AsyncMock())  # type: ignore[assignment]
    cm.state = "connected"
    cm.health.connected = True
    fan_on = DeviceInfo(
        did=FAN_DID,
        model="xiaomi.fan.p45",
        protocol="wifi",
        online=True,
        extra={"specV2Access": True, "pushAvailable": True},
    )
    cm._apply_devices({FAN_DID: fan_on}, publish=True)
    avail_events.clear()
    cm._demote_unreachable_dids([FAN_DID])
    assert avail_events == [(FAN_DID, False)]
    cm._demote_unreachable_dids([FAN_DID])
    assert avail_events == [(FAN_DID, False)]
    stale_refresh = DeviceInfo(
        did=FAN_DID,
        model="xiaomi.fan.p45",
        protocol="wifi",
        online=True,
        extra={"specV2Access": True, "pushAvailable": True},
    )
    cm._apply_devices({FAN_DID: stale_refresh}, publish=True)
    assert cm.can_reach(FAN_DID) is False
    assert cm.is_device_confirmed_online(FAN_DID) is False
    assert avail_events == [(FAN_DID, False)]
    cm._mark_confirmed_online(FAN_DID, emit=True)
    assert cm.can_reach(FAN_DID) is True
    assert avail_events[-1] == (FAN_DID, True)

    # 5. MiioLanTransport.probe_device_now singleflight coalescing prevents concurrent UDP probe storms.
    miio = MiioLanTransport(
        bus,
        [DeviceInfo(did=FAN_DID, model="xiaomi.fan.p45", ip="192.0.2.167", token=FAKE_TOKEN, protocol="wifi")],
        bind_host="127.0.0.1",
        timeout=0.05,
        retries=0,
    )
    miio._udp = SimpleNamespace(close=lambda: None)  # type: ignore[assignment]
    miio.add_device(DeviceInfo(did=FAN_DID, model="xiaomi.fan.p45", ip="192.0.2.167", token=FAKE_TOKEN, protocol="wifi"))
    probe_calls = 0

    async def _fake_wait_probe(_dev: Any, _tmo: float) -> float | None:
        nonlocal probe_calls
        probe_calls += 1
        await _aio.sleep(0.03)
        return 0.012

    monkeypatch.setattr(miio, "_wait_probe_wake", _fake_wait_probe)
    results = await _aio.gather(*(miio.probe_device_now(FAN_DID, timeout=0.4, attempts=2) for _ in range(8)))
    assert results == [True] * 8
    assert probe_calls == 1
    assert miio._inflight_probes == {}

    # 6. BleAdapter._proxy_num ring wrap past 65,534 advances cursor & pops evicted keys.
    adap = BleAdapter.__new__(BleAdapter)
    adap._proxy_id_cursor = 0
    adap._proxy_id_rev = ["", *[f"p{i}" for i in range(1, 65535)]]
    adap._proxy_id_map = {f"p{i}": i for i in range(1, 65535)}
    assert len(adap._proxy_id_rev) == 65535
    assert adap._proxy_num("new_a") == 1
    assert adap._proxy_num("new_b") == 2
    assert "p1" not in adap._proxy_id_map
    assert "p2" not in adap._proxy_id_map
    assert len(adap._proxy_id_map) == 65534

    # 7. _FallbackGo2RtcWsClient.subscribe returns working unsub & SgccHub._trim_stat_points bounds segments.
    fb_ws = _FallbackGo2RtcWsClient(None, "unix", source="cam1")  # type: ignore[arg-type]
    unsub = fb_ws.subscribe(lambda _m: None)
    assert fb_ws._cb is not None
    unsub()
    assert fb_ws._cb is None
    segs = {f"2025-{i:04d}": "seg" for i in range(500)}
    SgccHub._trim_stat_points(segs, limit=450)
    assert len(segs) == 450

