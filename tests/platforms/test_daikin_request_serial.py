"""P209: Daikin adapters must never see overlapping HTTP requests from one client."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import pytest

from unihome.platforms.daikin import DaikinConfig, DaikinLanClient

_BODIES = {
    "/common/basic_info": b"ret=OK,type=aircon,mac=AABBCCDDEEFF,name=%e5%ae%a2,ver=3_3_5",
    "/aircon/get_control_info": b"ret=OK,pow=1,mode=3,stemp=24.0,shum=45,f_rate=5,f_dir=1",
    "/aircon/get_sensor_info": b"ret=OK,htemp=26.0,hhum=52,otemp=31.5,err=0",
    "/aircon/set_control_info": b"ret=OK,adv=",
}


async def _start_server() -> tuple[asyncio.AbstractServer, int, dict[str, int], list[str]]:
    stats = {"inflight": 0, "max": 0}
    paths: list[str] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        stats["inflight"] += 1
        stats["max"] = max(stats["max"], stats["inflight"])
        try:
            raw = await reader.readuntil(b"\r\n\r\n")
            path = urlsplit(raw.decode("iso-8859-1").split(" ")[1]).path
            paths.append(path)
            # Slow adapter: keep the request open long enough for overlap to show.
            await asyncio.sleep(0.05)
            body = _BODIES.get(path, b"")
            status = "200 OK" if path in _BODIES else "404 Not Found"
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )
            await writer.drain()
        finally:
            stats["inflight"] -= 1
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, stats, paths


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [False, True], ids=["aiohttp", "raw_stream"])
async def test_daikin_requests_never_overlap_per_adapter(raw: bool) -> None:
    server, port, stats, paths = await _start_server()
    client = DaikinLanClient(
        DaikinConfig(host="127.0.0.1", port=port, timeout=2.0),
        open_connection=asyncio.open_connection if raw else None,
    )
    try:
        await client.get_basic_info()
        await client.get_control_info()
        stats["max"] = 0
        paths.clear()
        results = await asyncio.gather(
            client.refresh(),
            client.refresh(),
            client.set_control_info({"stemp": "22.0"}),
            client.get_sensor_info(),
        )
        assert results[0]["otemp"] == "31.5"
        assert "/aircon/set_control_info" in paths
        assert len(paths) >= 6
        assert stats["max"] == 1, f"adapter saw {stats['max']} concurrent requests"
    finally:
        await client.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_daikin_refresh_issues_control_then_sensor_sequentially() -> None:
    server, port, stats, paths = await _start_server()
    client = DaikinLanClient(DaikinConfig(host="127.0.0.1", port=port, timeout=2.0))
    try:
        await client.get_basic_info()
        paths.clear()
        stats["max"] = 0
        state = await client.refresh()
        assert paths == ["/aircon/get_control_info", "/aircon/get_sensor_info"]
        assert stats["max"] == 1
        assert state["stemp"] == "24.0" and state["htemp"] == "26.0"
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
