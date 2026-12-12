"""Google Home & Matter bridge subsystem: commissioning, mapping, and HTTP client."""

from __future__ import annotations

from typing import Any

from unihome.platforms._lan_common import expand_exports

_EXPORTS = expand_exports({
    ".client": ("DEFAULT_HAMH_URL", "DEFAULT_MATTERBRIDGE_URL", "BridgeEndpointProbe", "MatterBridgeClient", "MatterBridgeClientError", "detect_local_bridge_servers", "normalize_bridge_url"),
    ".commissioning": ("PairingInfo", "compute_manual_pairing_code", "encode_qr_matrix", "encode_qr_payload", "format_manual_code", "generate_pairing_info", "render_qr_svg", "validate_discriminator", "validate_passcode", "verhoeff_check_digit", "verhoeff_validate"),
    ".mapper": ("DOMAIN_TO_MATTER", "BridgeFilter", "EntitySnapshot", "MappedEndpoint", "MatterClusterSpec", "build_export_config", "build_filter_preview", "export_google_assistant_yaml", "export_hamh_bridge_config", "export_matterbridge_config", "map_entities_to_endpoints", "map_entity_to_matter"),
})

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    sub = target[0]
    if sub == ".client":
        from . import client as mod
    elif sub == ".commissioning":
        from . import commissioning as mod
    elif sub == ".mapper":
        from . import mapper as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    val = getattr(mod, target[1])
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
