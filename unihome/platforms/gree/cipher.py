"""Gree Wi-Fi LAN packet ciphers (V1 AES-128-ECB and V2 AES-128-GCM) delegated to Rust ``unihome_core``."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.native import get_native_core
from unihome.net.jsonwire import dumps_bytes, loads_object

GENERIC_KEY_V1: bytes = b"a3K8Bx%2r8Y7#xDh"
GENERIC_KEY_V2: bytes = b"{yxAHAY_Lm6pbC/<"
NONCE_V2: bytes = bytes.fromhex("5440784449675a516c5e6313")
AAD_V2: bytes = b"qualcomm-test"

AES_BLOCK_SIZE = 16
GCM_TAG_SIZE = 16


def _normalize_aes_key(key: str | bytes | bytearray) -> bytes:
    raw = bytes(key) if isinstance(key, (bytes, bytearray)) else str(key).encode("utf-8")
    if len(raw) != AES_BLOCK_SIZE:
        raise ValueError(f"Gree AES-128 key must be {AES_BLOCK_SIZE} bytes, got {len(raw)}")
    return raw


def _serialize_payload(payload: Mapping[str, Any] | str | bytes) -> bytes:
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    obj = payload if isinstance(payload, dict) else dict(payload)
    return dumps_bytes(obj)


def _parse_json_with_trailing_tolerance(raw: bytes, *, allow_lossy: bool = False) -> dict[str, Any]:
    obj = loads_object(raw, None, lossy=False)
    if obj is None and allow_lossy:
        obj = loads_object(raw, None, lossy=True)
    if obj is not None:
        return obj
    try:
        end = raw.rindex(b"}") + 1
    except ValueError as exc:
        raise ValueError("decrypted Gree payload missing closing '}'") from exc
    trimmed = raw[:end]
    obj = loads_object(trimmed, None, lossy=False)
    if obj is None and allow_lossy:
        obj = loads_object(trimmed, None, lossy=True)
    if obj is None:
        raise ValueError("decrypted Gree payload must be a JSON object")
    return obj


class CipherV1:
    """Gree V1 cipher: AES-128-ECB with PKCS7 padding backed by Rust."""

    __slots__ = ("_key",)

    version = 1

    def __init__(self, key: str | bytes | None = None) -> None:
        self._key: bytes = GENERIC_KEY_V1 if key is None else _normalize_aes_key(key)

    @property
    def key(self) -> bytes:
        return self._key

    def set_key(self, key: str | bytes) -> None:
        """Install the per-device session key from ``bindok``."""
        self._key = _normalize_aes_key(key)

    def encrypt(self, payload: Mapping[str, Any] | str | bytes) -> tuple[str, str | None]:
        return get_native_core().gree_v1_encrypt(self._key, _serialize_payload(payload)), None

    def decrypt(self, pack: str, tag: str | None = None) -> dict[str, Any]:
        del tag
        pt = get_native_core().gree_v1_decrypt(self._key, str(pack))
        return _parse_json_with_trailing_tolerance(pt)


class CipherV2:
    """Gree V2 cipher: AES-128-GCM with fixed 12-byte nonce and ``qualcomm-test`` AAD backed by Rust."""

    __slots__ = ("_key",)

    version = 2

    def __init__(self, key: str | bytes | None = None) -> None:
        self._key: bytes = GENERIC_KEY_V2 if key is None else _normalize_aes_key(key)

    @property
    def key(self) -> bytes:
        return self._key

    def set_key(self, key: str | bytes) -> None:
        """Install the per-device session key from ``bindok``."""
        self._key = _normalize_aes_key(key)

    def encrypt(self, payload: Mapping[str, Any] | str | bytes) -> tuple[str, str]:
        return get_native_core().gree_v2_encrypt(self._key, _serialize_payload(payload))

    def decrypt(self, pack: str, tag: str | None = None) -> dict[str, Any]:
        if not tag:
            raise ValueError("CipherV2 requires a base64 GCM tag")
        pt = get_native_core().gree_v2_decrypt(self._key, str(pack), str(tag))
        return _parse_json_with_trailing_tolerance(pt, allow_lossy=True)


_DEFAULT_V1 = CipherV1()
_DEFAULT_V2 = CipherV2()

GreeCipher = CipherV1 | CipherV2


def create_cipher(version: int, key: str | bytes | None = None) -> GreeCipher:
    """Create a V1 or V2 Gree cipher instance."""
    if version == 2:
        return CipherV2(key)
    if version == 1:
        return CipherV1(key)
    raise ValueError(f"unsupported Gree cipher version: {version!r}")
