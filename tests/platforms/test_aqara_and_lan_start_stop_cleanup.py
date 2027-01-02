"""Pure unit tests for AqaraLanTransport and Shelly/Daikin/TpLink start/stop cleanup."""
from __future__ import annotations

import asyncio

import pytest

from unihome.core.bus import EventBus
from unihome.platforms._lan_common import BaseLanPlatformTransport
from unihome.platforms.aqara.lan import AqaraLanConfig, AqaraLanTransport
from unihome.platforms.daikin.client import DaikinConfig
from unihome.platforms.daikin.transport import DaikinTransport
from unihome.platforms.shelly.client import ShellyConfig
from unihome.platforms.shelly.transport import ShellyTransport
from unihome.platforms.tplink.client import TpLinkConfig
from unihome.platforms.tplink.transport import TpLinkTransport


class _FakeLanSocket:
    def __init__(self, *, fail_close: bool = False) -> None:
        self.closed = 0
        self.fail_close = fail_close
        self.handler = None

    def on_message(self, handler) -> None:
        self.handler = handler

    async def open(self) -> None:
        return None

    async def send(self, _msg, _addr) -> None:
        return None

    async def close(self) -> None:
        self.closed += 1
        if self.fail_close:
            raise RuntimeError("socket close boom")


@pytest.mark.asyncio
async def test_aqara_lan_stop_resets_health_and_cancels_waiters_on_close_error() -> None:
    sock = _FakeLanSocket(fail_close=True)
    tr = AqaraLanTransport(EventBus(), AqaraLanConfig(host="127.0.0.1"), sock=sock)
    tr._started = True
    tr.health.connected = True
    tr.health.state = "connected"

    waiter = asyncio.get_running_loop().create_future()
    tr._waiters[("read_ack", "sid1")] = [waiter]

    with pytest.raises(RuntimeError, match="socket close boom"):
        await tr.stop()

    assert waiter.cancelled()
    assert not tr._waiters
    assert sock.closed == 1
    assert tr.health.connected is False
    assert tr.health.state == "idle"


@pytest.mark.asyncio
async def test_aqara_lan_stop_closes_socket_even_when_cancelled_during_bg_gather() -> None:
    sock = _FakeLanSocket()
    tr = AqaraLanTransport(EventBus(), AqaraLanConfig(host="127.0.0.1"), sock=sock)
    tr._started = True
    tr.health.connected = True
    tr.health.state = "connected"

    started = asyncio.Event()
    in_cleanup = asyncio.Event()
    release_bg = asyncio.Event()

    async def _stubborn_bg() -> None:
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            in_cleanup.set()
            await release_bg.wait()

    bg = asyncio.create_task(_stubborn_bg())
    await started.wait()
    tr._bg_tasks.add(bg)

    waiter = asyncio.get_running_loop().create_future()
    tr._waiters[("read_ack", "sid1")] = [waiter]

    stop_task = asyncio.create_task(tr.stop())
    await in_cleanup.wait()
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task

    assert waiter.cancelled()
    assert not tr._waiters
    assert sock.closed == 1
    assert tr.health.connected is False
    assert tr.health.state == "idle"

    release_bg.set()
    await asyncio.gather(bg, return_exceptions=True)


@pytest.mark.asyncio
async def test_aqara_lan_start_cancel_clears_waiters_and_closes_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sock = _FakeLanSocket()
    tr = AqaraLanTransport(EventBus(), AqaraLanConfig(host="127.0.0.1"), sock=sock)
    waiter = asyncio.get_running_loop().create_future()

    async def _slow_bootstrap() -> bool:
        tr._waiters[("get_id_list_ack", "*")] = [waiter]
        await asyncio.Future()
        return True

    monkeypatch.setattr(tr, "_bootstrap", _slow_bootstrap)

    task = asyncio.create_task(tr.start())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert waiter.cancelled()
    assert not tr._waiters
    assert sock.closed == 1
    assert tr._started is False


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["shelly", "daikin", "tplink"])
async def test_lan_transports_close_owned_session_when_super_start_fails(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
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

    async def _bad_super_start(self) -> None:
        raise RuntimeError("super start boom")

    monkeypatch.setattr(BaseLanPlatformTransport, "start", _bad_super_start)

    bus = EventBus()
    if kind == "shelly":
        tr: BaseLanPlatformTransport = ShellyTransport(bus, [ShellyConfig(host="127.0.0.1")])
    elif kind == "daikin":
        tr = DaikinTransport(bus, [DaikinConfig(host="127.0.0.1")])
    else:
        tr = TpLinkTransport(
            bus,
            [TpLinkConfig(host="127.0.0.1", protocol="klap", username="u", password="p")],
        )

    with pytest.raises(RuntimeError, match="super start boom"):
        await tr.start()

    assert closed_session is True
    assert tr._owned_session is None
