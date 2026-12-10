"""Device tracker platform for watches, trackers and car mirrors that report a GPS position.

Coordinates reported by Mi devices default to GCJ-02 unless the entity description specifies
``coord_type`` (``gcj02``, ``bd09``, or ``wgs84``); Home Assistant always receives WGS-84.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity

from unihome.core.geo import to_wgs84
from unihome.core.values import safe_float

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity

_num = safe_float


class UniHomeTracker(UniHomeEntity, TrackerEntity):
    __slots__ = ("_pos_cache",)

    _attr_source_type = SourceType.GPS
    _unrecorded_attributes = frozenset({"address"})

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._pos_cache: tuple[float, float, float, float] | None = None

    def _position(self) -> tuple[float, float] | None:
        lat, lon = _num(self.pv("latitude")), _num(self.pv("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        if lat == 0 and lon == 0:          # no fix yet
            return None
        cached = getattr(self, "_pos_cache", None)
        if cached is not None and cached[0] == lat and cached[1] == lon:
            return cached[2], cached[3]
        w_lat, w_lon = to_wgs84(lat, lon, self.desc_opts.get("coord_type"))
        lat7, lon7 = round(w_lat, 7), round(w_lon, 7)
        self._pos_cache = (lat, lon, lat7, lon7)
        return lat7, lon7

    @property
    def latitude(self) -> float | None:
        p = self._position()
        return p[0] if p else None

    @property
    def longitude(self) -> float | None:
        p = self._position()
        return p[1] if p else None

    @property
    def location_accuracy(self) -> int:
        acc = safe_float(self.pv("accuracy")) if self.has("accuracy") else None
        return int(acc) if acc is not None and acc >= 0 else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.has("address"):
            return None
        addr = self.pv("address")
        return {"address": str(addr)} if addr not in (None, "") else None


async_setup_entry = make_platform_setup("device_tracker", UniHomeTracker)
