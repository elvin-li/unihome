"""gateway_root transport: rooted Xiaomi/Aqara gateway & router hub access.

Public surface:
  * GatewayRootTransport  - the ``Transport`` implementation (MQTT bridge).
  * RootManager / RootPlan - plan & (gated) enable shell access on a device.
  * TelnetShell / SshShell / ShellRunner - async shell access, injectable.
  * MqttBridge            - parse the gateway's internal mosquitto traffic.

Nothing here touches a real device unless a caller explicitly runs it; see
``RootManager.enable`` for the dry-run / confirm gate. Never called on startup.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .mqtt_bridge import GatewayRootConfig, GatewayRootTransport, MqttBridge

if TYPE_CHECKING:
    from .root import RootManager, RootPlan, RootResult, RootStep
    from .shell import ShellResult, ShellRunner, SshShell, TelnetShell

__all__ = [
    "GatewayRootConfig",
    "GatewayRootTransport",
    "MqttBridge",
    "RootManager",
    "RootPlan",
    "RootResult",
    "RootStep",
    "ShellResult",
    "ShellRunner",
    "SshShell",
    "TelnetShell",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "RootManager": (".root", "RootManager"),
    "RootPlan": (".root", "RootPlan"),
    "RootResult": (".root", "RootResult"),
    "RootStep": (".root", "RootStep"),
    "ShellResult": (".shell", "ShellResult"),
    "ShellRunner": (".shell", "ShellRunner"),
    "SshShell": (".shell", "SshShell"),
    "TelnetShell": (".shell", "TelnetShell"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    if mod_name == ".root":
        from . import root as mod
    else:
        from . import shell as mod
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


_SKIP = {"devices"}
_MESH_KIND_CACHE: dict[str, str] = {}


def _is_mesh_or_ble_device(d: Any) -> bool:
    did = str(getattr(d, "did", "") or "")
    if did.startswith("blt."):
        return True
    proto = str(getattr(d, "protocol", "") or "").strip().lower()
    if proto in ("ble", "ble_mesh", "mesh"):
        return True
    urn = str(getattr(d, "urn", "") or "").strip().lower()
    if len(urn) >= 9 and urn[-9:-2] == ":0000c8" and all(c in "0123456789abcdef" for c in urn[-2:]):
        return True
    model = str(getattr(d, "model", "") or "").strip().lower()
    if model:
        kind = _MESH_KIND_CACHE.get(model)
        if kind is None:
            try:
                from .converters import catalog as _cat

                cat = _cat.load()
                hit = cat.lookup(model) or cat.lookup(model.lower())
                kind = hit[1].kind if hit is not None else ""
            except Exception:
                kind = ""
            _MESH_KIND_CACHE[model] = kind
        if kind in ("mesh", "ble"):
            return True
    return False


def _norm_mac(mac: str | None) -> str:
    return "".join(ch for ch in (mac or "").upper() if ch in "0123456789ABCDEF")


def _resolve_gateway_seed(o: dict, providers) -> tuple[str | None, list]:
    from unihome.core.types import DeviceInfo

    by_did: dict[str, DeviceInfo] = {}
    for raw in o.get("devices") or ():
        if isinstance(raw, DeviceInfo) and raw.did:
            by_did[raw.did] = raw
        elif isinstance(raw, dict) and raw.get("did") and raw.get("model"):
            by_did[str(raw["did"])] = DeviceInfo(
                did=str(raw["did"]),
                model=str(raw["model"]),
                name=str(raw.get("name") or ""),
                urn=str(raw.get("urn") or ""),
                ip=raw.get("ip"),
                mac=raw.get("mac"),
                parent_did=raw.get("parent_did"),
                protocol=str(raw.get("protocol") or ""),
                online=raw.get("online"),
                extra=dict(raw.get("extra") or {}),
            )
    gw_did: str | None = str(o.get("gateway_did") or o.get("did") or "").strip() or None
    tok = getattr(providers, "tokens", None) if providers is not None else None
    cloud_devs = list(tok.devices() or ()) if tok is not None and callable(getattr(tok, "devices", None)) else []
    if cloud_devs:
        host = str(o.get("host") or "").strip()
        cfg_did = str(o.get("did") or o.get("gateway_did") or "").strip()
        cfg_mac = _norm_mac(o.get("mac"))
        gw_dev = None
        if cfg_did:
            gw_dev = next((d for d in cloud_devs if d.did == cfg_did), None)
        if gw_dev is None and cfg_mac:
            gw_dev = next((d for d in cloud_devs if _norm_mac(d.mac) == cfg_mac), None)
        if gw_dev is None and host:
            ip_matches = [d for d in cloud_devs if d.ip == host]
            gw_dev = next(
                (d for d in ip_matches if ".gateway." in (d.model or "").lower()),
                ip_matches[0] if ip_matches else None,
            )
        if gw_dev is not None:
            gw_did = gw_dev.did
            by_did.setdefault(gw_dev.did, gw_dev)
            gw_extra = getattr(gw_dev, "extra", None) or {}
            gw_home = str(gw_extra.get("home_id") or "").strip() if hasattr(gw_extra, "get") else ""
            gw_count = sum(1 for d in cloud_devs if ".gateway." in (d.model or "").lower())
            for d in cloud_devs:
                d_extra = getattr(d, "extra", None) or {}
                d_home = str(d_extra.get("home_id") or "").strip() if hasattr(d_extra, "get") else ""
                if gw_home and d_home and d_home != gw_home:
                    continue
                if d.parent_did == gw_dev.did or _is_mesh_or_ble_device(d):
                    by_did.setdefault(d.did, d)
                elif gw_count <= 1 and d.parent_did in (None, "", "0") and (
                    d.did.startswith("lumi.") or (d.protocol or "").lower() == "zigbee"
                ):
                    by_did.setdefault(d.did, d)
    return gw_did, list(by_did.values())


def _seed_gateway_devices(o: dict, providers) -> list:
    return _resolve_gateway_seed(o, providers)[1]


def create_transport(kind, bus, options=None, providers=None):
    """GATEWAY_ROOT for ONE rooted gateway. ``options``: :class:`GatewayRootConfig` fields
    (``host`` required; ``cache_ttl`` etc. pass through). ``gateways: [..]`` takes the first
    entry, with top-level keys as defaults (the stack builds one transport per gateway)."""
    import dataclasses

    from unihome.core.types import TransportKind

    if TransportKind(kind) is not TransportKind.GATEWAY_ROOT:
        raise ValueError(f"gateway_root cannot build {kind}")
    o = dict(options or {})
    gws = o.pop("gateways", None) or []
    if gws:
        o = {**o, **dict(gws[0])}
    if not o.get("host"):
        raise LookupError("no rooted gateway host")
    names = {f.name for f in dataclasses.fields(GatewayRootConfig)}
    kw = {k: v for k, v in o.items() if k in names and k not in _SKIP and v is not None}
    if isinstance(kw.get("subscribe_topics"), list):
        kw["subscribe_topics"] = tuple(kw["subscribe_topics"])
    gw_did, seeded = _resolve_gateway_seed(o, providers)
    if gw_did and not kw.get("gateway_did"):
        kw["gateway_did"] = gw_did
    if seeded:
        kw["devices"] = seeded
    return GatewayRootTransport(bus, GatewayRootConfig(**kw))


__all__.append("create_transport")
