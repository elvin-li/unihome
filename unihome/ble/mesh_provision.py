"""Xiaomi BLE Mesh 1.0/2.0 Secure GATT ``0xFE95`` Provisioner (``pb_type = 2``).

Implements Xiaomi's ``prov_mesh_secure`` (``auth_mode = 1, pb_type = 2``) handshake
over GATT ``0xFE95`` using either an ESPHome Bluetooth Proxy (`EspHomeProxyPool`) or
``bleak``, paired with a router ``miio_client`` loopback JSON-RPC channel
(``127.0.0.1:54322`` over SSH) for Xiaomi Cloud ``_sync.ble_mesh_*`` calls.

Protocol details match Xiaomi ``miio_bt`` binary behavior:
  * Base64 fields (``dev_mesh_pub``, ``dev_cert``, ``sign``, ``server_cert``,
    ``pub``) use URL-safe Base64 (``-``/``_``) while preserving ``=`` padding.
  * RDT ``0x03`` device payload splits into ``dev_info = [0:12].hex()``,
    ``manu_cert_id = [12:20][::-1].hex()``, and ``dev_mesh_pub = b64url([20:])``.
  * TLV ``0x04`` encodes each element/model entry as 8 bytes ``<HHHH``
    (``ele_num, model_hi16, model_lo16, app_key_index``).
  * TLV plaintext is encrypted with AES-128-CCM (``key=static_oob``,
    ``nonce=static_oob[:8]``, ``tag=4``).
  * ``_sync.ble_mesh_provision_done`` ``auth`` is ``sha256(static_oob)[:16].hex()``.

All cryptographic keys, certificates, and signatures stay strictly in RAM and
are scrubbed when provisioning completes or fails.
"""
from __future__ import annotations



import asyncio
import base64
import binascii
import contextlib
import hashlib
import inspect
import json
import logging
import math
import re
import secrets
import struct
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.net.engine import finish_cleanup, kill_process
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshConfig,
    _base_ssh_argv,
    _prepare_ssh_env,
    _remove_askpass,
    needs_legacy_rsa,
)

try:
    _mpc = get_native_core()
    _NATIVE_PROV_AUTH = getattr(_mpc, "compute_provision_auth", None)
    _NATIVE_PROV_DEVKEY = getattr(_mpc, "derive_provision_device_key", None)
    _NATIVE_PROV_ENC = getattr(_mpc, "encrypt_provision_data", None)
    _NATIVE_PROV_DEC = getattr(_mpc, "decrypt_provision_data", None)
except NativeKernelUnavailableError:
    _NATIVE_PROV_AUTH = None
    _NATIVE_PROV_DEVKEY = None
    _NATIVE_PROV_ENC = None
    _NATIVE_PROV_DEC = None
_UNSET = object()
BleakClient: Any = _UNSET
BleakScanner: Any = _UNSET
def _ensure_bleak() -> tuple[Any, Any]:
    """Import bleak lazily so module import does not pull CoreBluetooth/bleak eagerly."""
    global BleakClient, BleakScanner
    if BleakClient is _UNSET or BleakScanner is _UNSET:
        try:
            from bleak import BleakClient as _BleakClient, BleakScanner as _BleakScanner
        except Exception:  # pragma: no cover - optional fallback transport
            _BleakClient = None
            _BleakScanner = None
        if BleakClient is _UNSET:
            BleakClient = _BleakClient
        if BleakScanner is _UNSET:
            BleakScanner = _BleakScanner
    return BleakClient, BleakScanner
_LOG = logging.getLogger(__name__)
MI_SERVICE_UUID = "0000fe95-0000-1000-8000-00805f9b34fb"
MI_CONTROL_UUID = "00000010-0000-1000-8000-00805f9b34fb"
MI_SECURE_AUTH_UUID = "00000016-0000-1000-8000-00805f9b34fb"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"
# Control Point (0x0010) 4-byte little-endian opcodes
CTRL_START_REG = 0x00000040
CTRL_PROV_SUCCESS = 0x00000041
CTRL_PROV_FAILED = 0x00000042
CTRL_START_BIND = 0x00000043
# Xiaomi Reliable Data Transfer (RDT) control frames (sn == 0)
RDT_CMD = 0x00
RDT_ACK = 0x01
RDT_CMD_SINGLE = 0x02
RDT_ACK_SINGLE = 0x03
RDT_ACK_SUCCESS = 0x00
RDT_ACK_READY = 0x01
RDT_ACK_BUSY = 0x02
RDT_ACK_TIMEOUT = 0x03
RDT_ACK_CANCEL = 0x04
RDT_ACK_LOST = 0x05
# RDT payload data types
RDT_TYPE_DEV_CERT = 0x01
RDT_TYPE_PUBKEY = 0x03
RDT_TYPE_DEV_SIGN = 0x04
RDT_TYPE_CLOUD_CERT = 0x07
RDT_TYPE_SERVER_SIGN = 0x08
RDT_TYPE_SIGN = RDT_TYPE_SERVER_SIGN
RDT_TYPE_PROV_DATA = 0x09
# Provisioning TLV tags
TLV_DEVICE_KEY = 0x01
TLV_NET_INFO = 0x02
TLV_APP_KEY = 0x03
TLV_MODEL_BIND = 0x04
_MAX_RDT_PAYLOAD = 2048
_MAX_RDT_FRAMES = 128
_GATT_WRITE_PACE_S = 0.015
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}$")
_MIIO_LOCAL_PORT = 54322
_ST_U16 = struct.Struct("<H")
_ST_U32 = struct.Struct("<I")
_ST_RDT_CMD = struct.Struct("<HBBH")
_ST_RDT_ACK = struct.Struct("<HBB")
_ST_BB = struct.Struct("<BB")
_ST_HBIH = struct.Struct("<HBIH")
_ST_BBHH = struct.Struct("<BBHH")
_ST_HHHH = struct.Struct("<HHHH")
_LUA_RPC_BRIDGE = (
    'local n=require("nixio");'
    f'local s=assert(n.connect("127.0.0.1",{_MIIO_LOCAL_PORT}));'
    's:setopt("socket","rcvtimeo",15);'
    'local buf="";'
    'local function next_obj() '
    'local d,ins,esc,st=0,false,false,nil;'
    'while true do '
    'for i=1,#buf do '
    'local b=buf:byte(i);'
    'if st then '
    'if ins then '
    'if esc then esc=false elseif b==92 then esc=true elseif b==34 then ins=false end '
    'else '
    'if b==34 then ins=true elseif b==123 then d=d+1 elseif b==125 then '
    'd=d-1;if d==0 then local o=buf:sub(st,i);buf=buf:sub(i+1);return o end '
    'end '
    'end '
    'elseif b==123 then st=i;d=1 end '
    'end;'
    'local c=s:recv(4096);if not c or #c==0 then return nil end;buf=buf..c '
    'end '
    'end;'
    'while true do '
    'local l=io.read("*l");if not l then break end;'
    'assert(s:send(l));'
    'local o=next_obj();if not o then os.exit(1) end;'
    'io.write(o.."\\n");io.flush() '
    'end'
)
def _mac_to_int(mac: str) -> int:
    return int(mac.replace(":", ""), 16)
def _norm_mac(mac: str) -> str:
    s = str(mac or "").strip().upper()
    if not _MAC_RE.fullmatch(s):
        raise ValueError(f"invalid BLE MAC address: {mac!r}")
    return s
def _parse_int_or_hex(val: Any, default: int) -> int:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s, 16)
        except ValueError:
            return default
    return default
def _zero_bytearray(buf: bytearray | None) -> None:
    if isinstance(buf, bytearray):
        for i in range(len(buf)):
            buf[i] = 0
        buf.clear()
