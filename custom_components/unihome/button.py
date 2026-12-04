"""Button platform: MIoT actions without input."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity

from .entity import UniHomeEntity, async_setup_platform_entities


class UniHomeButton(UniHomeEntity, ButtonEntity):
    async def async_press(self) -> None:
        raw = self.desc_opts.get("params")
        params = tuple(raw) if isinstance(raw, (list, tuple)) else (() if raw is None else (raw,))
        await self.async_run_action("press", params)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "button", UniHomeButton, esphome=True)
