"""Pure-async ECHONET Lite (UDP 3610) client and discovery for overseas Panasonic appliances.

Supports ISO/IEC 14543-4-3 ECHONET Lite frames over IPv4 UDP port 3610 and multicast
``224.0.23.0``, filtering Panasonic manufacturer code ``0x00000B`` and decoding/encoding
standard EPC properties for AC (0x0130), Air Purifier (0x0135), Ventilation/ERV
(0x0133/0x0134), Humidifier (0x0139), EcoCute Heat Pump Water Heater (0x0272),
Refrigerator (0x03B7), and Washer/Dryer (0x03D3).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
import contextlib
from dataclasses import dataclass
from typing import Any

from unihome.platforms._lan_common import clamp_finite_int, ipv4_broadcast_addrs

ECHONET_PORT = 3610
ECHONET_MULTICAST = "224.0.23.0"

EHD1 = 0x10
EHD2_FORMAT1 = 0x81

SEOJ_CONTROLLER: tuple[int, int, int] = (0x05, 0xFF, 0x01)
DEOJ_NODE_PROFILE: tuple[int, int, int] = (0x0E, 0xF0, 0x01)

PANASONIC_MANUFACTURER_CODE = b"\x00\x00\x0B"
PANASONIC_MANUFACTURER_CODE_INT = 0x00000B

ESV_SETI = 0x60
ESV_SETC = 0x61
ESV_GET = 0x62
ESV_INF_REQ = 0x63
ESV_SET_RES = 0x71
ESV_GET_RES = 0x72
ESV_INF = 0x73
ESV_SETI_SNA = 0x50
ESV_SETC_SNA = 0x51
ESV_GET_SNA = 0x52

EOJ_CLASS_MODELS: dict[tuple[int, int], tuple[str, str]] = {
    (0x01, 0x30): ("panasonic.ac.lan", "Panasonic ECHONET Air Conditioner"),
    (0x01, 0x33): ("panasonic.erv.lan", "Panasonic ECHONET Ventilation"),
    (0x01, 0x34): ("panasonic.erv.lan", "Panasonic ECHONET ERV"),
    (0x01, 0x35): ("panasonic.purifier.lan", "Panasonic ECHONET Air Purifier"),
    (0x01, 0x39): ("panasonic.humidifier.lan", "Panasonic ECHONET Humidifier"),
    (0x02, 0x72): ("panasonic.water_heater.lan", "Panasonic ECHONET EcoCute"),
    (0x03, 0xB7): ("panasonic.fridge.lan", "Panasonic ECHONET Refrigerator"),
    (0x03, 0xD3): ("panasonic.washer.lan", "Panasonic ECHONET Washer/Dryer"),
}

_AC_MODE_FROM_WIRE: dict[int, str] = {
    0x41: "auto",
    0x42: "cool",
    0x43: "heat",
    0x44: "dry",
    0x45: "fan",
}
_AC_MODE_TO_WIRE: dict[str, int] = {v: k for k, v in _AC_MODE_FROM_WIRE.items()}

_FAN_FROM_WIRE: dict[int, str] = {
    0x41: "auto",
    **{0x30 + i: f"level_{i}" for i in range(1, 9)},
}
_FAN_TO_WIRE: dict[str, int] = {
    "auto": 0x41,
    "quiet": 0x31,
    "low": 0x32,
    "medium_low": 0x33,
    "medium": 0x34,
    "medium_high": 0x35,
    "high": 0x36,
    **{f"level_{i}": 0x30 + i for i in range(1, 9)},
}

_ECO_MODE_FROM_WIRE: dict[int, str] = {
    0x41: "auto",
    0x42: "manual",
    0x43: "stop",
}
_ECO_MODE_TO_WIRE: dict[str, int] = {v: k for k, v in _ECO_MODE_FROM_WIRE.items()}


@dataclass(frozen=True, slots=True)
class EchonetFrame:
    """Decoded ECHONET Lite Format-1 UDP frame."""

    tid: int
    seoj: tuple[int, int, int]
    deoj: tuple[int, int, int]
    esv: int
    props: tuple[tuple[int, bytes], ...]

    def props_map(self) -> dict[int, bytes]:
        return {epc: edt for epc, edt in self.props}


@dataclass(frozen=True, slots=True)
class EchonetDiscoveryInfo:
    """Discovered ECHONET Lite node."""

    host: str
    port: int
    manufacturer_code: str
    uid: str
    eojs: tuple[tuple[int, int, int], ...]
    primary_eoj: tuple[int, int, int]
    model: str
    name: str
    protocol: str = "echonet"


_NATIVE_CORE = __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core()
_NATIVE_ECHONET_ENC = getattr(_NATIVE_CORE, "echonet_encode_frame", None)
_NATIVE_ECHONET_DEC = getattr(_NATIVE_CORE, "echonet_decode_frame", None)
_NATIVE_ECHONET_INST = getattr(_NATIVE_CORE, "echonet_parse_instance_list", None)


def encode_frame(
    tid: int,
    deoj: tuple[int, int, int],
    esv: int,
    props: Sequence[tuple[int, bytes]],
    *,
    seoj: tuple[int, int, int] = SEOJ_CONTROLLER,
) -> bytes:
    """Encode an ECHONET Lite Format-1 packet."""
    if _NATIVE_ECHONET_ENC is not None:
        return _NATIVE_ECHONET_ENC(int(tid), seoj, deoj, int(esv), props)
    out = bytearray(
        (
            EHD1,
            EHD2_FORMAT1,
            (tid >> 8) & 0xFF,
            tid & 0xFF,
            seoj[0] & 0xFF,
            seoj[1] & 0xFF,
            seoj[2] & 0xFF,
            deoj[0] & 0xFF,
            deoj[1] & 0xFF,
            deoj[2] & 0xFF,
            esv & 0xFF,
            len(props) & 0xFF,
        )
    )
    for epc, edt in props:
        raw = bytes(edt)
        out.append(epc & 0xFF)
        out.append(len(raw) & 0xFF)
        out.extend(raw)
    return bytes(out)


def decode_frame(data: bytes) -> EchonetFrame | None:
    """Decode an ECHONET Lite Format-1 packet, returning ``None`` on malformed frames."""
    if _NATIVE_ECHONET_DEC is not None:
        parsed = _NATIVE_ECHONET_DEC(data)
        if parsed is None:
            return None
        tid, seoj, deoj, esv, props = parsed
        return EchonetFrame(tid=tid, seoj=seoj, deoj=deoj, esv=esv, props=props)
    if len(data) < 12 or data[0] != EHD1 or data[1] != EHD2_FORMAT1:
        return None
    tid = (data[2] << 8) | data[3]
    seoj = (data[4], data[5], data[6])
    deoj = (data[7], data[8], data[9])
    esv = data[10]
    opc = data[11]
    pos = 12
    props: list[tuple[int, bytes]] = []
    for _ in range(opc):
        if pos + 2 > len(data):
            return None
        epc = data[pos]
        pdc = data[pos + 1]
        pos += 2
        if pos + pdc > len(data):
            return None
        props.append((epc, bytes(data[pos : pos + pdc])))
        pos += pdc
    return EchonetFrame(tid=tid, seoj=seoj, deoj=deoj, esv=esv, props=tuple(props))


def parse_instance_list(edt: bytes) -> list[tuple[int, int, int]]:
    """Decode Node Profile EPC ``0xD6`` (Self-node instance list S)."""
    if _NATIVE_ECHONET_INST is not None:
        return _NATIVE_ECHONET_INST(edt)
    if len(edt) < 4:
        return []
    count = edt[0]
    eojs: list[tuple[int, int, int]] = []
    pos = 1
    for _ in range(count):
        if pos + 3 > len(edt):
            break
        eojs.append((edt[pos], edt[pos + 1], edt[pos + 2]))
        pos += 3
    return eojs


def _signed_i8(raw: bytes) -> int | None:
    if not raw:
        return None
    val = int.from_bytes(raw[:1], "big", signed=True)
    if raw[0] in (0x7E, 0x7F, 0x80) or val < -60 or val > 100:
        return None
    return val


def _uint8_valid(raw: bytes, invalid: tuple[int, ...] = (0xFD, 0xFE, 0xFF)) -> int | None:
    if not raw or raw[0] in invalid:
        return None
    return raw[0]


def model_for_eoj(eoj: tuple[int, int, int] | None) -> tuple[str, str]:
    """Return ``(model, description)`` for an ECHONET EOJ tuple."""
    if eoj is None:
        return ("panasonic.ac.lan", "Panasonic ECHONET Device")
    return EOJ_CLASS_MODELS.get((eoj[0], eoj[1]), ("panasonic.ac.lan", "Panasonic ECHONET Device"))


def default_epcs_for_eoj(eoj: tuple[int, int, int]) -> tuple[int, ...]:
    """Return standard polling EPCs for an ECHONET device class."""
    cls_key = (eoj[0], eoj[1])
    if cls_key == (0x01, 0x30):  # Home AC
        return (0x80, 0xB0, 0xB3, 0xBB, 0xBE, 0xBA, 0xA0)
    if cls_key == (0x01, 0x35):  # Air Purifier
        return (0x80, 0xA0, 0xC0)
    if cls_key in ((0x01, 0x33), (0x01, 0x34)):  # Ventilation / ERV
        return (0x80, 0xA0)
    if cls_key == (0x01, 0x39):  # Humidifier
        return (0x80, 0xB4, 0xBA)
    if cls_key == (0x02, 0x72):  # EcoCute Water Heater
        return (0x80, 0xB0, 0xC2, 0xE1)
    if cls_key == (0x03, 0xB7):  # Refrigerator
        return (0x80, 0xE2, 0xE3)
    if cls_key == (0x03, 0xD3):  # Washer/Dryer
        return (0x80,)
    return (0x80,)


def decode_eoj_state(eoj: tuple[int, int, int], props: Mapping[int, bytes]) -> dict[str, Any]:
    """Decode raw EPC map into normalized Panasonic local state dictionary."""
    cls_key = (eoj[0], eoj[1])
    state: dict[str, Any] = {}
    if 0x80 in props and props[0x80]:
        if props[0x80][0] in (0x30, 0x31):
            state["power"] = props[0x80][0] == 0x30

    if cls_key == (0x01, 0x30):  # Home AC
        if 0xB0 in props and props[0xB0]:
            mode = _AC_MODE_FROM_WIRE.get(props[0xB0][0])
            if mode is not None:
                state["mode"] = mode
        if 0xB3 in props:
            tgt = _uint8_valid(props[0xB3], (0xFD, 0xFE, 0xFF))
            if tgt is not None and 10 <= tgt <= 40:
                state["target_temp"] = float(tgt)
        if 0xBB in props:
            indoor = _signed_i8(props[0xBB])
            if indoor is not None:
                state["indoor_temp"] = float(indoor)
        if 0xBE in props:
            outdoor = _signed_i8(props[0xBE])
            if outdoor is not None:
                state["outdoor_temp"] = float(outdoor)
        if 0xBA in props:
            hum = _uint8_valid(props[0xBA], (0xFD, 0xFE, 0xFF))
            if hum is not None and 0 <= hum <= 100:
                state["humidity"] = float(hum)
        if 0xA0 in props and props[0xA0]:
            fan = _FAN_FROM_WIRE.get(props[0xA0][0])
            if fan is not None:
                state["fan_level"] = fan
    elif cls_key == (0x01, 0x35):  # Air Purifier
        if 0xA0 in props and props[0xA0]:
            fan = _FAN_FROM_WIRE.get(props[0xA0][0])
            if fan is not None:
                state["fan_level"] = fan
        if 0xC0 in props and props[0xC0]:
            state["air_quality"] = int(props[0xC0][0])
    elif cls_key in ((0x01, 0x33), (0x01, 0x34)):  # ERV / Ventilation
        if 0xA0 in props and props[0xA0]:
            fan = _FAN_FROM_WIRE.get(props[0xA0][0])
            if fan is not None:
                state["fan_level"] = fan
    elif cls_key == (0x01, 0x39):  # Humidifier
        if 0xB4 in props:
            thum = _uint8_valid(props[0xB4], (0xFD, 0xFE, 0xFF))
            if thum is not None and 0 <= thum <= 100:
                state["target_humidity"] = thum
        if 0xBA in props:
            hum = _uint8_valid(props[0xBA], (0xFD, 0xFE, 0xFF))
            if hum is not None and 0 <= hum <= 100:
                state["humidity"] = float(hum)
    elif cls_key == (0x02, 0x72):  # EcoCute Water Heater
        if 0xB0 in props and props[0xB0]:
            mode = _ECO_MODE_FROM_WIRE.get(props[0xB0][0])
            if mode is not None:
                state["mode"] = mode
        if 0xC2 in props and props[0xC2]:
            # Boiling status 0x41=boil/heating, 0x42=not heating
            state["heating"] = props[0xC2][0] == 0x41
        if 0xE1 in props:
            wt = _signed_i8(props[0xE1])
            if wt is not None:
                state["water_temp"] = float(wt)
    elif cls_key == (0x03, 0xB7):  # Refrigerator
        if 0xE2 in props:
            rt = _signed_i8(props[0xE2])
            if rt is not None:
                state["fridge_temp"] = float(rt)
        if 0xE3 in props:
            ft = _signed_i8(props[0xE3])
            if ft is not None:
                state["freezer_temp"] = float(ft)
    return state


def encode_eoj_command(eoj: tuple[int, int, int], changes: Mapping[str, Any]) -> list[tuple[int, bytes]]:
    """Encode normalized property changes into ``(epc, edt)`` write pairs."""
    cls_key = (eoj[0], eoj[1])
    pairs: list[tuple[int, bytes]] = []
    if "power" in changes:
        pairs.append((0x80, bytes((0x30 if bool(changes["power"]) else 0x31,))))

    if cls_key == (0x01, 0x30):
        if "mode" in changes:
            m = _AC_MODE_TO_WIRE.get(str(changes["mode"]).strip().lower())
            if m is None:
                raise ValueError(f"unsupported ECHONET AC mode: {changes['mode']!r}")
            pairs.append((0xB0, bytes((m,))))
        if "target_temp" in changes:
            temp = clamp_finite_int(changes["target_temp"], 16, 30, "target_temp")
            pairs.append((0xB3, bytes((temp,))))
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            fw = _FAN_TO_WIRE.get(raw_fan)
            if fw is None and raw_fan.isascii() and raw_fan.isdigit():
                lv = max(1, min(8, int(raw_fan)))
                fw = 0x41 if int(raw_fan) == 0 else (0x30 + lv)
            if fw is None:
                raise ValueError(f"unsupported ECHONET fan_level: {changes['fan_level']!r}")
            pairs.append((0xA0, bytes((fw,))))
    elif cls_key in ((0x01, 0x35), (0x01, 0x33), (0x01, 0x34)):
        if "fan_level" in changes:
            raw_fan = str(changes["fan_level"]).strip().lower()
            fw = _FAN_TO_WIRE.get(raw_fan)
            if fw is None and raw_fan.isascii() and raw_fan.isdigit():
                fw = 0x41 if int(raw_fan) == 0 else (0x30 + max(1, min(8, int(raw_fan))))
            if fw is not None:
                pairs.append((0xA0, bytes((fw,))))
    elif cls_key == (0x01, 0x39):
        if "target_humidity" in changes:
            hum = clamp_finite_int(changes["target_humidity"], 30, 80, "target_humidity")
            pairs.append((0xB4, bytes((hum,))))
    elif cls_key == (0x02, 0x72):
        if "mode" in changes:
            em = _ECO_MODE_TO_WIRE.get(str(changes["mode"]).strip().lower())
            if em is not None:
                pairs.append((0xB0, bytes((em,))))
        if "target_temp" in changes:
            wt = clamp_finite_int(changes["target_temp"], 40, 90, "target_temp")
            pairs.append((0xD1, bytes((wt,))))
    elif cls_key == (0x03, 0xB7):
        if "fridge_temp" in changes:
            ft = clamp_finite_int(changes["fridge_temp"], 0, 10, "fridge_temp")
            pairs.append((0xE2, int(ft).to_bytes(1, "big", signed=True)))
        if "freezer_temp" in changes:
            zt = clamp_finite_int(changes["freezer_temp"], -25, -12, "freezer_temp")
            pairs.append((0xE3, int(zt).to_bytes(1, "big", signed=True)))
    return pairs


async def async_discover_echonet(
    *,
    timeout: float = 1.5,
    hosts: Iterable[str] = (),
    panasonic_only: bool = True,
    create_datagram_endpoint: Callable[..., Any] | None = None,
) -> list[EchonetDiscoveryInfo]:
    """Discover Panasonic ECHONET Lite appliances on UDP 3610."""
    loop = asyncio.get_running_loop()
    endpoint_factory = create_datagram_endpoint or loop.create_datagram_endpoint
    found: dict[tuple[str, str], EchonetDiscoveryInfo] = {}
    tid = 0x10A0
    probe_pkt = encode_frame(
        tid,
        DEOJ_NODE_PROFILE,
        ESV_GET,
        ((0x8A, b""), (0xD6, b""), (0x83, b"")),
    )

    class _Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
            frame = decode_frame(data)
            if frame is None or frame.esv not in (ESV_GET_RES, ESV_INF, ESV_GET_SNA):
                return
            pmap = frame.props_map()
            mfr_bytes = pmap.get(0x8A, b"")
            if panasonic_only and mfr_bytes and mfr_bytes != PANASONIC_MANUFACTURER_CODE:
                return
            if not mfr_bytes and 0xD6 not in pmap:
                return
            eojs = tuple(parse_instance_list(pmap.get(0xD6, b"")))
            if not eojs and frame.seoj != DEOJ_NODE_PROFILE:
                eojs = (frame.seoj,)
            primary = next((e for e in eojs if (e[0], e[1]) in EOJ_CLASS_MODELS), None)
            if primary is None:
                primary = eojs[0] if eojs else (0x01, 0x30, 0x01)
            model, name = model_for_eoj(primary)
            host = str(addr[0]) if addr else ""
            port = int(addr[1]) if len(addr) > 1 and addr[1] else ECHONET_PORT
            uid = pmap.get(0x83, b"").hex().upper() or host
            mfr_hex = mfr_bytes.hex().upper()
            found[(host, uid)] = EchonetDiscoveryInfo(
                host=host,
                port=port,
                manufacturer_code=mfr_hex,
                uid=uid,
                eojs=eojs,
                primary_eoj=primary,
                model=model,
                name=f"{name} ({host})",
            )

    transport = None
    try:
        transport, _ = await endpoint_factory(_Proto, local_addr=("0.0.0.0", 0), allow_broadcast=True)
        targets: list[tuple[str, int]] = [(ECHONET_MULTICAST, ECHONET_PORT)]
        for h in hosts:
            hs = str(h or "").strip()
            if hs and (hs, ECHONET_PORT) not in targets:
                targets.append((hs, ECHONET_PORT))
        for bcast in ipv4_broadcast_addrs():
            if (bcast, ECHONET_PORT) not in targets:
                targets.append((bcast, ECHONET_PORT))
        for dst in targets:
            with contextlib.suppress(OSError):
                transport.sendto(probe_pkt, dst)
        await asyncio.sleep(max(0.05, float(timeout)))
    except OSError:
        return []
    finally:
        if transport is not None:
            transport.close()
    return sorted(found.values(), key=lambda d: (d.host, d.uid))


class EchonetClient:
    """Stateless UDP request-response client for one ECHONET Lite host."""

    def __init__(
        self,
        host: str,
        port: int = ECHONET_PORT,
        *,
        timeout: float = 2.5,
        eoj: tuple[int, int, int] = (0x01, 0x30, 0x01),
        create_datagram_endpoint: Callable[..., Any] | None = None,
    ) -> None:
        self.host = host
        self.port = int(port or ECHONET_PORT)
        self.timeout = max(0.3, float(timeout))
        self.eoj = eoj
        self._endpoint_factory = create_datagram_endpoint
        self._tid = 1

    def _next_tid(self) -> int:
        self._tid = (self._tid % 0xFFFE) + 1
        return self._tid

    async def _exchange(
        self,
        deoj: tuple[int, int, int],
        esv: int,
        props: Sequence[tuple[int, bytes]],
    ) -> EchonetFrame:
        loop = asyncio.get_running_loop()
        factory = self._endpoint_factory or loop.create_datagram_endpoint
        tid = self._next_tid()
        pkt = encode_frame(tid, deoj, esv, props)
        fut: asyncio.Future[EchonetFrame] = loop.create_future()

        class _ReqProto(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, _addr: tuple[Any, ...]) -> None:
                if fut.done():
                    return
                frame = decode_frame(data)
                if frame is not None and frame.tid == tid:
                    fut.set_result(frame)

        transport = None
        try:
            transport, _ = await factory(_ReqProto, remote_addr=(self.host, self.port))
            transport.sendto(pkt)
            return await asyncio.wait_for(fut, timeout=self.timeout)
        finally:
            if transport is not None:
                transport.close()

    async def probe(self) -> EchonetDiscoveryInfo:
        """Query Node Profile for Panasonic manufacturer code, EOJs, and UID."""
        frame = await self._exchange(
            DEOJ_NODE_PROFILE,
            ESV_GET,
            ((0x8A, b""), (0xD6, b""), (0x83, b"")),
        )
        pmap = frame.props_map()
        eojs = tuple(parse_instance_list(pmap.get(0xD6, b"")))
        primary = next((e for e in eojs if (e[0], e[1]) in EOJ_CLASS_MODELS), None)
        if primary is None:
            primary = eojs[0] if eojs else self.eoj
        self.eoj = primary
        model, name = model_for_eoj(primary)
        uid = pmap.get(0x83, b"").hex().upper() or self.host
        return EchonetDiscoveryInfo(
            host=self.host,
            port=self.port,
            manufacturer_code=pmap.get(0x8A, b"").hex().upper(),
            uid=uid,
            eojs=eojs,
            primary_eoj=primary,
            model=model,
            name=name,
        )

    async def get_properties(
        self,
        epcs: Sequence[int] | None = None,
        *,
        eoj: tuple[int, int, int] | None = None,
    ) -> dict[int, bytes]:
        target_eoj = eoj or self.eoj
        want = tuple((int(c), b"") for c in (epcs or default_epcs_for_eoj(target_eoj)))
        frame = await self._exchange(target_eoj, ESV_GET, want)
        if frame.esv == ESV_GET_SNA:
            # Partial responses still return readable EPCs with non-empty EDT.
            return {epc: edt for epc, edt in frame.props if edt}
        return {epc: edt for epc, edt in frame.props if edt}

    async def get_state(self, *, eoj: tuple[int, int, int] | None = None) -> dict[str, Any]:
        target_eoj = eoj or self.eoj
        props = await self.get_properties(eoj=target_eoj)
        return decode_eoj_state(target_eoj, props)

    async def set_properties(
        self,
        pairs: Sequence[tuple[int, bytes]],
        *,
        eoj: tuple[int, int, int] | None = None,
    ) -> bool:
        target_eoj = eoj or self.eoj
        frame = await self._exchange(target_eoj, ESV_SETC, pairs)
        return frame.esv == ESV_SET_RES

    async def close(self) -> None:
        return None
