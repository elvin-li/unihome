"""Client transport for our local xiaomihub (MQTT push/control, read-only HTTP extras)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import XhubConfig
    from .transport import XiaomiHubTransport

__all__ = ["XhubConfig", "XiaomiHubTransport", "create_transport"]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "XhubConfig": (".config", "XhubConfig"),
    "XiaomiHubTransport": (".transport", "XiaomiHubTransport"),
}

def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    if mod_name == ".config":
        from . import config as mod
    else:
        from . import transport as mod
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def create_transport(kind, bus, options=None, providers=None):
    """XIAOMIHUB: binary link first (Unix socket, then TCP), MQTT as automatic fallback.

    ``options``: :class:`XhubConfig` fields plus ``link_<field>`` keys for :class:`LinkConfig`.
    ``host``/``port`` (as detected by the stack) are honoured: a non-loopback host becomes the
    hub host hint, the port is tried first among the MQTT ports. ``link: false`` turns the
    link channel off (plain MQTT)."""
    from unihome.core.types import TransportKind
    from unihome.transports._common import is_loopback_host, is_strict_int

    from .config import XhubConfig
    from .link import LinkConfig, LinkedXiaomiHubTransport

    if TransportKind(kind) is not TransportKind.XIAOMIHUB:
        raise ValueError(f"xiaomihub cannot build {kind}")
    o = dict(options or {})
    host, port = o.pop("host", ""), o.pop("port", None)
    if host and not is_loopback_host(host):
        o["host"] = host
    if is_strict_int(port):
        rest = tuple(p for p in (o.get("mqtt_ports") or (1883, 18883)) if p != port)
        o["mqtt_ports"] = (port, *rest)     # configured/detected port first
    if o.pop("link", True) is False:
        o["link_enabled"] = False
    lcfg = LinkConfig.from_dict(o, auto_discover=False)
    t = LinkedXiaomiHubTransport(bus, XhubConfig.from_dict(o), lcfg)
    host_hint = str(lcfg.host or o.get("host") or "").strip()
    t._link_auto_discover = bool(
        o.get("link_auto_discover", True) is not False
        and lcfg.enabled
        and not lcfg.key
        and (not host_hint or is_loopback_host(host_hint))
    )
    t._link_config_path = o.get("link_config_path")
    tokens = getattr(providers, "tokens", None) if providers is not None else None
    devices_fn = getattr(tokens, "devices", None) if tokens is not None else None
    if callable(devices_fn):
        for d in devices_fn() or ():
            did = getattr(d, "did", None)
            if did and len(t._known_dids) < 4096:
                t._known_dids.add(str(did))
    return t
