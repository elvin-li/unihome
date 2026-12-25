# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'uss' == '__init__' else _il.import_module('.uss', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_LOG = logging.getLogger(__name__)
USS_PORT = 56800
UDISCOVERY_PORT = 7083
INFO_HELLO = 0
INFO_HELLO_RESP = 1
INFO_HELLO_DONE = 2
INFO_HELLO_DONE_RESP = 3
INFO_HEARTBEAT = 4
INFO_HEARTBEAT_RESP = 5
INFO_BIZ = 0x64
USS_CODE_BASE = 0xEA60
TYPE_BYTE_V2 = 0x01
FLAG_BIZ_ENCRYPTED = 1
EPP_HEAD = b"\xff\xff"
EPP_FRAME_TYPE_CTRL = 0x01
EPP_FRAME_TYPE_REFUSED = 0x03
EPP_CMD_GET_ALL = b"\x4d\x01"
EPP_RPT_STATUS = b"\x6d\x01"
EPP_RPT_ALARM = b"\x0f\x5a"
CAE_OP_REQUEST = 0x2714
_ZERO_IV = b"\x00" * 16
_HDR_STRUCT = struct.Struct(">IHBBIHH")
_HDR_LEN = _HDR_STRUCT.size
_U16_BE = struct.Struct(">H")
_U32_BE = struct.Struct(">I")
_U32_PAIR_BE = struct.Struct(">II")
_BIZ_HDR_STRUCT = struct.Struct(">HI")
_UDISC_HDR_STRUCT = struct.Struct(">I8xI")
_CAE_HDR_STRUCT = struct.Struct(">I36x32sII")
_MAX_USS_BUF = 65536
_UDISC_MAGIC = b"Haier"
_UDISC_CMD_SEARCH = 0x6915
_UDISC_CMD_INFO = 0x684D
_EPP_ESCAPE = b"\xff\x55"
_HEAT_PUMP_MODES = frozenset({"heat_pump", "normal", "eco", "smart", "off", "0", "false"})
_DUAL_HEAT_MODES = frozenset({"dual_heat", "fast_heat", "performance", "1", "true"})
AC_SWING_MODES: tuple[str, ...] = ("off", "vertical", "horizontal", "both")
_AC_MODE_EPP_TO_NAME: dict[int, str] = {
    0: "auto",
    1: "cool",
    2: "heat",
    3: "fan_only",
    4: "dry",
}
_AC_MODE_NAME_TO_EPP: dict[str, int] = {v: k for k, v in _AC_MODE_EPP_TO_NAME.items()}
_AC_FAN_EPP_TO_NAME: dict[int, str] = {
    0: "auto",
    1: "high",
    2: "medium",
    3: "low",
}
_AC_MODEL_PREFIXES = ("KFR", "KFRD", "KFRG", "CAS", "HSU", "AS", "YR-", "AC-")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b")
_IPV6_RE = re.compile(
    r"\[[0-9a-fA-F:]+\](?::\d{1,5})?"
    r"|(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}(?![0-9a-fA-F:])"
    r"|(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{1,4}:)*::(?:[0-9a-fA-F]{1,4}:)*[0-9a-fA-F]{0,4}(?![0-9a-fA-F:])"
)
_ENDPOINT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.WeakValueDictionary[tuple[str, int], asyncio.Lock]
] = weakref.WeakKeyDictionary()
_CHINA_GW_SSL_CTX: ssl.SSLContext | None = None
CHINA_GW_HOST = "39.107.46.61"
CHINA_GW_PORT = 56262
CHINA_GW_SNI = "gw.haier.net"
CHINA_PACKAGE = "com.haier.uhome.uplus"
_GATEWAY_SALT = b"haier_sdk"
_GATEWAY_AUTH_BLOCK = (
    _U16_BE.pack(len(_GATEWAY_SALT))
    + _GATEWAY_SALT
    + b"\x00" * (-(2 + len(_GATEWAY_SALT)) % 16)
)
def _opt_int(val: object) -> int | None:
    return opt_int(val, allow_bool=False, round_float=False)
