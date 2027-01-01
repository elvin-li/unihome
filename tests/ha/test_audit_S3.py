"""Regression tests for UniHome audit slice S3_cc_runtime."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, User
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from custom_components.unihome import (
    _apply_live_options,
    _can_apply_options_live,
    runtime as rt_mod,
)
from custom_components.unihome.config_flow import UniHomeConfigFlow, UniHomeOptionsFlow
from custom_components.unihome.const import DOMAIN, LIVE_KEYS, SERVICES
from custom_components.unihome.driver_registry import (
    _DRIVER_LOCKS,
    _LOADED_DRIVERS,
    async_get_driver,
    unload_driver,
)
from custom_components.unihome.runtime import UniHomeRuntime
from custom_components.unihome.services import (
    async_register_services,
    async_unregister_services,
)
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind

from .conftest import FAKE_TOKEN, light_info, plug_info


class _Perms:
    def __init__(self, allowed: dict[str, set[str]]) -> None:
        self._allowed = allowed

    def check_entity(self, entity_id: str, key: str) -> bool:
        return key in self._allowed.get(entity_id, set())


# ------------------------------------------------------------------ [8] & [72]


def test_live_keys_central_hosts_and_log_level() -> None:
    assert "central_hosts" not in LIVE_KEYS
    assert "log_level" in LIVE_KEYS

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.applied_mode = "local"
    rt.applied_options = {"log_level": "warning", "central_hosts": []}

    entry_log = ConfigEntry(
        DOMAIN,
        data={"mode": "local"},
        options={"log_level": "debug", "central_hosts": []},
    )
    entry_log.runtime_data = rt
    assert _can_apply_options_live(entry_log) is True

    entry_central = ConfigEntry(
        DOMAIN,
        data={"mode": "local"},
        options={"log_level": "warning", "central_hosts": [{"host": "192.0.2.10", "port": 18883}]},
    )
    entry_central.runtime_data = rt
    assert _can_apply_options_live(entry_central) is False


async def test_apply_live_options_updates_log_level(hass) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.applied_options = {"log_level": "warning"}
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={"log_level": "debug"})
    entry.runtime_data = rt
    lg = logging.getLogger("unihome")
    prev = lg.level
    try:
        await _apply_live_options(hass, entry)
        assert lg.level == logging.DEBUG
    finally:
        lg.setLevel(prev)


# ------------------------------------------------------------------ [76]


async def test_options_flow_validates_ports_and_protocol(hass) -> None:
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    hass.config_entries.entries[entry.entry_id] = entry
    flow = UniHomeConfigFlow.async_get_options_flow(entry)
    flow.hass = hass
    flow.handler = entry.entry_id
    assert isinstance(flow, UniHomeOptionsFlow)
    assert not hasattr(flow, "_entry")

    bad_hap = await flow.async_step_smartcore_hap({"enabled": True, "port": 0})
    assert bad_hap["type"] == "form" and bad_hap["errors"] == {"port": "invalid_port"}
    bad_hap2 = await flow.async_step_smartcore_hap({"enabled": True, "port": 70000})
    assert bad_hap2["type"] == "form" and bad_hap2["errors"] == {"port": "invalid_port"}
    bad_hap3 = await flow.async_step_smartcore_hap({"enabled": True, "port": True})
    assert bad_hap3["type"] == "form" and bad_hap3["errors"] == {"port": "invalid_port"}
    ok_hap = await flow.async_step_smartcore_hap({"enabled": True, "port": 21065, "bridge_name": "B"})
    assert ok_hap["type"] == "create_entry"
    assert ok_hap["data"]["smartcore"]["hap"]["port"] == 21065

    bad_mat = await flow.async_step_smartcore_matter({"enabled": True, "listen_port": -1})
    assert bad_mat["type"] == "form" and bad_mat["errors"] == {"listen_port": "invalid_port"}
    ok_mat = await flow.async_step_smartcore_matter({"enabled": True, "listen_port": 5541})
    assert ok_mat["type"] == "create_entry"
    assert ok_mat["data"]["smartcore"]["matter"]["listen_port"] == 5541

    bad_gem = await flow.async_step_smartcore_gemini({"enabled": True, "protocol": "anthropic"})
    assert bad_gem["type"] == "form" and bad_gem["errors"] == {"protocol": "invalid_protocol"}
    ok_gem = await flow.async_step_smartcore_gemini({"enabled": True, "protocol": "openai"})
    assert ok_gem["type"] == "create_entry"
    assert ok_gem["data"]["smartcore"]["gemini"]["protocol"] == "openai"


# ------------------------------------------------------------------ [17]


async def test_cloud_stats_resets_on_empty_and_rollover_and_logs_errors(caplog, monkeypatch) -> None:
    class _FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 12, 15, 12)
            return value if tz is None else value.replace(tzinfo=tz)

    monkeypatch.setattr(dt, "datetime", _FixedDateTime)
    now_ts = dt.datetime.now().astimezone().timestamp()
    yest_ts = (dt.datetime.now().astimezone() - dt.timedelta(days=1)).timestamp()
    responses: list[Any] = [
        [{"time": str(int(now_ts)), "value": "1.2"}, {"time": True, "value": "99"}],
        [{"time": yest_ts, "value": "3.0"}],
        [],
        RuntimeError("cloud down"),
    ]

    class _FakeApi:
        async def get_statistics(self, *_a, **_kw):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    class _FakeLoop:
        def __init__(self) -> None:
            self.scheduled: list[float] = []

        def call_later(self, delay: float, _cb):
            self.scheduled.append(delay)
            return SimpleNamespace(cancel=lambda: None)

    fake_loop = _FakeLoop()
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = SimpleNamespace(loop=fake_loop)
    rt._stopped = False
    rt.excluded = set()
    rt._listeners = {}
    rt._ent_listeners = {}
    rt._panel_subs = []
    rt._cloud_stats = {}
    rt._cloud_stat_specs = {}
    rt._cloud_stat_dates = {}
    rt._cloud_stat_handle = SimpleNamespace(cancel=lambda: None)
    rt._cloud_stat_next_at = 9999999999.0
    rt.stack = SimpleNamespace(transports=(SimpleNamespace(kind="cloud_http", api=_FakeApi()),))

    # Newly registered device reschedules a short 2s fetch instead of waiting 900s.
    rt.register_cloud_stat("d1", "prop.2.1", "stat_day_v3", 1.0)
    assert fake_loop.scheduled == [2.0]

    # 1. Today row parsed from numeric string; bool timestamp skipped.
    assert await rt.async_refresh_cloud_stats(["d1"]) == 1
    assert rt.cloud_stat_value("d1", "power_cost_today") == 1.2

    # 2. Same month but no today row -> today resets to 0.0.
    assert await rt.async_refresh_cloud_stats(["d1"]) == 1
    assert rt.cloud_stat_value("d1", "power_cost_today") == 0.0
    assert rt.cloud_stat_value("d1", "power_cost_month") == 3.0

    # 3. Empty rows on successful response -> both month & today reset to 0.0.
    assert await rt.async_refresh_cloud_stats(["d1"]) == 1
    assert rt.cloud_stat_value("d1", "power_cost_today") == 0.0
    assert rt.cloud_stat_value("d1", "power_cost_month") == 0.0

    # 4. API exception -> logged at debug (not swallowed silently) without crash.
    responses.append(RuntimeError("cloud down 2"))
    with caplog.at_level(logging.DEBUG, logger="custom_components.unihome.runtime"):
        assert await rt.async_refresh_cloud_stats(["d1"]) == 0
    assert any("cloud statistics fetch failed" in r.message for r in caplog.records)


# ------------------------------------------------------------------ [42]


async def test_stop_impl_bounds_hanging_poll_task(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt._STOP_TIMEOUT_S = 0.05

    async def _unstoppable_poll() -> None:
        while True:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await asyncio.sleep(10)

    rt._poll_task = asyncio.create_task(_unstoppable_poll())
    await rt.async_stop()
    assert not harness.transports[TransportKind.XIAOMIHUB].started


async def test_stop_impl_survives_poll_task_exception(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    async def _failing_poll() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise RuntimeError("cleanup boom") from None

    rt._poll_task = asyncio.create_task(_failing_poll())
    await asyncio.sleep(0)
    await rt.async_stop()
    assert not harness.transports[TransportKind.XIAOMIHUB].started


# ------------------------------------------------------------------ [102]


async def test_poll_loop_survives_exception_and_start_polling_restarts_done(monkeypatch) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = None
    rt._stopped = False
    rt._poll_task = None
    rt.option = lambda k, default=None: 1 if k == "poll_interval" else default  # type: ignore[method-assign]
    rt._has_fast_occupancy_targets = lambda: False  # type: ignore[method-assign]

    calls = 0

    async def _flaky_poll() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient error")
        rt._stopped = True
        return 1

    rt.async_poll_once = _flaky_poll  # type: ignore[method-assign]

    orig_sleep = asyncio.sleep

    async def _fast_sleep(_sec: float) -> None:
        await orig_sleep(0)

    monkeypatch.setattr(rt_mod.asyncio, "sleep", _fast_sleep)

    # Done task must not block start_polling()
    done_t = asyncio.create_task(asyncio.sleep(0))
    await done_t
    rt._poll_task = done_t
    rt.start_polling()
    assert rt._poll_task is not None and rt._poll_task is not done_t
    await asyncio.wait_for(rt._poll_task, timeout=2.0)
    assert calls == 2


# ------------------------------------------------------------------ [103]


def test_fast_occupancy_plan_checks_push_active_on_push_only_per_device() -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.excluded = set()
    rt._fast_occ_backoff = {}

    dev = DeviceInfo(did="occ1", model="linp.sensor_occupy.hb01", name="Occ", urn="urn:test")
    prop_occ = SimpleNamespace(siid=2, piid=1, name="occupancy-status", readable=True)
    svc_occ = SimpleNamespace(name="occupancy-sensor", properties={1: prop_occ})
    spec = SimpleNamespace(services={"2": svc_occ}, iter_props=lambda: [prop_occ])

    class _PushTr:
        kind = "cloud_mqtt"
        supports_push = True
        health = SimpleNamespace(connected=True)

        def __init__(self, standby: bool) -> None:
            self._standby = standby

        def has_push(self, _did: str) -> bool:
            return True

        def is_standby_for(self, _did: str) -> bool:
            return self._standby

        def has_pushed_key(self, _did: str, siid: int, piid: int) -> bool:
            return (siid, piid) == (2, 1)

    mqtt_tr = _PushTr(standby=True)
    rt.stack = SimpleNamespace(
        transports=[mqtt_tr],
        router=SimpleNamespace(_pins={"occ1": "cloud_mqtt#2"}, is_push_active_for=lambda _t, _d: True),
    )
    rt.hub = SimpleNamespace(
        devices={"occ1": dev},
        sources_view=lambda _d: {"cloud_http"},
        spec_for=lambda _d: spec,
        cached=lambda _k: None,
    )
    rt.option = lambda _k, default=None: default  # type: ignore[method-assign]

    # Standby cloud_mqtt must NOT suppress fast occupancy poll
    plan = rt._fast_occupancy_plan()
    assert len(plan) == 1 and plan[0][0] == "occ1"

    # Active cloud_mqtt WITH pushed key suppresses fast occupancy poll
    mqtt_tr._standby = False
    assert rt._fast_occupancy_plan() == []


# ------------------------------------------------------------------ [104] & [155]


async def test_apply_filters_bridge_only_preserves_cache_and_rebuild_locks(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info(did="bo1", name="BO Light"), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    pushed: list[tuple[str, Any]] = []
    rt._panel_subs.append(lambda p: pushed.append((p["event"], p["data"])))

    drop_calls: list[str] = []
    orig_drop = rt.async_drop_device

    async def _spy_drop(did: str) -> int:
        drop_calls.append(did)
        return await orig_drop(did)

    rt.async_drop_device = _spy_drop  # type: ignore[method-assign]
    entry.options = {**entry.options, "filters": {"bridge_only": ["bo1"]}}
    await rt.async_apply_filters()
    rt._flush_panel()

    assert "bo1" not in drop_calls
    assert "bo1" in rt.bridge_only
    assert rt.hub.device("bo1") is not None
    assert not any(getattr(e, "did", None) == "bo1" for e in rt.manager.objects.values())
    assert any(ev == "devices_delta" and any(it["did"] == "bo1" for it in data["items"]) for ev, data in pushed)

    # Concurrent _rebuild_entities vs manager.async_add_device must serialize via _did_add_locks
    order: list[str] = []
    orig_add_locked = rt.manager._async_add_device_locked

    async def _slow_locked(did: str) -> int:
        order.append(f"start:{did}")
        await asyncio.sleep(0.02)
        res = await orig_add_locked(did)
        order.append(f"end:{did}")
        return res

    rt.manager._async_add_device_locked = _slow_locked  # type: ignore[method-assign]
    await asyncio.gather(rt._rebuild_entities("1002"), rt.manager.async_add_device("1002"))
    assert order == ["start:1002", "end:1002", "start:1002", "end:1002"]


# ------------------------------------------------------------------ [105]


async def test_shared_log_reentrancy_does_not_recurse(hass) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._stopped = False
    rt._panel_subs = []
    rt._shared_log_pending = None
    rt._shared_log_handle = None
    rt._shared_log_cb = None
    rt._sample_handle = None
    rt._flush_handle = None
    rt._pushing_shared_log = False
    rt._suppress_shared_log_recursion = False
    rt._dirty = set()
    rt._dirty_state_only = set()
    rt.logs = rt_mod.LogBuffer()
    rt.latency_history = {}
    rt.transport_rows = lambda: []  # type: ignore[method-assign]
    rt.sample_latency = lambda _r=None: []  # type: ignore[method-assign]

    log_logger = logging.getLogger("custom_components.unihome.runtime")
    log_logger.addHandler(rt.logs)
    prev_level = log_logger.level
    log_logger.setLevel(logging.DEBUG)
    seen = 0

    def _broken_sub(payload: dict) -> None:
        nonlocal seen
        if payload.get("event") == "log":
            seen += 1
            raise RuntimeError("ws closed")

    try:
        unsub = rt.panel_subscribe(_broken_sub)
        try:
            rt._on_shared_log_row({"msg": "boom"})
            await asyncio.sleep(0.05)
            assert seen == 1
        finally:
            unsub()
    finally:
        log_logger.removeHandler(rt.logs)
        log_logger.setLevel(prev_level)


# ------------------------------------------------------------------ [106]


async def test_deferred_add_schedules_post_setup_trim(hass, monkeypatch) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._stopped = False
    rt._panel_subs = []
    rt._tasks = set()
    rt._trim_handle = None
    rt._post_trim_handle = None
    rt._deferred_add_task = None
    rt.entry = None
    rt.stack = SimpleNamespace(spec_loader=None)
    rt.hub = SimpleNamespace(specs=None)
    rt.manager = None
    rt.apply_pins = lambda: {}  # type: ignore[method-assign]
    rt._async_add_dids_paced = AsyncMock(return_value=1)  # type: ignore[method-assign]

    trimmed: list[bool] = []
    monkeypatch.setattr(rt_mod, "_trim_all_caches", lambda _l: trimmed.append(True))

    async def _run() -> None:
        rt._deferred_add_task = asyncio.current_task()
        await rt._async_finish_deferred_add(["1001"])

    task = asyncio.create_task(_run())
    await task
    assert rt._deferred_add_task is None
    assert rt._post_trim_handle is not None
    rt._post_trim_handle.cancel()


# ------------------------------------------------------------------ [172]


async def test_poll_once_respects_empty_filtered_keys() -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = None
    rt._stopped = False
    rt.excluded = set()
    rt._poll_interval = 60
    rt._poll_backoff = {}
    rt._refreshed = {"d1"}
    rt._refreshing = set()
    rt.last_seen = {}
    rt.supervisor = SimpleNamespace(reads=SimpleNamespace(is_fresh=lambda _d: False))
    rt.option = lambda k, default=None: True if k == "poll_only_if_no_local" else default  # type: ignore[method-assign]

    dev = DeviceInfo(did="d1", model="fake.router.v1", name="Router")
    prop = SimpleNamespace(siid=2, piid=20, readable=True)
    spec = SimpleNamespace(iter_props=lambda: [prop])

    class _CloudTr:
        kind = "cloud_http"
        health = SimpleNamespace(connected=True)

        def has_push(self, _d: str) -> bool:
            return False

    get_props_calls: list[Any] = []

    async def _get_props(keys):
        get_props_calls.append(list(keys))
        return []

    rt.stack = SimpleNamespace(
        transports=[_CloudTr()],
        router=SimpleNamespace(
            is_push_active_for=lambda _t, _d: False,
            candidates=lambda _d, _m: [SimpleNamespace(kind="cloud_http")],
        ),
    )
    rt.hub = SimpleNamespace(
        devices={"d1": dev},
        sources_view=lambda _d: {"cloud_http"},
        spec_for=lambda _d: spec,
        get_props=_get_props,
    )
    rt._active_refresh_keys = lambda _d, _k: []  # type: ignore[method-assign]
    rt._meter_keys = lambda _d: []  # type: ignore[method-assign]

    assert await rt.async_poll_once() == 0
    assert get_props_calls == []


# ------------------------------------------------------------------ [173]


async def test_status_payload_avoids_sync_manifest_read_on_event_loop(monkeypatch) -> None:
    rt_mod.reset_integration_version()
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = SimpleNamespace(data={})
    rt._stopped = False
    rt.started = 0.0
    rt.excluded = set()
    rt.latency_history = {"xiaomihub": []}
    rt.entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    rt.stack = SimpleNamespace(warnings=[])
    rt._mesh_self_healer = None
    rt._router_ble = None
    rt.transport_rows = lambda: []  # type: ignore[method-assign]
    rt.counts = lambda: {}  # type: ignore[method-assign]
    rt.cloud_payload = lambda: {}  # type: ignore[method-assign]
    rt.hubs_payload = lambda _r: {}  # type: ignore[method-assign]
    rt._migrate_in_advanced = lambda: False  # type: ignore[method-assign]

    def _boom(*_a, **_kw):
        raise AssertionError("synchronous Path.read_text must not run on event loop")

    monkeypatch.setattr(Path, "read_text", _boom)
    payload = rt.status_payload()
    assert isinstance(payload["version"], str)


# ------------------------------------------------------------------ [181] & [205]


async def test_services_auth_dedup_translation_keys_and_yaml(hass, harness) -> None:
    assert len(SERVICES) == len(set(SERVICES))

    harness.add(TransportKind.XIAOMIHUB, [light_info(token=FAKE_TOKEN), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    # 1. unknown_device & not_logged_in translation_keys
    with pytest.raises(HomeAssistantError) as exc_unknown:
        await hass.services.async_call(
            DOMAIN, "get_property", {"did": "missing", "siid": 2, "piid": 1}, return_response=True
        )
    assert getattr(exc_unknown.value, "translation_key", None) == "unknown_device"

    with pytest.raises(HomeAssistantError) as exc_login:
        await hass.services.async_call(DOMAIN, "request_api", {"path": "/home/device_list"})
    assert getattr(exc_login.value, "translation_key", None) == "not_logged_in"

    # 2. Non-admin with HA permissions cannot read masked secret for unauthorized device
    light_eids = [
        e.entity_id
        for d in rt.manager.descs["1001"]
        if (e := rt.manager.objects.get(f"1001_{d.key}")) is not None and e.entity_id
    ]
    denied_user = User("denied", is_admin=False)
    denied_user.permissions = _Perms({})  # type: ignore[attr-defined]
    reader_user = User("reader", is_admin=False)
    reader_user.permissions = _Perms({eid: {"read"} for eid in light_eids})  # type: ignore[attr-defined]
    hass.auth.users["denied"] = denied_user
    hass.auth.users["reader"] = reader_user

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "get_token", {"did": "1001"}, context=Context(user_id="denied"), return_response=True
        )

    ok_res = await hass.services.async_call(
        DOMAIN, "get_token", {"did": "1001"}, context=Context(user_id="reader"), return_response=True
    )
    assert ok_res["masked"] is True

    # 3. not_loaded translation_key after unload
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError) as exc_not_loaded:
        await hass.services.async_call(
            DOMAIN, "get_property", {"did": "1", "siid": 2, "piid": 1}, return_response=True
        )
    assert getattr(exc_not_loaded.value, "translation_key", None) == "not_loaded"

    # 4. Duplicate registration fix + services.yaml schema alignment
    reg_calls: list[str] = []
    orig_reg = hass.services.async_register
    hass.services.async_remove(DOMAIN, "set_property")
    hass.services.async_register = lambda d, s, *a, **kw: (reg_calls.append(s), orig_reg(d, s, *a, **kw))  # type: ignore[method-assign]
    async_register_services(hass)
    assert reg_calls.count("optimize_memory") == 1
    async_unregister_services(hass)
    assert not any(d == DOMAIN for d, _ in hass.services.services)

    yaml_text = (
        Path(__file__).parents[2] / "custom_components" / "unihome" / "services.yaml"
    ).read_text(encoding="utf-8")
    assert "    params:\n      default: []\n      example: []" in yaml_text
    assert "refresh_spec:\n  fields:\n    did:\n      required: false\n      example: \"123456789\"\n      selector:\n        text:\n          multiple: true" in yaml_text


# ------------------------------------------------------------------ [195]


async def test_async_sync_scenes_updates_ha_state_and_locks() -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt._scene_adder = lambda _ents: None
    rt._scene_sync_lock = asyncio.Lock()
    writes: list[str] = []
    existing = SimpleNamespace(
        _attr_name="Old Name",
        home_id="h1",
        hass=object(),
        async_write_ha_state=lambda: writes.append(existing._attr_name),
    )
    rt._scene_entities = {"s1": existing}
    rt.account = SimpleNamespace(scenes=lambda: [{"id": "s1", "name": "New Name", "home_id": "h1"}])

    n = await rt.async_sync_scenes()
    assert n == 1
    assert existing._attr_name == "New Name"
    assert writes == ["New Name"]


# ------------------------------------------------------------------ [196]


async def test_reg_idx_invalidation_drop_cleanup_room_assign_and_async_set(hass, harness) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    rt._ext_reg_gen = 0
    rt._ext_reg_idx = None
    rt._ext_reg_idx_fp = None
    rt._did_to_dev_id = {"1001": "dev-1"}
    rt._reg_idx_fp = (1, "dev-1")
    rt._dev_reg_sig = {"1001": ("sig",)}

    fake_dev = SimpleNamespace(id="dev-1", identifiers={(DOMAIN, "1001")})
    fake_reg = SimpleNamespace(devices={"dev-1": fake_dev}, async_get=lambda did: fake_dev if did == "dev-1" else None)
    rt._reg_lookups = lambda: (fake_reg, None)  # type: ignore[method-assign]

    rt._on_ha_reg_updated(SimpleNamespace(event_type="device_registry_updated", data={"device_id": "dev-1"}))
    assert rt._reg_idx_fp == (-1, None)
    assert rt._lookup_ha_device(fake_reg, "1001") is fake_dev

    # schedule_ble_mesh_room_assign with dids=None and delay_s > 0
    rt._stopped = False
    rt._room_assign_handles = {}
    rt.option = lambda _k, default=None: default  # type: ignore[method-assign]
    rt.schedule_ble_mesh_room_assign(None, delay_s=0.5)
    assert "*" in rt._room_assign_handles
    rt._room_assign_handles["*"].cancel()

    # async_set does NOT notify when write fails
    notified: list[Any] = []
    rt._notify_props_batch = lambda did, keys: notified.append((did, keys))  # type: ignore[method-assign]
    rt.hub = SimpleNamespace(
        set_props=AsyncMock(return_value=[PropValue(PropKey("1001", 2, 1), None, code=-4003)])
    )
    with pytest.raises(HomeAssistantError):
        await rt.async_set("1001", {(2, 1): True})
    assert notified == []

    # async_drop_device cleans pins & _room_assign_handles
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt2 = entry.runtime_data
    rt2.pins["1001"] = "xiaomihub"
    cancelled = False

    def _cancel() -> None:
        nonlocal cancelled
        cancelled = True

    rt2._room_assign_handles = {"1001": SimpleNamespace(cancel=_cancel)}  # type: ignore[dict-item]
    await rt2.async_drop_device("1001")
    assert "1001" not in rt2.pins
    assert cancelled is True
    assert "1001" not in rt2._room_assign_handles


# ------------------------------------------------------------------ [204]


async def test_esphome_start_and_mesh_ready_abort_when_stopped(hass, monkeypatch) -> None:
    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._stopped = False
    rt._mesh_mgr_detach = None
    rt.is_esphome_enabled = lambda: True  # type: ignore[method-assign]
    rt.option = lambda _k, default=None: {} if default is None else default  # type: ignore[method-assign]
    started_persistent = False

    async def _start_p() -> None:
        nonlocal started_persistent
        started_persistent = True

    rt.esphome = SimpleNamespace(node_ids=lambda: [], persistent=True, start_persistent=_start_p)
    rt.mesh_pool = None

    async def _sync_specs(*_a, **_kw) -> None:
        rt._stopped = True

    from custom_components.unihome import ecosystems as eco_pkg

    monkeypatch.setattr(eco_pkg, "async_sync_esphome_specs", _sync_specs)
    await rt._async_start_esphome()
    assert started_persistent is False

    # async_ensure_esphome_mesh_ready stops after rescan if _stopped flipped
    rt._stopped = False
    pool_started = False

    async def _rescan() -> None:
        rt._stopped = True

    rt.stack = SimpleNamespace(options={}, transports=[], rescan=_rescan)
    await rt.async_ensure_esphome_mesh_ready()
    assert pool_started is False


# ------------------------------------------------------------------ [210] & [223]


async def test_driver_registry_unload_clears_lock_and_stop_clears_trigger_dids(hass, harness) -> None:
    await async_get_driver(SimpleNamespace(), "zhonghong")
    assert "zhonghong" not in _DRIVER_LOCKS
    unload_driver("zhonghong")
    assert "zhonghong" not in _LOADED_DRIVERS
    assert "zhonghong" not in _DRIVER_LOCKS

    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt._trigger_dids["1001"] = 1
    assert entry.entry_id in hass.data[DOMAIN]["_trigger_dids"]

    await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id not in hass.data[DOMAIN]["_trigger_dids"]