def b64url_encode(raw: bytes) -> str:
    """Encode bytes using URL-safe Base64 (``-``/``_``) retaining ``=`` padding."""
    return base64.urlsafe_b64encode(raw).decode("ascii")
def b64url_decode(text: str) -> bytes:
    """Decode URL-safe or standard Base64, restoring omitted ``=`` padding."""
    cleaned = "".join(str(text or "").split())
    if not cleaned:
        raise ValueError("empty base64 string")
    norm = cleaned.replace("-", "+").replace("_", "/")
    pad = (-len(norm)) % 4
    if pad == 3:
        raise ValueError("invalid base64 length")
    norm += "=" * pad
    try:
        return base64.b64decode(norm, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid base64 payload: {exc}") from exc
def split_dev_mesh_pub(raw_pub_blob: bytes) -> tuple[str, str, str]:
    """Split device RDT ``0x03`` blob into ``(dev_info, manu_cert_id, dev_mesh_pub)``."""
    if len(raw_pub_blob) <= 20:
        raise ValueError(f"dev_mesh_pub blob too short ({len(raw_pub_blob)}B <= 20B)")
    dev_info = raw_pub_blob[0:12].hex()
    manu_cert_id = raw_pub_blob[12:20][::-1].hex()
    dev_mesh_pub = b64url_encode(raw_pub_blob[20:])
    return dev_info, manu_cert_id, dev_mesh_pub
def rdt_encode_cmd(data_type: int, total_frames: int) -> bytes:
    """Encode an RDT transfer-start CMD packet (``sn=0, cmd=0, type, total_frames``)."""
    return _ST_RDT_CMD.pack(0, RDT_CMD, data_type & 0xFF, total_frames & 0xFFFF)
def rdt_encode_ack(ack_code: int, missing_sns: tuple[int, ...] | list[int] = ()) -> bytes:
    """Encode an RDT ACK packet (``sn=0, cmd=1, ack_code[, missing_sns...]``)."""
    hdr = _ST_RDT_ACK.pack(0, RDT_ACK, ack_code & 0xFF)
    if ack_code == RDT_ACK_LOST and missing_sns:
        return hdr + b"".join(_ST_U16.pack(int(s) & 0xFFFF) for s in missing_sns[:32])
    return hdr
def rdt_encode_seg(sn: int, chunk: bytes) -> bytes:
    """Encode a 1-based RDT data segment (``sn:u16le + payload``)."""
    return _ST_U16.pack(sn & 0xFFFF) + chunk
def pack_model_bind_list(elements: object, *, app_key_index: int = 0) -> bytes:
    """Serialize Mesh elements/models for TLV ``0x04`` (8 bytes ``<HHHH`` per model)."""
    if not isinstance(elements, list):
        return b""
    ak_idx = int(app_key_index) & 0x0FFF
    out = bytearray()
    for idx, elem in enumerate(elements[:16]):
        if not isinstance(elem, Mapping):
            continue
        models = elem.get("model_id")
        if not isinstance(models, list):
            continue
        seq = elem.get("num", idx)
        ele_num = (
            int(seq) & 0xFFFF
            if isinstance(seq, int) and not isinstance(seq, bool)
            else (idx & 0xFFFF)
        )
        for mid in models[:32]:
            if isinstance(mid, str):
                try:
                    mval = int(mid.strip(), 16)
                except ValueError:
                    continue
            elif isinstance(mid, int) and not isinstance(mid, bool):
                mval = mid
            else:
                continue
            entry = _ST_HHHH.pack(ele_num, (mval >> 16) & 0xFFFF, mval & 0xFFFF, ak_idx)
            if len(out) + len(entry) > 250:
                return bytes(out)
            out.extend(entry)
    return bytes(out)
def compute_provision_auth(static_oob: bytes) -> str:
    """Compute ``_sync.ble_mesh_provision_done`` ``auth`` hex string from 16-byte ``static_oob``."""
    if not isinstance(static_oob, (bytes, bytearray)) or len(static_oob) != 16:
        raise ValueError("static_oob must be 16 bytes")
    if _NATIVE_PROV_AUTH is not None:
        return _NATIVE_PROV_AUTH(static_oob)
    return hashlib.sha256(bytes(static_oob)).digest()[:16].hex()
def derive_device_key(static_oob: bytes, *, seed: bytes | None = None) -> bytes:
    """Derive 16-byte Mesh ``device_key`` using ``miio_bt`` XOR-folded ``SHA-256(seed || static_oob)``."""
    if not isinstance(static_oob, (bytes, bytearray)) or len(static_oob) != 16:
        raise ValueError("static_oob must be 16 bytes")
    if seed is None:
        r = secrets.token_bytes(16)
    elif isinstance(seed, (bytes, bytearray)) and len(seed) == 16:
        r = bytes(seed)
    else:
        raise ValueError("seed must be 16 bytes")
    if _NATIVE_PROV_DEVKEY is not None:
        return _NATIVE_PROV_DEVKEY(static_oob, r)
    digest = hashlib.sha256(r + bytes(static_oob)).digest()
    return bytes(digest[i] ^ digest[31 - i] for i in range(16))
def compose_provision_tlv(
    *,
    device_key: bytes,
    net_key: bytes,
    net_key_index: int,
    flags: int,
    iv_index: int,
    pri_address: int,
    app_key: bytes = b"",
    app_key_index: int = 0,
    model_bind_bytes: bytes = b"",
) -> bytes:
    """Compose Xiaomi Mesh 1.0 plaintext provisioning TLV payload."""
    if len(device_key) != 16 or len(net_key) != 16:
        raise ValueError("device_key and net_key must be 16 bytes")
    if not (1 <= pri_address <= 0x7FFF):
        raise ValueError("pri_address must be within 1..0x7FFF")
    buf = bytearray()
    buf.extend(_ST_BB.pack(TLV_DEVICE_KEY, 16))
    buf.extend(device_key)
    buf.extend(_ST_BB.pack(TLV_NET_INFO, 25))
    buf.extend(net_key)
    buf.extend(_ST_HBIH.pack(net_key_index & 0x0FFF, flags & 0xFF, iv_index & 0xFFFFFFFF, pri_address & 0x7FFF))
    if len(app_key) == 16:
        buf.extend(_ST_BBHH.pack(TLV_APP_KEY, 20, net_key_index & 0x0FFF, app_key_index & 0x0FFF))
        buf.extend(app_key)
    if model_bind_bytes:
        trimmed = model_bind_bytes[:250]
        buf.extend(_ST_BB.pack(TLV_MODEL_BIND, len(trimmed)))
        buf.extend(trimmed)
    return bytes(buf)
def parse_provision_tlv(plaintext: bytes) -> dict[int, bytes]:
    """Parse provisioning TLV stream into ``{tag: value_bytes}``."""
    out: dict[int, bytes] = {}
    pos = 0
    n = len(plaintext)
    while pos + 2 <= n:
        tag = plaintext[pos]
        length = plaintext[pos + 1]
        pos += 2
        if pos + length > n:
            break
        out[tag] = plaintext[pos : pos + length]
        pos += length
    return out
def encrypt_provision_data(static_oob: bytes, plaintext: bytes) -> bytes:
    """Encrypt provisioning TLV with AES-128-CCM (``key=static_oob``, ``nonce=static_oob[:8]``, ``tag=4``)."""
    if len(static_oob) != 16:
        raise ValueError("static_oob must be 16 bytes")
    if _NATIVE_PROV_ENC is not None:
        return _NATIVE_PROV_ENC(static_oob, plaintext)
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    return AESCCM(bytes(static_oob), tag_length=4).encrypt(bytes(static_oob[:8]), bytes(plaintext), b"")
def decrypt_provision_data(static_oob: bytes, ciphertext: bytes) -> bytes | None:
    """Decrypt provisioning TLV ciphertext (primarily for tests and self-checks)."""
    if len(static_oob) != 16 or len(ciphertext) < 4:
        return None
    if _NATIVE_PROV_DEC is not None:
        return _NATIVE_PROV_DEC(static_oob, ciphertext)
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM

        return AESCCM(bytes(static_oob), tag_length=4).decrypt(bytes(static_oob[:8]), bytes(ciphertext), b"")
    except Exception:
        return None
class MibleRdtChannel:
    """Xiaomi Mijia Reliable Data Transfer (RDT) framing over GATT ``0x0016``."""

    __slots__ = (
        "dmtu",
        "_tx_type",
        "_tx_segs",
        "_tx_active",
        "_rx_type",
        "_rx_total",
        "_rx_parts",
        "_rx_bytes",
        "_rx_active",
    )

    def __init__(self, dmtu: int = 18) -> None:
        self.dmtu: int = max(18, min(240, int(dmtu)))
        self._tx_type: int = 0
        self._tx_segs: list[bytes] = []
        self._tx_active: bool = False
        self._rx_type: int = 0
        self._rx_total: int = 0
        self._rx_parts: dict[int, bytes] = {}
        self._rx_bytes: int = 0
        self._rx_active: bool = False

    def _reset_rx(self) -> None:
        self._rx_type = 0
        self._rx_total = 0
        self._rx_parts.clear()
        self._rx_bytes = 0
        self._rx_active = False

    def reset(self) -> None:
        self._tx_type = 0
        self._tx_segs.clear()
        self._tx_active = False
        self._reset_rx()

    def start_send(self, data_type: int, payload: bytes) -> list[bytes]:
        """Begin an outbound RDT transfer; returns the initial CMD frame."""
        if not payload or len(payload) > _MAX_RDT_PAYLOAD:
            return []
        dmtu = self.dmtu
        segs = [payload[i : i + dmtu] for i in range(0, len(payload), dmtu)]
        if len(segs) > _MAX_RDT_FRAMES:
            return []
        self._tx_type = data_type & 0xFF
        self._tx_segs = segs
        self._tx_active = True
        return [rdt_encode_cmd(self._tx_type, len(segs))]

    def feed(self, pkt: bytes) -> tuple[list[bytes], tuple[int, bytes] | None, bool, str]:
        """Process one incoming ``0x0016`` notification.

        Returns ``(tx_packets, completed_rx_or_None, tx_completed, error_msg)``.
        """
        if len(pkt) < 3:
            return [], None, False, ""
        sn = _ST_U16.unpack_from(pkt, 0)[0]
        if sn == 0:
            if len(pkt) < 4:
                return [], None, False, ""
            cmd = pkt[2]
            sub = pkt[3]
            if cmd == RDT_CMD and len(pkt) >= 6:
                total = _ST_U16.unpack_from(pkt, 4)[0]
                if not (1 <= total <= _MAX_RDT_FRAMES):
                    return [rdt_encode_ack(RDT_ACK_CANCEL)], None, False, f"invalid rdt frame count {total}"
                self._rx_type = sub
                self._rx_total = total
                self._rx_parts.clear()
                self._rx_bytes = 0
                self._rx_active = True
                return [rdt_encode_ack(RDT_ACK_READY)], None, False, ""
            if cmd == RDT_CMD_SINGLE and len(pkt) >= 5:
                return [_ST_RDT_ACK.pack(0, RDT_ACK_SINGLE, 0)], (sub, pkt[4:]), False, ""
            if cmd == RDT_ACK and self._tx_active:
                if sub == RDT_ACK_READY:
                    return [rdt_encode_seg(i + 1, seg) for i, seg in enumerate(self._tx_segs)], None, False, ""
                if sub == RDT_ACK_SUCCESS:
                    self._tx_active = False
                    self._tx_segs.clear()
                    return [], None, True, ""
                if sub == RDT_ACK_LOST:
                    retrans = [
                        rdt_encode_seg(miss, self._tx_segs[miss - 1])
                        for off in range(4, len(pkt) - 1, 2)
                        if 1 <= (miss := _ST_U16.unpack_from(pkt, off)[0]) <= len(self._tx_segs)
                    ]
                    return retrans, None, False, ""
                self._tx_active = False
                self._tx_segs.clear()
                return [], None, False, f"rdt tx rejected ack={sub}"
            if cmd == RDT_ACK_SINGLE and self._tx_active:
                self._tx_active = False
                self._tx_segs.clear()
                if sub == 0:
                    return [], None, True, ""
                return [], None, False, f"rdt single tx rejected ack={sub}"
            return [], None, False, ""

        if not self._rx_active or not (1 <= sn <= self._rx_total):
            return [], None, False, ""
        part = pkt[2:]
        prev = self._rx_parts.get(sn)
        next_bytes = self._rx_bytes + len(part) - (len(prev) if prev is not None else 0)
        if next_bytes > _MAX_RDT_PAYLOAD:
            self._reset_rx()
            return [rdt_encode_ack(RDT_ACK_CANCEL)], None, False, "rdt rx payload exceeds limit"
        self._rx_parts[sn] = part
        self._rx_bytes = next_bytes
        if len(self._rx_parts) < self._rx_total:
            return [], None, False, ""
        full = b"".join(self._rx_parts[i] for i in range(1, self._rx_total + 1))
        rtype = self._rx_type
        self._reset_rx()
        return [rdt_encode_ack(RDT_ACK_SUCCESS)], (rtype, full), False, ""
class RouterMiioCloudRpc:
    """Persistent SSH -> Lua TCP bridge to router ``miio_client`` ``127.0.0.1:54322``."""

    def __init__(
        self,
        ssh_cfg: CentralSshConfig,
        *,
        connect_timeout: float = 10.0,
    ) -> None:
        self._cfg = ssh_cfg.validated()
        _ct = float("nan") if isinstance(connect_timeout, bool) else float(connect_timeout)
        self._connect_timeout = 10.0 if not math.isfinite(_ct) else max(3.0, _ct)
        self._proc: asyncio.subprocess.Process | None = None
        self._askpass_path: str | None = None
        self._lock = asyncio.Lock()
        self._next_id = int(time.time() * 1000) & 0x0FFFFFFF

    @classmethod
    def from_router_config(cls, raw: Mapping[str, Any], **kwargs: Any) -> RouterMiioCloudRpc:
        """Build from a router proxy or central SSH config mapping."""
        timeout_raw = raw.get("connect_timeout")
        cfg_dict: dict[str, Any] = {
            "host": raw.get("host") or raw.get("ssh_host") or "",
            "port": raw.get("port") or raw.get("ssh_port") or 22,
            "user": raw.get("user") or raw.get("username") or raw.get("ssh_user") or "root",
            "password": raw.get("password") or raw.get("ssh_password") or "",
            "key_path": raw.get("key_path") or raw.get("key_file") or raw.get("ssh_key_file") or "",
            "known_hosts": raw.get("known_hosts") or "",
        }
        if timeout_raw is not None:
            cfg_dict["connect_timeout"] = timeout_raw
        elif "connect_timeout" in kwargs:
            cfg_dict["connect_timeout"] = kwargs["connect_timeout"]
        cfg = CentralSshConfig.from_dict(cfg_dict)
        return cls(cfg, **kwargs)

    async def __aenter__(self) -> RouterMiioCloudRpc:
        await self.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def _cleanup_askpass(self) -> None:
        ap, self._askpass_path = self._askpass_path, None
        if ap:
            await asyncio.to_thread(_remove_askpass, ap)

    def _cleanup_askpass_sync(self) -> None:
        ap, self._askpass_path = self._askpass_path, None
        if ap:
            _remove_askpass(ap)

    async def _spawn_once(self, *, legacy_rsa: bool) -> asyncio.subprocess.Process:
        await self._cleanup_askpass()
        argv = _base_ssh_argv(self._cfg, legacy_rsa=legacy_rsa)
        argv.extend([f"{self._cfg.user}@{self._cfg.host}", f"lua -e {_shell_quote(_LUA_RPC_BRIDGE)}"])
        askpass_holder: list[str] = []
        askpass_cancel = threading.Event()
        try:
            env = await asyncio.to_thread(
                _prepare_ssh_env,
                self._cfg.password,
                self._cfg.known_hosts,
                askpass_holder,
                cancel_event=askpass_cancel,
            )
            self._askpass_path = askpass_holder[-1] if askpass_holder else None
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except BaseException:
            askpass_cancel.set()
            ap = self._askpass_path or (askpass_holder[-1] if askpass_holder else None)
            self._askpass_path = None
            if ap:
                await finish_cleanup(asyncio.to_thread(_remove_askpass, ap))
            raise
        return proc

    async def _connect_locked(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        self._proc = await self._spawn_once(legacy_rsa=False)

    async def connect(self) -> None:
        async with self._lock:
            await self._connect_locked()

    async def _restart_legacy_rsa(self) -> None:
        await self._close_proc()
        self._proc = await self._spawn_once(legacy_rsa=True)

    async def _close_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None and not proc.stdin.is_closing():
            with contextlib.suppress(Exception):
                proc.stdin.write_eof()
        await kill_process(proc, terminate_timeout=1.5)

    async def _close_resources(self) -> None:
        try:
            await self._close_proc()
        finally:
            await self._cleanup_askpass()

    async def close(self) -> None:
        async with self._lock:
            try:
                await finish_cleanup(self._close_resources(), grace=2.5)
            finally:
                self._cleanup_askpass_sync()

    async def call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        """Execute one Xiaomi Cloud JSON-RPC call via router ``127.0.0.1:54322``."""
        async with self._lock:
            last_err: Exception | None = None
            for attempt in range(2):
                await self._connect_locked()
                proc = self._proc
                if proc is None or proc.stdin is None or proc.stdout is None:
                    raise RuntimeError("router cloud RPC bridge unavailable")
                self._next_id += 1
                req_id = self._next_id
                wire = json.dumps({"id": req_id, "method": method, "params": params}, separators=(",", ":"), allow_nan=False) + "\n"
                try:
                    proc.stdin.write(wire.encode("utf-8"))
                    await asyncio.wait_for(proc.stdin.drain(), timeout=min(5.0, timeout))
                    while True:
                        raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                        if not raw_line:
                            err_bytes = b""
                            if proc.stderr is not None:
                                with contextlib.suppress(Exception):
                                    err_bytes = await asyncio.wait_for(proc.stderr.read(4096), timeout=1.0)
                            err_text = err_bytes.decode("utf-8", "replace").strip()
                            raise RuntimeError(err_text or f"router miio_client EOF on {method}")
                        line = raw_line.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        resp = json.loads(line)
                        if not isinstance(resp, dict):
                            continue
                        if resp.get("id") != req_id:
                            continue
                        await self._cleanup_askpass()
                        if "error" in resp and resp["error"] is not None:
                            raise RuntimeError(f"{method} cloud error: {resp['error']}")
                        res = resp.get("result")
                        if isinstance(res, dict):
                            return res
                        if method == "_sync.ble_mesh_provision_done" and res is not None:
                            return {"ok": True, "result": res}
                        raise RuntimeError(f"{method} invalid result: {res!r}")
                except asyncio.CancelledError:
                    self._cleanup_askpass_sync()
                    await finish_cleanup(self._close_resources(), grace=2.5)
                    raise
                except Exception as exc:
                    last_err = exc
                    if attempt == 0 and needs_legacy_rsa(str(exc)):
                        await self._restart_legacy_rsa()
                        continue
                    self._cleanup_askpass_sync()
                    await finish_cleanup(self._close_resources(), grace=2.5)
                    raise
            raise last_err or RuntimeError(f"router cloud RPC {method} failed")
def _shell_quote(arg: str) -> str:
    return "'" + arg.replace("'", "'\"'\"'") + "'"
def _find_cccd_handle(ch: Any) -> int:
    direct = int(getattr(ch, "cccd_handle", 0) or 0)
    if direct:
        return direct
    for desc in getattr(ch, "descriptors", ()) or ():
        if str(getattr(desc, "uuid", "")).lower() == CCCD_UUID:
            h = int(getattr(desc, "handle", 0) or 0)
            if h:
                return h
    return 0
class _GattNotifyDispatcher:
    """Central per-client GATT notify router keyed by ``addr_int``."""

    def __init__(self, orig_notify: Callable[[str, int, int, bytes], Any] | None) -> None:
        self.orig_notify = orig_notify
        self.sessions: dict[int, EspHomeGattSession] = {}

    def __call__(self, proxy_name: str, dev_addr: int, handle: int, data: bytes) -> None:
        sess = self.sessions.get(dev_addr)
        if sess is not None:
            sess._handle_notify(handle, data)
            return
        if callable(self.orig_notify):
            self.orig_notify(proxy_name, dev_addr, handle, data)
class EspHomeGattSession:
    """Managed GATT ``0xFE95`` session tunneled through an `EspHomeProxyPool` client."""

    def __init__(
        self,
        pool: Any,
        proxy_key: str,
        mac: str,
        *,
        address_type: int = 0,
        client: Any | None = None,
    ) -> None:
        self._pool = pool
        self.proxy_key = str(proxy_key)
        self.mac = _norm_mac(mac)
        self._addr_int = _mac_to_int(self.mac)
        self._address_type = int(address_type) & 0xFF
        self._client = client
        self.mtu: int = 23
        self._h_ctrl: int = 0
        self._h_auth: int = 0
        self._ctrl_cccd: int = 0
        self._auth_cccd: int = 0
        self._ctrl_with_rsp: bool = True
        self._auth_with_rsp: bool = False
        self._dispatcher: _GattNotifyDispatcher | None = None
        self._on_control: Callable[[bytes], None] | None = None
        self._on_auth: Callable[[bytes], None] | None = None
        self._on_disconnect: Callable[[], None] | None = None
        self._connected: bool = False

    def _resolve_client(self) -> Any:
        if self._client is not None:
            return self._client
        clients = getattr(self._pool, "_clients", None)
        if isinstance(clients, Mapping):
            self._client = clients.get(self.proxy_key)
        return self._client

    def _handle_notify(self, handle: int, data: bytes) -> None:
        if handle == 0 and not data:
            self._connected = False
            if self._on_disconnect is not None:
                with contextlib.suppress(Exception):
                    self._on_disconnect()
            return
        if handle == self._h_ctrl and self._on_control is not None:
            self._on_control(bytes(data))
        elif handle == self._h_auth and self._on_auth is not None:
            self._on_auth(bytes(data))

    def _dispatch_notify(self, _proxy_name: str, dev_addr: int, handle: int, data: bytes) -> None:
        if dev_addr == self._addr_int:
            self._handle_notify(handle, data)

    async def connect(self, *, timeout: float = 15.0) -> int:
        client = self._resolve_client()
        if client is None or not getattr(client, "connected", False):
            raise RuntimeError(f"ESPHome proxy {self.proxy_key} is not connected")
        if int(getattr(client, "connections_free", 0) or 0) <= 0:
            raise RuntimeError(f"ESPHome proxy {self.proxy_key} has no free BLE connection slots")

        lock = getattr(self._pool, "_connect_lock", None)
        if lock is not None:
            async with lock:
                return await self._connect_locked(client, timeout=timeout)
        return await self._connect_locked(client, timeout=timeout)

    async def _connect_locked(self, client: Any, *, timeout: float) -> int:
        mtu = await client.ble_connect(
            self._addr_int,
            address_type=self._address_type,
            use_cache=False,
            timeout=timeout,
        )
        self._connected = True
        try:
            self.mtu = max(23, int(mtu or 23))
            services = await client.ble_get_services(self._addr_int, timeout=10.0)
            h_ctrl = h_auth = ctrl_cccd = auth_cccd = 0
            ctrl_props = auth_props = 0
            for svc in services:
                if str(getattr(svc, "uuid", "")).lower() != MI_SERVICE_UUID:
                    continue
                for ch in getattr(svc, "characteristics", ()) or ():
                    cu = str(getattr(ch, "uuid", "")).lower()
                    props = int(getattr(ch, "properties", 0) or 0)
                    if cu == MI_CONTROL_UUID:
                        h_ctrl = int(getattr(ch, "handle", 0) or 0)
                        ctrl_cccd = _find_cccd_handle(ch)
                        ctrl_props = props
                    elif cu == MI_SECURE_AUTH_UUID:
                        h_auth = int(getattr(ch, "handle", 0) or 0)
                        auth_cccd = _find_cccd_handle(ch)
                        auth_props = props
            if not h_ctrl or not h_auth:
                raise RuntimeError(f"{self.mac} missing Mi Service 0xFE95 chars 0x0010/0x0016")
            self._h_ctrl = h_ctrl
            self._h_auth = h_auth
            self._ctrl_cccd = ctrl_cccd
            self._auth_cccd = auth_cccd
            self._ctrl_with_rsp = False if not ctrl_props else bool((ctrl_props & 0x08) and not (ctrl_props & 0x04))
            self._auth_with_rsp = False if not auth_props else bool((auth_props & 0x08) and not (auth_props & 0x04))

            cur = getattr(client, "_on_gatt_notify", None)
            dispatcher = cur if isinstance(cur, _GattNotifyDispatcher) else _GattNotifyDispatcher(cur)
            dispatcher.sessions[self._addr_int] = self
            client._on_gatt_notify = dispatcher
            self._dispatcher = dispatcher
            return self.mtu
        except Exception:
            await self.close()
            raise

    async def start_notify(
        self,
        on_control: Callable[[bytes], None],
        on_auth: Callable[[bytes], None],
        *,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session not connected")
        self._on_control = on_control
        self._on_auth = on_auth
        self._on_disconnect = on_disconnect
        for handle, cccd in ((self._h_ctrl, self._ctrl_cccd), (self._h_auth, self._auth_cccd)):
            await client.ble_start_notify(self._addr_int, handle, enable=True, timeout=6.0)
            if cccd and getattr(client, "supports_remote_caching", True):
                with contextlib.suppress(Exception):
                    await client.ble_write_descriptor(self._addr_int, cccd, b"\x01\x00", timeout=4.0)

    async def write_control(self, data: bytes) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session disconnected")
        await client.ble_write_gatt(
            self._addr_int,
            self._h_ctrl,
            data,
            response=self._ctrl_with_rsp,
            timeout=6.0,
        )

    async def write_auth(self, data: bytes) -> None:
        client = self._resolve_client()
        if client is None or not self._connected:
            raise RuntimeError("ESPHome GATT session disconnected")
        await client.ble_write_gatt(
            self._addr_int,
            self._h_auth,
            data,
            response=self._auth_with_rsp,
            timeout=6.0,
        )
        await asyncio.sleep(_GATT_WRITE_PACE_S)

    async def close(self) -> None:
        client = self._resolve_client()
        was_connected = self._connected
        self._connected = False
        try:
            if client is not None and was_connected and getattr(client, "connected", False):
                for h in (self._h_ctrl, self._h_auth):
                    if h:
                        with contextlib.suppress(Exception):
                            await finish_cleanup(
                                client.ble_start_notify(self._addr_int, h, enable=False, timeout=2.0),
                                grace=2.0,
                            )
                with contextlib.suppress(Exception):
                    await finish_cleanup(client.ble_disconnect(self._addr_int), grace=2.5)
        finally:
            disp, self._dispatcher = self._dispatcher, None
            if disp is not None:
                if disp.sessions.get(self._addr_int) is self:
                    disp.sessions.pop(self._addr_int, None)
                if not disp.sessions and client is not None and getattr(client, "_on_gatt_notify", None) is disp:
                    client._on_gatt_notify = disp.orig_notify
            self._on_control = None
            self._on_auth = None
            self._on_disconnect = None
class BleakGattSession:
    """Direct local Bluetooth GATT ``0xFE95`` fallback session using ``bleak``."""

    def __init__(self, mac: str, *, scan_timeout: float = 5.0) -> None:
        self.mac = _norm_mac(mac)
        _st = float("nan") if isinstance(scan_timeout, bool) else float(scan_timeout)
        self._scan_timeout = 5.0 if not math.isfinite(_st) else max(2.0, _st)
        self._client: Any = None
        self.mtu: int = 23
        self._ctrl_char: Any = MI_CONTROL_UUID
        self._auth_char: Any = MI_SECURE_AUTH_UUID
        self._ctrl_with_rsp: bool = False
        self._auth_with_rsp: bool = False
        self._on_control: Callable[[bytes], None] | None = None
        self._on_auth: Callable[[bytes], None] | None = None

    def _adv_matches_target(self, dev: Any, adv: Any, mac_rev: bytes) -> bool:
        if str(getattr(dev, "address", "") or "").upper() == self.mac:
            return True
        svc_data = getattr(adv, "service_data", None) or {}
        for k, raw in svc_data.items():
            ks = str(k).lower()
            if ks == MI_SERVICE_UUID or ks == "fe95" or "0000fe95-" in ks:
                if isinstance(raw, (bytes, bytearray)) and len(raw) >= 11 and bytes(raw[5:11]) == mac_rev:
                    return True
        return False

    async def _resolve_target(self) -> Any:
        if sys.platform != "darwin":
            return self.mac
        _, scanner_cls = _ensure_bleak()
        if scanner_cls is None:
            return self.mac
        mac_rev = bytes.fromhex(self.mac.replace(":", ""))[::-1]
        done = asyncio.Event()
        found: list[Any] = [None]

        def _on_detect(dev: Any, adv: Any) -> None:
            if not done.is_set() and self._adv_matches_target(dev, adv, mac_rev):
                found[0] = dev
                done.set()

        try:
            scanner = scanner_cls(detection_callback=_on_detect)
            async with scanner:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(done.wait(), timeout=self._scan_timeout)
        except TypeError:
            discovered = await scanner_cls.discover(timeout=self._scan_timeout, return_adv=True)
            for dev, adv in discovered.values():
                if self._adv_matches_target(dev, adv, mac_rev):
                    found[0] = dev
                    break

        if found[0] is not None:
            return found[0]
        raise RuntimeError(f"macOS CoreBluetooth could not discover {self.mac} advertising 0xFE95")

    @staticmethod
    def _prefer_write_with_response(ch: Any, *, default: bool) -> bool:
        props = {str(p).lower() for p in (getattr(ch, "properties", None) or ())}
        if not props:
            return default
        if "write-without-response" in props:
            return False
        if "write" in props:
            return True
        return default

    async def connect(self, *, timeout: float = 15.0) -> int:
        client_cls, _ = _ensure_bleak()
        if client_cls is None:
            raise RuntimeError("bleak is unavailable")
        target = await self._resolve_target()
        self._on_disconnect = None
        try:
            client = client_cls(
                target,
                timeout=timeout,
                disconnected_callback=lambda _c: callable(self._on_disconnect) and self._on_disconnect(),
            )
        except TypeError:
            client = client_cls(target, timeout=timeout)
        await client.connect()
        self._client = client
        raw_mtu = getattr(client, "mtu_size", 23)
        self.mtu = max(23, int(raw_mtu) if isinstance(raw_mtu, int) and not isinstance(raw_mtu, bool) else 23)
        self._ctrl_char = MI_CONTROL_UUID
        self._auth_char = MI_SECURE_AUTH_UUID
        self._ctrl_with_rsp = False
        self._auth_with_rsp = False
        services = getattr(client, "services", None) or ()
        for svc in services:
            if str(getattr(svc, "uuid", "")).lower() != MI_SERVICE_UUID:
                continue
            for ch in getattr(svc, "characteristics", ()) or ():
                cu = str(getattr(ch, "uuid", "")).lower()
                if cu == MI_CONTROL_UUID:
                    self._ctrl_char = ch
                    self._ctrl_with_rsp = self._prefer_write_with_response(ch, default=False)
                elif cu == MI_SECURE_AUTH_UUID:
                    self._auth_char = ch
                    self._auth_with_rsp = self._prefer_write_with_response(ch, default=False)
        return self.mtu

    async def start_notify(
        self,
        on_control: Callable[[bytes], None],
        on_auth: Callable[[bytes], None],
        *,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        self._on_disconnect = on_disconnect
        client = self._client
        if client is None:
            raise RuntimeError("bleak client not connected")
        self._on_control = on_control
        self._on_auth = on_auth
        await client.start_notify(self._ctrl_char, lambda _s, data: on_control(bytes(data)))
        await client.start_notify(self._auth_char, lambda _s, data: on_auth(bytes(data)))

    async def write_control(self, data: bytes) -> None:
        if self._client is None:
            raise RuntimeError("bleak client disconnected")
        await self._client.write_gatt_char(self._ctrl_char, data, response=self._ctrl_with_rsp)

    async def write_auth(self, data: bytes) -> None:
        if self._client is None:
            raise RuntimeError("bleak client disconnected")
        await self._client.write_gatt_char(self._auth_char, data, response=self._auth_with_rsp)
        await asyncio.sleep(_GATT_WRITE_PACE_S)

    async def close(self) -> None:
        client = self._client
        self._client = None
        if client is None:
            return
        with contextlib.suppress(Exception):
            await finish_cleanup(client.disconnect(), grace=2.5)
@dataclass(slots=True)
class ProvisionResult:
    """Outcome summary of one Xiaomi BLE Mesh 1.0 ``prov_mesh_secure`` run."""

    ok: bool
    did: str = ""
    mac: str = ""
    pdid: int = 0
    pri_address: int = 0
    ele_num: int = 1
    proxy_key: str = ""
    device_confirmed: bool = False
    cloud_done_confirmed: bool = False
    error: str = ""
async def _write_rdt_packets(session: Any, packets: list[bytes]) -> None:
    for pkt in packets:
        await session.write_auth(pkt)
async def _send_rdt_and_wait_ack(
    session: Any,
    rdt: MibleRdtChannel,
    auth_q: asyncio.Queue[bytes],
    data_type: int,
    payload: bytes,
    *,
    timeout: float,
) -> None:
    pkts = rdt.start_send(data_type, payload)
    if not pkts:
        raise RuntimeError(f"RDT outbound payload rejected for type 0x{data_type:02x}")
    await _write_rdt_packets(session, pkts)
    deadline = time.monotonic() + timeout
    while True:
        rem = max(0.1, deadline - time.monotonic())
        pkt = await asyncio.wait_for(auth_q.get(), timeout=rem)
        if not pkt:
            raise RuntimeError("peripheral disconnected during provisioning")
        tx_pkts, _rx_done, tx_done, err = rdt.feed(pkt)
        if tx_pkts:
            await _write_rdt_packets(session, tx_pkts)
        if err:
            raise RuntimeError(err)
        if tx_done:
            return
async def _recv_rdt_frame(
    session: Any,
    rdt: MibleRdtChannel,
    auth_q: asyncio.Queue[bytes],
    *,
    timeout: float,
) -> tuple[int, bytes]:
    deadline = time.monotonic() + timeout
    while True:
        rem = max(0.1, deadline - time.monotonic())
        pkt = await asyncio.wait_for(auth_q.get(), timeout=rem)
        if not pkt:
            raise RuntimeError("peripheral disconnected during provisioning")
        tx_pkts, rx_done, _tx_done, err = rdt.feed(pkt)
        if tx_pkts:
            await _write_rdt_packets(session, tx_pkts)
        if err:
            raise RuntimeError(err)
        if rx_done is not None:
            return rx_done
def _resolve_bind_keys(
    bind_res: Mapping[str, Any],
    *,
    default_net_key_index: int,
    default_app_key: bytes,
    default_app_key_index: int,
) -> tuple[bytes, int, int]:
    ak = default_app_key
    ak_idx = default_app_key_index
    nk_idx = default_net_key_index
    ak_obj = bind_res.get("appkey")
    if isinstance(ak_obj, Mapping):
        ak_hex = str(ak_obj.get("key") or "").strip()
        if len(ak_hex) == 32:
            parsed = bytes.fromhex(ak_hex)
            if len(parsed) == 16:
                ak = parsed
        if "id" in ak_obj:
            ak_idx = _parse_int_or_hex(ak_obj["id"], ak_idx) & 0x0FFF
        if "bind_id" in ak_obj:
            nk_idx = _parse_int_or_hex(ak_obj["bind_id"], nk_idx) & 0x0FFF
    if len(ak) != 16:
        raise RuntimeError("missing 16-byte Mesh app_key for bind TLV")
    return ak, ak_idx, nk_idx


async def async_provision_mesh_secure(
    *,
    session: Any,
    cloud_rpc: Any,
    mac: str,
    pdid: int,
    net_key: bytes,
    net_key_index: int = 0,
    iv_index: int = 0,
    default_app_key: bytes = b"",
    default_app_key_index: int = 0,
    connect_timeout: float | None = None,
    step_timeout: float = 15.0,
    total_timeout: float = 45.0,
) -> ProvisionResult:
    """Execute Xiaomi Mesh 1.0/2.0 Secure GATT ``0xFE95`` provisioning for one device."""
    norm_mac = _norm_mac(mac)
    if len(net_key) != 16:
        raise ValueError("net_key must be 16 bytes")
    if isinstance(pdid, bool) or int(pdid) <= 0:
        raise ValueError(f"invalid pdid: {pdid!r}")

    proxy_key = str(getattr(session, "proxy_key", "") or "")
    rdt = MibleRdtChannel(dmtu=18)
    ctrl_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
    auth_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)

    did = ""
    device_confirmed = False
    dev_cert_buf = bytearray()
    dev_pub_buf = bytearray()
    server_cert_buf = bytearray()
    cloud_pub_buf = bytearray()
    cloud_sign_buf = bytearray()
    dev_sign_buf = bytearray()
    static_oob_buf = bytearray()
    dev_key_buf = bytearray()
    app_key_buf = bytearray()
    tlv_buf = bytearray()
    cipher_buf = bytearray()

    async def _run_protocol() -> ProvisionResult:
        nonlocal did, device_confirmed
        await session.connect(timeout=step_timeout if connect_timeout is None else connect_timeout)

        def _on_disc() -> None:
            ctrl_q.put_nowait(b"")
            auth_q.put_nowait(b"")

        sn_params = inspect.signature(session.start_notify).parameters
        if "on_disconnect" in sn_params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sn_params.values()
        ):
            await session.start_notify(ctrl_q.put_nowait, auth_q.put_nowait, on_disconnect=_on_disc)
        else:
            await session.start_notify(ctrl_q.put_nowait, auth_q.put_nowait)

        # 1. Start registration & receive device cert (0x01) + pubkey blob (0x03)
        _LOG.debug("Mesh prov tx control mac=%s stage=start_reg code=0x%08x", norm_mac, CTRL_START_REG)
        await session.write_control(_ST_U32.pack(CTRL_START_REG))
        while not dev_cert_buf or not dev_pub_buf:
            rtype, payload = await _recv_rdt_frame(session, rdt, auth_q, timeout=step_timeout)
            _LOG.debug("Mesh prov rx rdt mac=%s stage=wait_reg rtype=0x%02x len=%d", norm_mac, rtype, len(payload))
            if rtype == RDT_TYPE_DEV_CERT:
                dev_cert_buf[:] = payload
            elif rtype == RDT_TYPE_PUBKEY:
                dev_pub_buf[:] = payload

        # 2. Authenticate device against Xiaomi Cloud
        dev_info, manu_cert_id, dev_mesh_pub = split_dev_mesh_pub(bytes(dev_pub_buf))
        auth_res = await cloud_rpc.call(
            "_sync.ble_mesh_device_auth",
            {
                "pdid": int(pdid),
                "dev_mesh_pub": dev_mesh_pub,
                "dev_cert": b64url_encode(bytes(dev_cert_buf)),
                "manu_cert_id": manu_cert_id,
                "dev_info": dev_info,
                "oob": 0,
                "code": "",
            },
            timeout=step_timeout,
        )
        did = str(auth_res.get("did") or "").strip()
        server_cert_buf[:] = b64url_decode(str(auth_res.get("server_cert") or ""))
        cloud_pub_buf[:] = b64url_decode(str(auth_res.get("pub") or ""))
        cloud_sign_buf[:] = b64url_decode(str(auth_res.get("sign") or ""))
        if not did or not server_cert_buf or not cloud_pub_buf or not cloud_sign_buf:
            raise RuntimeError("incomplete _sync.ble_mesh_device_auth response")

        # 3. Relay cloud cert / pub / sign to peripheral & read device signature
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_CLOUD_CERT, len(server_cert_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_CLOUD_CERT, bytes(server_cert_buf), timeout=step_timeout
        )
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_PUBKEY, len(cloud_pub_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_PUBKEY, bytes(cloud_pub_buf), timeout=step_timeout
        )
        _LOG.debug("Mesh prov tx rdt mac=%s stage=server_auth rtype=0x%02x len=%d", norm_mac, RDT_TYPE_SERVER_SIGN, len(cloud_sign_buf))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_SERVER_SIGN, bytes(cloud_sign_buf), timeout=step_timeout
        )

        while not dev_sign_buf:
            rtype, payload = await _recv_rdt_frame(session, rdt, auth_q, timeout=step_timeout)
            _LOG.debug("Mesh prov rx rdt mac=%s stage=wait_dev_sign rtype=0x%02x len=%d", norm_mac, rtype, len(payload))
            if rtype in (RDT_TYPE_DEV_SIGN, RDT_TYPE_SERVER_SIGN):
                dev_sign_buf[:] = payload

        # 4. Bind device in cloud & retrieve static_oob, unicast address, appkey & model list
        bind_res = await cloud_rpc.call(
            "_sync.ble_mesh_device_bind",
            {
                "auth_only": False,
                "did": did,
                "token": "",
                "mac": norm_mac,
                "pdid": int(pdid),
                "sign": b64url_encode(bytes(dev_sign_buf)),
            },
            timeout=step_timeout,
        )
        static_oob_buf[:] = bytes.fromhex(str(bind_res.get("static_oob") or "").strip())
        if len(static_oob_buf) != 16:
            raise RuntimeError("invalid 16-byte static_oob from cloud device_bind")

        raw_addr = bind_res.get("address")
        if raw_addr is None:
            raw_addr = bind_res.get("pri_address")
        if isinstance(raw_addr, bool) or not isinstance(raw_addr, int) or not (1 <= raw_addr <= 0x7FFF):
            raise RuntimeError(f"invalid unicast address from cloud device_bind: {raw_addr!r}")

        ak, ak_idx, nk_idx = _resolve_bind_keys(
            bind_res,
            default_net_key_index=net_key_index,
            default_app_key=default_app_key,
            default_app_key_index=default_app_key_index,
        )
        app_key_buf[:] = ak

        elements = bind_res.get("elements")
        if not isinstance(elements, list) or not elements:
            q_res = await cloud_rpc.call("_sync.ble_mesh_query_model", {"pdid": int(pdid)}, timeout=step_timeout)
            elements = q_res.get("elements")
        ele_num = len(elements) if isinstance(elements, list) and 1 <= len(elements) <= 16 else 1
        model_bind_bytes = pack_model_bind_list(elements, app_key_index=ak_idx)
        if not model_bind_bytes:
            raise RuntimeError(f"empty model bind list for pdid={pdid}")

        dk_hex = str(bind_res.get("device_key") or "").strip()
        if len(dk_hex) == 32:
            with contextlib.suppress(ValueError):
                dev_key_buf[:] = bytes.fromhex(dk_hex)
        if len(dev_key_buf) != 16:
            dev_key_buf[:] = derive_device_key(bytes(static_oob_buf))

        # 5. Send START_BIND and AES-CCM encrypted provisioning TLV over RDT 0x09
        tlv_buf[:] = compose_provision_tlv(
            device_key=bytes(dev_key_buf),
            net_key=net_key,
            net_key_index=nk_idx,
            flags=0,
            iv_index=iv_index,
            pri_address=raw_addr,
            app_key=bytes(app_key_buf),
            app_key_index=ak_idx,
            model_bind_bytes=model_bind_bytes,
        )
        cipher_buf[:] = encrypt_provision_data(bytes(static_oob_buf), bytes(tlv_buf))

        await session.write_control(_ST_U32.pack(CTRL_START_BIND))
        await _send_rdt_and_wait_ack(
            session, rdt, auth_q, RDT_TYPE_PROV_DATA, bytes(cipher_buf), timeout=step_timeout
        )

        # 6. Wait for Control Point PROV_SUCCESS (0x00000041)
        ctrl_deadline = time.monotonic() + min(10.0, step_timeout)
        while True:
            rem = max(0.1, ctrl_deadline - time.monotonic())
            pkt = await asyncio.wait_for(ctrl_q.get(), timeout=rem)
            if not pkt:
                raise RuntimeError("peripheral disconnected before CTRL_PROV_SUCCESS")
            if len(pkt) < 4:
                continue
            code = _ST_U32.unpack_from(pkt, 0)[0]
            _LOG.debug("Mesh prov rx control mac=%s stage=wait_result code=0x%08x", norm_mac, code)
            if code == CTRL_PROV_SUCCESS:
                device_confirmed = True
                break
            if code == CTRL_PROV_FAILED:
                raise RuntimeError("device reported CTRL_PROV_FAILED (0x00000042)")

        # 7. Notify Xiaomi Cloud provision_done (never send failure result once device_confirmed is True)
        cloud_done_ok = False
        cloud_done_err = ""
        dev_key_hex = bytes(dev_key_buf).hex()
        auth_hex = compute_provision_auth(bytes(static_oob_buf))
        try:
            await cloud_rpc.call(
                "_sync.ble_mesh_provision_done",
                {"result": 0, "did": did, "from": 1, "device_key": dev_key_hex, "auth": auth_hex},
                timeout=step_timeout,
            )
            cloud_done_ok = True
        except Exception as done_exc:
            cloud_done_err = f"provision_done_pending: {done_exc}"
            _LOG.warning(
                "Mesh prov device confirmed (%s) but cloud provision_done failed: %s",
                norm_mac,
                done_exc,
            )
        finally:
            dev_key_hex = ""
            auth_hex = ""

        return ProvisionResult(
            ok=True,
            did=did,
            mac=norm_mac,
            pdid=int(pdid),
            pri_address=raw_addr,
            ele_num=ele_num,
            proxy_key=proxy_key,
            device_confirmed=True,
            cloud_done_confirmed=cloud_done_ok,
            error=cloud_done_err,
        )

    try:
        return await asyncio.wait_for(_run_protocol(), timeout=total_timeout)
    except Exception as exc:
        if did and not device_confirmed:
            fail_dev_key = bytes(dev_key_buf) if len(dev_key_buf) == 16 else bytes(16)
            fail_oob = bytes(static_oob_buf) if len(static_oob_buf) == 16 else bytes(16)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    cloud_rpc.call(
                        "_sync.ble_mesh_provision_done",
                        {
                            "result": 1,
                            "did": did,
                            "from": 1,
                            "device_key": fail_dev_key.hex(),
                            "auth": compute_provision_auth(fail_oob),
                        },
                        timeout=5.0,
                    ),
                    timeout=5.0,
                )
        return ProvisionResult(
            ok=False,
            did=did,
            mac=norm_mac,
            pdid=int(pdid),
            proxy_key=proxy_key,
            device_confirmed=device_confirmed,
            cloud_done_confirmed=False,
            error=str(exc) or exc.__class__.__name__,
        )
    finally:
        rdt.reset()
        for buf in (
            dev_cert_buf,
            dev_pub_buf,
            server_cert_buf,
            cloud_pub_buf,
            cloud_sign_buf,
            dev_sign_buf,
            static_oob_buf,
            dev_key_buf,
            app_key_buf,
            tlv_buf,
            cipher_buf,
        ):
            _zero_bytearray(buf)
        with contextlib.suppress(Exception):
            await finish_cleanup(session.close(), grace=3.0)


