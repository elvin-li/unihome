"""Philips Hue CLIP v2/v1 light <-> MIoT-shaped properties and SPEC_DOC."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import light_spec_doc, parse_prefixed_did, props_map_to_values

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

def get_spec_doc() -> dict[str, Any]:
    """Lazily build and cache the Philips Hue light ``SPEC_DOC``."""
    doc = globals().get("SPEC_DOC")
    if doc is None:
        doc = light_spec_doc(
            urn=URN,
            vendor_tag=VENDOR_TAG,
            description="Philips Hue Light",
            has_brightness=True,
            ct_range=(2000, 6536, 1),
            has_rgb=True,
        )
        globals()["SPEC_DOC"] = doc
    return doc


def make_did(light_id: str) -> str:
    """Build canonical UniHome ``hue:<light_id>`` identifier."""
    clean = str(light_id or "").strip()
    if clean.startswith(DID_PREFIX):
        return clean
    return f"{DID_PREFIX}{clean}"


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


def _decode_v2_props(payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    props: dict[tuple[int, int], Any] = {}
    on_blk = payload.get("on")
    if isinstance(on_blk, Mapping) and "on" in on_blk:
        props[PROP_ON] = bool(on_blk["on"])

    bri_pct = 100.0
    dim_blk = payload.get("dimming")
    if isinstance(dim_blk, Mapping) and dim_blk.get("brightness") is not None:
        bri_pct = float(dim_blk["brightness"])
        props[PROP_BRIGHTNESS] = max(1, min(100, round(bri_pct)))

    ct_blk = payload.get("color_temperature")
    if isinstance(ct_blk, Mapping) and ct_blk.get("mirek") is not None and ct_blk.get("mirek_valid", True):
        props[PROP_CT] = P.mirek_to_kelvin(int(ct_blk["mirek"]))

    col_blk = payload.get("color")
    if isinstance(col_blk, Mapping):
        xy = col_blk.get("xy")
        if isinstance(xy, Mapping) and "x" in xy and "y" in xy:
            props[PROP_COLOR] = P.xy_to_rgb(float(xy["x"]), float(xy["y"]), bri_pct=bri_pct)
    return props


def _decode_v1_props(state: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    props: dict[tuple[int, int], Any] = {}
    if "on" in state:
        props[PROP_ON] = bool(state["on"])

    bri_pct = 100.0
    if state.get("bri") is not None:
        bri_pct = max(1.0, min(100.0, float(state["bri"]) * 100.0 / 254.0))
        props[PROP_BRIGHTNESS] = max(1, min(100, round(bri_pct)))

    if state.get("ct"):
        props[PROP_CT] = P.mirek_to_kelvin(int(state["ct"]))

    xy = state.get("xy")
    if isinstance(xy, Sequence) and not isinstance(xy, (str, bytes)) and len(xy) >= 2:
        props[PROP_COLOR] = P.xy_to_rgb(float(xy[0]), float(xy[1]), bri_pct=bri_pct)
    return props


class HueConverter:
    """Pure converter between Hue CLIP v2/v1 light payloads and MIoT ``siid=2`` props."""

    __slots__ = ()

    name = "hue"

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

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        props = self.decode_map(payload, device=device)
        if not props:
            return [], []
        did = device.did if device is not None else make_did(str(payload.get("id") or "unknown"))
        return props_map_to_values(did, props, source=TransportKind.MIIO_LAN), []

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
                pct = max(1.0, min(100.0, float(pv.value)))
                if ver == "v1":
                    body["bri"] = max(1, min(254, round(pct * 254.0 / 100.0)))
                else:
                    body["dimming"] = {"brightness": round(pct, 2)}
            elif prop == PROP_CT:
                mirek = P.kelvin_to_mirek(int(pv.value))
                if ver == "v1":
                    body["ct"] = mirek
                else:
                    body["color_temperature"] = {"mirek": mirek}
            elif prop == PROP_COLOR:
                x, y = P.rgb_to_xy(int(pv.value))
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


def __getattr__(name: str) -> Any:
    if name == "SPEC_DOC":
        return get_spec_doc()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"SPEC_DOC"})
