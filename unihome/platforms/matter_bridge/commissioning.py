"""Matter 1.3 commissioning helpers: Base38 QR payload, Verhoeff manual code, and inline QR SVG."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_BASE38_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-."
_BASE38_RADIX = 38

_INVALID_PASSCODES = frozenset({
    0,
    11111111,
    22222222,
    33333333,
    44444444,
    55555555,
    66666666,
    77777777,
    88888888,
    99999999,
    12345678,
    87654321,
})

# Verhoeff dihedral D5 multiplication, permutation, and inverse tables.
_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)
_VERHOEFF_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def validate_passcode(passcode: int) -> int:
    """Validate a Matter setup passcode (1..99999998 excluding CSA Spec 5.1.7.1 forbidden sequences)."""
    if isinstance(passcode, bool) or not isinstance(passcode, int):
        raise ValueError("passcode must be an integer")
    if passcode < 1 or passcode > 99_999_998 or passcode in _INVALID_PASSCODES:
        raise ValueError(f"invalid Matter passcode: {passcode}")
    return passcode


def is_weak_passcode(passcode: int) -> bool:
    """Return True if *passcode* is forbidden or a known weak/demo passcode (e.g. ``20202021``) via Rust."""
    validate_passcode(passcode)
    try:
        from unihome.core.native import get_native_core

        fn = getattr(get_native_core(), "matter_is_weak_passcode_py", None)
        if callable(fn):
            return bool(fn(passcode))
    except Exception:
        pass
    return passcode == 20202021


def validate_discriminator(discriminator: int) -> int:
    """Validate a 12-bit Matter setup discriminator (0..4095)."""
    if isinstance(discriminator, bool) or not isinstance(discriminator, int):
        raise ValueError("discriminator must be an integer")
    if discriminator < 0 or discriminator > 4095:
        raise ValueError(f"invalid Matter discriminator: {discriminator}")
    return discriminator


def verhoeff_check_digit(digits: str) -> str:
    """Compute the Verhoeff check digit for a non-empty string of ASCII decimal digits."""
    if not digits or not digits.isascii() or not digits.isdigit():
        raise ValueError("Verhoeff input must be ASCII digits")
    c = 0
    for idx, ch in enumerate(reversed(digits), start=1):
        c = _VERHOEFF_D[c][_VERHOEFF_P[idx % 8][ord(ch) - 48]]
    return chr(48 + _VERHOEFF_INV[c])


def verhoeff_validate(digits: str) -> bool:
    """Return True when *digits* carries a valid trailing Verhoeff check digit."""
    if len(digits) < 2 or not digits.isascii() or not digits.isdigit():
        return False
    c = 0
    for idx, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[idx % 8][ord(ch) - 48]]
    return c == 0


def format_manual_code(code: str) -> str:
    """Format an 11-digit or 21-digit Matter manual code with hyphens for display."""
    clean = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(clean) == 11:
        return f"{clean[:4]}-{clean[4:7]}-{clean[7:]}"
    if len(clean) == 21:
        return f"{clean[:4]}-{clean[4:7]}-{clean[7:11]}-{clean[11:16]}-{clean[16:]}"
    return clean


def compute_manual_pairing_code(
    passcode: int,
    discriminator: int,
    *,
    vendor_id: int = 0,
    product_id: int = 0,
    vid_pid_present: bool = False,
) -> str:
    """Compute the 11-digit (or 21-digit with VID/PID) Matter manual pairing code."""
    pin = validate_passcode(passcode)
    disc = validate_discriminator(discriminator)
    short_disc = (disc >> 8) & 0x0F
    chunk1 = ((1 if vid_pid_present else 0) << 2) | ((short_disc >> 2) & 0x03)
    chunk2 = ((short_disc & 0x03) << 14) | (pin & 0x3FFF)
    chunk3 = (pin >> 14) & 0x1FFF
    body = f"{chunk1:1d}{chunk2:05d}{chunk3:04d}"
    if vid_pid_present:
        vid = int(vendor_id) & 0xFFFF
        pid = int(product_id) & 0xFFFF
        body = f"{body}{vid:05d}{pid:05d}"
    return body + verhoeff_check_digit(body)


def _base38_encode(data: bytes) -> str:
    out: list[str] = []
    n = len(data)
    for i in range(0, n, 3):
        chunk = data[i : i + 3]
        val = int.from_bytes(chunk, "little")
        chars_needed = {1: 2, 2: 4, 3: 5}[len(chunk)]
        for _ in range(chars_needed):
            val, rem = divmod(val, _BASE38_RADIX)
            out.append(_BASE38_ALPHABET[rem])
    return "".join(out)


def encode_qr_payload(
    passcode: int,
    discriminator: int,
    *,
    vendor_id: int = 0xFFF1,
    product_id: int = 0x8000,
    custom_flow: int = 0,
    discovery_capabilities: int = 4,
    version: int = 0,
) -> str:
    """Encode Matter 1.3 setup parameters into an ``MT:...`` Base38 QR string."""
    pin = validate_passcode(passcode)
    disc = validate_discriminator(discriminator)
    if isinstance(vendor_id, bool) or not (0 <= vendor_id <= 0xFFFF):
        raise ValueError("vendor_id must be 0..65535")
    if isinstance(product_id, bool) or not (0 <= product_id <= 0xFFFF):
        raise ValueError("product_id must be 0..65535")
    if isinstance(custom_flow, bool) or not (0 <= custom_flow <= 3):
        raise ValueError("custom_flow must be 0..3")
    if isinstance(discovery_capabilities, bool) or not (0 <= discovery_capabilities <= 0xFF):
        raise ValueError("discovery_capabilities must be 0..255")
    if isinstance(version, bool) or not (0 <= version <= 7):
        raise ValueError("version must be 0..7")

    # Matter 1.3 QR payload: 88 bits little-endian (LSB-first field packing).
    bits = 0
    offset = 0
    for value, width in (
        (version, 3),
        (vendor_id, 16),
        (product_id, 16),
        (custom_flow, 2),
        (discovery_capabilities, 8),
        (disc, 12),
        (pin, 27),
        (0, 4),
    ):
        bits |= (value & ((1 << width) - 1)) << offset
        offset += width
    raw = bits.to_bytes(11, "little")
    return "MT:" + _base38_encode(raw)


# --- Minimal QR Code Encoder (Versions 1..4, Byte mode, ECC-L / ECC-M) ---

_QR_SPECS = (
    # (version, size, align_pos, ecc_level, total_data_bytes, ecc_bytes)
    # Using ECC-L for V1/V4 and ECC-M for V2/V3 so 22-char MT: payloads scan reliably.
    # Format info uint15 is computed at runtime via BCH(15,5) in _qr_format_bits().
    (1, 21, (), 1, 19, 7),      # Version 1-L: up to 17 payload bytes
    (2, 25, (18,), 0, 28, 16),  # Version 2-M: up to 26 payload bytes (ideal for MT:... = 22 bytes)
    (3, 29, (22,), 0, 44, 26),  # Version 3-M: up to 42 payload bytes
    (4, 33, (26,), 1, 80, 20),  # Version 4-L: 1 block of 80 data + 20 ECC bytes (up to 78 payload bytes)
)
_ECC_MODE_BITS = {1: 0b01, 0: 0b00, 3: 0b10, 2: 0b11}  # L=01, M=00, Q=11, H=10 (here 1->L, 0->M)


def _gf_tables() -> tuple[bytes, bytes]:
    exp = bytearray(512)
    log = bytearray(256)
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    exp[255:510] = exp[:255]
    exp[510:512] = exp[:2]
    return bytes(exp), bytes(log)


_GF_TABLES: tuple[bytes, bytes] | None = None


def _get_gf_tables() -> tuple[bytes, bytes]:
    global _GF_TABLES
    if _GF_TABLES is None:
        _GF_TABLES = _gf_tables()
    return _GF_TABLES


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    gf_exp, gf_log = _get_gf_tables()
    return gf_exp[gf_log[a] + gf_log[b]]


@lru_cache(maxsize=8)
def _rs_generator(degree: int) -> tuple[int, ...]:
    gf_exp, _ = _get_gf_tables()
    poly = [1]
    for i in range(degree):
        factor = (1, gf_exp[i])
        nxt = [0] * (len(poly) + 1)
        for j, pv in enumerate(poly):
            nxt[j] ^= _gf_mul(pv, factor[0])
            nxt[j + 1] ^= _gf_mul(pv, factor[1])
        poly = nxt
    return tuple(poly)


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    buf = list(data) + [0] * ecc_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _qr_format_bits(ecc_indicator: int, mask: int) -> int:
    data = ((ecc_indicator & 0x03) << 3) | (mask & 0x07)
    rem = data << 10
    gen = 0x537
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= gen << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _place_finder(grid: list[list[int]], fixed: list[list[bool]], r0: int, c0: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        r = r0 + dr
        if not (0 <= r < size):
            continue
        for dc in range(-1, 8):
            c = c0 + dc
            if not (0 <= c < size):
                continue
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                dark = (
                    dr in (0, 6)
                    or dc in (0, 6)
                    or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
            else:
                dark = False
            grid[r][c] = 1 if dark else 0
            fixed[r][c] = True


def _place_alignment(grid: list[list[int]], fixed: list[list[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dark = max(abs(dr), abs(dc)) != 1
            grid[cr + dr][cc + dc] = 1 if dark else 0
            fixed[cr + dr][cc + dc] = True


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _write_format_and_dark(grid: list[list[int]], ecc_ind: int, mask: int) -> None:
    size = len(grid)
    fmt = _qr_format_bits(ecc_ind, mask)
    # Dark module (ISO 18004 Section 7.9).
    grid[size - 8][8] = 1
    # Copy 1 around top-left finder (MSB bit 14 -> (8,0), LSB bit 0 -> (0,8)).
    for i in range(6):
        grid[8][i] = (fmt >> (14 - i)) & 1
    grid[8][7] = (fmt >> 8) & 1
    grid[8][8] = (fmt >> 7) & 1
    grid[7][8] = (fmt >> 6) & 1
    for i in range(6):
        grid[5 - i][8] = (fmt >> (5 - i)) & 1
    # Copy 2 across bottom-left vertical & top-right horizontal strips.
    for i in range(7):
        grid[size - 1 - i][8] = (fmt >> (14 - i)) & 1
    for i in range(8):
        grid[8][size - 8 + i] = (fmt >> (7 - i)) & 1


def _penalty_score(grid: list[list[int]]) -> int:
    size = len(grid)
    score = 0
    # Rule 1: adjacent same-color runs >= 5.
    for r in range(size):
        run_len = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    for c in range(size):
        run_len = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
    # Rule 2: 2x2 solid blocks.
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if grid[r][c + 1] == v and grid[r + 1][c] == v and grid[r + 1][c + 1] == v:
                score += 3
    # Rule 3 & 4 simplified balanced weighting (keeps selection standard-conforming).
    dark = sum(sum(row) for row in grid)
    total = size * size
    pct = abs((dark * 100 // total) - 50) // 5
    score += pct * 10
    return score


def encode_qr_matrix(payload: str) -> list[list[int]]:
    """Encode *payload* into a QR boolean matrix (Versions 1..4, Byte mode)."""
    raw = str(payload).encode("utf-8")
    selected = None
    for spec in _QR_SPECS:
        # 2 bytes header (4-bit mode 0100 + 8-bit length + 4-bit terminator = 16 bits = 2 bytes).
        if len(raw) + 2 <= spec[4]:
            selected = spec
            break
    if selected is None:
        raise ValueError("QR payload too long for Versions 1..4")

    _ver, size, align_pos, ecc_key, data_cap, ecc_len = selected
    ecc_ind = _ECC_MODE_BITS[ecc_key]

    bit_buf: list[int] = []

    def _push(val: int, width: int) -> None:
        bit_buf.extend((val >> shift) & 1 for shift in range(width - 1, -1, -1))

    _push(0b0100, 4)
    _push(len(raw), 8)
    for byte in raw:
        _push(byte, 8)
    _push(0, min(4, data_cap * 8 - len(bit_buf)))
    while len(bit_buf) % 8:
        bit_buf.append(0)

    data_bytes = [
        sum(bit_buf[i + j] << (7 - j) for j in range(8))
        for i in range(0, len(bit_buf), 8)
    ]
    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(data_bytes) < data_cap:
        data_bytes.append(pad_cycle[pad_idx & 1])
        pad_idx += 1

    codewords = data_bytes + _rs_remainder(data_bytes, ecc_len)
    stream_bits: list[int] = [
        (cw >> shift) & 1 for cw in codewords for shift in range(7, -1, -1)
    ]

    base_grid = [[0] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]
    _place_finder(base_grid, fixed, 0, 0)
    _place_finder(base_grid, fixed, 0, size - 7)
    _place_finder(base_grid, fixed, size - 7, 0)

    for p in align_pos:
        _place_alignment(base_grid, fixed, p, p)

    for i in range(8, size - 8):
        dark = 1 if i % 2 == 0 else 0
        base_grid[6][i] = dark
        fixed[6][i] = True
        base_grid[i][6] = dark
        fixed[i][6] = True

    # Reserve format information strips + dark module.
    fixed[size - 8][8] = True
    for i in range(9):
        fixed[8][i] = True
        fixed[i][8] = True
    for i in range(8):
        fixed[8][size - 1 - i] = True
        fixed[size - 1 - i][8] = True

    # Place data bits in standard right-to-left zig-zag columns skipping timing col 6.
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not fixed[r][c]:
                    b = stream_bits[bit_idx] if bit_idx < len(stream_bits) else 0
                    base_grid[r][c] = b
                    bit_idx += 1
        upward = not upward
        col -= 2

    best_grid: list[list[int]] | None = None
    best_score = 1 << 30
    for mask in range(8):
        cand = [row[:] for row in base_grid]
        for r in range(size):
            for c in range(size):
                if not fixed[r][c] and _mask_condition(mask, r, c):
                    cand[r][c] ^= 1
        _write_format_and_dark(cand, ecc_ind, mask)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand
    assert best_grid is not None
    return best_grid


@lru_cache(maxsize=16)
def render_qr_svg(payload: str, *, margin: int = 2, box_size: int = 6) -> str:
    """Render *payload* as a compact inline SVG QR code with crisp edges."""
    matrix = encode_qr_matrix(payload)
    n = len(matrix)
    pad = max(1, int(margin))
    dim = n + 2 * pad
    px = max(2, int(box_size)) * dim
    parts: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f"M{start + pad} {r + pad}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{px}" height="{px}" shape-rendering="crispEdges" role="img" '
        f'aria-label="Matter pairing QR code">'
        f'<rect width="{dim}" height="{dim}" fill="#fff"/>'
        f'<path d="{path_d}" fill="#111"/></svg>'
    )


@dataclass(frozen=True, slots=True)
class PairingInfo:
    """Commissioning codes and SVG QR representation for a Matter bridge."""

    passcode: int
    discriminator: int
    vendor_id: int
    product_id: int
    discovery_capabilities: int
    qr_payload: str
    manual_code: str
    manual_code_formatted: str
    qr_svg: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "passcode": self.passcode,
            "discriminator": self.discriminator,
            "vendor_id": self.vendor_id,
            "product_id": self.product_id,
            "discovery_capabilities": self.discovery_capabilities,
            "qr_payload": self.qr_payload,
            "manual_code": self.manual_code,
            "manual_code_formatted": self.manual_code_formatted,
            "qr_svg": self.qr_svg,
        }


def generate_pairing_info(
    passcode: int = 20202021,
    discriminator: int = 3840,
    *,
    vendor_id: int = 0xFFF1,
    product_id: int = 0x8000,
    discovery_capabilities: int = 4,
    include_svg: bool = True,
) -> PairingInfo:
    """Build both ``MT:...`` QR payload, 11-digit manual code, and inline QR SVG."""
    pin = validate_passcode(passcode)
    disc = validate_discriminator(discriminator)
    qr_payload = encode_qr_payload(
        pin,
        disc,
        vendor_id=vendor_id,
        product_id=product_id,
        discovery_capabilities=discovery_capabilities,
    )
    manual = compute_manual_pairing_code(pin, disc)
    svg = render_qr_svg(qr_payload) if include_svg else ""
    return PairingInfo(
        passcode=pin,
        discriminator=disc,
        vendor_id=vendor_id,
        product_id=product_id,
        discovery_capabilities=discovery_capabilities,
        qr_payload=qr_payload,
        manual_code=manual,
        manual_code_formatted=format_manual_code(manual),
        qr_svg=svg,
    )


__all__ = [
    "PairingInfo",
    "compute_manual_pairing_code",
    "encode_qr_matrix",
    "encode_qr_payload",
    "format_manual_code",
    "generate_pairing_info",
    "render_qr_svg",
    "validate_discriminator",
    "validate_passcode",
    "verhoeff_check_digit",
    "verhoeff_validate",
]
