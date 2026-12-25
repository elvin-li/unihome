"""MIoT-shaped specs & property converters for all Panasonic LAN and Cloud models.

Covers:
- Overseas local LAN (ECHONET Lite UDP 3610 / TaiSEIA 101 TCP 57223):
  ``panasonic.ac.lan``, ``panasonic.dehumidifier.lan``, ``panasonic.purifier.lan``,
  ``panasonic.erv.lan``, ``panasonic.humidifier.lan``, ``panasonic.water_heater.lan``,
  ``panasonic.fridge.lan``, ``panasonic.washer.lan``
- Mainland China cloud (``app.psmartcloud.com``):
  ``panasonic.ac.cloud``, ``panasonic.erv.cloud``, ``panasonic.yuba.cloud``,
  ``panasonic.purifier.cloud``, ``panasonic.humidifier.cloud``, ``panasonic.fridge.cloud``,
  ``panasonic.washer.cloud``, ``panasonic.dryer.cloud``, ``panasonic.knob.cloud``
"""
from __future__ import annotations



from collections.abc import Iterable, Mapping
import math
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms._lan_common import (
    RO,
    RW,
    climate_spec_doc,
    coerce_bool,
    make_prefixed_did,
    norm_mac_colon,
    spec_prop,
)
DID_PREFIX = "panasonic:"
VENDOR_TAG = "pana-uni"
MODEL_AC_LAN = "panasonic.ac.lan"
MODEL_DEHUMIDIFIER_LAN = "panasonic.dehumidifier.lan"
MODEL_PURIFIER_LAN = "panasonic.purifier.lan"
MODEL_ERV_LAN = "panasonic.erv.lan"
MODEL_HUMIDIFIER_LAN = "panasonic.humidifier.lan"
MODEL_WATER_HEATER_LAN = "panasonic.water_heater.lan"
MODEL_FRIDGE_LAN = "panasonic.fridge.lan"
MODEL_WASHER_LAN = "panasonic.washer.lan"
MODEL_AC_CLOUD = "panasonic.ac.cloud"
MODEL_ERV_CLOUD = "panasonic.erv.cloud"
MODEL_YUBA_CLOUD = "panasonic.yuba.cloud"
MODEL_PURIFIER_CLOUD = "panasonic.purifier.cloud"
MODEL_HUMIDIFIER_CLOUD = "panasonic.humidifier.cloud"
MODEL_FRIDGE_CLOUD = "panasonic.fridge.cloud"
MODEL_WASHER_CLOUD = "panasonic.washer.cloud"
MODEL_DRYER_CLOUD = "panasonic.dryer.cloud"
MODEL_KNOB_CLOUD = "panasonic.knob.cloud"
ALL_PANASONIC_MODELS: tuple[tuple[str, str, str, str], ...] = (
    (MODEL_AC_LAN, "Panasonic Local Air Conditioner", "AC", "echonet/taiseia"),
    (MODEL_DEHUMIDIFIER_LAN, "Panasonic Local Dehumidifier", "Dehumidifier", "taiseia"),
    (MODEL_PURIFIER_LAN, "Panasonic Local Air Purifier", "Purifier", "echonet/taiseia"),
    (MODEL_ERV_LAN, "Panasonic Local ERV / Ventilation", "ERV", "echonet/taiseia"),
    (MODEL_HUMIDIFIER_LAN, "Panasonic Local Humidifier", "Humidifier", "echonet"),
    (MODEL_WATER_HEATER_LAN, "Panasonic Local EcoCute Water Heater", "WaterHeater", "echonet"),
    (MODEL_FRIDGE_LAN, "Panasonic Local Refrigerator", "Fridge", "echonet"),
    (MODEL_WASHER_LAN, "Panasonic Local Washer / Dryer", "Washer", "echonet"),
    (MODEL_AC_CLOUD, "Panasonic Smart China AC", "AC", "cloud"),
    (MODEL_ERV_CLOUD, "Panasonic Smart China ERV", "ERV", "cloud"),
    (MODEL_YUBA_CLOUD, "Panasonic Smart China Bath Heater (Yuba)", "BathHeater", "cloud"),
    (MODEL_PURIFIER_CLOUD, "Panasonic Smart China Air Purifier", "Purifier", "cloud"),
    (MODEL_HUMIDIFIER_CLOUD, "Panasonic Smart China Humidifier", "Humidifier", "cloud"),
    (MODEL_FRIDGE_CLOUD, "Panasonic Smart China Refrigerator", "Fridge", "cloud"),
    (MODEL_WASHER_CLOUD, "Panasonic Smart China Washer", "Washer", "cloud"),
    (MODEL_DRYER_CLOUD, "Panasonic Smart China Dryer", "Dryer", "cloud"),
    (MODEL_KNOB_CLOUD, "Panasonic Smart China Smart Knob", "Knob", "cloud"),
)
URN_BY_MODEL: dict[str, str] = {
    MODEL_AC_LAN: f"urn:miot-spec-v2:device:air-conditioner:0000A004:{VENDOR_TAG}-aclan:1",
    MODEL_DEHUMIDIFIER_LAN: f"urn:miot-spec-v2:device:dehumidifier:0000A02D:{VENDOR_TAG}-dehlan:1",
    MODEL_PURIFIER_LAN: f"urn:miot-spec-v2:device:air-purifier:0000A007:{VENDOR_TAG}-purlan:1",
    MODEL_ERV_LAN: f"urn:miot-spec-v2:device:air-fresh:0000A012:{VENDOR_TAG}-ervlan:1",
    MODEL_HUMIDIFIER_LAN: f"urn:miot-spec-v2:device:humidifier:0000A00E:{VENDOR_TAG}-humlan:1",
    MODEL_WATER_HEATER_LAN: f"urn:miot-spec-v2:device:water-heater:0000A02A:{VENDOR_TAG}-ecocute:1",
    MODEL_FRIDGE_LAN: f"urn:miot-spec-v2:device:fridge:0000A00F:{VENDOR_TAG}-frglan:1",
    MODEL_WASHER_LAN: f"urn:miot-spec-v2:device:washer:0000A01F:{VENDOR_TAG}-wshlan:1",
    MODEL_AC_CLOUD: f"urn:miot-spec-v2:device:air-conditioner:0000A004:{VENDOR_TAG}-accn:1",
    MODEL_ERV_CLOUD: f"urn:miot-spec-v2:device:air-fresh:0000A012:{VENDOR_TAG}-ervcn:1",
    MODEL_YUBA_CLOUD: f"urn:miot-spec-v2:device:bath-heater:0000A028:{VENDOR_TAG}-yubacn:1",
    MODEL_PURIFIER_CLOUD: f"urn:miot-spec-v2:device:air-purifier:0000A007:{VENDOR_TAG}-purcn:1",
    MODEL_HUMIDIFIER_CLOUD: f"urn:miot-spec-v2:device:humidifier:0000A00E:{VENDOR_TAG}-humcn:1",
    MODEL_FRIDGE_CLOUD: f"urn:miot-spec-v2:device:fridge:0000A00F:{VENDOR_TAG}-frgcn:1",
    MODEL_WASHER_CLOUD: f"urn:miot-spec-v2:device:washer:0000A01F:{VENDOR_TAG}-wshcn:1",
    MODEL_DRYER_CLOUD: f"urn:miot-spec-v2:device:dryer:0000A020:{VENDOR_TAG}-drycn:1",
    MODEL_KNOB_CLOUD: f"urn:miot-spec-v2:device:switch:0000A003:{VENDOR_TAG}-knobcn:1",
}
AC_MODES: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Cool"),
    (2, "Dry"),
    (3, "Fan"),
    (4, "Heat"),
)
_AC_MODE_NAME_TO_CODE = {
    "auto": 0, "cool": 1, "dry": 2, "fan": 3, "fan_only": 3, "heat": 4,
}
_AC_CODE_TO_NAME = {0: "auto", 1: "cool", 2: "dry", 3: "fan", 4: "heat"}
FAN_LEVELS: tuple[tuple[int, str], ...] = (
    (0, "Auto"),
    (1, "Level 1"),
    (2, "Level 2"),
    (3, "Level 3"),
    (4, "Level 4"),
    (5, "Level 5"),
    (6, "High"),
)
_FAN_NAME_TO_CODE = {
    "auto": 0, "quiet": 1, "min": 1, "level_1": 1, "low": 2, "level_2": 2,
    "medium_low": 3, "level_3": 3, "medium": 4, "level_4": 4,
    "medium_high": 5, "level_5": 5, "high": 6, "level_6": 6, "max": 6, "turbo": 6,
}
_FAN_CODE_TO_NAME = {
    0: "auto", 1: "level_1", 2: "level_2", 3: "level_3", 4: "level_4", 5: "level_5", 6: "level_6",
}
def make_did(ident: str) -> str:
    """Return canonical ``panasonic:<id>`` DID without duplicating prefix."""
    return make_prefixed_did(DID_PREFIX, ident)
