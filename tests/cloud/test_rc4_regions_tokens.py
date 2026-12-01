import base64
import os
import stat

import pytest

from unihome.transports.cloud import rc4
from unihome.transports.cloud.regions import REGIONS, CloudEndpoints, UnknownRegion
from unihome.transports.cloud.tokens import JsonFileTokenStore, MemoryTokenStore, redact


def test_rc4_known_vectors():
    assert rc4.RC4(b"Key").crypt(b"Plaintext").hex() == "bbf316e8d940af0ad3"
    assert rc4.RC4(b"Wiki").crypt(b"pedia").hex() == "1021bf0420"


def test_nonce_layout():
    n = base64.b64decode(rc4.make_nonce(now=120 * 60, rand=lambda k: b"\x01" * k))
    assert n[:8] == b"\x01" * 8 and int.from_bytes(n[8:], "big") == 120


def test_encrypt_params_roundtrip():
    sec = base64.b64encode(b"x" * 16).decode()
    nonce = rc4.make_nonce()
    wire, sn = rc4.encrypt_params("POST", "/miotspec/prop/get", sec, nonce, {"data": '{"a":1}'})
    assert wire["ssecurity"] == sec and wire["_nonce"] == nonce
    assert rc4.decrypt(sn, wire["data"]) == b'{"a":1}'
    enc = {k: v for k, v in wire.items() if k not in ("signature", "ssecurity", "_nonce")}
    assert rc4.signature("POST", "/miotspec/prop/get", sn, enc) == wire["signature"]
    assert rc4.decrypt(sn, rc4.encrypt(sn, "héllo")) == "héllo".encode()


def test_regions():
    assert REGIONS == ("cn", "de", "sg", "us", "ru", "i2")
    cn = CloudEndpoints.for_region("CN")
    assert cn.legacy_api_base == "https://api.io.mi.com/app"
    assert cn.oauth_api_base == "https://ha.api.io.mi.com/app"
    de = CloudEndpoints.for_region("de")
    assert de.legacy_api_base == "https://de.api.io.mi.com/app"
    assert de.oauth_api_base == "https://de.ha.api.io.mi.com/app"
    assert de.mqtt_host == "de-ha.mqtt.io.mi.com" and de.mqtt_port == 8883
    with pytest.raises(UnknownRegion):
        CloudEndpoints.for_region("mars")


async def test_token_stores(tmp_path):
    m = MemoryTokenStore()
    assert await m.load() is None
    await m.save({"a": 1})
    assert await m.load() == {"a": 1} and "fake" not in repr(m)
    f = JsonFileTokenStore(tmp_path / "sub" / "tok.json")
    assert await f.load() is None
    await f.save({"access_token": "fake"})
    assert await f.load() == {"access_token": "fake"}
    assert stat.S_IMODE(os.stat(f.path).st_mode) == 0o600
    await f.clear()
    assert await f.load() is None
    assert redact("secret-value") == "<redacted:12>" and redact(None) == "<none>"
