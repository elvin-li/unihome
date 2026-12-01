"""Stand-in for homeassistant.components.websocket_api (decorators + connection)."""
from __future__ import annotations

import asyncio
import functools
from typing import Any

from homeassistant.exceptions import Unauthorized


def websocket_command(schema: dict):
    def deco(func):
        for k, v in schema.items():
            if getattr(k, "key", k) == "type":
                func._ws_command = v
        func._ws_schema = schema
        return func
    return deco


def require_admin(func):
    @functools.wraps(func)
    def wrapper(hass, connection, msg):
        if not connection.user.is_admin:
            raise Unauthorized()
        return func(hass, connection, msg)
    return wrapper


def async_response(func):
    @functools.wraps(func)
    def wrapper(hass, connection, msg):
        connection.tasks.append(asyncio.get_running_loop().create_task(func(hass, connection, msg)))
    return wrapper


def async_register_command(hass, handler) -> None:
    hass.data.setdefault("_ws", {})[handler._ws_command] = handler


def event_message(iden: int, event: Any) -> dict:
    return {"id": iden, "type": "event", "event": event}


class ActiveConnection:
    pass
