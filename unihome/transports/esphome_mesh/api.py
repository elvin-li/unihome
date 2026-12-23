# ruff: noqa: E402, F401, F811, F821, F822
"""Pure-Python ESPHome Native API (:6053) client with Noise NNpsk0 & Bluetooth Proxy.

Supports both Noise encryption (``Noise_NNpsk0_25519_ChaChaPoly_SHA256`` with
prologue ``b"NoiseAPIInit\\x00\\x00"``) and plaintext mode using only Python stdlib
and ``cryptography``. Provides raw BLE advertisement RX, ``xiaomi_mesh_adv``
``0x2A`` ADV-TX (``send_mesh_pdu``), and GATT Proxy ``0x1828`` operations.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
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


_load_split_part('_api_esphomeproxyclient_1_1', globals())
_load_split_part('_api_esphomeproxyclient_2_2', globals())
class EspHomeProxyClient(_EspHomeProxyClientSplitMixin1, _EspHomeProxyClientSplitMixin2):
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
