"""Vacuum platform."""
from __future__ import annotations

import re
from typing import Any

from homeassistant.components.vacuum import StateVacuumEntity, VacuumActivity, VacuumEntityFeature

from ._platform_helpers import (
    action_feature_flags,
    lookup_role_method,
    make_platform_setup,
    role_describe_prop,
    role_vlist_prop,
)
from .entity import UniHomeEntity, first_keyword

_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")

_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("error", "fault", "abnormal"), "error"),
    (("go charging", "gocharging", "returning", "go home", "go back", "findcharger"), "returning"),
    (("exit charging", "clean completed", "clean complete"), "idle"),
    (("charging", "charged", "dock", "full"), "docked"),
    (("pause",), "paused"),
    (
        (
            "sweep",
            "clean",
            "mop",
            "working",
            "busy",
            "washbreak",
            "wash break",
            "multitaskstationworking",
            "stationworking",
            "washing",
            "mopping",
            "selfcleaning",
        ),
        "cleaning",
    ),
    (("idle", "sleep", "standby", "wait", "dormant", "shutdown"), "idle"),
)

_STATUS_WRITE_WORDS: dict[str, tuple[str, ...]] = {
    "start": ("sweep", "clean", "work", "start"),
    "stop": ("idle", "stop", "standby"),
    "pause": ("pause",),
    "dock": ("go charging", "gocharging", "return", "charging", "dock"),
}


def activity_word(description: str) -> str | None:
    low = description.strip().lower()
    if low == "off":
        return "idle"
    if low == "back":
        return "returning"
    spaced = _CAMEL_RE.sub(r"\1 \2", description).strip().lower()
    combined = low if spaced == low else f"{low} {spaced}"
    return first_keyword(combined, _WORDS)


class UniHomeVacuum(UniHomeEntity, StateVacuumEntity):
    _status_writable: bool = False

    fan_speed_list = role_vlist_prop("fan_level", empty_none=False)
    fan_speed = role_describe_prop("fan_level")
    async_set_fan_speed = lookup_role_method("fan_level", "fan_speed")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        spec_for = getattr(getattr(rt, "hub", None), "spec_for", None)
        spec = spec_for(self.did) if callable(spec_for) else None
        ref = (getattr(desc, "props", None) or {}).get("status")
        st_prop = spec.prop(int(ref.siid), int(ref.piid)) if (spec is not None and ref is not None) else None
        self._status_writable = bool(st_prop and getattr(st_prop, "writable", False))
        f = action_feature_flags(
            self,
            VacuumEntityFeature.STATE | VacuumEntityFeature.START,
            (
                ("stop", VacuumEntityFeature.STOP),
                ("pause", VacuumEntityFeature.PAUSE),
                ("dock", VacuumEntityFeature.RETURN_HOME),
                ("locate", getattr(VacuumEntityFeature, "LOCATE", VacuumEntityFeature(0))),
            ),
        )
        if self._status_writable:
            if self._status_value_for("stop") is not None:
                f |= VacuumEntityFeature.STOP
            if self._status_value_for("pause") is not None:
                f |= VacuumEntityFeature.PAUSE
            if self._status_value_for("dock") is not None:
                f |= VacuumEntityFeature.RETURN_HOME
        if self.vlist("fan_level"):
            f |= VacuumEntityFeature.FAN_SPEED
        self._attr_supported_features = f

    def _status_value_for(self, op: str) -> Any | None:
        words = _STATUS_WRITE_WORDS.get(op, ())
        for val, desc in self.vlist("status"):
            low = desc.strip().lower()
            if any(w in low for w in words):
                return val
        return None

    async def _run_or_status(self, action_role: str, fallback_action: str | None = None) -> None:
        if self.has_action(action_role):
            await self.async_run_action(action_role)
            return
        if self._status_writable:
            val = self._status_value_for(action_role)
            if val is not None:
                await self.async_set_roles({"status": val})
                return
        if fallback_action and self.has_action(fallback_action):
            await self.async_run_action(fallback_action)

    async def async_start(self, **kwargs: Any) -> None:
        await self._run_or_status("start")

    async def async_stop(self, **kwargs: Any) -> None:
        await self._run_or_status("stop", "pause")

    async def async_pause(self, **kwargs: Any) -> None:
        await self._run_or_status("pause", "stop")

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self._run_or_status("dock")

    async def async_locate(self, **kwargs: Any) -> None:
        await self.async_run_action("locate")

    def _word(self) -> str | None:
        v = self.pv("status")
        if v is None:
            return None
        text = self.describe("status", v)
        if text is None and isinstance(v, str):
            text = v
        return activity_word(text or "")

    @property
    def activity(self) -> Any:
        w = self._word()
        return VacuumActivity(w) if w else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        b = self.pv("battery")
        return {"battery_level": b} if b is not None else None


async_setup_entry = make_platform_setup("vacuum", UniHomeVacuum)
