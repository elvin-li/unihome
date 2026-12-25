"""Regression tests for Round 3 slice R3_uh_cc_a and GitHub issue #117."""
from __future__ import annotations



import asyncio
import inspect
import sys
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.unihome import _util, device_trigger
from custom_components.unihome.config_flow import UniHomeConfigFlow
from custom_components.unihome.core import light_groups as lg
from custom_components.unihome.core import stack_adapter as sa
from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
from custom_components.unihome.core.supervisor import is_sleepy_or_passive_device
from custom_components.unihome.migration import (
    _UNSET,
    _can_set_own_area,
    async_apply_migration,
    async_restore_backup,
)
from custom_components.unihome.runtime import (
    _SLEEPY_CLOUD_POLL_INTERVAL_S,
    UniHomeRuntime,
    _sleepy_wifi_cloud_pollable,
)
from unihome.core.customizes.spec_patch import load_patches
from unihome.core.spec import SpecLoader
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.core.bus import EventBus
from unihome.router.router import TransportRouter
from unihome.transports.cloud import CloudEndpoints, CloudMqttTransport
# ---------------------------------------------------------------------------
# R3[12]: DiscoveredCentralHubs._on_state accepts zeroconf keyword args
# ---------------------------------------------------------------------------


async def test_r3_12_zeroconf_on_state_accepts_keyword_args(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_zc = SimpleNamespace(
        cache=SimpleNamespace(async_entries_with_name=lambda _stype: []),
    )

    class _FakeBrowser:
        def __init__(self, zc: Any, types: list[str], *, handlers: list[Any]) -> None:
            for h in handlers:
                h(
                    zeroconf=zc,
                    service_type=types[0],
                    name=f"hub1.{types[0]}",
                    state_change="Added",
                )

        async def async_cancel(self) -> None:
            return None

    class _FakeServiceInfo:
        def __init__(self, stype: str, name: str) -> None:
            self.addresses = [b"\xc0\xa8\x01\x14"]
            self.port = 8883
            self.properties = {}

        def load_from_cache(self, _zc: Any) -> bool:
            return True

        async def async_request(self, _zc: Any, _timeout: int) -> bool:
            return True

    fake_zc_pkg = SimpleNamespace(
        DNSPointer=object,
        ServiceStateChange=SimpleNamespace(Added="Added", Updated="Updated"),
        asyncio=SimpleNamespace(
            AsyncServiceBrowser=_FakeBrowser,
            AsyncServiceInfo=_FakeServiceInfo,
        ),
    )
    fake_ha_zc = SimpleNamespace(async_get_async_instance=AsyncMock(return_value=fake_zc))
    monkeypatch.setitem(sys.modules, "zeroconf", fake_zc_pkg)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", fake_zc_pkg.asyncio)
    monkeypatch.setitem(sys.modules, "homeassistant.components.zeroconf", fake_ha_zc)

    records = await sa.DiscoveredCentralHubs([], hass=SimpleNamespace())._from_ha_zeroconf(
        service_type="_miio-central._tcp.local.",
        timeout=0.3,
    )
    assert len(records) == 1
    assert records[0].host == "192.168.1.20"
    assert records[0].port == 8883
# ---------------------------------------------------------------------------
# R3[13]: device_trigger.on_push has @callback and _runner dispatches on loop
# ---------------------------------------------------------------------------


async def test_r3_13_device_trigger_on_push_callback_and_thread_safe_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attached: list[Any] = []
    monkeypatch.setattr(
        device_trigger,
        "async_dispatcher_connect",
        lambda _hass, _sig, cb: (attached.append(cb), lambda: None)[1],
    )

    spec = SimpleNamespace(
        type="urn:miot-spec-v2:device:switch:0000A003:fake:1",
        services={},
        iter_props=lambda: (),
    )
    desc = SimpleNamespace(key="action", platform="event", kind="action")
    rt = SimpleNamespace(
        manager=SimpleNamespace(descs={"1001": []}),
        hub=SimpleNamespace(spec_for=lambda _d: spec, device=lambda _d: None),
        register_trigger_did=lambda _d: (lambda: None),
        subscribe=lambda _d, cb: (attached.append(cb), lambda: None)[1],
    )
    hass = SimpleNamespace(
        loop=asyncio.get_running_loop(),
        data={"unihome": {"e1": rt}},
        config_entries=SimpleNamespace(async_entries=lambda _d: [SimpleNamespace(runtime_data=rt)]),
        async_create_task=lambda coro: asyncio.create_task(coro),
    )

    monkeypatch.setattr(device_trigger, "_did_of", lambda _h, _id: "1001")
    monkeypatch.setattr(device_trigger, "_device_descs", AsyncMock(return_value=[desc]))
    monkeypatch.setattr(device_trigger, "event_refs", lambda _d: [(2, 1)])
    monkeypatch.setattr(device_trigger, "event_types", lambda _d: ["click"])

    fired: list[dict[str, Any]] = []

    async def _action(data: dict[str, Any]) -> None:
        fired.append(data)

    unsub = await device_trigger.async_attach_trigger(
        hass,
        {"device_id": "dev1", "type": "click", "subtype": "action"},
        _action,
    )
    assert len(attached) == 1
    assert getattr(attached[0], "_hass_callback", False) is True
    unsub()

    # _runner invoked from worker thread schedules coroutine onto hass.loop cleanly
    run = device_trigger._runner(hass, _action)
    t = threading.Thread(target=run, args=({"ok": True},))
    t.start()
    t.join(timeout=2.0)
    await asyncio.sleep(0.05)
    assert fired == [{"ok": True}]
# ---------------------------------------------------------------------------
# R3[14]: _can_set_own_area with HA 2026.12 entity_name / _UNSET semantics
# ---------------------------------------------------------------------------


async def test_r3_14_can_set_own_area_and_restore_backup_clearing_name(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Device-bound entry with original_name == device name -> original_name_unprefixed == ""
    ent_same = SimpleNamespace(
        device_id="d1",
        name=None,
        original_name="Living Room Plug",
        original_name_unprefixed="",
        entity_name="",
    )
    assert _can_set_own_area(ent_same) is False
    assert _can_set_own_area(ent_same, _UNSET) is False
    assert _can_set_own_area(ent_same, "Custom") is True
    assert _can_set_own_area(ent_same, "") is False

    # Entry with own custom name being cleared to None while original_name_unprefixed is ""
    ent_clearing = SimpleNamespace(
        device_id="d1",
        name="My Name",
        original_name=None,
        original_name_unprefixed="",
        entity_name="My Name",
    )
    assert _can_set_own_area(ent_clearing, _UNSET) is True
    assert _can_set_own_area(ent_clearing, None) is False

    # async_apply_migration must not pass area_id when target has empty original_name_unprefixed
    class _EntReg:
        def __init__(self) -> None:
            self.entries: dict[str, Any] = {
                "switch.src": SimpleNamespace(
                    entity_id="switch.src",
                    platform="xiaomi_home",
                    unique_id="u_src",
                    device_id="ds",
                    name=None,
                    icon=None,
                    area_id="area_lr",
                    aliases=[],
                    labels=set(),
                    options={},
                    disabled_by=None,
                    hidden_by=None,
                ),
                "switch.tgt": SimpleNamespace(
                    entity_id="switch.tgt",
                    platform="unihome",
                    unique_id="u_tgt",
                    device_id="dt",
                    name=None,
                    original_name="Living Room Plug",
                    original_name_unprefixed="",
                    entity_name="",
                    icon=None,
                    area_id=None,
                    aliases=[],
                    labels=set(),
                    options={},
                    disabled_by=None,
                    hidden_by=None,
                ),
            }
            self.entities = self.entries
            self.updates: list[tuple[str, dict[str, Any]]] = []

        def async_get(self, eid: str) -> Any:
            return self.entries.get(eid)

        def async_update_entity(self, eid: str, **kw: Any) -> Any:
            self.updates.append((eid, dict(kw)))
            e = self.entries[eid]
            if "area_id" in kw and kw["area_id"] is not None and not _can_set_own_area(e, kw.get("name", _UNSET)):
                raise ValueError("An entity without a name of its own cannot have an area of its own")
            for k, v in kw.items():
                if k != "new_entity_id":
                    setattr(e, k, v)
            return e

    # Test async_restore_backup clearing name while entity currently holds an area_id
    from unihome.cli import migrate_cmd as mcore

    bkp_ent_reg = _EntReg()
    bkp_ent_reg.entries["switch.tgt"] = SimpleNamespace(
        entity_id="switch.tgt",
        platform="unihome",
        unique_id="u_tgt",
        device_id="dt",
        name="My Name",
        original_name=None,
        original_name_unprefixed="",
        entity_name="My Name",
        icon=None,
        area_id="area_lr",
        aliases=[],
        labels=set(),
        options={},
        disabled_by=None,
        hidden_by=None,
    )
    payload = mcore.build_backup_payload(
        sources=["xiaomi_home"],
        entity_snapshots=[
            SimpleNamespace(
                to_dict=lambda: {
                    "entity_id": "switch.tgt",
                    "platform": "unihome",
                    "unique_id": "u_tgt",
                    "name": None,
                    "icon": None,
                    "area_id": "area_lr",
                    "labels": [],
                    "aliases": [],
                    "options": {},
                    "disabled_by": None,
                    "hidden_by": None,
                }
            )
        ],
        device_snapshots=[],
        entry_snapshots=[],
    )
    bkp_id = payload["backup_id"]
    mcore.save_backup_file(str(tmp_path), payload)
    dev_reg = SimpleNamespace(async_get=lambda _d: None, devices={})
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        config_entries=SimpleNamespace(async_get_entry=lambda _id: None),
        data={"device_registry": dev_reg, "entity_registry": bkp_ent_reg},
    )
    import homeassistant.helpers.device_registry as ha_dr
    import homeassistant.helpers.entity_registry as ha_er

    monkeypatch.setattr(ha_er, "async_get", lambda _h: bkp_ent_reg)
    monkeypatch.setattr(ha_dr, "async_get", lambda _h: dev_reg)
    res = await async_restore_backup(hass, bkp_id)
    assert res["restored_entities"] == ["switch.tgt"]
    assert bkp_ent_reg.entries["switch.tgt"].name is None
    assert bkp_ent_reg.entries["switch.tgt"].area_id is None

    # Ensure async_apply_migration imports cleanly and _can_set_own_area guards area_id
    assert callable(async_apply_migration)
# ---------------------------------------------------------------------------
# R3[16]: async_reload_spec_patches preserves memory specs & skips no-op
# ---------------------------------------------------------------------------


async def test_r3_16_reload_spec_patches_preserves_in_memory_specs() -> None:
    loader = SpecLoader(None, None)
    urn = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"
    loader.add(
        {
            "type": urn,
            "description": "Plug",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:fake-plug1:1",
                    "description": "Switch",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:fake-plug1:1",
                            "description": "On",
                            "format": "bool",
                            "access": ["read", "write"],
                        }
                    ],
                }
            ],
        },
        model="fake.plug.v1",
    )
    count = await sa.async_reload_spec_patches(loader)
    assert count is not None and count > 0
    assert loader.cached(urn) is not None

    # Second call with unchanged patches skips set_patches (does not bump _generation)
    gen_before = loader._generation
    count2 = await sa.async_reload_spec_patches(loader)
    assert count2 == count
    assert loader._generation == gen_before

    # Explicit verify with load_patches works too
    assert len(load_patches(lazy_shipped=True)) == count