# Trust anchor for Haier's China uSDK MQTT gateway (gw.haier.net).
_CHINA_GW_CA_PEM = """-----BEGIN CERTIFICATE-----
MIIC+zCCAmSgAwIBAgIJALAzf2S68LuUMA0GCSqGSIb3DQEBBAUAMF0xEzARBgNVBAoTCmhhaWVy
IHViaWMxEDAOBgNVBAcTB0JlaUppbmcxEDAOBgNVBAgTB0JlaUppbmcxCzAJBgNVBAYTAkNOMRUw
EwYDVQQDEwxndy5oYWllci5uZXQwHhcNMTQxMDMwMDUyMjQ5WhcNNDQxMDIyMDUyMjQ5WjBdMRMw
EQYDVQQKEwpoYWllciB1YmljMRAwDgYDVQQHEwdCZWlKaW5nMRAwDgYDVQQIEwdCZWlKaW5nMQsw
CQYDVQQGEwJDTjEVMBMGA1UEAxMMZ3cuaGFpZXIubmV0MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCB
iQKBgQDYumqy7zPpMwaCeZz3jORg7aRG3O0SjgVV0XII8v0uUAKUMWTgg4TkCp2CtLU3HcnN1R36
F7fOVtgscmIcqDYrfS8Q1Y5o2WL/j+GJkYvDWx+wZ0OfVCUDjs1sn9+iMD2up00R0XtQNrncj+fJ
OYlkCCFTaBi2aarYQHRM0jjWkwIDAQABo4HCMIG/MAwGA1UdEwQFMAMBAf8wHQYDVR0OBBYEFMai
7HidORmppPsFMPjtKAFHzb+4MIGPBgNVHSMEgYcwgYSAFMai7HidORmppPsFMPjtKAFHzb+4oWGk
XzBdMRMwEQYDVQQKEwpoYWllciB1YmljMRAwDgYDVQQHEwdCZWlKaW5nMRAwDgYDVQQIEwdCZWlK
aW5nMQswCQYDVQQGEwJDTjEVMBMGA1UEAxMMZ3cuaGFpZXIubmV0ggkAsDN/ZLrwu5QwDQYJKoZI
hvcNAQEEBQADgYEAIT0N0QE+YWg6KcEBm3f8T3+EvnzUM+zdojTLUf3lXGhs5RG5RPh8DF/nlYQk
VbUbiP++/dVpewi1ubCdFGlpPA13krct3LhlTDAcypvjwIaWqiN6ugui3M36ue+VSmHCkxdm6bVP
B0EuvUqKTc8+eqe/1SDk2RoOQR67Y4PeH60=
-----END CERTIFICATE-----"""
class LocalKeyRotatedError(HaierProtocolError):
    """Appliance reported a different localKey version than the held key."""

    def __init__(self, device_version: int, held_version: int) -> None:
        super().__init__(
            f"haier localKey rotated on device (device v{device_version} != held v{held_version})"
        )
        self.device_version = device_version
        self.held_version = held_version
@dataclass(frozen=True, slots=True)
class UDiscoveryInfo:
    """Decoded UDISCOVERY_UWT UDP :7083 reply."""

    device_id: str
    host: str
    uplus_id: str = ""
    port: int = USS_PORT
    sdk_version: str = ""
    firmware: tuple[str, ...] = ()
    protocol_tag: str = ""
    cloud_state: int | None = None
@dataclass(frozen=True, slots=True)
class UssMessage:
    """Decoded Haier uSS transport message."""

    info_type: int
    info_code: int
    type_byte: int
    flag: int
    sn: int
    session: int
    payload: bytes
def _ascii_field(buf: bytes, start: int, end: int) -> str:
    if len(buf) < end:
        return ""
    return buf[start:end].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
def build_udiscovery_query() -> bytes:
    """Build the 77-byte UDISCOVERY_UWT UDP :7083 search datagram via Rust."""
    return get_native_core().haier_build_udiscovery_query()
def parse_udiscovery_reply(data: bytes) -> UDiscoveryInfo | None:
    """Parse a UDISCOVERY_UWT UDP :7083 reply via Rust, or return ``None`` if invalid."""
    parsed = get_native_core().haier_parse_udiscovery_reply(bytes(data))
    if parsed is None:
        return None
    dev_id, host, uplus_id, port, sdk_ver, fw, proto_tag, cloud_state = parsed
    return UDiscoveryInfo(
        device_id=dev_id,
        host=host,
        uplus_id=uplus_id,
        port=port or USS_PORT,
        sdk_version=sdk_ver,
        firmware=tuple(fw),
        protocol_tag=proto_tag,
        cloud_state=cloud_state,
    )
