"""Lock platform."""
from __future__ import annotations

from typing import Any

from homeassistant.components import lock as ha_lock
from homeassistant.components.lock import LockEntity

from unihome.core.values import safe_bool

from ._platform_helpers import action_or_role_method, make_platform_setup, unsupported_error
from .entity import UniHomeEntity


class UniHomeLock(UniHomeEntity, LockEntity):
    _can_lock: bool = True
    _can_unlock: bool = True

    _do_lock = action_or_role_method("lock", "locked", True)
    _do_unlock = action_or_role_method("unlock", "locked", False)

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        locked_writable = False
        if self.has("locked"):
            prop = self.role_prop("locked")
            locked_writable = True if prop is None else bool(getattr(prop, "writable", False))
        self._can_lock = bool(self.has_action("lock") or locked_writable)
        self._can_unlock = bool(self.has_action("unlock") or locked_writable)
        lf_cls = getattr(ha_lock, "LockEntityFeature", None)
        if lf_cls is not None:
            open_flag = getattr(lf_cls, "OPEN", 0) if self.has_action("open") else 0
            self._attr_supported_features = lf_cls(open_flag)

    async def async_lock(self, **kwargs: Any) -> None:
        if not self._can_lock:
            raise unsupported_error(self, "lock")
        await self._do_lock(**kwargs)

    async def async_unlock(self, **kwargs: Any) -> None:
        if not self._can_unlock:
            raise unsupported_error(self, "unlock")
        await self._do_unlock(**kwargs)

    async def async_open(self, **kwargs: Any) -> None:
        if self.has_action("open"):
            await self.async_run_action("open")
            return
        if self.has_action("unlock"):
            await self.async_run_action("unlock")
            return
        raise unsupported_error(self, "open")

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

    @property
    def is_jammed(self) -> bool:
        v = self.pv("state")
        if v is None:
            return False
        d = (self.describe("state", v) or (v if isinstance(v, str) else "")).lower()
        return any(w in d for w in ("jam", "stuck", "block", "abnormal", "error", "fault", "卡", "堵", "故障"))


async_setup_entry = make_platform_setup("lock", UniHomeLock, esphome=True)
