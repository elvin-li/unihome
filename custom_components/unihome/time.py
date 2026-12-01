"""Time platform: "HH:MM" strings or minute-of-day numbers (``time_format`` option)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from homeassistant.components.time import TimeEntity

from .entity import UniHomeEntity, async_setup_platform_entities


def parse_time(v: Any, fmt: str | None) -> dt.time | None:
    if v is None:
        return None
    try:
        if fmt == "minutes":
            n = int(v) % 1440
            return dt.time(n // 60, n % 60)
        parts = str(v).strip().split(":")
        return dt.time(int(parts[0]) % 24, int(parts[1]) if len(parts) > 1 else 0,
                       int(parts[2]) if len(parts) > 2 else 0)
    except (TypeError, ValueError, IndexError):
        return None


def format_time(t: dt.time, fmt: str | None, template: Any = None) -> Any:
    if fmt == "minutes":
        return t.hour * 60 + t.minute
    with_seconds = isinstance(template, str) and template.count(":") == 2
    return t.strftime("%H:%M:%S" if with_seconds else "%H:%M")


class UniHomeTime(UniHomeEntity, TimeEntity):
    @property
    def _fmt(self) -> str | None:
        return self.desc_opts.get("time_format")

    @property
    def native_value(self) -> dt.time | None:
        return parse_time(self.pv(), self._fmt)

    async def async_set_value(self, value: dt.time) -> None:
        await self.async_set_roles({"value": format_time(value, self._fmt, self.pv())})


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "time", UniHomeTime)
