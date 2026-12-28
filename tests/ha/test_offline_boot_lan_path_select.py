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
    assert "p.routable === false || (p.available === false && !p.configured && dev.pinned !== p.name)" in dev_js
