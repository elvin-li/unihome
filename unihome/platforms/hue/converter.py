"""Philips Hue CLIP v2/v1 light <-> MIoT-shaped properties and SPEC_DOC."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue
from unihome.core.values import safe_float as _safe_float
from unihome.platforms._lan_common import (
    BaseLanConverter,
    make_cached_light_spec_doc_getter,
    make_lazy_spec_getattr,
    make_prefixed_did,
    opt_int,
    parse_prefixed_did,
)

from . import protocol as P

DID_PREFIX = "hue:"
MODEL = "hue.light.lan"
BRIDGE_MODEL = "hue.bridge.lan"
URN = "urn:miot-spec-v2:device:light:0000A001:hue-lan:1"
VENDOR_TAG = "hue-lan"

PROP_ON = (2, 1)
PROP_BRIGHTNESS = (2, 2)
PROP_CT = (2, 3)
PROP_COLOR = (2, 4)

get_spec_doc = make_cached_light_spec_doc_getter(
    globals(),
    "SPEC_DOC",
    urn=URN,
    vendor_tag=VENDOR_TAG,
    description="Philips Hue Light",
    ct_range=(2000, 6536, 1),
)


def make_did(light_id: str) -> str:
    """Build canonical UniHome ``hue:<light_id>`` identifier."""
    return make_prefixed_did(DID_PREFIX, light_id)


def parse_did(did: str) -> str | None:
    """Extract Hue light ID from ``hue:<light_id>``, or return ``None``."""
    return parse_prefixed_did(DID_PREFIX, did)


def light_device_info(
    light_payload: Mapping[str, Any],
    *,
    host: str = "",
    bridge_id: str = "",
) -> DeviceInfo:
    """Build :class:`DeviceInfo` for one CLIP v2 or v1 light payload."""
    raw_id = str(light_payload.get("id") or "").strip()
    did = make_did(raw_id)
    api_ver = "v1" if light_payload.get("_api_version") == "v1" else "v2"
    meta = light_payload.get("metadata")
    name = ""
    if isinstance(meta, Mapping):
        name = str(meta.get("name") or "").strip()
    if not name:
        name = str(light_payload.get("name") or "").strip() or did
    product_data = light_payload.get("product_data")
    hw_model = ""
    if isinstance(product_data, Mapping):
        hw_model = str(product_data.get("model_id") or "").strip()
    if not hw_model:
        hw_model = str(light_payload.get("modelid") or "").strip()

    return DeviceInfo(
        did=did,
        model=MODEL,
        name=name,
        urn=URN,
        ip=host or None,
        protocol="hue",
        extra={
            "manufacturer": "Philips Hue",
            "light_id": raw_id,
            "id_v1": str(light_payload.get("id_v1") or ""),
            "bridge_id": bridge_id,
            "hw_model": hw_model,
            "api_version": api_ver,
        },
    )




def _safe_int(raw: Any) -> int | None:
    return opt_int(raw, allow_bool=False, round_float=True)


def _decode_v2_props(payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    props: dict[tuple[int, int], Any] = {}
    on_blk = payload.get("on")
    if isinstance(on_blk, Mapping) and "on" in on_blk:
        props[PROP_ON] = bool(on_blk["on"])

    bri_pct = 100.0
    dim_blk = payload.get("dimming")
    if isinstance(dim_blk, Mapping) and (raw_bri := _safe_float(dim_blk.get("brightness"))) is not None:
        bri_pct = raw_bri
        props[PROP_BRIGHTNESS] = max(1, min(100, round(bri_pct)))

    ct_blk = payload.get("color_temperature")
    if isinstance(ct_blk, Mapping) and ct_blk.get("mirek_valid", True):
        if (mirek := _safe_int(ct_blk.get("mirek"))) is not None and mirek > 0:
            props[PROP_CT] = P.mirek_to_kelvin(mirek)

    col_blk = payload.get("color")
    if isinstance(col_blk, Mapping):
        xy = col_blk.get("xy")
        if isinstance(xy, Mapping):
            x = _safe_float(xy.get("x"))
            y = _safe_float(xy.get("y"))
            if x is not None and y is not None:
                props[PROP_COLOR] = P.xy_to_rgb(x, y, bri_pct=bri_pct)
    return props


def _decode_v1_props(state: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    props: dict[tuple[int, int], Any] = {}
    if "on" in state:
        props[PROP_ON] = bool(state["on"])

    bri_pct = 100.0
    if (raw_bri := _safe_float(state.get("bri"))) is not None:
        bri_pct = max(1.0, min(100.0, raw_bri * 100.0 / 254.0))
        props[PROP_BRIGHTNESS] = max(1, min(100, round(bri_pct)))

    if (ct := _safe_int(state.get("ct"))) is not None and ct > 0:
        props[PROP_CT] = P.mirek_to_kelvin(ct)

    xy = state.get("xy")
    if isinstance(xy, Sequence) and not isinstance(xy, (str, bytes)) and len(xy) >= 2:
        x = _safe_float(xy[0])
        y = _safe_float(xy[1])
        if x is not None and y is not None:
            props[PROP_COLOR] = P.xy_to_rgb(x, y, bri_pct=bri_pct)
    return props


class HueConverter(BaseLanConverter):
    """Pure converter between Hue CLIP v2/v1 light payloads and MIoT ``siid=2`` props."""

    __slots__ = ()

    name = "hue"
    _did_prefix = DID_PREFIX
    _fallback_did_keys = ("id",)

    def decode_map(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> dict[tuple[int, int], Any]:
        del device
        if not isinstance(payload, Mapping):
            return {}
        if payload.get("_api_version") == "v1" or isinstance(payload.get("state"), Mapping):
            state = payload.get("state")
            return _decode_v1_props(state if isinstance(state, Mapping) else payload)
        return _decode_v2_props(payload)

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
        api_version: str | None = None,
    ) -> dict[str, Any]:
        ver = api_version or (
            str(device.extra.get("api_version") or "v2") if device is not None else "v2"
        )
        body: dict[str, Any] = {}
        for pv in values:
            prop = (pv.key.siid, pv.key.piid)
            if prop == PROP_ON:
                if ver == "v1":
                    body["on"] = bool(pv.value)
                else:
                    body["on"] = {"on": bool(pv.value)}
            elif prop == PROP_BRIGHTNESS:
                raw_bri = _safe_float(pv.value)
                if raw_bri is None:
                    raise ValueError(f"hue: invalid brightness: {pv.value!r}")
                pct = max(1.0, min(100.0, raw_bri))
                if ver == "v1":
                    body["bri"] = max(1, min(254, round(pct * 254.0 / 100.0)))
                else:
                    body["dimming"] = {"brightness": round(pct, 2)}
            elif prop == PROP_CT:
                raw_ct = _safe_float(pv.value)
                if raw_ct is None:
                    raise ValueError(f"hue: invalid color temperature: {pv.value!r}")
                mirek = P.kelvin_to_mirek(round(raw_ct))
                if ver == "v1":
                    body["ct"] = mirek
                else:
                    body["color_temperature"] = {"mirek": mirek}
            elif prop == PROP_COLOR:
                raw_rgb = _safe_float(pv.value)
                if raw_rgb is None:
                    raise ValueError(f"hue: invalid RGB color: {pv.value!r}")
                x, y = P.rgb_to_xy(int(raw_rgb))
                if ver == "v1":
                    body["xy"] = [x, y]
                else:
                    body["color"] = {"xy": {"x": x, "y": y}}
            else:
                raise ValueError(f"hue: unsupported property {prop[0]}.{prop[1]}")
        return body

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        return None

    def encode_get(
        self,
        did: str,
        keys: Iterable[PropKey],
        *,
        device: DeviceInfo | None = None,
    ) -> str:
        if device is not None and device.extra.get("light_id"):
            return str(device.extra["light_id"])
        return parse_did(did) or did


CONVERTER = HueConverter()

__getattr__ = make_lazy_spec_getattr(__name__, globals(), {"SPEC_DOC": get_spec_doc})


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SPEC_DOC"})
