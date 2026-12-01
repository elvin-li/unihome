"""Cloud account sync -> miio tokens, central cert (+ CA from options / TOFU pin), BLE keys."""
import asyncio
import os
import ssl
import tempfile

import pytest

from unihome.account_providers import AccountProviders, PinningCertProvider, fetch_peer_ca, fingerprint
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.stack import Providers, ServiceRecord, StackParts, build_stack
from unihome.transports.cloud.account import AccountSnapshot, CentralCert, Home, Room

from .certs import self_signed

FAKE_TOKEN = "0123456789abcdef0123456789abcdef"
FAKE_BINDKEY = "00112233445566778899aabbccddeeff"


def snapshot(with_cert=True):
    cpem, kpem = self_signed("mips.1.x.1")
    return AccountSnapshot(
        region="cn", auth_style="oauth", user_id="1",
        devices=[DeviceInfo(did="w1", model="m.plug", ip="192.0.2.21"),
                 DeviceInfo(did="b1", model="m.ble", mac="A4:C1:38:00:00:01", protocol="ble")],
        homes=[Home(id="h", name="Home", rooms=[Room(id="r", name="Kitchen", home_id="h", dids=["w1"])])],
        miio_tokens={"w1": FAKE_TOKEN}, ble_bindkeys={"b1": FAKE_BINDKEY},
        central_cert=CentralCert(cn="mips.1.x.1", key_pem=kpem, cert_pem=cpem.decode(),
                                 client_id="900000001") if with_cert else None)


def test_account_providers_serve_tokens_rooms_keys_and_cert():
    acct = AccountProviders(snapshot(), {"api": object()})
    w1 = next(d for d in acct.devices() if d.did == "w1")
    assert w1.token == FAKE_TOKEN and w1.extra["room"] == "Kitchen" and w1.extra["home"] == "Home"
    keys = acct.key_provider()
    assert keys.lookup("A4:C1:38:00:00:01").bindkey == bytes.fromhex(FAKE_BINDKEY)
    bundle = acct.central_cert()
    # P0-9: the MQTT client id is the install id, never the CN
    assert bundle.ca_pem == b"" and bundle.client_id == "900000001"
    acct.update(snapshot(with_cert=False))
    assert acct.central_cert() is None
    assert acct.key_provider() is keys                     # same object, refreshed in place
    assert FAKE_TOKEN not in repr(acct) and FAKE_TOKEN not in repr(acct.devices())
    acct.logout()
    assert acct.cloud() is None and acct.devices() == []


async def test_ca_from_options_wins_and_nothing_is_fetched():
    ca, _ = self_signed("home-ca")
    calls = []

    async def fetch(*a):
        calls.append(a)
        return b""
    p = PinningCertProvider(AccountProviders(snapshot()), hubs=[{"host": "192.0.2.40", "port": 8883}],
                            ca_pem=ca, fetch=fetch)
    b = await p.get_certs()
    assert b.ca_pem == ca and calls == []


async def test_tofu_pins_once_and_persists():
    hub_pem, _ = self_signed("hub")
    calls, saved = [], []

    async def fetch(host, port, bundle, timeout):
        calls.append((host, port))
        return hub_pem
    p = PinningCertProvider(AccountProviders(snapshot()), hubs=[{"host": "192.0.2.40", "port": 8883}],
                            fetch=fetch, persist=lambda k, v: saved.append((k, v)))
    b1 = await p.get_certs()
    b2 = await p.get_certs()
    assert b1.ca_pem == hub_pem == b2.ca_pem and calls == [("192.0.2.40", 8883)]
    assert saved[0][0] == "central_pins" and saved[0][1]["192.0.2.40"]["sha256"] == fingerprint(hub_pem)
    # a stored pin is used as is: a changed hub certificate is never re-pinned silently
    p2 = PinningCertProvider(AccountProviders(snapshot()), hubs=[{"host": "192.0.2.40"}],
                             pins=dict(p.pins), fetch=fetch)
    assert (await p2.get_certs()).ca_pem == hub_pem and len(calls) == 1


async def test_tofu_without_any_hub_fails_closed():
    from unihome.transports.central_mips import CertsUnavailable
    with pytest.raises(CertsUnavailable):
        await PinningCertProvider(AccountProviders(snapshot())).get_certs()
    with pytest.raises(CertsUnavailable):
        await PinningCertProvider(AccountProviders(snapshot(with_cert=False))).get_certs()


async def test_fetch_peer_ca_reads_loopback_server_cert():
    pem, key = self_signed("loop-hub")
    d = tempfile.mkdtemp()
    cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    open(cp, "wb").write(pem)
    open(kp, "wb").write(key)
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(cp, kp)

    async def handle(r, w):
        w.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=sctx)
    port = server.sockets[0].getsockname()[1]
    try:
        got = await fetch_peer_ca("127.0.0.1", port, None, 3.0)
    finally:
        server.close()
        await server.wait_closed()
    assert fingerprint(got) == fingerprint(pem)
    # the pinned PEM verifies the same server with verification ON
    vctx = ssl.create_default_context(cadata=got.decode())
    vctx.check_hostname = False
    assert vctx.verify_mode == ssl.CERT_REQUIRED


class Browser:
    async def browse(self, service_type, timeout=3.0):
        return [ServiceRecord("hub", "192.0.2.40", 8883)]


async def closed(host, port, timeout):
    return False


async def test_apply_account_adds_cloud_miio_central_and_refreshes_ble_keys():
    acct = AccountProviders()
    hub_pem, _ = self_signed("hub")

    async def fetch(host, port, bundle, timeout):
        return hub_pem
    saved = []
    prov = Providers.from_account(acct, zeroconf=Browser(), probe=closed, socket_present=lambda p: False,
                                  tls_fetch=fetch, persist=lambda k, v: saved.append(k))
    st = await build_stack({}, EventBus(), prov, parts=StackParts(ble_source_factory=lambda a: None))
    kinds = {t.kind for t in st.transports}
    assert not kinds & {TransportKind.MIIO_LAN, TransportKind.CLOUD_HTTP, TransportKind.CENTRAL_MIPS}

    added = await st.apply_account(snapshot(), {"api": object(), "oauth": None})
    assert set(added) >= {TransportKind.MIIO_LAN, TransportKind.CLOUD_HTTP, TransportKind.CENTRAL_MIPS}
    assert st.status[TransportKind.CLOUD_MQTT].enabled is False
    assert "OAuth" in st.status[TransportKind.CLOUD_MQTT].reason
    central = next(t for t in st.transports if t.kind is TransportKind.CENTRAL_MIPS)
    bundle = await central.cert_provider.get_certs()
    assert bundle.ca_pem == hub_pem and saved == ["central_pins"]
    assert st.options["central"]["pins"]["192.0.2.40"]["sha256"] == fingerprint(hub_pem)
    assert prov.bindkeys.lookup("A4:C1:38:00:00:01") is not None
    miio = next(t for t in st.transports if t.kind is TransportKind.MIIO_LAN)
    assert [d.did for d in miio._configured] == ["w1"]
