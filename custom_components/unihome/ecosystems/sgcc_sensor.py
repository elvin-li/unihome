# ruff: noqa: E402
"""Home Assistant sensor entities for State Grid (SGCC / 95598) accounts."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components import sensor as ha_sensor
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .._util import now_local
from ..const import DOMAIN
from ..entity import coerce_device_class

_LOG = logging.getLogger(__name__)

# tests/ha/stubs/homeassistant/components/sensor.py omits SensorEntityDescription;
# keep fallback until the stub exports it, using native HA 2026.9 class otherwise.
_HASensorDesc = getattr(ha_sensor, "SensorEntityDescription", None)
if _HASensorDesc is not None:
    SensorEntityDescription = _HASensorDesc
else:
    @dataclass(frozen=True)
    class SensorEntityDescription:  # type: ignore[no-redef]
        """Minimal SensorEntityDescription fallback for lightweight HA test stubs."""

        key: str
        translation_key: str | None = None
        icon: str | None = None
        native_unit_of_measurement: str | None = None
        device_class: SensorDeviceClass | None = None
        state_class: SensorStateClass | None = None


_PRICE_BREAKDOWN_KEYS: tuple[tuple[str, str], ...] = (
    ("尖", "tip_price"),
    ("峰", "peak_price"),
    ("平", "flat_price"),
    ("谷", "valley_price"),
)

_SGCC_METRICS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="balance",
        translation_key="sgcc_balance",
        native_unit_of_measurement="CNY",
        device_class=coerce_device_class(SensorDeviceClass, "monetary"),
        icon="mdi:cash",
    ),
    SensorEntityDescription(
        key="last_day_usage",
        translation_key="sgcc_last_day_usage",
        native_unit_of_measurement="kWh",
        device_class=coerce_device_class(SensorDeviceClass, "energy"),
        icon="mdi:flash",
    ),
    SensorEntityDescription(
        key="last_day_cost",
        translation_key="sgcc_last_day_cost",
        native_unit_of_measurement="CNY",
        device_class=coerce_device_class(SensorDeviceClass, "monetary"),
        icon="mdi:cash-clock",
    ),
    SensorEntityDescription(
        key="month_usage",
        translation_key="sgcc_month_usage",
        native_unit_of_measurement="kWh",
        device_class=coerce_device_class(SensorDeviceClass, "energy"),
        state_class=SensorStateClass.TOTAL,
        icon="mdi:lightning-bolt",
    ),
    SensorEntityDescription(
        key="month_cost",
        translation_key="sgcc_month_cost",
        native_unit_of_measurement="CNY",
        device_class=coerce_device_class(SensorDeviceClass, "monetary"),
        state_class=SensorStateClass.TOTAL,
        icon="mdi:currency-cny",
    ),
    SensorEntityDescription(
        key="month_estimate",
        translation_key="sgcc_month_estimate",
        native_unit_of_measurement="CNY",
        device_class=coerce_device_class(SensorDeviceClass, "monetary"),
        icon="mdi:calculator",
    ),
    SensorEntityDescription(
        key="tier",
        translation_key="sgcc_tier",
        icon="mdi:stairs",
    ),
)


class UniHomeSgccSensor(SensorEntity):
    """One State Grid (SGCC) metric exposed as a native HA sensor entity."""

    __slots__ = ("_bridge", "_last_snap", "_metric", "_uid", "entity_description")

    _attr_has_entity_name = True
    _attr_should_poll = False
    _unrecorded_attributes = getattr(SensorEntity, "_unrecorded_attributes", frozenset()) | frozenset({
        "annual_tier",
        "as_of",
        "avg_price",
        "days_covered",
        "history_owe",
        "last_day_cost_estimated",
        "last_day_date",
        "month",
        "monthly_history",
        "monthly_usage",
        "monthly_cost",
        "penalty",
        "period_cost",
        "period_usage",
        "prepay_balance",
        "prices",
        "projected_cost",
        "projected_usage",
        "statistic_usage_id",
        "statistic_cost_id",
        "synced_at",
        "tariff",
        "tier",
        "tier_limit",
        "to_next_tier",
        "year_usage",
        *(en for _, en in _PRICE_BREAKDOWN_KEYS),
    })

    def __init__(
        self,
        bridge: SgccSensorBridge,
        uid: str,
        desc: SensorEntityDescription,
    ) -> None:
        self._bridge = bridge
        self._uid = uid
        self._metric = desc.key
        self.entity_description = desc
        self._last_snap: tuple[bool, Any, Any, dict[str, Any] | None] | None = None
        self._attr_unique_id = f"sgcc_{uid}_{desc.key}"
        self._attr_translation_key = desc.translation_key
        self._attr_icon = desc.icon
        self._attr_native_unit_of_measurement = desc.native_unit_of_measurement
        self._attr_device_class = desc.device_class
        self._attr_state_class = desc.state_class

    @property
    def device_info(self) -> DeviceInfo:
        rec = self._bridge.record(self._uid) or {}
        tag = str(rec.get("tag") or self._uid[-4:])
        org = str(rec.get("org_name") or "").strip()
        is_csg = rec.get("provider") == "csg" or "南方电网" in org
        lang = str(getattr(getattr(getattr(self, "hass", None), "config", None), "language", "") or "")
        is_zh = lang.lower().startswith("zh")
        if is_zh:
            grid_name = "南方电网" if is_csg else "国家电网"
            manufacturer = grid_name
        else:
            grid_name = "Southern Power Grid" if is_csg else "State Grid"
            manufacturer = "China Southern Power Grid (CSG)" if is_csg else "State Grid (SGCC)"
        return DeviceInfo(
            identifiers={(DOMAIN, f"sgcc:{self._uid}")},
            name=f"{grid_name} ({tag})",
            manufacturer=manufacturer,
            model=org or "95598",
        )

    @property
    def available(self) -> bool:
        return self._bridge.record(self._uid) is not None

    @property
    def last_reset(self) -> dt.datetime | None:
        """Return billing-month start timestamp for monthly TOTAL sensors so Recorder resets cleanly."""
        if self._metric not in ("month_usage", "month_cost"):
            return None
        rec = self._bridge.record(self._uid)
        if not rec:
            return None
        month_str = str((rec.get("month") or {}).get("month") or "").strip()
        if len(month_str) >= 7 and month_str[4] == "-":
            try:
                year = int(month_str[:4])
                mon = int(month_str[5:7])
                # HA's configured zone (dt_util.DEFAULT_TIME_ZONE), not the process/system zone.
                now = now_local()
                tz = (now if now.tzinfo is not None else now.astimezone()).tzinfo or dt.UTC
                return dt.datetime(year, mon, 1, 0, 0, 0, tzinfo=tz)
            except ValueError:
                return None
        return None

    @property
    def native_value(self) -> Any:
        rec = self._bridge.record(self._uid)
        if not rec:
            return None
        month = rec.get("month") or {}
        if self._metric == "balance":
            return rec.get("balance")
        if self._metric == "last_day_usage":
            return rec.get("last_day_usage")
        if self._metric == "last_day_cost":
            return rec.get("last_day_cost")
        if self._metric == "month_usage":
            return month.get("usage")
        if self._metric == "month_cost":
            return month.get("cost")
        if self._metric == "month_estimate":
            return rec.get("month_estimate")
        if self._metric == "tier":
            return month.get("tier_name")
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        rec = self._bridge.record(self._uid)
        if not rec:
            return None
        month = rec.get("month") or {}
        bal = rec.get("balance_detail") or {}
        if self._metric == "balance":
            return {
                k: v
                for k, v in {
                    "as_of": bal.get("as_of"),
                    "prepay_balance": bal.get("prepay_balance"),
                    "history_owe": bal.get("history_owe"),
                    "penalty": bal.get("penalty"),
                    "statistic_usage_id": rec.get("statistic_usage_id"),
                    "statistic_cost_id": rec.get("statistic_cost_id"),
                    "synced_at": rec.get("synced_at"),
                }.items()
                if v is not None
            }
        if self._metric == "last_day_usage":
            date = rec.get("last_day_date")
            return {"last_day_date": date} if date is not None else None
        if self._metric == "last_day_cost":
            attrs = {
                k: v
                for k, v in {
                    "last_day_date": rec.get("last_day_date"),
                    "last_day_usage": rec.get("last_day_usage"),
                    "last_day_cost_estimated": rec.get("last_day_cost_estimated"),
                }.items()
                if v is not None
            }
            return attrs or None
        history = list(rec.get("monthly_history") or ())
        if self._metric == "month_usage":
            attrs = {
                k: month.get(k)
                for k in ("month", "days_covered", "projected_usage", "period_usage", "year_usage")
                if month.get(k) is not None
            }
            if history:
                attrs["monthly_history"] = history
                attrs["monthly_usage"] = {
                    h["month"]: h["usage"] for h in history if h.get("month") and h.get("usage") is not None
                }
            return attrs
        if self._metric == "month_cost":
            attrs = {
                k: month.get(k)
                for k in ("month", "avg_price", "projected_cost", "period_cost", "year_usage")
                if month.get(k) is not None
            }
            if history:
                attrs["monthly_history"] = history
                attrs["monthly_cost"] = {
                    h["month"]: h["cost"] for h in history if h.get("month") and h.get("cost") is not None
                }
            return attrs
        if self._metric == "month_estimate":
            return {
                k: month.get(k)
                for k in ("month", "projected_cost", "projected_usage")
                if month.get(k) is not None
            }
        if self._metric == "tier":
            attrs = {
                k: month.get(k)
                for k in ("tier", "tier_limit", "to_next_tier", "tariff", "prices", "annual_tier", "year_usage")
                if month.get(k) is not None
            }
            prices = month.get("prices") or {}
            for cn, en in _PRICE_BREAKDOWN_KEYS:
                if prices.get(cn) is not None:
                    attrs[en] = prices[cn]
            return attrs
        return None

    def _comparable_snap(self) -> tuple[bool, Any, Any, dict[str, Any] | None]:
        attrs = self.extra_state_attributes
        if isinstance(attrs, dict) and "synced_at" in attrs:
            attrs = {k: v for k, v in attrs.items() if k != "synced_at"}
        return (self.available, self.native_value, self.last_reset, attrs)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._last_snap = self._comparable_snap()

    @callback
    def notify_state(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        snap = self._comparable_snap()
        if snap == getattr(self, "_last_snap", None):
            return
        self._last_snap = snap
        self.async_write_ha_state()


from .base import EcosystemAdapter


class SgccSensorBridge(EcosystemAdapter):
    """Manages native HA sensor entities backed by :class:`SgccHub` snapshots."""

    @property
    def ecosystem_id(self) -> str:
        return "sgcc_sensor"

    @property
    def is_ecosystem_active(self) -> bool:
        return bool(not self._closed and self._unsub is not None)

    def __init__(
        self,
        hub: Any,
        async_add_entities: Callable[[list[Entity]], None],
        initial_records: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._hub = hub
        self._add_entities = async_add_entities
        self._records: dict[str, dict[str, Any]] = dict(initial_records or {})
        self._entities: dict[str, list[UniHomeSgccSensor]] = {}
        self._closed = False
        self._refresh_task: asyncio.Task[Any] | None = None
        self._refresh_pending = False
        self._unsub = hub.add_listener(self._on_sync)
        self._ensure_entities(self._records)

    def record(self, uid: str) -> dict[str, Any] | None:
        return self._records.get(uid)

    def _ensure_entities(self, records: dict[str, dict[str, Any]]) -> list[Entity]:
        if self._closed:
            return []
        to_add: list[Entity] = []
        for uid in sorted(records):
            if uid in self._entities:
                continue
            ents = [
                UniHomeSgccSensor(self, uid, desc)
                for desc in _SGCC_METRICS
            ]
            self._entities[uid] = ents
            to_add.extend(ents)
        if to_add:
            self._add_entities(to_add)
        return to_add

    def _on_refresh_done(self, task: asyncio.Task[Any]) -> None:
        if self._refresh_task is task:
            self._refresh_task = None
        if self._refresh_pending and not self._closed:
            self._refresh_pending = False
            self._on_sync()

    @callback
    def _on_sync(self) -> None:
        if self._closed:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            self._refresh_pending = True
            return
        hass = getattr(self._hub, "hass", None)
        async_task = getattr(hass, "async_create_task", None)
        if callable(async_task):
            task = async_task(self.async_refresh())
            if isinstance(task, asyncio.Task):
                self._refresh_task = task
                task.add_done_callback(self._on_refresh_done)

    async def async_refresh(self) -> None:
        if self._closed:
            return
        try:
            records = await self._hub._run_blocking(self._hub.account_records)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.debug("sgcc sensor refresh failed", exc_info=True)
            return
        if self._closed:
            return
        self._records = dict(records or {})
        self._ensure_entities(self._records)
        for ents in self._entities.values():
            for ent in ents:
                ent.notify_state()

    def close(self) -> None:
        self._closed = True
        self._refresh_pending = False
        unsub, self._unsub = self._unsub, None
        if callable(unsub):
            unsub()
        task, self._refresh_task = self._refresh_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()


async def async_setup_sgcc_sensors(
    hass: Any,
    entry: Any,
    async_add_entities: Callable[[list[Entity]], None],
) -> SgccSensorBridge | None:
    """Create SGCC entities for cached accounts and track future SGCC syncs."""
    rt = getattr(entry, "runtime_data", None)
    sgcc = getattr(rt, "sgcc", None)
    if sgcc is None:
        return None
    try:
        records = await sgcc._run_blocking(sgcc.account_records)
    except Exception:
        records = {}
    bridge = SgccSensorBridge(sgcc, async_add_entities, initial_records=records)
    rt.sgcc_bridge = bridge
    return bridge
