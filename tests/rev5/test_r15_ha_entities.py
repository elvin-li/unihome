"""Regression & coverage tests for Lane 4 (r15-ha-entities)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.components import number as ha_number  # noqa: E402
from homeassistant.components.light import ColorMode  # noqa: E402
from homeassistant.components.notify import NotifyEntityFeature  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError  # noqa: E402

import custom_components.unihome as integ  # noqa: E402
from custom_components.unihome import device_trigger, runtime as rt_mod, xiaoai_bridge  # noqa: E402
from custom_components.unihome.alarm_control_panel import UniHomeAlarm  # noqa: E402
from custom_components.unihome.binary_sensor import UniHomeBinarySensor, _motion_timeout_for  # noqa: E402
from custom_components.unihome.button import UniHomeButton  # noqa: E402
from custom_components.unihome.climate import UniHomeClimate  # noqa: E402
from custom_components.unihome.cover import UniHomeCover  # noqa: E402
from custom_components.unihome.device_notices import DeviceNotices  # noqa: E402
from custom_components.unihome.entity import UniHomeEntity  # noqa: E402
from custom_components.unihome.fan import UniHomeFan, pct_from_speed, speed_from_pct  # noqa: E402
from custom_components.unihome.light import UniHomeLight, int_to_rgb  # noqa: E402
from custom_components.unihome.lock import UniHomeLock  # noqa: E402
from custom_components.unihome.migration import _runtime_hints  # noqa: E402
from custom_components.unihome.notify import UniHomeNotify  # noqa: E402
from custom_components.unihome.number import UniHomeNumber  # noqa: E402
from custom_components.unihome.sensor import UniHomeBinaryText, UniHomeLinkStat, UniHomeSensor  # noqa: E402
from custom_components.unihome.water_heater import UniHomeWaterHeater  # noqa: E402
from tests.ha.conftest import (  # noqa: E402
    DOMAIN,
    LIGHT_URN,
    harness,  # noqa: F401
    hass,  # noqa: F401
    light_info,
    plug_info,
    spec_loader,  # noqa: F401
)
from tests.tha2.conftest import FakeRt, FakeSpec, INFO, desc, make  # noqa: E402
from unihome.core import bus as topics  # noqa: E402
from unihome.core.customizes import miio2miot, store as customizes_store  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef  # noqa: E402
from unihome.core.types import DeviceInfo, Event, PropValue, TransportKind  # noqa: E402


# ---------------------------------------------------------------------------
# 1. via_device_id HA < 2026.8 compatibility & out-of-order child linking
# ---------------------------------------------------------------------------


async def test_via_device_id_legacy_ha_compat_and_out_of_order_children(hass, harness):
    from homeassistant.helpers import device_registry as dr

    gw = plug_info(did="900", name="Gateway")
    child = light_info(did="901", parent_did="900", protocol="zigbee")
    harness.add(TransportKind.XIAOMIHUB, [child])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    reg = dr.async_get(hass)

    # Child arrived before parent: via_device_id is unset initially
    d_child = reg.async_get_device({(DOMAIN, "901")})
    assert d_child is not None and d_child.via_device_id is None

    # Populate manager cache to verify eviction on parent arrival
    rt.manager._dinfo = {"901": {"stale": True}}
    rt.hub.merge_devices(TransportKind.XIAOMIHUB, [gw])
    d_gw = rt.async_register_device(rt.hub.device("900"))
    assert d_child.via_device_id == d_gw.id
    assert "901" not in rt.manager._dinfo

    # Simulate HA 2024.7-2026.7 DeviceRegistry (accepts via_device, not via_device_id)
    orig_get_or_create = reg.async_get_or_create

    def legacy_get_or_create(
        *,
        identifiers,
        config_entry_id=None,
        name=None,
        model=None,
        manufacturer=None,
        sw_version=None,
        configuration_url=None,
        via_device=None,
    ):
        return orig_get_or_create(
            identifiers=identifiers,
            config_entry_id=config_entry_id,
            name=name,
            model=model,
            manufacturer=manufacturer,
            sw_version=sw_version,
            configuration_url=configuration_url,
            via_device=via_device,
        )

    reg.async_get_or_create = legacy_get_or_create  # type: ignore[method-assign]
    cinfo = rt.device_info(rt.hub.device("901"))
    assert cinfo.get("via_device") == (DOMAIN, "900")
    assert "via_device_id" not in cinfo


# ---------------------------------------------------------------------------
# 2. Manifest, BLE/ESPHome/XiaoAI wiring, lifecycle, polls, payloads & notices
# ---------------------------------------------------------------------------


def test_manifest_includes_bluetooth_after_dependency():
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads(
        (root / "custom_components" / "unihome" / "manifest.json").read_text(encoding="utf-8")
    )
    assert "bluetooth" in manifest["after_dependencies"]


async def test_bluetooth_source_factory_and_esphome_ble_callback(hass, harness, monkeypatch):
    from unihome.ble import HaBluetoothSource

    hass.config.components = ("bluetooth",)
    harness.install()
    # Remove injected stack parts so __init__ constructs StackParts with HaBluetoothSource
    hass.data[DOMAIN].pop(integ.INJECT_STACK_PARTS, None)

    captured: dict[str, Any] = {}

    async def fake_build(factory, options, bus, providers, parts=None, *, config_dir=None):
        captured["parts"] = parts
        ble = SimpleNamespace(ingest_advertisement=lambda adv: 1)
        return SimpleNamespace(
            hub=SimpleNamespace(
                devices={},
                device=lambda _d: None,
                spec_for=lambda _d: None,
                children=lambda _d: [],
                on_device=lambda _cb: (lambda: None),
                sources=lambda _d: set(),
            ),
            router=None,
            transports=[],
            ble=ble,
            start=lambda: None,
            stop=lambda: None,
        )

    monkeypatch.setattr(integ.sa, "build", fake_build)
    entry = ConfigEntry(
        DOMAIN, data={"mode": "local"}, options={"poll_interval": 0}, title="UniHome", unique_id=DOMAIN
    )
    hass.config_entries.entries[entry.entry_id] = entry
    ok = await integ.async_setup_entry(hass, entry)
    assert ok is True
    parts = captured["parts"]
    assert parts is not None and callable(parts.ble_source_factory)
    src = parts.ble_source_factory(SimpleNamespace())
    assert isinstance(src, HaBluetoothSource) and src.hass is hass

    rt = entry.runtime_data
    assert rt.esphome._ble_adv_callback == rt.stack.ble.ingest_advertisement

    await integ.async_unload_entry(hass, entry)
    assert rt.esphome._ble_adv_callback is None


async def test_initial_sync_done_guard_and_bounded_add_all(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info(), plug_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    assert rt._initial_sync_done is True

    # Reset flag and simulate pre-sync _on_device burst: no duplicate spawn
    spawned: list[Any] = []
    orig_spawn = rt._spawn

    def spy_spawn(coro):
        spawned.append(coro)
        return orig_spawn(coro)

    rt._initial_sync_done = False
    monkeypatch.setattr(rt, "_spawn", spy_spawn)
    rt._on_device(light_info(), False)
    assert spawned == []

    # async_add_all sets _initial_sync_done = True and bounds concurrency
    active = 0
    max_active = 0

    async def slow_add(did, *, force_retry=False):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return 1

    monkeypatch.setattr(rt, "async_add_device", slow_add)
    for i in range(25):
        rt.hub._devices[f"extra_{i}"] = SimpleNamespace(info=light_info(did=f"extra_{i}"))
    total = await rt.async_add_all()
    assert rt._initial_sync_done is True
    assert total == len(rt.hub.devices)
    assert max_active <= 16


async def test_supervisor_request_many_proxy_exemption_and_note_push(hass, harness, monkeypatch):
    proxy = DeviceInfo(did="proxy.gw1", model="fake.light.v1", name="Proxy", urn=LIGHT_URN, online=False)
    blt = DeviceInfo(did="blt.123", model="fake.light.v1", name="BLE", urn=LIGHT_URN, online=False)
    d1 = light_info(did="1001")
    d2 = plug_info(did="1002")
    harness.add(TransportKind.XIAOMIHUB, [d1, d2, proxy, blt], state={("1001", 2, 1): False})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    # proxy.* exempted alongside blt.*
    assert rt.available("proxy.gw1") is True
    assert rt.available("blt.123") is True

    # Staggered delays delay + idx * 0.05
    scheduled: list[float] = []
    orig_call_later = hass.loop.call_later

    def spy_call_later(delay, cb, *args):
        scheduled.append(round(delay, 3))
        return orig_call_later(delay, cb, *args)

    monkeypatch.setattr(hass.loop, "call_later", spy_call_later)
    reads = rt.supervisor.reads
    reads.boot_read.clear()
    reads.last_read.clear()
    reads.request_many(["1001", "1002", "proxy.gw1"], delay=0.2, boot=False)
    assert scheduled == [0.2, 0.25, 0.3]
    assert len(reads._stagger_handles) == 3
    reads.cancel()
    assert reads._stagger_handles == set()

    # async_set calls reads.note_push(did)
    pushed: list[str] = []
    monkeypatch.setattr(reads, "note_push", lambda did: pushed.append(did))
    await rt.async_set("1001", {(2, 1): True})
    assert pushed == ["1001"]


async def test_poll_loop_jitter(monkeypatch):
    slept: list[float] = []
    rt = rt_mod.UniHomeRuntime.__new__(rt_mod.UniHomeRuntime)
    rt._stopped = False

    async def fake_sleep(dur):
        slept.append(dur)
        if len(slept) >= 5:
            rt._stopped = True

    async def fake_poll_once():
        return 0

    monkeypatch.setattr(rt_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(rt, "async_poll_once", fake_poll_once)
    await rt._poll_loop(100)
    assert len(slept) == 5
    assert all(90.0 <= s <= 110.0 for s in slept)


async def test_trim_memory_on_event_loop_preserves_shipped_and_miio2miot(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    customizes_store.load_customizes()
    miio2miot._data()
    assert customizes_store._shipped.cache_info().currsize == 1
    assert miio2miot._data.cache_info().currsize == 1

    called_on_thread: list[int] = []
    main_tid = __import__("threading").get_ident()
    monkeypatch.setattr(
        rt.hub.specs, "trim_caches", lambda: called_on_thread.append(__import__("threading").get_ident())
    )
    monkeypatch.setattr(
        hass,
        "async_add_executor_job",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not use executor")),
        raising=False,
    )

    rt._trim_memory()
    assert called_on_thread == [main_tid]
    assert customizes_store._shipped.cache_info().currsize == 1
    assert miio2miot._data.cache_info().currsize == 1

    # _trim_all_caches uses miio2miot.clear_cache() when invoked directly
    cleared = []
    orig_clear = miio2miot.clear_cache
    monkeypatch.setattr(miio2miot, "clear_cache", lambda: (cleared.append(1), orig_clear()))
    rt_mod._trim_all_caches(None)
    assert cleared == [1]


def test_transport_rows_and_hubs_payload_edge_cases():
    rt = rt_mod.UniHomeRuntime.__new__(rt_mod.UniHomeRuntime)
    rt.entry = SimpleNamespace(
        options={
            "xiaomihub": {"host": "192.0.2.10"},
            "transports": {"xiaomihub": {"enabled": False}, "miio_lan": {"enabled": None}},
            "central_hosts": [{"host": "192.0.2.20", "port": 18883, "name": "Manual Hub"}],
            "gateways": [{"host": "192.0.2.30"}, {"host": "192.0.2.31", "model_class": "mgl03"}],
        }
    )
    rt.excluded = set()
    rt.account = None
    rt.hub = SimpleNamespace(devices={}, spec_for=lambda _d: None)
    rt.stack = SimpleNamespace(
        transports=[
            SimpleNamespace(
                kind=TransportKind.GATEWAY_ROOT,
                health=SimpleNamespace(connected=True, state="connected", rtt_ms_ewma=3.0, errors=0),
                config=SimpleNamespace(host="192.0.2.31"),
                can_reach=lambda _d: False,
                supports_push=True,
            )
        ],
        router=SimpleNamespace(name_of=lambda t: "gateway_root"),
        platforms=[],
        status_rows=lambda: [
            {"kind": "xiaomihub", "enabled": False, "source": "config", "reason": "switched off", "error": ""},
            {"kind": "miio_lan", "enabled": False, "source": "none", "reason": "none found", "error": ""},
        ],
        snapshot=lambda: {"extra_hubs": [{"host": "192.0.2.21", "name": "Discovered Central"}]},
    )

    rows = {r["kind"]: r for r in rt.transport_rows()}
    assert rows["xiaomihub"]["state"] == "disabled"
    assert rows["miio_lan"]["state"] == "idle"  # source != "config" must NOT show "disabled"

    hubs = rt.hubs_payload(list(rows.values()))
    assert hubs["xiaomihub"]["state"] == "disabled"

    # Unbuilt xiaomihub when not explicitly disabled -> "idle" (never "searching")
    rt.entry.options["transports"]["xiaomihub"]["enabled"] = None
    hubs2 = rt.hubs_payload([])
    assert hubs2["xiaomihub"]["state"] == "idle"

    # gw_rows matched by host (192.0.2.30 idle, 192.0.2.31 connected)
    gw_by_host = {g["host"]: g for g in hubs["gateways"]}
    assert gw_by_host["192.0.2.30"]["state"] == "idle"
    assert gw_by_host["192.0.2.31"]["state"] == "connected"

    # Uncertified central hubs surfaced as waiting_certs
    c_by_host = {c["host"]: c for c in hubs["central"]}
    assert c_by_host["192.0.2.20"]["state"] == "waiting_certs"
    assert c_by_host["192.0.2.21"]["state"] == "waiting_certs"


async def test_cloud_resumed_calls_apply_account_and_stop_awaits_tasks(hass):
    called: list[tuple[Any, Any]] = []

    async def apply_account(snap, session=None):
        called.append((snap, session))
        return []

    rt = rt_mod.UniHomeRuntime.__new__(rt_mod.UniHomeRuntime)
    rt.hass = hass
    rt.stack = SimpleNamespace(
        apply_account=apply_account,
        transports=[],
        router=None,
        stop=lambda: None,
    )
    rt.account = SimpleNamespace(cloud=lambda: {"region": "cn"}, scenes=lambda: [])
    rt.supervisor = SimpleNamespace(
        look_soon=lambda: None,
        on_path_back=lambda _t: None,
        stop=lambda: None,
        issues=SimpleNamespace(clear_all=lambda: None),
    )
    rt._scene_adder = None
    rt._unsubs = []
    rt._flush_handle = None
    rt._sample_handle = None
    rt._health_handle = None
    rt._trim_handle = None
    rt._poll_task = None
    rt._poll_backoff = {}
    rt._dirty = set()
    rt._panel_subs = []
    rt._listeners = {}
    rt._pending_props = {}
    rt.logs = rt_mod.LogBuffer()
    rt.notices = SimpleNamespace(async_stop=lambda: asyncio.sleep(0))
    rt.esphome_bridge = SimpleNamespace(close=lambda: None)
    rt.esphome = SimpleNamespace(async_close=lambda: asyncio.sleep(0))
    rt.sgcc = SimpleNamespace(async_close=lambda: asyncio.sleep(0))
    rt._tasks = set()

    await rt.async_cloud_resumed()
    assert called == [(None, {"region": "cn"})]

    task_cancelled = False

    async def sleeper():
        nonlocal task_cancelled
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            task_cancelled = True
            raise

    rt._spawn(sleeper())
    await asyncio.sleep(0)
    await rt.async_stop()
    assert task_cancelled is True
    assert rt._tasks == set()


async def test_setup_failure_closes_account_unload_clears_overrides_and_protects_scenes(hass, harness):
    closed = []

    class FakeAcc:
        client_id = "cid"

        def key_provider(self):
            return None

        def cloud(self):
            return None

        def devices(self):
            return []

        def central_cert(self):
            return None

        async def async_load(self, **_kw):
            return None

        async def async_close(self):
            closed.append(1)

    harness.install()
    hass.data[DOMAIN][integ.INJECT_ACCOUNT] = lambda _h, _e: FakeAcc()
    hass.data[DOMAIN][integ.INJECT_STACK_FACTORY] = lambda *_a, **_kw: (_ for _ in ()).throw(
        RuntimeError("boom")
    )
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={"poll_interval": 0}, unique_id=DOMAIN)
    hass.config_entries.entries[entry.entry_id] = entry
    with pytest.raises(ConfigEntryNotReady):
        await integ.async_setup_entry(hass, entry)
    assert closed == [1]

    # Now test unload clears user customizes and protects cloud_scenes_* while loaded
    hass.data[DOMAIN].pop(integ.INJECT_ACCOUNT, None)
    hass.data[DOMAIN].pop(integ.INJECT_STACK_FACTORY, None)
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry2 = await harness.setup(options={"customizes": {"acme.test.v1": {"icon": "mdi:fan"}}})
    assert customizes_store.get_user_customizes()
    assert (
        await integ.async_remove_config_entry_device(
            hass, entry2, SimpleNamespace(identifiers={(DOMAIN, f"cloud_scenes_{entry2.entry_id}")})
        )
        is False
    )
    assert await hass.config_entries.async_unload(entry2.entry_id) is True
    assert customizes_store.get_user_customizes() == {}


async def test_xiaoai_session_fallback_and_awaited_unload(hass, harness, monkeypatch):
    from homeassistant.helpers import aiohttp_client

    created_sessions: list[Any] = []
    closed_sessions: list[Any] = []

    class FakeSession:
        closed = False

        async def close(self):
            self.closed = True
            closed_sessions.append(self)

    monkeypatch.setattr(
        aiohttp_client,
        "async_create_clientsession",
        lambda _h, **_kw: (s := FakeSession(), created_sessions.append(s))[0],
        raising=False,
    )
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()

    assert len(created_sessions) == 0
    mgr = xiaoai_bridge.get_manager(hass, entry.runtime_data)
    sess = mgr._session._ensure()
    assert len(created_sessions) == 1
    assert sess is created_sessions[0]

    await hass.config_entries.async_unload(entry.entry_id)
    assert mgr._closed is True
    assert closed_sessions == created_sessions


async def test_device_notices_multi_ignores_ecosystem_miio_lan():
    class ZhongHongTransport:
        __module__ = "unihome.platforms.zhonghong.transport"
        kind = TransportKind.MIIO_LAN
        health = SimpleNamespace(instance_id="zhonghong:192.0.2.5:43708")

        @staticmethod
        def can_reach(did: str) -> bool:
            return did.startswith("zh_")

    class HaierLanTransport:
        __module__ = "unihome.platforms.haier.transport"
        kind = TransportKind.MIIO_LAN

        @staticmethod
        def can_reach(did: str) -> bool:
            return did.startswith("haier_")

    class AqaraLanTransport:
        __module__ = "unihome.platforms.aqara.lan"
        kind = TransportKind.MIIO_LAN

        @staticmethod
        def can_reach(did: str) -> bool:
            return did.startswith("lumi.")

    core_miio = SimpleNamespace(kind=TransportKind.MIIO_LAN)
    events: list[tuple[str, dict]] = []
    hass = SimpleNamespace(
        loop=asyncio.get_running_loop(),
        bus=SimpleNamespace(async_fire=lambda t, d: events.append((t, d))),
        data={},
        config=SimpleNamespace(language="en"),
        async_create_task=lambda coro: asyncio.create_task(coro),
    )

    class _MemStore:
        def __init__(self, data):
            self.data = data

        async def async_load(self):
            return self.data

        async def async_save(self, data):
            self.data = data

    stored = {
        "devices": {
            "d1": {"name": "Plug 1", "model": "m", "sources": ["miio_lan"]},
            "d2": {"name": "Plug 2", "model": "m", "sources": ["miio_lan"]},
            "zh_1": {"name": "VRF 1", "model": "zh", "sources": ["miio_lan"]},
        }
    }
    rt = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        hub=SimpleNamespace(devices={}, device=lambda _d: None, sources=lambda _d: set()),
        excluded=set(),
        _judge=lambda _d: False,
        language="en",
        _tasks=set(),
        _router_transports=lambda: [
            ("miio_lan", core_miio),
            ("miio_lan#2", ZhongHongTransport()),
            ("miio_lan#3", HaierLanTransport()),
            ("miio_lan#4", AqaraLanTransport()),
        ],
    )
    notices = DeviceNotices(rt, store=_MemStore(stored), debounce_s=0.01, seed_s=0.0)
    await notices.async_start()
    assert notices._multi("miio_lan") is False
    notices.on_devices((TransportKind.MIIO_LAN, [DeviceInfo(did="d1", model="m", name="Plug 1")]))
    await notices._flush()
    assert [d["did"] for t, d in events if t == "unihome_device_removed"] == ["d2"]
    assert "zh_1" in notices.known


# ---------------------------------------------------------------------------
# 3. Coercion, customizes wiring, __new__ safety, and churn elimination
# ---------------------------------------------------------------------------


async def test_role_write_coercion_and_water_heater_step():
    from unihome.core.spec import parse_spec

    rt = FakeRt()
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:water-heater:0000A02A:test:1",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:water-heater:0000783E:test:1",
            "properties": [{
                "iid": 1,
                "type": "urn:miot-spec-v2:property:target-temperature:00000021:test:1",
                "format": "uint8",
                "access": ["read", "write"],
                "value-range": [30, 75, 5],
            }],
        }],
    })
    rt.hub.spec = spec
    d = desc(
        Platform.WATER_HEATER,
        {"target_temperature": (2, 1)},
        temp_range=(30, 75, 5),
    )
    wh = UniHomeWaterHeater(rt, INFO, d)
    assert wh.target_temperature_step == 5.0
    await wh.async_set_temperature(temperature=42.4)
    assert rt.last == {(2, 1): 40}


async def test_stepped_fan_and_lock_read_only_error():
    rt = FakeRt()
    rt.hub.spec = FakeSpec({(2, 2): (0, 100, 25)})
    fan, _ = make(
        UniHomeFan,
        {"on": (2, 1), "speed": (2, 2)},
        rt=rt,
        platform=Platform.FAN,
        speed_range=(0, 100),
    )
    assert fan._enable_turn_on_off_backwards_compatibility is False
    assert fan.speed_count == 5
    assert pct_from_speed(25, 0, 100, 25) == 40
    assert speed_from_pct(30, 0, 100, 25) == 25
    await fan.async_set_percentage(30)
    assert rt.last[(2, 2)] == 25

    big_fan, _ = make(
        UniHomeFan,
        {"on": (2, 1), "speed": (2, 2)},
        platform=Platform.FAN,
        speed_range=(1, 1000),
    )
    assert big_fan.speed_count == 100

    ro_lock, _ = make(UniHomeLock, {"state": (2, 1)}, platform=Platform.LOCK)
    with pytest.raises(HomeAssistantError):
        await ro_lock.async_lock()
    with pytest.raises(HomeAssistantError):
        await ro_lock.async_unlock()


async def test_light_mireds_and_rgb_tuple():
    assert int_to_rgb((255, 128, 64)) == (255, 128, 64)
    rt = FakeRt()
    ent, _ = make(
        UniHomeLight,
        {"on": (2, 1), "color_temp": (2, 2), "color": (2, 3)},
        rt=rt,
        platform=Platform.LIGHT,
        color_temp_kelvin=(153, 500),
    )
    assert ent.supported_color_modes == {ColorMode.COLOR_TEMP, ColorMode.RGB}
    assert ent.min_color_temp_kelvin == 2000
    assert ent.max_color_temp_kelvin == 6536
    rt.values[(2, 2)] = 250
    assert ent.color_temp_kelvin == 4000
    rt.values[(2, 3)] = (10, 20, 30)
    assert ent.rgb_color == (10, 20, 30)
    await ent.async_turn_on(color_temp_kelvin=4000)
    assert rt.last == {(2, 1): True, (2, 2): 250}


async def test_customizes_wiring_across_platforms():
    # icon + string-key values + duplicate/empty option disambiguation
    rt = FakeRt()
    rt.lists[(2, 1)] = [(0, ""), (1, "Normal"), (2, "Normal")]
    ent, _ = make(
        UniHomeEntity,
        {"value": (2, 1)},
        rt=rt,
        icon="mdi:fan",
        value_labels={"0": "Zero", 1: "Normal", "2": "Normal"},
    )
    assert ent.icon == "mdi:fan"
    assert ent.labels() == [(0, "Zero"), (1, "Normal (1)"), (2, "Normal (2)")]
    assert ent.label_of("value", 2) == "Normal (2)"
    assert ent.lookup_label("value", "Normal (2)") == 2

    # string-key values fallback in entity.vlist
    rt2 = FakeRt()
    ent2, _ = make(UniHomeEntity, {"value": (2, 1)}, rt=rt2, values={"0": "Off", "1": "On"})
    assert ent2.describe("value", 1) == "On"

    # alarm_control_panel string-key fallback
    alarm, _ = make(
        UniHomeAlarm,
        {"mode": (2, 1)},
        platform=Platform.ALARM_CONTROL_PANEL,
        arm_states={"0": "disarmed", "1": "armed_home"},
    )
    alarm.rt.values[(2, 1)] = 1
    assert alarm.alarm_state == "armed_home"

    # reverse_state on binary_sensor, binary_text, and device_trigger
    bs, rt_bs = make(
        UniHomeBinarySensor,
        {"value": (2, 1)},
        platform=Platform.BINARY_SENSOR,
        reverse_state=True,
    )
    rt_bs.values[(2, 1)] = True
    assert bs.is_on is False
    bt = UniHomeBinaryText(rt_bs, INFO, desc(Platform.SENSOR, {"value": (2, 1)}, reverse_state=True))
    assert bt.native_value == "Off"
    assert device_trigger._resolve_state_bool(rt_bs, "9001", bs.desc, "binary_sensor", True) is False

    # value_ratio on sensor and number
    sen = UniHomeSensor(rt_bs, INFO, desc(Platform.SENSOR, {"value": (2, 1)}, value_ratio=0.01))
    rt_bs.values[(2, 1)] = 1234
    assert sen.native_value == 12.34

    num, rt_num = make(
        UniHomeNumber,
        {"value": (2, 1)},
        platform=Platform.NUMBER,
        min=0,
        max=100,
        step=1,
        value_ratio=0.1,
    )
    assert (num.native_min_value, num.native_max_value, num.native_step) == (0.0, 10.0, 0.1)
    rt_num.values[(2, 1)] = 45
    assert num.native_value == 4.5
    await num.async_set_native_value(4.5)
    assert rt_num.last == {(2, 1): 45}

    # button params
    btn, rt_btn = make(
        UniHomeButton,
        {},
        actions={"press": (2, 1)},
        platform=Platform.BUTTON,
        params=[42, "ok"],
    )
    await btn.async_press()
    assert rt_btn.actions == [(2, 1, (42, "ok"))]

    # cover customizes + status-based is_closed
    cov, rt_cov = make(
        UniHomeCover,
        {"motor": (2, 1), "position": (2, 2), "target_position": (2, 3), "status": (2, 4)},
        platform=Platform.COVER,
        motor_values={"open": 1, "close": 2, "stop": 0},
        motor_reverse=True,
        position_reverse=True,
        cover_position_mapping={0: 0, 1: 50, 2: 100},
        deviated_position=3,
    )
    rt_cov.lists[(2, 4)] = [(1, "Closed"), (2, "Opened")]
    rt_cov.values[(2, 2)] = 1
    assert cov.current_cover_position == 50
    rt_cov.values[(2, 2)] = 0  # reversed -> 100, within deviated_position=3 -> 100
    assert cov.current_cover_position == 100
    rt_cov.values[(2, 4)] = 1  # status "Closed" with position_reverse -> is_closed=False
    assert cov.is_closed is False
    await cov.async_open_cover()
    assert rt_cov.last == {(2, 1): 2}  # motor_reverse sends close command

    # target2current_position
    cov2, rt_cov2 = make(
        UniHomeCover,
        {"position": (2, 2), "target_position": (2, 3)},
        platform=Platform.COVER,
        target2current_position=True,
    )
    rt_cov2.values.update({(2, 2): 10, (2, 3): 80})
    assert cov2.current_cover_position == 80


def test_new_safety_and_platform_metadata_fixes():
    # Every entity class must tolerate __new__ without raising AttributeError on class defaults
    for cls in (
        UniHomeEntity,
        UniHomeBinarySensor,
        UniHomeSensor,
        UniHomeBinaryText,
        UniHomeLight,
        UniHomeClimate,
        UniHomeFan,
        UniHomeCover,
        UniHomeNumber,
        UniHomeAlarm,
        UniHomeLinkStat,
    ):
        obj = cls.__new__(cls)
        assert hasattr(obj, "_refs")
        assert hasattr(obj, "_sorted_refs")
        assert hasattr(obj, "_last_snap")
        # hass is None -> async_write_ha_state is a safe no-op
        obj.async_write_ha_state()

    assert UniHomeClimate.__new__(UniHomeClimate)._attr_hvac_modes == []

    # UniHomeNotify sets TITLE feature when >1 input
    n_ent, _ = make(UniHomeNotify, {}, actions={"notify": (2, 1)}, platform=Platform.NOTIFY, inputs=[1, 2])
    assert n_ent.supported_features == NotifyEntityFeature.TITLE

    # UniHomeNumber NumberDeviceClass
    orig_ndc = getattr(ha_number, "NumberDeviceClass", None)
    try:
        from enum import StrEnum

        class _NDC(StrEnum):
            TEMPERATURE = "temperature"

        ha_number.NumberDeviceClass = _NDC  # type: ignore[attr-defined]
        import custom_components.unihome.number as num_mod

        num_mod.NumberDeviceClass = _NDC
        num_ent = UniHomeNumber(
            FakeRt(),
            INFO,
            EntityDesc(
                platform=Platform.NUMBER,
                key="n1",
                name="Temp",
                siid=2,
                device_class="temperature",
                props={"value": PropRef(2, 1)},
                options={"min": 0, "max": 50, "step": 1},
            ),
        )
        assert num_ent.device_class == _NDC.TEMPERATURE
    finally:
        if orig_ndc is None:
            delattr(ha_number, "NumberDeviceClass")
        else:
            ha_number.NumberDeviceClass = orig_ndc
        import custom_components.unihome.number as num_mod

        num_mod.NumberDeviceClass = orig_ndc

    # UniHomeSensor clears state_class for date / timestamp / enum
    for dc in ("date", "timestamp", "enum"):
        s_ent = UniHomeSensor(
            FakeRt(),
            INFO,
            EntityDesc(
                platform=Platform.SENSOR,
                key=f"s_{dc}",
                name=dc,
                siid=2,
                device_class=dc,
                props={"value": PropRef(2, 1)},
                options={"state_class": "measurement"},
            ),
        )
        assert s_ent.state_class is None

    # Climate vlist("swing")
    rt_c = FakeRt()
    rt_c.lists[(2, 7)] = [(0, "Stop"), (1, "Vertical"), (2, "Horizontal")]
    rt_c.lists[(2, 2)] = [(0, "Auto"), (1, "Cool")]
    clim, _ = make(
        UniHomeClimate,
        {"on": (2, 1), "mode": (2, 2), "swing": (2, 7)},
        rt=rt_c,
        platform=Platform.CLIMATE,
    )
    assert clim.swing_modes == ["Stop", "Vertical", "Horizontal"]
    rt_c.values[(2, 7)] = 1
    assert clim.swing_mode == "Vertical"


async def test_binary_sensor_motion_event_gate_and_no_fake_prop(hass, harness):
    # _motion_timeout_for uses load_customizes().model_options(model) without AttributeError
    tmo = _motion_timeout_for(SimpleNamespace(model="lumi.sensor_motion.v2"), "motion")
    assert tmo == 90.0

    harness.add(
        TransportKind.XIAOMIHUB,
        [DeviceInfo(did="lumi.158d000111", model="lumi.sensor_motion.v2", name="Motion", urn=LIGHT_URN)],
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    # Publish a motion event through rt.bus (passes through EventGate -> _notify -> _handle_event)
    seen_props: list[PropValue] = []
    rt.bus.subscribe(topics.PROP, seen_props.append)

    desc_m = EntityDesc(
        platform=Platform.BINARY_SENSOR,
        key="motion_2_1",
        name="Motion",
        siid=2,
        device_class="motion",
        props={"value": PropRef(2, 1)},
    )
    ent = UniHomeBinarySensor(rt, rt.hub.device("lumi.158d000111"), desc_m)
    ent.hass = hass
    ent._motion_timeout = 0.04
    await ent.async_added_to_hass()

    import time

    ev = Event(
        did="lumi.158d000111",
        siid=2,
        eiid=1,
        ts=time.monotonic() + 1.0,
        source=TransportKind.XIAOMIHUB,
    )
    rt.bus.publish(topics.EVENT, ev)
    assert ent.is_on is True
    # Duplicate replayed event dropped by EventGate
    rt.bus.publish(topics.EVENT, ev)
    assert rt.supervisor.events.dropped["duplicate"] >= 1

    await asyncio.sleep(0.06)
    assert ent.is_on is False
    # Neither motion activation nor expiry published fake PROP packets onto rt.bus
    assert [p for p in seen_props if p.key.did == "lumi.158d000111"] == []


async def test_link_stat_no_churn_and_display_refresh(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [plug_info()], state={("1002", 3, 2): 10.0})
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"link_stats": True})
    rt = entry.runtime_data
    ents = harness.entities(entry)

    path_stat = ents["1002_link_path"]
    w_before = path_stat.__dict__.get("writes", 0)
    for _ in range(20):
        path_stat._on_push("prop", (3, 2))
    assert path_stat.__dict__.get("writes", 0) == w_before

    # kind == "display" forces refresh even when prop values are unchanged
    power = ents["1002_sensor_3_2"]
    pw_before = power.writes
    rt._notify("1002", "prop", None)
    assert power.writes == pw_before
    rt._notify("1002", "display", None)
    assert power.writes == pw_before + 1


def test_migration_runtime_hints_uses_devices_values_and_manager_objects():
    ent = SimpleNamespace(unique_id="1001_light_2")
    info = light_info(did="1001")
    rt = SimpleNamespace(
        hub=SimpleNamespace(devices={"1001": info}),
        manager=SimpleNamespace(objects={"1001_light_2": ent}),
    )
    entry = ConfigEntry(DOMAIN)
    entry.runtime_data = rt
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: [entry] if dom in (None, DOMAIN) else []
        )
    )
    devs, ents = _runtime_hints(hass)
    assert devs == {"1001": info}
    assert ents == {"1001_light_2": ent}
