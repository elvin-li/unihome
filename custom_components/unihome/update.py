"""Update platform: ESPHome firmware OTA entities managed by UniHome."""
from __future__ import annotations

from .bridges.esphome import async_setup_esphome_entities


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_esphome_entities(hass, entry, async_add_entities, "update")
