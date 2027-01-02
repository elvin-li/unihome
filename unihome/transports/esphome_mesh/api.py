"""Pure-Python ESPHome Native API (:6053) client with Noise NNpsk0 & Bluetooth Proxy.

Supports both Noise encryption (``Noise_NNpsk0_25519_ChaChaPoly_SHA256`` with
prologue ``b"NoiseAPIInit\\x00\\x00"``) and plaintext mode using only Python stdlib
and ``cryptography``. Provides raw BLE advertisement RX, ``xiaomi_mesh_adv``
``0x2A`` ADV-TX (``send_mesh_pdu``), and GATT Proxy ``0x1828`` operations.
"""
from __future__ import annotations



import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
import math
import struct
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.ble.ad import (
    Advertisement,
    mac_from_int,
    parse_ad_structures,
    parse_esphome_message,
)
from unihome.core.native import get_native_core
from unihome.net.engine import (
    cancel_tasks,
    configure_tcp_socket,
    finish_cleanup,
    safe_close_writer,
    spawn_bg_task,
)

_LOG = logging.getLogger(__name__)
_NATIVE = get_native_core()
_DECODE_ESPHOME_RAW_ADVS = _NATIVE.decode_esphome_raw_advs
_ESPHOME_STREAM_CODEC_CLS = _NATIVE.EsphomeStreamCodec

MSG_HELLO_REQ = 1
MSG_HELLO_RESP = 2
MSG_CONNECT_REQ = 3
MSG_CONNECT_RESP = 4
MSG_DISCONNECT_REQ = 5
MSG_DISCONNECT_RESP = 6
MSG_PING_REQ = 7
MSG_PING_RESP = 8
MSG_DEVICE_INFO_REQ = 9
MSG_DEVICE_INFO_RESP = 10
MSG_LIST_ENTITIES_REQ = 11
MSG_LIST_ENTITIES_DONE = 19
MSG_LIST_ENTITIES_SERVICE_RESP = 41
MSG_EXECUTE_SERVICE_REQ = 42

MSG_BLE_SUB_ADV_REQ = 66
MSG_BLE_LE_ADV_RESP = 67
MSG_BLE_DEVICE_REQ = 68
MSG_BLE_DEVICE_CONN_RESP = 69
MSG_BLE_GATT_SERVICES_REQ = 70
MSG_BLE_GATT_SERVICES_RESP = 71
MSG_BLE_GATT_SERVICES_DONE = 72
MSG_BLE_GATT_WRITE_REQ = 75
MSG_BLE_GATT_WRITE_DESC_REQ = 77
MSG_BLE_GATT_NOTIFY_REQ = 78
MSG_BLE_GATT_NOTIFY_DATA_RESP = 79
MSG_BLE_CONN_FREE_SUB_REQ = 80
MSG_BLE_CONN_FREE_RESP = 81
MSG_BLE_GATT_ERROR_RESP = 82
MSG_BLE_GATT_WRITE_RESP = 83
MSG_BLE_GATT_NOTIFY_RESP = 84
MSG_BLE_RAW_ADV_RESP = 93
MSG_BLE_SCANNER_STATE_RESP = 126

BLE_REQ_DISCONNECT = 1
BLE_REQ_CONNECT_V3_WITH_CACHE = 4
BLE_REQ_CONNECT_V3_WITHOUT_CACHE = 5

BLE_HCI_ERR_CONN_FAIL_TO_ESTABLISH = 0x3E

BLE_PROXY_FEATURE_PASSIVE = 1 << 0
BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS = 1 << 1
BLE_PROXY_FEATURE_REMOTE_CACHING = 1 << 2
BLE_PROXY_FEATURE_STATE_AND_MODE = 1 << 6
BLE_ADV_FLAG_RAW = 1

NOISE_PROTOCOL_NAME = b"Noise_NNpsk0_25519_ChaChaPoly_SHA256"
NOISE_PROLOGUE = b"NoiseAPIInit\x00\x00"
NOISE_CLIENT_HELLO = b"\x01\x00\x00"

_PING_INTERVAL_S = 15.0
_PING_TIMEOUT_S = 8.0
_RTT_EWMA_ALPHA = 0.3
_SUBSCRIPTION_RETRY_DELAYS = (10.0, 30.0, 60.0)

_SINGLE_BYTE_VARINTS = tuple(bytes([i]) for i in range(128))
_U32_LE = struct.Struct("<I")
_F32_LE = struct.Struct("<f")
_NOISE_NONCE = struct.Struct("<IQ")
_NOISE_DATA_HDR = struct.Struct(">HH")
_ST_NOISE_FRAME_HDR = struct.Struct(">BH")
_CHACHA_CLS: Any = None


# ---- minimal protobuf codec -------------------------------------------------

def pb_encode_varint(val: int) -> bytes:
    if 0 <= val < 128:
        return _SINGLE_BYTE_VARINTS[val]
    if 128 <= val < 16384:
        return bytes(((val & 0x7F) | 0x80, val >> 7))
    if val < 0:
        val &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb_decode_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    n = len(buf)
    if pos < n:
        b0 = buf[pos]
        if b0 < 0x80:
            return b0, pos + 1
        if pos + 1 < n:
            b1 = buf[pos + 1]
            if b1 < 0x80:
                return (b0 & 0x7F) | (b1 << 7), pos + 2
    result = shift = 0
    while pos < n:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("protobuf varint overflow")
    raise ValueError("truncated protobuf varint")


