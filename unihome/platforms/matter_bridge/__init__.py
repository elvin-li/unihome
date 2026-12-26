"""Google Home & Matter bridge subsystem: commissioning, mapping, and HTTP client."""

from __future__ import annotations

from typing import Any

from unihome.platforms._lan_common import expand_exports, resolve_lazy_export

_EXPORTS = expand_exports({
    ".client": ("DEFAULT_HAMH_URL", "DEFAULT_MATTERBRIDGE_URL", "BridgeEndpointProbe", "MatterBridgeClient", "MatterBridgeClientError", "detect_local_bridge_servers", "normalize_bridge_url"),
    ".commissioning": ("PairingInfo", "compute_manual_pairing_code", "encode_qr_matrix", "encode_qr_payload", "format_manual_code", "generate_pairing_info", "render_qr_svg", "validate_discriminator", "validate_passcode", "verhoeff_check_digit", "verhoeff_validate"),
    ".mapper": ("DOMAIN_TO_MATTER", "BridgeFilter", "EntitySnapshot", "MappedEndpoint", "MatterClusterSpec", "build_export_config", "build_filter_preview", "export_google_assistant_yaml", "export_hamh_bridge_config", "export_matterbridge_config", "map_entities_to_endpoints", "map_entity_to_matter"),
})

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
