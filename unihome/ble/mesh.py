"""Bluetooth Mesh basics: key derivation, network/access decryption, Xiaomi vendor model.

Scope (passive receive only, nothing here transmits):

* "Mesh 1.0": Xiaomi MiBeacon v5 frames with the mesh flag, handled by
  :mod:`unihome.ble.mibeacon` (``MiBeaconFrame.is_mesh``, ``mesh_info``).
* "Mesh 2.0": standard SIG Mesh. This module derives keys (s1/k1/k2/k3/k4),
  verifies Secure Network Beacons, de-obfuscates and decrypts Network PDUs
  carried in ``0x2B`` advertisements or proxy frames, decrypts the access
  layer (app key or device key, including segmented messages) and decodes
  Generic OnOff, Light Lightness, Light CTL and the Xiaomi vendor model
  (company id 0x038F, MIoT property/event/action messages).

Algorithms follow the public Bluetooth Mesh Profile 1.0.1 specification.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers import Cipher
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

XIAOMI_COMPANY_ID = 0x038F

# vendor opcodes: 0xC0|op, company id little endian
OP_MIOT_GET = b"\xc1\x8f\x03"
OP_MIOT_SET = b"\xc3\x8f\x03"
OP_MIOT_SET_UNACK = b"\xc4\x8f\x03"
OP_MIOT_STATUS = b"\xc5\x8f\x03"
OP_MIOT_ACTION_ACK = b"\xc6\x8f\x03"
OP_MIOT_EVENT = b"\xc8\x8f\x03"
OP_MIOT_ACTION = b"\xca\x8f\x03"
OP_MIOT_EVENT_IND = b"\xcb\x8f\x03"

OP_ONOFF_STATUS = b"\x82\x04"
OP_LEVEL_STATUS = b"\x82\x08"
OP_LIGHTNESS_STATUS = b"\x82\x4e"
OP_CTL_STATUS = b"\x82\x60"
OP_CTL_TEMP_STATUS = b"\x82\x66"

MAX_SEG_SESSIONS = 64
MAX_REPLAY = 1024


# ---- crypto primitives ------------------------------------------------------

def aes_ecb(key: bytes, block: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(block) + e.finalize()


def aes_cmac(key: bytes, msg: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import algorithms
    from cryptography.hazmat.primitives.cmac import CMAC

    c = CMAC(algorithms.AES(key))
    c.update(msg)
    return c.finalize()


def s1(m: bytes) -> bytes:
    return aes_cmac(b"\x00" * 16, m)


def k1(n: bytes, salt: bytes, p: bytes) -> bytes:
    return aes_cmac(aes_cmac(salt, n), p)


def k2(net_key: bytes, p: bytes = b"\x00") -> tuple[int, bytes, bytes]:
    """Return ``(nid, encryption_key, privacy_key)``."""
    t = aes_cmac(s1(b"smk2"), net_key)
    t1 = aes_cmac(t, p + b"\x01")
    t2 = aes_cmac(t, t1 + p + b"\x02")
    t3 = aes_cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k3(net_key: bytes) -> bytes:
    """8 byte Network ID."""
    return aes_cmac(aes_cmac(s1(b"smk3"), net_key), b"id64\x01")[8:]


def k4(app_key: bytes) -> int:
    """6 bit AID."""
    return aes_cmac(aes_cmac(s1(b"smk4"), app_key), b"id6\x01")[15] & 0x3F


def beacon_key(net_key: bytes) -> bytes:
    return k1(net_key, s1(b"nkbk"), b"id128\x01")


def identity_key(net_key: bytes) -> bytes:
    return k1(net_key, s1(b"nkik"), b"id128\x01")


def match_proxy_adv(service_data: bytes, network_id: bytes) -> bool:
    """True when 0x1828 service data advertises our Network ID (id type 0)."""
    return len(service_data) >= 9 and service_data[0] == 0 and service_data[1:9] == network_id


def verify_secure_beacon(beacon: bytes, network_id: bytes, bkey: bytes) -> dict[str, Any] | None:
    """Check a Secure Network Beacon (type 1) and return flags and IV index."""
    if len(beacon) < 22 or beacon[0] != 0x01 or beacon[2:10] != network_id:
        return None
    if aes_cmac(bkey, beacon[1:14])[:8] != beacon[14:22]:
        return None
    return {
        "key_refresh": bool(beacon[1] & 1),
        "iv_update": bool(beacon[1] & 2),
        "iv_index": struct.unpack(">I", beacon[10:14])[0],
    }


def build_secure_beacon(net_key: bytes, iv_index: int, flags: int = 0) -> bytes:
    body = bytes([flags]) + k3(net_key) + struct.pack(">I", iv_index)
    return b"\x01" + body + aes_cmac(beacon_key(net_key), body)[:8]


# ---- network layer ----------------------------------------------------------

def _u24(v: int) -> bytes:
    return (v & 0xFFFFFF).to_bytes(3, "big")


def encrypt_network_pdu(
    *, net_key: bytes, iv_index: int, ctl: bool, ttl: int, seq: int,
    src: int, dst: int, transport_pdu: bytes,
) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    nid, enc, priv = k2(net_key)
    ctl_ttl = (0x80 if ctl else 0) | (ttl & 0x7F)
    iv = struct.pack(">I", iv_index)
    nonce = bytes([0, ctl_ttl]) + _u24(seq) + struct.pack(">H", src) + b"\x00\x00" + iv
    body = AESCCM(enc, tag_length=8 if ctl else 4).encrypt(
        nonce, struct.pack(">H", dst) + transport_pdu, b"")
    pecb = aes_ecb(priv, b"\x00" * 5 + iv + body[:7])
    hdr = bytes([ctl_ttl]) + _u24(seq) + struct.pack(">H", src)
    obf = bytes(a ^ b for a, b in zip(hdr, pecb))
    return bytes([((iv_index & 1) << 7) | nid]) + obf + body


@dataclass(frozen=True, slots=True)
class NetworkPdu:
    iv_index: int
    ctl: bool
    ttl: int
    seq: int
    src: int
    dst: int
    transport_pdu: bytes


def decrypt_network_pdu(
    pdu: bytes,
    net_key: bytes,
    iv_index: int,
    *,
    _k2: tuple[int, bytes, bytes] | None = None,
    _priv_cipher: Cipher | None = None,
    _ccm: dict[int, AESCCM] | None = None,
) -> NetworkPdu | None:
    if len(pdu) < 14:
        return None
    nid, enc, priv = _k2 if _k2 is not None else k2(net_key)
    if pdu[0] & 0x7F != nid:
        return None
    ivi = pdu[0] >> 7
    eff = iv_index if (iv_index & 1) == ivi else max(0, iv_index - 1)
    iv = struct.pack(">I", eff)
    if _priv_cipher is not None:
        encryptor = _priv_cipher.encryptor()
        pecb = encryptor.update(b"\x00\x00\x00\x00\x00" + iv + pdu[7:14]) + encryptor.finalize()
    else:
        pecb = aes_ecb(priv, b"\x00\x00\x00\x00\x00" + iv + pdu[7:14])
    hdr = bytes(a ^ b for a, b in zip(pdu[1:7], pecb))
    ctl = bool(hdr[0] & 0x80)
    tag = 8 if ctl else 4
    if len(pdu) < 9 + tag:
        return None
    nonce = bytes((0, hdr[0])) + hdr[1:6] + b"\x00\x00" + iv
    if _ccm is not None:
        aead = _ccm[tag]
    else:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        aead = AESCCM(enc, tag_length=tag)
    try:
        plain = aead.decrypt(nonce, pdu[7:], b"")
    except Exception:
        return None
    return NetworkPdu(
        iv_index=eff, ctl=ctl, ttl=hdr[0] & 0x7F, seq=int.from_bytes(hdr[1:4], "big"),
        src=struct.unpack(">H", hdr[4:6])[0], dst=struct.unpack(">H", plain[:2])[0],
        transport_pdu=plain[2:],
    )


# ---- access / upper transport -----------------------------------------------

def _access_nonce(dev: bool, aszmic: int, seq: int, src: int, dst: int, iv_index: int) -> bytes:
    return (bytes([2 if dev else 1, (aszmic & 1) << 7]) + _u24(seq)
            + struct.pack(">HHI", src, dst, iv_index))


def encrypt_access(key: bytes, *, dev: bool, iv_index: int, seq: int, src: int, dst: int,
                   access: bytes, aszmic: int = 0) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    return AESCCM(key, tag_length=8 if aszmic else 4).encrypt(
        _access_nonce(dev, aszmic, seq, src, dst, iv_index), access, b"")


def decrypt_access(
    key: bytes,
    *,
    dev: bool,
    iv_index: int,
    seq: int,
    src: int,
    dst: int,
    enc: bytes,
    aszmic: int = 0,
    _ccm: AESCCM | None = None,
) -> bytes | None:
    tag = 8 if aszmic else 4
    if len(enc) < tag + 1:
        return None
    if _ccm is not None:
        aead = _ccm
    else:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        aead = AESCCM(key, tag_length=tag)
    try:
        return aead.decrypt(_access_nonce(dev, aszmic, seq, src, dst, iv_index), enc, b"")
    except Exception:
        return None


def build_unsegmented_access_pdu(
    *, net_key: bytes, app_key: bytes | None, dev_key: bytes | None = None, iv_index: int,
    seq: int, src: int, dst: int, access: bytes, ttl: int = 5,
) -> bytes:
    """Build a full encrypted Network PDU carrying one unsegmented access message (test helper)."""
    dev = app_key is None
    key = dev_key if dev else app_key
    assert key is not None
    enc = encrypt_access(key, dev=dev, iv_index=iv_index, seq=seq, src=src, dst=dst, access=access)
    lt = bytes([0x00 if dev else 0x40 | k4(app_key)])  # SEG=0, AKF, AID
    return encrypt_network_pdu(net_key=net_key, iv_index=iv_index, ctl=False, ttl=ttl,
                               seq=seq, src=src, dst=dst, transport_pdu=lt + enc)


@dataclass(slots=True)
class MeshMessage:
    """Decoded access message. ``kind`` is a short name; ``data`` carries kind specific fields."""

    src: int
    dst: int
    kind: str
    data: dict[str, Any] = field(default_factory=dict)
    ttl: int = 0


def decode_access(src: int, dst: int, access: bytes) -> MeshMessage | None:
    if not access:
        return None
    b0 = access[0]
    if b0 & 0xC0 == 0xC0 and len(access) >= 3:
        op, params = bytes(access[:3]), access[3:]
        if op[1:] != b"\x8f\x03":
            return MeshMessage(src, dst, "vendor", {"opcode": op.hex(), "params": params.hex()})
        if op == OP_MIOT_STATUS and len(params) >= 2:
            return MeshMessage(src, dst, "miot_status",
                               {"siid": params[0], "piid": params[1], "raw": bytes(params[2:])})
        if op in (OP_MIOT_EVENT, OP_MIOT_EVENT_IND) and len(params) >= 2:
            return MeshMessage(src, dst, "miot_event",
                               {"siid": params[0], "eiid": params[1], "raw": bytes(params[2:])})
        if op == OP_MIOT_ACTION_ACK and len(params) >= 2:
            return MeshMessage(src, dst, "miot_action_ack",
                               {"siid": params[0], "aiid": params[1], "raw": bytes(params[2:])})
        return MeshMessage(src, dst, "vendor", {"opcode": op.hex(), "params": params.hex()})
    if b0 & 0xC0 == 0x80 and len(access) >= 2:
        op, p = bytes(access[:2]), access[2:]
        if op == OP_ONOFF_STATUS and len(p) >= 1:
            return MeshMessage(src, dst, "onoff", {"on": bool(p[0])})
        if op == OP_LEVEL_STATUS and len(p) >= 2:
            return MeshMessage(src, dst, "level", {"level": struct.unpack_from("<h", p)[0]})
        if op == OP_LIGHTNESS_STATUS and len(p) >= 2:
            return MeshMessage(src, dst, "lightness", {"lightness": struct.unpack_from("<H", p)[0]})
        if op == OP_CTL_STATUS and len(p) >= 4:
            li, t = struct.unpack_from("<HH", p)
            return MeshMessage(src, dst, "ctl", {"lightness": li, "temperature": t})
        if op == OP_CTL_TEMP_STATUS and len(p) >= 2:
            return MeshMessage(src, dst, "ctl_temp", {"temperature": struct.unpack_from("<H", p)[0]})
        return MeshMessage(src, dst, "sig", {"opcode": op.hex(), "params": p.hex()})
    return MeshMessage(src, dst, "sig", {"opcode": f"{b0:02x}", "params": access[1:].hex()})


# ---- MIoT wire values -------------------------------------------------------

_FMT = {
    "bool": "<?", "uint8": "<B", "int8": "<b", "uint16": "<H", "int16": "<h",
    "uint32": "<I", "int32": "<i", "float": "<f",
}


def decode_miot_value(fmt: str, raw: bytes) -> Any:
    """Decode little endian MIoT value bytes. Unknown ``fmt`` falls back on the length."""
    f = (fmt or "").lower()
    if not raw:
        return None
    if f in _FMT and len(raw) >= struct.calcsize(_FMT[f]):
        v = struct.unpack_from(_FMT[f], raw)[0]
        return round(v, 4) if f == "float" else v
    if f == "string":
        return raw.decode("utf-8", "replace").rstrip("\x00")
    if f in _FMT:
        return None
    if len(raw) == 1:
        return raw[0]
    if len(raw) == 2:
        return struct.unpack("<H", raw)[0]
    if len(raw) == 4:
        return struct.unpack("<I", raw)[0]
    return raw.hex()


def encode_miot_value(fmt: str, value: Any) -> bytes:
    f = fmt.lower()
    if f == "string":
        return str(value).encode()[:64]
    return struct.pack(_FMT[f], value)


# ---- stateful decoder -------------------------------------------------------

@dataclass(slots=True)
class _Seg:
    src: int
    dst: int
    iv_index: int
    seq_auth: int
    akf: bool
    aid: int
    aszmic: int
    seg_n: int
    ttl: int
    parts: dict[int, bytes] = field(default_factory=dict)


class MeshDecoder:
    """Passive Mesh receiver for one network.

    ``device_keys`` maps a node's primary unicast address to its device key;
    access messages sent with the device key (AKF=0) need it.
    """

    def __init__(
        self, net_key: bytes, app_key: bytes, *, iv_index: int = 0,
        device_keys: dict[int, bytes] | None = None, own_address: int = 0,
    ) -> None:
        if len(net_key) != 16 or len(app_key) != 16:
            raise ValueError("net_key and app_key must be 16 bytes")
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        self.net_key, self.app_key = net_key, app_key
        self.iv_index = iv_index
        self.device_keys = dict(device_keys or {})
        self.own_address = own_address
        self.network_id = k3(net_key)
        self.aid = k4(app_key)
        self._beacon_key = beacon_key(net_key)
        self._net_k2 = k2(net_key)
        self._priv_cipher = Cipher(algorithms.AES(self._net_k2[2]), modes.ECB())
        self._net_ccm = {
            4: AESCCM(self._net_k2[1], tag_length=4),
            8: AESCCM(self._net_k2[1], tag_length=8),
        }
        self._app_ccm = {
            4: AESCCM(app_key, tag_length=4),
            8: AESCCM(app_key, tag_length=8),
        }
        self._replay: dict[int, tuple[int, int]] = {}
        self._segs: dict[tuple[int, int], _Seg] = {}
        self.stats = {"pdus": 0, "undecryptable": 0, "replayed": 0}

    def ingest_beacon(self, beacon: bytes) -> dict[str, Any] | None:
        """Track the IV index from a verified Secure Network Beacon."""
        info = verify_secure_beacon(beacon, self.network_id, self._beacon_key)
        if info is not None and info["iv_index"] >= self.iv_index:
            self.iv_index = info["iv_index"]
        return info

    def _fresh(self, src: int, iv: int, seq: int) -> bool:
        prev = self._replay.get(src)
        if prev is not None and (iv, seq) <= prev:
            return False
        self._replay.pop(src, None)
        if len(self._replay) >= MAX_REPLAY:
            del self._replay[next(iter(self._replay))]
        self._replay[src] = (iv, seq)
        return True

    def ingest_network_pdu(self, pdu: bytes) -> list[MeshMessage]:
        self.stats["pdus"] += 1
        n = decrypt_network_pdu(
            pdu, self.net_key, self.iv_index,
            _k2=self._net_k2, _priv_cipher=self._priv_cipher, _ccm=self._net_ccm,
        )
        if n is None:
            self.stats["undecryptable"] += 1
            return []
        if n.ctl or not n.transport_pdu or n.src == self.own_address:
            return []
        if not self._fresh(n.src, n.iv_index, n.seq):
            self.stats["replayed"] += 1
            return []
        lt = n.transport_pdu
        seg, akf, aid = bool(lt[0] & 0x80), bool(lt[0] & 0x40), lt[0] & 0x3F
        if akf and aid != self.aid:
            return []
        if not akf and aid != 0:
            return []
        if not seg:
            return self._finish(n.src, n.dst, n.iv_index, n.seq, akf, lt[1:], 0, n.ttl)
        if len(lt) < 5:
            return []
        h = int.from_bytes(lt[1:4], "big")
        szmic, seq_zero, seg_o, seg_n = (h >> 23) & 1, (h >> 10) & 0x1FFF, (h >> 5) & 0x1F, h & 0x1F
        if seg_o > seg_n:
            return []
        key = (n.src, seq_zero)
        s = self._segs.get(key)
        if s is None:
            if len(self._segs) >= MAX_SEG_SESSIONS:
                del self._segs[next(iter(self._segs))]
            seq_auth = (n.seq & ~0x1FFF) | seq_zero
            if seq_auth > n.seq:
                seq_auth -= 0x2000
            if seq_auth < 0:
                return []
            s = self._segs[key] = _Seg(n.src, n.dst, n.iv_index, seq_auth, akf, aid,
                                       szmic, seg_n, n.ttl)
        if (
            seg_o > s.seg_n
            or seg_n != s.seg_n
            or akf != s.akf
            or szmic != s.aszmic
            or n.dst != s.dst
        ):  # header disagrees with the session's first segment
            return []
        s.parts[seg_o] = lt[4:]
        if len(s.parts) < s.seg_n + 1:
            return []
        del self._segs[key]
        enc = b"".join(s.parts[i] for i in range(s.seg_n + 1))
        return self._finish(s.src, s.dst, s.iv_index, s.seq_auth, s.akf, enc, s.aszmic, s.ttl)

    def _finish(self, src: int, dst: int, iv: int, seq: int, akf: bool, enc: bytes,
                aszmic: int, ttl: int) -> list[MeshMessage]:
        key = self.app_key if akf else self.device_keys.get(src)
        if key is None:
            return []
        tag = 8 if aszmic else 4
        access = decrypt_access(
            key, dev=not akf, iv_index=iv, seq=seq, src=src, dst=dst, enc=enc, aszmic=aszmic,
            _ccm=self._app_ccm[tag] if akf else None,
        )
        if access is None:
            self.stats["undecryptable"] += 1
            return []
        m = decode_access(src, dst, access)
        if m is None:
            return []
        m.ttl = ttl
        return [m]


class ProxyAssembler:
    """Reassemble GATT Proxy PDUs (SAR header byte: 2 bit SAR, 6 bit message type)."""

    MAX = 1024

    def __init__(self) -> None:
        self._type = -1
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> tuple[int, bytes] | None:
        """Return ``(message_type, payload)`` once a message is complete."""
        if not chunk:
            return None
        sar, mtype, body = chunk[0] >> 6, chunk[0] & 0x3F, chunk[1:]
        if sar == 0:
            self._buf.clear()
            self._type = -1
            return mtype, bytes(body)
        if sar == 1:
            self._type, self._buf = mtype, bytearray(body)
            return None
        if self._type != mtype or not self._buf:
            self._buf.clear()
            self._type = -1
            return None
        self._buf.extend(body)
        if len(self._buf) > self.MAX:
            self._buf.clear()
            self._type = -1
            return None
        if sar == 3:
            out = bytes(self._buf)
            self._buf.clear()
            self._type = -1
            return mtype, out
        return None
