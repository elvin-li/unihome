"""WiZ Smart Lighting <-> MIoT-shaped properties, SPEC_DOC, and Converter."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    RW,
    light_spec_doc,
    norm_mac_colon,
    norm_mac_compact,
    props_map_to_values,
    spec_prop,
)

DID_PREFIX = "wiz:"
MODEL = "wiz.light.lan"
URN = "urn:miot-spec-v2:device:light:0000A001:wiz-lan:1"
VENDOR_TAG = "wiz-lan"

ON = (2, 1)
BRIGHTNESS = (2, 2)
COLOR_TEMP = (2, 3)
COLOR = (2, 4)
MODE = (2, 5)

DIMMING_MIN = 10
DIMMING_MAX = 100
CT_MIN = 2200
CT_MAX = 6500

WIZ_SCENES: tuple[tuple[int, str], ...] = (
    (0, "Normal"),
    (1, "Ocean"),
    (2, "Romance"),
    (3, "Sunset"),
    (4, "Party"),
    (5, "Fireplace"),
    (6, "Cozy"),
    (7, "Forest"),
    (8, "Pastel Colors"),
    (9, "Wake up"),
    (10, "Bedtime"),
    (11, "Warm White"),
    (12, "Daylight"),
    (13, "Cool white"),
    (14, "Night light"),
    (15, "Focus"),
    (16, "Relax"),
    (17, "True colors"),
    (18, "TV time"),
    (19, "Plantgrowth"),
    (20, "Spring"),
    (21, "Summer"),
    (22, "Fall"),
    (23, "Deepdive"),
    (24, "Jungle"),
    (25, "Mojito"),
    (26, "Club"),
    (27, "Christmas"),
    (28, "Halloween"),
    (29, "Candlelight"),
    (30, "Golden white"),
    (31, "Pulse"),
    (32, "Steampunk"),
    (1000, "Rhythm"),
)

_SCENE_IDS: frozenset[int] = frozenset(sid for sid, _ in WIZ_SCENES)
_SCENE_NAME_TO_ID: dict[str, int] = {label.lower(): sid for sid, label in WIZ_SCENES}
_SCENE_NAME_TO_ID.update(
    {
        label.lower().replace(" ", "_"): sid
        for sid, label in WIZ_SCENES
        if " " in label
    }
)

def get_spec_doc() -> dict[str, Any]:
    """Lazily build and cache the WiZ Smart Light ``SPEC_DOC``."""
    doc = globals().get("SPEC_DOC")
    if doc is None:
        doc = light_spec_doc(
            urn=URN,
            vendor_tag=VENDOR_TAG,
            description="WiZ Smart Light",
            has_brightness=True,
            ct_range=(CT_MIN, CT_MAX, 1),
            has_rgb=True,
            extra_light_props=(
                spec_prop(
                    5,
                    "mode",
                    "00000008",
                    "uint16",
                    RW,
                    VENDOR_TAG,
                    description="Scene Mode",
                    **{
                        "value-list": [
                            {"value": sid, "description": label} for sid, label in WIZ_SCENES
                        ]
                    },
                ),
            ),
        )
        globals()["SPEC_DOC"] = doc
    return doc


def make_did(identifier: str) -> str:
    """Build a deterministic ``wiz:<id>`` device identifier."""
    raw = str(identifier or "").strip()
    if raw.startswith(DID_PREFIX):
        return raw
    compact = norm_mac_compact(raw).lower()
    if len(compact) == 12 and all(c in "0123456789abcdef" for c in compact):
        return f"{DID_PREFIX}{compact}"
    return f"{DID_PREFIX}{raw}"


def device_info(
    did: str,
    *,
    host: str = "",
    mac: str = "",
    model: str = "",
    name: str = "",
    fw_version: str = "",
) -> DeviceInfo:
    """Build :class:`DeviceInfo` for one WiZ LAN light."""
    mac_colon = norm_mac_colon(mac) if mac else None
    extra: dict[str, Any] = {"manufacturer": "WiZ"}
    if mac:
        extra["mac"] = norm_mac_compact(mac).lower()
    if model:
        extra["module_name"] = model
    if fw_version:
        extra["fw_version"] = fw_version
    return DeviceInfo(
        did=make_did(did),
        model=MODEL,
        name=name or f"WiZ Light ({host or did})",
        urn=URN,
        ip=host or None,
        mac=mac_colon,
        protocol="wiz_lan",
        extra=extra,
    )


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return None


def _parse_color(value: Any) -> tuple[int, int, int]:
    if isinstance(value, bool):
        raise ValueError(f"invalid RGB color: {value!r}")
    if isinstance(value, (int, float)):
        rgb = max(0, min(0xFFFFFF, round(float(value))))
        return (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("#") and len(text) == 7:
            rgb = int(text[1:], 16)
            return (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
        if text.isdigit():
            rgb = max(0, min(0xFFFFFF, int(text)))
            return (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)) and len(value) == 3:
        r, g, b = (max(0, min(255, int(c))) for c in value)
        return r, g, b
    raise ValueError(f"invalid RGB color: {value!r}")


def _parse_scene(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f"invalid scene mode: {value!r}")
    if isinstance(value, (int, float)):
        sid = int(value)
        if sid in _SCENE_IDS or sid >= 0:
            return sid
        raise ValueError(f"unsupported scene id: {value!r}")
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _SCENE_NAME_TO_ID:
            return _SCENE_NAME_TO_ID[text]
        if text.isdigit():
            return int(text)
    raise ValueError(f"unsupported scene mode: {value!r}")


def decode_payload(payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    """Decode WiZ ``getPilot`` fields into ``{(siid, piid): value}``."""
    src = payload.get("result")
    data = src if isinstance(src, Mapping) and "state" not in payload else payload
    out: dict[tuple[int, int], Any] = {}

    raw_state = data.get("state")
    if isinstance(raw_state, bool):
        out[ON] = raw_state
    elif isinstance(raw_state, int):
        out[ON] = bool(raw_state)

    dimming = _opt_int(data.get("dimming"))
    if dimming is not None:
        out[BRIGHTNESS] = max(1, min(DIMMING_MAX, dimming))

    temp = _opt_int(data.get("temp"))
    if temp is not None and temp > 0:
        out[COLOR_TEMP] = max(CT_MIN, min(CT_MAX, temp))

    scene_id = _opt_int(data.get("sceneId"))
    if scene_id is not None and scene_id >= 0:
        out[MODE] = scene_id

    if any(k in data for k in ("r", "g", "b")):
        r = max(0, min(255, _opt_int(data.get("r")) or 0))
        g = max(0, min(255, _opt_int(data.get("g")) or 0))
        b = max(0, min(255, _opt_int(data.get("b")) or 0))
        if (r or g or b) or ("temp" not in data and not scene_id):
            out[COLOR] = (r << 16) | (g << 8) | b

    return out


def encode_prop_update(prop: tuple[int, int], value: Any) -> dict[str, Any]:
    """Encode one MIoT-shaped property write into WiZ ``setPilot`` parameters."""
    if prop == ON:
        if isinstance(value, str):
            flag = value.strip().lower() in ("1", "true", "on")
        else:
            flag = bool(value)
        return {"state": flag}

    if prop == BRIGHTNESS:
        if isinstance(value, bool):
            raise ValueError(f"invalid brightness: {value!r}")
        num = _opt_int(value)
        if num is None:
            raise ValueError(f"invalid brightness: {value!r}")
        return {"dimming": max(DIMMING_MIN, min(DIMMING_MAX, num))}

    if prop == COLOR_TEMP:
        if isinstance(value, bool):
            raise ValueError(f"invalid color temperature: {value!r}")
        num = _opt_int(value)
        if num is None:
            raise ValueError(f"invalid color temperature: {value!r}")
        return {"temp": max(CT_MIN, min(CT_MAX, num))}

    if prop == COLOR:
        r, g, b = _parse_color(value)
        return {"r": r, "g": g, "b": b}

    if prop == MODE:
        return {"sceneId": _parse_scene(value)}

    raise ValueError(f"property {prop[0]}.{prop[1]} is unsupported")


class WizConverter:
    """:class:`unihome.platforms.base.Converter` for WiZ Smart Lighting."""

    __slots__ = ()

    name = "wiz_lan"

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        del device
        if not isinstance(payload, Mapping):
            return {}
        return decode_payload(payload)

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
        del did, device
        params: dict[str, Any] = {}
        for pv in values:
            params.update(encode_prop_update((pv.key.siid, pv.key.piid), pv.value))
        return params

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        del call, device
        raise ValueError("WiZ LAN lights have no actions")

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        del did, keys, device
        return {"method": "getPilot", "params": {}}


CONVERTER = WizConverter()


def __getattr__(name: str) -> Any:
    if name == "SPEC_DOC":
        return get_spec_doc()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SPEC_DOC"})
