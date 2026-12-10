"""SM2, SM3, and SM4-CBC primitives for State Grid (95598) web API envelopes."""

from __future__ import annotations

import base64
import functools
import secrets

from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_P = int("FFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFF", 16)
_A = int("FFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFC", 16)
_B = int("28E9FA9E9D9F5E344D5A9E4BCF6509A7F39789F515AB8F92DDBCBD414D940E93", 16)
_N = int("FFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFF7203DF6B21C6052B53BBF40939D54123", 16)
_G = (
    int("32C4AE2C1F1981195F9904466A39C9948FE30BBFF2660BE1715A4589334C74C7", 16),
    int("BC3736A2F4F6779C59BDCEE36B692153D0A9877CC62A474002DF32E52139F0A0", 16),
)
_WINDOW = 4
if (_A + 3) % _P != 0:
    raise RuntimeError("SM2 curve invariant failed")

_G_TABLE: tuple[tuple[tuple[int, int] | None, ...], ...] | None = None


def sm3_digest(data: bytes | str) -> bytes:
    """Return raw 32-byte SM3 digest."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    h = hashes.Hash(hashes.SM3())
    h.update(raw)
    return h.finalize()


def sm3_hex(data: bytes | str) -> str:
    """Return lowercase hexadecimal SM3 digest."""
    return sm3_digest(data).hex()


def _sm4_parts(key: str) -> tuple[bytes, bytes]:
    raw = key.encode("utf-8")
    if len(raw) < 16:
        raise ValueError(f"SM4 key too short: {len(raw)} bytes")
    return raw[:16], raw[:8] + raw[-8:]


def sm4_encrypt_b64(plain: str, key: str) -> str:
    """Encrypt UTF-8 *plain* with SM4-CBC + PKCS7 and encode as base64."""
    k, iv = _sm4_parts(key)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.SM4(k), modes.CBC(iv)).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


def sm4_decrypt_b64(blob: str, key: str) -> str:
    """Inverse of :func:`sm4_encrypt_b64`."""
    k, iv = _sm4_parts(key)
    dec = Cipher(algorithms.SM4(k), modes.CBC(iv)).decryptor()
    data = dec.update(base64.b64decode(blob)) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(data) + unpadder.finalize()).decode("utf-8")


def _inv(x: int) -> int:
    return pow(x, -1, _P)


def _jdbl(p: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
    if p is None:
        return None
    x, y, z = p
    if not y:
        return None
    delta = z * z % _P
    gamma = y * y % _P
    beta = x * gamma % _P
    alpha = 3 * (x - delta) * (x + delta) % _P
    x3 = (alpha * alpha - 8 * beta) % _P
    z3 = ((y + z) * (y + z) - gamma - delta) % _P
    y3 = (alpha * (4 * beta - x3) - 8 * gamma * gamma) % _P
    return x3, y3, z3


def _jadd(p1: tuple[int, int, int] | None, p2: tuple[int, int, int] | None) -> tuple[int, int, int] | None:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    z1z1 = z1 * z1 % _P
    z2z2 = z2 * z2 % _P
    u1 = x1 * z2z2 % _P
    u2 = x2 * z1z1 % _P
    s1 = y1 * z2 * z2z2 % _P
    s2 = y2 * z1 * z1z1 % _P
    h = (u2 - u1) % _P
    r = (s2 - s1) % _P
    if not h:
        return _jdbl(p1) if not r else None
    hh = h * h % _P
    hhh = h * hh % _P
    v = u1 * hh % _P
    x3 = (r * r - hhh - 2 * v) % _P
    y3 = (r * (v - x3) - s1 * hhh) % _P
    return x3, y3, z1 * z2 * h % _P


def _jadd_affine(p1: tuple[int, int, int] | None, x2: int, y2: int) -> tuple[int, int, int] | None:
    if p1 is None:
        return x2, y2, 1
    x1, y1, z1 = p1
    z1z1 = z1 * z1 % _P
    h = (x2 * z1z1 - x1) % _P
    r = (y2 * z1 * z1z1 - y1) % _P
    if not h:
        return _jdbl(p1) if not r else None
    hh = h * h % _P
    hhh = h * hh % _P
    v = x1 * hh % _P
    x3 = (r * r - hhh - 2 * v) % _P
    y3 = (r * (v - x3) - y1 * hhh) % _P
    return x3, y3, z1 * h % _P


def _g_table() -> tuple[tuple[tuple[int, int] | None, ...], ...]:
    global _G_TABLE
    if _G_TABLE is None:
        jac: list[list[tuple[int, int, int] | None]] = []
        base: tuple[int, int, int] | None = (_G[0], _G[1], 1)
        for _ in range(256 // _WINDOW):
            row = [base]
            for _ in range(2, 1 << _WINDOW):
                row.append(_jadd(row[-1], base))
            jac.append(row)
            for _ in range(_WINDOW):
                base = _jdbl(base)
        flat = [pt for row in jac for pt in row if pt is not None]
        prefix = [1]
        for pt in flat:
            prefix.append(prefix[-1] * pt[2] % _P)
        inv = _inv(prefix[-1])
        aff: list[tuple[int, int]] = [(0, 0)] * len(flat)
        for i in range(len(flat) - 1, -1, -1):
            zinv = inv * prefix[i] % _P
            inv = inv * flat[i][2] % _P
            zinv2 = zinv * zinv % _P
            aff[i] = (flat[i][0] * zinv2 % _P, flat[i][1] * zinv2 * zinv % _P)
        step = (1 << _WINDOW) - 1
        _G_TABLE = tuple((None, *aff[i : i + step]) for i in range(0, len(aff), step))
    return _G_TABLE


def clear_g_table() -> None:
    """Release the cached SM2 base-point precomputation table."""
    global _G_TABLE
    _G_TABLE = None
    parse_public_key.cache_clear()


def _to_affine(acc: tuple[int, int, int] | None) -> tuple[int, int] | None:
    if acc is None:
        return None
    x, y, z = acc
    zinv = _inv(z)
    zinv2 = zinv * zinv % _P
    return x * zinv2 % _P, y * zinv2 * zinv % _P


def _mul(k: int, point: tuple[int, int] | None) -> tuple[int, int] | None:
    if not k or point is None:
        return None
    if k == 1:
        return point
    if point == _G and k.bit_length() <= 256:
        acc: tuple[int, int, int] | None = None
        mask = (1 << _WINDOW) - 1
        for row in _g_table():
            digit = k & mask
            if digit:
                pt = row[digit]
                if pt is not None:
                    acc = _jadd_affine(acc, pt[0], pt[1])
            k >>= _WINDOW
        return _to_affine(acc)
    base: tuple[int, int, int] = (point[0] % _P, point[1] % _P, 1)
    table: list[tuple[int, int, int] | None] = [None, base]
    for _ in range(2, 1 << _WINDOW):
        table.append(_jadd(table[-1], base))
    p = _P
    mask = (1 << _WINDOW) - 1
    top = (k.bit_length() + _WINDOW - 1) // _WINDOW * _WINDOW - _WINDOW
    acc = table[(k >> top) & mask]
    for shift in range(top - _WINDOW, -1, -_WINDOW):
        if acc is not None:
            x, y, z = acc
            for _ in range(_WINDOW):
                if not y:
                    acc = None
                    break
                delta = z * z % p
                gamma = y * y % p
                beta = x * gamma % p
                alpha = 3 * (x - delta) * (x + delta) % p
                z = 2 * y * z % p
                x = (alpha * alpha - 8 * beta) % p
                y = (alpha * (4 * beta - x) - 8 * gamma * gamma) % p
            else:
                acc = (x, y, z)
        digit = (k >> shift) & mask
        if digit:
            acc = _jadd(acc, table[digit])
    return _to_affine(acc)


def _on_curve(point: tuple[int, int]) -> bool:
    x, y = point
    return (y * y - (x * x * x + _A * x + _B)) % _P == 0


def _kdf(z: bytes, klen: int) -> bytes:
    out = b""
    ct = 1
    while len(out) < klen:
        out += sm3_digest(z + ct.to_bytes(4, "big"))
        ct += 1
    return out[:klen]


@functools.lru_cache(maxsize=4)
def parse_public_key(hex_key: str) -> tuple[int, int]:
    """Parse uncompressed SM2 public key hex ('04'+x+y or raw x+y)."""
    text = (hex_key or "").strip()
    if len(text) == 130 and text[:2] == "04":
        text = text[2:]
    if len(text) != 128:
        raise ValueError(f"invalid SM2 public key hex length: {len(text)}")
    point = (int(text[:64], 16), int(text[64:], 16))
    if not _on_curve(point):
        raise ValueError("SM2 public key is not on curve")
    return point


def sm2_encrypt_raw(message: bytes, public_key: str, k: int | None = None) -> bytes:
    """Encrypt bytes using SM2 C1||C3||C2 (without leading 04 byte)."""
    pub = parse_public_key(public_key)
    while True:
        kk = k if k is not None else secrets.randbelow(_N - 1) + 1
        c1 = _mul(kk, _G)
        shared = _mul(kk, pub)
        assert c1 is not None and shared is not None
        x2, y2 = shared
        xb, yb = x2.to_bytes(32, "big"), y2.to_bytes(32, "big")
        t = _kdf(xb + yb, len(message))
        if any(t) or not message:
            break
        if k is not None:
            raise ValueError("SM2 KDF produced all zeroes")
    c2 = bytes(m ^ s for m, s in zip(message, t, strict=True))
    c3 = sm3_digest(xb + message + yb)
    return c1[0].to_bytes(32, "big") + c1[1].to_bytes(32, "big") + c3 + c2


def sm2_encrypt_site(text: str, public_key: str) -> str:
    """Encrypt text matching 95598 web protocol: UTF-8 hex ASCII input, '04' + C1C3C2 output."""
    message = text.encode("utf-8").hex().encode("ascii")
    return "04" + sm2_encrypt_raw(message, public_key).hex()


def sm2_decrypt_raw(cipher: bytes, private_key: int) -> bytes:
    """Decrypt C1||C3||C2 bytes (used by self-tests)."""
    c1 = (int.from_bytes(cipher[:32], "big"), int.from_bytes(cipher[32:64], "big"))
    c3, c2 = cipher[64:96], cipher[96:]
    shared = _mul(private_key, c1)
    if shared is None:
        raise ValueError("invalid SM2 point")
    x2, y2 = shared
    xb, yb = x2.to_bytes(32, "big"), y2.to_bytes(32, "big")
    message = bytes(c ^ s for c, s in zip(c2, _kdf(xb + yb, len(c2)), strict=True))
    if sm3_digest(xb + message + yb) != c3:
        raise ValueError("SM2 decrypt MAC check failed")
    return message


def sm2_public_from_private(private_key: int) -> str:
    pt = _mul(private_key, _G)
    assert pt is not None
    x, y = pt
    return "04" + x.to_bytes(32, "big").hex() + y.to_bytes(32, "big").hex()


def random_key(length: int = 32) -> str:
    """Generate lowercase hex session key."""
    return "".join(secrets.choice("0123456789abcdef") for _ in range(length))
