"""TP-Link Kasa XOR-9999 and Tapo KLAP v2 LAN protocol helpers and UDP discovery."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
import socket
import struct
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from unihome.platforms._lan_common import (
    build_discovery_targets,
    norm_mac_compact,
    pkcs7_pad,
    pkcs7_unpad,
)

DEFAULT_PORT = 9999
KLAP_PORT = 80
XOR_INIT_KEY = 0xAB
MAX_FRAME_BYTES = 1_048_576

_U32_BE = struct.Struct(">I")
_I32_BE = struct.Struct(">i")

GET_SYSINFO_QUERY = b'{"system":{"get_sysinfo":{}}}'
GET_EMETER_QUERY = b'{"emeter":{"get_realtime":{}}}'
GET_LIGHT_STATE_QUERY = b'{"smartlife.iot.smartbulb.lightingservice":{"get_light_state":{}}}'


class TpLinkProtocolError(ValueError):
    """Malformed, rejected, or unexpected TP-Link LAN protocol response."""


class TpLinkAuthError(TpLinkProtocolError):
    """Authentication or session verification failure in TP-Link KLAP."""


def xor_encrypt(plain: bytes) -> bytes:
    """Encrypt *plain* with TP-Link Kasa autokey XOR starting at ``0xAB``."""
    raw = bytes(plain)
    key = XOR_INIT_KEY
    out = bytearray(len(raw))
    for idx, byte in enumerate(raw):
        enc = byte ^ key
        out[idx] = enc
        key = enc
    return bytes(out)


def xor_decrypt(cipher: bytes | bytearray | memoryview) -> bytes:
    """Decrypt *cipher* encrypted with TP-Link Kasa autokey XOR starting at ``0xAB``."""
    n = len(cipher)
    if n == 0:
        return b""
    c_int = int.from_bytes(cipher, "big")
    return (c_int ^ ((XOR_INIT_KEY << ((n - 1) * 8)) | (c_int >> 8))).to_bytes(n, "big")


def pack_tcp_frame(plain: bytes) -> bytes:
    """Frame *plain* for Kasa TCP port 9999 (4-byte big-endian length + XOR ciphertext)."""
    cipher = xor_encrypt(plain)
    return _U32_BE.pack(len(cipher)) + cipher


GET_SYSINFO_UDP_PROBE: bytes = xor_encrypt(GET_SYSINFO_QUERY)
GET_SYSINFO_FRAME: bytes = pack_tcp_frame(GET_SYSINFO_QUERY)
GET_EMETER_FRAME: bytes = pack_tcp_frame(GET_EMETER_QUERY)
GET_LIGHT_STATE_FRAME: bytes = pack_tcp_frame(GET_LIGHT_STATE_QUERY)


def unpack_tcp_frame(frame: bytes) -> bytes:
    """Unframe and XOR-decrypt a complete Kasa TCP port 9999 message."""
    if len(frame) < 4:
        raise TpLinkProtocolError(f"truncated TP-Link TCP header ({len(frame)} bytes)")
    length = _U32_BE.unpack_from(frame, 0)[0]
    if length > MAX_FRAME_BYTES:
        raise TpLinkProtocolError(f"TP-Link TCP frame exceeds limit: {length}")
    if len(frame) < 4 + length:
        raise TpLinkProtocolError(
            f"truncated TP-Link TCP payload: expected {length} bytes, got {len(frame) - 4}"
        )
    return xor_decrypt(memoryview(frame)[4 : 4 + length])


async def read_tcp_frame(
    reader: asyncio.StreamReader,
    *,
    max_bytes: int = MAX_FRAME_BYTES,
) -> bytes:
    """Read one 4-byte length-prefixed Kasa TCP frame from *reader* and decrypt it."""
    try:
        header = await reader.readexactly(4)
    except asyncio.IncompleteReadError as exc:
        raise TpLinkProtocolError("incomplete TP-Link TCP frame header") from exc
    length = _U32_BE.unpack(header)[0]
    if length <= 0 or length > max_bytes:
        raise TpLinkProtocolError(f"invalid TP-Link TCP frame length: {length}")
    try:
        cipher = await reader.readexactly(length)
    except asyncio.IncompleteReadError as exc:
        raise TpLinkProtocolError("incomplete TP-Link TCP frame payload") from exc
    return xor_decrypt(cipher)


def encode_json_command(payload: Mapping[str, Any]) -> bytes:
    """Serialize a TP-Link JSON command dict without extra whitespace."""
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def decode_json_response(raw: bytes) -> dict[str, Any]:
    """Decode UTF-8 JSON bytes into a dictionary, raising :class:`TpLinkProtocolError` on error."""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TpLinkProtocolError(f"invalid TP-Link JSON payload: {exc}") from exc
    if not isinstance(obj, dict):
        raise TpLinkProtocolError(f"expected JSON object, got {type(obj).__name__}")
    return obj


def klap_auth_hash(username: str, password: str) -> bytes:
    """Compute Tapo KLAP v2 credential digest ``SHA256(SHA1(username) + SHA1(password))``."""
    user_digest = hashlib.sha1(username.encode("utf-8")).digest()
    pass_digest = hashlib.sha1(password.encode("utf-8")).digest()
    return hashlib.sha256(user_digest + pass_digest).digest()


def _wrap_i32(value: int) -> int:
    return ((value + 0x80000000) & 0xFFFFFFFF) - 0x80000000


@dataclass(slots=True)
class KlapSession:
    """Tapo KLAP v2 session cipher state for ``/app/handshake1``, ``/app/handshake2``, and ``/app/request``."""

    auth_hash: bytes
    local_seed: bytes = field(default_factory=lambda: os.urandom(16))
    remote_seed: bytes = b""
    session_id: str = ""
    key: bytes = b""
    iv_prefix: bytes = b""
    sig_key: bytes = b""
    seq: int = 0
    _aes_alg: Any = field(default=None, init=False, repr=False)
    _sig_hasher: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if len(self.auth_hash) != 32:
            raise TpLinkAuthError(f"KLAP auth_hash must be 32 bytes, got {len(self.auth_hash)}")
        if len(self.local_seed) != 16:
            raise TpLinkProtocolError(
                f"KLAP local_seed must be 16 bytes, got {len(self.local_seed)}"
            )
        if self.remote_seed and not self.key:
            self._derive_keys()

    def _derive_keys(self) -> None:
        if len(self.remote_seed) != 16:
            raise TpLinkProtocolError(
                f"KLAP remote_seed must be 16 bytes, got {len(self.remote_seed)}"
            )
        material = self.local_seed + self.remote_seed + self.auth_hash
        self.key = hashlib.sha256(b"lsk" + material).digest()[:16]
        iv_hash = hashlib.sha256(b"iv" + material).digest()
        self.iv_prefix = iv_hash[:12]
        self.seq = int.from_bytes(iv_hash[-4:], "big", signed=True)
        self.sig_key = hashlib.sha256(b"ldk" + material).digest()[:28]
        self._aes_alg = algorithms.AES(self.key)
        self._sig_hasher = hashlib.sha256(self.sig_key)

    def handshake1_payload(self) -> bytes:
        """Return the 16-byte ``local_seed`` body for ``POST /app/handshake1``."""
        return self.local_seed

    def verify_handshake1(self, body: bytes, session_id: str = "") -> bytes:
        """Validate ``/app/handshake1`` response, derive session keys, and return ``handshake2`` body."""
        if len(body) < 48:
            raise TpLinkProtocolError(
                f"KLAP handshake1 response too short ({len(body)} bytes, expected 48)"
            )
        remote_seed = body[:16]
        server_hash = body[16:48]
        expected_hash = hashlib.sha256(self.local_seed + remote_seed + self.auth_hash).digest()
        if not hmac.compare_digest(server_hash, expected_hash):
            raise TpLinkAuthError("KLAP handshake1 server hash verification failed")
        self.remote_seed = remote_seed
        if session_id:
            self.session_id = session_id
        self._derive_keys()
        return self.handshake2_payload()

    def handshake2_payload(self) -> bytes:
        """Return the 32-byte client proof body for ``POST /app/handshake2``."""
        if len(self.remote_seed) != 16:
            raise TpLinkProtocolError("KLAP remote_seed not initialized")
        return hashlib.sha256(self.remote_seed + self.local_seed + self.auth_hash).digest()

    def _require_ready(self) -> None:
        if len(self.key) != 16 or len(self.iv_prefix) != 12 or len(self.sig_key) != 28:
            raise TpLinkProtocolError("KLAP session keys are not initialized")
        if self._aes_alg is None:
            self._aes_alg = algorithms.AES(self.key)
        if self._sig_hasher is None:
            self._sig_hasher = hashlib.sha256(self.sig_key)

    def encrypt(self, plaintext: bytes) -> tuple[bytes, int]:
        """Encrypt *plaintext* with AES-128-CBC and prepend 32-byte SHA-256 signature.

        Returns ``(payload, seq)`` where ``seq`` is passed as ``/app/request?seq={seq}``.
        """
        self._require_ready()
        self.seq = _wrap_i32(self.seq + 1)
        seq_bytes = _I32_BE.pack(self.seq)
        iv = self.iv_prefix + seq_bytes

        padded = pkcs7_pad(bytes(plaintext) if not isinstance(plaintext, bytes) else plaintext)
        encryptor = Cipher(self._aes_alg, modes.CBC(iv)).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        sig_hasher = self._sig_hasher.copy()
        sig_hasher.update(seq_bytes)
        sig_hasher.update(ciphertext)
        return sig_hasher.digest() + ciphertext, self.seq

    def decrypt(self, payload: bytes, seq: int | None = None) -> bytes:
        """Verify SHA-256 signature and decrypt an AES-128-CBC ``/app/request`` response."""
        self._require_ready()
        if len(payload) < 48 or (len(payload) - 32) % 16 != 0:
            raise TpLinkProtocolError(f"invalid KLAP encrypted payload length: {len(payload)}")
        use_seq = self.seq if seq is None else int(seq)
        seq_bytes = _I32_BE.pack(use_seq)
        mv = memoryview(payload)
        signature = mv[:32]
        ciphertext = mv[32:]
        sig_hasher = self._sig_hasher.copy()
        sig_hasher.update(seq_bytes)
        sig_hasher.update(ciphertext)
        if not hmac.compare_digest(signature, sig_hasher.digest()):
            raise TpLinkAuthError("KLAP response signature mismatch")

        iv = self.iv_prefix + seq_bytes
        decryptor = Cipher(self._aes_alg, modes.CBC(iv)).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        try:
            return pkcs7_unpad(padded)
        except ValueError as exc:
            raise TpLinkProtocolError("invalid KLAP PKCS7 padding") from exc


@dataclass(frozen=True, slots=True)
class TpLinkDiscoveryInfo:
    """One TP-Link Kasa/Tapo device discovered on the local LAN."""

    host: str
    port: int = DEFAULT_PORT
    mac: str = ""
    device_id: str = ""
    model: str = ""
    name: str = ""
    device_type: str = "plug"
    protocol: str = "kasa"
    has_emeter: bool = False
    is_dimmable: bool = False
    is_color: bool = False
    is_variable_color_temp: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


def is_bulb_sysinfo(sysinfo: Mapping[str, Any], *, model_hint: str = "") -> bool:
    """Return True when Kasa/Tapo *sysinfo* or *model_hint* describes a smart bulb/light."""
    mic_type = str(sysinfo.get("mic_type") or sysinfo.get("type") or "").upper()
    if "BULB" in mic_type or "LIGHT" in mic_type:
        return True
    if "light_state" in sysinfo:
        return True
    if any(
        bool(sysinfo.get(flag))
        for flag in ("is_dimmable", "is_color", "is_variable_color_temp", "brightness")
    ):
        return True
    hint = (model_hint or str(sysinfo.get("model") or "")).strip().upper()
    return hint.startswith(("KL", "LB", "L5", "L6", "L9")) or "BULB" in hint or "LIGHT" in hint


def parse_sysinfo_discovery(
    payload: Mapping[str, Any],
    host: str,
    port: int = DEFAULT_PORT,
) -> TpLinkDiscoveryInfo | None:
    """Parse a Kasa ``get_sysinfo`` JSON response into :class:`TpLinkDiscoveryInfo`."""
    sys_section = payload.get("system")
    sysinfo = sys_section.get("get_sysinfo") if isinstance(sys_section, Mapping) else payload
    if not isinstance(sysinfo, Mapping):
        return None
    if sysinfo.get("err_code", 0) != 0:
        return None
    mac = norm_mac_compact(
        sysinfo.get("mac") or sysinfo.get("mic_mac") or sysinfo.get("ethernet_mac") or ""
    )
    device_id = str(sysinfo.get("deviceId") or sysinfo.get("device_id") or "").strip()
    model = str(sysinfo.get("model") or "").strip()
    if not mac and not device_id and not model:
        return None
    name = str(sysinfo.get("alias") or sysinfo.get("dev_name") or "").strip()
    bulb = is_bulb_sysinfo(sysinfo, model_hint=model)
    feature = str(sysinfo.get("feature") or "").upper()
    has_emeter = "ENE" in feature or isinstance(payload.get("emeter"), Mapping)
    return TpLinkDiscoveryInfo(
        host=host,
        port=int(port),
        mac=mac,
        device_id=device_id,
        model=model,
        name=name,
        device_type="bulb" if bulb else "plug",
        protocol="kasa",
        has_emeter=has_emeter,
        is_dimmable=bool(sysinfo.get("is_dimmable")),
        is_color=bool(sysinfo.get("is_color")),
        is_variable_color_temp=bool(sysinfo.get("is_variable_color_temp")),
        raw=dict(sysinfo),
    )


class _TpLinkDiscoverProtocol(asyncio.DatagramProtocol):
    __slots__ = ("_port", "results", "transport")

    def __init__(self, port: int) -> None:
        self._port = port
        self.transport: asyncio.DatagramTransport | None = None
        self.results: dict[str, TpLinkDiscoveryInfo] = {}

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]
        sock = transport.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError, AttributeError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            payload = decode_json_response(xor_decrypt(data))
        except TpLinkProtocolError:
            return
        info = parse_sysinfo_discovery(payload, addr[0], self._port)
        if info is None:
            return
        key = info.mac or info.device_id or info.host
        self.results[key] = info


async def async_discover_tplink(
    hosts: Iterable[str] = (),
    port: int = DEFAULT_PORT,
    timeout: float = 1.5,
    *,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[TpLinkDiscoveryInfo]:
    """Discover TP-Link Kasa devices via UDP XOR ``get_sysinfo`` broadcast/unicast."""
    targets = build_discovery_targets(hosts)
    probe_packet = GET_SYSINFO_UDP_PROBE
    loop = asyncio.get_running_loop()
    factory = create_datagram_endpoint or loop.create_datagram_endpoint
    transport, proto = await factory(
        lambda: _TpLinkDiscoverProtocol(port),
        local_addr=("0.0.0.0", 0),
    )
    try:
        for target in targets:
            with contextlib.suppress(OSError):
                transport.sendto(probe_packet, (target, int(port)))
        await asyncio.sleep(max(0.01, float(timeout)))
    finally:
        transport.close()
    return sorted(
        proto.results.values(),
        key=lambda info: (info.host, info.port, info.mac, info.device_id),
    )
