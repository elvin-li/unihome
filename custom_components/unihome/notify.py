"""Notify platform: MIoT actions whose inputs are text (speaker play-text, execute-text)."""
from __future__ import annotations

from homeassistant.components.notify import NotifyEntity

from .entity import UniHomeEntity, async_setup_platform_entities

MAX_MESSAGE = 1000


class UniHomeNotify(UniHomeEntity, NotifyEntity):
    async def async_send_message(self, message: str, title: str | None = None) -> None:
        inputs = list(self.desc_opts.get("inputs") or [None])
        params = [str(message)[:MAX_MESSAGE]]
        if len(inputs) > 1:
            params.append(str(title or "")[:MAX_MESSAGE])
        params += [""] * (len(inputs) - len(params))
        await self.async_run_action("notify", params)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "notify", UniHomeNotify)
