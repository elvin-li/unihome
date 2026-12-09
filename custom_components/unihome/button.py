"""Button platform: MIoT actions without input."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity


class UniHomeButton(UniHomeEntity, ButtonEntity):
    __slots__ = ()

    async def async_press(self) -> None:
        raw = self.desc_opts.get("params")
        params = tuple(raw) if isinstance(raw, (list, tuple)) else (() if raw is None else (raw,))
        await self.async_run_action("press", params)


async_setup_entry = make_platform_setup("button", UniHomeButton, esphome=True)