async def async_udiscovery_sweep(
    *,
    port: int = UDISCOVERY_PORT,
    timeout: float = 2.0,
    broadcast_addr: str = "255.255.255.255",
) -> list[UDiscoveryInfo]:
    """Broadcast a single UDP ``UDISCOVERY_UWT`` query and collect all responding LAN appliances."""
    found: dict[str, UDiscoveryInfo] = {}

    class _SweepProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: Any) -> None:
            info = parse_udiscovery_reply(data)
            if info is None:
                return
            peer_host = str(addr[0]) if isinstance(addr, tuple) and addr else ""
            eff_host = info.host or peer_host
            eff_port = info.port or USS_PORT
            rec = UDiscoveryInfo(
                device_id=info.device_id,
                host=eff_host,
                uplus_id=info.uplus_id,
                port=eff_port,
                sdk_version=info.sdk_version,
                firmware=info.firmware,
                protocol_tag=info.protocol_tag,
                cloud_state=info.cloud_state,
            )
            key = (rec.device_id or rec.host).upper()
            if key:
                found[key] = rec

        def error_received(self, _exc: Exception) -> None:
            pass

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        _SweepProto,
        local_addr=("0.0.0.0", 0),
        allow_broadcast=True,
    )
    try:
        transport.sendto(build_udiscovery_query(), (broadcast_addr, int(port)))
        await asyncio.sleep(max(0.1, float(timeout)))
    finally:
        transport.close()
    return list(found.values())
async def async_udiscovery_query(host: str, *, timeout: float = 2.0) -> UDiscoveryInfo | None:
    """Send a read-only UDISCOVERY_UWT unicast query on UDP 7083."""

    class _Proto(asyncio.DatagramProtocol):
        def __init__(self, fut: asyncio.Future[UDiscoveryInfo | None]) -> None:
            self._fut = fut

        def datagram_received(self, data: bytes, _addr: Any) -> None:
            if not self._fut.done():
                info = parse_udiscovery_reply(data)
                if info is not None:
                    self._fut.set_result(info)

        def error_received(self, _exc: Exception) -> None:
            if not self._fut.done():
                self._fut.set_result(None)

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[UDiscoveryInfo | None] = loop.create_future()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: _Proto(fut), remote_addr=(host, UDISCOVERY_PORT)
    )
    try:
        transport.sendto(build_udiscovery_query())
        return await asyncio.wait_for(fut, timeout=timeout)
    except TimeoutError:
        return None
    finally:
        transport.close()
def _normalize_device_id(device_id: str) -> bytes:
    clean = norm_mac_compact(device_id)
    if not clean:
        raise HaierProtocolError("haier uSS requires device_id/mac")
    raw = clean.encode("ascii")
    if len(raw) > 32:
        raise HaierProtocolError("device_id exceeds 32 bytes")
    return raw.ljust(32, b"\x00")
def encode_uss(
    info_type: int,
    sn: int,
    payload: bytes = b"",
    *,
    type_byte: int = TYPE_BYTE_V2,
    flag: int = 0,
    session: int = 0,
) -> bytes:
    """Encode a uSS message header and payload via Rust."""
    return get_native_core().haier_encode_uss(
        int(info_type) & 0xFFFF,
        int(sn) & 0xFFFFFFFF,
        bytes(payload),
        int(type_byte) & 0xFF,
        int(flag) & 0xFF,
        int(session) & 0xFFFF,
    )
def decode_uss(buf: bytes | bytearray | memoryview) -> tuple[UssMessage, int]:
    """Decode one uSS message from *buf* via Rust, returning ``(message, bytes_consumed)``."""
    try:
        raw_msg, consumed = get_native_core().haier_decode_uss(buf)
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
    return UssMessage(*raw_msg), consumed
