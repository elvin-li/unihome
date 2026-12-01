"""Platform plugins: new device ecosystems plug in here without touching core.

See :mod:`.base` for the API, :mod:`.registry` for loading and :mod:`.builder` for
turning ``options["platforms"]`` into transports.
"""
from __future__ import annotations

from .base import (
    Converter,
    DeviceCatalog,
    DeviceModel,
    DiscoveredHub,
    Discovery,
    DiscoveryContext,
    Platform,
    ServiceInfo,
    TransportSpec,
)
from .builder import BuildReport, BuiltTransport, build_platform_transports
from .registry import (
    BUILTIN_PLATFORMS,
    ENTRY_POINT_GROUP,
    PlatformError,
    PlatformRegistry,
    default_registry,
)

__all__ = [
    "BUILTIN_PLATFORMS",
    "ENTRY_POINT_GROUP",
    "BuildReport",
    "BuiltTransport",
    "Converter",
    "DeviceCatalog",
    "DeviceModel",
    "DiscoveredHub",
    "Discovery",
    "DiscoveryContext",
    "Platform",
    "PlatformError",
    "PlatformRegistry",
    "ServiceInfo",
    "TransportSpec",
    "build_platform_transports",
    "default_registry",
]
