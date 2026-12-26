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

if TYPE_CHECKING:
    from .mqtt_bridge import GatewayRootConfig, GatewayRootTransport, MqttBridge
    from .root import MqttRecoveryResult, RootManager, RootPlan, RootResult, RootStep
    from .shell import ShellResult, ShellRunner, SshShell, TelnetShell

from unihome.core._lazy import expand_exports, resolve_lazy_export

_LAZY_EXPORTS = expand_exports({
    ".mqtt_bridge": ("GatewayRootConfig", "GatewayRootTransport", "MqttBridge"),
    ".root": ("MqttRecoveryResult", "RootManager", "RootPlan", "RootResult", "RootStep"),
    ".shell": ("ShellResult", "ShellRunner", "SshShell", "TelnetShell"),
})


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


_SKIP = {"devices"}


def _has_group_members(d: Any) -> bool:
    extra = getattr(d, "extra", None)
    if not isinstance(extra, dict):
        return False
    return any(isinstance(extra.get(k), (list, tuple, set)) and bool(extra[k]) for k in ("members", "group_members", "child_dids"))


def _is_mesh_or_ble_device(d: Any) -> bool:
    did = str(getattr(d, "did", "") or "")
    if did.startswith("group."):
        return False
    proto = str(getattr(d, "protocol", "") or "").strip().lower()
    if proto == "mesh_group":
        return False
    if did.startswith("blt."):
        return True
    if proto in ("ble", "ble_mesh", "mesh"):
        return True
    urn = str(getattr(d, "urn", "") or "").strip().lower()
    from .mqtt_bridge import is_mesh_urn

    if is_mesh_urn(urn):
        return True
    model = str(getattr(d, "model", "") or "").strip().lower()
    if model:
        from .converters.catalog import is_loaded, model_kind

        if is_loaded():
            if model_kind(model) in ("mesh", "ble"):
                return True
        elif ".mesh" in model or ".ble" in model:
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
                if d.did != gw_dev.did and not _is_mesh_or_ble_device(d) and not d.did.startswith("lumi."):
                    d_proto = str(getattr(d, "protocol", "") or "").strip().lower()
                    if d_proto in ("wifi", "lan") or (
                        getattr(d, "ip", None)
                        and getattr(d, "token", None)
                        and d_proto not in ("zigbee", "subdevice", "ble", "ble_mesh", "mesh")
                    ):
                        continue
                if (
                    d.parent_did == gw_dev.did
                    or (d.did.startswith("group.") and _has_group_members(d))
                    or _is_mesh_or_ble_device(d)
                    or (
                        gw_count <= 1
                        and d.parent_did in (None, "", "0")
                        and (d.did.startswith("lumi.") or (d.protocol or "").lower() == "zigbee")
                    )
                ):
                    by_did.setdefault(d.did, d)
        else:
            homes = {
                str((getattr(d, "extra", None) or {}).get("home_id") or "").strip()
                for d in cloud_devs
                if hasattr(getattr(d, "extra", None) or {}, "get")
            }
            homes.discard("")
            if len(homes) <= 1:
                for d in cloud_devs:
                    if (d.did.startswith("group.") and _has_group_members(d)) or _is_mesh_or_ble_device(d):
                        by_did.setdefault(d.did, d)
    return gw_did, list(by_did.values())


def create_transport(kind, bus, options=None, providers=None):
    """GATEWAY_ROOT for ONE rooted gateway. ``options``: :class:`GatewayRootConfig` fields
    (``host`` required; ``cache_ttl`` etc. pass through). ``gateways: [..]`` takes the first
    entry, with top-level keys as defaults (the stack builds one transport per gateway)."""
    import dataclasses

    from unihome.core.types import TransportKind

    from .mqtt_bridge import GatewayRootConfig, GatewayRootTransport

    if TransportKind(kind) is not TransportKind.GATEWAY_ROOT:
        raise ValueError(f"gateway_root cannot build {kind}")
    o = dict(options or {})
    gws = o.pop("gateways", None) or []
    if gws:
        o.update(gws[0])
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
        gw_dev = next((d for d in seeded if gw_did and d.did == gw_did), None)
        if gw_dev is None and o.get("host"):
            gw_dev = next((d for d in seeded if d.ip == o["host"]), None)
        if gw_dev is not None:
            if gw_dev.token and not kw.get("gateway_token"):
                kw["gateway_token"] = gw_dev.token
            if gw_dev.model and not kw.get("model_class"):
                from .root import RootManager

                klass = RootManager().classify(gw_dev)
                if klass != "unknown":
                    kw["model_class"] = klass
    return GatewayRootTransport(bus, GatewayRootConfig(**kw))


__all__ = [
    "GatewayRootConfig",
    "GatewayRootTransport",
    "MqttBridge",
    "MqttRecoveryResult",
    "RootManager",
    "RootPlan",
    "RootResult",
    "RootStep",
    "ShellResult",
    "ShellRunner",
    "SshShell",
    "TelnetShell",
    "create_transport",
]
