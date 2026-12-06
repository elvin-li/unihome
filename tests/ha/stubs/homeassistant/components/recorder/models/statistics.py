"""Stand-in for homeassistant.components.recorder.models.statistics (HA 2026.9+)."""
from __future__ import annotations

import datetime as dt
from enum import IntEnum
from typing import TypedDict


class StatisticMeanType(IntEnum):
    NONE = 0
    ARITHMETIC = 1
    CIRCULAR = 2


class StatisticMetaData(TypedDict):
    mean_type: StatisticMeanType
    has_sum: bool
    name: str | None
    source: str
    statistic_id: str
    unit_class: str | None
    unit_of_measurement: str | None


class StatisticData(TypedDict, total=False):
    start: dt.datetime
    state: float | None
    sum: float | None
    mean: float | None
    min: float | None
    max: float | None
    last_reset: dt.datetime | None


__all__ = ["StatisticData", "StatisticMeanType", "StatisticMetaData"]
