"""Pure-stdlib + native Rust accelerated device classification constants and helpers.

Single source of truth for model lists, DID prefixes, and sleepy/camera/Lumi
heuristics shared across ``unihome`` transports and ``custom_components.unihome``.
Delegates hot-path predicates to ``unihome_core`` (``mesh_core::classify``) with
zero-allocation ASCII matching when loaded, falling back transparently to stdlib.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.native import NativeKernelUnavailableError, get_native_core

try:
    _NC = get_native_core()
    _N_IS_MAINS_OCCUPANCY = getattr(_NC, "is_mains_occupancy_model", None)
    _N_IS_WIFI_OVERRIDE = getattr(_NC, "is_wifi_override_model", None)
    _N_IS_LUMI_PRESENCE = getattr(_NC, "is_lumi_presence_model", None)
    _N_IS_LUMI_MOTION = getattr(_NC, "is_lumi_motion_model", None)
    _N_IS_CAMERA = getattr(_NC, "is_camera_model", None)
    _N_IS_BATTERY_P2P = getattr(_NC, "is_battery_p2p_model", None)
    _N_IS_NON_MIOT_DID = getattr(_NC, "is_non_miot_did", None)
    _N_IS_STATELESS_BLT = getattr(_NC, "is_stateless_event_or_presence_blt", None)
    _N_IS_SLEEPY_META = getattr(_NC, "is_sleepy_device_meta", None)
except NativeKernelUnavailableError:
    _N_IS_MAINS_OCCUPANCY = None
    _N_IS_WIFI_OVERRIDE = None
    _N_IS_LUMI_PRESENCE = None
    _N_IS_LUMI_MOTION = None
    _N_IS_CAMERA = None
    _N_IS_BATTERY_P2P = None
    _N_IS_NON_MIOT_DID = None
    _N_IS_STATELESS_BLT = None
    _N_IS_SLEEPY_META = None

MAINS_ACTUATOR_SERVICES: frozenset[str] = frozenset({
    "switch", "light", "outlet", "curtain", "fan", "air-conditioner",
    "thermostat", "heater", "humidifier", "dehumidifier", "air-purifier",
    "airer", "vacuum", "water-heater", "kettle", "cooker", "washer",
    "dishwasher", "oven", "microwave", "motor-controller", "valve",
})

CONTINUOUS_SENSOR_SERVICES: frozenset[str] = frozenset({
    "occupancy-sensor",
    "motion-sensor",
    "illumination",
    "temperature-humidity-sensor",
    "environment",
    "air-quality",
    "pm25",
    "co2",
})

METER_SENSOR_SERVICES: frozenset[str] = frozenset({
    "power-consumption",
})

TELEMETRY_SENSOR_PROP_NAMES: frozenset[str] = frozenset({
    "occupancy-status",
    "presence-status",
    "motion-state",
    "illumination",
    "temperature",
    "indoor-temperature",
    "outdoor-temperature",
    "ambient-temperature",
    "environment-temperature",
    "relative-humidity",
    "humidity",
    "pm1",
    "pm1-density",
    "pm2.5",
    "pm2.5-density",
    "pm10",
    "pm10-density",
    "co2",
    "co2-density",
    "co-density",
    "tvoc-density",
    "hcho-density",
    "atmospheric-pressure",
    "body-distance",
    "detection-distance",
    "target-distance",
    "electric-power",
    "power",
    "power-consumption",
    "electric-quantity",
    "voltage",
    "electric-current",
})

MAINS_OCCUPANCY_MODELS: frozenset[str] = frozenset({
    "090615.sensor_occupy.mw",
    "090615.sensor_occupy.xw",
    "ainice.sensor_occupy.rd",
    "izq.sensor_occupy.24",
    "izq.sensor_occupy.24n",
    "lemesh.sensor_occupy.s3",
    "linp.sensor_occupy.es4b",
    "linp.sensor_occupy.hb01",
    "lumi.motion.ac01",
    "lumi.sensor_occupy.acn01",
    "lumi.sensor_occupy.agl1",
    "lxun.sensor_occupy.cz01",
    "merryt.sensor_occupy.m1",
    "mipin.sensor_occupy.mc2",
    "mirsz.sensor_occupy.h01",
    "qjiang.sensor_occupy.qj",
    "rhj.sensor_occupy.l730",
    "rhj.sensor_occupy.l730a",
    "xhuan.sensor_occupy.s01",
    "xiaomi.sensor_occupy.p1",
    "yeelink.sensor_occupy.1",
    "yeelink.sensor_occupy.a",
    "zywjw.sensor_occupy.c01",
})
MAINS_OCCUPANCY_PREFIXES: tuple[str, ...] = ()

LUMI_MOTION_MODEL_PREFIXES: tuple[str, ...] = (
    "lumi.sensor_motion",
    "lumi.motion.",
)
LUMI_PRESENCE_MODELS: frozenset[str] = frozenset({"lumi.motion.ac01"})
ZIGBEE_LUMI_MODEL_PREFIXES: tuple[str, ...] = ("lumi.", "aqara.")

G2H_MODELS: frozenset[str] = frozenset({
    "lumi.camera.gwagl02",
    "lumi.camera.gwag03",
    "znsxj12lm",
})
G2H_PRO_MODELS: frozenset[str] = frozenset({
    "lumi.camera.agl001",
    "lumi.camera.gwpagl01",
    "znsxj15lm",
    "lumi.camera.g3",
    "znsxj13lm",
})
G2H_DEFAULT_MODEL: str = "lumi.camera.gwagl02"
G2H_PRO_DEFAULT_MODEL: str = "lumi.camera.agl001"
AQARA_CAMERA_HUB_MODELS: frozenset[str] = frozenset({
    "lumi.camera.gwag03",
    "lumi.camera.agl001",
    "lumi.camera.gwagl02",
    "lumi.camera.gwpagl01",
})

# Keep "blt." out of NON_MIOT_DID_PREFIXES: BLE devices are still MIoT devices.
NON_MIOT_DID_PREFIXES: tuple[str, ...] = (
    "aqara:",
    "haier:",
    "zhonghong:",
    "gree:",
    "midea:",
    "daikin:",
    "broadlink:",
    "tuya:",
    "homeconnect:",
    "tplink:",
    "shelly:",
    "yeelight:",
    "wiz:",
    "hue:",
    "xiaomi_miio:",
    "sgcc_energy:",
    "video_p2p:",
    "ai_control:",
    "aux:",
    "esphome:",
    "panasonic:",
    "sgcc:",
    "unihome:",
)

APPLIANCE_DID_PREFIXES: tuple[str, ...] = ("homeconnect:", "haier:")

CAMERA_MODEL_TOKENS: tuple[str, ...] = (
    ".camera.",
    ".cateye.",
    "doorbell",
    "wbmcn",
    "bw300",
    "bw400",
    "bw500",
)

BATTERY_P2P_MODEL_TOKENS: tuple[str, ...] = (
    ".cateye.",
    "doorbell",
    ".lock.",
    "bw300",
    "bw400",
    "bw500",
    "cs-cb",
    "cs-bc",
    "cs-db",
    "cs-dp",
)

SLEEPY_MODEL_TOKENS: tuple[str, ...] = (
    ".lock.",
    "doorbell",
    "cateye",
    "sensor_magnet",
    ".magnet",
    "sensor_motion",
    ".motion.",
    "sensor_wleak",
    "water_leak",
    "wleak",
    "sensor_smoke",
    ".smoke",
    "sensor_ht",
    "thermometer",
    "hygrometer",
)

SLEEPY_URN_TOKENS: tuple[str, ...] = (
    ":lock:",
    ":video-doorbell:",
    ":doorbell:",
    ":cateye:",
    ":magnet-sensor:",
    ":motion-sensor:",
    ":water-leak:",
    ":water-leak-sensor:",
    ":submersion-sensor:",
    ":smoke-sensor:",
    ":temperature-humidity-sensor:",
)

ZIGBEE_SLEEPY_MODELS: tuple[str, ...] = (".lock.", "doorbell", "cateye")

WIFI_OVERRIDE_MODELS: frozenset[str] = frozenset({
    "jdjz.light.grf2",
    "xiaomi.light.bar2",
    "xiaomi.light.lamp34",
})
MESH_MODEL_PREFIXES: tuple[str, ...] = (
    "linp.sensor_occupy.",
    "lemesh.",
    "yeelink.light.mbulb",
)
VRF_SLOW_SYNC_MODEL_PREFIXES: tuple[str, ...] = ("090615.aircondition.",)


def is_mains_occupancy_model(model: str | None) -> bool:
    """Return True if *model* is a known mains-powered occupancy/presence sensor."""
    if not model:
        return False
    if _N_IS_MAINS_OCCUPANCY is not None:
        return bool(_N_IS_MAINS_OCCUPANCY(str(model)))
    m = str(model).strip().lower()
    return bool(m) and (m in MAINS_OCCUPANCY_MODELS or m.startswith(MAINS_OCCUPANCY_PREFIXES))


def _match_model_exact(model: str | None, native_fn: Any, exact_set: frozenset[str]) -> bool:
    if not model:
        return False
    if native_fn is not None:
        return bool(native_fn(str(model)))
    return str(model).strip().lower() in exact_set


def _match_model_tokens(model: str | None, native_fn: Any, tokens: tuple[str, ...]) -> bool:
    if not model:
        return False
    if native_fn is not None:
        return bool(native_fn(str(model)))
    m = str(model).strip().lower()
    return bool(m) and any(tok in m for tok in tokens)


def is_wifi_override_model(model: str | None) -> bool:
    """Return True for dual-radio Wi-Fi models that must never be steered via BLE Mesh."""
    return _match_model_exact(model, _N_IS_WIFI_OVERRIDE, WIFI_OVERRIDE_MODELS)


def is_lumi_motion_model(model: str | None) -> bool:
    """True for Xiaomi/Aqara Zigbee PIR motion sensors affected by stuck-True MIoT 2.1 (ha_xiaomi_home #1167)."""
    if not model:
        return False
    if _N_IS_LUMI_MOTION is not None:
        return bool(_N_IS_LUMI_MOTION(str(model)))
    m = str(model).strip().lower()
    if not m or m in LUMI_PRESENCE_MODELS:
        return False
    return m.startswith(LUMI_MOTION_MODEL_PREFIXES)


def is_lumi_presence_model(model: str | None) -> bool:
    """Return True for Aqara/Lumi mmWave presence models (not PIR motion sensors)."""
    return _match_model_exact(model, _N_IS_LUMI_PRESENCE, LUMI_PRESENCE_MODELS)


def is_zigbee_or_lumi_device(
    model: str | None = "",
    protocol: str | None = "",
    did: str | None = "",
) -> bool:
    """Return True if a device identifies as Zigbee or Lumi/Aqara."""
    if (protocol or "").strip().lower() == "zigbee":
        return True
    m = (model or "").strip().lower()
    if m.startswith(ZIGBEE_LUMI_MODEL_PREFIXES):
        return True
    d = (did or "").strip().lower()
    return d.startswith("lumi.")


def is_non_miot_did(did: str | None) -> bool:
    """Return True if *did* uses a non-MIoT ecosystem/driver prefix."""
    if not did:
        return False
    if _N_IS_NON_MIOT_DID is not None:
        return bool(_N_IS_NON_MIOT_DID(str(did)))
    d = str(did).strip().lower()
    return bool(d) and d.startswith(NON_MIOT_DID_PREFIXES)


def is_camera_model(model: str | None) -> bool:
    """Return True if *model* matches known camera/cateye/doorbell tokens."""
    return _match_model_tokens(model, _N_IS_CAMERA, CAMERA_MODEL_TOKENS)


def is_battery_p2p_model(model: str | None) -> bool:
    """Return True if *model* matches known battery-powered P2P camera/lock tokens."""
    return _match_model_tokens(model, _N_IS_BATTERY_P2P, BATTERY_P2P_MODEL_TOKENS)


def is_stateless_event_or_presence_blt(
    did: str | None,
    model: str | None = "",
    urn: str | None = "",
) -> bool:
    """Return True for stateless/presence BLE ``blt.*`` models whose cloud ``isOnline`` lags."""
    d = str(did or "")
    if not d.startswith("blt."):
        return False
    if _N_IS_STATELESS_BLT is not None:
        return bool(_N_IS_STATELESS_BLT(d, str(model or ""), str(urn or "")))
    m = str(model or "").strip().lower()
    if any(t in m for t in (".remote.", ".button.", ".knob.", ".sensor_occupy.", ".sensor_motion.", ".motion.", ".lock.", ".ks1bp")):
        return True
    u = str(urn or "").strip().lower()
    return any(t in u for t in (":occupancy-sensor:", ":motion-sensor:", ":remote-control:", ":switch-sensor:", ":lock:"))


_ZIGBEE_SLEEPY_URNS: tuple[str, ...] = (":lock:", ":video-doorbell:", ":doorbell:", ":cateye:")


def is_sleepy_device_info(info: Any) -> bool:
    """Return True for sleepy/battery-powered devices based on device metadata alone."""
    if info is None:
        return False
    did = str(getattr(info, "did", "") or "")
    if did.startswith("blt."):
        return True
    extra = getattr(info, "extra", None)
    extra_sleepy = bool(
        isinstance(extra, Mapping)
        and (extra.get("sleepy") or extra.get("battery_powered") or extra.get("passive"))
    )
    if extra_sleepy:
        return True
    model = str(getattr(info, "model", "") or "")
    proto = str(getattr(info, "protocol", "") or "")
    urn = str(getattr(info, "urn", "") or "")
    if _N_IS_SLEEPY_META is not None:
        return bool(_N_IS_SLEEPY_META(did, model, proto, urn, False))
    m = model.strip().lower()
    if is_mains_occupancy_model(m):
        return False
    p = proto.strip().lower()
    if p in ("ble", "bt"):
        return True
    u = urn.strip().lower()
    if p == "zigbee":
        return (
            m.startswith("lock.")
            or any(tok in m for tok in ZIGBEE_SLEEPY_MODELS)
            or any(tok in u for tok in _ZIGBEE_SLEEPY_URNS)
        )
    if (
        m.startswith("lock.")
        or any(tok in m for tok in SLEEPY_MODEL_TOKENS)
        or any(tok in m for tok in BATTERY_P2P_MODEL_TOKENS)
    ):
        return True
    return any(tok in u for tok in SLEEPY_URN_TOKENS)


def spec_has_battery(spec: Any) -> bool:
    """Return True when a MIoT spec declares a battery service or battery-level property."""
    if spec is None:
        return False
    services = getattr(spec, "services", None)
    if isinstance(services, Mapping):
        for svc in services.values():
            sname = str(getattr(svc, "name", "") or "").strip().lower()
            if sname in ("battery", "single-use-battery"):
                return True
    iter_props = getattr(spec, "iter_props", None)
    if callable(iter_props):
        for p in iter_props():
            pname = str(getattr(getattr(p, "urn", None), "name", "") or getattr(p, "name", "") or "").strip().lower()
            if pname in ("battery-level", "ble-battery-level"):
                return True
    return False


_BATTERY_ONLY_MESH_TOKENS: tuple[str, ...] = (
    ".lock.",
    ".remote.",
    ".button.",
    ".knob.",
    "doorbell",
    "cateye",
    "sensor_magnet",
    ".magnet",
    "sensor_wleak",
    "water_leak",
    "wleak",
    "sensor_smoke",
)
_BATTERY_OCCUPANCY_MODELS: frozenset[str] = frozenset({
    "linp.sensor_occupy.es1",
    "linp.sensor_occupy.es2",
    "linp.sensor_occupy.es3",
})
_CATALOG_MAINS_MESH_CACHE: dict[str, bool] = {}


def is_mains_mesh_spec(spec: Any, model: str | None = "") -> bool:
    """Return True when *spec* describes an AC mains-powered BLE Mesh actuator or continuous sensor."""
    model_low = str(model or "").strip().lower()
    if is_mains_occupancy_model(model_low):
        return True
    if (
        model_low in _BATTERY_OCCUPANCY_MODELS
        or model_low.startswith("lock.")
        or any(tok in model_low for tok in _BATTERY_ONLY_MESH_TOKENS)
    ):
        return False
    if spec is None or spec_has_battery(spec):
        return False
    services = getattr(spec, "services", None)
    if not isinstance(services, Mapping):
        return False
    svc_names = {str(getattr(svc, "name", "") or "").strip().lower() for svc in services.values()}
    return bool(svc_names & (MAINS_ACTUATOR_SERVICES | CONTINUOUS_SENSOR_SERVICES | METER_SENSOR_SERVICES))


def is_catalog_mains_mesh_model(model: str | None, *, allow_io: bool = False) -> bool:
    """Return True when *model* is proven mains-powered by ``MAINS_OCCUPANCY_MODELS`` or bundled BLE templates."""
    if not model:
        return False
    m = str(model).strip().lower()
    if not m:
        return False
    cached = _CATALOG_MAINS_MESH_CACHE.get(m)
    if cached is not None:
        return cached
    if is_mains_occupancy_model(m):
        _CATALOG_MAINS_MESH_CACHE[m] = True
        return True
    if (
        m in _BATTERY_OCCUPANCY_MODELS
        or m.startswith("lock.")
        or any(tok in m for tok in _BATTERY_ONLY_MESH_TOKENS)
    ):
        _CATALOG_MAINS_MESH_CACHE[m] = False
        return False
    from unihome.core.customizes.catalog import bundled_model_urn
    from unihome.core.customizes.remote_catalog import (
        _load_bundled_ble_templates_cached,
        load_bundled_ble_templates,
    )

    urn = bundled_model_urn(m)
    if not urn:
        _CATALOG_MAINS_MESH_CACHE[m] = False
        return False
    if not allow_io and _load_bundled_ble_templates_cached.cache_info().currsize == 0:
        import asyncio

        try:
            asyncio.get_running_loop()
            return False
        except RuntimeError:
            pass
    tpl = load_bundled_ble_templates().get(urn)
    if not isinstance(tpl, Mapping):
        if len(_CATALOG_MAINS_MESH_CACHE) >= 1024:
            _CATALOG_MAINS_MESH_CACHE.clear()
        _CATALOG_MAINS_MESH_CACHE[m] = False
        return False
    svc_names: set[str] = set()
    is_battery = False
    for raw_svc in tpl.get("s") or ():
        if not isinstance(raw_svc, Mapping):
            continue
        raw_st = str(raw_svc.get("t") or "").strip().lower()
        st = raw_st.split(":")[3] if raw_st.startswith("urn:") and raw_st.count(":") >= 3 else raw_st
        if st in ("battery", "single-use-battery"):
            is_battery = True
            break
        svc_names.add(st)
        for raw_p in raw_svc.get("p") or ():
            if not isinstance(raw_p, Mapping):
                continue
            raw_pt = str(raw_p.get("t") or "").strip().lower()
            pt = raw_pt.split(":")[3] if raw_pt.startswith("urn:") and raw_pt.count(":") >= 3 else raw_pt
            if pt in ("battery-level", "ble-battery-level"):
                is_battery = True
                break
        if is_battery:
            break
    res = (not is_battery) and bool(
        svc_names & (MAINS_ACTUATOR_SERVICES | CONTINUOUS_SENSOR_SERVICES | METER_SENSOR_SERVICES)
    )
    if len(_CATALOG_MAINS_MESH_CACHE) >= 1024:
        _CATALOG_MAINS_MESH_CACHE.clear()
    _CATALOG_MAINS_MESH_CACHE[m] = res
    return res


def is_mains_mesh_device(info: Any, spec: Any = None) -> bool:
    """Return True for AC mains-powered BLE Mesh devices (actuators and mains sensors) derived from protocol + spec."""
    if info is None:
        return False
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    if proto not in ("mesh", "ble_mesh"):
        return False
    extra = getattr(info, "extra", None)
    if isinstance(extra, Mapping) and (extra.get("sleepy") or extra.get("battery_powered") or extra.get("passive")):
        return False
    model_low = str(getattr(info, "model", "") or "").strip().lower()
    if is_mains_mesh_spec(spec, model_low):
        return True
    return spec is None and is_catalog_mains_mesh_model(model_low)


def extract_telemetry_sensor_keys(
    did: str,
    spec: Any,
    allowed_keys: Any = None,
) -> list[Any]:
    """Return readable PropKeys on *spec* representing continuous environmental, occupancy, or metering sensors."""
    if spec is None or not did:
        return []
    services = getattr(spec, "services", None)
    if not isinstance(services, Mapping):
        return []
    from unihome.core.types import PropKey

    allowed_pairs: set[tuple[int, int]] | None = None
    if allowed_keys is not None:
        allowed_pairs = {(int(k.siid), int(k.piid)) for k in allowed_keys}
    out: list[Any] = []
    for svc in services.values():
        sname = str(getattr(svc, "name", "") or "").strip().lower()
        in_sens_svc = sname in CONTINUOUS_SENSOR_SERVICES or sname in METER_SENSOR_SERVICES
        props = getattr(svc, "properties", None)
        if not isinstance(props, Mapping):
            continue
        for p in props.values():
            if not getattr(p, "readable", False):
                continue
            pair = (int(p.siid), int(p.piid))
            if allowed_pairs is not None and pair not in allowed_pairs:
                continue
            pname = str(getattr(getattr(p, "urn", None), "name", "") or getattr(p, "name", "") or "").strip().lower()
            if pname in TELEMETRY_SENSOR_PROP_NAMES or (in_sens_svc and not getattr(p, "writable", False)):
                out.append(PropKey(did, pair[0], pair[1]))
    return out


def is_sleepy_wifi_device_info(info: Any) -> bool:
    """Return True for sleepy/battery-powered Wi-Fi (non-BLE/Mesh/Zigbee) devices."""
    if not is_sleepy_device_info(info):
        return False
    did = str(getattr(info, "did", "") or "")
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    return not did.startswith("blt.") and proto not in ("ble", "bt", "mesh", "zigbee")


__all__ = [
    "APPLIANCE_DID_PREFIXES",
    "AQARA_CAMERA_HUB_MODELS",
    "BATTERY_P2P_MODEL_TOKENS",
    "CAMERA_MODEL_TOKENS",
    "CONTINUOUS_SENSOR_SERVICES",
    "G2H_DEFAULT_MODEL",
    "G2H_MODELS",
    "G2H_PRO_DEFAULT_MODEL",
    "G2H_PRO_MODELS",
    "LUMI_MOTION_MODEL_PREFIXES",
    "LUMI_PRESENCE_MODELS",
    "MAINS_ACTUATOR_SERVICES",
    "MAINS_OCCUPANCY_MODELS",
    "MAINS_OCCUPANCY_PREFIXES",
    "MESH_MODEL_PREFIXES",
    "METER_SENSOR_SERVICES",
    "NON_MIOT_DID_PREFIXES",
    "SLEEPY_MODEL_TOKENS",
    "SLEEPY_URN_TOKENS",
    "TELEMETRY_SENSOR_PROP_NAMES",
    "VRF_SLOW_SYNC_MODEL_PREFIXES",
    "WIFI_OVERRIDE_MODELS",
    "ZIGBEE_LUMI_MODEL_PREFIXES",
    "ZIGBEE_SLEEPY_MODELS",
    "extract_telemetry_sensor_keys",
    "is_battery_p2p_model",
    "is_camera_model",
    "is_catalog_mains_mesh_model",
    "is_lumi_motion_model",
    "is_lumi_presence_model",
    "is_mains_mesh_device",
    "is_mains_mesh_spec",
    "is_mains_occupancy_model",
    "is_non_miot_did",
    "is_sleepy_device_info",
    "is_sleepy_wifi_device_info",
    "is_stateless_event_or_presence_blt",
    "is_wifi_override_model",
    "is_zigbee_or_lumi_device",
    "spec_has_battery",
]
