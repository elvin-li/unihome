"""Lock platform."""
from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeLock(UniHomeEntity, LockEntity):
    @property
    def is_locked(self) -> bool | None:
        if self.has("locked"):
            v = self.pv("locked")
            return None if v is None else bool(v)
        v = self.pv("state")
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        d = (self.describe("state", v) or "").lower()
        if "unlock" in d or "open" in d:
            return False
        if "lock" in d:
            return True
        return None

    async def async_lock(self, **kwargs: Any) -> None:
        if self.has_action("lock"):
            await self.async_run_action("lock")
        else:
            await self.async_set_roles({"locked": True})

    async def async_unlock(self, **kwargs: Any) -> None:
        if self.has_action("unlock"):
            await self.async_run_action("unlock")
        else:
            await self.async_set_roles({"locked": False})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "lock", UniHomeLock)
