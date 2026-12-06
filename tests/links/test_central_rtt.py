"""R9 links 3: the central_mips latency is the link ping, not the first slow request."""
from __future__ import annotations

import asyncio

from unihome.core.bus import EventBus
from unihome.transports.central_mips import CentralMipsTransport, StaticCertProvider
from unihome.transports.central_mips import protocol as P

from ..central.test_transport import FAST, browser_for, hub, pki  # noqa: F401


async def test_a_request_time_seed_is_replaced_by_the_first_ping(hub, pki):
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(pki.client_bundle()),
                             browser=browser_for(hub))
    await t.start()
    try:
        # the very first connect: nothing measured yet, a slow request gives the first number
        t.health.rtt_ms_ewma = None
        t._rtt_seed = False
        orig = t._mqtt.publish

        async def slow_publish(*a, **kw):
            await asyncio.sleep(0.12)
            return await orig(*a, **kw)

        t._mqtt.publish = slow_publish
        await t._request(P.M_DEVLIST, P.devlist_payload())
        assert t.health.rtt_ms_ewma >= 100.0              # request time, seeded
        t._on_ping_rtt(3.0)
        assert t.health.rtt_ms_ewma == 3.0                # the link ping replaces it
        t._on_ping_rtt(5.0)
        assert abs(t.health.rtt_ms_ewma - 3.6) < 1e-6     # then the usual smoothing
    finally:
        await t.stop()


async def test_single_isolated_ping_spike_is_dampened(hub, pki):
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(pki.client_bundle()),
                             browser=browser_for(hub))
    await t.start()
    try:
        t._rtt_seed = False
        t._rtt_spike_pending = False
        t.health.rtt_ms_ewma = 3.0

        # A single isolated scheduling/CPU spike does not jump EWMA from 3 ms to ~92 ms
        t._on_ping_rtt(300.0)
        assert t._rtt_spike_pending is True
        assert t.health.rtt_ms_ewma < 15.0
        t._on_ping_rtt(3.0)
        assert t._rtt_spike_pending is False
        assert t.health.rtt_ms_ewma < 10.0

        # Sustained latency increase still tracks upward cleanly
        t.health.rtt_ms_ewma = 3.0
        t._on_ping_rtt(200.0)
        assert t.health.rtt_ms_ewma < 15.0
        t._on_ping_rtt(200.0)
        t._on_ping_rtt(200.0)
        assert t.health.rtt_ms_ewma > 80.0
    finally:
        await t.stop()
