"""TP-Link Kasa XOR-9999 and Tapo KLAP v2 LAN protocol helpers and UDP discovery."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field
import hashlib
import hmac
import math
import os
import socket
import struct
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net import jsonwire as _jsonwire
from unihome.platforms._lan_common import (
    build_discovery_targets,
    norm_mac_compact,
    pkcs7_pad,
    pkcs7_unpad,
)

try:
    _tnc = get_native_core()
    _NATIVE_KLAP_ENCRYPT = getattr(_tnc, "tplink_klap_encrypt", None)
    _NATIVE_KLAP_DECRYPT = getattr(_tnc, "tplink_klap_decrypt", None)
except NativeKernelUnavailableError:
    _NATIVE_KLAP_ENCRYPT = None
    _NATIVE_KLAP_DECRYPT = None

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
    """Encrypt *plain* with TP-Link Kasa autokey XOR starting at ``0xAB`` via Rust."""
    return get_native_core().tplink_xor_encrypt(bytes(plain))


def xor_decrypt(cipher: bytes | bytearray | memoryview) -> bytes:
    """Decrypt *cipher* encrypted with TP-Link Kasa autokey XOR starting at ``0xAB`` via Rust."""
    return get_native_core().tplink_xor_decrypt(bytes(cipher))


def pack_tcp_frame(plain: bytes) -> bytes:
    """Frame *plain* for Kasa TCP port 9999 via Rust."""
    return get_native_core().tplink_pack_tcp_frame(bytes(plain))


GET_SYSINFO_UDP_PROBE: bytes = xor_encrypt(GET_SYSINFO_QUERY)
GET_SYSINFO_FRAME: bytes = pack_tcp_frame(GET_SYSINFO_QUERY)
GET_EMETER_FRAME: bytes = pack_tcp_frame(GET_EMETER_QUERY)
GET_LIGHT_STATE_FRAME: bytes = pack_tcp_frame(GET_LIGHT_STATE_QUERY)


def unpack_tcp_frame(frame: bytes) -> bytes:
    """Unframe and XOR-decrypt a complete Kasa TCP port 9999 message via Rust."""
    try:
        return get_native_core().tplink_unpack_tcp_frame(frame, MAX_FRAME_BYTES)
    except ValueError as exc:
        raise TpLinkProtocolError(str(exc)) from exc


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
    obj = payload if isinstance(payload, dict) else dict(payload)
    return _jsonwire.dumps_bytes(obj)


def decode_json_response(raw: bytes) -> dict[str, Any]:
    """Decode UTF-8 JSON bytes into a dictionary, raising :class:`TpLinkProtocolError` on error."""
    try:
        obj = _jsonwire.loads(raw)
    except ValueError as exc:
        raise TpLinkProtocolError(f"invalid TP-Link JSON payload: {exc}") from exc
    if not isinstance(obj, dict):
        raise TpLinkProtocolError(f"expected JSON object, got {type(obj).__name__}")
    return obj


def klap_auth_hash(username: str, password: str) -> bytes:
    """Compute Tapo KLAP v2 credential digest via Rust ``unihome_core``."""
    return get_native_core().tplink_klap_auth_hash(str(username), str(password))


def _wrap_i32(value: int) -> int:
    return ((value + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def _is_html_payload(payload: bytes | bytearray | memoryview) -> bool:
    head = bytes(payload[:64]).lstrip()[:5].lower()
    return head in (b"<html", b"<!doc")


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
        try:
            self.key, self.iv_prefix, self.sig_key, self.seq = (
                get_native_core().tplink_klap_derive_keys(
                    self.local_seed, self.remote_seed, self.auth_hash
                )
            )
        except ValueError as exc:
            s = str(exc)
            if s.startswith("KLAP_AUTH:"):
                raise TpLinkAuthError(s[len("KLAP_AUTH:") :]) from exc
            raise TpLinkProtocolError(s) from exc
        self._aes_alg = None
        self._sig_hasher = None

    def handshake1_payload(self) -> bytes:
        """Return the 16-byte ``local_seed`` body for ``POST /app/handshake1``."""
        return self.local_seed

    def verify_handshake1(self, body: bytes, session_id: str = "") -> bytes:
        """Validate ``/app/handshake1`` response, derive session keys, and return ``handshake2`` body via Rust."""
        try:
            rseed, key, ivp, sk, seq, hs2 = get_native_core().tplink_klap_verify_handshake1(
                self.local_seed, self.auth_hash, body
            )
        except ValueError as exc:
            if _is_html_payload(body):
                raise TpLinkProtocolError("KLAP device returned unexpected HTML response") from exc
            s = str(exc)
            if s.startswith("KLAP_AUTH:"):
                raise TpLinkAuthError(s[len("KLAP_AUTH:") :]) from exc
            raise TpLinkProtocolError(s) from exc
        self.remote_seed = rseed
        self.key = key
        self.iv_prefix = ivp
        self.sig_key = sk
        self.seq = seq
        self._aes_alg = None
        self._sig_hasher = None
        if session_id:
            self.session_id = session_id
        return hs2

    def handshake2_payload(self) -> bytes:
        """Return the 32-byte client proof body for ``POST /app/handshake2`` via Rust."""
        try:
            return get_native_core().tplink_klap_handshake2_payload(
                self.local_seed, self.remote_seed, self.auth_hash
            )
        except ValueError as exc:
            raise TpLinkProtocolError(str(exc)) from exc

    def _require_ready(self) -> None:
        if len(self.key) != 16 or len(self.iv_prefix) != 12 or len(self.sig_key) != 28:
            raise TpLinkProtocolError("KLAP session keys are not initialized")
        if _NATIVE_KLAP_ENCRYPT is None or _NATIVE_KLAP_DECRYPT is None:
            if self._aes_alg is None:
                from cryptography.hazmat.primitives.ciphers import algorithms

                self._aes_alg = algorithms.AES(self.key)
            if self._sig_hasher is None:
                self._sig_hasher = hashlib.sha256(self.sig_key)

    def encrypt(self, plaintext: bytes) -> tuple[bytes, int]:
        """Encrypt *plaintext* with AES-128-CBC and prepend 32-byte SHA-256 signature.

        Returns ``(payload, seq)`` where ``seq`` is passed as ``/app/request?seq={seq}``.
        """
        self._require_ready()
        self.seq = _wrap_i32(self.seq + 1)
        if _NATIVE_KLAP_ENCRYPT is not None:
            return _NATIVE_KLAP_ENCRYPT(self.key, self.iv_prefix, self.sig_key, self.seq, plaintext), self.seq
        from cryptography.hazmat.primitives.ciphers import Cipher, modes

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
            if _is_html_payload(payload):
                raise TpLinkProtocolError("KLAP device returned unexpected HTML response")
            raise TpLinkProtocolError(f"invalid KLAP encrypted payload length: {len(payload)}")
        use_seq = _wrap_i32(self.seq if seq is None else int(seq))
        if _NATIVE_KLAP_DECRYPT is not None:
            try:
                return _NATIVE_KLAP_DECRYPT(self.key, self.iv_prefix, self.sig_key, use_seq, payload)
            except ValueError as exc:
                if _is_html_payload(payload):
                    raise TpLinkProtocolError("KLAP device returned unexpected HTML response") from exc
                msg = str(exc)
                if "signature mismatch" in msg:
                    raise TpLinkAuthError(msg) from exc
                raise TpLinkProtocolError(msg) from exc
        from cryptography.hazmat.primitives.ciphers import Cipher, modes

        seq_bytes = _I32_BE.pack(use_seq)
        mv = memoryview(payload)
        signature = mv[:32]
        ciphertext = mv[32:]
        sig_hasher = self._sig_hasher.copy()
        sig_hasher.update(seq_bytes)
        sig_hasher.update(ciphertext)
        if not hmac.compare_digest(signature, sig_hasher.digest()):
            if _is_html_payload(payload):
                raise TpLinkProtocolError("KLAP device returned unexpected HTML response")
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
    raw_ec = sysinfo.get("err_code", 0)
    if isinstance(raw_ec, bool) or raw_ec != 0:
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
        sleep_s = float(timeout)
        if not math.isfinite(sleep_s):
            raise ValueError(f"invalid discovery timeout: {timeout!r}")
        await asyncio.sleep(max(0.01, sleep_s))
    finally:
        transport.close()
    return sorted(
        proto.results.values(),
        key=lambda info: (info.host, info.port, info.mac, info.device_id),
    )