def device_info(
    did: str,
    *,
    host: str = "",
    mac: str = "",
    name: str = "",
    model: str = MODEL_AC_LAN,
    transport_kind: TransportKind = TransportKind.MIIO_LAN,
    extra: Mapping[str, Any] | None = None,
) -> DeviceInfo:
    """Create a UniHome :class:`DeviceInfo` record for a Panasonic appliance."""
    clean_mac = norm_mac_colon(mac) if mac else ""
    info_extra: dict[str, Any] = {
        "platform": "panasonic",
        "local": transport_kind != TransportKind.CLOUD_HTTP,
    }
    if extra:
        info_extra.update(extra)
    return DeviceInfo(
        did=did,
        model=model,
        name=name or model,
        urn=URN_BY_MODEL.get(model, URN_BY_MODEL[MODEL_AC_LAN]),
        ip=host or None,
        mac=clean_mac or None,
        protocol="panasonic",
        extra=info_extra,
    )
def _dev_info_service(tag: str) -> dict[str, Any]:
    return {
        "iid": 1,
        "type": f"urn:miot-spec-v2:service:device-information:00007801:{tag}:1",
        "description": "Device Information",
        "properties": [],
    }
def _build_ac_spec(urn: str, desc: str) -> dict[str, Any]:
    return climate_spec_doc(
        urn=urn,
        vendor_tag=VENDOR_TAG,
        description=desc,
        modes=AC_MODES,
        fans=FAN_LEVELS,
        temp_min=16.0,
        temp_max=30.0,
        temp_step=0.5,
        extra_env_props=(
            spec_prop(2, "relative-humidity", "00000023", "float", RO, VENDOR_TAG, description="Humidity", unit="percentage", **{"value-range": [0, 100, 1]}),
            spec_prop(3, "outdoor-temperature", "00000024", "float", RO, VENDOR_TAG, description="Outdoor Temperature", unit="celsius", **{"value-range": [-40, 80, 0.5]}),
            spec_prop(4, "pm2.5-density", "00000034", "uint16", RO, VENDOR_TAG, description="PM2.5", **{"value-range": [0, 999, 1]}),
        ),
        extra_services=(
            {
                "iid": 5,
                "type": f"urn:miot-spec-v2:service:switch:0000780C:{VENDOR_TAG}:1",
                "description": "nanoeX / Eco",
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="nanoeX"),
                ],
            },
        ),
    )
