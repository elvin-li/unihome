"""M1: Haier cloud WS keepalive uses WS PING/PONG, and quick reconnects reuse digital models.

These run a real aiohttp server and client on loopback under the stab1 virtual-time loop, so
ten minutes of production timings (heartbeat_s=60 -> idle window 180 s) take well under a second.
"""
from __future__ import annotations

import asyncio
import time

import aiohttp
from aiohttp import web

from tests.stab1.vclock import run
from unihome.platforms.haier import cloud as haier_cloud
from unihome.platforms.haier.cloud import HaierCloudWsSession, HaierCredentials

_DIDS = ["AA11BB22CC33", "AA11BB22CC44"]


class _Gateway:
    """Loopback Haier gateway. ``pong``: answer WS PING (never answers app HeartBeat)."""

    def __init__(self, *, pong: bool) -> None:
        self.pong = pong
        self.connects: list[float] = []
        self.disconnects: list[float] = []
        self.dm_calls: list[str] = []
        self.heartbeats = 0
        self.runner: web.AppRunner | None = None
        self.port = 0

    async def start(self) -> None:
        app = web.Application()
        app.router.add_post("/gmsWS/wsag/assign", self._assign)
        app.router.add_post("/shadow/v1/devdigitalmodels", self._dm)
        app.router.add_get("/userag", self._ws)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    async def _assign(self, request: web.Request) -> web.Response:
        return web.json_response({"retCode": "00000", "data": {"agAddr": f"ws://127.0.0.1:{request.url.port}"}})

    async def _dm(self, request: web.Request) -> web.Response:
        body = await request.json()
        did = body["deviceInfoList"][0]["deviceId"]
        self.dm_calls.append(did)
        blob = {"attributes": [{"name": "onOffStatus", "value": "true"}]}
        return web.json_response({"retCode": "00000", "data": {"detailInfo": {did: blob}}})

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        self.connects.append(time.monotonic())
        sock = web.WebSocketResponse(autoping=self.pong)
        await sock.prepare(request)
        try:
            async for msg in sock:
                if msg.type == aiohttp.WSMsgType.TEXT and '"HeartBeat"' in msg.data:
                    self.heartbeats += 1  # never answered
        finally:
            self.disconnects.append(time.monotonic())
        return sock


async def _run_session(gw: _Gateway, seconds: float) -> HaierCloudWsSession:
    creds = HaierCredentials(access_token="tok", refresh_token="r", expires_at=time.time() + 7200, client_id="c1")
    async with aiohttp.ClientSession() as http_sess:
        client = haier_cloud.HaierCloudClient(http_sess, uws_host=f"http://127.0.0.1:{gw.port}")
        ws = HaierCloudWsSession(
            lambda: asyncio.sleep(0, result=(client, creds)), list(_DIDS), heartbeat_s=60.0
        )
        ws.start()
        try:
            await asyncio.sleep(seconds)
        finally:
            await ws.stop()
    return ws


def test_pong_only_gateway_does_not_reconnect_for_ten_minutes(monkeypatch) -> None:
    gw = _Gateway(pong=True)

    async def main(_loop) -> None:
        await gw.start()
        try:
            await _run_session(gw, 600.0)
        finally:
            await gw.stop()

    run(main, monkeypatch=monkeypatch, io_grace=0.005)
    assert len(gw.connects) == 1, gw.connects
    assert gw.heartbeats >= 8  # app HeartBeat kept going out, never answered
    assert gw.dm_calls == _DIDS


def test_truly_half_open_socket_still_reconnects(monkeypatch) -> None:
    gw = _Gateway(pong=False)  # nothing inbound at all, not even PONG

    async def main(_loop) -> None:
        await gw.start()
        try:
            await _run_session(gw, 600.0)
        finally:
            await gw.stop()

    run(main, monkeypatch=monkeypatch, io_grace=0.005)
    assert len(gw.connects) >= 3, gw.connects
    # Each dead socket is dropped well inside the 180 s idle backstop.
    first_life = gw.disconnects[0] - gw.connects[0]
    assert first_life <= 180.0, first_life


def test_quick_reconnects_reuse_digital_models_until_resync_window(monkeypatch) -> None:
    gw = _Gateway(pong=False)

    async def main(_loop) -> None:
        await gw.start()
        try:
            await _run_session(gw, 600.0)
            assert len(gw.connects) >= 3
            assert sorted(gw.dm_calls) == sorted(_DIDS)  # fetched once, not per reconnect
        finally:
            await gw.stop()

    run(main, monkeypatch=monkeypatch, io_grace=0.005)

    gw2 = _Gateway(pong=False)

    async def main2(_loop) -> None:
        await gw2.start()
        try:
            await _run_session(gw2, haier_cloud._WS_DM_RESYNC_S + 300.0)
        finally:
            await gw2.stop()

    run(main2, monkeypatch=monkeypatch, io_grace=0.005)
    # Past the resync window the models are fetched again, once per device.
    assert sorted(gw2.dm_calls) == sorted(_DIDS * 2), gw2.dm_calls
