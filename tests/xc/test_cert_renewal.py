"""P0-9: central hub client cert renewal, end to end on loopback (fixture values only)."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from unihome.core.bus import EventBus
from unihome.transports.central_mips import CertSlot, CentralMipsTransport
from unihome.transports.central_mips import mqtt as M
from unihome.transports.central_mips.renew import RENEW_MARGIN, CertRenewer, cert_not_after

from tests.central.dnsbuild import FakeBrowser, profile, response
from tests.central.fakes import FakeHub, Pki, _name, _pem_key

FAST = {"request_timeout": 0.5, "connect_timeout": 2.0, "reconnect_min": 0.05,
        "reconnect_max": 0.2, "keepalive": 0, "rediscover_interval": 0.1, "cert_check_interval": 0.1}


def pem_valid_for(seconds: float) -> str:
    now = dt.datetime.now(dt.UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(_name("mips.1.x.2")).issuer_name(_name("mips.1.x.2"))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(seconds=seconds)).sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


async def until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not met")
        await asyncio.sleep(0.01)


# ----------------------------------------------------------------------- renewer

async def test_renews_only_inside_margin():
    state = {"pem": pem_valid_for(10 * 86400), "issued": []}

    async def issue(reason):
        state["issued"].append(reason)
        state["pem"] = pem_valid_for(30 * 86400)
        return True

    r = CertRenewer(current=lambda: state["pem"], issue=issue)
    assert not r.needs_renewal() and not await r.check()
    assert 6.9 * 86400 < r.next_check_in() < 7.1 * 86400   # 10 days left - 3 days margin
    state["pem"] = pem_valid_for(RENEW_MARGIN - 60)
    assert r.needs_renewal() and await r.check()
    assert state["issued"] == ["expiry"] and r.renewals == 1 and not r.needs_renewal()
    assert r.expires_at == cert_not_after(state["pem"])


async def test_no_cert_no_renewal_and_failures_back_off():
    calls = []

    async def issue(reason):
        calls.append(reason)
        raise RuntimeError("cloud down")

    r = CertRenewer(current=lambda: None, issue=issue)
    assert not await r.check() and calls == []
    r2 = CertRenewer(current=lambda: pem_valid_for(10), issue=issue)
    assert not await r2.check() and "RuntimeError" in r2.last_error


async def test_auth_failure_forces_renewal_once_per_cooldown():
    clock = {"t": 1000.0}
    issued = asyncio.Event()
    calls = []
    sleeps = []

    async def issue(reason):
        calls.append(reason)
        issued.set()
        return True

    async def fake_sleep(d):
        sleeps.append(d)
        await asyncio.sleep(3600)

    pem = pem_valid_for(20 * 86400)
    renewed = []
    r = CertRenewer(current=lambda: pem, issue=issue, clock=lambda: clock["t"], sleep=fake_sleep,
                    on_renewed=lambda: renewed.append(1))
    r.start()
    try:
        await until(lambda: sleeps)              # loop idles: cert is fresh
        assert calls == []
        assert r.report_auth_failure()
        await asyncio.wait_for(issued.wait(), 1)
        assert calls == ["hub rejected the certificate"] and renewed == [1]
        assert not r.report_auth_failure()       # inside the 5 min cooldown
        clock["t"] += 301
        assert r.report_auth_failure()
    finally:
        await r.stop()


# --------------------------------------------------------------------- transport

def browser_for(hub):
    return FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 7)})])


@pytest.fixture(scope="module")
def pki():
    return Pki()


class Slot(CertSlot):
    """CertSlot that records auth-failure reports."""

    def __init__(self, bundle=None):
        super().__init__(bundle)
        self.reports = 0

    def report_auth_failure(self):
        self.reports += 1
        return True


async def test_renewed_cert_reconnects_with_same_client_id(pki):
    hub = FakeHub(pki.server_context())
    await hub.start()
    slot = Slot(pki.client_bundle("900000777"))
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=slot, browser=browser_for(hub))
    try:
        await t.start()
        await until(lambda: t.connected)
        assert t.cert_expires_at and t.cert_expires_at > time.time()
        before = hub.connects
        key, cert = pki.issue("mips.1000001.bbbb.2")
        slot.set(type(slot._bundle)(pki.ca_pem, cert.public_bytes(serialization.Encoding.PEM),
                                    _pem_key(key), client_id="900000777"))
        await until(lambda: hub.connects > before and t.connected)
        assert hub.client_ids[-1] == "900000777" == t.client_id
        assert t._cert_pem == slot._bundle.cert_pem
    finally:
        await t.stop()
        await hub.stop()


async def test_poke_picks_up_cert_from_plain_provider(pki):
    """Providers without wait_changed: notify_cert_changed() makes the swap immediate."""
    hub = FakeHub(pki.server_context())
    await hub.start()

    class Plain:
        def __init__(self, b):
            self.b = b

        async def get_certs(self):
            return self.b

    prov = Plain(pki.client_bundle("1"))
    cfg = {**FAST, "cert_check_interval": 60}
    t = CentralMipsTransport(EventBus(), cfg, cert_provider=prov, browser=browser_for(hub))
    try:
        await t.start()
        await until(lambda: t.connected)
        before = hub.connects
        key, cert = pki.issue("mips.1000001.bbbb.2")
        prov.b = type(prov.b)(pki.ca_pem, cert.public_bytes(serialization.Encoding.PEM), _pem_key(key),
                              client_id="1")
        t.notify_cert_changed()
        await until(lambda: hub.connects > before and t.connected, timeout=2)
    finally:
        await t.stop()
        await hub.stop()


async def test_tls_rejection_reports_auth_failure_then_recovers(pki, caplog):
    caplog.set_level(logging.DEBUG)
    hub = FakeHub(pki.server_context())
    await hub.start()
    other = Pki()  # the hub does not trust this CA: TLS alert on our cert
    key, cert = other.issue("mips.1000001.bbbb.2")
    bad = type(pki.client_bundle())(pki.ca_pem, cert.public_bytes(serialization.Encoding.PEM),
                                    _pem_key(key), client_id="55")
    slot = Slot(bad)
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=slot, browser=browser_for(hub))
    try:
        await t.start()
        assert t.state == "cert_rejected" and slot.reports == 1
        assert "rejected the client certificate" in t.health.last_error
        slot.set(pki.client_bundle("55"))      # the renewer stored a good cert
        await until(lambda: t.connected)
        assert hub.client_ids[-1] == "55"
    finally:
        await t.stop()
        await hub.stop()
    assert "PRIVATE KEY" not in caplog.text and "BEGIN CERTIFICATE" not in caplog.text


async def test_connack_not_authorised_is_auth_failure(pki):
    hub = FakeHub(pki.server_context())
    orig = hub._conn

    async def refuse(r, w):
        await M.read_packet(r)
        w.write(M.packet(M.CONNACK, b"\x00\x87\x00"))
        await w.drain()
        w.close()

    hub._conn = refuse
    await hub.start()
    slot = Slot(pki.client_bundle("9"))
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=slot, browser=browser_for(hub))
    try:
        await t.start()
        assert t.state == "cert_rejected" and slot.reports >= 1
    finally:
        await t.stop()
        await hub.stop()
    assert orig


@pytest.mark.parametrize("exc", [ConnectionResetError(54, "reset"), BrokenPipeError(32, "pipe"),
                                 asyncio.IncompleteReadError(b"", 4)])
async def test_close_after_tls_up_counts_as_refused_cert(exc):
    """TLS 1.3 reports a refused client cert as a close right after the handshake: reset or EOF."""
    c = M.MqttClient("c")

    async def fake_open(*a, **k):
        c._s.peer_cert = {}              # handshake finished (unverified peers give an empty dict)
        raise exc

    c._s.open = fake_open
    with pytest.raises(M.MqttError) as ei:
        await c.connect("127.0.0.1", 1, ssl_ctx=object())
    assert ei.value.auth
    c2 = M.MqttClient("c")

    async def no_tls(*a, **k):
        raise exc

    c2._s.open = no_tls
    with pytest.raises(M.MqttError) as ei:
        await c2.connect("127.0.0.1", 1, ssl_ctx=None)
    assert not ei.value.auth


def test_auth_error_classification():
    import ssl
    e = ssl.SSLError(1, "[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca")
    assert M.is_auth_tls_error(e)
    assert not M.is_auth_tls_error(ssl.SSLError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] verify failed"))
    assert not M.is_auth_tls_error(OSError("x"))
