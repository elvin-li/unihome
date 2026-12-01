"""Device tracker platform for watches, trackers and car mirrors that report a GPS position.

Coordinates reported by Mi devices default to GCJ-02 unless the entity description specifies
``coord_type`` (``gcj02``, ``bd09``, or ``wgs84``); Home Assistant always receives WGS-84.
"""
from __future__ import annotations

import math
from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity

from unihome.core.geo import to_wgs84

from .entity import UniHomeEntity, async_setup_platform_entities


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class UniHomeTracker(UniHomeEntity, TrackerEntity):
    _attr_source_type = SourceType.GPS

    @property
    def source_type(self) -> Any:
        return SourceType.GPS

    def _position(self) -> tuple[float, float] | None:
        lat, lon = _num(self.pv("latitude")), _num(self.pv("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        if lat == 0 and lon == 0:          # no fix yet
            return None
        return to_wgs84(lat, lon, self.desc_opts.get("coord_type"))

    @property
    def latitude(self) -> float | None:
        p = self._position()
        return round(p[0], 7) if p else None

    @property
    def longitude(self) -> float | None:
        p = self._position()
        return round(p[1], 7) if p else None

    @property
    def location_accuracy(self) -> int:
        acc = _num(self.pv("accuracy")) if self.has("accuracy") else None
        return int(acc) if acc is not None and acc >= 0 else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.has("address"):
            return None
        addr = self.pv("address")
        return {"address": str(addr)} if addr not in (None, "") else None


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    await async_setup_platform_entities(hass, entry, async_add_entities, "device_tracker", UniHomeTracker)
