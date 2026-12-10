"""Clean-room Tuya LAN cryptographic primitives (AES-128-ECB, AES-128-GCM, HMAC, CRC32)."""
from __future__ import annotations

import contextlib
import functools
import hashlib
import hmac
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

UDP_KEY: bytes = hashlib.md5(b"yGAdlopoPVldABfn").digest()
AES_BLOCK_SIZE = 16
GCM_IV_LEN = 12
GCM_TAG_LEN = 16
_PAD_BYTES: tuple[bytes, ...] = (b"", *(bytes([i]) * i for i in range(1, 17)))


class TuyaCryptoError(ValueError):
    """Invalid key, padding, authentication tag, or ciphertext length."""


@functools.lru_cache(maxsize=64)
def _aes_algorithm(key: bytes) -> algorithms.AES:
    return algorithms.AES(key)


@functools.lru_cache(maxsize=64)
def _aes_ecb_cipher(key: bytes) -> Cipher[modes.ECB]:
    return Cipher(_aes_algorithm(key), modes.ECB())


def coerce_local_key(key: str | bytes | bytearray) -> bytes:
    """Normalize a 16-byte Tuya local key from bytes or string."""
    if isinstance(key, (bytes, bytearray)):
        raw = bytes(key)
    elif isinstance(key, str):
        raw = key.encode("utf-8")
        if len(raw) == 32:
            with contextlib.suppress(ValueError):
                raw = bytes.fromhex(key)
    else:
        raise TuyaCryptoError(f"unsupported local_key type: {type(key).__name__}")
    if len(raw) != AES_BLOCK_SIZE:
        raise TuyaCryptoError(f"Tuya local_key must be 16 bytes, got {len(raw)}")
    return raw


def pkcs7_pad(data: bytes, block_size: int = AES_BLOCK_SIZE) -> bytes:
    """Apply PKCS#7 padding for *block_size*."""
    pad_len = block_size - (len(data) % block_size)
    return data + _PAD_BYTES[pad_len]


def pkcs7_unpad(data: bytes, block_size: int = AES_BLOCK_SIZE, *, verify: bool = True) -> bytes:
    """Strip and validate PKCS#7 padding."""
    if not data or len(data) % block_size != 0:
        raise TuyaCryptoError(f"invalid padded length: {len(data)}")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > block_size:
        raise TuyaCryptoError(f"invalid PKCS#7 padding length: {pad_len}")
    if verify and not hmac.compare_digest(data[-pad_len:], _PAD_BYTES[pad_len]):
        raise TuyaCryptoError("invalid PKCS#7 padding bytes")
    return data[:-pad_len]


def aes_ecb_encrypt(key: bytes, plain: bytes, *, pad: bool = True) -> bytes:
    """Encrypt *plain* using AES-128-ECB."""
    if len(key) != AES_BLOCK_SIZE:
        raise TuyaCryptoError(f"AES key must be 16 bytes, got {len(key)}")
    data = pkcs7_pad(plain) if pad else plain
    if len(data) % AES_BLOCK_SIZE != 0:
        raise TuyaCryptoError(f"unpadded ECB input must be a multiple of 16 bytes, got {len(data)}")
    enc = _aes_ecb_cipher(key).encryptor()
    return enc.update(data) + enc.finalize()


def aes_ecb_decrypt(key: bytes, ciphertext: bytes, *, unpad: bool = True) -> bytes:
    """Decrypt *ciphertext* using AES-128-ECB."""
    if len(key) != AES_BLOCK_SIZE:
        raise TuyaCryptoError(f"AES key must be 16 bytes, got {len(key)}")
    if not ciphertext or len(ciphertext) % AES_BLOCK_SIZE != 0:
        raise TuyaCryptoError(f"invalid AES-ECB ciphertext length: {len(ciphertext)}")
    dec = _aes_ecb_cipher(key).decryptor()
    plain = dec.update(ciphertext) + dec.finalize()
    return pkcs7_unpad(plain) if unpad else plain


def aes_gcm_encrypt(
    key: bytes,
    plain: bytes,
    iv: bytes,
    *,
    aad: bytes = b"",
) -> tuple[bytes, bytes]:
    """Encrypt *plain* with AES-128-GCM and return ``(ciphertext, tag)``."""
    if len(key) != AES_BLOCK_SIZE:
        raise TuyaCryptoError(f"AES key must be 16 bytes, got {len(key)}")
    if len(iv) != GCM_IV_LEN:
        raise TuyaCryptoError(f"AES-GCM IV must be 12 bytes, got {len(iv)}")
    enc = Cipher(_aes_algorithm(key), modes.GCM(iv)).encryptor()
    if aad:
        enc.authenticate_additional_data(aad)
    ciphertext = enc.update(plain) + enc.finalize()
    return ciphertext, enc.tag


def aes_gcm_decrypt(
    key: bytes,
    ciphertext: bytes | bytearray | memoryview,
    iv: bytes | bytearray | memoryview,
    tag: bytes,
    *,
    aad: bytes | bytearray | memoryview = b"",
) -> bytes:
    """Decrypt *ciphertext* with AES-128-GCM and verify *tag* and *aad*."""
    if len(key) != AES_BLOCK_SIZE:
        raise TuyaCryptoError(f"AES key must be 16 bytes, got {len(key)}")
    if len(iv) != GCM_IV_LEN:
        raise TuyaCryptoError(f"AES-GCM IV must be 12 bytes, got {len(iv)}")
    if len(tag) != GCM_TAG_LEN:
        raise TuyaCryptoError(f"AES-GCM tag must be 16 bytes, got {len(tag)}")
    dec = Cipher(_aes_algorithm(key), modes.GCM(iv, tag)).decryptor()
    if aad:
        dec.authenticate_additional_data(aad)
    try:
        return dec.update(ciphertext) + dec.finalize()
    except InvalidTag as exc:
        raise TuyaCryptoError("AES-GCM authentication failed") from exc


def hmac_sha256(key: bytes, data: bytes | bytearray | memoryview) -> bytes:
    """Compute 32-byte HMAC-SHA256 digest."""
    return hmac.digest(key, data, "sha256")


def crc32_u32(data: bytes | bytearray | memoryview) -> int:
    """Compute unsigned 32-bit CRC-32 checksum."""
    return zlib.crc32(data) & 0xFFFFFFFF


def xor_bytes(a: bytes, b: bytes) -> bytes:
    """XOR two equal-length byte sequences."""
    n = len(a)
    if n != len(b):
        raise TuyaCryptoError(f"XOR length mismatch: {n} != {len(b)}")
    if n == 0:
        return b""
    return (int.from_bytes(a, "big") ^ int.from_bytes(b, "big")).to_bytes(n, "big")


def derive_session_key(
    local_key: bytes,
    client_nonce: bytes,
    device_nonce: bytes,
    *,
    version: str = "3.4",
) -> bytes:
    """Derive the 16-byte v3.4/v3.5 session key from local key and nonces."""
    if len(local_key) != AES_BLOCK_SIZE:
        raise TuyaCryptoError("local_key must be 16 bytes")
    if len(client_nonce) != AES_BLOCK_SIZE or len(device_nonce) != AES_BLOCK_SIZE:
        raise TuyaCryptoError("client_nonce and device_nonce must be 16 bytes")
    xored = xor_bytes(client_nonce, device_nonce)
    if version == "3.5":
        ciphertext, _tag = aes_gcm_encrypt(local_key, xored, client_nonce[:GCM_IV_LEN])
        return ciphertext[:AES_BLOCK_SIZE]
    return aes_ecb_encrypt(local_key, xored, pad=False)[:AES_BLOCK_SIZE]