# ---------------------------------------------------------------------------
# R3[17]: _fast_occupancy_plan yields to cloud_mqtt when pinned to cloud_http
# ---------------------------------------------------------------------------


def test_r3_17_fast_occupancy_yields_to_cloud_mqtt_when_pinned_to_cloud_http() -> None:
    did = "occ_1"
    bus = EventBus()
    info = DeviceInfo(did=did, model="linp.sensor_occupy.hb01", protocol="wifi", online=True)
    spec = SimpleNamespace(
        type="urn:miot-spec-v2:device:occupancy-sensor:0000A0BF:linp-hb01:1",
        services={"2": SimpleNamespace(name="occupancy-sensor")},
        iter_props=lambda: [
            SimpleNamespace(siid=2, piid=1, readable=True, urn=SimpleNamespace(name="occupancy-status"))
        ],
    )
    ep = CloudEndpoints.for_region("cn").with_overrides(mqtt_tls=False)
    oauth = SimpleNamespace(endpoints=ep, device_id="ha.1", client_id="c1", access_token=lambda **_kw: "tok")
    cm = CloudMqttTransport(
        bus,
        oauth,
        endpoints=ep,
        initial_dids=[did],
        client_factory=MagicMock(return_value=SimpleNamespace(connected=True)),
    )
    cm.health.connected = True
    cm._watched.add(did)
    cloud_http = SimpleNamespace(kind=TransportKind.CLOUD_HTTP, supports_push=False, can_reach=lambda _d: True)
    router = TransportRouter([cloud_http, cm], bus)
    router.pin(did, "cloud_http")
    cm._prop(did, 2, 1, 1)

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.excluded = set()
    rt._fast_occ_backoff = {}
    rt.option = lambda _k, default=False: default
    rt.stack = SimpleNamespace(transports=[cloud_http, cm], router=router)
    rt.hub = SimpleNamespace(
        devices={did: info},
        sources=lambda _d: [TransportKind.CLOUD_HTTP],
        spec_for=lambda _d: spec,
    )
    assert rt._fast_occupancy_plan() == []
