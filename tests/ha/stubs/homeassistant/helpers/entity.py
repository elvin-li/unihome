from __future__ import annotations

from typing import Any


class Entity:
    """Stand-in: ``x`` falls back to ``_attr_x`` like HA's cached properties."""

    hass: Any = None
    _attr_should_poll = True
    _attr_has_entity_name = False

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self, "_attr_" + name, None)

    @property
    def available(self) -> bool:
        return True

    @property
    def should_poll(self) -> bool:
        return self._attr_should_poll

    @property
    def has_entity_name(self) -> bool:
        return self._attr_has_entity_name

    def async_on_remove(self, func) -> None:
        self.__dict__.setdefault("_on_remove", []).append(func)

    async def async_added_to_hass(self) -> None:
        pass

    async def async_will_remove_from_hass(self) -> None:
        pass

    def async_write_ha_state(self) -> None:
        self.__dict__["writes"] = self.__dict__.get("writes", 0) + 1

    async def async_remove(self, *, force_remove: bool = False) -> None:
        self.__dict__["removed"] = True
        await self._test_remove()

    # test helper
    async def _test_remove(self) -> None:
        for f in self.__dict__.pop("_on_remove", []):
            f()
