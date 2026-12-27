"""Pure-async TaiSEIA 101 LAN client & SSDP discovery for Panasonic CZ-T006/CZ-T007 modules.

Hardware quirk: Panasonic Taiwan Wi-Fi adapters (CZ-T006 / CZ-T007) listen on TCP port
``57223`` and often respond with bare-LF (``\\n``) HTTP headers rather than ``\\r\\n``,
and advertise SSDP search target ``urn:schemas-upnp-org:device:airconditonDevice:1``
(vendor typo intentionally preserved). We therefore use raw ``asyncio.open_connection``
with a lenient HTTP/1.1 parser instead of strict HTTP clients.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass
import re
from typing import Any
from urllib.parse import urlsplit

from unihome.net.engine import safe_close_writer
from unihome.platforms._lan_common import clamp_finite_int, ipv4_broadcast_addrs, norm_mac_colon

TAISEIA_PORT = 57223
SSDP_MULTICAST = "239.255.255.250"
SSDP_PORT = 1900

SSDP_SEARCH_TARGETS: tuple[str, ...] = (
    "urn:schemas-upnp-org:service:SwitchPower:1",
    "urn:schemas-upnp-org:device:airconditonDevice:1",
)
SSDP_MARKERS: tuple[str, ...] = ("switchpower", "57223", "airconditon", "panasonic")

SOAP_PATH = "/SmartHome/Control"
DEVICE_XML_PATH = "/device.xml"
SOAP_ACTION = '"urn:schemas-upnp-org:service:SwitchPower:1#SetSaanet"'

TYPE_ID_AC = 1
TYPE_ID_DEHUMIDIFIER = 4
TYPE_ID_PURIFIER = 8
TYPE_ID_ERV = 0x0E

TYPE_ID_MODELS: dict[int, tuple[str, str]] = {
    TYPE_ID_AC: ("panasonic.ac.lan", "Panasonic TaiSEIA Air Conditioner"),
    TYPE_ID_DEHUMIDIFIER: ("panasonic.dehumidifier.lan", "Panasonic TaiSEIA Dehumidifier"),
    TYPE_ID_PURIFIER: ("panasonic.purifier.lan", "Panasonic TaiSEIA Air Purifier"),
    TYPE_ID_ERV: ("panasonic.erv.lan", "Panasonic TaiSEIA ERV"),
}

_AC_MODE_FROM_WIRE: dict[int, str] = {
    0: "cool",
    1: "dry",
    2: "fan",
    3: "auto",
    4: "heat",
}
_AC_MODE_TO_WIRE: dict[str, int] = {v: k for k, v in _AC_MODE_FROM_WIRE.items()}

_RE_RET_SAANET = re.compile(r"<RetSaanetValue>\s*([0-9A-Fa-f]+)\s*</RetSaanetValue>", re.I)
_RE_UDN = re.compile(r"<UDN>\s*([^<]+?)\s*</UDN>", re.I)
_RE_MODEL_NAME = re.compile(r"<modelName>\s*([^<]*?)\s*</modelName>", re.I)
_RE_MODEL_DESC = re.compile(r"<modelDescription>\s*([^<]*?)\s*</modelDescription>", re.I)
_RE_LOCATION = re.compile(r"^LOCATION:\s*(\S+)", re.I | re.M)
_RE_CONTENT_LEN = re.compile(r"^Content-Length:\s*(\d+)", re.I | re.M)


@dataclass(frozen=True, slots=True)
class TaiseiaDiscoveryInfo:
    """Discovered TaiSEIA 101 UPnP appliance."""

    host: str
    port: int
    mac: str
    device_id: str
    type_id: int
    model: str
    name: str
    model_name: str = ""
    sw_version: str = ""
    protocol: str = "taiseia"


_NATIVE_CORE = __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core()
_NATIVE_TAISEIA_MAKE = getattr(_NATIVE_CORE, "taiseia_make_pdu", None)
_NATIVE_TAISEIA_PARSE = getattr(_NATIVE_CORE, "taiseia_parse_pdu_hex", None)
_NATIVE_TAISEIA_STATES = getattr(_NATIVE_CORE, "taiseia_parse_all_states", None)


def make_pdu(type_id: int, service_id: int, value: int, *, write: bool = False) -> bytes:
    """Build a 6-byte TaiSEIA 101 SAANET PDU with trailing XOR checksum."""
    if _NATIVE_TAISEIA_MAKE is not None:
        return _NATIVE_TAISEIA_MAKE(int(type_id), int(service_id), int(value), bool(write))
    sid = (int(service_id) & 0x7F) | (0x80 if write else 0)
    v = int(value) & 0xFFFF
    body = bytes((0x06, int(type_id) & 0xFF, sid, (v >> 8) & 0xFF, v & 0xFF))
    csum = 0
    for b in body:
        csum ^= b
    return body + bytes((csum,))


def parse_pdu_hex(hex_str: str) -> bytes | None:
    """Decode and validate a TaiSEIA SAANET hex response; return ``None`` on error/reject."""
    if _NATIVE_TAISEIA_PARSE is not None:
        return _NATIVE_TAISEIA_PARSE(str(hex_str or ""))
    clean = str(hex_str or "").strip()
    if len(clean) < 12 or len(clean) % 2 != 0:
        return None
    if clean.upper() == "FFFFFFFFFFFF":
        return None
    try:
        raw = bytes.fromhex(clean)
    except ValueError:
        return None
    if len(raw) < 6 or (raw[2] & 0x7F) == 0x7F:
        return None
    csum = 0
    for b in raw[:-1]:
        csum ^= b
    if csum != raw[-1]:
        return None
    return raw


def parse_all_states(resp: bytes) -> dict[int, int]:
    """Parse ``AllStates`` register response into ``{service_id: u16_value}``."""
    if _NATIVE_TAISEIA_STATES is not None:
        return _NATIVE_TAISEIA_STATES(resp)
    if len(resp) < 6:
        return {}
    payload = resp[3:-1]
    out: dict[int, int] = {}
    for pos in range(0, len(payload) - 2, 3):
        sid = payload[pos]
        val = (payload[pos + 1] << 8) | payload[pos + 2]
        out[sid] = val
    return out


def model_for_type_id(type_id: int | None) -> tuple[str, str]:
    """Return ``(model, description)`` for a TaiSEIA ``type_id``."""
    if type_id is None:
        return ("panasonic.ac.lan", "Panasonic TaiSEIA Device")
    return TYPE_ID_MODELS.get(int(type_id), ("panasonic.ac.lan", "Panasonic TaiSEIA Device"))


def infer_type_id_from_registers(regs: Mapping[int, int], *, hint: int | None = None) -> int:
    """Infer SA ``type_id`` when not known a priori."""
    if hint in TYPE_ID_MODELS:
        return int(hint)
    if 0x0A in regs or 0x04 in regs and 0x07 in regs and 0x03 not in regs:
        return TYPE_ID_DEHUMIDIFIER
    if 0x56 in regs or 0x15 in regs:
        return TYPE_ID_ERV
    if (0x50 in regs or 0x53 in regs) and 0x03 not in regs and 0x04 not in regs:
        return TYPE_ID_PURIFIER
    return TYPE_ID_AC


def _signed_i16(raw: int) -> int:
    return raw - 0x10000 if raw >= 0x8000 else raw


def decode_taiseia_state(type_id: int, regs: Mapping[int, int]) -> dict[str, Any]:
    """Decode TaiSEIA register map into normalized Panasonic local state."""
    state: dict[str, Any] = {}
    if 0x00 in regs:
        state["power"] = bool(regs[0x00] & 0x01)

    if type_id == TYPE_ID_AC:
        if 0x01 in regs and regs[0x01] in _AC_MODE_FROM_WIRE:
            state["mode"] = _AC_MODE_FROM_WIRE[regs[0x01]]
        if 0x02 in regs:
            sp = int(regs[0x02])
            state["fan_level"] = "auto" if sp == 0 else f"level_{max(1, min(8, sp))}"
        if 0x03 in regs:
            tt = _signed_i16(regs[0x03])
            if 10 <= tt <= 40:
                state["target_temp"] = float(tt)
        if 0x04 in regs:
            it = _signed_i16(regs[0x04])
            if -40 <= it <= 70:
                state["indoor_temp"] = float(it)
        if 0x21 in regs:
            ot = _signed_i16(regs[0x21])
            if -50 <= ot <= 70:
                state["outdoor_temp"] = float(ot)
        if 0x08 in regs:
            state["nanoe"] = bool(regs[0x08])
        if 0x1A in regs:
            state["turbo"] = bool(regs[0x1A])
        if 0x1B in regs:
            state["eco"] = bool(regs[0x1B])
        if 0x37 in regs and 0 <= regs[0x37] < 9999:
            state["pm25"] = int(regs[0x37])
    elif type_id == TYPE_ID_DEHUMIDIFIER:
        if 0x01 in regs:
            state["mode"] = str(regs[0x01])
        if 0x04 in regs and 20 <= regs[0x04] <= 90:
            state["target_humidity"] = int(regs[0x04])
        if 0x07 in regs and 0 <= regs[0x07] <= 100:
            state["humidity"] = float(regs[0x07])
        if 0x0A in regs:
            state["tank_full"] = bool(regs[0x0A])
        if 0x0D in regs:
            state["nanoe"] = bool(regs[0x0D])
        if 0x0E in regs:
            sp = int(regs[0x0E])
            state["fan_level"] = "auto" if sp == 0 else f"level_{max(1, min(8, sp))}"
        if 0x53 in regs and 0 <= regs[0x53] < 9999:
            state["pm25"] = int(regs[0x53])
    elif type_id == TYPE_ID_PURIFIER:
        fan_reg = regs.get(0x0E, regs.get(0x01))
        if fan_reg is not None:
            sp = int(fan_reg)
            state["fan_level"] = "auto" if sp == 0 else f"level_{max(1, min(8, sp))}"
        nanoe_reg = regs.get(0x0D, regs.get(0x07))
        if nanoe_reg is not None:
            state["nanoe"] = bool(nanoe_reg)
        pm_reg = regs.get(0x53, regs.get(0x50))
        if pm_reg is not None and 0 <= pm_reg < 9999:
            state["pm25"] = int(pm_reg)
    elif type_id == TYPE_ID_ERV:
        if 0x15 in regs or 0x01 in regs:
            state["mode"] = str(regs.get(0x15, regs.get(0x01)))
        fan_reg = regs.get(0x56, regs.get(0x02))
        if fan_reg is not None:
            sp = int(fan_reg)
            state["fan_level"] = "auto" if sp == 0 else f"level_{max(1, min(8, sp))}"
        if 0x04 in regs:
            it = _signed_i16(regs[0x04])
            if -40 <= it <= 70:
                state["indoor_temp"] = float(it)
        if 0x05 in regs:
            ot = _signed_i16(regs[0x05])
            if -50 <= ot <= 70:
                state["outdoor_temp"] = float(ot)
    return state


def encode_taiseia_commands(type_id: int, changes: Mapping[str, Any]) -> list[tuple[int, int]]:
    """Encode normalized property updates into ``(service_id, u16_value)`` writes."""
    writes: list[tuple[int, int]] = []
    if "power" in changes:
        writes.append((0x00, 1 if bool(changes["power"]) else 0))

    if type_id == TYPE_ID_AC:
        if "mode" in changes:
            m = _AC_MODE_TO_WIRE.get(str(changes["mode"]).strip().lower())
            if m is None:
                raise ValueError(f"unsupported TaiSEIA AC mode: {changes['mode']!r}")
            writes.append((0x01, m))
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            if raw_fan == "auto":
                writes.append((0x02, 0))
            elif raw_fan.startswith("level_"):
                tail = raw_fan.split("_", 1)[1]
                writes.append((0x02, max(1, min(8, int(tail)))) if (tail.isascii() and tail.isdigit()) else (0x02, 0))
            elif raw_fan.isascii() and raw_fan.isdigit():
                writes.append((0x02, max(0, min(8, int(raw_fan)))))
            else:
                writes.append((0x02, 0))
        if "target_temp" in changes:
            writes.append((0x03, clamp_finite_int(changes["target_temp"], 16, 32, "target_temp")))
        if "nanoe" in changes:
            writes.append((0x08, 1 if bool(changes["nanoe"]) else 0))
    elif type_id == TYPE_ID_DEHUMIDIFIER:
        if "target_humidity" in changes:
            writes.append((0x04, clamp_finite_int(changes["target_humidity"], 30, 85, "target_humidity")))
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            tail = raw_fan.removeprefix("level_")
            val = 0 if raw_fan == "auto" else int(tail) if (tail.isascii() and tail.isdigit()) else 1
            writes.append((0x0E, max(0, min(8, val))))
    elif type_id == TYPE_ID_PURIFIER:
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            tail = raw_fan.removeprefix("level_")
            val = 0 if raw_fan == "auto" else int(tail) if (tail.isascii() and tail.isdigit()) else 1
            writes.append((0x01, max(0, min(8, val))))
    elif type_id == TYPE_ID_ERV:
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            tail = raw_fan.removeprefix("level_")
            val = 0 if raw_fan == "auto" else int(tail) if (tail.isascii() and tail.isdigit()) else 1
            writes.append((0x02, max(0, min(8, val))))
    return writes


def _parse_lenient_http_response(raw: bytes) -> tuple[int, bytes]:
    """Parse HTTP/1.x status & body even when headers use bare ``\\n`` instead of ``\\r\\n``."""
    norm = raw.replace(b"\r\n", b"\n")
    head_bytes, sep, body = norm.partition(b"\n\n")
    if not sep:
        return 0, raw
    head = head_bytes.decode("latin-1", errors="replace")
    first_line = head.split("\n", 1)[0]
    parts = first_line.split()
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isascii() and parts[1].isdigit() else 0
    m = _RE_CONTENT_LEN.search(head)
    if m:
        clen = int(m.group(1))
        body = body[:clen]
    return status, body


MAX_TAISEIA_HTTP_BYTES = 262_144


def _find_http_body_start(buf: bytearray) -> int:
    idx_crlf = buf.find(b"\r\n\r\n")
    idx_lf = buf.find(b"\n\n")
    if idx_crlf >= 0 and (idx_lf < 0 or idx_crlf < idx_lf):
        return idx_crlf + 4
    if idx_lf >= 0:
        return idx_lf + 2
    return -1


class TaiseiaClient:
    """Lenient TCP/SOAP client for Panasonic TaiSEIA 101 Wi-Fi adapters (TCP 57223)."""

    def __init__(
        self,
        host: str,
        port: int = TAISEIA_PORT,
        *,
        timeout: float = 3.0,
        type_id: int | None = None,
        open_connection: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port or TAISEIA_PORT)
        self.timeout = max(0.5, float(timeout))
        self.type_id = type_id
        self._open_connection = open_connection or asyncio.open_connection

    async def _raw_http(self, req_bytes: bytes) -> tuple[int, bytes]:
        reader, writer = await asyncio.wait_for(
            self._open_connection(self.host, self.port),
            timeout=self.timeout,
        )
        try:
            writer.write(req_bytes)
            await asyncio.wait_for(writer.drain(), timeout=self.timeout)
            buf = bytearray()
            body_start = -1
            expected_clen: int | None = None
            while True:
                try:
                    chunk = await asyncio.wait_for(reader.read(4096), timeout=self.timeout)
                except TimeoutError:
                    if not buf or body_start < 0:
                        raise
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_TAISEIA_HTTP_BYTES:
                    raise ValueError("TaiSEIA HTTP response exceeded maximum allowed size")
                if body_start < 0:
                    body_start = _find_http_body_start(buf)
                    if body_start >= 0:
                        head_txt = bytes(buf[:body_start]).decode("latin-1", errors="replace")
                        m = _RE_CONTENT_LEN.search(head_txt)
                        if m:
                            expected_clen = int(m.group(1))
                            if expected_clen > MAX_TAISEIA_HTTP_BYTES:
                                raise ValueError("TaiSEIA Content-Length exceeded maximum allowed size")
                if body_start >= 0:
                    body_len = len(buf) - body_start
                    if expected_clen is not None and body_len >= expected_clen:
                        break
                    if (
                        buf.find(b"</s:Envelope>", body_start) >= 0
                        or buf.find(b"</root>", body_start) >= 0
                        or buf.find(b"</RetSaanetValue>", body_start) >= 0
                    ):
                        break
            return _parse_lenient_http_response(bytes(buf))
        finally:
            await safe_close_writer(writer, timeout=0.5)

    def _host_header(self) -> str:
        clean = self.host.strip().strip("[]")
        return f"[{clean}]:{self.port}" if ":" in clean else f"{clean}:{self.port}"

    async def get_device_xml(self) -> dict[str, str]:
        req = (
            f"GET {DEVICE_XML_PATH} HTTP/1.1\r\n"
            f"Host: {self._host_header()}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        status, body = await self._raw_http(req)
        if status == 0 or status >= 400:
            raise ConnectionError(f"TaiSEIA device.xml HTTP {status}")
        text = body.decode("utf-8", errors="replace")
        udn_m = _RE_UDN.search(text)
        udn = udn_m.group(1) if udn_m else ""
        tail = re.sub(r"[^0-9A-Fa-f]", "", udn)[-12:]
        mac = norm_mac_colon(tail) if len(tail) == 12 else ""
        mn_m = _RE_MODEL_NAME.search(text)
        md_m = _RE_MODEL_DESC.search(text)
        return {
            "udn": udn,
            "mac": mac,
            "model_name": mn_m.group(1).strip() if mn_m else "",
            "model_desc": md_m.group(1).strip() if md_m else "",
        }

    async def send_saanet(self, pdu_hex: str) -> bytes:
        envelope = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            "<s:Body>"
            '<u:SetSaanet xmlns:u="urn:schemas-upnp-org:service:SwitchPower:1">'
            f"<NewSaanetValue>{pdu_hex}</NewSaanetValue>"
            "</u:SetSaanet>"
            "</s:Body></s:Envelope>"
        ).encode()
        req = (
            f"POST {SOAP_PATH} HTTP/1.1\r\n"
            f"Host: {self._host_header()}\r\n"
            'Content-Type: text/xml; charset="utf-8"\r\n'
            f"SOAPACTION: {SOAP_ACTION}\r\n"
            f"Content-Length: {len(envelope)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + envelope
        status, body = await self._raw_http(req)
        if status == 0 or status >= 400:
            raise ConnectionError(f"TaiSEIA SetSaanet HTTP {status}")
        text = body.decode("utf-8", errors="replace")
        m = _RE_RET_SAANET.search(text)
        if not m:
            raise ValueError("missing RetSaanetValue in TaiSEIA SOAP response")
        parsed = parse_pdu_hex(m.group(1))
        if parsed is None:
            raise ValueError(f"TaiSEIA command rejected: {m.group(1)}")
        return parsed

    async def read_all_states(self) -> dict[int, int]:
        pkt = make_pdu(0x00, 0x08, 0xFFFF, write=False)
        resp = await self.send_saanet(pkt.hex().upper())
        regs = parse_all_states(resp)
        if self.type_id is None and len(resp) >= 2 and resp[1] in TYPE_ID_MODELS:
            self.type_id = int(resp[1])
        else:
            self.type_id = infer_type_id_from_registers(regs, hint=self.type_id)
        return regs

    async def get_state(self) -> dict[str, Any]:
        regs = await self.read_all_states()
        return decode_taiseia_state(self.type_id or TYPE_ID_AC, regs)

    async def write_register(self, service_id: int, value: int, *, type_id: int | None = None) -> bytes:
        tid = type_id if type_id is not None else (self.type_id or TYPE_ID_AC)
        pkt = make_pdu(tid, service_id, value, write=True)
        return await self.send_saanet(pkt.hex().upper())

    async def probe(self) -> TaiseiaDiscoveryInfo:
        xml = await self.get_device_xml()
        regs = await self.read_all_states()
        tid = infer_type_id_from_registers(regs, hint=self.type_id)
        self.type_id = tid
        model, default_name = model_for_type_id(tid)
        mac = xml.get("mac") or ""
        return TaiseiaDiscoveryInfo(
            host=self.host,
            port=self.port,
            mac=mac,
            device_id=mac.replace(":", "") or self.host,
            type_id=tid,
            model=model,
            name=xml.get("model_name") or f"{default_name} ({self.host})",
            model_name=xml.get("model_name") or "",
            sw_version=xml.get("model_desc") or "",
        )

    async def close(self) -> None:
        return None


def _is_taiseia_ssdp_text(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in SSDP_MARKERS)


async def async_discover_taiseia(
    *,
    timeout: float = 1.5,
    create_datagram_endpoint: Callable[..., Any] | None = None,
    open_connection: Callable[..., Any] | None = None,
    probe_locations: bool = True,
) -> list[TaiseiaDiscoveryInfo]:
    """Discover Panasonic TaiSEIA 101 adapters via SSDP M-SEARCH."""
    loop = asyncio.get_running_loop()
    factory = create_datagram_endpoint or loop.create_datagram_endpoint
    candidates: dict[tuple[str, int], str] = {}

    class _SsdpProto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            text = data.decode("utf-8", errors="replace")
            if not _is_taiseia_ssdp_text(text):
                return
            loc_m = _RE_LOCATION.search(text)
            if loc_m:
                try:
                    u = urlsplit(loc_m.group(1).strip())
                    host = u.hostname or (str(addr[0]) if addr else "")
                    port = int(u.port or TAISEIA_PORT)
                except ValueError:
                    host = str(addr[0]) if addr else ""
                    port = TAISEIA_PORT
            else:
                host = str(addr[0]) if addr else ""
                port = TAISEIA_PORT
            if host:
                candidates[(host, port)] = text

    transport = None
    try:
        transport, _ = await factory(_SsdpProto, local_addr=("0.0.0.0", 0), allow_broadcast=True)
        targets = [(SSDP_MULTICAST, SSDP_PORT)] + [
            (b, SSDP_PORT) for b in ipv4_broadcast_addrs() if b != SSDP_MULTICAST
        ]
        for st in SSDP_SEARCH_TARGETS:
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                f"HOST: {SSDP_MULTICAST}:{SSDP_PORT}\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 1\r\n"
                f"ST: {st}\r\n\r\n"
            ).encode("ascii")
            for dst in targets:
                with contextlib.suppress(OSError):
                    transport.sendto(msg, dst)
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()

    if not probe_locations:
        return [
            TaiseiaDiscoveryInfo(
                host=h,
                port=p,
                mac="",
                device_id=h,
                type_id=TYPE_ID_AC,
                model="panasonic.ac.lan",
                name=f"Panasonic TaiSEIA ({h})",
            )
            for h, p in sorted(candidates)
        ]

    async def _probe_one(h: str, p: int) -> TaiseiaDiscoveryInfo | None:
        cli = TaiseiaClient(h, p, timeout=min(2.0, max(0.5, float(timeout))), open_connection=open_connection)
        with contextlib.suppress(Exception):
            return await cli.probe()
        return None

    probed = await asyncio.gather(*(_probe_one(h, p) for h, p in sorted(candidates)))
    return [row for row in probed if row is not None]