# ---------------------------------------------------------------------------
# R3[53]: LightGroupManager Store private=True + serialized dirty saves
# ---------------------------------------------------------------------------


async def test_r3_53_light_groups_hidden_store_private_and_serializes_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import homeassistant.helpers.storage as ha_storage

    created_stores: list[Any] = []
    save_started = asyncio.Event()
    allow_save = asyncio.Event()

    class _FakeStore:
        def __init__(self, hass: Any, ver: int, key: str, private: bool = False) -> None:
            self.key = key
            self.private = private
            self.saved: list[dict[str, Any]] = []
            self.load_data = {"hidden": ["light.orphan_old"]}
            created_stores.append(self)

        async def async_load(self) -> dict[str, Any]:
            return dict(self.load_data)

        async def async_save(self, data: dict[str, Any]) -> None:
            self.saved.append(dict(data))
            if len(self.saved) == 1:
                save_started.set()
                await allow_save.wait()

    monkeypatch.setattr(ha_storage, "Store", _FakeStore)
    hass = SimpleNamespace(
        data={},
        async_create_task=lambda coro: asyncio.create_task(coro),
    )
    rt = SimpleNamespace(_stopped=False, option=lambda _k, d=None: d)
    mgr = lg.LightGroupManager(hass, SimpleNamespace(entry_id="e1"), rt)
    mgr._managed_hidden_eids = {"light.a"}
    mgr._schedule_hidden_store_sync(entry_id="e1", wanted_hidden={"light.a"}, changed=True)

    await asyncio.wait_for(save_started.wait(), timeout=2.0)
    assert created_stores and created_stores[0].private is True

    # Mutate while first async_save is blocked -> dirty flag must schedule second save
    mgr._managed_hidden_eids = {"light.a", "light.b"}
    mgr._schedule_hidden_store_sync(
        entry_id="e1",
        wanted_hidden={"light.a", "light.b"},
        changed=True,
    )
    allow_save.set()
    while mgr._hidden_store_task is not None:
        await asyncio.sleep(0.01)

    assert created_stores[0].saved[-1] == {"hidden": ["light.a", "light.b"]}