def _sample_rssi(sample: Any) -> int | None:
    if isinstance(sample, (int, float)) and not isinstance(sample, bool) and math.isfinite(sample):
        return int(round(sample))
    for attr in ("ema_rssi", "rssi_ewma", "rssi"):
        val = getattr(sample, attr, None)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
            return int(round(val))
    return None


def select_best_esphome_proxies(
    pool: Any,
    mac: str,
    *,
    did: str = "",
    ble_adapter: Any | None = None,
) -> list[tuple[str, int, int]]:
    """Return ``[(proxy_key, rssi, address_type), ...]`` sorted best-first with free slots."""
    clients = getattr(pool, "_clients", None)
    resolve = getattr(pool, "_resolve_device_rssi_map", None)
    if not isinstance(clients, Mapping):
        return []
    norm_mac = _norm_mac(mac)
    rssi_map: Mapping[str, Any] = {}
    if callable(resolve):
        rssi_map = resolve(target_did=str(did or ""), target_mac=norm_mac) or {}

    cands = getattr(pool, "_candidates", None)
    cand_atype = 0
    if isinstance(cands, Mapping):
        for cand in cands.values():
            if str(getattr(cand, "ble_mac", "") or "").upper() == norm_mac:
                cand_atype = int(getattr(cand, "address_type", 0) or 0)
                break

    eligible: list[tuple[int, int, str, int]] = []
    seen_keys: set[str] = set()
    for pkey, sample in rssi_map.items():
        cl = clients.get(pkey)
        if cl is None or not getattr(cl, "connected", False):
            continue
        free = int(getattr(cl, "connections_free", 0) or 0)
        if free <= 0:
            continue
        rssi_val = _sample_rssi(sample)
        if rssi_val is None:
            continue
        seen_keys.add(str(pkey))
        eligible.append((rssi_val, free, str(pkey), cand_atype))

    if not eligible:
        adapter = ble_adapter if ble_adapter is not None else getattr(pool, "adapter", None)
        obs_fn = getattr(adapter, "proxy_observations", None) if adapter is not None else None
        if callable(obs_fn):
            obs = obs_fn(norm_mac) or {}
            if isinstance(obs, Mapping):
                for pkey, cl in clients.items():
                    if str(pkey) in seen_keys or not getattr(cl, "connected", False):
                        continue
                    free = int(getattr(cl, "connections_free", 0) or 0)
                    if free <= 0:
                        continue
                    obs_entry = obs.get(pkey)
                    if obs_entry is None:
                        obs_entry = obs.get(f"esphome:{pkey}")
                    rssi_val = _sample_rssi(obs_entry)
                    if rssi_val is None:
                        continue
                    seen_keys.add(str(pkey))
                    eligible.append((rssi_val, free, str(pkey), cand_atype))

    # Fallback: include connected proxies even before RSSI affinity is recorded.
    if not eligible:
        for pkey, cl in clients.items():
            if str(pkey) in seen_keys or not getattr(cl, "connected", False):
                continue
            free = int(getattr(cl, "connections_free", 0) or 0)
            if free <= 0:
                continue
            eligible.append((-999, free, str(pkey), cand_atype))

    eligible.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [(pkey, rssi_val, atype) for rssi_val, _free, pkey, atype in eligible]


