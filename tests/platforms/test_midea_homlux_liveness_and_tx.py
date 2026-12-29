"""Regression: HomLux BLE liveness gating and ESPHome TX dispatch failure handling."""
from __future__ import annotations

from typing import Any

import pytest

from unihome.core.bus import AVAILABILITY, PROP, EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms.midea import DeviceType
from unihome.platforms.midea.client import MideaConfig
from unihome.platforms.midea.homlux_ble import HOMLUX_STALE_AFTER_S, decode_homlux_adv_frame
from unihome.platforms.midea.transport import MideaTransport

MAC = "488027700000"
DID = f"midea:{MAC}"


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _adv(light_on: bool = True, nature: bool = False) -> bytes:
    body = bytearray(20)
    body[0:3] = b"\x81\x53\x01"
    body[3:9] = bytes.fromhex(MAC)
    body[11] = 0x01 if light_on else 0x00
    body[12] = 0x02 if nature else 0x00
    body[14] = 0xFF
    body[15] = 0xFF
    body[18] = 2
    return bytes(body)


class _Mgr:
    """Fake EspHomeManager: per-node behaviour is a bool result or an exception to raise."""

    def __init__(self, behaviour: dict[str, Any]) -> None:
        self._nodes = {nid: object() for nid in behaviour}
        self.behaviour = behaviour
        self.calls: list[tuple[str, int]] = []

    async def execute_service(self, nid: str, svc: str, data: dict[str, Any]) -> bool:
        assert svc == "send_raw_hex"
        dec = decode_homlux_adv_frame(data["hex_data"].split("|")[0])
        self.calls.append((nid, dec.payload[0] if dec is not None else -1))
        b = self.behaviour[nid]
        if isinstance(b, BaseException):
            raise b
        return bool(b)


def _make(mgr: Any = None, clock: _Clock | None = None) -> tuple[MideaTransport, EventBus, list[Any], list[Any]]:
    bus = EventBus()
    avail: list[Any] = []
    props: list[Any] = []
    bus.subscribe(AVAILABILITY, avail.append)
    bus.subscribe(PROP, props.append)
    cfg = MideaConfig(host="ble", device_type=DeviceType.HOMLUX_BLE, mac=MAC, name="fan")
    tr = MideaTransport(bus, [cfg], esphome_manager=mgr, clock=clock or _Clock())
    return tr, bus, avail, props


@pytest.mark.asyncio
async def test_poll_never_seen_marks_offline_and_publishes_nothing() -> None:
    tr, _bus, avail, props = _make()
    dev = tr._devices[DID]
    await tr._poll_device(dev)
    assert dev.online is False
    assert [a[1] for a in avail] == [False]
    assert props == []
    assert dev.values == {}


@pytest.mark.asyncio
async def test_poll_goes_offline_when_broadcasts_stop() -> None:
    clock = _Clock()
    tr, _bus, avail, props = _make(clock=clock)
    dev = tr._devices[DID]
    assert tr.ingest_homlux_adv(_adv()) is True
    assert dev.online is True
    await tr._poll_device(dev)
    assert dev.online is True

    clock.t += HOMLUX_STALE_AFTER_S + 1.0
    props.clear()
    await tr._poll_device(dev)
    assert dev.online is False
    assert props == []
    assert avail[-1][1] is False

    # A fresh broadcast brings it back.
    assert tr.ingest_homlux_adv(_adv()) is True
    assert dev.online is True


async def _seen(tr: MideaTransport, **kw: Any) -> None:
    assert tr.ingest_homlux_adv(_adv(**kw)) is True


@pytest.mark.asyncio
async def test_all_nodes_unavailable_reports_error_code() -> None:
    mgr = _Mgr({"a": False, "b": RuntimeError("esphome_node_disconnected:b"), "c": KeyError("c")})
    tr, *_ = _make(mgr)
    await _seen(tr)
    res = await tr.set_props([PropValue(PropKey(DID, 2, 2), 3)])
    assert res[0].code != 0
    assert [c[0] for c in mgr.calls] == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_no_esphome_manager_reports_error_code() -> None:
    tr, *_ = _make(None)
    await _seen(tr)
    res = await tr.set_props([PropValue(PropKey(DID, 2, 2), 3)])
    assert res[0].code != 0


@pytest.mark.asyncio
async def test_toggle_not_resent_after_uncertain_timeout() -> None:
    mgr = _Mgr({"a": TimeoutError(), "b": True})
    tr, *_ = _make(mgr)
    await _seen(tr, nature=False)
    res = await tr.set_props([PropValue(PropKey(DID, 2, 3), 1)])
    assert res[0].code != 0
    assert mgr.calls == [("a", 0x1B)]


@pytest.mark.asyncio
async def test_toggle_moves_on_when_node_definitely_unsent() -> None:
    mgr = _Mgr({"a": RuntimeError("esphome_node_disconnected:a"), "b": True})
    tr, *_ = _make(mgr)
    await _seen(tr, nature=False)
    res = await tr.set_props([PropValue(PropKey(DID, 2, 3), 1)])
    assert res[0].code == 0
    assert mgr.calls == [("a", 0x1B), ("b", 0x1B)]


@pytest.mark.asyncio
async def test_light_toggle_not_resent_after_unknown_error() -> None:
    mgr = _Mgr({"a": ValueError("boom"), "b": True})
    tr, *_ = _make(mgr)
    await _seen(tr, light_on=True)
    res = await tr.set_props([PropValue(PropKey(DID, 3, 1), False)])
    assert res[0].code != 0
    assert mgr.calls == [("a", 0x06)]


@pytest.mark.asyncio
async def test_absolute_command_fails_over_after_timeout() -> None:
    mgr = _Mgr({"a": TimeoutError(), "b": True})
    tr, *_ = _make(mgr)
    await _seen(tr)
    res = await tr.set_props([PropValue(PropKey(DID, 2, 2), 3)])
    assert res[0].code == 0
    assert [c[0] for c in mgr.calls] == ["a", "b"]