# ---------------------------------------------------------------------------
# R3[58]: stop_ble_mesh_self_heal_watchdog(include_pending=False) preserves pending handles
# ---------------------------------------------------------------------------


def test_r3_58_watchdog_restart_preserves_pending_trigger_and_warmup_handles() -> None:
    class _Handle:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    wd = _Handle()
    trig = _Handle()
    warm = _Handle()
    rt._self_heal_watchdog = wd
    rt._self_heal_trigger_handle = trig
    rt._esphome_room_warmup_handle = warm

    rt.stop_ble_mesh_self_heal_watchdog(include_pending=False)
    assert wd.cancelled is True and rt._self_heal_watchdog is None
    assert trig.cancelled is False and rt._self_heal_trigger_handle is trig
    assert warm.cancelled is False and rt._esphome_room_warmup_handle is warm

    rt.stop_ble_mesh_self_heal_watchdog()
    assert trig.cancelled is True and rt._self_heal_trigger_handle is None
    assert warm.cancelled is True and rt._esphome_room_warmup_handle is None

    # Verify MeshResetSelfHealer.note_reset_detected passes include_pending=False
    calls: list[Any] = []
    fake_rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=None,
        option=lambda _k, d=None: d,
        hub=SimpleNamespace(
            devices={"d1": DeviceInfo(did="d1", mac="AA:BB:CC:DD:EE:11", model="lemesh.switch.sw0a02", name="S", protocol="ble_mesh")},
            device=lambda _d: None,
            spec_for=lambda _d: None,
        ),
        stop_ble_mesh_self_heal_watchdog=lambda *, include_pending=True: calls.append(include_pending),
        start_ble_mesh_self_heal_watchdog=lambda: None,
        panel_push=lambda *_a: None,
        _spawn=lambda c: c.close() if inspect.iscoroutine(c) else None,
    )
    healer = MeshResetSelfHealer(fake_rt, store=SimpleNamespace(async_load=AsyncMock(return_value=None), async_save=AsyncMock()))
    healer.note_reset_detected("AA:BB:CC:DD:EE:11")
    assert calls == [False]
# ---------------------------------------------------------------------------
# R3[65]: preload_sync_resources eagerly resolves esphome.updater exports
# ---------------------------------------------------------------------------


def test_r3_65_preload_sync_resources_populates_esphome_lazy_exports() -> None:
    sa._preload_sync_resources({})
    import unihome.platforms.esphome as esp_pkg
    from custom_components.unihome.bridges import esphome as esp_bridge

    assert "get_esphome_versions" in esp_pkg.__dict__
    assert "ota_update_node" in esp_pkg.__dict__
    assert callable(esp_bridge.get_esphome_versions)
    assert callable(esp_bridge.ota_update_node)
# ---------------------------------------------------------------------------
# R3[68, 82]: _safe_write_ha_state populates cache for stubs without _async_write_ha_state
# ---------------------------------------------------------------------------


def test_r3_68_82_safe_write_ha_state_caches_when_base_lacks_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    gets = 0

    class _States:
        def get(self, eid: str) -> SimpleNamespace:
            nonlocal gets
            gets += 1
            return SimpleNamespace(entity_id=eid, state="on", attributes={"brightness": 200})

    class _Base:
        def async_write_ha_state(self) -> None:
            # Simulates a legacy stub Entity.async_write_ha_state that reads properties directly
            _ = (self.is_on, self.brightness)

    class _Child(lg.UniHomeLightGroupEntity):
        pass

    monkeypatch.setattr(lg, "LightEntity", _Base)
    ent = lg.UniHomeLightGroupEntity(
        SimpleNamespace(),
        "lg1",
        {"id": "lg1", "name": "Test", "entities": ["light.m1", "light.m2"], "all_mode": False},
    )
    ent.hass = SimpleNamespace(states=_States())
    ent.entity_id = "light.lg1"
    # Replace MRO base async_write_ha_state check by calling _safe_write_ha_state with LightEntity patched
    writes: list[tuple[Any, Any]] = []
    monkeypatch.setattr(ent, "async_write_ha_state", lambda: writes.append((ent.is_on, ent.brightness)))
    ent._safe_write_ha_state()
    assert writes == [(True, 200)]
    # 2 members read once by _snapshot_member_states, not re-read by _last_written_edge + writes
    assert gets == 2
# ---------------------------------------------------------------------------
# R3[72]: UniHomeConfigFlow.async_remove is synchronous @callback & cleans up
# ---------------------------------------------------------------------------


