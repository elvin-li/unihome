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

from .mqtt_bridge import GatewayRootConfig, GatewayRootTransport, MqttBridge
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


_SKIP = {"devices", "res_map", "subscribe_topics"}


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
    kw = {k: v for k, v in o.items() if k in names and k not in _SKIP}
    return GatewayRootTransport(bus, GatewayRootConfig(**kw))


__all__.append("create_transport")
