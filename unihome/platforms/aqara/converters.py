"""Aqara converters.

* :class:`LumiZigbeeConverter` - payloads from a rooted hub's internal mosquitto.
  Reuses :mod:`unihome.transports.gateway_root.converters.zigbee` (same lumi JSON).
* :class:`LumiLanConverter`    - messages of the lumi LAN protocol (UDP 9898), both
  the v1 shape (``"data"`` is a JSON string) and v2 (``"params"`` list).

LAN attribute -> MIoT ``(siid, piid)`` positions below follow the MIoT spec layout
of the matching lumi models as far as known, but are **unverified** until checked
against spec fixtures. Unknown attributes are skipped, never guessed; the raw value
is kept in ``DeviceInfo.extra["lan_attrs"]`` by the LAN transport.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.jsonwire import loads_object
from unihome.transports.base import NotSupported

_ZIGBEE_CONV: Any = None


def _zigbee_conv() -> Any:
    global _ZIGBEE_CONV
    if _ZIGBEE_CONV is None:
        from unihome.transports.gateway_root.converters import zigbee as zigbee_conv

        _ZIGBEE_CONV = zigbee_conv
    return _ZIGBEE_CONV


# --------------------------------------------------------------------------- rooted

class LumiZigbeeConverter:
    """Rooted-hub MQTT payloads (``zigbee/recv`` JSON). Optional per-model res maps."""

    __slots__ = ("res_maps", "source")

    name = "lumi_zigbee"

    def __init__(self, res_maps: Mapping[str, Mapping[str, tuple[int, int]]] | None = None,
                 source: TransportKind = TransportKind.GATEWAY_ROOT) -> None:
        self.res_maps = dict(res_maps or {})
        self.source = source

    def _res_map(self, device: DeviceInfo | None) -> Mapping[str, tuple[int, int]] | None:
        return self.res_maps.get(device.model) if device is not None else None

    def decode(self, payload: Any, *, device: DeviceInfo | None = None
               ) -> tuple[list[PropValue], list[Event]]:
        rm = self._res_map(device)
        zconv = _zigbee_conv()
        props = zconv.decode_report(payload, res_map=rm)
        events = zconv.decode_event(payload, res_map=rm)
        for p in props:
            p.source = self.source
        for e in events:
            e.source = self.source
        return props, events

    def encode_set(self, did: str, values: Iterable[PropValue], *, device: DeviceInfo | None = None) -> bytes:
        return _zigbee_conv().encode_set(did, values)

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> bytes:
        return _zigbee_conv().encode_action(call)

    def encode_get(self, did: str, keys: Iterable[PropKey], *, device: DeviceInfo | None = None) -> bytes:
        return _zigbee_conv().encode_get(did, keys)


# --------------------------------------------------------------------------- LAN

def _num(scale: float) -> Callable[[Any], Any]:
    def f(v: Any) -> Any:
        if isinstance(v, bool):
            return None
        try:
            x = float(v) / scale
            return round(x, 2) if math.isfinite(x) else None
        except (TypeError, ValueError, OverflowError, ZeroDivisionError):
            return None
    return f


def _int(v: Any) -> Any:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
        return int(x) if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _onoff_in(v: Any) -> Any:
    return {"on": True, "off": False}.get(str(v).lower())


def _onoff_out(v: Any) -> str:
    return "on" if bool(v) else "off"


def _contact_in(v: Any) -> Any:
    return {"close": True, "open": False}.get(str(v).lower())


@dataclass(frozen=True, slots=True)
class AttrMap:
    siid: int
    piid: int
    decode: Callable[[Any], Any] = lambda v: v
    encode: Callable[[Any], Any] | None = None   # set -> writable
    wire: str | None = None                      # v2 attribute name when it differs


@dataclass(frozen=True, slots=True)
class EventMap:
    siid: int
    eiid: int


_VOLT = AttrMap(3, 1, _int)  # battery voltage, mV

_MAGNET = {"status": AttrMap(2, 1, _contact_in), "voltage": _VOLT}
_MOTION_PROPS = {"no_motion": AttrMap(2, 2, _int), "lux": AttrMap(2, 3, _int), "voltage": _VOLT}
_MOTION_EVENTS = {("status", "motion"): EventMap(2, 1)}
_HT = {"temperature": AttrMap(2, 1, _num(100)), "humidity": AttrMap(2, 2, _num(100)),
       "voltage": _VOLT}
_WEATHER = {**_HT, "pressure": AttrMap(2, 3, _int)}
_PLUG = {"status": AttrMap(2, 1, _onoff_in, _onoff_out, wire="channel_0"),
         "load_power": AttrMap(3, 1, _num(1)), "power_consumed": AttrMap(3, 2, _int)}
_SWITCH_EVENTS = {("status", "click"): EventMap(2, 1),
                  ("status", "double_click"): EventMap(2, 2),
                  ("status", "long_click_press"): EventMap(2, 3),
                  ("status", "long_click_release"): EventMap(2, 4)}

#: full model -> (props, events)
LAN_MAPS: dict[str, tuple[Mapping[str, AttrMap], Mapping[tuple[str, str], EventMap]]] = {
    "lumi.sensor_magnet": (_MAGNET, {}),
    "lumi.sensor_magnet.aq2": (_MAGNET, {}),
    "lumi.sensor_motion": (_MOTION_PROPS, _MOTION_EVENTS),
    "lumi.sensor_motion.aq2": (_MOTION_PROPS, _MOTION_EVENTS),
    "lumi.sensor_ht": (_HT, {}),
    "lumi.weather": (_WEATHER, {}),
    "lumi.plug": (_PLUG, {}),
    "lumi.sensor_switch": ({"voltage": _VOLT}, _SWITCH_EVENTS),
}


def lan_did(sid: str) -> str:
    return sid if sid.startswith("lumi.") else f"lumi.{sid}"


def lan_sid(did: str) -> str:
    return did.removeprefix("lumi.")


def lan_attrs(msg: Mapping[str, Any]) -> dict[str, Any]:
    """Attributes of a LAN message, v1 (``data`` JSON string or dict) or v2 (``params``)."""
    out: dict[str, Any] = {}
    data = msg.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (ValueError, RecursionError):
            data = None
    if isinstance(data, Mapping):
        out.update(data)
    params = msg.get("params")
    if isinstance(params, list):
        for item in params:
            if isinstance(item, Mapping):
                out.update(item)
    return out


class LumiLanConverter:
    __slots__ = ("_prop_maps", "_rev_models", "_wire_maps", "lan_models", "maps", "source")

    name = "lumi_lan"

    def __init__(self, lan_models: Mapping[str, str] | None = None,
                 maps: Mapping[str, Any] | None = None,
                 source: TransportKind = TransportKind.MIIO_LAN) -> None:
        self.lan_models = dict(lan_models or {})   # short -> full model
        self.maps = dict(maps or LAN_MAPS)
        self.source = source
        self._rev_models: dict[str, str] = {}
        for short, full in self.lan_models.items():
            self._rev_models.setdefault(full, short)
        self._wire_maps: dict[str, dict[str, AttrMap]] = {}
        self._prop_maps: dict[str, dict[tuple[int, int], tuple[str, AttrMap]]] = {}
        for model, (pmap, _emap) in self.maps.items():
            wmap: dict[str, AttrMap] = {}
            kmap: dict[tuple[int, int], tuple[str, AttrMap]] = {}
            for attr, am in pmap.items():
                if am.wire:
                    wmap.setdefault(am.wire, am)
                wmap[attr] = am
                kmap.setdefault((am.siid, am.piid), (attr, am))
            self._wire_maps[model] = wmap
            self._prop_maps[model] = kmap

    def model_of(self, msg: Mapping[str, Any], device: DeviceInfo | None) -> str:
        short = msg.get("model")
        if isinstance(short, str) and short:
            full = self.lan_models.get(short)
            if full:
                return full
            if short.startswith("lumi."):
                return short
        return device.model if device is not None else ""

    def decode(self, payload: Any, *, device: DeviceInfo | None = None,
               attrs: Mapping[str, Any] | None = None
               ) -> tuple[list[PropValue], list[Event]]:
        msg = payload if isinstance(payload, Mapping) else _loads(payload)
        if not msg or msg.get("cmd") not in ("report", "read_ack", "read_rsp", "heartbeat",
                                             "write_ack", "write_rsp"):
            return [], []
        sid = msg.get("sid")
        if not isinstance(sid, str) or not sid:
            return [], []
        model = self.model_of(msg, device)
        wmap = self._wire_maps.get(model)
        emap = self.maps[model][1] if model in self.maps else {}
        if wmap is None:
            wmap = {}
        did = lan_did(sid)
        props: list[PropValue] = []
        events: list[Event] = []
        resolved_attrs = attrs if attrs is not None else lan_attrs(msg)
        for attr, raw in resolved_attrs.items():
            ev = emap.get((attr, str(raw)))
            if ev is not None:
                events.append(Event(did=did, siid=ev.siid, eiid=ev.eiid, source=self.source))
                continue
            am = wmap.get(attr)
            if am is None:
                continue
            val = am.decode(raw)
            if val is None:
                continue
            props.append(PropValue(key=PropKey(did, am.siid, am.piid), value=val, source=self.source))
        return props, events

    def encode_set(self, did: str, values: Iterable[PropValue], *, device: DeviceInfo | None = None
                   ) -> dict[str, Any]:
        """Return ``{"cmd": "write", "sid", "model"?, "data": {attr: value}, "params": [...]}``.

        The transport adds the ``key`` and keeps the shape its hub speaks.
        """
        model = device.model if device is not None else ""
        kmap = self._prop_maps.get(model, {})
        data: dict[str, Any] = {}
        params: list[dict[str, Any]] = []
        for v in values:
            hit = kmap.get((v.key.siid, v.key.piid))
            if hit is None or hit[1].encode is None:
                raise NotSupported(f"{model or did}: ({v.key.siid},{v.key.piid}) not writable over LAN")
            attr, am = hit
            wire = am.encode(v.value)
            data[attr] = wire
            params.append({am.wire or attr: wire})
        msg: dict[str, Any] = {"cmd": "write", "sid": lan_sid(did), "data": data, "params": params}
        short = self._rev_models.get(model)
        if short:
            msg["model"] = short
        return msg

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise NotSupported("lumi LAN protocol has no actions")

    def encode_get(self, did: str, keys: Iterable[PropKey], *, device: DeviceInfo | None = None
                   ) -> dict[str, Any]:
        return {"cmd": "read", "sid": lan_sid(did)}


def _loads(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):   # callers pass mappings around this; a raw dict is not JSON
        return {}
    return loads_object(payload, {})


ZIGBEE_CONVERTER = LumiZigbeeConverter()
LAN_CONVERTER = LumiLanConverter()
