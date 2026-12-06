"""Lock platform."""
from __future__ import annotations

from homeassistant.components.lock import LockEntity

from unihome.core.values import safe_bool

from ._platform_helpers import action_or_role_method, make_platform_setup
from .entity import UniHomeEntity


class UniHomeLock(UniHomeEntity, LockEntity):
    async_lock = action_or_role_method("lock", "locked", True)
    async_unlock = action_or_role_method("unlock", "locked", False)

    @property
    def is_locked(self) -> bool | None:
        if self.has("locked"):
            return safe_bool(self.pv("locked"))
        v = self.pv("state")
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        d = (self.describe("state", v) or (v if isinstance(v, str) else "")).lower()
        if "unlock" in d or "open" in d:
            return False
        if "lock" in d:
            return True
        return None


async_setup_entry = make_platform_setup("lock", UniHomeLock, esphome=True)