def hello_frame(device_id: str, *, sn: int = 1) -> bytes:
    """Build uSS v2 HELLO frame for *device_id* via Rust."""
    try:
        return get_native_core().haier_hello_frame(str(device_id), int(sn) & 0xFFFFFFFF)
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def parse_hello_resp(
    msg: UssMessage, *, expected_version: int | None = None
) -> tuple[int, int]:
    """Validate HELLO_RESP and return ``(session, localkey_version)`` via Rust."""
    exp = None if expected_version is None else (int(expected_version) & 0xFFFFFFFF)
    try:
        return get_native_core().haier_parse_hello_resp(
            int(msg.info_type) & 0xFFFF,
            int(msg.info_code) & 0xFFFFFFFF,
            int(msg.session) & 0xFFFF,
            msg.payload,
            exp,
        )
    except ValueError as exc:
        s = str(exc)
        if s.startswith("LOCALKEY_ROTATED:"):
            _, dv, hv = s.split(":", 2)
            raise LocalKeyRotatedError(int(dv), int(hv)) from exc
        raise HaierProtocolError(s) from exc
@functools.lru_cache(maxsize=16)
def uss_aes_key(local_key: str) -> bytes:
    """Derive 16-byte uSS AES-128 key via Rust ``unihome_core``."""
    try:
        return get_native_core().haier_uss_aes_key(str(local_key))
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def destuff_epp(blob: bytes) -> bytes:
    """Unescape ``FF 55 -> FF`` inside any EPP frame carried by *blob*."""
    return get_native_core().haier_destuff_epp(bytes(blob))
def stuff_epp(frame: bytes) -> bytes:
    """Escape ``FF -> FF 55`` after the leading ``FF FF`` delimiter of *frame*."""
    return get_native_core().haier_stuff_epp(bytes(frame))
def biz_decrypt(ciphertext: bytes, local_key: str) -> tuple[int, bytes]:
    """Decrypt a uSS biz-data payload, verify integrity MD5, and return ``(biz_sn, body)``."""
    try:
        return get_native_core().haier_biz_decrypt(bytes(ciphertext), str(local_key))
    except ValueError as exc:
        msg = str(exc)
        if "localKey" not in msg:
            msg = f"{msg}; check localKey"
        raise HaierProtocolError(msg) from exc
def biz_encrypt(sn: int, data: bytes, local_key: str, *, pre4: bytes | None = None) -> bytes:
    """Encrypt an outbound biz-data payload with AES-128-CBC (IV=0) and 5-digit nonce trailer."""
    if pre4 is None:
        nonce5 = f"{random.randint(10000, 99999)}".encode("ascii")
    elif len(pre4) >= 5:
        nonce5 = pre4[:5]
    else:
        nonce5 = pre4 + f"{random.randint(0, 9)}".encode("ascii")
    try:
        return get_native_core().haier_biz_encrypt(int(sn) & 0xFFFFFFFF, bytes(data), str(local_key), nonce5)
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def build_epp_frame(frame_type: int, cmd: bytes, data: bytes = b"") -> bytes:
    """Build an EPP ``FF FF | len | 00*6 | type | cmd(2) | data | checksum`` frame via Rust."""
    try:
        return get_native_core().haier_build_epp_frame(int(frame_type) & 0xFF, bytes(cmd), bytes(data))
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
_EPP_GET_ALL_FRAME = build_epp_frame(EPP_FRAME_TYPE_CTRL, EPP_CMD_GET_ALL)
def build_cae_op_request(epp_frame: bytes, device_id: str, counter: int = 1) -> bytes:
    """Wrap an EPP frame inside a CAE 0x2714 outbound request envelope via Rust."""
    try:
        return get_native_core().haier_build_cae_op_request(
            bytes(epp_frame), str(device_id), int(counter) & 0xFFFFFFFF
        )
    except ValueError as exc:
        raise HaierProtocolError(str(exc)) from exc
def read_epp_field(data: bytes, start_word: int, start_bit: int, length: int) -> int | None:
    """Extract an unsigned bitfield from a 16-bit big-endian word array via Rust."""
    if start_word < 1 or start_bit < 0 or length <= 0 or length > 64:
        return None
    return get_native_core().haier_read_epp_field(data, int(start_word), int(start_bit), int(length))
def _epp_frame_parts(blob: bytes) -> tuple[int, bytes, bytes] | None:
    return get_native_core().haier_epp_frame_parts(blob)
