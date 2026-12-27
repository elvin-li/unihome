"""Vacuum platform."""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from math import isfinite
from time import monotonic
from typing import Any

from homeassistant.components.vacuum import StateVacuumEntity, VacuumActivity, VacuumEntityFeature
from homeassistant.core import callback

from unihome.core.types import TransportKind

from ._platform_helpers import (
    action_feature_flags,
    lookup_role_method,
    make_platform_setup,
    role_describe_prop,
)
from .core.vacuum_map import VacuumMapSource, vacuum_map_cloud_scope
from .entity import UniHomeEntity, first_keyword

_LOG = logging.getLogger(__name__)
_WORKING_ACTIVITIES = frozenset({VacuumActivity.CLEANING.value, VacuumActivity.RETURNING.value})
_MAP_SOURCES_KEY = "_vacuum_map_sources"

_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")

_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("error", "fault", "abnormal"), "error"),
    (
        (
            "go charging",
            "gocharging",
            "gochargebreak",
            "go charge break",
            "gowash",
            "go wash",
            "returning",
            "go home",
            "go back",
            "findcharger",
        ),
        "returning",
    ),
    (("exit charging", "clean completed", "clean complete"), "idle"),
    (("charging", "charged", "dock", "full"), "docked"),
    (("pause",), "paused"),
    (
        (
            "sweep",
            "clean",
            "mop",
            "working",
            "busy",
            "washbreak",
            "wash break",
            "multitaskstationworking",
            "stationworking",
            "washing",
            "mopping",
            "selfcleaning",
            "buildingmap",
            "building map",
            "relocation",
            "remote",
        ),
        "cleaning",
    ),
    (("idle", "sleep", "standby", "wait", "dormant", "shutdown"), "idle"),
)

_STATUS_WRITE_WORDS: dict[str, tuple[str, ...]] = {
    "start": ("sweep", "clean", "work", "start"),
    "stop": ("idle", "stop", "standby"),
    "pause": ("pause",),
    "dock": ("go charging", "gocharging", "return", "charging", "dock"),
}


def activity_word(description: str) -> str | None:
    low = description.strip().lower()
    if low == "off":
        return "idle"
    if low == "back":
        return "returning"
    spaced = _CAMEL_RE.sub(r"\1 \2", description).strip().lower()
    combined = low if spaced == low else f"{low} {spaced}"
    return first_keyword(combined, _WORDS)


