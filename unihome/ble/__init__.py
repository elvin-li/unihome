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
    "RouterBleProbe": (".router_ssh_proxy", "RouterBleProbe"),
    "RouterBleProxyClient": (".router_ssh_proxy", "RouterBleProxyClient"),
    "RouterBleProxyConfig": (".router_ssh_proxy", "RouterBleProxyConfig"),
    "RouterBleProxyManager": (".router_ssh_proxy", "RouterBleProxyManager"),
    "TapFrameReader": (".router_ssh_proxy", "TapFrameReader"),
    "parse_hci_le_adv_reports": (".router_ssh_proxy", "parse_hci_le_adv_reports"),
    "probe_router_ble_ssh": (".router_ssh_proxy", "probe_router_ble_ssh"),
    "restore_router_ble_ssh": (".router_ssh_proxy", "restore_router_ble_ssh"),
    "BleakGattSession": (".mesh_provision", "BleakGattSession"),
    "EspHomeGattSession": (".mesh_provision", "EspHomeGattSession"),
    "MibleRdtChannel": (".mesh_provision", "MibleRdtChannel"),
    "ProvisionResult": (".mesh_provision", "ProvisionResult"),
    "RouterMiioCloudRpc": (".mesh_provision", "RouterMiioCloudRpc"),
    "RDT_ACK_SINGLE": (".mesh_provision", "RDT_ACK_SINGLE"),
    "RDT_CMD_SINGLE": (".mesh_provision", "RDT_CMD_SINGLE"),
    "RDT_TYPE_DEV_SIGN": (".mesh_provision", "RDT_TYPE_DEV_SIGN"),
    "RDT_TYPE_SERVER_SIGN": (".mesh_provision", "RDT_TYPE_SERVER_SIGN"),
    "async_provision_mesh_secure": (".mesh_provision", "async_provision_mesh_secure"),
    "b64url_decode": (".mesh_provision", "b64url_decode"),
    "b64url_encode": (".mesh_provision", "b64url_encode"),
    "compose_provision_tlv": (".mesh_provision", "compose_provision_tlv"),
    "compute_provision_auth": (".mesh_provision", "compute_provision_auth"),
    "decrypt_provision_data": (".mesh_provision", "decrypt_provision_data"),
    "derive_device_key": (".mesh_provision", "derive_device_key"),
    "encrypt_provision_data": (".mesh_provision", "encrypt_provision_data"),
    "pack_model_bind_list": (".mesh_provision", "pack_model_bind_list"),
    "parse_provision_tlv": (".mesh_provision", "parse_provision_tlv"),
    "select_best_esphome_proxies": (".mesh_provision", "select_best_esphome_proxies"),
    "split_dev_mesh_pub": (".mesh_provision", "split_dev_mesh_pub"),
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
    elif mod_name == ".mesh_provision":
        from . import mesh_provision as mod
    elif mod_name == ".passive":
        from . import passive as mod
    elif mod_name == ".router_ssh_proxy":
        from . import router_ssh_proxy as mod
    else:
        from . import sources as mod
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