def _build_fan_appliance_spec(urn: str, svc_name: str, svc_code: str, desc: str, *, with_temp: bool = False) -> dict[str, Any]:
    services: list[dict[str, Any]] = [
        _dev_info_service(VENDOR_TAG),
        {
            "iid": 2,
            "type": f"urn:miot-spec-v2:service:{svc_name}:{svc_code}:{VENDOR_TAG}:1",
            "description": desc,
            "properties": [
                spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                spec_prop(2, "fan-level", "00000016", "uint8", RW, VENDOR_TAG, description="Fan Level", **{"value-list": [{"value": v, "description": t} for v, t in FAN_LEVELS]}),
                spec_prop(3, "mode", "00000008", "uint8", RW, VENDOR_TAG, description="Mode", **{"value-range": [0, 255, 1]}),
            ],
        },
        {
            "iid": 4,
            "type": f"urn:miot-spec-v2:service:environment:0000780A:{VENDOR_TAG}:1",
            "description": "Environment",
            "properties": [
                spec_prop(1, "pm2.5-density", "00000034", "uint16", RO, VENDOR_TAG, description="PM2.5", **{"value-range": [0, 999, 1]}),
                spec_prop(2, "relative-humidity", "00000023", "float", RO, VENDOR_TAG, description="Humidity", unit="percentage", **{"value-range": [0, 100, 1]}),
                *([spec_prop(3, "temperature", "00000020", "float", RO, VENDOR_TAG, description="Temperature", unit="celsius", **{"value-range": [-40, 80, 0.5]})] if with_temp else []),
            ],
        },
    ]
    return {"type": urn, "description": desc, "services": services}
def _build_humidifier_spec(urn: str, svc_name: str, svc_code: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:{svc_name}:{svc_code}:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                    spec_prop(2, "target-humidity", "00000022", "uint8", RW, VENDOR_TAG, description="Target Humidity", unit="percentage", **{"value-range": [30, 85, 5]}),
                    spec_prop(3, "fan-level", "00000016", "uint8", RW, VENDOR_TAG, description="Fan Level", **{"value-list": [{"value": v, "description": t} for v, t in FAN_LEVELS]}),
                ],
            },
            {
                "iid": 4,
                "type": f"urn:miot-spec-v2:service:environment:0000780A:{VENDOR_TAG}:1",
                "description": "Environment",
                "properties": [
                    spec_prop(1, "relative-humidity", "00000023", "float", RO, VENDOR_TAG, description="Humidity", unit="percentage", **{"value-range": [0, 100, 1]}),
                ],
            },
        ],
    }
