"""Stand-in for homeassistant.components.recorder.statistics (HA 2026.9+)."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .models.statistics import StatisticData, StatisticMeanType, StatisticMetaData


def async_add_external_statistics(
    hass: Any,
    metadata: StatisticMetaData,
    statistics: Iterable[StatisticData],
) -> None:
    """Record external statistics (no-op in stub)."""
    del hass, metadata, statistics


__all__ = [
    "StatisticData",
    "StatisticMeanType",
    "StatisticMetaData",
    "async_add_external_statistics",
]
