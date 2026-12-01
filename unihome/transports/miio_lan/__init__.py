"""miio LAN transport (UDP 54321)."""
from .discovery import Found, discover
from .polling import AdaptivePoller
from .protocol import Codec, FrameError, HelloReply
from .transport import BATCH, MiioError, MiioLanTransport

__all__ = [
    "AdaptivePoller",
    "BATCH",
    "Codec",
    "Found",
    "FrameError",
    "HelloReply",
    "MiioError",
    "MiioLanTransport",
    "discover",
]


_KWARGS = {"bind_host", "timeout", "max_timeout", "retries", "retry_delay", "max_inflight", "offline_after",
           "subscribe", "client_id"}


def create_transport(kind, bus, options=None, providers=None):
    """MIIO_LAN. Devices: ``options["devices"]`` (DeviceInfo or ``{did, ip, token, ...}`` dicts),
    else every device with ip and token from ``providers.tokens.devices()``. Other keys:
    MiioLanTransport keyword arguments."""
    from unihome.core.types import DeviceInfo, TransportKind

    if TransportKind(kind) is not TransportKind.MIIO_LAN:
        raise ValueError(f"miio_lan cannot build {kind}")
    o = dict(options or {})
    raw = o.get("devices")
    if raw is None and providers is not None and getattr(providers, "tokens", None) is not None:
        raw = list(providers.tokens.devices() or ())
    devices = []
    for d in raw or ():
        if isinstance(d, dict):
            if not (d.get("did") and d.get("ip") and d.get("token")):
                continue
            d = DeviceInfo(did=str(d["did"]), model=str(d.get("model", "")), name=str(d.get("name", "")),
                           ip=str(d["ip"]), token=str(d["token"]), protocol="wifi")
        if d.ip and d.token:
            devices.append(d)
    kw = {k: v for k, v in o.items() if k in _KWARGS}
    return MiioLanTransport(bus, devices, **kw)


__all__.append("create_transport")