def _endpoint_lock(host: str, port: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _ENDPOINT_LOCKS.get(loop)
    if locks is None:
        locks = weakref.WeakValueDictionary()
        _ENDPOINT_LOCKS[loop] = locks
    key = (host.strip(), int(port))
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock
def _redact_host_in_error(text: Any, host: str = "") -> str:
    s = str(text or "")
    h = (host or "").strip()
    if h and h in s:
        s = s.replace(h, "[REDACTED]")
    s = _IPV4_RE.sub("[REDACTED]", s)
    return _IPV6_RE.sub("[REDACTED]", s)
def _reraise_redacted(err: Exception, host: str) -> None:
    if isinstance(err, (LocalKeyRotatedError, NotSupported)):
        raise err
    msg = _redact_host_in_error(err, host)
    if isinstance(err, TimeoutError):
        raise TimeoutError(msg) from err
    if isinstance(err, HaierProtocolError):
        raise HaierProtocolError(msg) from err
    raise HaierProtocolError(msg or type(err).__name__) from err
def _is_ac_target(model: str = "", category: str = "") -> bool:
    cat = (category or "").strip().lower()
    if cat == "climate":
        return True
    if cat and cat != "climate":
        return False
    m = (model or "").strip().upper()
    return bool(m) and m.startswith(_AC_MODEL_PREFIXES)
def _is_lhpa200_target(model: str = "", category: str = "") -> bool:
    if _is_ac_target(model, category):
        return False
    cat = (category or "").strip().lower()
    if cat and cat != "water_heater":
        return False
    m = (model or "").strip().lower()
    return (not m) or ("lhpa200" in m) or ("gk0gxp009" in m)
_SWING_ALIAS_MAP: dict[str, tuple[bool, bool]] = {
    **dict.fromkeys(("off", "none", "关闭", "false", "0"), (False, False)),
    **dict.fromkeys(("vertical", "up_down", "ud", "上下摆风", "上下"), (True, False)),
    **dict.fromkeys(("horizontal", "left_right", "lr", "左右摆风", "左右"), (False, True)),
    **dict.fromkeys(
        ("both", "all", "4way", "4-way", "on", "true", "1", "上下左右", "全向摆风"),
        (True, True),
    ),
}
def unify_ac_swing(vertical: bool, horizontal: bool) -> str:
    """Combine vertical and horizontal swing flags into unified 4-way AC swing mode."""
    if vertical and horizontal:
        return "both"
    if vertical:
        return "vertical"
    if horizontal:
        return "horizontal"
    return "off"
def split_ac_swing(mode: Any) -> tuple[bool, bool]:
    """Split unified 4-way AC swing mode into ``(vertical, horizontal)`` booleans via Rust."""
    try:
        return get_native_core().haier_split_ac_swing(mode)
    except ValueError as exc:
        raise HaierProtocolError(f"unsupported AC swing mode: {mode!r}") from exc
def decode_lhpa200_status(
    blob: bytes,
    _parts: tuple[int, bytes, bytes] | None = None,
) -> dict[str, Any] | None:
    """Decode a decrypted CAE/EPP ``6D01`` blob for ``LHPA200-1.0HU1``."""
    if _parts is None:
        return get_native_core().haier_decode_lhpa200_status(blob)
    parts = _parts
    if parts is None:
        return None
    frame_type, cmd, data = parts
    if frame_type == EPP_FRAME_TYPE_REFUSED or cmd == EPP_RPT_ALARM:
        return None
    if cmd != EPP_RPT_STATUS and len(data) < 46:
        return None
    if len(data) < 48:
        return None

    cur_temp = data[0]
    tgt_temp = data[1]
    odd_hot = _U16_BE.unpack_from(data, 4)[0]
    run_power = data[10]
    env_temp = data[36]
    energy_saved = _U32_BE.unpack_from(data, 38)[0]
    w23_hi = data[44]
    w23_lo = data[45]
    defrost = bool((w23_hi >> 4) & 1)
    heating = bool(w23_lo & 0x80)
    dual = bool(w23_lo & 0x40)
    power = bool(w23_lo & 0x01)

    return {
        "power": power,
        "mode": "dual_heat" if dual else "heat_pump",
        "target_temp": float(tgt_temp + 30),
        "current_temp": float(cur_temp),
        "ambient_temp": float((env_temp or 50) - 50),
        "heating": heating,
        "work_status": "加热" if heating else "保温",
        "defrost": defrost,
        "power_w": float(run_power * 100),
        "energy_kwh": float(energy_saved),
        "dual_heater": dual,
        "odd_hot_water": float(odd_hot),
    }
