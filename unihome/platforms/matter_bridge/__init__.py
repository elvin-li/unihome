"""Google Home & Matter bridge subsystem: commissioning, mapping, and HTTP client."""

from __future__ import annotations

from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_HAMH_URL": (".client", "DEFAULT_HAMH_URL"),
    "DEFAULT_MATTERBRIDGE_URL": (".client", "DEFAULT_MATTERBRIDGE_URL"),
    "BridgeEndpointProbe": (".client", "BridgeEndpointProbe"),
    "MatterBridgeClient": (".client", "MatterBridgeClient"),
    "MatterBridgeClientError": (".client", "MatterBridgeClientError"),
    "detect_local_bridge_servers": (".client", "detect_local_bridge_servers"),
    "normalize_bridge_url": (".client", "normalize_bridge_url"),
    "PairingInfo": (".commissioning", "PairingInfo"),
    "compute_manual_pairing_code": (".commissioning", "compute_manual_pairing_code"),
    "encode_qr_matrix": (".commissioning", "encode_qr_matrix"),
    "encode_qr_payload": (".commissioning", "encode_qr_payload"),
    "format_manual_code": (".commissioning", "format_manual_code"),
    "generate_pairing_info": (".commissioning", "generate_pairing_info"),
    "render_qr_svg": (".commissioning", "render_qr_svg"),
    "validate_discriminator": (".commissioning", "validate_discriminator"),
    "validate_passcode": (".commissioning", "validate_passcode"),
    "verhoeff_check_digit": (".commissioning", "verhoeff_check_digit"),
    "verhoeff_validate": (".commissioning", "verhoeff_validate"),
    "DOMAIN_TO_MATTER": (".mapper", "DOMAIN_TO_MATTER"),
    "BridgeFilter": (".mapper", "BridgeFilter"),
    "EntitySnapshot": (".mapper", "EntitySnapshot"),
    "MappedEndpoint": (".mapper", "MappedEndpoint"),
    "MatterClusterSpec": (".mapper", "MatterClusterSpec"),
    "build_export_config": (".mapper", "build_export_config"),
    "build_filter_preview": (".mapper", "build_filter_preview"),
    "export_google_assistant_yaml": (".mapper", "export_google_assistant_yaml"),
    "export_hamh_bridge_config": (".mapper", "export_hamh_bridge_config"),
    "export_matterbridge_config": (".mapper", "export_matterbridge_config"),
    "map_entities_to_endpoints": (".mapper", "map_entities_to_endpoints"),
    "map_entity_to_matter": (".mapper", "map_entity_to_matter"),
}

__all__ = [
    "BridgeEndpointProbe",
    "BridgeFilter",
    "DEFAULT_HAMH_URL",
    "DEFAULT_MATTERBRIDGE_URL",
    "DOMAIN_TO_MATTER",
    "EntitySnapshot",
    "MappedEndpoint",
    "MatterBridgeClient",
    "MatterBridgeClientError",
    "MatterClusterSpec",
    "PairingInfo",
    "build_export_config",
    "build_filter_preview",
    "compute_manual_pairing_code",
    "detect_local_bridge_servers",
    "encode_qr_matrix",
    "encode_qr_payload",
    "export_google_assistant_yaml",
    "export_hamh_bridge_config",
    "export_matterbridge_config",
    "format_manual_code",
    "generate_pairing_info",
    "map_entities_to_endpoints",
    "map_entity_to_matter",
    "normalize_bridge_url",
    "render_qr_svg",
    "validate_discriminator",
    "validate_passcode",
    "verhoeff_check_digit",
    "verhoeff_validate",
]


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
