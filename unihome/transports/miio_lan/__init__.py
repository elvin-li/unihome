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
    else every device with ip and token (or eligible token-only Wi-Fi device) from
    ``providers.tokens.devices()``. Other keys: MiioLanTransport keyword arguments."""
    from unihome.core.types import DeviceInfo, TransportKind
    from unihome.stack import _is_token_only_miio_candidate, _miio_lan_subdevices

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
            if not (d.get("did") and d.get("token")) or ("ip" not in d and d.get("ip") is not None):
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
                extra={
                    k: v for k, v in d.items()
                    if k not in ("did", "ip", "token", "model", "name", "protocol", "parent_did")
                },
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


__all__.append("create_transport")