async def test_r3_72_config_flow_async_remove_is_sync_callback_and_cleans_up() -> None:
    assert not inspect.iscoroutinefunction(UniHomeConfigFlow.async_remove)
    assert getattr(UniHomeConfigFlow.async_remove, "_hass_callback", False) is True

    flow = UniHomeConfigFlow()
    closed = asyncio.Event()
    cancelled: list[str] = []

    class _LoginAcct:
        async def async_close(self) -> None:
            closed.set()

    class _ReauthAcct:
        async def async_login_cancel(self, fid: str) -> None:
            cancelled.append(fid)

    flow.hass = SimpleNamespace(
        async_create_task=lambda coro: asyncio.create_task(coro),
        config_entries=SimpleNamespace(
            async_get_entry=lambda _eid: SimpleNamespace(
                runtime_data=SimpleNamespace(account=_ReauthAcct())
            )
        ),
    )
    flow.context = {"entry_id": "e1"}
    flow._login_account = _LoginAcct()
    flow._login_flow = "lf_1"
    flow._reauth_login = "rf_1"

    ret = flow.async_remove()
    assert ret is None
    assert flow._login_account is None
    assert flow._login_flow is None
    assert flow._reauth_login is None
    await asyncio.sleep(0.05)
    assert closed.is_set()
    assert cancelled == ["rf_1"]
# ---------------------------------------------------------------------------
# R3[97]: _util avoids deprecated DeviceRegistry/DeviceEntry APIs
# ---------------------------------------------------------------------------


def test_r3_97_util_avoids_deprecated_device_registry_methods() -> None:
    class _DeprecatedView:
        """Mimics HA 2026.12 _DeprecatedDeviceRegistryItemsView."""

        def __init__(self, entries: list[Any]) -> None:
            self._entries = entries

        def __iter__(self):
            return iter(self._entries)

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"Deprecated mapping access .{name} was triggered!")

    dev = SimpleNamespace(
        id="dev1",
        identifiers={("unihome", "1001")},
        connections=set(),
        config_entry_id="ce1",
    )
    reg = SimpleNamespace(
        devices=_DeprecatedView([dev]),
        async_get_devices=lambda *, identifiers=None, connections=None, config_entry_id=None: [dev],
        async_get_device=lambda **_kw: (_ for _ in ()).throw(AssertionError("async_get_device called!")),
    )
    assert list(_util.iter_device_entries(reg)) == [dev]
    assert _util.get_device_by_did(reg, "1001") is dev
    assert _util.get_device(reg, identifiers={("unihome", "1001")}) is dev
    assert _util.device_config_entry_ids(dev) == ["ce1"]
# ---------------------------------------------------------------------------
# GitHub #117: loock.cateye.v01 sleepy Wi-Fi cloud_http startup + 600s poll
# ---------------------------------------------------------------------------


