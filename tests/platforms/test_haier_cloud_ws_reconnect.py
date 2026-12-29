"""P203: Haier cloud WS keeps retrying after auth failures and drops idle (half-open) sockets."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiohttp
from aiohttp import web

from unihome.platforms.haier import cloud as haier_cloud
from unihome.platforms.haier.cloud import HaierCloudError, HaierCloudWsSession, HaierCredentials


async def _wait_until(pred, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


def test_auth_retry_window_is_long() -> None:
    assert haier_cloud._WS_AUTH_RETRY_MIN_S >= 300.0
    assert haier_cloud._WS_AUTH_RETRY_MAX_S >= 1800.0


async def test_auth_failure_retries_after_backoff_and_reports_once(monkeypatch, caplog) -> None:
    monkeypatch.setattr(haier_cloud, "_WS_AUTH_RETRY_MIN_S", 0.01)
    monkeypatch.setattr(haier_cloud, "_WS_AUTH_RETRY_MAX_S", 0.02)
    seen_expiry: list[float] = []
    calls = 0

    class _Client:
        async def ensure_access_token(self, creds: HaierCredentials):
            seen_expiry.append(creds.expires_at)
            return creds.access_token, creds, False

        async def fetch_wss_gateway(self, _creds: HaierCredentials) -> str:
            nonlocal calls
            calls += 1
            raise HaierCloudError("haier_auth", "token revoked")

        async def fetch_digital_model(self, _creds: HaierCredentials, _did: str) -> list[dict[str, Any]]:
            return []

    creds = HaierCredentials(access_token="tok", refresh_token="r", expires_at=time.time() + 3600)
    ws = HaierCloudWsSession(lambda: asyncio.sleep(0, result=(_Client(), creds)), ["AA11BB22CC33"])
    with caplog.at_level(logging.WARNING, logger=haier_cloud.__name__):
        ws.start()
        try:
            await _wait_until(lambda: calls >= 3)
        finally:
            await ws.stop()
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and "auth failed" in r.getMessage()]
    assert len(warnings) == 1
    # First attempt uses the stored expiry; later ones force a token refresh.
    assert seen_expiry[0] > 1.0 and all(e == 1.0 for e in seen_expiry[1:])
    assert creds.expires_at > 1.0  # caller's object is not mutated


async def test_missing_creds_polls_again(monkeypatch) -> None:
    monkeypatch.setattr(haier_cloud, "_WS_AUTH_RETRY_MIN_S", 0.01)
    monkeypatch.setattr(haier_cloud, "_WS_AUTH_RETRY_MAX_S", 0.02)
    polls = 0

    async def _get_creds():
        nonlocal polls
        polls += 1
        return None

    ws = HaierCloudWsSession(_get_creds, ["AA11BB22CC33"])
    ws.start()
    try:
        await _wait_until(lambda: polls >= 3)
    finally:
        await ws.stop()


async def test_idle_socket_is_closed_and_reconnected() -> None:
    connects = 0

    async def handle_assign(request: web.Request) -> web.Response:
        return web.json_response({"retCode": "00000", "data": {"agAddr": f"ws://127.0.0.1:{request.url.port}"}})

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        nonlocal connects
        connects += 1
        sock = web.WebSocketResponse(autoping=False)
        await sock.prepare(request)
        async for _msg in sock:  # read everything, never answer (silent peer)
            pass
        return sock

    async def handle_dm(_request: web.Request) -> web.Response:
        return web.json_response({"retCode": "00000", "data": {"detailInfo": {}}})

    app = web.Application()
    app.router.add_post("/gmsWS/wsag/assign", handle_assign)
    app.router.add_post("/shadow/v1/devdigitalmodels", handle_dm)
    app.router.add_get("/userag", handle_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    creds = HaierCredentials(access_token="tok", refresh_token="r", expires_at=time.time() + 3600, client_id="c1")
    try:
        async with aiohttp.ClientSession() as http_sess:
            client = haier_cloud.HaierCloudClient(http_sess, uws_host=f"http://127.0.0.1:{port}")
            ws = HaierCloudWsSession(lambda: asyncio.sleep(0, result=(client, creds)), ["AA11BB22CC33"])
            ws._heartbeat_s = 0.05  # idle limit 0.15 s
            t0 = time.monotonic()
            ok = await asyncio.wait_for(ws._connect_once(), timeout=3.0)
            assert ok is True and time.monotonic() - t0 < 3.0
            assert connects == 1
            await ws.stop()
    finally:
        await runner.cleanup()
