"""Valve platform: smart water and gas shut-off valves with binary or position control."""
from __future__ import annotations

from typing import Any

from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityFeature,
)
from homeassistant.const import STATE_CLOSED, STATE_OPEN
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import linear_scale, make_platform_setup, unsupported_error
from .entity import UniHomeEntity, coerce_device_class


class UniHomeValve(UniHomeEntity, RestoreEntity, ValveEntity):
    """MIoT primary water/gas valve entity."""

    __slots__ = ("_cur_range", "_motor", "_range", "_reports_pos", "_restored_closed")

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        o = self.desc_opts
        self._attr_device_class = coerce_device_class(
            ValveDeviceClass, getattr(desc, "device_class", None) or o.get("device_class")
        )
        self._motor: dict[str, Any] = dict(o.get("motor_values") or {})
        self._range: tuple[float, float] = tuple(o.get("position_range") or (0.0, 100.0))  # type: ignore[assignment]
        self._cur_range: tuple[float, float] = tuple(o.get("current_position_range") or self._range)  # type: ignore[assignment]
        self._reports_pos = bool(
            o.get("reports_position") or self.has("position") or self.has("target_position")
        )
        self._attr_reports_position = self._reports_pos
        self._restored_closed: bool | None = None

        f = ValveEntityFeature(0)
        if (
            self.has("on")
            or self.has("target_position")
            or "open" in self._motor
            or self.has_action("open")
        ):
            f |= ValveEntityFeature.OPEN
        if (
            self.has("on")
            or self.has("target_position")
            or "close" in self._motor
            or self.has_action("close")
        ):
            f |= ValveEntityFeature.CLOSE
        if self.has("target_position"):
            f |= ValveEntityFeature.SET_POSITION
        if "stop" in self._motor or self.has_action("stop"):
            f |= ValveEntityFeature.STOP
        self._attr_supported_features = f

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if not self._reports_pos and self.has("on"):
            val = await self.async_restore_last_value("on")
            if val in (STATE_OPEN, "on", "True", "true"):
                self._restored_closed = False
            elif val in (STATE_CLOSED, "off", "False", "false"):
                self._restored_closed = True

    @property
    def current_valve_position(self) -> int | None:
        if not self._reports_pos:
            return None
        role = "position" if self.has("position") else "target_position"
        raw = safe_float(self.pv(role))
        if raw is None and role == "position" and self.has("target_position"):
            raw = safe_float(self.pv("target_position"))
            lo, hi = self._range
        else:
            lo, hi = self._cur_range if role == "position" else self._range
        if raw is None:
            if self.has("on"):
                on_v = safe_bool(self.pv("on"))
                if on_v is not None:
                    return 100 if on_v else 0
            return None
        scaled = linear_scale(raw, float(lo), float(hi), 0.0, 100.0)
        return None if scaled is None else round(scaled)

    @property
    def is_closed(self) -> bool | None:
        if self._reports_pos:
            pos = self.current_valve_position
            if pos is not None:
                return pos <= 0
        if self.has("on"):
            v = safe_bool(self.pv("on"))
            if v is not None:
                self._restored_closed = None
                return not v
        if self.has("status"):
            desc = (self.pv_describe("status") or "").strip().lower()
            if "close" in desc or "off" in desc or "关" in desc:
                return True
            if "open" in desc or "on" in desc or "开" in desc:
                return False
        return self._restored_closed

    def _status_has_any(self, *tokens: str) -> bool:
        if not self.has("status"):
            return False
        desc = (self.pv_describe("status") or "").strip().lower()
        return any(tok in desc for tok in tokens)

    @property
    def is_opening(self) -> bool:
        return self._status_has_any("opening", "正在打开")

    @property
    def is_closing(self) -> bool:
        return self._status_has_any("closing", "正在关闭")

    async def async_open_valve(self, **kwargs: Any) -> None:
        if self.has_action("open"):
            await self.async_run_action("open")
        elif "open" in self._motor and self.has("motor"):
            await self.async_set_roles({"motor": self._motor["open"]})
        elif self.has("on"):
            await self.async_set_roles({"on": True})
        elif self.has("target_position"):
            await self.async_set_valve_position(100)
        else:
            raise unsupported_error(self, "open_valve")

    async def async_close_valve(self, **kwargs: Any) -> None:
        if self.has_action("close"):
            await self.async_run_action("close")
        elif "close" in self._motor and self.has("motor"):
            await self.async_set_roles({"motor": self._motor["close"]})
        elif self.has("on"):
            await self.async_set_roles({"on": False})
        elif self.has("target_position"):
            await self.async_set_valve_position(0)
        else:
            raise unsupported_error(self, "close_valve")

    async def async_stop_valve(self, **kwargs: Any) -> None:
        if self.has_action("stop"):
            await self.async_run_action("stop")
        elif "stop" in self._motor and self.has("motor"):
            await self.async_set_roles({"motor": self._motor["stop"]})
        else:
            raise unsupported_error(self, "stop_valve")

    async def async_set_valve_position(self, position: int) -> None:
        if isinstance(position, bool):
            return
        try:
            pos_f = float(position)
        except (TypeError, ValueError, OverflowError):
            return
        if not (pos_f == pos_f and abs(pos_f) != float("inf")):
            return
        pos_i = round(pos_f)
        if not self.has("target_position"):
            if pos_i <= 0:
                await self.async_close_valve()
                return
            await self.async_open_valve()
            return
        lo, hi = self._range
        scaled = linear_scale(pos_i, 0.0, 100.0, float(lo), float(hi))
        if scaled is None:
            return
        target = round(scaled)
        writes: dict[str, Any] = {"target_position": target}
        if self.has("on") and pos_i > 0 and safe_bool(self.pv("on")) is False:
            writes["on"] = True
        await self.async_set_roles(writes)


async_setup_entry = make_platform_setup("valve", UniHomeValve)
