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
    from .mesh_provision import (
        BleakGattSession,
        EspHomeGattSession,
        MibleRdtChannel,
        ProvisionResult,
        RDT_ACK_SINGLE,
        RDT_CMD_SINGLE,
        RDT_TYPE_DEV_SIGN,
        RDT_TYPE_SERVER_SIGN,
        RouterMiioCloudRpc,
        async_provision_mesh_secure,
        b64url_decode,
        b64url_encode,
        compose_provision_tlv,
        compute_provision_auth,
        decrypt_provision_data,
        derive_device_key,
        encrypt_provision_data,
        pack_model_bind_list,
        parse_provision_tlv,
        select_best_esphome_proxies,
        split_dev_mesh_pub,
    )
    from .passive import (
        PassiveBleFrame,
        decode_atc_pvvx,
        decode_passive_adv,
        decode_qingping,
        decode_switchbot,
    )
    from .router_ssh_proxy import (
        RouterBleProbe,
        RouterBleProxyClient,
        RouterBleProxyConfig,
        RouterBleProxyManager,
        TapFrameReader,
        parse_hci_le_adv_reports,
        probe_router_ble_ssh,
        restore_router_ble_ssh,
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
    "BleakGattSession",
    "BleakSource",
    "CachedKeyProvider",
    "EspHomeGattSession",
    "HaBluetoothSource",
    "KeyProvider",
    "MeshNode",
    "MibleRdtChannel",
    "PassiveBleFrame",
    "RDT_ACK_SINGLE",
    "RDT_CMD_SINGLE",
    "RDT_TYPE_DEV_SIGN",
    "RDT_TYPE_SERVER_SIGN",
    "ProvisionResult",
    "RouterBleProbe",
    "RouterBleProxyClient",
    "RouterBleProxyConfig",
    "RouterBleProxyManager",
    "RouterMiioCloudRpc",
    "SourceUnavailable",
    "TapFrameReader",
    "async_provision_mesh_secure",
    "b64url_decode",
    "b64url_encode",
    "bthome_to_updates",
    "compose_provision_tlv",
    "compute_provision_auth",
    "decode_atc_pvvx",
    "decode_passive_adv",
    "decode_qingping",
    "decode_switchbot",
    "decrypt_provision_data",
    "derive_device_key",
    "encrypt_provision_data",
    "has_bleak",
    "pack_model_bind_list",
    "parse_bthome",
    "parse_hci_le_adv_reports",
    "parse_provision_tlv",
    "probe_router_ble_ssh",
    "restore_router_ble_ssh",
    "select_best_esphome_proxies",
    "split_dev_mesh_pub",
]

from unihome.core._lazy import expand_exports, resolve_lazy_export

_LAZY_EXPORTS = expand_exports({
    ".adapter": ("BleAdapter", "BleKeyInfo", "BleSettings", "CachedKeyProvider", "KeyProvider", "MeshNode"),
    ".bthome": (
        "BTHOME_V1_ENC_UUID16",
        "BTHOME_V1_UUID16",
        "BTHOME_V2_UUID16",
        "BTHomeError",
        "BTHomeFrame",
        "BTHomeMeasurement",
        "bthome_to_updates",
        "parse_bthome",
    ),
    ".sources": ("BleakSource", "HaBluetoothSource", "SourceUnavailable", "has_bleak"),
    ".passive": ("PassiveBleFrame", "decode_atc_pvvx", "decode_passive_adv", "decode_qingping", "decode_switchbot"),
    ".router_ssh_proxy": (
        "RouterBleProbe",
        "RouterBleProxyClient",
        "RouterBleProxyConfig",
        "RouterBleProxyManager",
        "TapFrameReader",
        "parse_hci_le_adv_reports",
        "probe_router_ble_ssh",
        "restore_router_ble_ssh",
    ),
    ".mesh_provision": (
        "BleakGattSession",
        "EspHomeGattSession",
        "MibleRdtChannel",
        "ProvisionResult",
        "RouterMiioCloudRpc",
        "RDT_ACK_SINGLE",
        "RDT_CMD_SINGLE",
        "RDT_TYPE_DEV_SIGN",
        "RDT_TYPE_SERVER_SIGN",
        "async_provision_mesh_secure",
        "b64url_decode",
        "b64url_encode",
        "compose_provision_tlv",
        "compute_provision_auth",
        "decrypt_provision_data",
        "derive_device_key",
        "encrypt_provision_data",
        "pack_model_bind_list",
        "parse_provision_tlv",
        "select_best_esphome_proxies",
        "split_dev_mesh_pub",
    ),
})


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
