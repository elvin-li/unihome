"""Binary link to the local xiaomihub: Unix socket or one TCP stream, MQTT as fallback."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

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

from unihome.core._lazy import expand_exports, resolve_lazy_export

_LAZY_EXPORTS = expand_exports({
    ".client": ("Endpoint", "LinkAuthError", "LinkClient", "LinkError", "LinkRemoteError"),
    ".config": ("LinkConfig",),
    ".transport": ("LinkedXiaomiHubTransport",),
})


def __getattr__(name: str) -> Any:
    return resolve_lazy_export(__name__, globals(), name, _LAZY_EXPORTS)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
