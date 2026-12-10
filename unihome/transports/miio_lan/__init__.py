"""miio LAN transport (UDP 54321)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from unihome.net.engine import make_lazy_getattr

if TYPE_CHECKING:
    from .discovery import Found, discover
    from .polling import AdaptivePoller
    from .protocol import Codec, FrameError, HelloReply
    from .transport import BATCH, MiioError, MiioLanTransport

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BATCH": (".transport", "BATCH"),
    "AdaptivePoller": (".polling", "AdaptivePoller"),
    "Codec": (".protocol", "Codec"),
    "Found": (".discovery", "Found"),
    "FrameError": (".protocol", "FrameError"),
    "HelloReply": (".protocol", "HelloReply"),
    "MiioError": (".transport", "MiioError"),
    "MiioLanTransport": (".transport", "MiioLanTransport"),
    "discover": (".discovery", "discover"),
}

__getattr__ = make_lazy_getattr(__name__, globals(), _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

__all__ = [
    "BATCH",
    "AdaptivePoller",
    "Codec",
    "Found",
    "FrameError",
    "HelloReply",
    "MiioError",
    "MiioLanTransport",
    "create_transport",
    "discover",
]


_KWARGS = frozenset({
    "bind_host",
    "client_id",
    "max_inflight",
    "max_timeout",
    "offline_after",
    "retries",
    "retry_delay",
    "subscribe",
    "timeout",
})
_EXTRA_SKIP = frozenset({"did", "ip", "token", "model", "name", "protocol", "parent_did"})


def create_transport(kind, bus, options=None, providers=None):
    """Build a ``MiioLanTransport`` from ``options`` and optional ``providers.tokens``.

    Reads ``options["devices"]`` (``DeviceInfo`` or ``{did, ip, token, ...}`` dicts) or
    eligible devices from ``providers.tokens.devices()``. Remaining keys map to
    ``MiioLanTransport`` keyword arguments."""
    from unihome.core.types import DeviceInfo, TransportKind
    from unihome.stack import _is_token_only_miio_candidate, _miio_lan_subdevices

    from .transport import MiioLanTransport

    if TransportKind(kind) is not TransportKind.MIIO_LAN:
        raise ValueError(f"miio_lan cannot build {kind}")
    o = dict(options or {})
    raw = o.get("devices")
    if raw is None and providers is not None and getattr(providers, "tokens", None) is not None:
        raw = list(providers.tokens.devices() or ())
    raw_list = list(raw or ())
    devices = []
    for d in raw_list:
        if isinstance(d, dict):
            if not (d.get("did") and d.get("token")):
                continue
            raw_ip = d.get("ip")
            if raw_ip == "":
                continue
            d = DeviceInfo(
                did=str(d["did"]),
                model=str(d.get("model", "")),
                name=str(d.get("name", "")),
                ip=str(raw_ip) if raw_ip is not None else None,
                token=str(d["token"]),
                protocol=str(d.get("protocol") or "wifi"),
                parent_did=d.get("parent_did"),
                extra={k: v for k, v in d.items() if k not in _EXTRA_SKIP},
            )
        if (d.ip and d.token) or (d.ip is None and _is_token_only_miio_candidate(d)):
            devices.append(d)
    subs = o.get("subdevices")
    if subs is None and o.get("devices") is None:
        subs = _miio_lan_subdevices(raw_list, devices)
    kw = {k: v for k, v in o.items() if k in _KWARGS}
    t = MiioLanTransport(bus, devices, **kw)
    for sub in subs or ():
        if isinstance(sub, DeviceInfo):
            t.add_subdevice(sub)
    return t
