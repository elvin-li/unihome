from __future__ import annotations

import asyncio
from typing import Any


def callback(func):
    func._hass_callback = True
    return func


class HomeAssistant:
    """Created by tests; see tests/ha/conftest.py."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.loop = asyncio.get_running_loop()

    def async_create_task(self, coro, name: str | None = None, eager_start: bool = True):
        return self.loop.create_task(coro)
