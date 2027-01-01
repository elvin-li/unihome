"""Pure unit tests for TuyaTransport and HueTransport start/stop cleanup."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import BaseLanPlatformTransport
from unihome.platforms.hue.client import HueBridgeClient, HueConfig
from unihome.platforms.hue.transport import HueTransport
from unihome.platforms.tuya.client import TuyaDeviceConfig
from unihome.platforms.tuya.transport import TuyaTransport


@pytest.mark.asyncio
async def test_tuya_start_stops_started_clients_on_later_start_failure() -> None:
    bus = EventBus()
    cfgs = [
        TuyaDeviceConfig(device_id="dev1", host="127.0.0.1", local_key="0123456789abcdef"),
        TuyaDeviceConfig(device_id="dev2", host="127.0.0.2", local_key="0123456789abcdef"),
    ]
    tr = TuyaTransport(bus, cfgs)

    stopped: list[str] = []

    class _FakeClient:
        def __init__(self, did: str, fail_start: bool = False) -> None:
            self.did = did
            self.fail_start = fail_start
            self.cfg = SimpleNamespace(connect_timeout=0.5)
            self.connected = False

        async def start(self) -> None:
            if self.fail_start:
                raise RuntimeError("client2 boom")

        async def wait_ready(self, _timeout: float) -> bool:
            return True

        async def stop(self) -> None:
            stopped.append(self.did)

    dids = list(tr._clients.keys())
    tr._clients[dids[0]] = _FakeClient(dids[0], fail_start=False)  # type: ignore[assignment]
    tr._clients[dids[1]] = _FakeClient(dids[1], fail_start=True)  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="client2 boom"):
        await tr.start()

    assert stopped == [dids[0]]
    assert tr._started is False


@pytest.mark.asyncio
async def test_tuya_stop_closes_clients_even_if_super_stop_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    tr = TuyaTransport(bus, [TuyaDeviceConfig(device_id="dev1", host="127.0.0.1", local_key="0123456789abcdef")])

    stopped = 0

    async def _client_stop() -> None:
        nonlocal stopped
        stopped += 1

    did = next(iter(tr._clients))
    tr._clients[did] = SimpleNamespace(stop=_client_stop)  # type: ignore[assignment]

    async def _bad_super_stop(self) -> None:
        raise RuntimeError("super stop boom")

    monkeypatch.setattr(BaseLanPlatformTransport, "stop", _bad_super_stop)

    with pytest.raises(RuntimeError, match="super stop boom"):
        await tr.stop()

    assert stopped == 1


@pytest.mark.asyncio
async def test_hue_start_cancel_cleans_up_session_and_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    tr = HueTransport(bus, [HueConfig(host="127.0.0.1", key="test-key")])

    closed_session = False

    class _FakeSession:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            nonlocal closed_session
            self.closed = True
            closed_session = True

    monkeypatch.setattr(
        "unihome.platforms._lan_common.make_lan_http_session",
        lambda *, timeout: _FakeSession(),
    )

    bridge_closed = 0

    async def _slow_get_lights(self):
        await asyncio.Future()

    async def _close_bridge(self) -> None:
        nonlocal bridge_closed
        bridge_closed += 1

    monkeypatch.setattr(HueBridgeClient, "get_lights", _slow_get_lights)
    monkeypatch.setattr(HueBridgeClient, "close", _close_bridge)

    task = asyncio.create_task(tr.start())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert tr._started is False
    assert closed_session is True
    assert bridge_closed == 1
    assert tr._owned_session is None


@pytest.mark.asyncio
async def test_hue_stop_closes_clients_even_if_super_stop_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = EventBus()
    tr = HueTransport(bus, [HueConfig(host="127.0.0.1", key="test-key")])
    tr._bridge_sync[0] = (3, 99.0)
    tr._bridge_sse_down_since[0] = 42.0

    bridge_closed = 0

    async def _close_bridge(self) -> None:
        nonlocal bridge_closed
        bridge_closed += 1

    monkeypatch.setattr(HueBridgeClient, "close", _close_bridge)

    async def _bad_super_stop(self) -> None:
        raise RuntimeError("super stop boom")

    monkeypatch.setattr(BaseLanPlatformTransport, "stop", _bad_super_stop)

    with pytest.raises(RuntimeError, match="super stop boom"):
        await tr.stop()

    assert bridge_closed == 1
    assert tr._bridge_sync[0] == (0, 0.0)
    assert tr._bridge_sse_down_since[0] is None
