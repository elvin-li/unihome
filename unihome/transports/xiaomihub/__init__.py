"""Client transport for our local xiaomihub (MQTT push/control, read-only HTTP extras)."""
from .config import XhubConfig
from .transport import XiaomiHubTransport

__all__ = ["XhubConfig", "XiaomiHubTransport"]


def create_transport(kind, bus, options=None, providers=None):
    """XIAOMIHUB: binary link first (Unix socket, then TCP), MQTT as automatic fallback.

    ``options``: :class:`XhubConfig` fields plus ``link_<field>`` keys for :class:`LinkConfig`.
    ``host``/``port`` (as detected by the stack) are honoured: a non-loopback host becomes the
    hub host hint, the port is tried first among the MQTT ports. ``link: false`` turns the
    link channel off (plain MQTT)."""
    from unihome.core.types import TransportKind

    from .link import LinkConfig, LinkedXiaomiHubTransport

    if TransportKind(kind) is not TransportKind.XIAOMIHUB:
        raise ValueError(f"xiaomihub cannot build {kind}")
    o = dict(options or {})
    host, port = o.pop("host", ""), o.pop("port", None)
    if host and host not in ("127.0.0.1", "localhost", "::1"):
        o["host"] = host
    if isinstance(port, int) and not isinstance(port, bool):
        rest = tuple(p for p in (o.get("mqtt_ports") or (1883, 18883)) if p != port)
        o["mqtt_ports"] = (port, *rest)     # the configured / detected port is tried first
    if o.pop("link", True) is False:
        o["link_enabled"] = False
    return LinkedXiaomiHubTransport(bus, XhubConfig.from_dict(o), LinkConfig.from_dict(o))


__all__.append("create_transport")
