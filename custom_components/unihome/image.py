"""Image platform for lossless vacuum map snapshots."""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import callback

from ._platform_helpers import make_platform_setup
from ._util import run_blocking
from .core.vacuum_config import (
    find_action,
    resolve_cloud_api,
    resolve_vacuum_config,
    template_attrs,
)
from .core.vacuum_map import VacuumMapSource, vacuum_map_cloud_scope
from .core.vacuum_map_render import VacuumMapRenderError, render_map_png
from .core.vacuum_rooms import action_outputs, parse_action_spec
from .entity import UniHomeEntity, role_ref
from .vacuum import _release_source, _source_for, activity_word

_LOG = logging.getLogger(__name__)


class UniHomeVacuumMapImage(UniHomeEntity, ImageEntity):
    """A Home Assistant image entity backed by the shared vacuum map source."""

    __slots__ = (
        "_cfg",
        "_fetch_task",
        "_interval",
        "_map_data",
        "_map_name",
        "_map_name_action",
        "_map_name_action_params",
        "_map_source",
        "_png",
        "_stop_interval",
    )

    _attr_content_type = "image/png"
    _attr_name = None
    _attr_should_poll = False
    _attr_translation_key = "map"

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        ImageEntity.__init__(self, rt.hass)
        UniHomeEntity.__init__(self, rt, info, desc, use_device_name)
        self._attr_name = None
        self._cfg = resolve_vacuum_config(self)
        self._map_source: VacuumMapSource | None = None
        self._map_data: dict[str, Any] | None = None
        self._png: bytes | None = None
        self._map_name: Any = None
        self._map_name_action = None
        self._map_name_action_params: list[Any] | None = None
        self._fetch_task: asyncio.Task[None] | None = None
        self._stop_interval: Any = None
        self._interval = timedelta(seconds=10)

    async def async_added_to_hass(self) -> None:
        await UniHomeEntity.async_added_to_hass(self)
        name = self._cfg.get("vacuum_map_name")
        if not isinstance(name, str) or not name.strip():
            return
        from homeassistant.helpers.template import Template

        self._map_name = Template(name, self.hass)
        action_name, self._map_name_action_params = parse_action_spec(
            self._cfg.get("vacuum_map_name_action")
        )
        self._map_name_action = find_action(self, action_name) if action_name else None
        if action_name and self._map_name_action is None:
            return
        try:
            raw_interval = self._cfg.get("vacuum_map_interval", 10)
            if isinstance(raw_interval, bool):
                raise ValueError
            interval = float(raw_interval)
            if not isfinite(interval) or interval < 1:
                raise ValueError
            self._interval = timedelta(seconds=interval)
        except (TypeError, ValueError, OverflowError):
            _LOG.warning("Invalid vacuum map image interval for %s", self.did)
            return
        self._map_source = _source_for(self)
        self.async_on_remove(self._remove_map)
        self._schedule_fetch()
        self._sync_interval()

    @callback
    def _remove_map(self) -> None:
        if self._stop_interval is not None:
            self._stop_interval()
            self._stop_interval = None
        if self._fetch_task is not None and not self._fetch_task.done():
            self._fetch_task.cancel()
        self._fetch_task = None
        source, self._map_source = self._map_source, None
        self._map_data = None
        self._png = None
        _release_source(self, source)

    def _working(self) -> bool:
        value = self.pv("status")
        if value is None:
            return False
        text = self.describe("status", value)
        if text is None and isinstance(value, str):
            text = value
        return activity_word(text or "") in ("cleaning", "returning")

    @callback
    def _sync_interval(self) -> None:
        working = self._working()
        if working and self._stop_interval is None:
            from homeassistant.helpers.event import async_track_time_interval

            self._stop_interval = async_track_time_interval(
                self.hass, self._schedule_fetch, self._interval, cancel_on_shutdown=True
            )
        elif not working and self._stop_interval is not None:
            self._stop_interval()
            self._stop_interval = None

    def _on_push(self, kind: Any, payload: Any = None) -> None:
        super()._on_push(kind, payload)
        if kind == "prop" and payload == role_ref(self.desc, "status"):
            self._sync_interval()
            if self._working():
                self._schedule_fetch()

    def _on_fetch_done(self, task: asyncio.Task[Any]) -> None:
        if self._fetch_task is task:
            self._fetch_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("vacuum map image refresh failed for %s: %s", self.did, type(exc).__name__)

    @callback
    def _schedule_fetch(self, _now: Any = None) -> None:
        if self._map_source is None or (self._fetch_task is not None and not self._fetch_task.done()):
            return
        task = self.hass.async_create_background_task(
            self._async_fetch(), "unihome vacuum map image refresh"
        )
        self._fetch_task = task
        if isinstance(task, asyncio.Task):
            task.add_done_callback(self._on_fetch_done)

    def _context(self, action_results_value: list[Any] | None = None) -> dict[str, Any]:
        api = resolve_cloud_api(self.rt)
        _region, uid = vacuum_map_cloud_scope(api)
        return {
            "attrs": template_attrs(self),
            "uid": uid,
            "did": self.did,
            "action_results": action_results_value or [],
        }

    def _request(self, action_results_value: list[Any] | None = None) -> tuple[Any, str, str, str] | None:
        api = resolve_cloud_api(self.rt)
        if api is None or self._map_name is None:
            return None
        region, uid = vacuum_map_cloud_scope(api)
        try:
            name = str(
                self._map_name.async_render(
                    self._context(action_results_value), parse_result=False
                )
            ).strip()
        except Exception:
            return None
        return (api, name, region, uid) if name else None

    async def _async_request(self) -> tuple[Any, str, str, str] | None:
        if self._map_name_action is None:
            return self._request()
        configured = self._map_name_action_params
        if configured is None:
            params: list[Any] | None = []
        elif len(configured) == len(self._map_name_action.in_):
            params = configured
        else:
            params = None
        if params is None:
            return None
        try:
            result = await self.rt.async_action(
                self.did,
                self._map_name_action.siid,
                self._map_name_action.aiid,
                tuple(params),
            )
        except Exception:
            return None
        return self._request(action_outputs(result))

    async def _async_fetch(self) -> None:
        source = self._map_source
        if source is None:
            return
        key = await self._async_request()
        raw = await source.async_request(key, self._interval.total_seconds())
        if not isinstance(raw, dict):
            return
        try:
            png = await run_blocking(
                self.hass,
                render_map_png,
                raw,
                show_robot=self._cfg.get("vacuum_map_show_robot", True) is not False,
                show_dock=self._cfg.get("vacuum_map_show_dock", True) is not False,
                show_zones=self._cfg.get("vacuum_map_show_zones", True) is not False,
            )
        except VacuumMapRenderError:
            return
        if self._map_source is not source:
            return
        changed = png != self._png
        self._map_data = raw
        self._png = png
        if changed:
            self._attr_image_last_updated = datetime.now(UTC)
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        return super().available and self._png is not None

    @property
    def entity_picture(self) -> str | None:
        return super().entity_picture if self.available else None

    async def async_image(self) -> bytes | None:
        return self._png


async_setup_entry = make_platform_setup("image", UniHomeVacuumMapImage)