class UniHomeVacuum(UniHomeEntity, StateVacuumEntity):
    __slots__ = (
        "_map_auto_epoch",
        "_map_auto_waiter",
        "_map_data",
        "_map_data_key",
        "_map_epoch",
        "_map_interval",
        "_map_name",
        "_map_output",
        "_map_source",
        "_map_stop",
        "_map_tick_task",
        "_map_working",
        "_status_writable",
    )

    _unrecorded_attributes = UniHomeEntity._unrecorded_attributes | frozenset({"battery_level", "map_data"})

    fan_speed = role_describe_prop("fan_level")
    async_set_fan_speed = lookup_role_method("fan_level", "fan_speed")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._map_source: VacuumMapSource | None = None
        self._map_name: Any = None
        self._map_output: Any = None
        self._map_interval: timedelta = timedelta(0)
        self._map_stop: Any = None
        self._map_working = False
        self._map_data: dict[str, Any] | None = None
        self._map_data_key: tuple[Any, ...] | None = None
        self._map_epoch = 0
        self._map_auto_epoch = 0
        self._map_auto_waiter: tuple[int, int] | None = None
        self._map_tick_task: asyncio.Task[None] | None = None
        st_prop = self.role_prop("status")
        self._status_writable = bool(st_prop and getattr(st_prop, "writable", False))
        f = action_feature_flags(
            self,
            VacuumEntityFeature.STATE | VacuumEntityFeature.START,
            (
                ("stop", VacuumEntityFeature.STOP),
                ("pause", VacuumEntityFeature.PAUSE),
                ("dock", VacuumEntityFeature.RETURN_HOME),
            ),
        )
        if self.has_action("locate"):
            f |= VacuumEntityFeature.LOCATE
        if self._status_writable:
            if self._status_value_for("stop") is not None:
                f |= VacuumEntityFeature.STOP
            if self._status_value_for("pause") is not None:
                f |= VacuumEntityFeature.PAUSE
            if self._status_value_for("dock") is not None:
                f |= VacuumEntityFeature.RETURN_HOME
        fan_list = self.vlist_descriptions("fan_level")
        self._attr_fan_speed_list = fan_list
        if fan_list:
            f |= VacuumEntityFeature.FAN_SPEED
        self._attr_supported_features = f

    def _status_value_for(self, op: str) -> Any | None:
        words = _STATUS_WRITE_WORDS.get(op, ())
        for val, desc in self.vlist("status"):
            low = desc.strip().lower()
            if any(w in low for w in words):
                return val
        return None

    async def _run_or_status(self, action_role: str, fallback_action: str | None = None) -> None:
        if self.has_action(action_role):
            await self.async_run_action(action_role)
            return
        if self._status_writable:
            val = self._status_value_for(action_role)
            if val is not None:
                await self.async_set_roles({"status": val})
                return
        if fallback_action and self.has_action(fallback_action):
            await self.async_run_action(fallback_action)

    async def async_start(self, **kwargs: Any) -> None:
        await self._run_or_status("start")

    async def async_stop(self, **kwargs: Any) -> None:
        await self._run_or_status("stop", "pause")

    async def async_pause(self, **kwargs: Any) -> None:
        await self._run_or_status("pause", "stop")

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self._run_or_status("dock")

    async def async_locate(self, **kwargs: Any) -> None:
        await self.async_run_action("locate")

    def _word(self) -> str | None:
        v = self.pv("status")
        if v is None:
            return None
        text = self.describe("status", v)
        if text is None and isinstance(v, str):
            text = v
        return activity_word(text or "")

    @property
    def activity(self) -> Any:
        w = self._word()
        return VacuumActivity(w) if w else None

    def _resolve_map_config(self) -> Mapping[str, Any]:
        cfg: dict[str, Any] = {}
        opts = self.desc_opts
        if isinstance(opts, Mapping):
            for k in ("vacuum_map_type", "vacuum_map_name", "vacuum_map_template", "vacuum_map_interval"):
                if k in opts:
                    cfg[k] = opts[k]
        opt_fn = getattr(self.rt, "option", None)
        customizes = opt_fn("customizes") if callable(opt_fn) else None
        if isinstance(customizes, Mapping):
            hub = getattr(self.rt, "hub", None)
            info = hub.device(self.did) if hub is not None and callable(getattr(hub, "device", None)) else None
            model = str(getattr(info, "model", "") or "").strip()
            sources: list[Any] = []
            models_map = customizes.get("models")
            if isinstance(models_map, Mapping) and model:
                sources.append(models_map.get(model))
            if model:
                sources.append(customizes.get(model))
            sources.append(customizes.get(self.did))
            for src in sources:
                if not isinstance(src, Mapping):
                    continue
                for k in ("vacuum_map_type", "vacuum_map_name", "vacuum_map_template", "vacuum_map_interval"):
                    if k in src:
                        cfg[k] = src[k]
        return cfg

    def _resolve_cloud_api(self) -> Any:
        router = getattr(self.rt, "router", None)
        transports = getattr(router, "transports", None) if router is not None else None
        if not transports:
            return None
        for tr in transports:
            if getattr(tr, "kind", None) is TransportKind.CLOUD_HTTP:
                api = getattr(tr, "api", None)
                if api is not None and callable(getattr(api, "get_interim_file_url", None)):
                    return api
        return None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if not self._setup_vacuum_map():
            return
        from homeassistant.helpers.event import async_track_state_change_event

        self.async_on_remove(self._remove_vacuum_map)
        self.async_on_remove(
            async_track_state_change_event(self.hass, [self.entity_id], self._vacuum_map_state_changed)
        )
        state = self.hass.states.get(self.entity_id)
        if state is not None:
            self._sync_vacuum_map_state(state.state)

    def _setup_vacuum_map(self) -> bool:
        cfg = self._resolve_map_config()
        if cfg.get("vacuum_map_type") != "interim_file":
            return False
        name = cfg.get("vacuum_map_name")
        output = cfg.get("vacuum_map_template")
        if not all(isinstance(tpl, str) and tpl.strip() for tpl in (name, output)):
            _LOG.warning("Vacuum map requires both vacuum_map_name and vacuum_map_template")
            return False
        try:
            raw_interval = cfg.get("vacuum_map_interval", 10)
            if isinstance(raw_interval, bool):
                raise ValueError
            interval = float(raw_interval)
            if not isfinite(interval) or interval < 0:
                raise ValueError
            delta = timedelta(seconds=interval)
            if interval and delta < timedelta(seconds=1):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            _LOG.warning("Invalid vacuum_map_interval; map refresh disabled")
            return False
        if not delta:
            return False
        from homeassistant.helpers.template import Template

        self._map_name = Template(name, self.hass)
        self._map_output = Template(output, self.hass)
        self._map_interval = delta
        sources = getattr(self.rt, _MAP_SOURCES_KEY, None)
        if not isinstance(sources, dict):
            sources = {}
            setattr(self.rt, _MAP_SOURCES_KEY, sources)
        source = sources.get(self.did)
        if source is None:
            source = VacuumMapSource(self.hass)
            sources[self.did] = source
        self._map_source = source
        source.users += 1
        self._map_stop = None
        self._map_working = False
        return True

    @callback
    def _vacuum_map_state_changed(self, event: Any) -> None:
        new_state = event.data.get("new_state")
        self._sync_vacuum_map_state(new_state.state if new_state is not None else "unavailable")

    @callback
    def _sync_vacuum_map_state(self, state: str) -> None:
        if self._map_source is None:
            return
        working = state in _WORKING_ACTIVITIES and bool(self._map_interval)
        if working != self._map_working:
            self._map_working = working
            self._map_auto_epoch += 1
            if working:
                from homeassistant.helpers.event import async_track_time_interval

                self._publish_vacuum_map(None)
                if self._map_stop is not None:
                    self._map_stop()
                self._map_stop = async_track_time_interval(
                    self.hass, self._vacuum_map_tick, self._map_interval, cancel_on_shutdown=True
                )
                self._vacuum_map_tick()
            elif self._map_stop is not None:
                self._map_stop()
                self._map_stop = None
        if state == "unavailable":
            self._map_epoch += 1
            if self._map_source.users == 1:
                self._map_source.clear()
            self._publish_vacuum_map(None)
        elif not working and self._map_data is not None and self._map_data_key != self._vacuum_map_request():
            self._publish_vacuum_map(None)

    @callback
    def _vacuum_map_tick(self, _now: Any = None) -> None:
        token = (self._map_epoch, self._map_auto_epoch)
        if self._map_auto_waiter == token:
            return
        self._map_auto_waiter = token
        if self._map_tick_task is not None and not self._map_tick_task.done():
            self._map_tick_task.cancel()
        self._map_tick_task = self.hass.async_create_background_task(
            self._async_vacuum_map_tick(token), "unihome vacuum map tick"
        )

    async def _async_vacuum_map_tick(self, token: tuple[int, int]) -> None:
        try:
            if token == (self._map_epoch, self._map_auto_epoch):
                await self._async_refresh_vacuum_map()
        finally:
            if self._map_auto_waiter == token:
                self._map_auto_waiter = None

    @callback
    def _remove_vacuum_map(self) -> None:
        if self._map_stop is not None:
            self._map_stop()
            self._map_stop = None
        if self._map_tick_task is not None and not self._map_tick_task.done():
            self._map_tick_task.cancel()
        self._map_tick_task = None
        source = self._map_source
        self._map_source = None
        self._map_epoch += 1
        self._map_data = None
        self._map_data_key = None
        if source is None:
            return
        source.users -= 1
        if source.users <= 0:
            source.clear()
            sources = getattr(self.rt, _MAP_SOURCES_KEY, None)
            if isinstance(sources, dict) and sources.get(self.did) is source:
                sources.pop(self.did, None)

    def _vacuum_map_request(self) -> tuple[Any, str, str, str] | None:
        api = self._resolve_cloud_api()
        if api is None:
            return None
        from homeassistant.exceptions import TemplateError

        region, uid = vacuum_map_cloud_scope(api)
        attrs = dict(self.extra_state_attributes or {})
        try:
            rendered = str(
                self._map_name.async_render(
                    {"attrs": attrs, "uid": uid, "did": self.did}, parse_result=False
                )
            ).strip()
        except TemplateError:
            _LOG.debug("Vacuum map name template failed for %s", self.did)
            return None
        return (api, rendered, region, uid) if rendered else None

    async def _async_refresh_vacuum_map(self) -> None:
        source = self._map_source
        if source is None or not self.available or not self._map_working:
            return
        epoch, auto_epoch = self._map_epoch, self._map_auto_epoch

        def _can_publish() -> bool:
            state = self.hass.states.get(self.entity_id)
            working = self._map_working if state is None else state.state in _WORKING_ACTIVITIES
            return (
                self._map_source is source
                and self.available
                and working
                and self._map_epoch == epoch
                and self._map_auto_epoch == auto_epoch
            )

        key = self._vacuum_map_request()
        if self._map_data_key != key:
            self._publish_vacuum_map(None)
        if key is None:
            return
        task = source.task
        if task is not None and not task.done():
            if source.key != key:
                return
        else:
            if source.key != key:
                if source.key is None or source.key[2:] != key[2:]:
                    source.rate_limit_until = 0.0
                source.key = key
                source.retry_at = 0.0
                source.failures = 0
            if monotonic() < max(source.retry_at, source.rate_limit_until):
                return
            task = source.task = self.hass.async_create_background_task(
                source.fetch(key[0], key[1], self._map_interval.total_seconds()),
                "unihome vacuum map download",
            )
            task.add_done_callback(source.release)
        generation = source.generation
        try:
            obj = await asyncio.shield(task)
        except asyncio.CancelledError:
            cur = asyncio.current_task()
            if not task.cancelled() or (cur is not None and cur.cancelling()):
                raise
            return
        if not _can_publish() or source.generation != generation:
            return
        result: dict[str, Any] | None = None
        if obj is not None and key == self._vacuum_map_request():
            from homeassistant.exceptions import TemplateError

            try:
                data = self._map_output.async_render({"map_obj": obj})
                if isinstance(data, dict) and data:
                    result = data
            except TemplateError:
                _LOG.debug("Vacuum map output template failed for %s", self.did)
        self._publish_vacuum_map(result, key)

    @callback
    def _publish_vacuum_map(self, data: dict[str, Any] | None, key: tuple[Any, ...] | None = None) -> None:
        self._map_data_key = key if data is not None else None
        if self._map_data != data:
            self._map_data = data
            if getattr(self, "hass", None) is not None:
                self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        b = self.pv("battery")
        if b is not None:
            out["battery_level"] = b
        if self._map_data is not None:
            out["map_data"] = self._map_data
        return out or None


async_setup_entry = make_platform_setup("vacuum", UniHomeVacuum)
