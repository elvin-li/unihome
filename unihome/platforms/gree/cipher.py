"""Gree Wi-Fi LAN packet ciphers (V1 AES-128-ECB and V2 AES-128-GCM)."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.net.jsonwire import dumps_bytes, loads_object
from unihome.platforms._lan_common import pkcs7_pad, pkcs7_unpad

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


def _b64_decode(data: str) -> bytes:
    cleaned = data.strip()
    pad = (-len(cleaned)) % 4
    if pad:
        cleaned += "=" * pad
    return base64.b64decode(cleaned)


def _serialize_payload(payload: Mapping[str, Any] | str | bytes) -> bytes:
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    obj = payload if isinstance(payload, dict) else dict(payload)
    return dumps_bytes(obj)


def _parse_json_with_trailing_tolerance(raw: bytes) -> dict[str, Any]:
    obj = loads_object(raw, None, lossy=False)
    if obj is not None:
        return obj
    try:
        end = raw.rindex(b"}") + 1
    except ValueError as exc:
        raise ValueError("decrypted Gree payload missing closing '}'") from exc
    obj = loads_object(raw[:end], None, lossy=False)
    if obj is None:
        raise ValueError("decrypted Gree payload must be a JSON object")
    return obj


class CipherV1:
    """Gree V1 cipher: AES-128-ECB with PKCS7 padding."""

    __slots__ = ("_cipher", "_key")

    version = 1

    def __init__(self, key: str | bytes | None = None) -> None:
        self._key: bytes = GENERIC_KEY_V1 if key is None else _normalize_aes_key(key)
        self._cipher = Cipher(algorithms.AES(self._key), modes.ECB())

    @property
    def key(self) -> bytes:
        return self._key

    def set_key(self, key: str | bytes) -> None:
        """Install the per-device session key from ``bindok``."""
        new_key = _normalize_aes_key(key)
        if new_key != self._key:
            self._key = new_key
            self._cipher = Cipher(algorithms.AES(new_key), modes.ECB())

    def reset_key(self) -> None:
        if self._key != GENERIC_KEY_V1:
            self._key = GENERIC_KEY_V1
            self._cipher = Cipher(algorithms.AES(GENERIC_KEY_V1), modes.ECB())

    def encrypt(self, payload: Mapping[str, Any] | str | bytes) -> tuple[str, str | None]:
        padded = pkcs7_pad(_serialize_payload(payload), AES_BLOCK_SIZE)
        enc = self._cipher.encryptor()
        ct = enc.update(padded) + enc.finalize()
        return base64.b64encode(ct).decode("ascii"), None

    def decrypt(self, pack: str, tag: str | None = None) -> dict[str, Any]:
        del tag
        ct = _b64_decode(pack)
        usable = (len(ct) // AES_BLOCK_SIZE) * AES_BLOCK_SIZE
        if usable == 0:
            raise ValueError("CipherV1 payload shorter than one AES block")
        if usable != len(ct):
            ct = ct[:usable]
        dec = self._cipher.decryptor()
        pt = dec.update(ct) + dec.finalize()
        try:
            unpadded = pkcs7_unpad(pt, AES_BLOCK_SIZE)
        except ValueError:
            unpadded = None
        if unpadded is not None:
            obj = loads_object(unpadded, None, lossy=False)
            if obj is not None:
                return obj
        return _parse_json_with_trailing_tolerance(pt)


class CipherV2:
    """Gree V2 cipher: AES-128-GCM with fixed 12-byte nonce and ``qualcomm-test`` AAD."""

    __slots__ = ("_aes", "_key")

    version = 2

    def __init__(self, key: str | bytes | None = None) -> None:
        self._key: bytes = GENERIC_KEY_V2 if key is None else _normalize_aes_key(key)
        self._aes = algorithms.AES(self._key)

    @property
    def key(self) -> bytes:
        return self._key

    def set_key(self, key: str | bytes) -> None:
        """Install the per-device session key from ``bindok``."""
        new_key = _normalize_aes_key(key)
        if new_key != self._key:
            self._key = new_key
            self._aes = algorithms.AES(new_key)

    def reset_key(self) -> None:
        if self._key != GENERIC_KEY_V2:
            self._key = GENERIC_KEY_V2
            self._aes = algorithms.AES(GENERIC_KEY_V2)

    def encrypt(self, payload: Mapping[str, Any] | str | bytes) -> tuple[str, str]:
        plaintext = _serialize_payload(payload)
        enc = Cipher(self._aes, modes.GCM(NONCE_V2)).encryptor()
        enc.authenticate_additional_data(AAD_V2)
        ct = enc.update(plaintext) + enc.finalize()
        return (
            base64.b64encode(ct).decode("ascii"),
            base64.b64encode(enc.tag).decode("ascii"),
        )

    def decrypt(self, pack: str, tag: str | None = None) -> dict[str, Any]:
        if not tag:
            raise ValueError("CipherV2 requires a base64 GCM tag")
        ct = _b64_decode(pack)
        tag_bytes = _b64_decode(tag)
        if len(tag_bytes) != GCM_TAG_SIZE:
            raise ValueError(f"CipherV2 GCM tag must be {GCM_TAG_SIZE} bytes, got {len(tag_bytes)}")
        dec = Cipher(self._aes, modes.GCM(NONCE_V2, tag_bytes)).decryptor()
        dec.authenticate_additional_data(AAD_V2)
        try:
            pt = dec.update(ct) + dec.finalize()
        except InvalidTag as exc:
            raise ValueError("CipherV2 GCM authentication failed") from exc
        return _parse_json_with_trailing_tolerance(pt)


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
