"""Bosch / Siemens / Neff / Gaggenau Home Connect native LAN-direct platform plugin."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.platforms._lan_common import (
    extract_spec_loader,
    normalize_lan_platform_options,
    resolve_lazy_export,
)
from unihome.platforms.base import (
    DeviceCatalog,
    DeviceModel,
    DiscoveredHub,
    DiscoveryContext,
    Platform,
    TransportSpec,
)
from unihome.transports.base import Transport

_EXPORTS: dict[str, tuple[str, str]] = {
    "HomeConnectConfig": (".client", "HomeConnectConfig"),
    "HomeConnectLanClient": (".client", "HomeConnectLanClient"),
    "probe_homeconnect_lan": (".client", "probe_homeconnect_lan"),
    "DID_PREFIX": (".converter", "DID_PREFIX"),
    "MODEL": (".converter", "MODEL"),
    "SPEC_DOC": (".converter", "SPEC_DOC"),
    "URN": (".converter", "URN"),
    "HomeConnectConverter": (".converter", "HomeConnectConverter"),
    "DEFAULT_AES_PORT": (".protocol", "DEFAULT_AES_PORT"),
    "DEFAULT_TLS_PORT": (".protocol", "DEFAULT_TLS_PORT"),
    "HCAesCipher": (".protocol", "HCAesCipher"),
    "HomeConnectAuthError": (".protocol", "HomeConnectAuthError"),
    "HomeConnectDiscoveryInfo": (".protocol", "HomeConnectDiscoveryInfo"),
    "HomeConnectProtocolError": (".protocol", "HomeConnectProtocolError"),
    "async_discover_homeconnect": (".protocol", "async_discover_homeconnect"),
    "parse_feature_and_description_xml": (".protocol", "parse_feature_and_description_xml"),
    "parse_profile_upload": (".protocol", "parse_profile_upload"),
    "async_fetch_cloud_profiles": (".cloud", "async_fetch_cloud_profiles"),
    "start_oauth_pkce": (".cloud", "start_oauth_pkce"),
    "HomeConnectTransport": (".transport", "HomeConnectTransport"),
}

__all__ = [
    *list(_EXPORTS),
    "HomeConnectMdnsDiscovery",
    "HomeConnectPlatform",
    "entry_platform_options",
    "platform",
]

_PASSTHROUGH_KEYS = (
    "psk",
    "key",
    "iv",
    "tls",
    "ha_id",
    "mac",
    "name",
    "brand_name",
    "appliance_type",
    "vib",
    "features",
    "timeout",
    "poll_interval",
    "confirm_window",
)

_ALIAS_KEYS = (
    ("ha_id", ("ha_id", "device_id")),
    ("vib", ("vib", "model")),
    ("brand_name", ("brand_name", "brand")),
    ("appliance_type", ("appliance_type", "type")),
)


class HomeConnectMdnsDiscovery:
    """Browse-only mDNS ``_homeconnect._tcp.local.`` discovery."""

    __slots__ = ()

    name = "mdns"
    active = True

    async def discover(self, ctx: DiscoveryContext) -> list[DiscoveredHub]:
        from .converter import make_did, make_model
        from .protocol import async_discover_homeconnect

        found = await async_discover_homeconnect(timeout=min(ctx.timeout, 2.0))
        return [
            DiscoveredHub(
                platform="homeconnect",
                host=item.host,
                model=make_model(item.brand, item.appliance_type, item.vib),
                port=item.port,
                did=make_did(item.ha_id or item.mac or item.host),
                name=item.name,
                transports=("lan",),
                source=self.name,
                properties={
                    "ha_id": item.ha_id,
                    "mac": item.mac,
                    "brand": item.brand,
                    "type": item.appliance_type,
                    "vib": item.vib,
                    "tls": item.tls,
                },
            )
            for item in found
        ]


class HomeConnectPlatform(Platform):
    """UniHome platform plugin for Bosch / Siemens Home Connect LAN WebSocket."""

    name = "homeconnect"
    title = "Home Connect"
    version = "1"

    def __init__(self) -> None:
        from .converter import MODEL, HomeConnectConverter

        self._converter = HomeConnectConverter()
        self._specs = (
            TransportSpec(
                "lan",
                TransportKind.MIIO_LAN,
                self._make_lan,
                local=True,
                push=True,
                requires=("host", "psk"),
                description="Bosch / Siemens Home Connect local WebSocket (TLS-PSK :443 / AES :80)",
            ),
        )
        self._discovery = (HomeConnectMdnsDiscovery(),)
        self._catalog = DeviceCatalog(
            (
                DeviceModel(
                    model=MODEL,
                    name="Home Connect LAN Appliance",
                    vendor="Bosch",
                    role="device",
                    family="Appliance",
                    protocol="homeconnect",
                    transports=("lan",),
                    converter=self._converter.name,
                    verified=True,
                ),
            )
        )

    def transports(self) -> tuple[TransportSpec, ...]:
        return self._specs

    def discovery(self) -> tuple[HomeConnectMdnsDiscovery, ...]:
        return self._discovery

    def catalog(self) -> DeviceCatalog:
        return self._catalog

    def converters(self) -> dict[str, Any]:
        return {self._converter.name: self._converter}

    def _make_lan(self, bus: EventBus, opts: Mapping[str, Any], providers: Any) -> Transport:
        from .client import HomeConnectConfig
        from .protocol import DEFAULT_AES_PORT, DEFAULT_TLS_PORT
        from .transport import HomeConnectTransport

        iv = str(opts.get("iv") or "").strip()
        psk = str(opts.get("psk") or opts.get("key") or "").strip()
        tls = bool(opts.get("tls", not bool(iv)))
        port = int(opts.get("port") or (DEFAULT_TLS_PORT if tls and not iv else DEFAULT_AES_PORT))
        cfg = HomeConnectConfig(
            host=str(opts["host"]).strip(),
            port=port,
            psk=psk,
            iv=iv,
            tls=tls,
            ha_id=str(opts.get("ha_id") or opts.get("device_id") or "").strip(),
            mac=str(opts.get("mac") or "").strip(),
            name=str(opts.get("name") or "").strip(),
            brand=str(opts.get("brand_name") or opts.get("brand") or "Bosch").strip(),
            appliance_type=str(opts.get("appliance_type") or opts.get("type") or "Dishwasher").strip(),
            vib=str(opts.get("vib") or opts.get("model") or "").strip(),
            features=dict(opts.get("features") or {}) if isinstance(opts.get("features"), Mapping) else {},
            timeout=float(opts.get("timeout", 8.0)),
            poll_interval=float(opts.get("poll_interval", 120.0)),
            confirm_window=float(opts.get("confirm_window", 8.0)),
        )
        return HomeConnectTransport(bus, [cfg], spec_loader=extract_spec_loader(providers))


def _normalize_device_entry(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    from .protocol import DEFAULT_AES_PORT, DEFAULT_TLS_PORT

    if raw.get("enabled") is False:
        return None
    host = str(raw.get("host") or "").strip()
    psk = str(raw.get("psk") or raw.get("key") or "").strip()
    if not host or not psk:
        return None
    iv = str(raw.get("iv") or "").strip()
    tls = bool(raw.get("tls", not bool(iv)))
    entry: dict[str, Any] = {
        "host": host,
        "port": int(raw.get("port") or (DEFAULT_TLS_PORT if tls and not iv else DEFAULT_AES_PORT)),
        "psk": psk,
        "tls": tls,
    }
    for k in _PASSTHROUGH_KEYS:
        if k in ("psk", "key", "tls"):
            continue
        if k in raw and raw[k] not in (None, ""):
            entry[k] = raw[k]
    for dst_key, src_keys in _ALIAS_KEYS:
        for src_key in src_keys:
            val = raw.get(src_key)
            if val not in (None, ""):
                sval = str(val).strip()
                if sval:
                    entry.setdefault(dst_key, sval)
                    if not entry[dst_key]:
                        entry[dst_key] = sval
                    break
    return entry


def _is_mdns_local(host: str) -> bool:
    return host.strip().lower().rstrip(".").endswith(".local")


def _hc_entry_identity(entry: Mapping[str, Any]) -> tuple[str, str]:
    uid = str(entry.get("ha_id") or entry.get("device_id") or "").strip().lower()
    mac = "".join(ch for ch in str(entry.get("mac") or "").lower() if ch in "0123456789abcdef")
    mac = mac if len(mac) == 12 else ""
    uid_hex = "".join(ch for ch in uid if ch in "0123456789abcdef") if (":" in uid or "-" in uid or len(uid) == 12) else ""
    if uid_hex and len(uid_hex) == 12 and (not mac or uid_hex == mac):
        mac = mac or uid_hex
        if not str(entry.get("ha_id") or "").strip():
            uid = ""
    return uid, mac


def _same_hc_entry(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    uid_a, mac_a = _hc_entry_identity(a)
    uid_b, mac_b = _hc_entry_identity(b)
    if uid_a and uid_b:
        return uid_a == uid_b
    if mac_a and mac_b:
        return mac_a == mac_b
    host_a = str(a.get("host") or "").strip().lower()
    host_b = str(b.get("host") or "").strip().lower()
    return bool(host_a and host_b and host_a == host_b)


def _merge_hc_entry(dst: dict[str, Any], src: Mapping[str, Any]) -> None:
    dst_host = str(dst.get("host") or "").strip()
    src_host = str(src.get("host") or "").strip()
    if src_host and (not dst_host or (_is_mdns_local(dst_host) and not _is_mdns_local(src_host))):
        dst["host"] = src_host
        if src.get("port"):
            dst["port"] = int(src["port"])
    for k, v in src.items():
        if k in ("host", "port") or v in (None, "", {}, []):
            continue
        if k == "features" and isinstance(v, Mapping):
            merged_f = dict(dst.get("features") or {}) if isinstance(dst.get("features"), Mapping) else {}
            merged_f.update(v)
            if merged_f:
                dst["features"] = merged_f
        elif k not in dst or dst[k] in (None, "") or k in ("psk", "iv", "tls", "ha_id", "vib", "brand_name", "appliance_type"):
            dst[k] = v


def entry_platform_options(options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert ``options["homeconnect"]`` into ``platforms["homeconnect"]`` or ``None``."""
    res = normalize_lan_platform_options(options, "homeconnect", _normalize_device_entry)
    if res is None:
        return None
    raw_entries = res["transports"]["lan"]
    deduped: list[dict[str, Any]] = []
    for entry in raw_entries:
        prev = next((item for item in deduped if _same_hc_entry(item, entry)), None)
        if prev is None:
            deduped.append(entry)
        else:
            _merge_hc_entry(prev, entry)
    res["transports"]["lan"] = deduped
    return res


def _import_sub(sub: str) -> Any:
    if sub == ".client":
        from . import client as mod
    elif sub == ".cloud":
        from . import cloud as mod
    elif sub == ".converter":
        from . import converter as mod
    elif sub == ".protocol":
        from . import protocol as mod
    elif sub == ".transport":
        from . import transport as mod
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {sub!r}")
    return mod


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(
        __name__, globals(), name, _EXPORTS, lambda: HomeConnectPlatform, _import_sub
    )


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
