"""BLE lane: MiBeacon, BTHome v1/v2, and Mesh decoding plus the advertisement adapter."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .adapter import (
        BleAdapter,
        BleKeyInfo,
        BleSettings,
        CachedKeyProvider,
        KeyProvider,
        MeshNode,
    )
    from .bthome import (
        BTHOME_V1_ENC_UUID16,
        BTHOME_V1_UUID16,
        BTHOME_V2_UUID16,
        BTHomeError,
        BTHomeFrame,
        BTHomeMeasurement,
        bthome_to_updates,
        parse_bthome,
    )
    from .passive import (
        PassiveBleFrame,
        decode_atc_pvvx,
        decode_passive_adv,
        decode_qingping,
        decode_switchbot,
    )
    from .sources import BleakSource, HaBluetoothSource, SourceUnavailable, has_bleak

__all__ = [
    "BTHOME_V1_ENC_UUID16",
    "BTHOME_V1_UUID16",
    "BTHOME_V2_UUID16",
    "BTHomeError",
    "BTHomeFrame",
    "BTHomeMeasurement",
    "BleAdapter",
    "BleKeyInfo",
    "BleSettings",
    "BleakSource",
    "CachedKeyProvider",
    "HaBluetoothSource",
    "KeyProvider",
    "MeshNode",
    "PassiveBleFrame",
    "SourceUnavailable",
    "bthome_to_updates",
    "decode_atc_pvvx",
    "decode_passive_adv",
    "decode_qingping",
    "decode_switchbot",
    "has_bleak",
    "parse_bthome",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BleAdapter": (".adapter", "BleAdapter"),
    "BleKeyInfo": (".adapter", "BleKeyInfo"),
    "BleSettings": (".adapter", "BleSettings"),
    "CachedKeyProvider": (".adapter", "CachedKeyProvider"),
    "KeyProvider": (".adapter", "KeyProvider"),
    "MeshNode": (".adapter", "MeshNode"),
    "BTHOME_V1_ENC_UUID16": (".bthome", "BTHOME_V1_ENC_UUID16"),
    "BTHOME_V1_UUID16": (".bthome", "BTHOME_V1_UUID16"),
    "BTHOME_V2_UUID16": (".bthome", "BTHOME_V2_UUID16"),
    "BTHomeError": (".bthome", "BTHomeError"),
    "BTHomeFrame": (".bthome", "BTHomeFrame"),
    "BTHomeMeasurement": (".bthome", "BTHomeMeasurement"),
    "bthome_to_updates": (".bthome", "bthome_to_updates"),
    "parse_bthome": (".bthome", "parse_bthome"),
    "BleakSource": (".sources", "BleakSource"),
    "HaBluetoothSource": (".sources", "HaBluetoothSource"),
    "SourceUnavailable": (".sources", "SourceUnavailable"),
    "has_bleak": (".sources", "has_bleak"),
    "PassiveBleFrame": (".passive", "PassiveBleFrame"),
    "decode_atc_pvvx": (".passive", "decode_atc_pvvx"),
    "decode_passive_adv": (".passive", "decode_passive_adv"),
    "decode_qingping": (".passive", "decode_qingping"),
    "decode_switchbot": (".passive", "decode_switchbot"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    if mod_name == ".adapter":
        from . import adapter as mod
    elif mod_name == ".bthome":
        from . import bthome as mod
    elif mod_name == ".passive":
        from . import passive as mod
    else:
        from . import sources as mod
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
