"""CENTRAL_MIPS transport: Xiaomi central hub LAN TLS MQTT (zero config) + SSH fast-link."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .certs import CertBundle, CertProvider, CertSlot, CertsUnavailable, StaticCertProvider
    from .ssh_bridge import CentralSshBridge, CentralSshConfig, CentralSshError, CentralSshProbe, probe_central_ssh
    from .transport import CentralMipsConfig, CentralMipsTransport


class _SyncCertAdapter:
    """Wrap a sync ``central_cert()`` provider (stack / HA account) as an async CertProvider."""

    __slots__ = ("_p",)

    def __init__(self, provider) -> None:
        self._p = provider

    async def get_certs(self) -> CertBundle:
        from .certs import CertsUnavailable

        bundle = self._p.central_cert() if self._p is not None else None
        if bundle is None:
            raise CertsUnavailable("no central-hub client certificate yet")
        return bundle

    def report_auth_failure(self):
        hook = getattr(self._p, "report_auth_failure", None)
        return hook() if callable(hook) else None

    def __repr__(self) -> str:
        return "CertProvider(<sync adapter>)"


def create_transport(kind, bus, options=None, providers=None):
    """CENTRAL_MIPS. ``options``: :class:`CentralMipsConfig` fields; ``hubs`` (from the stack's
    mDNS browse) pins the first found hub when no ``host`` is set. The certificate comes from
    ``providers.cert`` (async ``get_certs()`` or sync ``central_cert()``); without one an empty
    :class:`CertSlot` is used and the transport waits for a login."""
    from unihome.core.types import TransportKind

    from .certs import CertSlot
    from .transport import CentralMipsConfig, CentralMipsTransport

    if TransportKind(kind) is not TransportKind.CENTRAL_MIPS:
        raise ValueError(f"central_mips cannot build {kind}")
    o = dict(options or {})
    hubs = list(o.get("hubs") or ())
    if hubs:
        o["hubs"] = hubs
        if not o.get("host"):
            o["host"], o["port"] = hubs[0]["host"], hubs[0]["port"]
            o["_hubs_seeded"] = True
    cert = getattr(providers, "cert", None) if providers is not None else None
    if cert is None:
        provider = CertSlot()
    elif hasattr(cert, "get_certs"):
        provider = cert
    else:
        provider = _SyncCertAdapter(cert)
    tok = getattr(providers, "tokens", None) if providers is not None else None
    seed_devices = tok.devices if tok is not None and callable(getattr(tok, "devices", None)) else None
    return CentralMipsTransport(
        bus,
        CentralMipsConfig.from_dict(o),
        cert_provider=provider,
        seed_devices=seed_devices,
    )


__all__ = [
    "CentralMipsConfig",
    "CentralMipsTransport",
    "CentralSshBridge",
    "CentralSshConfig",
    "CentralSshError",
    "CentralSshProbe",
    "CertBundle",
    "CertProvider",
    "CertSlot",
    "CertsUnavailable",
    "StaticCertProvider",
    "create_transport",
    "probe_central_ssh",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "CertBundle": (".certs", "CertBundle"),
    "CertProvider": (".certs", "CertProvider"),
    "CertSlot": (".certs", "CertSlot"),
    "CertsUnavailable": (".certs", "CertsUnavailable"),
    "StaticCertProvider": (".certs", "StaticCertProvider"),
    "CentralSshBridge": (".ssh_bridge", "CentralSshBridge"),
    "CentralSshConfig": (".ssh_bridge", "CentralSshConfig"),
    "CentralSshError": (".ssh_bridge", "CentralSshError"),
    "CentralSshProbe": (".ssh_bridge", "CentralSshProbe"),
    "probe_central_ssh": (".ssh_bridge", "probe_central_ssh"),
    "CentralMipsConfig": (".transport", "CentralMipsConfig"),
    "CentralMipsTransport": (".transport", "CentralMipsTransport"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    if mod_name == ".certs":
        from . import certs as mod
    elif mod_name == ".ssh_bridge":
        from . import ssh_bridge as mod
    else:
        from . import transport as mod
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
