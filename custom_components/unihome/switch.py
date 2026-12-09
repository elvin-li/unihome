"""Switch platform: MIoT on/off services and writable bool props."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components import switch as ha_switch
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_ON
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.values import safe_bool

from ._platform_helpers import make_platform_setup
from .const import DOMAIN
from .entity import UniHomeEntity, coerce_device_class


class UniHomeSwitch(UniHomeEntity, RestoreEntity, SwitchEntity):
    __slots__ = ("_restored",)

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: bool | None = None
        dc_cls = getattr(ha_switch, "SwitchDeviceClass", None)
        raw_dc = getattr(desc, "device_class", None) or self.desc_opts.get("device_class")
        if dc_cls is not None and raw_dc:
            self._attr_device_class = coerce_device_class(dc_cls, raw_dc)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self.async_restore_last_value(self._role)
        if val is not None:
            self._restored = val == STATE_ON

    @property
    def _role(self) -> str:
        return "on" if self.has("on") else "value"

    @property
    def is_on(self) -> bool | None:
        v = safe_bool(self.pv(self._role))
        if v is None:
            return getattr(self, "_restored", None)
        self._restored = None
        return v

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_roles({self._role: False})


class UniHomeG2hIrSwitch(SwitchEntity):
    """Zero-polling switch for G2H 940nm infrared night-vision LEDs (``gpio62``)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:led-on"

    def __init__(self, rt: Any, source_id: str, cfg: Mapping[str, Any]) -> None:
        sw_init = getattr(SwitchEntity, "__init__", None)
        if callable(sw_init) and sw_init is not object.__init__:
            SwitchEntity.__init__(self)
        self.rt = rt
        self.source_id = source_id
        self._cfg: dict[str, Any] = dict(cfg)
        self._disabled = False
        self._is_on: bool | None = None
        self._attr_unique_id = f"unihome_video_ir_{source_id}"

    @property
    def name(self) -> str:
        lang = str(getattr(self.rt, "language", "zh") or "zh").lower()
        return "红外夜视补光" if lang.startswith("zh") else "IR Night Vision LED"

    @property
    def available(self) -> bool:
        return not self._disabled and bool(self._cfg.get("enabled", True)) and bool(self._cfg.get("host"))

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    @property
    def device_info(self) -> dict[str, Any]:
        did = str(self._cfg.get("did") or "").strip()
        hub_devs = getattr(getattr(self.rt, "hub", None), "devices", None) or {}
        if did and did in hub_devs:
            return {"identifiers": {(DOMAIN, did)}}
        return {
            "identifiers": {(DOMAIN, f"video_{self.source_id}")},
            "name": str(self._cfg.get("name") or self.source_id),
            "manufacturer": str(self._cfg.get("brand") or "Aqara"),
            "model": str(self._cfg.get("model") or "lumi.camera.gwagl02"),
        }

    def update_source_config(self, cfg: Mapping[str, Any]) -> None:
        self._cfg = dict(cfg)
        self._disabled = False
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    def mark_disabled(self) -> None:
        self._disabled = True
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    def set_cached_state(self, val: bool) -> None:
        self._is_on = bool(val)
        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        spawn = getattr(getattr(self, "hass", None), "async_create_task", None)
        if callable(spawn):
            spawn(self.async_sync_state())

    async def async_sync_state(self) -> None:
        video = getattr(self.rt, "video", None)
        if video is None:
            return
        res = await video.async_get_source_ir_led(self.source_id, quiet=True)
        if res.get("ok"):
            self._is_on = bool(res.get("ir_on"))
            if getattr(self, "hass", None) is not None:
                self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        video = getattr(self.rt, "video", None)
        if video is not None:
            await video.async_set_source_ir_led(self.source_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        video = getattr(self.rt, "video", None)
        if video is not None:
            await video.async_set_source_ir_led(self.source_id, False)


async def _async_setup_video_switches(hass: Any, entry: Any, async_add_entities: Any) -> None:
    """Attach the dynamic G2H IR night-vision switch adder to ``rt.video``."""
    rt = getattr(entry, "runtime_data", None)
    video = getattr(rt, "video", None) if rt is not None else None
    if video is not None:
        video.attach_switch_platform(async_add_entities)


async_setup_entry = make_platform_setup(
    "switch",
    UniHomeSwitch,
    esphome=True,
    post_setup=_async_setup_video_switches,
)
