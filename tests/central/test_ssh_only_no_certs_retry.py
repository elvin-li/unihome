"""SSH plaintext fast-link without any mTLS certs: an SSH failure must be retried over SSH
after the SSH backoff, never parked forever in waiting_certs (RT1-1)."""
from __future__ import annotations

import asyncio

from unihome.core.bus import EventBus
from unihome.transports.central_mips import CentralMipsTransport, CentralSshError
from unihome.transports.central_mips.certs import CertSlot

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub

FAST = {
    "request_timeout": 0.5,
    "connect_timeout": 2.0,
    "reconnect_min": 0.05,
    "reconnect_max": 0.2,
    "keepalive": 0,
    "rediscover_interval": 0.1,
    "ssh_upgrade_interval": 0.2,
}
SSH = {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}


async def _closing_server() -> asyncio.AbstractServer:
    async def _handle(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.close()

    return await asyncio.start_server(_handle, "127.0.0.1", 0)


async def _wait_connected(tr: CentralMipsTransport, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not tr.connected and loop.time() < end:
        await asyncio.sleep(0.02)


def _transport(hub_port: int, factory) -> CentralMipsTransport:
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub_port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(), {**FAST, "ssh": dict(SSH)}, cert_provider=CertSlot(), browser=browser,
        ssh_bridge_factory=factory,
    )
    tr._ssh_backoff.rng = lambda: 0.5  # no jitter
    return tr


async def test_no_certs_ssh_start_failure_retries_ssh_after_backoff():
    hub = FakeHub(None)
    await hub.start()
    calls = {"start": 0}

    class _FlakyBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            if calls["start"] == 1:
                raise CentralSshError("hub rebooting")
            return ("127.0.0.1", hub.port)

        async def stop(self):
            return None

    tr = _transport(hub.port, _FlakyBridge)
    try:
        await tr.start()
        assert not tr.connected and calls["start"] == 1
        await _wait_connected(tr)
        assert calls["start"] >= 2, (calls, tr.state)
        assert tr.connected and tr.channel == "ssh_tunnel", tr.state
    finally:
        await tr.stop()
        await hub.stop()


async def test_no_certs_ssh_session_failure_retries_ssh_after_backoff():
    hub = FakeHub(None)
    await hub.start()
    dead = await _closing_server()
    dead_port = dead.sockets[0].getsockname()[1]
    calls = {"start": 0}

    class _DeadThenGoodBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            return ("127.0.0.1", dead_port if calls["start"] == 1 else hub.port)

        async def stop(self):
            return None

    tr = _transport(hub.port, _DeadThenGoodBridge)
    try:
        await tr.start()
        assert not tr.connected and tr.state != "waiting_certs", tr.state
        await _wait_connected(tr)
        assert calls["start"] >= 2, (calls, tr.state)
        assert tr.connected and tr.channel == "ssh_tunnel", tr.state
    finally:
        await tr.stop()
        dead.close()
        await dead.wait_closed()
        await hub.stop()


async def test_no_ssh_no_certs_still_waits_for_certs():
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", 1, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(EventBus(), dict(FAST), cert_provider=CertSlot(), browser=browser)
    try:
        await tr.start()
        assert tr.state == "waiting_certs"
    finally:
        await tr.stop()
