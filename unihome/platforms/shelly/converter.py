"""Shelly Gen1/Gen2/Gen3 LAN <-> MIoT-shaped properties and SPEC_DOC."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue
from unihome.core.values import safe_float as _float_if_present
from unihome.platforms._lan_common import (
    BaseLanConverter,
    cached_spec_doc,
    make_cached_light_spec_doc_getter,
    coerce_bool,
    make_lazy_spec_getattr,
    make_prefixed_did,
    norm_mac_colon,
    norm_mac_compact,
    opt_int,
    plug_spec_doc,
)

from . import protocol as P

DID_PREFIX = "shelly:"
VENDOR_TAG = "shelly-lan"

MODEL_PLUG = "shelly.plug.lan"
MODEL_LIGHT = "shelly.light.lan"
MODEL = MODEL_PLUG

URN_PLUG = "urn:miot-spec-v2:device:outlet:0000A002:shelly-lan:1"
URN_LIGHT = "urn:miot-spec-v2:device:light:0000A001:shelly-lan:1"
URN = URN_PLUG

# Plug / switch property coordinates (matches _lan_common.plug_spec_doc)
PLUG_ON = (2, 1)
PLUG_ENERGY = (3, 1)
PLUG_POWER = (3, 2)
PLUG_VOLTAGE = (3, 3)
PLUG_CURRENT = (3, 4)

# Light / dimmer property coordinates (matches _lan_common.light_spec_doc)
LIGHT_ON = (2, 1)
LIGHT_BRIGHTNESS = (2, 2)
LIGHT_CT = (2, 3)
LIGHT_COLOR = (2, 4)

def get_plug_spec_doc() -> dict[str, Any]:
    """Lazily build and cache ``PLUG_SPEC_DOC``."""
    return cached_spec_doc(
        globals(),
        "PLUG_SPEC_DOC",
        lambda: plug_spec_doc(
            urn=URN_PLUG,
            vendor_tag=VENDOR_TAG,
            description="Shelly LAN Smart Plug / Switch",
            has_power_meter=True,
        ),
        alias="SPEC_DOC",
    )


get_light_spec_doc = make_cached_light_spec_doc_getter(
    globals(),
    "LIGHT_SPEC_DOC",
    urn=URN_LIGHT,
    vendor_tag=VENDOR_TAG,
    description="Shelly LAN Light / Dimmer",
    ct_range=(2700, 6500, 1),
)


def make_did(ident: str) -> str:
    """Return a ``shelly:<id>`` device identifier."""
    return make_prefixed_did(DID_PREFIX, ident)


def model_for_kind(kind: str) -> tuple[str, str]:
    """Return ``(model, urn)`` for ``'light'`` or ``'plug'``."""
    if kind == "light":
        return MODEL_LIGHT, URN_LIGHT
    return MODEL_PLUG, URN_PLUG


def device_info(
    did: str,
    *,
    host: str,
    device_id: str = "",
    mac: str = "",
    name: str = "",
    hw_model: str = "",
    gen: int = 0,
    kind: str = "plug",
) -> DeviceInfo:
    """Construct a :class:`DeviceInfo` for a Shelly LAN device."""
    model, urn = model_for_kind(kind)
    clean_mac = norm_mac_colon(mac)
    compact_mac = norm_mac_compact(mac)
    display_name = str(name or "").strip() or device_id or hw_model or did
    return DeviceInfo(
        did=did,
        model=model,
        name=display_name,
        urn=urn,
        mac=clean_mac or None,
        ip=host or None,
        protocol="shelly",
        extra={
            "manufacturer": "Shelly",
            "device_id": device_id,
            "mac": compact_mac,
            "hw_model": hw_model,
            "gen": gen,
            "kind": kind,
        },
    )


def _decode_rgb(container: Mapping[str, Any]) -> int | None:
    rgb = container.get("rgb")
    if isinstance(rgb, Sequence) and not isinstance(rgb, (str, bytes)) and len(rgb) >= 3:
        channels = [opt_int(c, allow_bool=False) for c in rgb[:3]]
        if all(ch is not None for ch in channels):
            r, g, b = (max(0, min(255, ch)) for ch in channels if ch is not None)
            return (r << 16) | (g << 8) | b
    if all(k in container and container[k] is not None for k in ("red", "green", "blue")):
        r_raw = opt_int(container["red"], allow_bool=False)
        g_raw = opt_int(container["green"], allow_bool=False)
        b_raw = opt_int(container["blue"], allow_bool=False)
        if r_raw is not None and g_raw is not None and b_raw is not None:
            r = max(0, min(255, r_raw))
            g = max(0, min(255, g_raw))
            b = max(0, min(255, b_raw))
            return (r << 16) | (g << 8) | b
    return None




class ShellyConverter(BaseLanConverter):
    """Pure converter mapping Shelly Gen1/Gen2/Gen3 payloads <-> UniHome PropValue."""

    __slots__ = ()

    name = "shelly"

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        if not isinstance(payload, Mapping):
            return {}

        raw_status = payload.get("status")
        status: Mapping[str, Any] = raw_status if isinstance(raw_status, Mapping) else payload
        info = payload.get("info") if isinstance(payload.get("info"), Mapping) else {}

        fallback_kind = (
            str(info.get("kind") or "")
            or (str(device.extra.get("kind") or "") if device is not None else "")
            or ("light" if device is not None and device.model == MODEL_LIGHT else "plug")
        )
        kind = P.infer_shelly_kind(
            model=str(info.get("model") or ""),
            app=str(info.get("app") or ""),
            profile=str(info.get("profile") or ""),
            status=status,
        )
        if kind == "plug" and fallback_kind == "light" and not any(
            k in status for k in ("switch:0", "pm1:0")
        ) and not status.get("relays"):
            kind = "light"

        props: dict[tuple[int, int], Any] = {}
        if kind == "light":
            self._decode_light_map(status, props)
        else:
            self._decode_plug_map(status, props)
        return props

    def _fallback_did(self, payload: Any) -> str:
        info = payload.get("info") if isinstance(payload, Mapping) and isinstance(payload.get("info"), Mapping) else {}
        return make_did(str(info.get("device_id") or "0"))

    def _decode_plug_map(self, status: Mapping[str, Any], out: dict[tuple[int, int], Any]) -> None:
        sw = status.get("switch:0")
        pm = status.get("pm1:0")
        relays = status.get("relays")
        meters = status.get("meters")

        if isinstance(sw, Mapping) or isinstance(pm, Mapping):
            sw_map = sw if isinstance(sw, Mapping) else {}
            meter_map = sw_map if "apower" in sw_map or "aenergy" in sw_map else (
                pm if isinstance(pm, Mapping) else sw_map
            )
            if "output" in sw_map:
                out[PLUG_ON] = bool(sw_map["output"])
            elif "ison" in sw_map:
                out[PLUG_ON] = bool(sw_map["ison"])

            if (power := _float_if_present(meter_map.get("apower"))) is not None:
                out[PLUG_POWER] = round(power, 3)
            if (voltage := _float_if_present(meter_map.get("voltage"))) is not None:
                out[PLUG_VOLTAGE] = round(voltage, 2)
            if (current := _float_if_present(meter_map.get("current"))) is not None:
                out[PLUG_CURRENT] = round(current, 4)
            aenergy = meter_map.get("aenergy")
            if isinstance(aenergy, Mapping) and (total_wh := _float_if_present(aenergy.get("total"))) is not None:
                out[PLUG_ENERGY] = round(total_wh / 1000.0, 6)
            return

        if isinstance(relays, Sequence) and relays and isinstance(relays[0], Mapping):
            r0 = relays[0]
            if "ison" in r0:
                out[PLUG_ON] = bool(r0["ison"])

        if isinstance(meters, Sequence) and meters and isinstance(meters[0], Mapping):
            m0 = meters[0]
            if (power := _float_if_present(m0.get("power"))) is not None:
                out[PLUG_POWER] = round(power, 3)
            raw_v = m0["voltage"] if m0.get("voltage") is not None else status.get("voltage")
            if (voltage := _float_if_present(raw_v)) is not None:
                out[PLUG_VOLTAGE] = round(voltage, 2)
            if (current := _float_if_present(m0.get("current"))) is not None:
                out[PLUG_CURRENT] = round(current, 4)
            aenergy = m0.get("aenergy")
            if isinstance(aenergy, Mapping) and (total_wh := _float_if_present(aenergy.get("total"))) is not None:
                out[PLUG_ENERGY] = round(total_wh / 1000.0, 6)
            elif (total_wm := _float_if_present(m0.get("total"))) is not None:
                out[PLUG_ENERGY] = round(total_wm / 60000.0, 6)

    def _decode_light_map(self, status: Mapping[str, Any], out: dict[tuple[int, int], Any]) -> None:
        lt: Mapping[str, Any] | None = None
        for key in ("light:0", "rgb:0", "rgbw:0", "cct:0"):
            cand = status.get(key)
            if isinstance(cand, Mapping):
                lt = cand
                break
        if lt is None:
            lights = status.get("lights")
            if isinstance(lights, Sequence) and lights and isinstance(lights[0], Mapping):
                lt = lights[0]
        if lt is None:
            return

        if "output" in lt:
            out[LIGHT_ON] = bool(lt["output"])
        elif "ison" in lt:
            out[LIGHT_ON] = bool(lt["ison"])

        bright_raw = lt.get("brightness") if lt.get("brightness") is not None else lt.get("gain")
        if (bright := _float_if_present(bright_raw)) is not None:
            out[LIGHT_BRIGHTNESS] = max(0, min(100, round(bright)))

        ct_raw = lt.get("temp") if lt.get("temp") is not None else lt.get("ct")
        if (ct := _float_if_present(ct_raw)) is not None and ct > 0:
            out[LIGHT_CT] = round(ct)

        rgb_val = _decode_rgb(lt)
        if rgb_val is not None:
            out[LIGHT_COLOR] = rgb_val

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> list[tuple[str, int, dict[str, Any]]]:
        """Encode ``PropValue`` writes into ``(kind, channel, params)`` steps."""
        items = list(values)
        is_light = (
            (device is not None and (device.model == MODEL_LIGHT or device.extra.get("kind") == "light"))
            or any((pv.key.siid, pv.key.piid) in (LIGHT_BRIGHTNESS, LIGHT_CT, LIGHT_COLOR) for pv in items)
        )
        if not is_light:
            return [
                ("switch", 0, {"on": coerce_bool(pv.value, strict=True)})
                for pv in items
                if (pv.key.siid, pv.key.piid) == PLUG_ON
            ]

        light_params: dict[str, Any] = {}
        for pv in items:
            prop = (pv.key.siid, pv.key.piid)
            if prop == LIGHT_ON:
                light_params["on"] = coerce_bool(pv.value, strict=True)
            elif prop == LIGHT_BRIGHTNESS:
                bri = opt_int(pv.value, allow_bool=False, round_float=True)
                if bri is None:
                    raise ValueError(f"invalid brightness: {pv.value!r}")
                light_params["brightness"] = max(0, min(100, bri))
            elif prop == LIGHT_CT:
                ct = opt_int(pv.value, allow_bool=False, round_float=True)
                if ct is None:
                    raise ValueError(f"invalid color_temp: {pv.value!r}")
                light_params["color_temp"] = ct
            elif prop == LIGHT_COLOR:
                val = pv.value
                if isinstance(val, Sequence) and not isinstance(val, (str, bytes)) and len(val) >= 3:
                    ch = [opt_int(c, allow_bool=False, round_float=True) for c in val[:3]]
                    if any(c is None for c in ch):
                        raise ValueError(f"invalid rgb color: {val!r}")
                    light_params["rgb"] = [max(0, min(255, int(c))) for c in ch if c is not None]
                else:
                    rgb_val = opt_int(val, allow_bool=False, round_float=True)
                    if rgb_val is None:
                        raise ValueError(f"invalid rgb color: {val!r}")
                    rgb_int = rgb_val & 0xFFFFFF
                    light_params["rgb"] = [
                        (rgb_int >> 16) & 0xFF,
                        (rgb_int >> 8) & 0xFF,
                        rgb_int & 0xFF,
                    ]
        return [("light", 0, light_params)] if light_params else []

    def encode_action(
        self,
        call: ActionCall,
        *,
        device: DeviceInfo | None = None,
    ) -> Any:
        return None

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> list[PropKey]:
        return list(keys)


CONVERTER = ShellyConverter()

__getattr__ = make_lazy_spec_getattr(
    __name__,
    globals(),
    {"PLUG_SPEC_DOC": get_plug_spec_doc, "SPEC_DOC": get_plug_spec_doc, "LIGHT_SPEC_DOC": get_light_spec_doc},
)


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"LIGHT_SPEC_DOC", "PLUG_SPEC_DOC", "SPEC_DOC"})
