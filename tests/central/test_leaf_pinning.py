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
