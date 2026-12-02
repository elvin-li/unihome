from __future__ import annotations

from typing import Any

from homeassistant.helpers.entity import Entity


class RestoreEntity(Entity):
    """Test stub for HA RestoreEntity."""

    async def async_added_to_hass(self) -> None:
        return None

    async def async_get_last_state(self) -> Any:
        return None