def pb_field_varint(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    return pb_encode_varint(field_num << 3) + pb_encode_varint(val)


def pb_field_fixed32(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    return pb_encode_varint((field_num << 3) | 5) + _U32_LE.pack(val & 0xFFFFFFFF)


def pb_field_bytes(field_num: int, data: bytes, *, force: bool = False) -> bytes:
    if not data and not force:
        return b""
    return pb_encode_varint((field_num << 3) | 2) + pb_encode_varint(len(data)) + data


def pb_field_str(field_num: int, text: str, *, force: bool = False) -> bytes:
    return pb_field_bytes(field_num, text.encode("utf-8"), force=force)


def pb_field_sint32(field_num: int, val: int, *, force: bool = False) -> bytes:
    if not val and not force:
        return b""
    i32 = _to_i32(int(val))
    zz = ((i32 << 1) ^ (i32 >> 31)) & 0xFFFFFFFF
    return pb_encode_varint(field_num << 3) + pb_encode_varint(zz)


def pb_field_float32(field_num: int, val: float, *, force: bool = False) -> bytes:
    fval = float(val)
    if fval == 0.0 and not force:
        return b""
    return pb_encode_varint((field_num << 3) | 5) + _F32_LE.pack(fval)


def pb_iter_views(data: bytes | memoryview) -> Iterator[tuple[int, int, int | memoryview]]:
    """Yield ``(field_num, wire_type, value)`` with zero-copy ``memoryview`` slices."""
    mv = data if isinstance(data, memoryview) else memoryview(data)
    pos, n = 0, len(mv)
    while pos < n:
        tag, pos = pb_decode_varint(mv, pos)
        fnum, wtype = tag >> 3, tag & 0x07
        if fnum == 0:
            raise ValueError("invalid protobuf field number 0")
        if wtype == 0:
            val, pos = pb_decode_varint(mv, pos)
            yield fnum, wtype, val
        elif wtype == 1:
            if pos + 8 > n:
                raise ValueError("truncated protobuf 64-bit field")
            yield fnum, wtype, mv[pos:pos + 8]
            pos += 8
        elif wtype == 2:
            length, pos = pb_decode_varint(mv, pos)
            if pos + length > n:
                raise ValueError("truncated protobuf length-delimited field")
            yield fnum, wtype, mv[pos:pos + length]
            pos += length
        elif wtype == 5:
            if pos + 4 > n:
                raise ValueError("truncated protobuf 32-bit field")
            yield fnum, wtype, mv[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wtype}")


# ---- Noise_NNpsk0_25519_ChaChaPoly_SHA256 -----------------------------------

def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _noise_hkdf2(chaining_key: bytes, ikm: bytes) -> tuple[bytes, bytes]:
    temp = _hmac_sha256(chaining_key, ikm)
    o1 = _hmac_sha256(temp, b"\x01")
    o2 = _hmac_sha256(temp, o1 + b"\x02")
    return o1, o2


def _noise_hkdf3(chaining_key: bytes, ikm: bytes) -> tuple[bytes, bytes, bytes]:
    temp = _hmac_sha256(chaining_key, ikm)
    o1 = _hmac_sha256(temp, b"\x01")
    o2 = _hmac_sha256(temp, o1 + b"\x02")
    o3 = _hmac_sha256(temp, o2 + b"\x03")
    return o1, o2, o3


def decode_noise_psk(psk_b64: str) -> bytes:
    raw = base64.b64decode(psk_b64.strip())
    if len(raw) != 32:
        raise ValueError(f"ESPHome Noise PSK must decode to 32 bytes (got {len(raw)})")
    return raw


def _get_chacha_cls() -> Any:
    global _CHACHA_CLS
    if _CHACHA_CLS is None:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        _CHACHA_CLS = ChaCha20Poly1305
    return _CHACHA_CLS


class NoiseCipherState:
    """Noise ChaChaPoly CipherState with 64-bit little-endian counter nonce."""

    __slots__ = ("_aead", "n")
    _MAX_NONCE = (1 << 64) - 1

    def __init__(self, key: bytes | None = None) -> None:
        cls = _CHACHA_CLS or _get_chacha_cls()
        self._aead = cls(key) if key is not None else None
        self.n: int = 0

    def initialize_key(self, key: bytes) -> None:
        cls = _CHACHA_CLS or _get_chacha_cls()
        self._aead = cls(key)
        self.n = 0

    def encrypt_with_ad(self, ad: bytes, plaintext: bytes) -> bytes:
        aead = self._aead
        if aead is None:
            return plaintext
        n = self.n
        if n >= self._MAX_NONCE:
            raise ValueError("Noise cipher nonce exhausted; reconnect required")
        ct = aead.encrypt(_NOISE_NONCE.pack(0, n), plaintext, ad)
        self.n = n + 1
        return ct

    def decrypt_with_ad(self, ad: bytes, ciphertext: bytes | memoryview) -> bytes:
        aead = self._aead
        if aead is None:
            return bytes(ciphertext) if isinstance(ciphertext, memoryview) else ciphertext
        n = self.n
        if n >= self._MAX_NONCE:
            raise ValueError("Noise cipher nonce exhausted; reconnect required")
        ct_bytes = bytes(ciphertext) if isinstance(ciphertext, memoryview) else ciphertext
        pt = aead.decrypt(_NOISE_NONCE.pack(0, n), ct_bytes, ad)
        self.n = n + 1
        return pt


class NoiseNNpsk0Handshake:
    """Noise_NNpsk0_25519_ChaChaPoly_SHA256 handshake (initiator and responder)."""

    __slots__ = (
        "_ck",
        "_cs",
        "_e_priv",
        "_h",
        "_initiator",
        "_psk",
        "_re_pub",
        "_x25519_cls",
    )

    def __init__(self, psk: bytes, *, initiator: bool = True, prologue: bytes = NOISE_PROLOGUE) -> None:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        if len(psk) != 32:
            raise ValueError("Noise PSK must be 32 bytes")
        self._psk = psk
        self._initiator = initiator
        self._x25519_cls = X25519PrivateKey
        self._e_priv: Any = None
        self._re_pub: Any = None
        self._h = (
            NOISE_PROTOCOL_NAME.ljust(32, b"\x00")
            if len(NOISE_PROTOCOL_NAME) <= 32
            else _sha256(NOISE_PROTOCOL_NAME)
        )
        self._ck = self._h
        self._cs = NoiseCipherState()
        self._mix_hash(prologue)

    def _mix_hash(self, data: bytes) -> None:
        self._h = _sha256(self._h + data)

    def _mix_key(self, ikm: bytes) -> None:
        self._ck, temp_k = _noise_hkdf2(self._ck, ikm)
        self._cs.initialize_key(temp_k)

    def _mix_key_and_hash(self, ikm: bytes) -> None:
        self._ck, temp_h, temp_k = _noise_hkdf3(self._ck, ikm)
        self._mix_hash(temp_h)
        self._cs.initialize_key(temp_k)

    def _split(self) -> tuple[NoiseCipherState, NoiseCipherState]:
        k1, k2 = _noise_hkdf2(self._ck, b"")
        c1, c2 = NoiseCipherState(k1), NoiseCipherState(k2)
        return (c1, c2) if self._initiator else (c2, c1)

    def write_message_1(self, payload: bytes = b"") -> bytes:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        if not self._initiator:
            raise RuntimeError("only initiator writes message 1")
        self._mix_key_and_hash(self._psk)
        self._e_priv = self._x25519_cls.generate()
        e_pub = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub)
        self._mix_key(e_pub)
        ct = self._cs.encrypt_with_ad(self._h, payload)
        self._mix_hash(ct)
        return e_pub + ct

    def read_message_1(self, message: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        if self._initiator:
            raise RuntimeError("only responder reads message 1")
        if len(message) < 48:
            raise ValueError("truncated Noise message 1")
        self._mix_key_and_hash(self._psk)
        re_pub_bytes = message[:32]
        self._re_pub = X25519PublicKey.from_public_bytes(re_pub_bytes)
        self._mix_hash(re_pub_bytes)
        self._mix_key(re_pub_bytes)
        ct = message[32:]
        pt = self._cs.decrypt_with_ad(self._h, ct)
        self._mix_hash(ct)
        return pt

    def write_message_2(self, payload: bytes = b"") -> tuple[bytes, NoiseCipherState, NoiseCipherState]:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        if self._initiator or self._re_pub is None:
            raise RuntimeError("invalid state for message 2")
        self._e_priv = self._x25519_cls.generate()
        e_pub = self._e_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._mix_hash(e_pub)
        self._mix_key(e_pub)
        self._mix_key(self._e_priv.exchange(self._re_pub))
        ct = self._cs.encrypt_with_ad(self._h, payload)
        self._mix_hash(ct)
        enc_cs, dec_cs = self._split()
        return e_pub + ct, enc_cs, dec_cs

    def read_message_2(self, message: bytes) -> tuple[bytes, NoiseCipherState, NoiseCipherState]:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

        if not self._initiator or self._e_priv is None:
            raise RuntimeError("invalid state for message 2")
        if len(message) < 48:
            raise ValueError("truncated Noise message 2")
        re_pub_bytes = message[:32]
        re_pub = X25519PublicKey.from_public_bytes(re_pub_bytes)
        self._mix_hash(re_pub_bytes)
        self._mix_key(re_pub_bytes)
        self._mix_key(self._e_priv.exchange(re_pub))
        ct = message[32:]
        pt = self._cs.decrypt_with_ad(self._h, ct)
        self._mix_hash(ct)
        enc_cs, dec_cs = self._split()
        return pt, enc_cs, dec_cs


# ---- GATT & device info schemas --------------------------------------------

def _decode_esphome_uuid(parts: list[int], short_uuid: int) -> str:
    if short_uuid or len(parts) == 1:
        return f"{(short_uuid or parts[0]):08x}-0000-1000-8000-00805f9b34fb"
    if len(parts) == 2:
        h = f"{parts[0]:016x}{parts[1]:016x}"
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    return ""


@dataclass(frozen=True, slots=True)
class GattDescriptor:
    uuid: str
    handle: int


@dataclass(frozen=True, slots=True)
class GattCharacteristic:
    uuid: str
    handle: int
    properties: int = 0
    descriptors: list[GattDescriptor] = field(default_factory=list)

    @property
    def cccd_handle(self) -> int:
        for d in self.descriptors:
            du = d.uuid.lower()
            if du.startswith("00002902-") or du in ("2902", "0x2902"):
                return d.handle
        return 0


@dataclass(frozen=True, slots=True)
class GattService:
    uuid: str
    handle: int
    characteristics: list[GattCharacteristic] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class EspHomeDeviceInfo:
    name: str = ""
    friendly_name: str = ""
    mac_address: str = ""
    esphome_version: str = ""
    bluetooth_proxy_feature_flags: int = 0
    bluetooth_mac_address: str = ""
    api_version_major: int = 1
    api_version_minor: int = 10


@dataclass(frozen=True, slots=True)
class EspHomeServiceDef:
    name: str
    key: int


def _append_pb_uuids(uuids: list[int], wtype: int, val: int | memoryview) -> None:
    if wtype == 0:
        uuids.append(int(val))  # type: ignore[arg-type]
    elif wtype == 2:
        sub = val  # type: ignore[assignment]
        p = 0
        while p < len(sub):
            v, p = pb_decode_varint(sub, p)
            uuids.append(v)


def _parse_gatt_descriptor(raw: bytes | memoryview) -> GattDescriptor:
    uuids: list[int] = []
    handle = short_uuid = 0
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattDescriptor(uuid=_decode_esphome_uuid(uuids, short_uuid), handle=handle)


def _parse_gatt_characteristic(raw: bytes | memoryview) -> GattCharacteristic:
    uuids: list[int] = []
    handle = props = short_uuid = 0
    descs: list[GattDescriptor] = []
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 0:
            props = int(val)  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 2:
            descs.append(_parse_gatt_descriptor(val))  # type: ignore[arg-type]
        elif fnum == 5 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattCharacteristic(
        uuid=_decode_esphome_uuid(uuids, short_uuid),
        handle=handle,
        properties=props,
        descriptors=descs,
    )


def _parse_gatt_service(raw: bytes | memoryview) -> GattService:
    uuids: list[int] = []
    handle = short_uuid = 0
    chars: list[GattCharacteristic] = []
    for fnum, wtype, val in pb_iter_views(raw):
        if fnum == 1:
            _append_pb_uuids(uuids, wtype, val)
        elif fnum == 2 and wtype == 0:
            handle = int(val)  # type: ignore[arg-type]
        elif fnum == 3 and wtype == 2:
            chars.append(_parse_gatt_characteristic(val))  # type: ignore[arg-type]
        elif fnum == 4 and wtype == 0:
            short_uuid = int(val)  # type: ignore[arg-type]
    return GattService(
        uuid=_decode_esphome_uuid(uuids, short_uuid), handle=handle, characteristics=chars
    )


# ---- Async ESPHome Native API Client ----------------------------------------

_spawn_bg_task = spawn_bg_task


def _to_i32(val: int) -> int:
    v = val & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


_BLE_SUB_RAW_PAYLOAD = pb_field_varint(1, BLE_ADV_FLAG_RAW)


class EspHomeApiError(Exception):
    """Raised on ESPHome Native API connection, Noise handshake, or GATT errors."""

    __slots__ = ("error_code",)

    def __init__(self, message: str, *, error_code: int = 0) -> None:
        super().__init__(message)
        self.error_code = int(error_code)


_ORIG_OPEN_CONNECTION = asyncio.open_connection


class EspHomeProxyClient:
    """Async client for one ESPHome ``:6053`` node with Bluetooth Proxy & ADV-TX."""
    def __init__(
        self,
        host: str,
        port: int = 6053,
        *,
        noise_psk: str = "",
        name: str = "",
        client_info: str = "unihome-esphome-mesh",
        on_raw_adv: Callable[[str, Advertisement], None] | None = None,
        on_gatt_notify: Callable[[str, int, int, bytes], None] | None = None,
        on_disconnect: Callable[[str, str], None] | None = None,
        on_scanner_state: Callable[[str, int, int, int], None] | None = None,
        tracked_addrs: set[int] | frozenset[int] | Callable[[], set[int] | frozenset[int]] | None = None,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.noise_psk = (noise_psk or "").strip()
        self.name = name.strip() or f"{self.host}:{self.port}"
        self.client_info = client_info
        self._on_raw_adv = on_raw_adv
        self._on_gatt_notify = on_gatt_notify
        self._on_disconnect = on_disconnect
        self._on_scanner_state = on_scanner_state
        self._tracked_addrs = tracked_addrs

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._io_hub: Any = None
        self._native_conn_id: int = 0
        self._enc_cs: NoiseCipherState | None = None
        self._dec_cs: NoiseCipherState | None = None
        self._codec: Any = None
        self._rx_queue: deque[tuple[int, bytes]] = deque()
        self._rx_task: asyncio.Task[None] | None = None
        self._ping_task: asyncio.Task[None] | None = None
        self._sub_watchdog_task: asyncio.Task[None] | None = None
        self._sub_retry_delays: tuple[float, ...] = _SUBSCRIPTION_RETRY_DELAYS
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._write_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._session_gen: int = 0
        self._connected = False
        self._closing = False
        self._peer_disconnecting = False
        self._disconnect_fired = False
        self._ble_connected_addrs: set[int] = set()

        self.device_info_obj = EspHomeDeviceInfo(name=self.name, friendly_name=self.name)
        self.services: dict[str, EspHomeServiceDef] = {}
        self.connections_free: int = 0
        self.connections_limit: int = 0
        self.connections_reported: bool = False
        self.server_keepalive_interval: int = 0
        self.scanner_state: int | None = None
        self.scanner_mode: int | None = None
        self.scanner_configured_mode: int | None = None
        self.subscription_confirmed: bool = False
        self.subscription_conflict: bool = False
        self.last_ble_error: int = 0
        self._rtt_ms: float | None = None
        self.adv_count: int = 0
        self.last_error: str = ""

        self._adv_listeners: list[Callable[[Any], None]] = []
        self._conn_free_listeners: list[Callable[[int, int], None]] = []
        self._pending_one: dict[int, deque[asyncio.Future[bytes]]] = {}
        self._pending_conn: dict[int, asyncio.Future[tuple[bool, int, int]]] = {}
        self._pending_services: dict[int, tuple[list[GattService], asyncio.Future[list[GattService]]]] = {}
        self._pending_write: dict[tuple[int, int], asyncio.Future[None]] = {}
        self._pending_notify: dict[tuple[int, int], asyncio.Future[None]] = {}
        self._pending_list_services: asyncio.Future[bool] | None = None

    @property
    def connected(self) -> bool:
        return self._connected
    @property
    def ble_connected_addrs(self) -> frozenset[int]:
        return frozenset(self._ble_connected_addrs)
    @property
    def supports_active_ble(self) -> bool:
        return bool(self.device_info_obj.bluetooth_proxy_feature_flags & BLE_PROXY_FEATURE_ACTIVE_CONNECTIONS)
    @property
    def supports_remote_caching(self) -> bool:
        return bool(self.device_info_obj.bluetooth_proxy_feature_flags & BLE_PROXY_FEATURE_REMOTE_CACHING)
    @property
    def supports_scanner_state(self) -> bool:
        return bool(self.device_info_obj.bluetooth_proxy_feature_flags & BLE_PROXY_FEATURE_STATE_AND_MODE)
    @property
    def supports_adv_tx(self) -> bool:
        return "send_mesh_pdu" in self.services
    @property
    def rtt_ms(self) -> float | None:
        if self._connected and self._native_conn_id and self._io_hub is not None:
            fn = getattr(self._io_hub, "esphome_rtt_ms", None)
            if callable(fn):
                with contextlib.suppress(Exception):
                    hub_rtt = fn(self._native_conn_id)
                    if (
                        isinstance(hub_rtt, (int, float))
                        and not isinstance(hub_rtt, bool)
                        and math.isfinite(hub_rtt)
                        and hub_rtt > 0.0
                    ):
                        self._rtt_ms = float(hub_rtt)
        return self._rtt_ms

    @rtt_ms.setter
    def rtt_ms(self, value: float | None) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            self._rtt_ms = float(value)
        else:
            self._rtt_ms = None
    def _record_rtt(self, rtt_ms: float) -> None:
        sample = max(0.0, float(rtt_ms))
        if self._rtt_ms is None or (self._rtt_ms >= 35.0 and sample < 35.0):
            self._rtt_ms = sample
        else:
            self._rtt_ms = (1.0 - _RTT_EWMA_ALPHA) * self._rtt_ms + _RTT_EWMA_ALPHA * sample
    def _fire_disconnect(self, reason: str) -> None:
        if self._disconnect_fired or self._closing:
            return
        self._disconnect_fired = True
        if self._on_disconnect is not None:
            with contextlib.suppress(Exception):
                self._on_disconnect(self.name, reason)
    def _spawn_bg(self, coro: Any, *, name: str = "") -> None:
        _spawn_bg_task(self._bg_tasks, coro, name=name)
    async def _send_control_reply(self, msg_type: int, payload: bytes, *, close_after: bool = False) -> None:
        with contextlib.suppress(Exception):
            await self._write_and_drain([(msg_type, payload)], timeout=3.0, allow_closing=close_after)
        if close_after:
            self._connected = False
            self._fire_disconnect("peer requested disconnect")
            await self.close()
    def _reset_conn_fields(self) -> None:
        self._closing = False
        self._peer_disconnecting = False
        self._disconnect_fired = False
        self._ble_connected_addrs.clear()
        self.connections_free = 0
        self.connections_limit = 0
        self.connections_reported = False
        self.server_keepalive_interval = 0
        self.scanner_state = None
        self.scanner_mode = None
        self.scanner_configured_mode = None
        self.subscription_confirmed = False
        self.subscription_conflict = False
        self.last_ble_error = 0
    async def _open_and_hello(
        self, hello_pb: bytes, *, timeout: float, gen: int
    ) -> bytes:
        hub = None
        if asyncio.open_connection is _ORIG_OPEN_CONNECTION:
            from unihome.net.io_hub import get_io_hub

            hub = get_io_hub()
        if hub is not None:
            self._rx_queue.clear()
            self._enc_cs = None
            self._dec_cs = None
            self._codec = None

            def _on_frame(msg_type: int, payload: bytes) -> None:
                if gen == self._session_gen and self._connected:
                    self._dispatch_packet(msg_type, payload)

            def _on_ble_adv(mac_int: int, rssi: int, addr_type: int, raw_ad: bytes) -> None:
                if gen != self._session_gen or not self._connected:
                    return
                adv = parse_ad_structures(
                    mac_from_int(mac_int),
                    rssi,
                    raw_ad,
                    address_type=addr_type,
                    source_node=self.name,
                    rx_mono=time.monotonic(),
                )
                self._emit_adv(adv)

            def _on_disconnected(reason: str) -> None:
                if gen != self._session_gen:
                    return
                self._native_conn_id = 0
                self._io_hub = None
                self._connected = False
                self._ble_connected_addrs.clear()
                self.last_error = reason
                self._cancel_subscription_watchdog()
                self._fail_pending(EspHomeApiError(f"disconnected: {reason}"))
                self._fire_disconnect(reason)

            try:
                cid = await hub.open_esphome(
                    self.host,
                    self.port,
                    noise_psk=self.noise_psk or None,
                    connect_timeout=timeout,
                    on_frame=_on_frame,
                    on_ble_adv=_on_ble_adv,
                    on_disconnected=_on_disconnected,
                    tracked_provider=self._current_tracked_addrs,
                )
            except Exception as exc:
                if self.noise_psk and "plaintext" in str(exc).lower():
                    raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect") from exc
                raise
            self._io_hub = hub
            self._native_conn_id = cid
            self._connected = True
            t0 = time.monotonic()
            hello_resp = await self._request_one(MSG_HELLO_REQ, hello_pb, MSG_HELLO_RESP, timeout=timeout)
            self._record_rtt((time.monotonic() - t0) * 1000.0)
            return hello_resp

        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port),
            timeout=timeout,
        )
        configure_tcp_socket(self._writer)
        self._rx_queue.clear()
        self._enc_cs = None
        self._dec_cs = None
        self._codec = _ESPHOME_STREAM_CODEC_CLS(bool(self.noise_psk))
        if self.noise_psk:
            await asyncio.wait_for(self._noise_handshake(), timeout=timeout)

        self._connected = True
        self._rx_task = asyncio.create_task(self._rx_loop(gen), name=f"esphome-rx-{self.name}")

        t0 = time.monotonic()
        hello_resp = await self._request_one(MSG_HELLO_REQ, hello_pb, MSG_HELLO_RESP, timeout=timeout)
        self._record_rtt((time.monotonic() - t0) * 1000.0)
        return hello_resp
    async def connect(self, timeout: float = 10.0, *, login: bool = True) -> EspHomeDeviceInfo:
        del login
        async with self._connect_lock:
            if (
                self._writer is not None
                or self._native_conn_id
                or self._connected
                or self._rx_task is not None
                or self._ping_task is not None
            ):
                await self._close_impl()
            self._session_gen += 1
            gen = self._session_gen
            self._reset_conn_fields()
            try:
                hello_pb = pb_field_str(1, self.client_info) + pb_field_varint(2, 1) + pb_field_varint(3, 10)
                hello_resp = await self._open_and_hello(hello_pb, timeout=timeout, gen=gen)
                api_maj, api_min, server_name = 1, 10, self.name
                for fnum, wtype, val in pb_iter_views(hello_resp):
                    if fnum == 1 and wtype == 0:
                        api_maj = int(val)  # type: ignore[arg-type]
                    elif fnum == 2 and wtype == 0:
                        api_min = int(val)  # type: ignore[arg-type]
                    elif fnum == 4 and wtype == 2:
                        server_name = bytes(val).decode("utf-8", "replace") or server_name  # type: ignore[arg-type]
                    elif fnum == 5 and wtype == 0:
                        self.server_keepalive_interval = int(val)  # type: ignore[arg-type]

                if (api_maj, api_min) < (1, 10):
                    with contextlib.suppress(TimeoutError):
                        await self._request_one(MSG_CONNECT_REQ, b"", MSG_CONNECT_RESP, timeout=3.0)

                t_info = time.monotonic()
                info_raw = await self._request_one(MSG_DEVICE_INFO_REQ, b"", MSG_DEVICE_INFO_RESP, timeout=timeout)
                self._record_rtt((time.monotonic() - t_info) * 1000.0)
                name, mac, ver, bt_flags, bt_mac = server_name, "", "", 0, ""
                for fnum, wtype, val in pb_iter_views(info_raw):
                    if fnum == 2 and wtype == 2:
                        name = bytes(val).decode("utf-8", "replace") or name  # type: ignore[arg-type]
                    elif fnum == 3 and wtype == 2:
                        mac = bytes(val).decode("utf-8", "replace")  # type: ignore[arg-type]
                    elif fnum == 4 and wtype == 2:
                        ver = bytes(val).decode("utf-8", "replace")  # type: ignore[arg-type]
                    elif fnum == 15 and wtype == 0:
                        bt_flags = int(val)  # type: ignore[arg-type]
                    elif fnum == 18 and wtype == 2:
                        bt_mac = bytes(val).decode("utf-8", "replace")  # type: ignore[arg-type]

                self.name = name or self.name
                self.device_info_obj = EspHomeDeviceInfo(
                    name=self.name,
                    friendly_name=self.name,
                    mac_address=mac,
                    esphome_version=ver,
                    bluetooth_proxy_feature_flags=bt_flags,
                    bluetooth_mac_address=bt_mac,
                    api_version_major=api_maj,
                    api_version_minor=api_min,
                )
                await self._discover_services(timeout=min(timeout, 5.0))
                if not self._native_conn_id:
                    self._ping_task = asyncio.create_task(self._ping_loop(gen), name=f"esphome-ping-{self.name}")
                self.last_error = ""
                return self.device_info_obj
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
                self.last_error = detail
                await self._close_impl()
                raise EspHomeApiError(f"{self.name}: {detail}") from exc
            except BaseException:
                await self._close_impl()
                raise
    async def device_info(self) -> EspHomeDeviceInfo:
        """Compatibility helper matching ``aioesphomeapi.APIClient.device_info``."""
        return self.device_info_obj
    async def list_entities_services(self) -> tuple[list[Any], list[EspHomeServiceDef]]:
        """Compatibility helper returning ``([], list(services.values()))``."""
        return [], list(self.services.values())
    def subscribe_states(self, _cb: Any) -> Callable[[], None]:
        return lambda: None
    def subscribe_bluetooth_le_raw_advertisements(
        self, cb: Callable[[Any], None]
    ) -> Callable[[], None]:
        self._adv_listeners.append(cb)
        return lambda: self._adv_listeners.remove(cb) if cb in self._adv_listeners else None
    def subscribe_bluetooth_connections_free(
        self, cb: Callable[[int, int], None]
    ) -> Callable[[], None]:
        self._conn_free_listeners.append(cb)
        return lambda: (
            self._conn_free_listeners.remove(cb) if cb in self._conn_free_listeners else None
        )
    async def disconnect(self) -> None:
        await self.close()
    async def _noise_handshake(self) -> None:
        assert self._reader is not None and self._writer is not None
        read_fn = getattr(self._reader, "read", None)
        if callable(read_fn):
            codec = self._codec
            if codec is None or not codec.is_noise():
                codec = _ESPHOME_STREAM_CODEC_CLS(True)
                self._codec = codec
            try:
                init_wire = codec.start_handshake(self.noise_psk)
            except ValueError as exc:
                raise EspHomeApiError(str(exc)) from exc
            self._writer.write(init_wire)
            await self._writer.drain()

            while not codec.is_ready():
                chunk = await read_fn(4096)
                if not chunk:
                    raise asyncio.IncompleteReadError(b"", 3)
                try:
                    if codec.complete_handshake(chunk):
                        break
                except ValueError as exc:
                    msg = str(exc)
                    if "plaintext" in msg:
                        raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect") from exc
                    raise EspHomeApiError(msg) from exc
            try:
                trailing = codec.feed_bytes(b"")
            except ValueError as exc:
                raise EspHomeApiError(str(exc)) from exc
            if trailing:
                self._rx_queue.extend(trailing)
            return

        self._codec = None
        psk = decode_noise_psk(self.noise_psk)
        hs = NoiseNNpsk0Handshake(psk, initiator=True)
        msg1 = hs.write_message_1(b"")
        frame1_len = len(msg1) + 1
        frame1_hdr = _ST_NOISE_FRAME_HDR.pack(0x01, frame1_len & 0xFFFF)
        self._writer.write(NOISE_CLIENT_HELLO + frame1_hdr + b"\x00" + msg1)
        await self._writer.drain()

        srv_hello = await self._read_noise_raw_frame()
        if not srv_hello or srv_hello[0] != 0x01:
            raise EspHomeApiError("invalid Noise ServerHello from ESPHome")
        srv_hs = await self._read_noise_raw_frame()
        if not srv_hs:
            raise EspHomeApiError("empty Noise handshake response")
        if srv_hs[0] != 0x00:
            reason = srv_hs[1:].decode("utf-8", "replace")
            raise EspHomeApiError(f"Noise handshake rejected: {reason}")
        _, self._enc_cs, self._dec_cs = hs.read_message_2(srv_hs[1:])
    async def _read_noise_raw_frame(self) -> bytes:
        assert self._reader is not None
        hdr = await self._reader.readexactly(3)
        if hdr[0] == 0x00:
            raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect")
        if hdr[0] != 0x01:
            raise EspHomeApiError(f"unexpected Noise indicator byte: 0x{hdr[0]:02x}")
        length = (hdr[1] << 8) | hdr[2]
        return await self._reader.readexactly(length)
    async def _finish_varint_stream(self, first_byte: int, second_byte: int | None = None) -> tuple[int, bool]:
        assert self._reader is not None
        result = first_byte & 0x7F
        shift = 7
        consumed_second = False
        if (first_byte & 0x80) == 0:
            return result, False
        if second_byte is not None:
            consumed_second = True
            result |= (second_byte & 0x7F) << shift
            if (second_byte & 0x80) == 0:
                return result, True
            shift += 7
        while shift <= 21:
            b = (await self._reader.readexactly(1))[0]
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result, consumed_second
            shift += 7
        raise EspHomeApiError("plaintext varint overflow")
    async def _read_packet(self) -> tuple[int, bytes | memoryview]:
        assert self._reader is not None
        reader = self._reader
        dec_cs = self._dec_cs
        if dec_cs is not None:
            buf = getattr(reader, "_buffer", None)
            wait_fn = getattr(reader, "_wait_for_data", None)
            if isinstance(buf, bytearray) and callable(wait_fn):
                exc = getattr(reader, "_exception", None)
                if exc is not None:
                    raise exc
                while len(buf) < 3:
                    if getattr(reader, "_eof", False):
                        incomplete = bytes(buf)
                        buf.clear()
                        raise asyncio.IncompleteReadError(incomplete, 3)
                    await wait_fn("_read_packet")
                ind = buf[0]
                if ind == 0x00:
                    raise EspHomeApiError("device uses plaintext API; clear noise_psk to connect")
                if ind != 0x01:
                    raise EspHomeApiError(f"unexpected Noise indicator byte: 0x{ind:02x}")
                length = (buf[1] << 8) | buf[2]
                total = 3 + length
                while len(buf) < total:
                    if getattr(reader, "_eof", False):
                        del buf[:3]
                        incomplete = bytes(buf)
                        buf.clear()
                        raise asyncio.IncompleteReadError(incomplete, length)
                    await wait_fn("_read_packet")
                mv = memoryview(buf)
                slice_mv: memoryview | None = None
                try:
                    slice_mv = mv[3:total]
                    plain = dec_cs.decrypt_with_ad(b"", slice_mv)
                finally:
                    if slice_mv is not None:
                        slice_mv.release()
                    mv.release()
                    if len(buf) == total:
                        buf.clear()
                    else:
                        del buf[:total]
                resume_fn = getattr(reader, "_maybe_resume_transport", None)
                if callable(resume_fn):
                    resume_fn()
            else:
                ct = await self._read_noise_raw_frame()
                plain = dec_cs.decrypt_with_ad(b"", ct)
            if len(plain) < 4:
                raise EspHomeApiError("decrypted Noise frame too short")
            msg_type, msg_len = _NOISE_DATA_HDR.unpack_from(plain, 0)
            if 4 + msg_len > len(plain):
                raise EspHomeApiError(f"truncated Noise payload ({len(plain) - 4} < {msg_len})")
            return msg_type, memoryview(plain)[4:4 + msg_len]

        try:
            hdr = await reader.readexactly(3)
        except asyncio.IncompleteReadError as exc:
            if exc.partial and exc.partial[0] == 0x01:
                raise EspHomeApiError("device requires Noise encryption key") from exc
            raise
        preamble, b1, b2 = hdr[0], hdr[1], hdr[2]
        if preamble == 0x01:
            raise EspHomeApiError("device requires Noise encryption key")
        if preamble != 0x00:
            raise EspHomeApiError(f"invalid plaintext preamble: 0x{preamble:02x}")
        if (b1 & 0x80) == 0 and (b2 & 0x80) == 0:
            msg_len, msg_type = b1, b2
        elif (b1 & 0x80) == 0:
            msg_len = b1
            msg_type, _ = await self._finish_varint_stream(b2)
        else:
            msg_len, _ = await self._finish_varint_stream(b1, b2)
            t0 = (await reader.readexactly(1))[0]
            msg_type, _ = await self._finish_varint_stream(t0)
        if msg_len > 65535:
            raise EspHomeApiError(f"frame too large: {msg_len}")
        payload = await reader.readexactly(msg_len) if msg_len else b""
        return msg_type, payload
    def _send_packet(self, msg_type: int, payload: bytes, *, allow_closing: bool = False) -> None:
        if not self._connected and not allow_closing:
            raise EspHomeApiError("not connected")
        if len(payload) > 65500:
            raise EspHomeApiError(f"payload too large: {len(payload)}")
        if self._native_conn_id and self._io_hub is not None:
            try:
                self._io_hub.send_esphome(self._native_conn_id, msg_type, payload)
            except Exception as exc:
                raise EspHomeApiError(str(exc)) from exc
            return
        if self._writer is None:
            raise EspHomeApiError("not connected")
        if self._enc_cs is not None:
            data_hdr = _NOISE_DATA_HDR.pack(msg_type & 0xFFFF, len(payload) & 0xFFFF)
            ct = self._enc_cs.encrypt_with_ad(b"", data_hdr if not payload else data_hdr + payload)
            self._writer.write(_ST_NOISE_FRAME_HDR.pack(0x01, len(ct) & 0xFFFF) + ct)
            return
        codec = self._codec
        if codec is None:
            if self.noise_psk:
                raise EspHomeApiError("Noise handshake not completed")
            codec = _ESPHOME_STREAM_CODEC_CLS(False)
            self._codec = codec
        try:
            wire = codec.encode_frame(msg_type, payload)
        except ValueError as exc:
            raise EspHomeApiError(str(exc)) from exc
        self._writer.write(wire)
    async def _write_and_drain(
        self,
        packets: list[tuple[int, bytes]],
        *,
        timeout: float = 10.0,
        allow_closing: bool = False,
    ) -> None:
        async with self._write_lock:
            if not self._connected and not allow_closing:
                raise EspHomeApiError("not connected")
            if self._native_conn_id and self._io_hub is not None:
                for msg_type, payload in packets:
                    self._send_packet(msg_type, payload, allow_closing=allow_closing)
                return
            if self._writer is None:
                raise EspHomeApiError("not connected")
            for msg_type, payload in packets:
                self._send_packet(msg_type, payload, allow_closing=allow_closing)
            await asyncio.wait_for(self._writer.drain(), timeout=timeout)
    @staticmethod
    def _supersede_future(fut: asyncio.Future[Any] | None) -> None:
        if fut is not None and not fut.done():
            fut.set_exception(EspHomeApiError("superseded by newer request"))
    async def _request_one(self, req_type: int, payload: bytes, resp_type: int, timeout: float = 5.0) -> bytes:
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        waiters = self._pending_one.get(resp_type)
        if waiters is None:
            waiters = deque()
            self._pending_one[resp_type] = waiters
        waiters.append(fut)
        try:
            await self._write_and_drain([(req_type, payload)], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            cur_waiters = self._pending_one.get(resp_type)
            if cur_waiters is not None:
                with contextlib.suppress(ValueError):
                    cur_waiters.remove(fut)
                if not cur_waiters:
                    self._pending_one.pop(resp_type, None)
            if fut.done() and not fut.cancelled():
                fut.exception()
    async def _discover_services(self, timeout: float = 5.0) -> None:
        self.services.clear()
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending_list_services = fut
        try:
            await self._write_and_drain([(MSG_LIST_ENTITIES_REQ, b"")], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            pass
        finally:
            if self._pending_list_services is fut:
                self._pending_list_services = None
            if fut.done() and not fut.cancelled():
                fut.exception()
    def _cancel_subscription_watchdog(self) -> None:
        task = self._sub_watchdog_task
        self._sub_watchdog_task = None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
    def _arm_subscription_watchdog(self) -> None:
        self._cancel_subscription_watchdog()
        if not self.supports_scanner_state or not self._connected or self._closing or self.subscription_confirmed:
            return
        task = asyncio.create_task(
            self._subscription_watchdog_loop(),
            name=f"esphome-adv-watchdog-{self.name}",
        )
        self._sub_watchdog_task = task

        def _done(t: asyncio.Task[None]) -> None:
            if self._sub_watchdog_task is t:
                self._sub_watchdog_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
    async def _subscription_watchdog_loop(self) -> None:
        """Resubscribe BLE advertisements until `BluetoothScannerStateResponse` confirms the slot."""
        attempt = 0
        delays = self._sub_retry_delays or _SUBSCRIPTION_RETRY_DELAYS
        try:
            while self._connected and not self._closing and not self.subscription_confirmed:
                delay = delays[min(attempt, len(delays) - 1)]
                await asyncio.sleep(delay)
                if not self._connected or self._closing or self.subscription_confirmed:
                    return
                self.subscription_conflict = True
                if attempt == 0:
                    _LOG.warning(
                        "%s: no BluetoothScannerStateResponse %.0fs after subscribing; "
                        "another client or stale session may hold the single BLE advertisement slot; resubscribing",
                        self.name,
                        delay,
                    )
                else:
                    _LOG.debug(
                        "%s: awaiting BluetoothScannerStateResponse (attempt %d); resubscribing",
                        self.name,
                        attempt + 1,
                    )
                try:
                    await self._write_and_drain(
                        [(MSG_BLE_SUB_ADV_REQ, _BLE_SUB_RAW_PAYLOAD)],
                        timeout=5.0,
                    )
                except EspHomeApiError as exc:
                    _LOG.debug("%s: advertisement resubscribe stopped: %s", self.name, exc)
                    return
                except Exception as exc:
                    _LOG.debug("%s: advertisement resubscribe failed (%s); retrying", self.name, exc)
                attempt += 1
        except asyncio.CancelledError:
            return
    async def _subscribe_ble_packets(self, packets: list[tuple[int, bytes]]) -> None:
        self._cancel_subscription_watchdog()
        self.subscription_confirmed = False
        self.subscription_conflict = False
        await self._write_and_drain(packets, timeout=10.0)
        self._arm_subscription_watchdog()
    async def subscribe_ble_adv(self) -> None:
        """Subscribe to raw BLE advertisements (`flags=1`) and arm stale-slot watchdog when supported."""
        await self._subscribe_ble_packets([(MSG_BLE_SUB_ADV_REQ, _BLE_SUB_RAW_PAYLOAD)])
    async def subscribe_bluetooth(self) -> None:
        """Subscribe to raw BLE advertisements (``flags=1``) and connection slot counts."""
        await self._subscribe_ble_packets(
            [
                (MSG_BLE_CONN_FREE_SUB_REQ, b""),
                (MSG_BLE_SUB_ADV_REQ, _BLE_SUB_RAW_PAYLOAD),
            ]
        )

    async def ble_connect(
        self,
        address: int,
        *,
        address_type: int = 0,
        use_cache: bool = False,
        timeout: float = 15.0,
    ) -> int:
        fut: asyncio.Future[tuple[bool, int, int]] = asyncio.get_running_loop().create_future()
        self._supersede_future(self._pending_conn.get(address))
        self._pending_conn[address] = fut
        self.last_ble_error = 0
        req_type = BLE_REQ_CONNECT_V3_WITH_CACHE if use_cache else BLE_REQ_CONNECT_V3_WITHOUT_CACHE
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, req_type)
            + pb_field_varint(3, 1)
            + pb_field_varint(4, address_type, force=True)
        )
        request_sent = False
        try:
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=min(timeout, 10.0))
            request_sent = True
            connected, mtu, err = await asyncio.wait_for(fut, timeout=timeout)
            if not connected or err != 0:
                self.last_ble_error = err
                if connected and self._connected:
                    with contextlib.suppress(Exception):
                        await self.ble_disconnect(address)
                raise EspHomeApiError(
                    f"BLE connect failed (connected={connected}, err={err}, hci=0x{err & 0xFF:02X})",
                    error_code=err,
                )
            self.last_ble_error = 0
            return mtu or 23
        except TimeoutError:
            if request_sent and self._connected:
                with contextlib.suppress(Exception):
                    await self.ble_disconnect(address)
            raise
        except asyncio.CancelledError:
            if request_sent and self._connected:
                with contextlib.suppress(BaseException):
                    await finish_cleanup(self.ble_disconnect(address), grace=3.0)
            raise
        finally:
            if self._pending_conn.get(address) is fut:
                self._pending_conn.pop(address, None)
            if fut.done() and not fut.cancelled():
                fut.exception()
    async def ble_disconnect(self, address: int) -> None:
        if not self._connected:
            return
        payload = pb_field_varint(1, address) + pb_field_varint(2, BLE_REQ_DISCONNECT)
        with contextlib.suppress(Exception):
            await self._write_and_drain([(MSG_BLE_DEVICE_REQ, payload)], timeout=5.0)
    async def ble_get_services(self, address: int, timeout: float = 10.0) -> list[GattService]:
        fut: asyncio.Future[list[GattService]] = asyncio.get_running_loop().create_future()
        old = self._pending_services.get(address)
        if old is not None:
            self._supersede_future(old[1])
        self._pending_services[address] = ([], fut)
        try:
            await self._write_and_drain([(MSG_BLE_GATT_SERVICES_REQ, pb_field_varint(1, address))], timeout=timeout)
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            entry = self._pending_services.get(address)
            if entry is not None and entry[1] is fut:
                self._pending_services.pop(address, None)
            if fut.done() and not fut.cancelled():
                fut.exception()
    async def _await_gatt_ack(
        self,
        pending: dict[tuple[int, int], asyncio.Future[None]],
        key: tuple[int, int],
        msg_type: int,
        payload: bytes,
        timeout: float,
    ) -> None:
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._supersede_future(pending.get(key))
        pending[key] = fut
        try:
            await self._write_and_drain([(msg_type, payload)], timeout=timeout)
            await asyncio.wait_for(fut, timeout=timeout)
        finally:
            if pending.get(key) is fut:
                pending.pop(key, None)
            if fut.done() and not fut.cancelled():
                fut.exception()
    async def ble_start_notify(self, address: int, handle: int, *, enable: bool = True, timeout: float = 6.0) -> None:
        payload = pb_field_varint(1, address) + pb_field_varint(2, handle) + pb_field_varint(3, 1 if enable else 0)
        await self._await_gatt_ack(self._pending_notify, (address, handle), MSG_BLE_GATT_NOTIFY_REQ, payload, timeout)
    async def ble_write_gatt(
        self,
        address: int,
        handle: int,
        data: bytes,
        *,
        response: bool = False,
        timeout: float = 6.0,
    ) -> None:
        payload = (
            pb_field_varint(1, address)
            + pb_field_varint(2, handle)
            + pb_field_varint(3, 1 if response else 0)
            + pb_field_bytes(4, data, force=True)
        )
        if not response:
            await self._write_and_drain([(MSG_BLE_GATT_WRITE_REQ, payload)], timeout=timeout)
            return
        await self._await_gatt_ack(self._pending_write, (address, handle), MSG_BLE_GATT_WRITE_REQ, payload, timeout)
    async def ble_write_descriptor(self, address: int, handle: int, data: bytes, *, timeout: float = 6.0) -> None:
        payload = pb_field_varint(1, address) + pb_field_varint(2, handle) + pb_field_bytes(3, data, force=True)
        await self._await_gatt_ack(self._pending_write, (address, handle), MSG_BLE_GATT_WRITE_DESC_REQ, payload, timeout)
    async def send_adv_mesh_pdu(self, net_pdu: bytes | Sequence[bytes]) -> bool:
        """Invoke ESPHome ``send_mesh_pdu`` service to broadcast one or more raw ``0x2A`` Mesh ADVs."""
        svc = self.services.get("send_mesh_pdu")
        if svc is None or not self._connected:
            return False
        raw_iter: Sequence[bytes | bytearray] = (
            (net_pdu,) if isinstance(net_pdu, (bytes, bytearray)) else net_pdu
        )
        pdu_list = [
            b
            for p in raw_iter
            if 1 <= len(b := (p if type(p) is bytes else bytes(p))) <= 29
        ]
        if not pdu_list:
            return False
        svc_hdr = pb_field_fixed32(1, svc.key, force=True)
        packets = [
            (MSG_EXECUTE_SERVICE_REQ, svc_hdr + pb_field_bytes(2, pb_field_str(4, pdu.hex(), force=True)))
            for pdu in pdu_list
        ]
        for idx in range(0, len(packets), 16):
            await self._write_and_drain(packets[idx : idx + 16], timeout=5.0)
        return True
    async def execute_service(self, service: EspHomeServiceDef | str, data: dict[str, Any] | None = None) -> bool:
        """Invoke a discovered ESPHome user service by definition or name."""
        svc = self.services.get(service) if isinstance(service, str) else service
        if svc is None or not self._connected:
            return False
        if svc.name == "send_mesh_pdu" and data:
            pdus = data.get("net_pdus")
            if isinstance(pdus, Sequence) and not isinstance(pdus, (bytes, bytearray, str)):
                return await self.send_adv_mesh_pdu(pdus)
            pdu = data.get("net_pdu")
            if isinstance(pdu, (bytes, bytearray)):
                return await self.send_adv_mesh_pdu(pdu)
            pdu_hex = str(data.get("pdu_hex") or "")
            if pdu_hex:
                return await self.send_adv_mesh_pdu(bytes.fromhex(pdu_hex))
        parts: list[bytes] = [pb_field_fixed32(1, svc.key, force=True)]
        if data:
            for val in data.values():
                if isinstance(val, bool):
                    parts.append(pb_field_bytes(2, pb_field_varint(1, 1 if val else 0, force=True)))
                elif isinstance(val, int):
                    parts.append(
                        pb_field_bytes(
                            2,
                            pb_field_varint(2, val, force=True) + pb_field_sint32(5, val, force=True),
                        )
                    )
                elif isinstance(val, float):
                    if not math.isfinite(val):
                        raise ValueError(f"non-finite float argument for service {svc.name!r}: {val!r}")
                    parts.append(pb_field_bytes(2, pb_field_float32(3, val, force=True)))
                elif isinstance(val, str):
                    parts.append(pb_field_bytes(2, pb_field_str(4, val, force=True)))
        req_pb = parts[0] if len(parts) == 1 else b"".join(parts)
        await self._write_and_drain([(MSG_EXECUTE_SERVICE_REQ, req_pb)], timeout=5.0)
        return True
    def _effective_ping_timing(self) -> tuple[float, float]:
        """Return `(ping_interval_s, pong_timeout_s)` honoring `HelloResponse.keepalive_interval`."""
        if self.server_keepalive_interval > 0:
            ping_interval = max(15.0, float(self.server_keepalive_interval))
            pong_timeout = max(8.0, min(1.5 * ping_interval, 300.0))
            return ping_interval, pong_timeout
        return _PING_INTERVAL_S, _PING_TIMEOUT_S
    async def _ping_loop(self, gen: int | None = None) -> None:
        if gen is None:
            gen = self._session_gen
        try:
            while gen == self._session_gen and self._connected and not self._closing:
                ping_interval, pong_timeout = self._effective_ping_timing()
                await asyncio.sleep(ping_interval)
                if gen != self._session_gen or not self._connected or self._closing:
                    break
                t0 = time.monotonic()
                await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=pong_timeout)
                rtt_ms = (time.monotonic() - t0) * 1000.0
                if rtt_ms >= 35.0 and gen == self._session_gen and self._connected and not self._closing:
                    with contextlib.suppress(Exception):
                        tw = time.monotonic()
                        await self._request_one(MSG_PING_REQ, b"", MSG_PING_RESP, timeout=min(pong_timeout, 1.5))
                        rtt_ms = min(rtt_ms, (time.monotonic() - tw) * 1000.0)
                self._record_rtt(rtt_ms)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if gen != self._session_gen:
                return
            reason = f"ping timeout: {exc}"
            self.last_error = reason
            self._connected = False
            self._fire_disconnect(reason)
            await self.close()
    async def _rx_loop(self, gen: int | None = None) -> None:
        if gen is None:
            gen = self._session_gen
        reason = "closed"
        try:
            while gen == self._session_gen and self._rx_queue and self._connected and not self._closing:
                msg_type, payload = self._rx_queue.popleft()
                self._dispatch_packet(msg_type, payload)
            reader = self._reader
            codec = self._codec
            read_fn = getattr(reader, "read", None) if reader is not None else None
            if (
                codec is not None
                and codec.is_ready()
                and self._dec_cs is None
                and callable(read_fn)
            ):
                while gen == self._session_gen and self._connected and not self._closing:
                    chunk = await read_fn(65536)
                    if not chunk:
                        raise asyncio.IncompleteReadError(b"", 1)
                    try:
                        frames = codec.feed_bytes(chunk)
                    except ValueError as exc:
                        raise EspHomeApiError(str(exc)) from exc
                    for msg_type, payload in frames:
                        if gen != self._session_gen or not self._connected or self._closing:
                            break
                        self._dispatch_packet(msg_type, payload)
            else:
                while gen == self._session_gen and self._connected and not self._closing:
                    msg_type, payload = await self._read_packet()
                    self._dispatch_packet(msg_type, payload)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            if gen == self._session_gen:
                self.last_error = reason
        finally:
            if gen == self._session_gen:
                self._connected = False
                self._ble_connected_addrs.clear()
                self._cancel_subscription_watchdog()
                ping_task, self._ping_task = self._ping_task, None
                if ping_task is not None:
                    if not ping_task.done():
                        ping_task.cancel()
                    elif not ping_task.cancelled():
                        ping_task.exception()
                writer = self._writer
                if writer is not None and not self._closing and not self._peer_disconnecting:
                    self._writer = None
                    await finish_cleanup(safe_close_writer(writer, timeout=2.0), grace=2.5)
                self._fail_pending(EspHomeApiError(f"disconnected: {reason}"))
                self._fire_disconnect(reason)
    def _emit_adv(self, adv: Advertisement) -> None:
        self.adv_count += 1
        if self._on_raw_adv is not None:
            with contextlib.suppress(Exception):
                self._on_raw_adv(self.name, adv)
        listeners = self._adv_listeners
        if listeners:
            for cb in tuple(listeners):
                with contextlib.suppress(Exception):
                    cb([adv])
    def set_tracked_addrs(
        self,
        tracked_addrs: set[int] | frozenset[int] | Callable[[], set[int] | frozenset[int]] | None,
    ) -> None:
        self._tracked_addrs = tracked_addrs
        if self._native_conn_id and self._io_hub is not None:
            self._io_hub.refresh_tracked_macs()
    def _current_tracked_addrs(self) -> set[int] | frozenset[int] | None:
        t = self._tracked_addrs
        return t() if callable(t) else t
    def _dispatch_raw_adv_resp(self, payload: bytes | memoryview) -> None:
        now = time.monotonic()
        tracked = self._current_tracked_addrs()
        raw_payload = payload if isinstance(payload, (bytes, bytearray)) else bytes(payload)
        for addr, rssi, atype, raw_bytes in _DECODE_ESPHOME_RAW_ADVS(
            raw_payload, True, tracked if tracked else None
        ):
            adv = parse_ad_structures(
                mac_from_int(addr),
                rssi,
                raw_bytes,
                address_type=atype,
                source_node=self.name,
                rx_mono=now,
            )
            self._emit_adv(adv)
    def _dispatch_packet(self, msg_type: int, payload: bytes | memoryview) -> None:
        try:
            self._dispatch_packet_inner(msg_type, payload)
        except (ValueError, struct.error) as exc:
            _LOG.warning(
                "esphome %s: dropping malformed frame msg_type=%d: %s",
                self.name,
                msg_type,
                exc,
            )
    def _dispatch_packet_inner(self, msg_type: int, payload: bytes | memoryview) -> None:
        if msg_type == MSG_BLE_RAW_ADV_RESP:
            self._dispatch_raw_adv_resp(payload)
            return
        if msg_type == MSG_BLE_GATT_NOTIFY_DATA_RESP:
            addr = handle = 0
            data_mv: memoryview | None = None
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 2:
                    data_mv = val  # type: ignore[assignment]
            if self._on_gatt_notify is not None and addr and handle and data_mv is not None:
                with contextlib.suppress(Exception):
                    self._on_gatt_notify(self.name, addr, handle, bytes(data_mv))
            return
        if msg_type == MSG_PING_REQ:
            self._spawn_bg(self._send_control_reply(MSG_PING_RESP, b""), name=f"esphome-pong-{self.name}")
            return
        if msg_type == MSG_DISCONNECT_REQ:
            self._connected = False
            self._peer_disconnecting = True
            self._spawn_bg(
                self._send_control_reply(MSG_DISCONNECT_RESP, b"", close_after=True),
                name=f"esphome-disc-resp-{self.name}",
            )
            return
        if msg_type in self._pending_one:
            waiters = self._pending_one[msg_type]
            raw_payload = payload if isinstance(payload, bytes) else bytes(payload)
            while waiters:
                fut = waiters.popleft()
                if not fut.done():
                    fut.set_result(raw_payload)
                    break
            if not waiters:
                self._pending_one.pop(msg_type, None)
            return
        if msg_type == MSG_LIST_ENTITIES_SERVICE_RESP:
            sname, skey = "", 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 2:
                    sname = bytes(val).decode("utf-8", "replace")  # type: ignore[arg-type]
                elif fnum == 2:
                    if wtype == 5:
                        skey = _U32_LE.unpack_from(val, 0)[0]  # type: ignore[arg-type]
                    elif wtype == 0:
                        skey = int(val)  # type: ignore[arg-type]
            if sname and (sname == "send_mesh_pdu" or sname in self.services or len(self.services) < 32):
                self.services[sname] = EspHomeServiceDef(name=sname, key=skey)
            return
        if msg_type == MSG_LIST_ENTITIES_DONE:
            if self._pending_list_services is not None and not self._pending_list_services.done():
                self._pending_list_services.set_result(True)
            return
        if msg_type == MSG_BLE_LE_ADV_RESP:
            raw_le = payload if isinstance(payload, bytes) else bytes(payload)
            for adv in parse_esphome_message(
                MSG_BLE_LE_ADV_RESP, raw_le, source_node=self.name, rx_mono=time.monotonic()
            ):
                self._emit_adv(adv)
            return
        if msg_type == MSG_BLE_SCANNER_STATE_RESP:
            state = mode = cfg_mode = 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    state = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    mode = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 0:
                    cfg_mode = int(val)  # type: ignore[arg-type]
            self.scanner_state = state
            self.scanner_mode = mode
            self.scanner_configured_mode = cfg_mode
            self.subscription_confirmed = True
            self.subscription_conflict = False
            self._cancel_subscription_watchdog()
            if self._on_scanner_state is not None:
                with contextlib.suppress(Exception):
                    self._on_scanner_state(self.name, state, mode, cfg_mode)
            return
        if msg_type == MSG_BLE_CONN_FREE_RESP:
            free_val = self.connections_free
            limit_val = self.connections_limit
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    free_val = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    limit_val = int(val)  # type: ignore[arg-type]
            self.connections_free = free_val
            self.connections_limit = limit_val
            self.connections_reported = True
            if self._conn_free_listeners:
                for cb in tuple(self._conn_free_listeners):
                    with contextlib.suppress(Exception):
                        cb(self.connections_free, self.connections_limit)
            return
        if msg_type == MSG_BLE_DEVICE_CONN_RESP:
            addr, conn, mtu, err = 0, False, 23, 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    conn = bool(val)
                elif fnum == 3 and wtype == 0:
                    mtu = int(val)  # type: ignore[arg-type]
                elif fnum == 4 and wtype == 0:
                    err = _to_i32(int(val))  # type: ignore[arg-type]
            self.last_ble_error = err
            if conn:
                self._ble_connected_addrs.add(addr)
            else:
                self._ble_connected_addrs.discard(addr)
            fut = self._pending_conn.pop(addr, None)
            if not conn:
                self._fail_pending_addr(
                    addr,
                    EspHomeApiError(f"BLE peripheral disconnected (err={err})", error_code=err),
                )
            if fut is not None and not fut.done():
                fut.set_result((conn, mtu, err))
            elif not conn and self._on_gatt_notify is not None:
                with contextlib.suppress(Exception):
                    self._on_gatt_notify(self.name, addr, 0, b"")
            return
        if msg_type == MSG_BLE_GATT_SERVICES_RESP:
            addr = 0
            svcs: list[GattService] = []
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 2:
                    svcs.append(_parse_gatt_service(val))  # type: ignore[arg-type]
            entry = self._pending_services.get(addr)
            if entry is not None:
                entry[0].extend(svcs)
            return
        if msg_type == MSG_BLE_GATT_SERVICES_DONE:
            addr = 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
            entry = self._pending_services.pop(addr, None)
            if entry is not None and not entry[1].done():
                entry[1].set_result(entry[0])
            return
        if msg_type == MSG_BLE_GATT_WRITE_RESP:
            self._resolve_gatt_ack(self._pending_write, payload)
            return
        if msg_type == MSG_BLE_GATT_NOTIFY_RESP:
            self._resolve_gatt_ack(self._pending_notify, payload)
            return
        if msg_type == MSG_BLE_GATT_ERROR_RESP:
            addr = handle = err = 0
            for fnum, wtype, val in pb_iter_views(payload):
                if fnum == 1 and wtype == 0:
                    addr = int(val)  # type: ignore[arg-type]
                elif fnum == 2 and wtype == 0:
                    handle = int(val)  # type: ignore[arg-type]
                elif fnum == 3 and wtype == 0:
                    err = _to_i32(int(val))  # type: ignore[arg-type]
            exc = EspHomeApiError(f"GATT error {err} on handle {handle}", error_code=err)
            for mapping in (self._pending_write, self._pending_notify):
                fut = mapping.pop((addr, handle), None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
            svc_entry = self._pending_services.pop(addr, None)
            if svc_entry is not None and not svc_entry[1].done():
                svc_entry[1].set_exception(exc)
    @staticmethod
    def _resolve_gatt_ack(mapping: dict[tuple[int, int], asyncio.Future[None]], payload: bytes | memoryview) -> None:
        addr = handle = 0
        for fnum, wtype, val in pb_iter_views(payload):
            if fnum == 1 and wtype == 0:
                addr = int(val)  # type: ignore[arg-type]
            elif fnum == 2 and wtype == 0:
                handle = int(val)  # type: ignore[arg-type]
        fut = mapping.pop((addr, handle), None)
        if fut is not None and not fut.done():
            fut.set_result(None)
    def _fail_pending_addr(self, addr: int, exc: Exception) -> None:
        svc_entry = self._pending_services.pop(addr, None)
        if svc_entry is not None and not svc_entry[1].done():
            svc_entry[1].set_exception(exc)
        for mapping in (self._pending_write, self._pending_notify):
            if not mapping:
                continue
            for key in [k for k in mapping if k[0] == addr]:
                fut = mapping.pop(key, None)
                if fut is not None and not fut.done():
                    fut.set_exception(exc)
    def _fail_pending(self, exc: Exception) -> None:
        if self._pending_one:
            for waiters in list(self._pending_one.values()):
                while waiters:
                    fut = waiters.popleft()
                    if not fut.done():
                        fut.set_exception(exc)
            self._pending_one.clear()
        for d in (self._pending_conn, self._pending_write, self._pending_notify):
            if not d:
                continue
            for fut in list(d.values()):
                if not fut.done():
                    fut.set_exception(exc)
            d.clear()
        if self._pending_services:
            for _svcs, fut in list(self._pending_services.values()):
                if not fut.done():
                    fut.set_exception(exc)
            self._pending_services.clear()
        if self._pending_list_services is not None and not self._pending_list_services.done():
            self._pending_list_services.set_exception(exc)
    async def _close_impl(self, *, caller: asyncio.Task[Any] | None = None) -> None:
        self._session_gen += 1
        self._closing = True
        self._connected = False
        self._ble_connected_addrs.clear()
        self._fail_pending(EspHomeApiError("connection closed"))
        tasks = [
            t
            for t in (self._ping_task, self._rx_task, self._sub_watchdog_task, *self._bg_tasks)
            if t is not None and t is not caller
        ]
        self._ping_task = None
        self._rx_task = None
        self._sub_watchdog_task = None
        self._bg_tasks.clear()
        cid, self._native_conn_id = self._native_conn_id, 0
        hub, self._io_hub = self._io_hub, None
        writer, self._writer = self._writer, None
        try:
            if cid and hub is not None:
                with contextlib.suppress(Exception):
                    hub.close_esphome(cid)
            await safe_close_writer(writer, timeout=2.0)
        finally:
            self._reader = None
            self._codec = None
            self._enc_cs = None
            self._dec_cs = None
            self._rx_queue.clear()
            await cancel_tasks(tasks, exclude_current=True)
    async def close(self) -> None:
        caller = asyncio.current_task()
        await finish_cleanup(self._close_impl(caller=caller), grace=5.0)