def _build_water_heater_spec(urn: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:water-heater:0000783E:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                    spec_prop(2, "target-temperature", "00000021", "float", RW, VENDOR_TAG, description="Target Temperature", unit="celsius", **{"value-range": [40, 90, 1]}),
                    spec_prop(3, "temperature", "00000020", "float", RO, VENDOR_TAG, description="Water Temperature", unit="celsius", **{"value-range": [0, 100, 1]}),
                    spec_prop(4, "mode", "00000008", "uint8", RW, VENDOR_TAG, description="Mode", **{"value-list": [{"value": 0, "description": "Auto"}, {"value": 1, "description": "Manual"}, {"value": 2, "description": "Stop"}]}),
                ],
            },
        ],
    }
def _build_fridge_spec(urn: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:fridge:00007819:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "target-temperature", "00000021", "float", RW, VENDOR_TAG, description="Fridge Target Temp", unit="celsius", **{"value-range": [1, 8, 1]}),
                    spec_prop(2, "freezer-target-temperature", "00001001", "float", RW, VENDOR_TAG, description="Freezer Target Temp", unit="celsius", **{"value-range": [-25, -14, 1]}),
                    spec_prop(3, "temperature", "00000020", "float", RO, VENDOR_TAG, description="Fridge Current Temp", unit="celsius", **{"value-range": [-30, 40, 1]}),
                    spec_prop(4, "freezer-temperature", "00001002", "float", RO, VENDOR_TAG, description="Freezer Current Temp", unit="celsius", **{"value-range": [-40, 20, 1]}),
                ],
            },
        ],
    }
def _build_yuba_spec(urn: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:ptc-bath-heater:0000783B:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                    spec_prop(2, "mode", "00000008", "uint8", RW, VENDOR_TAG, description="Mode", **{"value-range": [0, 255, 1]}),
                    spec_prop(3, "target-temperature", "00000021", "float", RW, VENDOR_TAG, description="Target Temperature", unit="celsius", **{"value-range": [20, 45, 1]}),
                ],
            },
            {
                "iid": 3,
                "type": f"urn:miot-spec-v2:service:light:00007802:{VENDOR_TAG}:1",
                "description": "Light",
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Light"),
                ],
            },
        ],
    }
def _build_washer_spec(urn: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:washer:00007833:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Power"),
                    spec_prop(2, "status", "00000007", "uint8", RO, VENDOR_TAG, description="Run Stage", **{"value-range": [0, 10, 1]}),
                    spec_prop(3, "left-time", "0000003C", "uint16", RO, VENDOR_TAG, description="Remaining Minutes", unit="minutes", **{"value-range": [0, 600, 1]}),
                ],
            },
        ],
    }
def _build_knob_spec(urn: str, desc: str) -> dict[str, Any]:
    return {
        "type": urn,
        "description": desc,
        "services": [
            _dev_info_service(VENDOR_TAG),
            {
                "iid": 2,
                "type": f"urn:miot-spec-v2:service:switch:0000780C:{VENDOR_TAG}:1",
                "description": desc,
                "properties": [
                    spec_prop(1, "on", "00000006", "bool", RW, VENDOR_TAG, description="Find Beep"),
                    spec_prop(2, "battery-level", "00000014", "uint8", RO, VENDOR_TAG, description="Battery", unit="percentage", **{"value-range": [0, 100, 1]}),
                ],
            },
        ],
    }
_SPEC_CACHE: dict[str, dict[str, Any]] = {}
def spec_doc_for(model: str) -> dict[str, Any]:
    """Return cached MIoT-shaped SPEC_DOC for any Panasonic model."""
    m = (model or MODEL_AC_LAN).strip()
    if m in _SPEC_CACHE:
        return _SPEC_CACHE[m]
    urn = URN_BY_MODEL.get(m, URN_BY_MODEL[MODEL_AC_LAN])
    if m in (MODEL_AC_LAN, MODEL_AC_CLOUD):
        doc = _build_ac_spec(urn, "Panasonic Air Conditioner")
    elif m == MODEL_DEHUMIDIFIER_LAN:
        doc = _build_humidifier_spec(urn, "dehumidifier", "00007841", "Panasonic Dehumidifier")
    elif m in (MODEL_HUMIDIFIER_LAN, MODEL_HUMIDIFIER_CLOUD):
        doc = _build_humidifier_spec(urn, "humidifier", "00007816", "Panasonic Humidifier")
    elif m in (MODEL_PURIFIER_LAN, MODEL_PURIFIER_CLOUD):
        doc = _build_fan_appliance_spec(urn, "air-purifier", "0000781D", "Panasonic Air Purifier")
    elif m in (MODEL_ERV_LAN, MODEL_ERV_CLOUD):
        doc = _build_fan_appliance_spec(urn, "air-fresh", "00007822", "Panasonic ERV", with_temp=True)
    elif m == MODEL_WATER_HEATER_LAN:
        doc = _build_water_heater_spec(urn, "Panasonic EcoCute Water Heater")
    elif m in (MODEL_FRIDGE_LAN, MODEL_FRIDGE_CLOUD):
        doc = _build_fridge_spec(urn, "Panasonic Refrigerator")
    elif m == MODEL_YUBA_CLOUD:
        doc = _build_yuba_spec(urn, "Panasonic Bath Heater")
    elif m in (MODEL_WASHER_LAN, MODEL_WASHER_CLOUD, MODEL_DRYER_CLOUD):
        doc = _build_washer_spec(urn, "Panasonic Laundry")
    elif m == MODEL_KNOB_CLOUD:
        doc = _build_knob_spec(urn, "Panasonic Smart Knob")
    else:
        doc = _build_ac_spec(urn, "Panasonic Appliance")
    _SPEC_CACHE[m] = doc
    return doc
