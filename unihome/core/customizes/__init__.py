"""Per-model customizations ported from hass-xiaomi-miot (Apache-2.0, see third_party/miot/NOTICE.md).

* :func:`build_entities_for_model`  core entity builder plus the per-model data
* :func:`device_hints`              polling / batching / cloud hints for transports
* :func:`converter_for`             value converters for climate, fan, cover, vacuum, ...
* :func:`load_customizes`           the shipped data, optionally with user overrides
"""
from unihome.core.customizes.apply import Report, build_entities_for_model, resolve_overrides
from unihome.core.customizes.converters import (
    Call,
    CameraInfo,
    ClimateConverter,
    Converter,
    CoverConverter,
    FanConverter,
    HumidifierConverter,
    MediaPlayerConverter,
    PurifierSummary,
    VacuumConverter,
    Write,
    camera_info,
    converter_for,
    water_purifier_summary,
)
from unihome.core.customizes.hints import DeviceHints, PollChunk, device_hints
from unihome.core.customizes.store import Customizes, load_customizes

__all__ = [
    "Call", "CameraInfo", "ClimateConverter", "Converter", "CoverConverter", "Customizes",
    "DeviceHints", "FanConverter", "HumidifierConverter", "MediaPlayerConverter", "PollChunk",
    "PurifierSummary", "Report", "VacuumConverter", "Write", "build_entities_for_model",
    "camera_info", "converter_for", "device_hints", "load_customizes", "resolve_overrides",
    "water_purifier_summary",
]
