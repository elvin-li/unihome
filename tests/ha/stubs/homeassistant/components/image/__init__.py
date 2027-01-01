"""Stub for homeassistant.components.image matching HA 2026.12."""
from __future__ import annotations

from typing import Any

from homeassistant.components._base import Entity


class ImageEntity(Entity):
    _attr_content_type = "image/jpeg"
    _attr_image_last_updated = None
    _attr_should_poll = False

    def __init__(self, hass: Any, verify_ssl: bool = False) -> None:
        self.hass = hass
        self._verify_ssl = verify_ssl

    @property
    def entity_picture(self) -> str | None:
        entity_id = getattr(self, "entity_id", None)
        return f"/api/image_proxy/{entity_id}" if entity_id else None