def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        try:
            val = float(raw)
        except OverflowError:
            return None
        return val if math.isfinite(val) else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            val = float(text)
        except (ValueError, OverflowError):
            return None
        return val if math.isfinite(val) else None
    return None
def _safe_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    val = _safe_float(raw)
    if val is None:
        return None
    try:
        return round(val)
    except (ValueError, OverflowError):
        return None
def _safe_bool_flag(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip().lower()
        if s in ("true", "on", "yes"):
            return True
        if s in ("false", "off", "no"):
            return False
    iv = _safe_int(raw)
    return None if iv is None else (iv != 0)
def _require_int(raw: Any, label: str) -> int:
    val = _safe_int(raw)
    if val is None:
        raise ValueError(f"invalid {label}: {raw!r}")
    return val
def _require_float(raw: Any, label: str) -> float:
    val = _safe_float(raw)
    if val is None:
        raise ValueError(f"invalid {label}: {raw!r}")
    return val
def _extract_cloud_common(model: str, payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
    """Map raw Mainland China JSON payload fields into MIoT property tuples."""
    out: dict[tuple[int, int], Any] = {}
    if model == MODEL_AC_CLOUD:
        # Split AC uses runStatus 48=on/49=off; Ducted uses 1=on/0=off
        rs = payload.get("runStatus")
        if isinstance(rs, bool):
            out[(2, 1)] = rs
        else:
            rs_i = _safe_int(rs)
            if rs_i is not None:
                out[(2, 1)] = (rs_i == 48) if rs_i in (48, 49) else bool(rs_i)
        m_i = _safe_int(payload.get("runMode"))
        if m_i is not None:
            split_map = {65: 0, 66: 1, 68: 2, 69: 3, 67: 4}
            duct_map = {0: 0, 3: 1, 2: 2, 4: 4}
            if m_i in split_map:
                out[(2, 2)] = split_map[m_i]
            elif m_i in duct_map:
                out[(2, 2)] = duct_map[m_i]
        st = _safe_float(payload.get("setTemperature"))
        if st is not None:
            out[(2, 3)] = st / 2.0
        ws = _safe_int(payload.get("windSet"))
        if ws is not None:
            split_wind = {65: 0, 49: 1, 50: 2, 52: 3, 53: 4, 54: 5, 55: 6}
            duct_wind = {0: 0, 10: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}
            if ws in split_wind:
                out[(3, 1)] = split_wind[ws]
            elif ws in duct_wind:
                out[(3, 1)] = duct_wind[ws]
        for tk in ("inhaleTemperature", "insideTemperature"):
            tv = _safe_float(payload.get(tk))
            if tv is not None:
                out[(4, 1)] = tv / 2.0
                break
        ot = _safe_float(payload.get("outsideTemperature"))
        if ot is not None:
            out[(4, 3)] = ot / 2.0
        ih = _safe_float(payload.get("insideHumidity"))
        if ih is not None:
            out[(4, 2)] = ih
        nanoe = _safe_bool_flag(payload.get("nanoe"))
        if nanoe is not None:
            out[(5, 1)] = nanoe
    elif model in (MODEL_ERV_CLOUD, MODEL_PURIFIER_CLOUD):
        rs_b = _safe_bool_flag(payload.get("runSta", payload.get("runningStatus")))
        if rs_b is not None:
            out[(2, 1)] = rs_b
        av = _safe_int(payload.get("airVo", payload.get("airVolume")))
        if av is not None:
            out[(2, 2)] = max(0, min(6, av))
        rm_i = _safe_int(payload.get("runM", payload.get("runningMode")))
        if rm_i is not None:
            out[(2, 3)] = rm_i
        for pk in ("raPMC", "oaPMC", "saPMC", "PM25Cur", "pm25Quti"):
            pv = _safe_int(payload.get(pk))
            if pv is not None:
                out[(4, 1)] = pv
                break
        for hk in ("raHumC", "oaHumC", "saHumC"):
            hv = _safe_float(payload.get(hk))
            if hv is not None:
                out[(4, 2)] = hv
                break
        for tk in ("raTeC", "oaTeC", "saTeC"):
            tv = _safe_float(payload.get(tk))
            if tv is not None:
                out[(4, 3)] = tv
                break
    elif model == MODEL_HUMIDIFIER_CLOUD:
        rs_b = _safe_bool_flag(payload.get("runSta"))
        if rs_b is not None:
            out[(2, 1)] = rs_b
        hs = _safe_int(payload.get("humidSet"))
        if hs is not None:
            out[(2, 2)] = max(30, min(85, 30 + hs * 5))
        wv = _safe_int(payload.get("windVoSet"))
        if wv is not None:
            out[(2, 3)] = max(1, min(6, wv))
        rh = _safe_float(payload.get("raHumC"))
        if rh is not None:
            out[(4, 1)] = rh
    elif model == MODEL_FRIDGE_CLOUD:
        pc_set = _safe_float(payload.get("PCTempSet"))
        if pc_set is not None:
            out[(2, 1)] = pc_set
        fc_set = _safe_float(payload.get("FCTempSet"))
        if fc_set is not None:
            out[(2, 2)] = fc_set
        pc_cur = _safe_float(payload.get("PCTempCur"))
        if pc_cur is not None:
            out[(2, 3)] = pc_cur
        fc_cur = _safe_float(payload.get("FCTempCur"))
        if fc_cur is not None:
            out[(2, 4)] = fc_cur
    elif model == MODEL_YUBA_CLOUD:
        rm_i = _safe_int(payload.get("runM", payload.get("runningMode")))
        if rm_i is not None:
            out[(2, 1)] = rm_i not in (0, 32)
            out[(2, 2)] = rm_i
        wt = _safe_float(payload.get("warmTempset"))
        if wt is not None:
            out[(2, 3)] = wt
        ls = _safe_bool_flag(payload.get("lightSet"))
        if ls is not None:
            out[(3, 1)] = ls
    elif model in (MODEL_WASHER_CLOUD, MODEL_DRYER_CLOUD):
        ps = _safe_bool_flag(payload.get("powerStatus"))
        if ps is not None:
            out[(2, 1)] = ps
        else:
            rs_b = _safe_bool_flag(payload.get("runingStatus"))
            if rs_b is not None:
                out[(2, 1)] = rs_b
        st_i = _safe_int(payload.get("runingStage"))
        if st_i is not None:
            out[(2, 2)] = st_i
        rem = _safe_int(payload.get("remainTimeInMin"))
        if rem is not None:
            out[(2, 3)] = rem
    elif model == MODEL_KNOB_CLOUD:
        fs = _safe_bool_flag(payload.get("findStatus"))
        if fs is not None:
            out[(2, 1)] = fs
        el = _safe_int(payload.get("electricity"))
        if el is not None:
            out[(2, 2)] = max(0, min(100, el))
    return out
class PanasonicConverter:
    """UniHome :class:`~unihome.platforms.base.Converter` for Panasonic LAN & Cloud."""

    __slots__ = ("model", "name")

    def __init__(self, model: str = MODEL_AC_LAN) -> None:
        self.model = model
        self.name = f"panasonic:{model}"

    def decode(
        self,
        payload: Any,
        *,
        device: DeviceInfo | None = None,
    ) -> tuple[list[PropValue], list[Event]]:
        if not isinstance(payload, Mapping):
            return [], []
        model = (device.model if device is not None else "") or self.model
        src = TransportKind.CLOUD_HTTP if model.endswith(".cloud") else TransportKind.MIIO_LAN
        did = device.did if device is not None else make_did(str(payload.get("device_id") or payload.get("mac") or "unknown"))
        if model.endswith(".cloud"):
            props = _extract_cloud_common(model, payload)
        else:
            props = self._decode_lan_map(model, payload)
        return [PropValue(PropKey(did, s, p), v, source=src) for (s, p), v in props.items()], []

    def _decode_lan_map(self, model: str, payload: Mapping[str, Any]) -> dict[tuple[int, int], Any]:
        out: dict[tuple[int, int], Any] = {}
        pb = _safe_bool_flag(payload.get("power"))
        if pb is not None:
            out[(2, 1)] = pb
        if model == MODEL_AC_LAN:
            if isinstance(payload.get("mode"), str):
                mc = _AC_MODE_NAME_TO_CODE.get(payload["mode"].strip().lower())
                if mc is not None:
                    out[(2, 2)] = mc
            tt = _safe_float(payload.get("target_temp"))
            if tt is not None:
                out[(2, 3)] = tt
            if isinstance(payload.get("fan_level"), str):
                fc = _FAN_NAME_TO_CODE.get(payload["fan_level"].strip().lower())
                if fc is not None:
                    out[(3, 1)] = fc
            it = _safe_float(payload.get("indoor_temp"))
            if it is not None:
                out[(4, 1)] = it
            hm = _safe_float(payload.get("humidity"))
            if hm is not None:
                out[(4, 2)] = hm
            ot = _safe_float(payload.get("outdoor_temp"))
            if ot is not None:
                out[(4, 3)] = ot
            pm = _safe_int(payload.get("pm25"))
            if pm is not None:
                out[(4, 4)] = pm
            nb = _safe_bool_flag(payload.get("nanoe"))
            if nb is not None:
                out[(5, 1)] = nb
        elif model in (MODEL_DEHUMIDIFIER_LAN, MODEL_HUMIDIFIER_LAN):
            th = _safe_int(payload.get("target_humidity"))
            if th is not None:
                out[(2, 2)] = th
            if isinstance(payload.get("fan_level"), str):
                fc = _FAN_NAME_TO_CODE.get(payload["fan_level"].strip().lower())
                if fc is not None:
                    out[(2, 3)] = fc
            hm = _safe_float(payload.get("humidity"))
            if hm is not None:
                out[(4, 1)] = hm
        elif model in (MODEL_PURIFIER_LAN, MODEL_ERV_LAN):
            if isinstance(payload.get("fan_level"), str):
                fc = _FAN_NAME_TO_CODE.get(payload["fan_level"].strip().lower())
                if fc is not None:
                    out[(2, 2)] = fc
            pm = _safe_int(payload.get("pm25"))
            if pm is not None:
                out[(4, 1)] = pm
            if model == MODEL_ERV_LAN:
                it = _safe_float(payload.get("indoor_temp"))
                if it is not None:
                    out[(4, 3)] = it
        elif model == MODEL_WATER_HEATER_LAN:
            tt = _safe_float(payload.get("target_temp"))
            if tt is not None:
                out[(2, 2)] = tt
            wt = _safe_float(payload.get("water_temp"))
            if wt is not None:
                out[(2, 3)] = wt
            if isinstance(payload.get("mode"), str):
                wm = {"auto": 0, "manual": 1, "stop": 2}.get(payload["mode"].strip().lower())
                if wm is not None:
                    out[(2, 4)] = wm
        elif model == MODEL_FRIDGE_LAN:
            ft = _safe_float(payload.get("fridge_temp"))
            if ft is not None:
                out[(2, 3)] = ft
            fzt = _safe_float(payload.get("freezer_temp"))
            if fzt is not None:
                out[(2, 4)] = fzt
        return out

    def encode_set(
        self,
        did: str,
        values: Iterable[PropValue],
        *,
        device: DeviceInfo | None = None,
    ) -> dict[str, Any]:
        del did
        model = (device.model if device is not None else "") or self.model
        if model.endswith(".cloud"):
            return self._encode_cloud_set(model, values, subtype=str((device.extra if device else {}).get("subtype") or ""))
        changes: dict[str, Any] = {}
        for pv in values:
            key = (pv.key.siid, pv.key.piid)
            val = pv.value
            if key == (2, 1):
                changes["power"] = coerce_bool(val, strict=True)
            elif model == MODEL_AC_LAN:
                if key == (2, 2):
                    if isinstance(val, int) and not isinstance(val, bool) and val in _AC_CODE_TO_NAME:
                        changes["mode"] = _AC_CODE_TO_NAME[val]
                    else:
                        changes["mode"] = str(val).strip().lower()
                elif key == (2, 3):
                    changes["target_temp"] = _require_float(val, "target_temp")
                elif key == (3, 1):
                    if isinstance(val, int) and not isinstance(val, bool) and val in _FAN_CODE_TO_NAME:
                        changes["fan_level"] = _FAN_CODE_TO_NAME[val]
                    else:
                        changes["fan_level"] = str(val).strip().lower()
                elif key == (5, 1):
                    changes["nanoe"] = coerce_bool(val, strict=True)
            elif model in (MODEL_DEHUMIDIFIER_LAN, MODEL_HUMIDIFIER_LAN):
                if key == (2, 2):
                    changes["target_humidity"] = _require_int(val, "target_humidity")
                elif key == (2, 3):
                    changes["fan_level"] = _FAN_CODE_TO_NAME.get(val, "auto") if isinstance(val, int) and not isinstance(val, bool) else str(val)
            elif model in (MODEL_PURIFIER_LAN, MODEL_ERV_LAN):
                if key == (2, 2):
                    changes["fan_level"] = _FAN_CODE_TO_NAME.get(val, "auto") if isinstance(val, int) and not isinstance(val, bool) else str(val)
            elif model == MODEL_WATER_HEATER_LAN:
                if key == (2, 2):
                    changes["target_temp"] = _require_float(val, "target_temp")
                elif key == (2, 4):
                    changes["mode"] = {0: "auto", 1: "manual", 2: "stop"}.get(val, "auto") if isinstance(val, int) and not isinstance(val, bool) else str(val)
            elif model == MODEL_FRIDGE_LAN:
                if key == (2, 1):
                    changes["fridge_temp"] = _require_float(val, "fridge_temp")
                elif key == (2, 2):
                    changes["freezer_temp"] = _require_float(val, "freezer_temp")
        return changes

    def _encode_cloud_set(self, model: str, values: Iterable[PropValue], *, subtype: str) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        is_split = subtype == "AC_SPLIT_0900"
        for pv in values:
            key = (pv.key.siid, pv.key.piid)
            val = pv.value
            if model == MODEL_AC_CLOUD:
                if key == (2, 1):
                    on = coerce_bool(val)
                    changes["runStatus"] = (48 if on else 49) if is_split else (1 if on else 0)
                elif key == (2, 2):
                    code = _require_int(val, "mode")
                    if is_split:
                        changes["runMode"] = {0: 65, 1: 66, 2: 68, 3: 69, 4: 67}.get(code, 66)
                    else:
                        changes["runMode"] = {0: 0, 1: 3, 2: 2, 4: 4}.get(code, 3)
                elif key == (2, 3):
                    changes["setTemperature"] = round(_require_float(val, "target_temp") * 2.0)
                elif key == (3, 1):
                    code = _require_int(val, "fan_level")
                    if is_split:
                        changes["windSet"] = {0: 65, 1: 49, 2: 50, 3: 52, 4: 53, 5: 54, 6: 55}.get(code, 65)
                    else:
                        changes["windSet"] = {0: 10, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}.get(code, 10)
                elif key == (5, 1):
                    changes["nanoe"] = 1 if coerce_bool(val) else 0
            elif model in (MODEL_ERV_CLOUD, MODEL_PURIFIER_CLOUD):
                if key == (2, 1):
                    changes["runSta"] = 1 if coerce_bool(val) else 0
                elif key == (2, 2):
                    changes["airVo"] = _require_int(val, "fan_level")
                elif key == (2, 3):
                    changes["runM"] = _require_int(val, "mode")
            elif model == MODEL_HUMIDIFIER_CLOUD:
                if key == (2, 1):
                    changes["runSta"] = 1 if coerce_bool(val) else 0
                elif key == (2, 2):
                    changes["humidSet"] = max(2, min(10, round((_require_float(val, "target_humidity") - 30.0) / 5.0)))
                elif key == (2, 3):
                    changes["windVoSet"] = max(1, min(4, _require_int(val, "fan_level")))
            elif model == MODEL_FRIDGE_CLOUD:
                if key == (2, 1):
                    changes["PCTempSet"] = round(_require_float(val, "fridge_target_temp"))
                elif key == (2, 2):
                    changes["FCTempSet"] = round(_require_float(val, "freezer_target_temp"))
            elif model == MODEL_YUBA_CLOUD:
                if key == (2, 1):
                    standby = 32 if subtype == "YUBA_54BA1C" else 0
                    default_on = 37 if subtype == "YUBA_54BA1C" else 38
                    changes["runM"] = default_on if coerce_bool(val) else standby
                elif key == (2, 2):
                    changes["runM"] = _require_int(val, "mode")
                elif key == (2, 3):
                    changes["warmTempset"] = round(_require_float(val, "target_temp"))
                elif key == (3, 1):
                    changes["lightSet"] = 1 if coerce_bool(val) else 0
            elif model in (MODEL_WASHER_CLOUD, MODEL_DRYER_CLOUD):
                if key == (2, 1):
                    changes["powerStatus"] = 1 if coerce_bool(val) else 0
            elif model == MODEL_KNOB_CLOUD:
                if key == (2, 1):
                    changes["findStatus"] = 1 if coerce_bool(val) else 0
        return changes

    def encode_action(self, call: ActionCall, *, device: DeviceInfo | None = None) -> Any:
        del call, device
        raise ValueError("Panasonic device has no actions")

    def encode_get(self, did: str, keys: Iterable[PropKey], *, device: DeviceInfo | None = None) -> Any:
        del did, keys, device
        return None


CONVERTERS: dict[str, PanasonicConverter] = {
    m: PanasonicConverter(m) for m, _, _, _ in ALL_PANASONIC_MODELS
}
