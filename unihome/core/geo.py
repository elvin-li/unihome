"""Chinese map datums to WGS-84 for device trackers.

Watches and trackers sold in China report GCJ-02 coordinates, some apps use Baidu's BD-09.
Home Assistant maps expect WGS-84. GCJ-02 is a published forward transform from WGS-84 with
no closed-form inverse, so :func:`gcj02_to_wgs84` inverts it by fixed-point iteration
(sub-centimetre after a few rounds). Outside mainland China the datums agree.
"""
from __future__ import annotations

import math

_A = 6378245.0                      # Krasovsky 1940 semi-major axis used by GCJ-02
_EE = 0.00669342162296594323        # its first eccentricity squared
_A_1_EE = _A * (1.0 - _EE)
_X_PI = math.pi * 3000.0 / 180.0    # BD-09 scaling
_DEG_TO_RAD = math.pi / 180.0
_RAD_TO_DEG = 180.0 / math.pi
_TWO_THIRDS = 2.0 / 3.0
_PI = math.pi
_PI2 = 2.0 * math.pi
_PI6 = 6.0 * math.pi
_PI_3 = math.pi / 3.0
_PI_12 = math.pi / 12.0
_PI_30 = math.pi / 30.0


def in_china(lat: float, lon: float) -> bool:
    """Rough mainland bounding box where GCJ-02 differs from WGS-84."""
    return 0.8293 <= lat <= 55.8271 and 72.004 <= lon <= 137.8347


def _gcj_delta(lat: float, lon: float) -> tuple[float, float]:
    x = lon - 105.0
    y = lat - 35.0
    xy = 0.1 * x * y
    sqx = math.sqrt(abs(x))
    common_x_sin = (20.0 * math.sin(_PI6 * x) + 20.0 * math.sin(_PI2 * x)) * _TWO_THIRDS
    dlat = (
        -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + xy + 0.2 * sqx
        + common_x_sin
        + (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y * _PI_3)) * _TWO_THIRDS
        + (160.0 * math.sin(y * _PI_12) + 320.0 * math.sin(y * _PI_30)) * _TWO_THIRDS
    )
    dlon = (
        300.0 + x + 2.0 * y + 0.1 * x * x + xy + 0.1 * sqx
        + common_x_sin
        + (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x * _PI_3)) * _TWO_THIRDS
        + (150.0 * math.sin(x * _PI_12) + 300.0 * math.sin(x * _PI_30)) * _TWO_THIRDS
    )
    rad = lat * _DEG_TO_RAD
    s = math.sin(rad)
    magic = 1.0 - _EE * s * s
    sq = math.sqrt(magic)
    dlat = (dlat * _RAD_TO_DEG) / (_A_1_EE / (magic * sq))
    dlon = (dlon * _RAD_TO_DEG) / (_A / sq * math.cos(rad))
    return dlat, dlon


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    if not in_china(lat, lon):
        return lat, lon
    dlat, dlon = _gcj_delta(lat, lon)
    return lat + dlat, lon + dlon


def gcj02_to_wgs84(lat: float, lon: float, *, rounds: int = 8) -> tuple[float, float]:
    if not in_china(lat, lon):
        return lat, lon
    wlat, wlon = lat, lon
    for _ in range(rounds):
        glat, glon = wgs84_to_gcj02(wlat, wlon)
        dlat, dlon = glat - lat, glon - lon
        wlat, wlon = wlat - dlat, wlon - dlon
        if abs(dlat) < 1e-10 and abs(dlon) < 1e-10:
            break
    return wlat, wlon


def bd09_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    x, y = lon - 0.0065, lat - 0.006
    z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * _X_PI)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * _X_PI)
    return z * math.sin(theta), z * math.cos(theta)


def bd09_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    return gcj02_to_wgs84(*bd09_to_gcj02(lat, lon))


def to_wgs84(lat: float, lon: float, coord_type: str | None) -> tuple[float, float]:
    """``coord_type``: ``gcj02`` (default for Mi devices), ``bd09`` or ``wgs84``."""
    t = (coord_type or "gcj02").strip().lower()
    if t == "wgs84":
        return lat, lon
    if t == "bd09":
        return bd09_to_wgs84(lat, lon)
    return gcj02_to_wgs84(lat, lon)
