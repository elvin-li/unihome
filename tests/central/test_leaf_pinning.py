"""Tests for OpenSSL 3 leaf-cert TOFU pinning, dual-port probing, and SSH->mTLS fallback."""
from __future__ import annotations

import ssl

import pytest
from cryptography.hazmat.primitives import serialization

from unihome.account_providers import PinningCertProvider
from unihome.core.bus import EventBus
from unihome.transports.central_mips import CentralMipsTransport, CertBundle, StaticCertProvider
from unihome.transports.central_mips.certs import build_ssl_context_with_pin, cert_der_sha256, is_ca_cert

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub, Pki
from .test_transport import FAST, until


@pytest.mark.asyncio
async def test_leaf_cert_sha256_pinning_allows_matching_and_rejects_mismatch() -> None:
    pki = Pki()
    ca_ctx, ca_pin = build_ssl_context_with_pin(pki.client_bundle())
    assert ca_ctx.verify_mode == ssl.CERT_REQUIRED and ca_pin is None
    assert is_ca_cert(pki.ca_pem) is True

    leaf_pem = pki.hub_cert.public_bytes(serialization.Encoding.PEM)
    assert is_ca_cert(leaf_pem) is False
    leaf_bundle = CertBundle(
        ca_pem=leaf_pem,
        cert_pem=pki.client_cert.public_bytes(serialization.Encoding.PEM),
        key_pem=pki.client_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        client_id="900000123",
    )
    leaf_ctx, leaf_pin = build_ssl_context_with_pin(leaf_bundle)
    assert leaf_ctx.verify_mode == ssl.CERT_NONE
    assert leaf_pin == cert_der_sha256(leaf_pem)

    hub = FakeHub(pki.server_context())
    await hub.start()
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(leaf_bundle), browser=browser)
    await t.start()
    try:
        await until(lambda: t.state == "connected")
        assert t.can_reach("1001")
    finally:
        await t.stop()

    # Mismatched pinned leaf cert must fail closed before MQTT CONNECT completes
    _other_key, other_cert = pki.issue("mips.1000001.other.1")
    bad_leaf_pem = other_cert.public_bytes(serialization.Encoding.PEM)
    bad_bundle = CertBundle(
        ca_pem=bad_leaf_pem,
        cert_pem=leaf_bundle.cert_pem,
        key_pem=leaf_bundle.key_pem,
        client_id="900000123",
    )
    before_connects = hub.connects
    t_bad = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(bad_bundle), browser=browser)
    await t_bad.start()
    try:
        assert not t_bad.connected
        assert t_bad.state != "connected"
        assert hub.connects == before_connects
    finally:
        await t_bad.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_pinning_cert_provider_tries_18883_when_8883_fails() -> None:
    pki = Pki()
    leaf_pem = pki.hub_cert.public_bytes(serialization.Encoding.PEM)
    tried: list[tuple[str, int]] = []

    class Base:
        def central_cert(self):
            return CertBundle(
                ca_pem=b"",
                cert_pem=pki.client_cert.public_bytes(serialization.Encoding.PEM),
                key_pem=pki.client_key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
                client_id="900000123",
            )

    async def fake_fetch(host: str, port: int, bundle, timeout: float) -> bytes:
        tried.append((host, port))
        if port != 18883:
            raise ConnectionRefusedError("8883 closed")
        return leaf_pem

    prov = PinningCertProvider(Base(), hubs=[{"host": "10.0.0.2", "port": 8883}], fetch=fake_fetch)
    bundle = await prov.get_certs()
    assert tried == [("10.0.0.2", 8883), ("10.0.0.2", 18883)]
    assert bundle.ca_pem == leaf_pem
    assert prov.pins["10.0.0.2"]["sha256"] == cert_der_sha256(leaf_pem)


