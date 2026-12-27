"""Unified `EcosystemAdapter` abstract base class for third-party & cloud ecosystem controllers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class _InMemoryStore:
    """In-memory Store fallback when *hass* has no ``config.path`` (headless/stub runtime)."""

    __slots__ = ("_data",)

    def __init__(self) -> None:
        self._data: Any = None

    async def async_load(self) -> Any:
        return self._data

    async def async_save(self, data: Any) -> None:
        self._data = data

    async def async_delay_save(self, data_func: Any, delay: float = 0.0) -> None:
        self._data = data_func() if callable(data_func) else data_func

    async def async_remove(self) -> None:
        self._data = None


def make_private_store(hass: Any, version: int, key: str, *, store_cls: Any = None) -> Any:
    """Create a private HA ``Store`` or fall back to ``_InMemoryStore`` when ``hass.config`` is absent."""
    from homeassistant.helpers.storage import Store as _RealStore

    cls = _RealStore if store_cls is None else store_cls
    if cls is not _RealStore or (
        hass is not None and callable(getattr(getattr(hass, "config", None), "path", None))
    ):
        return cls(hass, version, key, private=True)
    return _InMemoryStore()


class EcosystemAdapter(ABC):
    """Polymorphic lifecycle & health contract for managed ecosystem integrations (`__slots__ = ()`)."""

    __slots__ = ()

    @property
    @abstractmethod
    def ecosystem_id(self) -> str:
        """Stable snake_case identifier for this ecosystem adapter (e.g. `'haier_cloud'`, `'sgcc'`)."""

    @property
    @abstractmethod
    def is_ecosystem_active(self) -> bool:
        """Return whether the ecosystem adapter is currently configured and active."""

    def ecosystem_health_summary(self) -> dict[str, Any]:
        """Return a standardized, JSON-safe health summary without secret material."""
        return {
            "ecosystem_id": self.ecosystem_id,
            "active": bool(self.is_ecosystem_active),
        }

    async def async_ecosystem_shutdown(self) -> None:
        """Uniform async teardown hook delegating to adapter-specific stop/close/unload methods."""
        for attr in ("async_stop", "async_close", "async_unload", "close", "stop"):
            fn = getattr(self, attr, None)
            if callable(fn):
                res = fn()
                if hasattr(res, "__await__"):
                    await res
                return
