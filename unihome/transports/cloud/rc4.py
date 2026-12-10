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
from typing import Any

try:
    from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4 as _ARC4
    from cryptography.hazmat.primitives.ciphers import Cipher as _Cipher
except ImportError:  # pragma: no cover - optional C acceleration
    _ARC4 = None  # type: ignore[assignment,misc]
    _Cipher = None  # type: ignore[assignment,misc]

_DROP = 1024
_DROP_ZEROS = b"\x00" * _DROP
_DROP_SINK = bytearray(_DROP)


class RC4:
    __slots__ = ("_i", "_j", "_s")

    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("empty RC4 key")
        s = bytearray(range(256))
        j = 0
        klen = len(key)
        for i in range(256):
            j = (j + s[i] + key[i % klen]) & 0xFF
            s[i], s[j] = s[j], s[i]
        self._s, self._i, self._j = s, 0, 0

    def drop(self, n: int = _DROP) -> None:
        """Advance the keystream by *n* bytes without allocating an output buffer."""
        s, i, j = self._s, self._i, self._j
        for _ in range(n):
            i = (i + 1) & 0xFF
            j = (j + s[i]) & 0xFF
            s[i], s[j] = s[j], s[i]
        self._i, self._j = i, j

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


def _crypt_raw(key: bytes, data: bytes, *, arc4_alg: Any = None) -> bytes:
    if arc4_alg is not None:
        enc = _Cipher(arc4_alg, mode=None).encryptor()
        enc.update_into(_DROP_ZEROS, _DROP_SINK)
        return enc.update(data) + enc.finalize()
    if _ARC4 is not None and _Cipher is not None and (len(key) * 8) in _ARC4.key_sizes:
        enc = _Cipher(_ARC4(key), mode=None).encryptor()
        enc.update_into(_DROP_ZEROS, _DROP_SINK)
        return enc.update(data) + enc.finalize()
    r = RC4(key)
    r.drop(_DROP)
    return r.crypt(data)


def make_nonce(now: float | None = None, rand: Callable[[int], bytes] = os.urandom) -> str:
    minutes = int((time.time() if now is None else now) // 60)
    return base64.b64encode(rand(8) + minutes.to_bytes(4, "big")).decode()


def _sign_nonce_bytes(ssecurity: str, nonce: str) -> bytes:
    h = hashlib.sha256()
    h.update(base64.b64decode(ssecurity))
    h.update(base64.b64decode(nonce))
    return h.digest()


def sign_nonce(ssecurity: str, nonce: str) -> str:
    return base64.b64encode(_sign_nonce_bytes(ssecurity, nonce)).decode()


def encrypt(signed_nonce: str, text: str) -> str:
    return base64.b64encode(_crypt_raw(base64.b64decode(signed_nonce), text.encode())).decode()


def decrypt(signed_nonce: str, b64: str | bytes) -> bytes:
    return _crypt_raw(base64.b64decode(signed_nonce), base64.b64decode(b64))


def signature(method: str, path: str, signed_nonce: str, params: Mapping[str, str]) -> str:
    """``path`` is the API path below ``/app``, e.g. ``/miotspec/prop/get``."""
    h = hashlib.sha1()
    h.update(method.upper().encode("utf-8"))
    h.update(b"&")
    h.update(path.encode("utf-8"))
    for k, v in params.items():
        h.update(b"&")
        h.update(k.encode("utf-8"))
        h.update(b"=")
        h.update(v.encode("utf-8"))
    h.update(b"&")
    h.update(signed_nonce.encode("utf-8"))
    return base64.b64encode(h.digest()).decode("ascii")


def encrypt_params(
    method: str, path: str, ssecurity: str, nonce: str, params: Mapping[str, str]
) -> tuple[dict[str, str], str]:
    """Return (wire params, signed_nonce). signed_nonce is needed to decrypt the reply."""
    sn_raw = _sign_nonce_bytes(ssecurity, nonce)
    sn = base64.b64encode(sn_raw).decode()
    alg = (
        _ARC4(sn_raw)
        if (_ARC4 is not None and _Cipher is not None and (len(sn_raw) * 8) in _ARC4.key_sizes)
        else None
    )
    p = dict(params)
    p["rc4_hash__"] = signature(method, path, sn, p)
    p = {
        k: base64.b64encode(_crypt_raw(sn_raw, v.encode(), arc4_alg=alg)).decode()
        for k, v in p.items()
    }
    p["signature"] = signature(method, path, sn, p)
    p["ssecurity"] = ssecurity
    p["_nonce"] = nonce
    return p, sn
