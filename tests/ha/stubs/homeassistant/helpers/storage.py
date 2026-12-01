from __future__ import annotations

from typing import Any


class Store:
    def __init__(self, hass: Any, version: int, key: str, private: bool = False) -> None:
        self._mem = hass.data.setdefault("_stores", {})
        self.key = key

    async def async_load(self) -> Any:
        return self._mem.get(self.key)

    async def async_save(self, data: Any) -> None:
        self._mem[self.key] = data
