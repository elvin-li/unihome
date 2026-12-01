"""Offline stand-in for homeassistant.components.persistent_notification (records calls)."""
from __future__ import annotations

from typing import Any


def async_create(hass: Any, message: str, title: str | None = None,
                 notification_id: str | None = None) -> None:
    hass.data.setdefault("_notifications", {})[notification_id or str(id(message))] = {
        "title": title, "message": message}


def async_dismiss(hass: Any, notification_id: str) -> None:
    hass.data.setdefault("_notifications", {}).pop(notification_id, None)