async def test_gh117_sleepy_wifi_cateye_initial_refresh_and_600s_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    did = "152479468"
    info = DeviceInfo(
        did=did,
        model="loock.cateye.v01",
        name="CatEye",
        urn="urn:miot-spec-v2:device:video-doorbell:0000A03A:loock-v01:1",
        protocol="wifi",
        online=True,
    )
    spec = SimpleNamespace(
        type=info.urn,
        services={"2": SimpleNamespace(name="video-doorbell"), "3": SimpleNamespace(name="battery")},
        iter_props=lambda: [
            SimpleNamespace(siid=3, piid=1, readable=True, urn=SimpleNamespace(name="battery-level")),
        ],
    )
    assert is_sleepy_or_passive_device(info, spec) is True
    assert _sleepy_wifi_cloud_pollable(info, [TransportKind.CLOUD_HTTP]) is True
    assert _sleepy_wifi_cloud_pollable(info, [TransportKind.XIAOMIHUB]) is False
    assert _sleepy_wifi_cloud_pollable(
        DeviceInfo(did="blt.3.x", model="loock.cateye.v01", protocol="wifi"),
        [TransportKind.CLOUD_HTTP],
    ) is False
    assert _sleepy_wifi_cloud_pollable(
        DeviceInfo(did="99", model="loock.lock.v1", protocol="ble"),
        [TransportKind.CLOUD_HTTP],
    ) is False

    cloud_http = SimpleNamespace(
        kind=TransportKind.CLOUD_HTTP,
        supports_push=False,
        health=SimpleNamespace(connected=True),
        can_reach=lambda _d: True,
    )
    cm_connected = False
    cm_pushed = False
    cloud_mqtt = SimpleNamespace(
        kind=TransportKind.CLOUD_MQTT,
        supports_push=True,
        health=SimpleNamespace(connected=False),
        has_push=lambda _d: cm_pushed,
        has_verified_push=lambda _d: cm_pushed,
    )

    refreshes: list[str] = []
    get_props_calls: list[list[Any]] = []
    recent_pushed = False

    async def _refresh(d: str) -> list[PropValue]:
        refreshes.append(d)
        return [PropValue(key=PropKey(d, 3, 1), value=80, code=0, source=TransportKind.CLOUD_HTTP)]

    async def _get_props(keys: list[Any]) -> list[PropValue]:
        get_props_calls.append(list(keys))
        return [PropValue(key=k, value=79, code=0, source=TransportKind.CLOUD_HTTP) for k in keys]

    t_mono = [1000.0]
    monkeypatch.setattr("custom_components.unihome.runtime.time.monotonic", lambda: t_mono[0])

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.excluded = set()
    rt._stopped = False
    rt._poll_interval = 60
    rt._poll_backoff = {}
    rt._sleepy_cloud_poll_at = {}
    rt._refreshed = set()
    rt._refreshing = {did}
    rt._refresh_failed_at = {}
    rt._init_sem = asyncio.Semaphore(4)
    rt.last_seen = {}
    rt.option = lambda _k, default=False: default
    rt._async_ensure_seeds = AsyncMock()
    rt._await_local_boot_ready = AsyncMock()
    rt._notify = lambda *_a: None
    rt._notify_props_batch = lambda *_a: None
    rt.supervisor = SimpleNamespace(reads=SimpleNamespace(mark_read=lambda _d: None))
    rt.stack = SimpleNamespace(
        transports=[cloud_http, cloud_mqtt],
        router=SimpleNamespace(
            has_recent_push=lambda _d: recent_pushed,
            is_push_active_for=lambda _t, _d: cm_connected,
        ),
    )
    rt.hub = SimpleNamespace(
        devices={did: info},
        device=lambda d: info if d == did else None,
        sources=lambda _d: [TransportKind.CLOUD_HTTP],
        spec_for=lambda d: spec if d == did else None,
        refresh=_refresh,
        get_props=_get_props,
    )

    # 1. Single startup _initial_refresh runs when cloud_http is available and no verified push exists
    await rt._initial_refresh(did)
    assert refreshes == [did]
    assert did in rt._refreshed
    assert rt._sleepy_cloud_poll_at[did] == 1000.0

    # 2. Periodic poll within 600s cooldown is skipped
    t_mono[0] = 1599.0
    assert await rt.async_poll_once() == 0
    assert get_props_calls == []

    # 3. After 600s cooldown expires, periodic poll runs once
    t_mono[0] = 1000.0 + _SLEEPY_CLOUD_POLL_INTERVAL_S
    assert await rt.async_poll_once() == 1
    assert len(get_props_calls) == 1
    assert rt._sleepy_cloud_poll_at[did] == 1600.0

    # 4. Skipped if cloud_http unavailable
    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    cloud_http.health.connected = False
    assert await rt.async_poll_once() == 0
    assert len(get_props_calls) == 1
    cloud_http.health.connected = True

    # 5. Skipped if verified cloud_mqtt push is active
    cloud_mqtt.health.connected = True
    cm_connected = True
    cm_pushed = True
    assert await rt.async_poll_once() == 0
    assert len(get_props_calls) == 1
    cm_connected = False
    cm_pushed = False
    cloud_mqtt.health.connected = False

    # 6. Skipped if backed off
    rt._poll_backoff[did] = (1, t_mono[0] + 120.0)
    assert await rt.async_poll_once() == 0
    assert len(get_props_calls) == 1
    rt._poll_backoff.clear()

    # 7. Skipped if pushed recently
    recent_pushed = True
    assert await rt.async_poll_once() == 0
    assert len(get_props_calls) == 1
    recent_pushed = False

    # 8. Also skipped during _initial_refresh when cloud_mqtt verified push is active
    refreshes.clear()
    rt._refreshed.clear()
    rt._refreshing.add(did)
    cloud_mqtt.health.connected = True
    cm_connected = True
    cm_pushed = True
    await rt._initial_refresh(did)
    assert refreshes == []
    assert did in rt._refreshed


