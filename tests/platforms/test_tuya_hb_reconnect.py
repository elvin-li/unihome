"""Regression: Tuya heartbeat failure must reconnect; stop() must still exit (U13 P0)."""
from __future__ import annotations

import asyncio
import contextlib

from unihome.platforms.tuya import TuyaDeviceConfig, TuyaLanClient

TEST_DEV_ID = "bf0123456789abcdefgh"
TEST_LOCAL_KEY = "0123456789abcdef"


class _SilentServer:
    """Accepts TCP sessions and never answers (no HEART_BEAT replies)."""

    def __init__(self) -> None:
        self.conns = 0
        self._server: asyncio.base_events.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        for w in self._writers:
            w.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.conns += 1
        self._writers.append(writer)
        with contextlib.suppress(Exception):
            while await reader.read(4096):
                pass
        writer.close()


def _cfg(port: int) -> TuyaDeviceConfig:
    return TuyaDeviceConfig(
        host="127.0.0.1",
        device_id=TEST_DEV_ID,
        local_key=TEST_LOCAL_KEY,
        port=port,
        version="3.3",
        connect_timeout=1.0,
        read_timeout=0.2,
        heartbeat_interval=0.2,
        backoff_min=0.05,
        backoff_max=0.1,
    )


async def _wait_until(pred, timeout: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


async def test_heartbeat_failure_reconnects_and_reports_offline() -> None:
    srv = _SilentServer()
    await srv.start()
    states: list[tuple[bool, str]] = []
    client = TuyaLanClient(_cfg(srv.port), on_state=lambda c, e: states.append((c, e)))
    try:
        await client.start()
        assert await _wait_until(lambda: client.sessions >= 2), states
        sup = client._supervisor_task
        assert sup is not None and not sup.done()
        offline = [e for c, e in states if not c]
        assert offline, states
        assert all(e for e in offline)
        assert srv.conns >= 2
    finally:
        await client.stop()
        await srv.close()


async def test_stop_exits_supervisor() -> None:
    srv = _SilentServer()
    await srv.start()
    client = TuyaLanClient(_cfg(srv.port))
    try:
        await client.start()
        assert await _wait_until(lambda: client.connected)
        sup = client._supervisor_task
        assert sup is not None
        await client.stop()
        assert sup.done()
        assert client._supervisor_task is None
        assert client.connected is False
        conns = srv.conns
        await asyncio.sleep(0.5)
        assert srv.conns == conns
    finally:
        await client.stop()
        await srv.close()


async def test_external_cancel_of_supervisor_exits() -> None:
    srv = _SilentServer()
    await srv.start()
    client = TuyaLanClient(_cfg(srv.port))
    try:
        await client.start()
        assert await _wait_until(lambda: client.connected)
        sup = client._supervisor_task
        assert sup is not None
        sup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await sup
        assert sup.cancelled()
        assert client.connected is False
    finally:
        await client.stop()
        await srv.close()


async def test_teardown_cancelled_midway_still_closes_socket() -> None:
    srv = _SilentServer()
    await srv.start()
    client = TuyaLanClient(_cfg(srv.port))
    try:
        await client.connect()
        writer = client._writer
        assert writer is not None

        async def _slow_hb() -> None:
            try:
                await asyncio.sleep(3600)
            finally:
                await asyncio.sleep(0.2)  # slow cleanup keeps teardown parked on cancel_task(hb)

        old_hb = client._hb_task
        client._hb_task = asyncio.get_running_loop().create_task(_slow_hb())
        if old_hb is not None:
            old_hb.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await old_hb
        await asyncio.sleep(0)
        td = asyncio.get_running_loop().create_task(client._teardown_session(""))
        await asyncio.sleep(0.05)
        td.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await td
        assert writer.transport.is_closing()
    finally:
        await client.stop()
        await srv.close()