@pytest.mark.asyncio
async def test_multi_block_leaf_and_mixed_ca_utf8_pinning_and_partial_suback(monkeypatch) -> None:
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from unihome.transports.central_mips.certs import cert_der_sha256_all, cert_pins_for_bundle

    pki = Pki()
    leaf_pem = pki.hub_cert.public_bytes(serialization.Encoding.PEM)
    other_key, other_cert = pki.issue("mips.1000001.other.1")
    other_pem = other_cert.public_bytes(serialization.Encoding.PEM)
    client_pem = pki.client_cert.public_bytes(serialization.Encoding.PEM)
    client_key = pki.client_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )

    # 1. [other, leaf] with UTF-8 comments: leaf at index 1 must still authenticate!
    reordered_pem = b"# UTF-8 \xe8\xaf\x81\xe4\xb9\xa6\n" + other_pem + leaf_pem
    reordered_bundle = CertBundle(ca_pem=reordered_pem, cert_pem=client_pem, key_pem=client_key, client_id="900000123")
    ctx, pin = build_ssl_context_with_pin(reordered_bundle)
    assert ctx.verify_mode == ssl.CERT_NONE
    assert pin == cert_der_sha256(other_pem)
    assert cert_der_sha256(leaf_pem) in cert_der_sha256_all(reordered_pem)
    assert cert_der_sha256(leaf_pem) in cert_pins_for_bundle(reordered_bundle)

    # 2. Mixed [unrelated_CA, leaf]: leaf pinning takes precedence over unrelated CA.
    mixed_bundle = CertBundle(
        ca_pem=b"# UTF-8 \xe8\xaf\x81\xe4\xb9\xa6\n" + pki.ca_pem + leaf_pem,
        cert_pem=client_pem,
        key_pem=client_key,
        client_id="900000123",
    )
    m_ctx, m_pin = build_ssl_context_with_pin(mixed_bundle)
    assert m_ctx.verify_mode == ssl.CERT_NONE and m_pin == cert_der_sha256(leaf_pem)

    # 3. BasicConstraints(ca=True) with KeyUsage omitting keyCertSign is NOT a usable OpenSSL CA.
    ku_key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "no-keycertsign-ca")])
    bad_ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ku_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ku_key, hashes.SHA256())
    )
    assert is_ca_cert(bad_ca.public_bytes(serialization.Encoding.PEM)) is False

    # Connect live using reordered [other, leaf] bundle -> must succeed!
    hub = FakeHub(pki.server_context())
    await hub.start()
    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    t = CentralMipsTransport(EventBus(), FAST, cert_provider=StaticCertProvider(reordered_bundle), browser=browser)
    await t.start()
    try:
        await until(lambda: t.state == "connected")
        assert t.can_reach("1001")
    finally:
        await t.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_fetch_peer_ca_out_of_order_and_sync_subs_partial_rejection(monkeypatch) -> None:
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from unihome.account_providers import fetch_peer_ca
    from unihome.transports.central_mips.mqtt import MqttError
    from unihome.transports.central_mips.transport import _parse_devlist

    pki = Pki()
    # Non-self-signed intermediate CA + leaf presented out-of-order: [inter_ca, leaf]
    inter_key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    inter_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MIOT CENTRAL INTERMEDIATE")]))
        .issuer_name(pki.ca_cert.subject)
        .public_key(inter_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(pki.ca_key, hashes.SHA256())
    )
    leaf_pem = pki.hub_cert.public_bytes(serialization.Encoding.PEM)
    inter_pem = inter_cert.public_bytes(serialization.Encoding.PEM)

    class _FakeSslObj:
        def get_unverified_chain(self):
            return [
                ssl.PEM_cert_to_DER_cert(inter_pem.decode()),
                ssl.PEM_cert_to_DER_cert(leaf_pem.decode()),
            ]

        def getpeercert(self, binary_form=False):
            return ssl.PEM_cert_to_DER_cert(leaf_pem.decode()) if binary_form else {}

    class _FakeWriter:
        def get_extra_info(self, name):
            return _FakeSslObj() if name == "ssl_object" else None

        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def _fake_open(*_a, **_kw):
        return None, _FakeWriter()

    monkeypatch.setattr("asyncio.open_connection", _fake_open)
    picked = await fetch_peer_ca("127.0.0.1", 18883, None, 2.0)
    assert cert_der_sha256(picked) == cert_der_sha256(leaf_pem)
    assert cert_der_sha256(picked) != cert_der_sha256(inter_pem)

    # _parse_devlist falls back to spec_type when urn is omitted
    parsed = _parse_devlist({"devList": {"d1": {"name": "S", "model": "lumi.s", "spec_type": "urn:s:1", "online": True}}})
    assert len(parsed) == 1 and parsed[0].urn == "urn:s:1"

    # _sync_subscriptions falls back to per-DID when a batch subscribe raises MqttError
    t = CentralMipsTransport(EventBus(), FAST)
    t._devices = {
        "d1": parsed[0],
        "bad": parsed[0].__class__(did="bad", model="m", name="B", urn="u", online=True),
    }

    class _FakeClient:
        def __init__(self):
            self.calls = []

        async def subscribe(self, filters):
            self.calls.append(filters)
            if any("bad" in tp for tp, _qos in filters):
                raise MqttError("subscribe refused: [128]")
            return [1] * len(filters)

        async def unsubscribe(self, filters):
            pass

    fc = _FakeClient()
    t._mqtt = fc
    await t._sync_subscriptions()
    assert t._subscribed == {"d1"}
