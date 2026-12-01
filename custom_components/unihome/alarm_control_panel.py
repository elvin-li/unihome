"""Alarm control panel: gateway arming mode (disarmed / home / away / night)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)

from .entity import UniHomeEntity, async_setup_platform_entities

F = AlarmControlPanelEntityFeature
_FEATURE = {"armed_home": F.ARM_HOME, "armed_away": F.ARM_AWAY, "armed_night": F.ARM_NIGHT}


class UniHomeAlarm(UniHomeEntity, AlarmControlPanelEntity):
    _attr_code_arm_required = False

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._states: dict[Any, str] = dict(self.desc_opts.get("arm_states") or {})
        f = F(0)
        for st in self._states.values():
            f |= _FEATURE.get(st, F(0))
        self._attr_supported_features = f

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        v = self.pv("mode")
        st = self._states.get(v)
        return AlarmControlPanelState(st) if st else None

    async def _arm(self, state: str) -> None:
        for v, st in self._states.items():
            if st == state:
                await self.async_set_roles({"mode": v})
                return
        raise ValueError(f"{state} is not supported by this device")

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._arm("disarmed")

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._arm("armed_home")

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._arm("armed_away")

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._arm("armed_night")


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "alarm_control_panel", UniHomeAlarm)
