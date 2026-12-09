"""Select platform: writable value-list props."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity


class UniHomeSelect(UniHomeEntity, SelectEntity):
    __slots__ = ()

    @property
    def options(self) -> list[str]:
        return self._value_labels_bundle()[1]

    @property
    def current_option(self) -> str | None:
        v = self.pv()
        return None if v is None else self._enum_label_of(v)

    async def async_select_option(self, option: str) -> None:
        await self.async_set_roles({"value": self.lookup_label("value", option)})


async_setup_entry = make_platform_setup("select", UniHomeSelect, esphome=True)
