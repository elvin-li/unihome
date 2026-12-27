"""Water heater platform: on/off, target temperature, operation mode."""
from __future__ import annotations

from typing import Any

from homeassistant.components.water_heater import WaterHeaterEntity, WaterHeaterEntityFeature
from homeassistant.const import ATTR_TEMPERATURE, STATE_OFF

from unihome.core.values import safe_bool, safe_float

from ._platform_helpers import alias_legacy_temperature_props, const_role_method, make_platform_setup
from .entity import UniHomeEntity

F = WaterHeaterEntityFeature
DEFAULT_MODE = "on"

KETTLE_OP_BOIL = "boil"
KETTLE_OP_KEEP_WARM = "keep_warm"
KETTLE_BOIL_TEMP = 99
KETTLE_DEFAULT_TARGET_TEMP = 55
KETTLE_DEFAULT_KEEP_WARM_MIN = 480
KETTLE_MAX_KEEP_WARM_MIN = 480

_KETTLE_STATUS_OFF_TOKENS = ("idle", "off", "stop", "standby", "done", "finish", "complete", "abnormal", "error", "fault", "空闲", "待机", "关闭", "停止")
_KETTLE_STATUS_WARM_TOKENS = ("keep", "warm", "cool", "insulat", "保温", "冷却", "降温")
_KETTLE_STATUS_BOIL_TOKENS = ("boil", "heat", "working", "烧水", "沸腾", "煮沸", "加热")


def _map_kettle_status(raw: Any, desc: str | None) -> str | None:
    if desc:
        low = desc.strip().lower()
        if any(tok in low for tok in _KETTLE_STATUS_OFF_TOKENS):
            return STATE_OFF
        if any(tok in low for tok in _KETTLE_STATUS_WARM_TOKENS):
            return KETTLE_OP_KEEP_WARM
        if any(tok in low for tok in _KETTLE_STATUS_BOIL_TOKENS):
            return KETTLE_OP_BOIL
    if raw is None or isinstance(raw, bool):
        return None
    try:
        code = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if code in (0, 1):
        return STATE_OFF
    if code == 2:
        return KETTLE_OP_BOIL
    if code in (3, 4):
        return KETTLE_OP_KEEP_WARM
    return None


class UniHomeWaterHeater(UniHomeEntity, WaterHeaterEntity):
    __slots__ = ()

    async_turn_on = const_role_method("on", True)
    async_turn_off = const_role_method("on", False)

    @property
    def native_target_temperature(self) -> float | None:
        return safe_float(self.pv("target_temperature"))

    @property
    def native_current_temperature(self) -> float | None:
        return safe_float(self.pv("current_temperature"))

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(WaterHeaterEntity, desc, with_step=True)
        has_on = self.has("on")
        mode_descs = self.vlist_descriptions("mode")
        modes = mode_descs or ([DEFAULT_MODE] if has_on else [])
        self._attr_operation_list = ([STATE_OFF] if has_on else []) + modes
        f = F(0)
        if self.has("target_temperature"):
            f |= F.TARGET_TEMPERATURE
        if has_on:
            f |= F.ON_OFF
        if has_on or mode_descs:
            f |= F.OPERATION_MODE
        self._attr_supported_features = f

    @property
    def current_operation(self) -> str | None:
        on_b = safe_bool(self.pv("on")) if self.has("on") else None
        if on_b is False:
            return STATE_OFF
        desc = self.pv_describe("mode")
        if desc is not None:
            return desc
        return DEFAULT_MODE if on_b else None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            await self.async_set_roles({"target_temperature": kwargs[ATTR_TEMPERATURE]})

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if operation_mode == STATE_OFF:
            if self.has("on"):
                await self.async_set_roles({"on": False})
                return
            for v, d in self.vlist("mode"):
                if d.strip().lower() in ("off", "idle", "stop"):
                    await self.async_set_roles({"mode": v})
                    return
            return
        values: dict[str, Any] = {"on": True} if self.has("on") else {}
        if operation_mode != DEFAULT_MODE and self.vlist("mode"):
            values["mode"] = self.lookup("mode", operation_mode)
        await self.async_set_roles(values)