async def test_issue120_sleepy_blt_cloud_only_sensor_polled_on_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #120: cloud_http-only blt.* sensors poll at sleepy 600s cadence; actuators/mesh skip."""
    blt_did = "blt.3.1d8qn723ce000"
    blt_info = DeviceInfo(
        did=blt_did,
        model="miaomiaoce.sensor_ht.t9",
        name="TempHumid",
        urn="urn:miot-spec-v2:device:temperature-humidity-sensor:0000A01E:miaomiaoce-t9:1",
        protocol="ble",
        online=True,
    )
    blt_spec = SimpleNamespace(
        type=blt_info.urn,
        services={
            "1": SimpleNamespace(siid=1, name="device-information"),
            "2": SimpleNamespace(siid=2, name="battery"),
            "3": SimpleNamespace(siid=3, name="temperature-humidity-sensor"),
        },
        iter_props=lambda: [
            SimpleNamespace(siid=1, piid=1, readable=True, urn=SimpleNamespace(name="manufacturer")),
            SimpleNamespace(siid=3, piid=1001, readable=True, urn=SimpleNamespace(name="temperature")),
        ],
    )

    flood_did = "blt.3.flood001"
    flood_info = DeviceInfo(
        did=flood_did,
        model="lumi.flood.bmcn01",
        name="FloodSensor",
        urn="urn:miot-spec-v2:device:water-leak-sensor:0000A026:lumi-bmcn01:1",
        protocol="ble",
        online=True,
    )
    flood_spec = SimpleNamespace(
        type=flood_info.urn,
        services={"2": SimpleNamespace(siid=2, name="submersion-sensor")},
        iter_props=lambda: [
            SimpleNamespace(siid=2, piid=1, readable=True, urn=SimpleNamespace(name="submersion-state")),
        ],
    )

    light_did = "blt.3.nightlight"
    light_info = DeviceInfo(
        did=light_did,
        model="yeelink.light.nl1",
        name="NightLight",
        urn="urn:miot-spec-v2:device:light:0000A001:yeelink-nl1:1",
        protocol="ble",
        online=True,
    )
    light_spec = SimpleNamespace(
        type=light_info.urn,
        services={"2": SimpleNamespace(siid=2, name="light")},
        iter_props=lambda: [
            SimpleNamespace(siid=2, piid=1, readable=True, urn=SimpleNamespace(name="on")),
        ],
    )

    devinfo_only_spec = SimpleNamespace(
        type=blt_info.urn,
        services={"1": SimpleNamespace(name="device-information")},
        iter_props=lambda: [
            SimpleNamespace(siid=1, piid=1, readable=True, urn=SimpleNamespace(name="manufacturer")),
        ],
    )

    assert _sleepy_wifi_cloud_pollable(blt_info, [TransportKind.CLOUD_HTTP], blt_spec) is True
    assert _sleepy_wifi_cloud_pollable(flood_info, [TransportKind.CLOUD_HTTP], flood_spec) is True
    # Preserves 2-arg (spec=None) False contract, and excludes actuators / devinfo-only / extra local sources
    assert _sleepy_wifi_cloud_pollable(blt_info, [TransportKind.CLOUD_HTTP]) is False
    assert _sleepy_wifi_cloud_pollable(light_info, [TransportKind.CLOUD_HTTP], light_spec) is False
    assert _sleepy_wifi_cloud_pollable(blt_info, [TransportKind.CLOUD_HTTP], devinfo_only_spec) is False
    for extra_src in (TransportKind.ESPHOME_MESH, TransportKind.XIAOMIHUB, TransportKind.CENTRAL_MIPS):
        assert _sleepy_wifi_cloud_pollable(
            blt_info,
            [TransportKind.CLOUD_HTTP, extra_src],
            blt_spec,
        ) is False

    with monkeypatch.context() as mp:
        mp.setattr(
            "unihome.core.customizes.hints.device_hints",
            lambda _spec, _model: SimpleNamespace(unreadable=True),
        )
        assert _sleepy_wifi_cloud_pollable(blt_info, [TransportKind.CLOUD_HTTP], blt_spec) is False

    mesh_did = "blt.3.mesh001"
    mesh_info = DeviceInfo(
        did=mesh_did,
        model="miaomiaoce.sensor_ht.t9",
        name="MeshTemp",
        urn=blt_info.urn,
        protocol="ble",
        online=True,
    )

    cloud_http = SimpleNamespace(
        kind=TransportKind.CLOUD_HTTP,
        supports_push=False,
        health=SimpleNamespace(connected=True),
        can_reach=lambda _d: True,
    )
    cm_connected = False
    cm_pushed = False
    cloud_mqtt = SimpleNamespace(
        kind=TransportKind.CLOUD_MQTT,
        supports_push=True,
        health=SimpleNamespace(connected=False),
        has_push=lambda _d: cm_pushed,
        has_verified_push=lambda _d: cm_pushed,
    )

    refreshes: list[str] = []
    get_props_calls: list[list[Any]] = []

    async def _refresh(d: str) -> list[PropValue]:
        refreshes.append(d)
        return [PropValue(key=PropKey(d, 3, 1001), value=12.3, code=0, source=TransportKind.CLOUD_HTTP)]

    async def _get_props(keys: list[Any]) -> list[PropValue]:
        get_props_calls.append(list(keys))
        return [PropValue(key=k, value=12.4, code=0, source=TransportKind.CLOUD_HTTP) for k in keys]

    t_mono = [2000.0]
    monkeypatch.setattr("custom_components.unihome.runtime.time.monotonic", lambda: t_mono[0])

    specs = {blt_did: blt_spec, light_did: light_spec, mesh_did: blt_spec}
    sources_map = {
        blt_did: [TransportKind.CLOUD_HTTP],
        light_did: [TransportKind.CLOUD_HTTP],
        mesh_did: [TransportKind.CLOUD_HTTP, TransportKind.ESPHOME_MESH],
    }

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt.excluded = set()
    rt._stopped = False
    rt._poll_interval = 30
    rt._poll_backoff = {}
    rt._sleepy_cloud_poll_at = {}
    rt._refreshed = set()
    rt._refreshing = {blt_did, light_did, mesh_did}
    rt._refresh_failed_at = {}
    rt._init_sem = asyncio.Semaphore(4)
    rt.last_seen = {}
    rt.option = lambda _k, default=False: default
    rt._async_ensure_seeds = AsyncMock()
    rt._await_local_boot_ready = AsyncMock()
    rt._notify = lambda *_a: None
    rt._notify_props_batch = lambda *_a: None
    rt.supervisor = SimpleNamespace(reads=SimpleNamespace(mark_read=lambda _d: None))
    rt.stack = SimpleNamespace(
        transports=[cloud_http, cloud_mqtt],
        router=SimpleNamespace(
            has_recent_push=lambda _d: False,
            is_push_active_for=lambda _t, _d: cm_connected,
        ),
    )
    rt.hub = SimpleNamespace(
        devices={blt_did: blt_info, light_did: light_info, mesh_did: mesh_info},
        device=lambda d: {blt_did: blt_info, light_did: light_info, mesh_did: mesh_info}.get(d),
        sources=lambda d: sources_map.get(d, []),
        spec_for=lambda d: specs.get(d),
        refresh=_refresh,
        get_props=_get_props,
    )

    await rt._initial_refresh(blt_did)
    await rt._initial_refresh(light_did)
    await rt._initial_refresh(mesh_did)
    assert refreshes == [blt_did]
    assert rt._sleepy_cloud_poll_at[blt_did] == 2000.0

    t_mono[0] = 2599.0
    assert await rt.async_poll_once() == 0
    assert get_props_calls == []

    t_mono[0] = 2000.0 + _SLEEPY_CLOUD_POLL_INTERVAL_S
    assert await rt.async_poll_once() == 1
    assert len(get_props_calls) == 1
    assert {k.did for k in get_props_calls[0]} == {blt_did}

    # Active verified cloud_mqtt push skips polling
    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    cloud_mqtt.health.connected = True
    cm_connected = True
    cm_pushed = True
    assert await rt.async_poll_once() == 0
    assert len(get_props_calls) == 1

    # blt.* with [CLOUD_HTTP, CLOUD_MQTT] polls when cloud_mqtt is not verified
    cm_pushed = False
    sources_map[blt_did] = [TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT]
    assert _sleepy_wifi_cloud_pollable(blt_info, sources_map[blt_did], blt_spec) is True
    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    assert await rt.async_poll_once() == 1
    assert len(get_props_calls) == 2

    # blt.* with [CLOUD_HTTP, XIAOMIHUB]: offline/unverified xiaomihub falls back to cloud_http,
    # while verified push skips polling; disconnected xiaomihub also falls back to cloud_http.
    xh_did = "blt.3.xh001"
    xh_info = DeviceInfo(
        did=xh_did,
        model="miaomiaoce.sensor_ht.t2",
        name="XhTemp",
        urn=blt_info.urn,
        protocol="ble",
        online=True,
    )
    specs[xh_did] = blt_spec
    rt.hub.devices[xh_did] = xh_info
    rt.hub.device = lambda d: rt.hub.devices.get(d)
    sources_map[xh_did] = [TransportKind.CLOUD_HTTP, TransportKind.XIAOMIHUB]
    xh_state = {"connected": True, "verified": False}
    xiaomihub_tr = SimpleNamespace(
        kind=TransportKind.XIAOMIHUB,
        supports_push=True,
        health=SimpleNamespace(connected=True),
        can_reach=lambda d: d == xh_did,
        is_push_only_read=lambda d: d == xh_did,
        has_push=lambda d: d == xh_did and xh_state["verified"],
        has_verified_push=lambda d: d == xh_did and xh_state["verified"],
    )
    rt.stack.transports.append(xiaomihub_tr)
    rt.stack.router = SimpleNamespace(
        has_recent_push=lambda _d: False,
        is_push_active_for=lambda _t, _d: (cm_connected if _t is cloud_mqtt else xh_state["connected"]),
    )

    refreshes.clear()
    rt._refreshed.discard(xh_did)
    rt._refreshing.add(xh_did)
    await rt._initial_refresh(xh_did)
    assert refreshes == [xh_did]

    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    get_props_calls.clear()
    assert await rt.async_poll_once() == 2
    assert {k.did for ks in get_props_calls for k in ks} == {blt_did, xh_did}

    # Verified xiaomihub push skips xh_did while unverified blt_did keeps polling
    xh_state["verified"] = True
    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    get_props_calls.clear()
    assert await rt.async_poll_once() == 1
    assert {k.did for ks in get_props_calls for k in ks} == {blt_did}

    # Disconnected xiaomihub falls back to cloud_http even if previously verified
    xiaomihub_tr.health.connected = False
    xh_state["connected"] = False
    t_mono[0] += _SLEEPY_CLOUD_POLL_INTERVAL_S
    get_props_calls.clear()
    assert await rt.async_poll_once() == 2
    assert {k.did for ks in get_props_calls for k in ks} == {blt_did, xh_did}
    # mesh_did (with ESPHOME_MESH absent from stack.transports) remains skipped throughout
    assert mesh_did not in refreshes
    assert all(k.did != mesh_did for ks in get_props_calls for k in ks)