__all__ = [
    "BleakGattSession",
    "CTRL_PROV_FAILED",
    "CTRL_PROV_SUCCESS",
    "CTRL_START_BIND",
    "CTRL_START_REG",
    "EspHomeGattSession",
    "MI_CONTROL_UUID",
    "MI_SECURE_AUTH_UUID",
    "MI_SERVICE_UUID",
    "MibleRdtChannel",
    "ProvisionResult",
    "RDT_ACK",
    "RDT_ACK_BUSY",
    "RDT_ACK_CANCEL",
    "RDT_ACK_LOST",
    "RDT_ACK_READY",
    "RDT_ACK_SINGLE",
    "RDT_ACK_SUCCESS",
    "RDT_ACK_TIMEOUT",
    "RDT_CMD",
    "RDT_CMD_SINGLE",
    "RDT_TYPE_CLOUD_CERT",
    "RDT_TYPE_DEV_CERT",
    "RDT_TYPE_DEV_SIGN",
    "RDT_TYPE_PROV_DATA",
    "RDT_TYPE_PUBKEY",
    "RDT_TYPE_SERVER_SIGN",
    "RDT_TYPE_SIGN",
    "RouterMiioCloudRpc",
    "TLV_APP_KEY",
    "TLV_DEVICE_KEY",
    "TLV_MODEL_BIND",
    "TLV_NET_INFO",
    "async_provision_mesh_secure",
    "b64url_decode",
    "b64url_encode",
    "compose_provision_tlv",
    "compute_provision_auth",
    "decrypt_provision_data",
    "derive_device_key",
    "encrypt_provision_data",
    "pack_model_bind_list",
    "parse_provision_tlv",
    "rdt_encode_ack",
    "rdt_encode_cmd",
    "rdt_encode_seg",
    "select_best_esphome_proxies",
    "split_dev_mesh_pub",
]
