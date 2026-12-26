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


def is_wifi_override_model(model: str | None) -> bool:
    """Return True for dual-radio Wi-Fi models that must never be steered via BLE Mesh."""
    if not model:
        return False
    if _N_IS_WIFI_OVERRIDE is not None:
        return bool(_N_IS_WIFI_OVERRIDE(str(model)))
    return str(model).strip().lower() in WIFI_OVERRIDE_MODELS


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
    if not model:
        return False
    if _N_IS_LUMI_PRESENCE is not None:
        return bool(_N_IS_LUMI_PRESENCE(str(model)))
    return str(model).strip().lower() in LUMI_PRESENCE_MODELS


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
    if not model:
        return False
    if _N_IS_CAMERA is not None:
        return bool(_N_IS_CAMERA(str(model)))
    m = str(model).strip().lower()
    return bool(m) and any(tok in m for tok in CAMERA_MODEL_TOKENS)


def is_battery_p2p_model(model: str | None) -> bool:
    """Return True if *model* matches known battery-powered P2P camera/lock tokens."""
    if not model:
        return False
    if _N_IS_BATTERY_P2P is not None:
        return bool(_N_IS_BATTERY_P2P(str(model)))
    m = str(model).strip().lower()
    return bool(m) and any(tok in m for tok in BATTERY_P2P_MODEL_TOKENS)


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
    "NON_MIOT_DID_PREFIXES",
    "SLEEPY_MODEL_TOKENS",
    "SLEEPY_URN_TOKENS",
    "VRF_SLOW_SYNC_MODEL_PREFIXES",
    "WIFI_OVERRIDE_MODELS",
    "ZIGBEE_LUMI_MODEL_PREFIXES",
    "ZIGBEE_SLEEPY_MODELS",
    "is_battery_p2p_model",
    "is_camera_model",
    "is_lumi_motion_model",
    "is_lumi_presence_model",
    "is_mains_occupancy_model",
    "is_non_miot_did",
    "is_sleepy_device_info",
    "is_sleepy_wifi_device_info",
    "is_stateless_event_or_presence_blt",
    "is_wifi_override_model",
    "is_zigbee_or_lumi_device",
]