class UniHomeKettleWaterHeater(UniHomeEntity, WaterHeaterEntity):
    """Native kettle driver using atomic keep-warm/boil bundles and ``stop-work``."""

    __slots__ = ()

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self.init_temperature_range(WaterHeaterEntity, desc, with_step=True)
        self._attr_operation_list = [STATE_OFF, KETTLE_OP_KEEP_WARM, KETTLE_OP_BOIL]
        f = F.OPERATION_MODE
        if self.has("target_temperature") or self.has("keep_warm_temperature"):
            f |= F.TARGET_TEMPERATURE
        if self.has_action("stop_work") or self.has("stop_work"):
            f |= F.ON_OFF
        self._attr_supported_features = f

    @property
    def native_current_temperature(self) -> float | None:
        return safe_float(self.pv("current_temperature"))

    @property
    def native_target_temperature(self) -> float | None:
        if self.current_operation == KETTLE_OP_BOIL and not safe_bool(self.pv("auto_keep_warm")):
            return safe_float(self.pv("target_temperature"))
        if self.has("keep_warm_temperature"):
            kw = safe_float(self.pv("keep_warm_temperature"))
            if kw is not None:
                return kw
        return safe_float(self.pv("target_temperature"))

    @property
    def current_operation(self) -> str | None:
        return _map_kettle_status(self.pv("status"), self.pv_describe("status"))

    def _keep_warm_minutes(self) -> int:
        raw = safe_float(self.pv("keep_warm_time")) if self.has("keep_warm_time") else None
        if raw is None or raw <= 0:
            return KETTLE_DEFAULT_KEEP_WARM_MIN
        return min(int(round(raw)), KETTLE_MAX_KEEP_WARM_MIN)

    def _keep_warm_roles(self, target: int) -> dict[str, Any]:
        mins = self._keep_warm_minutes()
        cur = self.native_current_temperature
        if cur is not None and cur > target:
            # Cooling / heat mode: water is already hotter than target.
            return {
                "target_temperature": target,
                "auto_keep_warm": True,
                "keep_warm_temperature": target,
                "keep_warm_time": mins,
                "target_mode": 0,
                "heat_mode": f"{target},1,{target},{mins}",
            }
        # Boil-then-keep-warm mode: water is colder than or equal to target (or unknown).
        return {
            "target_temperature": KETTLE_BOIL_TEMP,
            "auto_keep_warm": True,
            "keep_warm_temperature": target,
            "keep_warm_time": mins,
            "target_mode": 1,
            "boil_mode": f"{KETTLE_BOIL_TEMP},1,{target},{mins}",
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE not in kwargs:
            return
        temp = safe_float(kwargs[ATTR_TEMPERATURE])
        if temp is None:
            return
        await self.async_set_roles(self._keep_warm_roles(int(round(temp))))

    async def async_turn_on(self, **_kwargs: Any) -> None:
        await self.async_set_operation_mode(KETTLE_OP_BOIL)

    async def async_turn_off(self, **_kwargs: Any) -> None:
        if self.has_action("stop_work"):
            await self.async_run_action("stop_work")
        elif self.has("stop_work"):
            await self.async_set_roles({"stop_work": True})

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if operation_mode == STATE_OFF:
            await self.async_turn_off()
            return
        if operation_mode == KETTLE_OP_BOIL:
            kw_t = safe_float(self.pv("keep_warm_temperature"))
            t = int(round(kw_t)) if kw_t is not None else KETTLE_DEFAULT_TARGET_TEMP
            roles: dict[str, Any] = {
                "target_temperature": KETTLE_BOIL_TEMP,
                "auto_keep_warm": False,
                "target_mode": 1,
            }
            if self.has("boil_mode"):
                roles["boil_mode"] = f"{KETTLE_BOIL_TEMP},0,{t},{self._keep_warm_minutes()}"
            await self.async_set_roles(roles)
            return
        if operation_mode == KETTLE_OP_KEEP_WARM:
            kw_t = safe_float(self.pv("keep_warm_temperature"))
            cur_t = safe_float(self.pv("target_temperature"))
            if kw_t is not None:
                target = int(round(kw_t))
            elif cur_t is not None and cur_t < KETTLE_BOIL_TEMP:
                target = int(round(cur_t))
            else:
                target = KETTLE_DEFAULT_TARGET_TEMP
            await self.async_set_roles(self._keep_warm_roles(target))
            return
        raise ValueError(f"{operation_mode!r} is not a valid operation mode")


alias_legacy_temperature_props(UniHomeWaterHeater, WaterHeaterEntity)
alias_legacy_temperature_props(UniHomeKettleWaterHeater, WaterHeaterEntity)


def _water_heater_factory(
    rt: Any, info: Any, desc: Any, use_device_name: bool = False
) -> WaterHeaterEntity:
    if (getattr(desc, "options", None) or {}).get("kettle"):
        return UniHomeKettleWaterHeater(rt, info, desc, use_device_name)
    return UniHomeWaterHeater(rt, info, desc, use_device_name)


async_setup_entry = make_platform_setup("water_heater", _water_heater_factory, esphome=True)
