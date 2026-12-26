"""Switch platform: MIoT on/off services and writable bool props."""
from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity

from unihome.core.device_classify import G2H_DEFAULT_MODEL
from unihome.core.values import safe_bool

from ._platform_helpers import make_platform_setup, video_device_info
from ._util import make_video_platform_post_setup
from .entity import UniHomeEntity, coerce_device_class

_LOG = logging.getLogger(__name__)


class UniHomeSwitch(UniHomeEntity, RestoreEntity, SwitchEntity):
    __slots__ = ("_restored", "_role")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._restored: bool | None = None
        self._role = "on" if self.has("on") else "value"
        raw_dc = getattr(desc, "device_class", None) or self.desc_opts.get("device_class")
        if raw_dc:
            self._attr_device_class = coerce_device_class(SwitchDeviceClass, raw_dc)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        val = await self.async_restore_last_value(self._role)
        if val is not None:
            self._restored = val == STATE_ON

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

    __slots__ = ("_cfg", "_disabled", "_is_on", "_sync_task", "rt", "source_id")

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_icon = "mdi:led-on"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, rt: Any, source_id: str, cfg: Mapping[str, Any]) -> None:
        self.rt = rt
        self.source_id = source_id
        self._cfg: dict[str, Any] = dict(cfg)
        self._disabled = False
        self._is_on: bool | None = None
        self._sync_task: Any = None
        self._attr_unique_id = f"unihome_video_ir_{source_id}"
        lang = str(getattr(rt, "language", "zh") or "zh").lower()
        self._attr_name = "红外夜视补光" if lang.startswith("zh") else "IR Night Vision LED"

    @property
    def available(self) -> bool:
        return not self._disabled and bool(self._cfg.get("enabled", True)) and bool(self._cfg.get("host"))

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    @property
    def device_info(self) -> Any:
        return video_device_info(
            self.rt,
            self.source_id,
            self._cfg,
            default_manufacturer="Aqara",
            default_model=G2H_DEFAULT_MODEL,
            use_kind_for_model=False,
        )

    def update_source_config(self, cfg: Mapping[str, Any]) -> None:
        new_cfg = dict(cfg)
        if not self._disabled and new_cfg == self._cfg:
            return
        self._cfg = new_cfg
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
        video = getattr(self.rt, "video", None)
        host_ports = getattr(video, "_host_open_ports", None) if video is not None else None
        if isinstance(host_ports, Mapping):
            from ._util import norm_host

            norm_h = norm_host(self._cfg.get("host"))
            live_ports = host_ports.get(norm_h) if norm_h else None
            if live_ports is not None and 23 not in live_ports:
                return
        spawn = getattr(getattr(self, "hass", None), "async_create_task", None)
        if callable(spawn):
            task = spawn(self.async_sync_state())
            self._sync_task = task
            if task is not None and hasattr(task, "add_done_callback"):
                task.add_done_callback(lambda t: setattr(self, "_sync_task", None) if self._sync_task is t else None)

    async def async_will_remove_from_hass(self) -> None:
        task = getattr(self, "_sync_task", None)
        self._sync_task = None
        if task is not None and not task.done():
            task.cancel()
        await super().async_will_remove_from_hass()

    async def async_sync_state(self) -> None:
        video = getattr(self.rt, "video", None)
        if video is None:
            return
        try:
            res = await video.async_get_source_ir_led(self.source_id, quiet=True)
        except Exception as err:
            _LOG.debug("Video IR LED state sync skipped for %s: %s", self.source_id, err)
            return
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


_async_setup_video_switches = make_video_platform_post_setup(
    "attach_switch_platform",
    "_pending_switch_adder",
)


async_setup_entry = make_platform_setup(
    "switch",
    UniHomeSwitch,
    esphome=True,
    post_setup=_async_setup_video_switches,
)
