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
import math
import os
import time
from collections.abc import Callable, Mapping

from unihome.core.native import get_native_core

_DROP = 1024
_CORE = get_native_core()
_RC4_CIPHER_CLS = _CORE.Rc4Cipher
_RC4_DROP_FN = _CORE.rc4_drop
_RC4_SIGN_NONCE_FN = _CORE.rc4_sign_nonce
_RC4_ENCRYPT_B64_FN = _CORE.rc4_encrypt_b64
_RC4_DECRYPT_B64_FN = _CORE.rc4_decrypt_b64
_RC4_SIGNATURE_FN = _CORE.rc4_signature
_RC4_ENCRYPT_PARAMS_FN = _CORE.rc4_encrypt_params


class RC4:
    """Stateful RC4 stream cipher wrapper backed by Rust ``unihome_core.Rc4Cipher``."""

    __slots__ = ("_cipher",)

    def __init__(self, key: bytes) -> None:
        if not key:
            raise ValueError("empty RC4 key")
        self._cipher = _RC4_CIPHER_CLS(key if isinstance(key, (bytes, bytearray)) else bytes(key))

    def drop(self, n: int = _DROP) -> None:
        """Advance the keystream state by *n* bytes."""
        steps = int(n)
        if steps > 0:
            self._cipher.drop(steps)

    def crypt(self, data: bytes) -> bytes:
        raw = data if isinstance(data, (bytes, bytearray)) else bytes(data)
        return self._cipher.crypt(raw)


def _crypt_raw(key: bytes, data: bytes) -> bytes:
    return _RC4_DROP_FN(
        key if isinstance(key, (bytes, bytearray)) else bytes(key),
        _DROP,
        data if isinstance(data, (bytes, bytearray)) else bytes(data),
    )


def make_nonce(now: float | None = None, rand: Callable[[int], bytes] = os.urandom) -> str:
    if isinstance(now, bool):
        raise ValueError("now cannot be bool")
    ts = time.time() if now is None else float(now)
    if not math.isfinite(ts) or ts < 0.0:
        raise ValueError("now must be a finite non-negative timestamp")
    minutes = int(ts // 60)
    if minutes > 0xFFFF_FFFF:
        raise ValueError("timestamp exceeds 32-bit minute range")
    return base64.b64encode(rand(8) + minutes.to_bytes(4, "big")).decode()


def sign_nonce(ssecurity: str, nonce: str) -> str:
    return _RC4_SIGN_NONCE_FN(str(ssecurity), str(nonce))


def encrypt(signed_nonce: str, text: str) -> str:
    return _RC4_ENCRYPT_B64_FN(str(signed_nonce), str(text).encode("utf-8"))


def decrypt(signed_nonce: str, b64: str | bytes) -> bytes:
    raw_b64 = b64.encode("ascii") if isinstance(b64, str) else (b64 if isinstance(b64, (bytes, bytearray)) else bytes(b64))
    return _RC4_DECRYPT_B64_FN(str(signed_nonce), raw_b64)


def signature(method: str, path: str, signed_nonce: str, params: Mapping[str, str]) -> str:
    """``path`` is the API path below ``/app``, e.g. ``/miotspec/prop/get``."""
    pairs = [(str(k), str(v)) for k, v in params.items()]
    return _RC4_SIGNATURE_FN(str(method), str(path), str(signed_nonce), pairs)


def encrypt_params(
    method: str, path: str, ssecurity: str, nonce: str, params: Mapping[str, str]
) -> tuple[dict[str, str], str]:
    """Return (wire params, signed_nonce). signed_nonce is needed to decrypt the reply."""
    pairs = [(str(k), str(v)) for k, v in params.items()]
    out_pairs, sn = _RC4_ENCRYPT_PARAMS_FN(
        str(method), str(path), str(ssecurity), str(nonce), pairs
    )
    return dict(out_pairs), sn
