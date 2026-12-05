"""Alarm control panel: gateway arming mode (disarmed / home / away / night)."""
from __future__ import annotations

from collections.abc import Hashable
from enum import StrEnum
from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
)

try:
    from homeassistant.components.alarm_control_panel import AlarmControlPanelState

    _HAS_ALARM_CONTROL_PANEL_STATE = True
except ImportError:
    _HAS_ALARM_CONTROL_PANEL_STATE = False

    class AlarmControlPanelState(StrEnum):  # type: ignore[no-redef]
        DISARMED = "disarmed"
        ARMED_HOME = "armed_home"
        ARMED_AWAY = "armed_away"
        ARMED_NIGHT = "armed_night"
        TRIGGERED = "triggered"
        ARMING = "arming"
        DISARMING = "disarming"
        PENDING = "pending"
        ARMED_VACATION = "armed_vacation"
        ARMED_CUSTOM_BYPASS = "armed_custom_bypass"

from unihome.core.values import safe_bool

from .entity import UniHomeEntity, _map_get, async_setup_platform_entities

F = AlarmControlPanelEntityFeature
_FEATURE = {"armed_home": F.ARM_HOME, "armed_away": F.ARM_AWAY, "armed_night": F.ARM_NIGHT}


class UniHomeAlarm(UniHomeEntity, AlarmControlPanelEntity):
    _attr_code_arm_required = False
    _states: dict[Any, str] = {}

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._states = dict(self.desc_opts.get("arm_states") or {})
        f = F(0)
        for st in self._states.values():
            f |= _FEATURE.get(st, F(0))
        if self.has("trigger"):
            f |= F.TRIGGER
        self._attr_supported_features = f

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        if self.has("trigger") and safe_bool(self.pv("trigger")):
            return AlarmControlPanelState.TRIGGERED
        v = self.pv("mode")
        st = _map_get(self._states, v) if isinstance(v, Hashable) and v is not None else None
        return AlarmControlPanelState(st) if st else None

    if not _HAS_ALARM_CONTROL_PANEL_STATE or not hasattr(AlarmControlPanelEntity, "alarm_state"):

        @property
        def state(self) -> str | None:
            st = self.alarm_state
            return st.value if st is not None else None

    async def _arm(self, state: str, extra: dict[str, Any] | None = None) -> None:
        for v, st in self._states.items():
            if st == state:
                payload: dict[str, Any] = {"mode": v}
                if extra:
                    payload.update(extra)
                await self.async_set_roles(payload)
                return
        raise ValueError(f"{state} is not supported by this device")

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        extra = {"trigger": False} if self.has("trigger") and bool(self.pv("trigger")) else None
        await self._arm("disarmed", extra)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        if not self.has("trigger"):
            raise ValueError("trigger is not supported by this device")
        await self.async_set_roles({"trigger": True})

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm("armed_home")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._arm("armed_away")

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._arm("armed_night")


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "alarm_control_panel", UniHomeAlarm)
