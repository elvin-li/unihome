"""RC4 request signing for the legacy api.io.mi.com endpoints.

Scheme (as implemented by python-miio / hass-xiaomi-miot):

* ``nonce``        = b64(8 random bytes || big-endian uint32(unix_minutes))
* ``signed_nonce`` = b64(sha256(b64d(ssecurity) || b64d(nonce)))
* the stream cipher is RC4 keyed with b64d(signed_nonce), first 1024 bytes dropped
* ``signature``    = b64(sha1("METHOD&/path&k=v&...&signed_nonce"))
* request: add ``rc4_hash__`` (signature over the clear params), encrypt every
  value, then add ``signature`` (over the encrypted params), ``ssecurity`` and
  ``_nonce``. The response body is b64 of the RC4-encrypted JSON.
"""
from __future__ import annotations

import base64
import hashlib
import os
import time
from collections.abc import Callable, Mapping

_DROP = 1024


class RC4:
    __slots__ = ("_s", "_i", "_j")

    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("empty RC4 key")
        s = list(range(256))
        j = 0
        klen = len(key)
        for i in range(256):
            j = (j + s[i] + key[i % klen]) & 0xFF
            s[i], s[j] = s[j], s[i]
        self._s, self._i, self._j = s, 0, 0

    def crypt(self, data: bytes) -> bytes:
        s, i, j = self._s, self._i, self._j
        out = bytearray(len(data))
        for n, b in enumerate(data):
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
            out[n] = b ^ s[(s[i] + s[j]) & 0xFF]
        self._i, self._j = i, j
        return bytes(out)


def _stream(signed_nonce: str) -> RC4:
    r = RC4(base64.b64decode(signed_nonce))
    r.crypt(bytes(_DROP))
    return r


def make_nonce(now: float | None = None, rand: Callable[[int], bytes] = os.urandom) -> str:
    minutes = int((time.time() if now is None else now) // 60)
    return base64.b64encode(rand(8) + minutes.to_bytes(4, "big")).decode()


def sign_nonce(ssecurity: str, nonce: str) -> str:
    h = hashlib.sha256(base64.b64decode(ssecurity) + base64.b64decode(nonce)).digest()
    return base64.b64encode(h).decode()


def encrypt(signed_nonce: str, text: str) -> str:
    return base64.b64encode(_stream(signed_nonce).crypt(text.encode())).decode()


def decrypt(signed_nonce: str, b64: str | bytes) -> bytes:
    return _stream(signed_nonce).crypt(base64.b64decode(b64))


def signature(method: str, path: str, signed_nonce: str, params: Mapping[str, str]) -> str:
    """``path`` is the API path below ``/app``, e.g. ``/miotspec/prop/get``."""
    parts = [method.upper(), path]
    parts.extend(f"{k}={v}" for k, v in params.items())
    parts.append(signed_nonce)
    return base64.b64encode(hashlib.sha1("&".join(parts).encode()).digest()).decode()


def encrypt_params(
    method: str, path: str, ssecurity: str, nonce: str, params: Mapping[str, str]
) -> tuple[dict[str, str], str]:
    """Return (wire params, signed_nonce). signed_nonce is needed to decrypt the reply."""
    sn = sign_nonce(ssecurity, nonce)
    p = dict(params)
    p["rc4_hash__"] = signature(method, path, sn, p)
    p = {k: encrypt(sn, v) for k, v in p.items()}
    p["signature"] = signature(method, path, sn, p)
    p["ssecurity"] = ssecurity
    p["_nonce"] = nonce
    return p, sn
