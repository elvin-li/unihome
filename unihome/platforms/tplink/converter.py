"""TP-Link Kasa & Tapo <-> UniHome MIoT-shaped properties and SPEC_DOC."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import colorsys
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool, safe_float
from unihome.platforms._lan_common import (
    light_spec_doc,
    norm_mac_colon,
    norm_mac_compact,
    parse_prefixed_did,
    plug_spec_doc,
    props_map_to_values,
)

from . import protocol as P

DID_PREFIX = "tplink:"
VENDOR_TAG = "tplink-lan"

MODEL_PLUG = "tplink.plug.lan"
MODEL_BULB = "tplink.bulb.lan"

URN_PLUG = "urn:miot-spec-v2:device:outlet:0000A002:tplink-lan:1"
URN_BULB = "urn:miot-spec-v2:device:light:0000A001:tplink-lan:1"

# Plug / Outlet (siid, piid)
PLUG_ON = (2, 1)
PLUG_ENERGY_KWH = (3, 1)
PLUG_POWER_W = (3, 2)
PLUG_VOLTAGE_V = (3, 3)
PLUG_CURRENT_A = (3, 4)

# Smart Bulb / Light (siid, piid)
LIGHT_ON = (2, 1)
LIGHT_BRIGHTNESS = (2, 2)
LIGHT_COLOR_TEMP = (2, 3)
LIGHT_COLOR_RGB = (2, 4)

_MODEL_URNS: dict[str, str] = {
    MODEL_PLUG: URN_PLUG,
    MODEL_BULB: URN_BULB,
}


def get_spec_doc_plug() -> dict[str, Any]:
    """Lazily build and cache ``SPEC_DOC_PLUG``."""
    doc = globals().get("SPEC_DOC_PLUG")
    if doc is None:
        doc = plug_spec_doc(
            urn=URN_PLUG,
            vendor_tag=VENDOR_TAG,
            description="TP-Link Smart Plug / Outlet",
            has_power_meter=True,
        )
        globals()["SPEC_DOC_PLUG"] = doc
    return doc


def get_spec_doc_bulb() -> dict[str, Any]:
    """Lazily build and cache ``SPEC_DOC_BULB``."""
    doc = globals().get("SPEC_DOC_BULB")
    if doc is None:
        doc = light_spec_doc(
            urn=URN_BULB,
            vendor_tag=VENDOR_TAG,
            description="TP-Link Smart Bulb",
            has_brightness=True,
            ct_range=(2500, 9000, 1),
            has_rgb=True,
        )
        globals()["SPEC_DOC_BULB"] = doc
    return doc


def normalize_model(model: str | None, *, is_bulb: bool | None = None) -> str:
    """Resolve a TP-Link hardware model string or alias to ``tplink.plug.lan`` or ``tplink.bulb.lan``."""
    if is_bulb is True:
        return MODEL_BULB
    raw = str(model or "").strip().lower()
    if raw in _MODEL_URNS:
        return raw
    if any(tok in raw for tok in ("bulb", "light", "lamp")) or raw.startswith(("kl", "lb", "l5", "l6", "l9")):
        return MODEL_BULB
    if is_bulb is False:
        return MODEL_PLUG
    return MODEL_PLUG


def urn_for_model(model: str | None) -> str:
    """Return the MIoT URN for *model* without materializing ``SPEC_DOC``."""
    return _MODEL_URNS[normalize_model(model)]


def spec_for_model(model: str | None) -> tuple[str, dict[str, Any]]:
    """Return ``(urn, spec_doc)`` for *model*."""
    canon = normalize_model(model)
    if canon == MODEL_BULB:
        return URN_BULB, get_spec_doc_bulb()
    return URN_PLUG, get_spec_doc_plug()


def make_did(identifier: str) -> str:
    """Build a canonical ``tplink:<id>`` device identifier."""
    existing = parse_prefixed_did(DID_PREFIX, str(identifier or ""))
    if existing is not None:
        return f"{DID_PREFIX}{existing}"
    raw = str(identifier or "").strip()
    if "." in raw or (":" in raw and len(norm_mac_compact(raw)) != 12):
        return f"{DID_PREFIX}{raw}"
    compact = norm_mac_compact(raw)
    if len(compact) == 12 and all(c in "0123456789ABCDEF" for c in compact):
        return f"{DID_PREFIX}{compact}"
    return f"{DID_PREFIX}{raw}"


def device_info(
    did: str,
    *,
    model: str = MODEL_PLUG,
    host: str = "",
    mac: str = "",
    device_id: str = "",
    name: str = "",
    protocol: str = "kasa",
) -> DeviceInfo:
    """Construct a UniHome :class:`DeviceInfo` for a TP-Link Kasa or Tapo LAN device."""
    canon_model = normalize_model(model)
    urn = urn_for_model(canon_model)
    mac_colon = norm_mac_colon(mac) if mac else None
    extra: dict[str, Any] = {
        "manufacturer": "TP-Link",
        "protocol": protocol or "kasa",
    }
    if mac:
        extra["mac"] = norm_mac_compact(mac)
    if device_id:
        extra["device_id"] = device_id
    default_label = "TP-Link Bulb" if canon_model == MODEL_BULB else "TP-Link Plug"
    return DeviceInfo(
        did=make_did(did),
        model=canon_model,
        name=name or f"{default_label} ({host or did})",
        urn=urn,
        ip=host or None,
        mac=mac_colon,
        protocol="tplink_lan",
        extra=extra,
    )


def hsv_to_rgb_int(hue: int, saturation: int) -> int:
    """Convert Kasa/Tapo HSV (``hue`` 0..360, ``saturation`` 0..100) to packed 24-bit RGB."""
    h = (float(hue) % 360.0) / 360.0
    s = max(0.0, min(100.0, float(saturation))) / 100.0
    r, g, b = colorsys.hsv_to_rgb(h, s, 1.0)
    return (round(r * 255.0) << 16) | (round(g * 255.0) << 8) | round(b * 255.0)


def rgb_int_to_hsv(value: Any) -> tuple[int, int]:
    """Convert packed 24-bit RGB int, hex string, or ``(r, g, b)`` sequence to ``(hue, saturation)``."""
    if isinstance(value, (tuple, list)) and len(value) == 3:
        r_i, g_i, b_i = (max(0, min(255, int(c))) for c in value)
    elif isinstance(value, str):
        text = value.strip().lstrip("#")
        if text.lower().startswith("0x"):
            text = text[2:]
        rgb = int(text, 16)
        r_i, g_i, b_i = (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    elif isinstance(value, bool):
        raise ValueError(f"invalid RGB color value: {value!r}")
    elif isinstance(value, (int, float)):
        rgb = max(0, min(0xFFFFFF, int(value)))
        r_i, g_i, b_i = (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    else:
        raise ValueError(f"invalid RGB color value: {value!r}")

    h, s, _v = colorsys.rgb_to_hsv(r_i / 255.0, g_i / 255.0, b_i / 255.0)
    return round(h * 360.0) % 360, round(s * 100.0)


def _decode_emeter(emeter: Mapping[str, Any]) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = {}
    if "total" in emeter:
        val = safe_float(emeter["total"])
        if val is not None:
            out[PLUG_ENERGY_KWH] = round(val, 3)
    elif "total_wh" in emeter:
        val = safe_float(emeter["total_wh"])
        if val is not None:
            out[PLUG_ENERGY_KWH] = round(val / 1000.0, 3)
    elif "today_energy" in emeter:
        val = safe_float(emeter["today_energy"])
        if val is not None:
            out[PLUG_ENERGY_KWH] = round(val / 1000.0, 3)

    if "power" in emeter:
        val = safe_float(emeter["power"])
        if val is not None:
            out[PLUG_POWER_W] = round(val, 2)
    elif "power_mw" in emeter:
        val = safe_float(emeter["power_mw"])
        if val is not None:
            out[PLUG_POWER_W] = round(val / 1000.0, 2)
    elif "current_power" in emeter:
        val = safe_float(emeter["current_power"])
        if val is not None:
            out[PLUG_POWER_W] = round(val / 1000.0, 2)

    if "voltage" in emeter:
        val = safe_float(emeter["voltage"])
        if val is not None:
            out[PLUG_VOLTAGE_V] = round(val, 2)
    elif "voltage_mv" in emeter:
        val = safe_float(emeter["voltage_mv"])
        if val is not None:
            out[PLUG_VOLTAGE_V] = round(val / 1000.0, 2)

    if "current" in emeter:
        val = safe_float(emeter["current"])
        if val is not None:
            out[PLUG_CURRENT_A] = round(val, 3)
    elif "current_ma" in emeter:
        val = safe_float(emeter["current_ma"])
        if val is not None:
            out[PLUG_CURRENT_A] = round(val / 1000.0, 3)

    return out


def _decode_light_state(light_state: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    out: dict[tuple[int, int], Any] = {}
    if "on_off" in light_state:
        on_val = safe_bool(light_state["on_off"])
        if on_val is not None:
            out[LIGHT_ON] = on_val
    elif "device_on" in light_state:
        on_val = safe_bool(light_state["device_on"])
        if on_val is not None:
            out[LIGHT_ON] = on_val

    dft = light_state.get("dft_on_state")
    source: Mapping[str, Any] = (
        {**dft, **light_state} if isinstance(dft, Mapping) else light_state
    )

    bright = safe_float(source.get("brightness"))
    if bright is not None:
        out[LIGHT_BRIGHTNESS] = max(1, min(100, round(bright)))

    ct_raw = safe_float(source.get("color_temp"))
    ct = round(ct_raw) if ct_raw is not None else 0
    if ct > 0:
        out[LIGHT_COLOR_TEMP] = ct

    hue_raw = safe_float(source.get("hue"))
    sat_raw = safe_float(source.get("saturation"))
    if hue_raw is not None and sat_raw is not None:
        hue_i = round(hue_raw) % 360
        sat_i = max(0, min(100, round(sat_raw)))
        if ct == 0 or sat_i > 0 or hue_i > 0:
            out[LIGHT_COLOR_RGB] = hsv_to_rgb_int(hue_i, sat_i)

    return out


def decode_payload(
    payload: Mapping[str, Any],
    *,
    is_bulb: bool | None = None,
) -> dict[tuple[int, int], Any]:
    """Decode a TP-Link status mapping into ``{(siid, piid): value}``."""
    sys_raw = payload.get("sysinfo")
    sysinfo: Mapping[str, Any] = sys_raw if isinstance(sys_raw, Mapping) else payload
    emeter_raw = payload.get("emeter")
    emeter: Mapping[str, Any] = emeter_raw if isinstance(emeter_raw, Mapping) else {}
    ls_raw = payload.get("light_state")
    if isinstance(ls_raw, Mapping) and ls_raw:
        light_state: Mapping[str, Any] = ls_raw
    elif isinstance(sysinfo.get("light_state"), Mapping):
        light_state = sysinfo["light_state"]
    else:
        light_state = {}

    bulb = (
        bool(is_bulb)
        if is_bulb is not None
        else bool(payload.get("is_bulb")) or P.is_bulb_sysinfo(sysinfo) or bool(light_state)
    )
    if bulb:
        return _decode_light_state(light_state or sysinfo)

    out: dict[tuple[int, int], Any] = {}
    if "relay_state" in sysinfo:
        on_val = safe_bool(sysinfo["relay_state"])
        if on_val is not None:
            out[PLUG_ON] = on_val
    elif "device_on" in sysinfo:
        on_val = safe_bool(sysinfo["device_on"])
        if on_val is not None:
            out[PLUG_ON] = on_val
    if emeter:
        out.update(_decode_emeter(emeter))
    return out


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    parsed = safe_bool(value)
    if parsed is not None:
        return parsed
    raise ValueError(f"invalid boolean value: {value!r}")


class TpLinkConverter:
    """:class:`unihome.platforms.base.Converter` for TP-Link Smart Plugs and Bulbs."""

    __slots__ = ()

    name = "tplink"

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        if not isinstance(payload, Mapping):
            return {}
        is_bulb: bool | None = None
        if "is_bulb" in payload:
            is_bulb = bool(payload["is_bulb"])
        elif device is not None and device.model:
            is_bulb = normalize_model(device.model) == MODEL_BULB
        return decode_payload(payload, is_bulb=is_bulb)

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        props = self.decode_map(payload, device=device)
        if not props:
            return [], []
        did = device.did if device is not None else make_did(str(payload.get("mac") or "unknown"))
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        items = list(values)
        is_bulb = (
            normalize_model(device.model) == MODEL_BULB
            if device is not None and device.model
            else any((pv.key.siid, pv.key.piid) in (LIGHT_BRIGHTNESS, LIGHT_COLOR_TEMP, LIGHT_COLOR_RGB) for pv in items)
        )
        if not is_bulb:
            cmd: dict[str, Any] = {}
            for pv in items:
                prop = (pv.key.siid, pv.key.piid)
                if prop == PLUG_ON:
                    cmd["relay_state"] = _coerce_bool(pv.value)
                else:
                    raise ValueError(f"unsupported/read-only plug property {prop[0]}.{prop[1]} on {did}")
            if not cmd:
                raise ValueError(f"no writable properties provided for {did}")
            return cmd

        light_cmd: dict[str, Any] = {"_kind": "bulb"}
        for pv in items:
            prop = (pv.key.siid, pv.key.piid)
            if prop == LIGHT_ON:
                light_cmd["on"] = _coerce_bool(pv.value)
            elif prop == LIGHT_BRIGHTNESS:
                num = safe_float(pv.value)
                if num is None:
                    raise ValueError(f"invalid brightness value: {pv.value!r}")
                level = round(num)
                if level <= 0:
                    light_cmd["on"] = False
                else:
                    light_cmd["brightness"] = max(1, min(100, level))
            elif prop == LIGHT_COLOR_TEMP:
                num = safe_float(pv.value)
                if num is None:
                    raise ValueError(f"invalid color_temp value: {pv.value!r}")
                light_cmd["color_temp"] = max(2500, min(9000, round(num)))
            elif prop == LIGHT_COLOR_RGB:
                hue, sat = rgb_int_to_hsv(pv.value)
                light_cmd["hue"] = hue
                light_cmd["saturation"] = sat
            else:
                raise ValueError(f"unsupported/read-only bulb property {prop[0]}.{prop[1]} on {did}")
        if len(light_cmd) <= 1:
            raise ValueError(f"no writable properties provided for {did}")
        return light_cmd

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("TP-Link LAN devices have no actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, bool]:
        key_props = {(k.siid, k.piid) for k in keys}
        is_bulb = device is not None and normalize_model(device.model) == MODEL_BULB
        return {
            "sysinfo": True,
            "emeter": not is_bulb and (not key_props or any(p[0] == 3 for p in key_props)),
        }


CONVERTER = TpLinkConverter()


def __getattr__(name: str) -> Any:
    if name == "SPEC_DOC_PLUG":
        return get_spec_doc_plug()
    if name == "SPEC_DOC_BULB":
        return get_spec_doc_bulb()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SPEC_DOC_PLUG", "SPEC_DOC_BULB"})
