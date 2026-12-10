"""Per-model customizations ported from hass-xiaomi-miot (Apache-2.0, see third_party/miot/NOTICE.md).

* :func:`build_entities_for_model`  core entity builder plus the per-model data
* :func:`device_hints`              polling / batching / cloud hints for transports
* :func:`converter_for`             value converters for climate, fan, cover, vacuum, ...
* :func:`load_customizes`           the shipped data, optionally with user overrides
"""
from __future__ import annotations

import importlib
import sys
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "Report": ("unihome.core.customizes.apply", "Report"),
    "build_entities_for_model": ("unihome.core.customizes.apply", "build_entities_for_model"),
    "resolve_overrides": ("unihome.core.customizes.apply", "resolve_overrides"),
    "Call": ("unihome.core.customizes.converters", "Call"),
    "CameraInfo": ("unihome.core.customizes.converters", "CameraInfo"),
    "ClimateConverter": ("unihome.core.customizes.converters", "ClimateConverter"),
    "Converter": ("unihome.core.customizes.converters", "Converter"),
    "CoverConverter": ("unihome.core.customizes.converters", "CoverConverter"),
    "FanConverter": ("unihome.core.customizes.converters", "FanConverter"),
    "HumidifierConverter": ("unihome.core.customizes.converters", "HumidifierConverter"),
    "MediaPlayerConverter": ("unihome.core.customizes.converters", "MediaPlayerConverter"),
    "PurifierSummary": ("unihome.core.customizes.converters", "PurifierSummary"),
    "VacuumConverter": ("unihome.core.customizes.converters", "VacuumConverter"),
    "Write": ("unihome.core.customizes.converters", "Write"),
    "camera_info": ("unihome.core.customizes.converters", "camera_info"),
    "converter_for": ("unihome.core.customizes.converters", "converter_for"),
    "water_purifier_summary": ("unihome.core.customizes.converters", "water_purifier_summary"),
    "DeviceHints": ("unihome.core.customizes.hints", "DeviceHints"),
    "PollChunk": ("unihome.core.customizes.hints", "PollChunk"),
    "device_hints": ("unihome.core.customizes.hints", "device_hints"),
    "Customizes": ("unihome.core.customizes.store", "Customizes"),
    "load_customizes": ("unihome.core.customizes.store", "load_customizes"),
}

__all__ = [
    "Call", "CameraInfo", "ClimateConverter", "Converter", "CoverConverter", "Customizes",
    "DeviceHints", "FanConverter", "HumidifierConverter", "MediaPlayerConverter", "PollChunk",
    "PurifierSummary", "Report", "VacuumConverter", "Write", "build_entities_for_model",
    "camera_info", "converter_for", "device_hints", "load_customizes", "resolve_overrides",
    "water_purifier_summary",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    modname, attr = target
    mod = sys.modules.get(modname)
    if mod is None:
        mod = importlib.import_module(modname)
    val = getattr(mod, attr)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
