"""Vacuum platform with native room discovery and map-safe area cleaning."""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import timedelta
from math import isfinite
from typing import Any

from homeassistant.components.vacuum import (
    Segment,
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from ._platform_helpers import (
    action_feature_flags,
    lookup_role_method,
    make_platform_setup,
    role_describe_prop,
)
from .core.vacuum_config import (
    find_action,
    find_property,
    read_properties,
    resolve_cloud_api,
    resolve_vacuum_config,
    template_attrs,
)
from .core.vacuum_map import VacuumMapSource, vacuum_map_cloud_scope
from .core.vacuum_rooms import (
    action_outputs,
    map_identity,
    map_prefix,
    normalize_rooms,
    parse_action_spec,
    parse_maybe_json,
    template_attr_refs,
)
from .entity import UniHomeEntity, first_keyword

_LOG = logging.getLogger(__name__)
_WORKING_ACTIVITIES = frozenset({VacuumActivity.CLEANING.value, VacuumActivity.RETURNING.value})
_MAP_SOURCES_KEY = "_vacuum_map_sources"
_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")

_WORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("error", "fault", "abnormal"), "error"),
    (
        (
            "go charging", "gocharging", "gochargebreak", "go charge break", "gowash",
            "go wash", "returning", "go home", "go back", "findcharger",
        ),
        "returning",
    ),
    (("exit charging", "clean completed", "clean complete"), "idle"),
    (("charging", "charged", "dock", "full"), "docked"),
    (("pause",), "paused"),
    (
        (
            "sweep", "clean", "mop", "working", "busy", "washbreak", "wash break",
            "multitaskstationworking", "stationworking", "washing", "mopping",
            "selfcleaning", "buildingmap", "building map", "relocation", "remote",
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
_ROOM_PROPERTY_NAMES = ("room-information", "room-info", "room-list")
_ROOM_CLEAN_ACTION_NAMES = (
    "start-vacuum-room-sweep",
    "start-room-clean",
    "start-clean-room",
    "start-room-sweep",
    "start-segment-clean",
    "set-room-clean",
)
_ROOM_REFRESH_ACTION_NAMES = ("get-room-configs", "get-map-room-list", "get-room-list")
_MAP_ID_PROPERTY_NAMES = ("current-map-id", "cur-map-id", "map-id")


def activity_word(description: str) -> str | None:
    """Map model-specific vacuum status text to Home Assistant activity values."""
    low = description.strip().lower()
    if low == "off":
        return "idle"
    if low == "back":
        return "returning"
    spaced = _CAMEL_RE.sub(r"\1 \2", description).strip().lower()
    return first_keyword(low if spaced == low else f"{low} {spaced}", _WORDS)


def _source_for(entity: UniHomeEntity) -> VacuumMapSource:
    sources = getattr(entity.rt, _MAP_SOURCES_KEY, None)
    if not isinstance(sources, dict):
        sources = {}
        setattr(entity.rt, _MAP_SOURCES_KEY, sources)
    source = sources.get(entity.did)
    if source is None:
        source = VacuumMapSource(entity.hass)
        sources[entity.did] = source
    source.users += 1
    return source


def _release_source(entity: UniHomeEntity, source: VacuumMapSource | None) -> None:
    if source is None:
        return
    source.users -= 1
    if source.users > 0:
        return
    source.clear()
    sources = getattr(entity.rt, _MAP_SOURCES_KEY, None)
    if isinstance(sources, dict) and sources.get(entity.did) is source:
        sources.pop(entity.did, None)


class UniHomeVacuum(UniHomeEntity, StateVacuumEntity):
    """A UniHome vacuum with capability-driven native room cleaning."""

    __slots__ = (
        "_cfg",
        "_map_auto_epoch",
        "_map_auto_waiter",
        "_map_data",
        "_map_data_key",
        "_map_epoch",
        "_map_interval",
        "_map_name",
        "_map_name_action",
        "_map_name_action_params",
        "_map_name_props",
        "_map_output",
        "_map_source",
        "_map_stop",
        "_map_tick_task",
        "_map_working",
        "_room_action",
        "_room_action_params",
        "_room_cache",
        "_room_clean_action",
        "_room_clean_params",
        "_room_map_id_props",
        "_room_map_id_refs_valid",
        "_room_property",
        "_room_refresh_action",
        "_room_refresh_params",
        "_rooms_template",
        "_status_writable",
        "_stop_action",
    )

    _unrecorded_attributes = UniHomeEntity._unrecorded_attributes | frozenset({"battery_level", "map_data"})

    fan_speed = role_describe_prop("fan_level")
    async_set_fan_speed = lookup_role_method("fan_level", "fan_speed")

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._cfg = resolve_vacuum_config(self)
        self._map_source: VacuumMapSource | None = None
        self._map_name: Any = None
        self._map_name_action = None
        self._map_name_action_params: list[Any] | None = None
        self._map_name_props: list[Any] | None = []
        map_name_refs = template_attr_refs(self._cfg.get("vacuum_map_name"))
        if map_name_refs is None:
            self._map_name_props = None
        else:
            for attr_name in map_name_refs:
                prop = find_property(self, attr_name)
                if prop is None:
                    self._map_name_props = None
                    break
                if prop not in self._map_name_props:
                    self._map_name_props.append(prop)
        self._map_output: Any = None
        self._map_interval = timedelta(0)
        self._map_stop: Any = None
        self._map_working = False
        self._map_data: dict[str, Any] | None = None
        self._map_data_key: tuple[Any, ...] | None = None
        self._map_epoch = 0
        self._map_auto_epoch = 0
        self._map_auto_waiter: tuple[int, int] | None = None
        self._map_tick_task: asyncio.Task[None] | None = None
        self._room_cache: list[Segment] | None = None
        self._rooms_template = self._cfg.get("vacuum_rooms_template")

        room_action_name, self._room_action_params = parse_action_spec(self._cfg.get("vacuum_room_action"))
        clean_action_name, self._room_clean_params = parse_action_spec(self._cfg.get("vacuum_room_clean_action"))
        configured_room_property = self._cfg.get("vacuum_room_property")
        has_configured_map_rooms = (
            self._cfg.get("vacuum_map_type") == "interim_file"
            and isinstance(self._cfg.get("vacuum_map_name"), str)
            and bool(str(self._cfg.get("vacuum_map_name")).strip())
        )
        self._room_property = find_property(
            self,
            configured_room_property,
            (
                ()
                if configured_room_property is not None or has_configured_map_rooms
                else _ROOM_PROPERTY_NAMES
            ),
        )
        self._room_refresh_action = find_action(self, room_action_name, _ROOM_REFRESH_ACTION_NAMES)
        self._room_clean_action = find_action(self, clean_action_name, _ROOM_CLEAN_ACTION_NAMES)
        self._stop_action = find_action(self, self._cfg.get("vacuum_stop_action"))
        self._room_map_id_props: list[Any] = []
        generic_map_prop = find_property(self, None, _MAP_ID_PROPERTY_NAMES)
        if generic_map_prop is not None:
            self._room_map_id_props.append(generic_map_prop)
        refs = template_attr_refs(self._cfg.get("vacuum_map_id"))
        self._room_map_id_refs_valid = refs is not None
        for ref_name in refs or ():
            prop = find_property(self, ref_name)
            if prop is None:
                self._room_map_id_refs_valid = False
            elif prop not in self._room_map_id_props:
                self._room_map_id_props.append(prop)

        status_prop = self.role_prop("status")
        self._status_writable = bool(status_prop and getattr(status_prop, "writable", False))
        features = action_feature_flags(
            self,
            VacuumEntityFeature.STATE | VacuumEntityFeature.START,
            (
                ("stop", VacuumEntityFeature.STOP),
                ("pause", VacuumEntityFeature.PAUSE),
                ("dock", VacuumEntityFeature.RETURN_HOME),
            ),
        )
        if self._stop_action is not None:
            features |= VacuumEntityFeature.STOP
        if self.has_action("locate"):
            features |= VacuumEntityFeature.LOCATE
        if self._status_writable:
            for operation, feature in (
                ("stop", VacuumEntityFeature.STOP),
                ("pause", VacuumEntityFeature.PAUSE),
                ("dock", VacuumEntityFeature.RETURN_HOME),
            ):
                if self._status_value_for(operation) is not None:
                    features |= feature
        fan_list = self.vlist_descriptions("fan_level")
        self._attr_fan_speed_list = fan_list
        if fan_list:
            features |= VacuumEntityFeature.FAN_SPEED
        has_map_rooms = (
            self._cfg.get("vacuum_map_type") == "interim_file"
            and isinstance(self._cfg.get("vacuum_map_name"), str)
            and bool(str(self._cfg.get("vacuum_map_name")).strip())
        )
        if self._room_clean_action is not None and (self._room_property is not None or has_map_rooms):
            features |= VacuumEntityFeature.CLEAN_AREA
        self._attr_supported_features = features

    def _status_value_for(self, operation: str) -> Any | None:
        words = _STATUS_WRITE_WORDS.get(operation, ())
        for value, description in self.vlist("status"):
            if any(word in description.strip().lower() for word in words):
                return value
        return None

    async def _run_or_status(self, action_role: str, fallback_action: str | None = None) -> None:
        if action_role == "stop" and self._stop_action is not None:
            await self._call_action(self._stop_action)
            return
        if self.has_action(action_role):
            await self.async_run_action(action_role)
            return
        if self._status_writable and (value := self._status_value_for(action_role)) is not None:
            await self.async_set_roles({"status": value})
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
        value = self.pv("status")
        if value is None:
            return None
        text = self.describe("status", value)
        if text is None and isinstance(value, str):
            text = value
        return activity_word(text or "")

    @property
    def activity(self) -> VacuumActivity | None:
        word = self._word()
        return VacuumActivity(word) if word else None

    def _render(self, template: str, context: dict[str, Any], *, parse_result: bool = True) -> Any:
        from homeassistant.exceptions import TemplateError
        from homeassistant.helpers.template import Template

        try:
            return Template(template, self.hass).async_render(context, parse_result=parse_result)
        except TemplateError:
            _LOG.debug("Vacuum template failed for %s", self.did)
            return None

    def _action_input_props(self, action: Any) -> list[Any | None]:
        spec = self.rt.hub.spec_for(self.did)
        service = spec.services.get(action.siid) if spec is not None else None
        return [service.properties.get(piid) if service is not None else None for piid in action.in_]

    def _render_action_params(
        self, action: Any, configured: list[Any] | None, context: dict[str, Any]
    ) -> list[Any] | None:
        if configured is None:
            return []
        inputs = self._action_input_props(action)
        if len(configured) != len(inputs):
            return None
        rendered: list[Any] = []
        for item, prop in zip(configured, inputs, strict=True):
            if isinstance(item, str) and ("{{" in item or "{%" in item):
                value = self._render(
                    item,
                    context,
                    parse_result=getattr(prop, "format", None) != "string",
                )
                if value is None:
                    return None
                rendered.append(value)
            else:
                rendered.append(item)
        return rendered

    async def _call_action(self, action: Any, params: Sequence[Any] = ()) -> dict[str, Any]:
        result = await self.rt.async_action(self.did, action.siid, action.aiid, tuple(params))
        if not isinstance(result, dict):
            raise HomeAssistantError("UniHome: vacuum action returned an invalid response")
        return result

    def _resolve_map_config(self) -> Mapping[str, Any]:
        try:
            return self._cfg
        except AttributeError:
            return resolve_vacuum_config(self)

    def _resolve_cloud_api(self) -> Any:
        return resolve_cloud_api(self.rt)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if not self._setup_vacuum_map():
            return
        self.async_on_remove(self._remove_vacuum_map)
        if self._map_output is None or not self._map_interval:
            return
        from homeassistant.helpers.event import async_track_state_change_event

        self.async_on_remove(
            async_track_state_change_event(self.hass, [self.entity_id], self._vacuum_map_state_changed)
        )
        state = self.hass.states.get(self.entity_id)
        if state is not None:
            self._sync_vacuum_map_state(state.state)

    def _setup_vacuum_map(self) -> bool:
        cfg = self._cfg
        if cfg.get("vacuum_map_type") != "interim_file":
            return False
        name = cfg.get("vacuum_map_name")
        if not isinstance(name, str) or not name.strip():
            _LOG.warning("Vacuum map requires vacuum_map_name")
            return False
        if self._map_name_props is None:
            _LOG.warning("Vacuum map name template has unknown or dynamic attributes")
            return False
        from homeassistant.helpers.template import Template

        self._map_name = Template(name, self.hass)
        output = cfg.get("vacuum_map_template")
        self._map_output = Template(output, self.hass) if isinstance(output, str) and output.strip() else None
        action_name, self._map_name_action_params = parse_action_spec(cfg.get("vacuum_map_name_action"))
        self._map_name_action = find_action(self, action_name) if action_name else None
        if action_name and self._map_name_action is None:
            _LOG.warning("Vacuum map name action was not found: %s", action_name)
            return False
        try:
            raw_interval = cfg.get("vacuum_map_interval", 10)
            if isinstance(raw_interval, bool):
                raise ValueError
            interval = float(raw_interval)
            if not isfinite(interval) or interval < 0:
                raise ValueError
            self._map_interval = timedelta(seconds=interval)
            if interval and self._map_interval < timedelta(seconds=1):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            _LOG.warning("Invalid vacuum_map_interval; map refresh disabled")
            return False
        self._map_source = _source_for(self)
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

    def _on_map_tick_done(self, task: asyncio.Task[Any]) -> None:
        if self._map_tick_task is task:
            self._map_tick_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("vacuum map tick failed for %s: %s", self.did, type(exc).__name__)

    @callback
    def _vacuum_map_tick(self, _now: Any = None) -> None:
        token = (self._map_epoch, self._map_auto_epoch)
        if self._map_auto_waiter == token:
            return
        self._map_auto_waiter = token
        if self._map_tick_task is not None and not self._map_tick_task.done():
            self._map_tick_task.cancel()
        task = self.hass.async_create_background_task(
            self._async_vacuum_map_tick(token), "unihome vacuum map tick"
        )
        self._map_tick_task = task
        if isinstance(task, asyncio.Task):
            task.add_done_callback(self._on_map_tick_done)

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
        source, self._map_source = self._map_source, None
        self._map_epoch += 1
        self._map_data = None
        self._map_data_key = None
        _release_source(self, source)

    def _map_context(
        self,
        *,
        action_results: list[Any] | None = None,
        fresh: Mapping[tuple[int, int], Any] | None = None,
    ) -> dict[str, Any]:
        api = self._resolve_cloud_api()
        _region, uid = vacuum_map_cloud_scope(api)
        return {
            "attrs": template_attrs(self, fresh),
            "uid": uid,
            "did": self.did,
            "action_results": action_results or [],
        }

    def _vacuum_map_request(
        self,
        action_results: list[Any] | None = None,
        fresh: Mapping[tuple[int, int], Any] | None = None,
    ) -> tuple[Any, str, str, str] | None:
        api = self._resolve_cloud_api()
        if api is None or self._map_name is None:
            return None
        region, uid = vacuum_map_cloud_scope(api)
        try:
            rendered = str(
                self._map_name.async_render(
                    self._map_context(action_results=action_results, fresh=fresh),
                    parse_result=False,
                )
            ).strip()
        except Exception:
            _LOG.debug("Vacuum map name template failed for %s", self.did)
            return None
        return (api, rendered, region, uid) if rendered else None

    async def _async_vacuum_map_request(self) -> tuple[Any, str, str, str] | None:
        if self._map_name_props is None:
            return None
        fresh = await read_properties(self, self._map_name_props)
        if fresh is None:
            return None
        if self._map_name_action is None:
            return self._vacuum_map_request(fresh=fresh)
        context = self._map_context(fresh=fresh)
        params = self._render_action_params(
            self._map_name_action, self._map_name_action_params, context
        )
        if params is None:
            return None
        try:
            result = await self._call_action(self._map_name_action, params)
        except HomeAssistantError:
            return None
        return self._vacuum_map_request(action_outputs(result), fresh=fresh)

    async def _async_fetch_map_object(self) -> tuple[tuple[Any, ...] | None, dict[str, Any] | None]:
        source = self._map_source
        if source is None:
            return None, None
        key = await self._async_vacuum_map_request()
        result = await source.async_request(key, self._map_interval.total_seconds() or 10.0)
        return key, result if isinstance(result, dict) else None

    async def _async_refresh_vacuum_map(self) -> None:
        if self._map_source is None or self._map_output is None or not self.available or not self._map_working:
            return
        epoch, auto_epoch = self._map_epoch, self._map_auto_epoch
        key, raw = await self._async_fetch_map_object()
        if raw is None or (epoch, auto_epoch) != (self._map_epoch, self._map_auto_epoch):
            return
        try:
            rendered = self._map_output.async_render({"map_obj": raw})
        except Exception:
            _LOG.debug("Vacuum map output template failed for %s", self.did)
            rendered = None
        self._publish_vacuum_map(rendered if isinstance(rendered, dict) and rendered else None, key)

    @callback
    def _publish_vacuum_map(
        self, data: dict[str, Any] | None, key: tuple[Any, ...] | None = None
    ) -> None:
        self._map_data_key = key if data is not None else None
        if self._map_data != data:
            self._map_data = data
            if getattr(self, "hass", None) is not None:
                self.async_write_ha_state()

    async def _configured_map_id(
        self, map_data: Any, fresh: Mapping[tuple[int, int], Any]
    ) -> str | int | None:
        configured = self._cfg.get("vacuum_map_id")
        if configured is None:
            found = map_identity(map_data)
            if found is not None:
                return found
            if self._room_map_id_props:
                return fresh.get((self._room_map_id_props[0].siid, self._room_map_id_props[0].piid))
            return None
        if not self._room_map_id_refs_valid:
            return None
        if isinstance(configured, str) and ("{{" in configured or "{%" in configured):
            value = self._render(
                configured,
                {"map_data": map_data, "attrs": template_attrs(self, fresh)},
            )
        else:
            value = configured
        if isinstance(value, str):
            value = value.strip()
        return value if type(value) in (str, int) and value != "" else None

    async def _async_room_snapshot(self) -> tuple[Any, str | int | None] | None:
        if self._room_property is not None:
            if self._room_refresh_action is not None:
                context = {"attrs": template_attrs(self), "did": self.did}
                params = self._render_action_params(
                    self._room_refresh_action, self._room_action_params, context
                )
                if params is None:
                    return None
                try:
                    await self._call_action(self._room_refresh_action, params)
                except HomeAssistantError:
                    return None
            props = [self._room_property, *self._room_map_id_props]
            fresh = await read_properties(self, props)
            if fresh is None:
                return None
            raw = fresh[(self._room_property.siid, self._room_property.piid)]
            map_id = await self._configured_map_id(None, fresh)
            if self._cfg.get("vacuum_map_id") is not None and map_id is None:
                return None
            return parse_maybe_json(raw), map_id
        if self._map_source is None:
            return None
        _key, raw = await self._async_fetch_map_object()
        if raw is None:
            return None
        fresh = await read_properties(self, self._room_map_id_props)
        if fresh is None:
            return None
        map_id = await self._configured_map_id(raw, fresh)
        if self._cfg.get("vacuum_map_id") is not None and map_id is None:
            return None
        return raw, map_id

    async def _async_discover_rooms(self) -> list[tuple[Segment, str]] | None:
        snapshot = await self._async_room_snapshot()
        if snapshot is None:
            return None
        raw, map_id = snapshot
        if isinstance(self._rooms_template, str) and self._rooms_template.strip():
            raw = self._render(
                self._rooms_template,
                {
                    "room_data": raw,
                    "map_data": raw if isinstance(raw, Mapping) else self._map_data,
                    "attrs": template_attrs(self),
                },
            )
        rooms = normalize_rooms(raw)
        if rooms is None:
            return None
        prefix = map_prefix(map_id)
        group = str(map_id) if prefix is not None else None
        return [
            (Segment(id=f"{prefix or ''}{room_id}", name=name, group=group), room_id)
            for room_id, name in rooms
        ]

    async def async_get_segments(self) -> list[Segment]:
        """Return fresh cleanable rooms, retaining the last valid list on transient failures."""
        rows = await self._async_discover_rooms()
        if rows is None:
            return list(self._room_cache or ())
        segments = [segment for segment, _room_id in rows]
        self._room_cache = segments
        try:
            last_seen = self.last_seen_segments
        except RuntimeError:
            last_seen = None
        if last_seen is not None and last_seen != segments:
            self.async_create_segments_issue()
        return list(segments)

    async def _async_prepare_room_clean(self) -> bool:
        configured = self._cfg.get("vacuum_room_clean_prepare")
        if configured is None:
            return False
        steps = configured if isinstance(configured, list) else [configured]
        operations: list[tuple[str, Any, Any, float, bool]] = []
        for step in steps:
            if not isinstance(step, Mapping):
                raise HomeAssistantError("Invalid vacuum room-clean preparation")
            delay = step.get("delay", 0)
            if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not isfinite(delay) or delay < 0:
                raise HomeAssistantError("Invalid vacuum room-clean preparation delay")
            ignore = step.get("ignore_error", False)
            if type(ignore) is not bool:
                raise HomeAssistantError("Invalid vacuum room-clean preparation")
            if "property" in step and "action" not in step and "value" in step:
                prop = find_property(self, step.get("property"))
                if prop is None or not prop.writable:
                    raise HomeAssistantError("Vacuum room-clean preparation property was not found")
                operations.append(("property", prop, step["value"], float(delay), False))
            elif "action" in step and "property" not in step:
                action = find_action(self, step.get("action"))
                params = step.get("params", [])
                if action is None or not isinstance(params, list) or len(params) != len(action.in_):
                    raise HomeAssistantError("Vacuum room-clean preparation action is invalid")
                operations.append(("action", action, params, float(delay), ignore))
            else:
                raise HomeAssistantError("Invalid vacuum room-clean preparation")
        for kind, target, value, delay, ignore in operations:
            try:
                if kind == "property":
                    await self.rt.async_set(self.did, {(target.siid, target.piid): value})
                else:
                    await self._call_action(target, value)
            except Exception:
                if not ignore:
                    raise
            if delay:
                await asyncio.sleep(delay)
        return bool(operations)

    async def async_clean_segments(self, segment_ids: list[str], **kwargs: Any) -> None:
        """Clean rooms only after matching their full identities to the current map."""
        requested = list(dict.fromkeys(str(segment_id).strip() for segment_id in segment_ids if str(segment_id).strip()))
        if not requested:
            return
        if self._room_clean_action is None:
            raise HomeAssistantError("Vacuum room cleaning is not supported")
        rows = await self._async_discover_rooms()
        if rows is None:
            raise HomeAssistantError("Cannot verify rooms on the current vacuum map")
        current = {segment.id: room_id for segment, room_id in rows}
        if any(segment_id not in current for segment_id in requested):
            raise HomeAssistantError("Cannot verify rooms on the current vacuum map")
        room_ids = [current[segment_id] for segment_id in requested]
        context = {"area_ids": room_ids, "segment_ids": room_ids}
        if self._room_clean_params is None:
            inputs = self._action_input_props(self._room_clean_action)
            if len(inputs) == 1 and getattr(inputs[0], "format", None) == "string":
                params: list[Any] | None = [",".join(room_ids)]
            elif not inputs:
                params = []
            else:
                params = None
        else:
            params = self._render_action_params(
                self._room_clean_action, self._room_clean_params, context
            )
        if params is None:
            raise HomeAssistantError("Vacuum room-clean action parameters are invalid")
        prepared = await self._async_prepare_room_clean()
        if prepared:
            fresh = await self._async_discover_rooms()
            if fresh is None or any(segment_id not in {segment.id for segment, _ in fresh} for segment_id in requested):
                raise HomeAssistantError("Vacuum map changed while preparing room cleaning")
        await self._call_action(self._room_clean_action, params)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs: dict[str, Any] = {}
        battery = self.pv("battery")
        if battery is not None:
            attrs["battery_level"] = battery
        if self._map_data is not None:
            attrs["map_data"] = self._map_data
        return attrs or None


async_setup_entry = make_platform_setup("vacuum", UniHomeVacuum)
