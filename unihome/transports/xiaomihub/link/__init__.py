"""Binary link to the local xiaomihub: Unix socket or one TCP stream, MQTT as fallback."""
from __future__ import annotations

from typing import TYPE_CHECKING

from unihome.net.engine import make_lazy_getattr

if TYPE_CHECKING:
    from .client import Endpoint, LinkAuthError, LinkClient, LinkError, LinkRemoteError
    from .config import LinkConfig
    from .transport import LinkedXiaomiHubTransport

__all__ = [
    "Endpoint",
    "LinkAuthError",
    "LinkClient",
    "LinkConfig",
    "LinkError",
    "LinkRemoteError",
    "LinkedXiaomiHubTransport",
]

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "Endpoint": (".client", "Endpoint"),
    "LinkAuthError": (".client", "LinkAuthError"),
    "LinkClient": (".client", "LinkClient"),
    "LinkConfig": (".config", "LinkConfig"),
    "LinkError": (".client", "LinkError"),
    "LinkRemoteError": (".client", "LinkRemoteError"),
    "LinkedXiaomiHubTransport": (".transport", "LinkedXiaomiHubTransport"),
}

__getattr__ = make_lazy_getattr(__name__, globals(), _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
