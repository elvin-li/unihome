"""RT3 L1/B1: repeated hub RPC failure over a live SSH tunnel falls back to mTLS when certs
exist, and the SSH-retry wait reports itself as such in health.last_error."""
from __future__ import annotations

from unihome.core.bus import EventBus
from unihome.transports.central_mips import (
    CentralMipsTransport,
    CentralSshError,
    StaticCertProvider,
)
from unihome.transports.central_mips.certs import CertSlot

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub, Pki

FAST = {
    "request_timeout": 0.3,
    "connect_timeout": 2.0,
    "reconnect_min": 0.05,
    "reconnect_max": 0.2,
    "keepalive": 0,
    "rediscover_interval": 0.1,
}


def _bridge(port_ref: dict, calls: dict, *, use_tls: bool):
    class _Bridge:
        def __init__(self, cfg):
            self.use_tls = use_tls
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            return ("127.0.0.1", port_ref["port"])

        async def stop(self):
            return None

    return _Bridge


async def _fail_once(tr: CentralMipsTransport) -> None:
    try:
        await tr._connect_once()
    except Exception:
        return
    raise AssertionError("session setup should have failed")


async def test_two_hub_rpc_failures_over_ssh_fall_back_to_mtls_with_certs():
    pki = Pki()
    good = FakeHub(pki.server_context())
    bad = FakeHub(pki.server_context())
    bad.mute.add("proxy/getDevList")
    await good.start()
    await bad.start()
    calls = {"start": 0}
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", good.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel"}},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_bridge({"port": bad.port}, calls, use_tls=True),
    )
    try:
        await _fail_once(tr)
        assert calls["start"] == 1 and tr._ssh_retry_at == 0.0
        await tr._connect_once()
        assert calls["start"] == 2
        assert tr.connected and tr.channel is None  # fell back to LAN mTLS
        assert tr._ssh_retry_at > 0.0  # SSH path now in backoff
    finally:
        await tr.stop()
        await good.stop()
        await bad.stop()


async def test_hub_rpc_failures_over_ssh_without_certs_keep_retrying_ssh():
    bad = FakeHub(None)
    bad.mute.add("proxy/getDevList")
    await bad.start()
    calls = {"start": 0}
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", bad.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}},
        cert_provider=CertSlot(),
        browser=browser,
        ssh_bridge_factory=_bridge({"port": bad.port}, calls, use_tls=False),
    )
    try:
        for n in range(1, 4):
            await _fail_once(tr)
            assert calls["start"] == n
            assert tr._ssh_retry_at == 0.0
    finally:
        await tr.stop()
        await bad.stop()


async def test_ssh_wait_retry_last_error_names_ssh_retry():
    calls = {"start": 0}

    class _BrokenBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            calls["start"] += 1
            raise CentralSshError("hub rebooting")

        async def stop(self):
            return None

    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", 1, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh_upgrade_interval": 30.0,
         "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}},
        cert_provider=CertSlot(),
        browser=browser,
        ssh_bridge_factory=_BrokenBridge,
    )
    tr._ssh_backoff.rng = lambda: 0.5
    try:
        await _fail_once(tr)
        assert "SSH failed (hub rebooting)" in tr.health.last_error
        await _fail_once(tr)  # inside the SSH backoff: no SSH try, no certs
        assert calls["start"] == 1 and tr._ssh_wait_retry
        err = tr.health.last_error
        assert "cloud login" not in err, err
        assert err.startswith("SSH fast-link retry in ") and err.endswith(" s (no central hub cert)"), err
    finally:
        await tr.stop()
