"""Yeelight Wi-Fi light <-> MIoT-shaped properties and SPEC_DOC."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import partial
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import (
    BaseLanConverter,
    make_cached_light_spec_doc_getter,
    make_lazy_spec_getattr,
    make_mac_or_raw_did,
    norm_mac_colon,
    norm_mac_compact,
    opt_int,
)

from . import protocol as P

MODEL = "yeelight.light.lan"
URN = "urn:miot-spec-v2:device:light:0000A001:yeelight-lan:1"
DID_PREFIX = "yeelight:"
VENDOR_TAG = "yeelight-lan"

ON = (2, 1)
BRIGHTNESS = (2, 2)
COLOR_TEMP = (2, 3)
COLOR = (2, 4)

get_spec_doc = make_cached_light_spec_doc_getter(
    globals(),
    "SPEC_DOC",
    urn=URN,
    vendor_tag=VENDOR_TAG,
    description="Yeelight Wi-Fi Light",
    ct_range=(1700, 6500, 1),
)


def make_did(identifier: str) -> str:
    """Build a deterministic ``yeelight:<id>`` device identifier."""
    return make_mac_or_raw_did(DID_PREFIX, identifier)


def device_info(
    did: str,
    *,
    host: str = "",
    mac: str = "",
    device_id: str = "",
    model: str = "",
    name: str = "",
) -> DeviceInfo:
    """Build :class:`DeviceInfo` for one Yeelight Wi-Fi bulb."""
    mac_colon = norm_mac_colon(mac) if mac else None
    extra: dict[str, Any] = {"manufacturer": "Yeelight"}
    if mac:
        extra["mac"] = norm_mac_compact(mac)
    if device_id:
        extra["device_id"] = device_id
    if model:
        extra["vendor_model"] = model
    return DeviceInfo(
        did=make_did(did),
        model=MODEL,
        name=name or f"Yeelight ({host or did})",
        urn=URN,
        ip=host or None,
        mac=mac_colon,
        protocol="yeelight_lan",
        extra=extra,
    )


_parse_int = partial(opt_int, allow_bool=False, round_float=True)


def decode_payload(payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    """Decode Yeelight ``get_prop`` or push ``props`` fields into ``{(siid, piid): value}``."""
    out: dict[tuple[int, int], Any] = {}
    if "power" in payload and payload["power"] not in (None, ""):
        raw_pow = payload["power"]
        if isinstance(raw_pow, bool):
            out[ON] = raw_pow
        else:
            out[ON] = str(raw_pow).strip().lower() in ("on", "1", "true")

    bright = _parse_int(payload.get("bright"))
    if bright is not None and bright >= 1:
        out[BRIGHTNESS] = min(100, bright)

    ct = _parse_int(payload.get("ct"))
    if ct is not None and ct >= 1:
        out[COLOR_TEMP] = max(1700, min(6500, ct))

    rgb = _parse_int(payload.get("rgb"))
    if rgb is not None and 0 <= rgb <= 0xFFFFFF:
        out[COLOR] = rgb

    return out


def _round_int(value: Any, label: str) -> int:
    try:
        return round(float(value))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid {label}: {value!r}") from exc


def encode_prop_command(prop: tuple[int, int], value: Any) -> tuple[str, tuple[Any, ...]]:
    """Encode one MIoT-shaped property write into ``(yeelight_method, params)``."""
    if prop == ON:
        flag = value.strip().lower() in ("1", "true", "on") if isinstance(value, str) else bool(value)
        return ("set_power", ("on" if flag else "off", "smooth", 500))

    if isinstance(value, bool):
        raise ValueError(f"invalid numeric value for property {prop[0]}.{prop[1]}: {value!r}")

    if prop == BRIGHTNESS:
        bright = _round_int(value, "brightness")
        return ("set_bright", (max(1, min(100, bright)), "smooth", 500))

    if prop == COLOR_TEMP:
        ct = _round_int(value, "color temperature")
        return ("set_ct_abx", (max(1700, min(6500, ct)), "smooth", 500))

    if prop == COLOR:
        try:
            rgb = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"invalid RGB color: {value!r}") from exc
        return ("set_rgb", (max(0, min(0xFFFFFF, rgb)), "smooth", 500))

    raise ValueError(f"property {prop[0]}.{prop[1]} is unsupported")


class YeelightConverter(BaseLanConverter):
    """:class:`unihome.platforms.base.Converter` for Yeelight Wi-Fi lights."""

    __slots__ = ()

    name = "yeelight_lan"
    _decode_payload = staticmethod(decode_payload)

    def _fallback_did(self, payload: Any) -> str:
        return make_did(str(payload.get("id") or "unknown") if isinstance(payload, Mapping) else "unknown")

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> list[tuple[str, tuple[Any, ...]]]:
        cmds = [encode_prop_command((pv.key.siid, pv.key.piid), pv.value) for pv in values]
        if len(cmds) > 1 and any(m == "set_power" and args[:1] == ("on",) for m, args in cmds[1:]):
            cmds.sort(key=lambda item: 0 if (item[0] == "set_power" and item[1][:1] == ("on",)) else 1)
        return cmds

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        raise ValueError("Yeelight LAN lights have no actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[str, ...]:
        return P.DEFAULT_PROPS


CONVERTER = YeelightConverter()

__getattr__ = make_lazy_spec_getattr(__name__, globals(), {"SPEC_DOC": get_spec_doc})


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SPEC_DOC"})
