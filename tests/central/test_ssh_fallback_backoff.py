"""SSH fast-link: MQTT failure over a live bridge falls back to mTLS; upgrade retries back off."""
from __future__ import annotations

import asyncio
import time

from unihome.core.bus import EventBus
from unihome.transports.central_mips import (
    CentralMipsTransport,
    CentralSshError,
    StaticCertProvider,
)

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub, Pki

FAST = {
    "request_timeout": 0.5,
    "connect_timeout": 2.0,
    "reconnect_min": 0.05,
    "reconnect_max": 0.2,
    "keepalive": 0,
    "rediscover_interval": 0.1,
}


async def _closing_server() -> asyncio.AbstractServer:
    """A TCP listener that accepts and closes at once: the bridge is 'up' but MQTT fails on it."""
    async def _handle(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.close()

    return await asyncio.start_server(_handle, "127.0.0.1", 0)


async def test_ssh_bridge_up_but_mqtt_fails_falls_back_to_mtls_same_attempt():
    pki = Pki()
    hub = FakeHub(pki.server_context())
    await hub.start()
    dead = await _closing_server()
    dead_port = dead.sockets[0].getsockname()[1]
    calls = {"start": 0, "stop": 0}

    class _DeadEndBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            return ("127.0.0.1", dead_port)

        async def stop(self):
            calls["stop"] += 1

    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_DeadEndBridge,
    )
    try:
        await tr.start()
        assert tr.connected and tr.channel is None and tr.can_reach("1001")
        assert calls["start"] == 1 and calls["stop"] >= 1
        # the SSH path is now in backoff: a reconnect inside the window goes straight to mTLS
        await tr._drop("test", publish=False)
        tr.state = "idle"
        await tr._connect_once()
        assert tr.connected and tr.channel is None
        assert calls["start"] == 1
    finally:
        await tr.stop()
        dead.close()
        await dead.wait_closed()
        await hub.stop()


async def test_ssh_upgrade_failures_back_off_instead_of_resetting():
    pki = Pki()
    hub = FakeHub(pki.server_context())
    await hub.start()
    starts: list[float] = []

    class _BrokenBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            starts.append(time.monotonic())
            raise CentralSshError("socat failed")

        async def stop(self):
            return None

    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh_upgrade_interval": 0.05, "ssh": {"enabled": True, "host": "10.0.0.2"}},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_BrokenBridge,
    )
    if hasattr(tr, "_ssh_backoff"):
        tr._ssh_backoff.rng = lambda: 0.5  # no jitter, deterministic doubling
    probes = {"n": 0}

    async def _probe_ok() -> bool:
        probes["n"] += 1
        return True

    tr._probe_ssh_upgrade = _probe_ok  # type: ignore[method-assign]
    try:
        await tr.start()
        assert tr.connected and tr.channel is None
        await asyncio.sleep(1.6)
        assert tr.connected and tr.channel is None
    finally:
        await tr.stop()
        await hub.stop()
    # old behaviour: one mTLS teardown every 0.05 s (~30 in 1.6 s); now 0.05, 0.1, 0.2, 0.4, 0.8 ...
    assert 3 <= len(starts) <= 7, starts
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    # The first gap spans the connect-time failure plus the first upgrade wait, so it can
    # equal the second; from there on every gap must grow (no reset to the base interval).
    steady = gaps[1:]
    for a, b in zip(steady, steady[1:], strict=False):
        assert b > a * 1.4, gaps
    assert gaps[-1] >= gaps[0] * 3, gaps


async def test_hub_session_rpc_timeout_over_ssh_does_not_back_off_ssh():
    pki = Pki()
    hub = FakeHub(pki.server_context())
    hub.mute.add("proxy/getDevList")
    await hub.start()
    calls = {"start": 0, "stop": 0}

    class _TlsBridge:
        def __init__(self, cfg):
            self.use_tls = True
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            return ("127.0.0.1", hub.port)

        async def stop(self):
            calls["stop"] += 1

    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel"}},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_TlsBridge,
    )
    try:
        try:
            await tr._connect_once()
        except Exception as exc:
            assert "getDevList" in str(exc) or "timed out" in str(exc), exc
        else:
            raise AssertionError("session setup should have failed")
        assert calls["start"] == 1 and calls["stop"] >= 1
        assert tr._ssh_retry_at == 0.0  # the hub's own RPC timeout is not an SSH failure
        assert not tr.connected
    finally:
        await tr.stop()
        await hub.stop()
