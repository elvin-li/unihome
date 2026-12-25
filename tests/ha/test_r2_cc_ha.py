"""Round 2 audit regression & coverage tests for slice S13_r2_cc_ha."""
from __future__ import annotations



import asyncio
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError

from custom_components.unihome import (
    _apply_live_options,
    _can_apply_options_live,
    const as unihome_const,
    services as unihome_services,
)
from custom_components.unihome.bridges.omni_bridge import SmartCoreOmniManager
from custom_components.unihome.camera import UniHomeCamera, UniHomeDirectCamera
from custom_components.unihome.const import DOMAIN, LIVE_KEYS, SERVICES
from custom_components.unihome.core.device_notices import DeviceNotices
from custom_components.unihome.core.light_groups import UniHomeLightGroupEntity
from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
from custom_components.unihome.core.stack_adapter import (
    DiscoveredCentralHubs,
    _scan_yaml_bt_proxies,
)
from custom_components.unihome.ws import migration as ws_mig
from custom_components.unihome.ws import smartcore as ws_sc
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo, TransportKind

from .conftest import FakeConnection, light_info
# ------------------------------------------------------------------ R2[18]: runtime.py dead ecosystems_payload


async def test_r2_18_esphome_auto_assign_rooms_pushes_devices_without_ecosystems_payload(
    hass, harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = await harness.setup(options={"esphome": {"enabled": True}})
    rt = entry.runtime_data

    pushed: list[tuple[str, Any]] = []
    rt._panel_subs = [lambda msg: pushed.append((msg.get("event", ""), msg))]  # type: ignore[arg-type]
    rt.panel_push = lambda ev, payload: pushed.append((ev, payload))  # type: ignore[method-assign]

    assert not hasattr(rt, "ecosystems_payload")

    class _FakeAreaReg:
        def async_get_or_create(self, name: str) -> Any:
            return SimpleNamespace(id=f"area_{name}", name=name)

    class _FakeDevReg:
        def __init__(self) -> None:
            self.devices = {
                "d_esp": SimpleNamespace(id="d_esp", identifiers={(DOMAIN, "esphome:node1")}, area_id=None)
            }
            self.updated: list[tuple[str, str]] = []

        def async_update_device(self, dev_id: str, *, area_id: str | None = None, **_kw: Any) -> None:
            self.updated.append((dev_id, str(area_id)))
            self.devices[dev_id].area_id = area_id

    dev_reg = _FakeDevReg()
    area_reg = _FakeAreaReg()
    monkeypatch.setattr("homeassistant.helpers.device_registry.async_get", lambda _h: dev_reg)
    monkeypatch.setattr("homeassistant.helpers.area_registry.async_get", lambda _h: area_reg)
    monkeypatch.setattr(
        rt,
        "devices_payload",
        lambda: [{"did": "esphome:node1", "room": "Living Room"}],
    )
    monkeypatch.setattr(
        "custom_components.unihome.bridges.esphome.EspHomeHaBridge.adopt_official_esphome_area",
        lambda *_a, **_kw: False,
    )
    monkeypatch.setattr(
        "custom_components.unihome.core.proximity_room.resolve_esphome_proxy_room",
        lambda *_a, **_kw: ("Living Room", "Home", "proxy_hint"),
    )

    class _FakeEspHome:
        def node_ids(self) -> list[str]:
            return ["node1"]

        def get_spec(self, _nid: str) -> Any:
            return None

        def device_info(self, _nid: str) -> dict[str, Any]:
            return {}

        async def async_close(self) -> None:
            return None

    rt._esphome = _FakeEspHome()
    assigned = await rt.async_assign_esphome_rooms()
    assert assigned == 1
    assert dev_reg.updated == [("d_esp", "area_Living Room")]
    assert [ev for ev, _ in pushed] == ["devices"]
# ------------------------------------------------------------------ R2[37]: partial setup failure/cancellation rollback


@pytest.mark.parametrize("exc_cls", [RuntimeError, asyncio.CancelledError])
async def test_r2_37_partial_platform_setup_failure_and_cancel_unloads_attempted_platforms(
    hass, harness, monkeypatch: pytest.MonkeyPatch, exc_cls: type[BaseException]
) -> None:
    import custom_components.unihome as integ

    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))

    added_platforms: list[str] = []
    unloaded_batches: list[tuple[str, ...]] = []
    orig_forward = hass.config_entries.async_forward_entry_setups
    orig_unload = hass.config_entries.async_unload_platforms

    async def _partial_fail_forward(entry_obj: Any, platforms: Any) -> None:
        plat_list = list(platforms)
        added_platforms.extend(plat_list[:2])
        await orig_forward(entry_obj, plat_list[:2])
        raise exc_cls("boom mid-forward")

    async def _spy_unload(entry_obj: Any, platforms: Any) -> bool:
        unloaded_batches.append(tuple(platforms))
        return await orig_unload(entry_obj, platforms)

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", _partial_fail_forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", _spy_unload)

    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    hass.config_entries.entries[entry.entry_id] = entry
    await integ.async_setup(hass, {})

    with pytest.raises(exc_cls):
        await integ.async_setup_entry(hass, entry)

    assert len(added_platforms) == 2
    assert len(unloaded_batches) == 1
    assert set(added_platforms) <= set(unloaded_batches[0])
    assert hass.config_entries.entities.get(entry.entry_id, []) == []
    assert entry.runtime_data is None
async def test_r2_37_ai_platform_partial_forward_failure_unloads_attempted_ai_platform(
    hass, harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import custom_components.unihome as integ

    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))

    orig_forward = hass.config_entries.async_forward_entry_setups
    orig_unload = hass.config_entries.async_unload_platforms
    unloaded_batches: list[tuple[str, ...]] = []

    async def _fail_on_ai_forward(entry_obj: Any, platforms: Any) -> None:
        plat_list = list(platforms)
        if "conversation" in plat_list:
            raise RuntimeError("ai conversation forward boom")
        await orig_forward(entry_obj, plat_list)

    async def _spy_unload(entry_obj: Any, platforms: Any) -> bool:
        unloaded_batches.append(tuple(platforms))
        return await orig_unload(entry_obj, platforms)

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", _fail_on_ai_forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", _spy_unload)

    entry = ConfigEntry(
        DOMAIN,
        data={"mode": "local"},
        options={"ai": {"enabled": True}},
    )
    hass.config_entries.entries[entry.entry_id] = entry
    await integ.async_setup(hass, {})

    with pytest.raises(RuntimeError, match="ai conversation forward boom"):
        await integ.async_setup_entry(hass, entry)

    assert len(unloaded_batches) == 1
    assert "conversation" in unloaded_batches[0]
    assert hass.config_entries.entities.get(entry.entry_id, []) == []
    assert entry.runtime_data is None
# ------------------------------------------------------------------ R2[32]: camera.py async_create_stream


async def test_r2_32_camera_async_create_stream_skips_virtual_uris_and_resolves_direct_rtsp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.components.camera import Camera

    created_sources: list[str | None] = []

    async def _fake_base_create_stream(self: Any) -> Any:
        src = await self.stream_source()
        created_sources.append(src)
        return {"stream_source": src}

    monkeypatch.setattr(Camera, "async_create_stream", _fake_base_create_stream, raising=False)

    class _FakeHub:
        def __init__(self, dev: DeviceInfo) -> None:
            self._dev = dev

        def device(self, did: str) -> DeviceInfo | None:
            return self._dev if did == self._dev.did else None

        def cached(self, _ref: Any) -> Any:
            return None

    # 1. UniHomeCamera with P2P virtual URI -> returns None, never calls base async_create_stream
    p2p_dev = DeviceInfo(
        did="cam_p2p",
        name="Xiaomi Cam",
        model="isa.camera.hlc7",
        urn="urn:miot-spec-v2:device:camera:0000A01C:isa-hlc7:1",
    )
    rt_p2p = SimpleNamespace(
        hub=_FakeHub(p2p_dev),
        subscribe=lambda *_a: (lambda: None),
        device_info=lambda info: {"identifiers": {(DOMAIN, info.did)}},
        language="en",
    )
    desc_p2p = EntityDesc(
        platform=Platform.CAMERA,
        key="camera_2",
        siid=2,
        name="Camera",
        props={"on": PropRef(2, 1)},
    )
    cam_p2p = UniHomeCamera(rt_p2p, p2p_dev, desc_p2p)
    assert await cam_p2p.stream_source() == "unihome-xiaomi://cam_p2p"
    assert await cam_p2p.async_create_stream() is None
    assert created_sources == []

    # 2. UniHomeCamera with real RTSP stream_url -> creates stream
    rtsp_dev = DeviceInfo(
        did="cam_rtsp",
        name="RTSP Cam",
        model="isa.camera.rtsp1",
        urn="urn:miot-spec-v2:device:camera:0000A01C:isa-rtsp1:1",
    )
    rt_rtsp = SimpleNamespace(
        hub=_FakeHub(rtsp_dev),
        subscribe=lambda *_a: (lambda: None),
        device_info=lambda info: {"identifiers": {(DOMAIN, info.did)}},
        language="en",
    )
    desc_rtsp = EntityDesc(
        platform=Platform.CAMERA,
        key="camera_2",
        siid=2,
        name="Camera",
        options={"stream_url": "rtsp://192.168.1.50:554/live"},
    )
    cam_rtsp = UniHomeCamera(rt_rtsp, rtsp_dev, desc_rtsp)
    res_rtsp = await cam_rtsp.async_create_stream()
    assert res_rtsp == {"stream_source": "rtsp://192.168.1.50:554/live"}

    # 3. UniHomeDirectCamera g2h_ram resolves virtual URI -> real RTSP URL for stream, keeps virtual stream_source()
    created_sources.clear()
    rt_direct = SimpleNamespace(
        video=SimpleNamespace(
            async_resolve_live_stream=AsyncMock(return_value=["rtsp://192.168.1.76:554/14"]),
            build_source_stream_urls=lambda _cfg: [],
        )
    )
    cam_g2h = UniHomeDirectCamera(rt_direct, "g2h_1", {"kind": "g2h_ram", "host": "192.168.1.76", "path": "/14"})
    assert await cam_g2h.stream_source() == "unihome-g2h://192.168.1.76:554/14"
    res_g2h = await cam_g2h.async_create_stream()
    assert res_g2h == {"stream_source": "rtsp://192.168.1.76:554/14"}
    assert created_sources == ["rtsp://192.168.1.76:554/14"]
    assert await cam_g2h.stream_source() == "unihome-g2h://192.168.1.76:554/14"

    # 4. UniHomeDirectCamera resolution error or non-RTSP URL returns None cleanly
    created_sources.clear()
    rt_fail = SimpleNamespace(
        video=SimpleNamespace(
            async_resolve_live_stream=AsyncMock(side_effect=HomeAssistantError("not activated")),
        )
    )
    cam_fail = UniHomeDirectCamera(rt_fail, "g2h_2", {"kind": "g2h_ram", "host": "192.168.1.76", "path": "/14"})
    assert await cam_fail.async_create_stream() is None
    assert created_sources == []

    rt_non_rtsp = SimpleNamespace(
        video=SimpleNamespace(
            async_resolve_live_stream=AsyncMock(return_value=["unihome-g2h://192.168.1.76:554/14"]),
        )
    )
    cam_non_rtsp = UniHomeDirectCamera(rt_non_rtsp, "g2h_3", {"kind": "g2h_ram", "host": "192.168.1.76", "path": "/14"})
    assert await cam_non_rtsp.async_create_stream() is None
    assert created_sources == []
# ------------------------------------------------------------------ R2[53]: services.py & const.py optimize_memory dedup


def test_r2_53_services_no_duplicate_optimize_memory(hass) -> None:
    assert len(SERVICES) == len(set(SERVICES))
    assert SERVICES.count(unihome_const.SERVICE_OPTIMIZE_MEMORY) == 1
    assert set(SERVICES) == set(unihome_services.HANDLERS) == set(unihome_services.SCHEMAS)

    reg_calls: list[str] = []
    rem_calls: list[str] = []
    orig_reg = hass.services.async_register
    orig_rem = hass.services.async_remove

    def _spy_reg(dom: str, name: str, handler: Any, **kw: Any) -> None:
        reg_calls.append(name)
        orig_reg(dom, name, handler, **kw)

    def _spy_rem(dom: str, name: str) -> None:
        rem_calls.append(name)
        orig_rem(dom, name)

    hass.services.async_register = _spy_reg
    hass.services.async_remove = _spy_rem

    unihome_services.async_register_services(hass)
    assert reg_calls.count(unihome_const.SERVICE_OPTIMIZE_MEMORY) == 1
    unihome_services.async_unregister_services(hass)
    assert rem_calls.count(unihome_const.SERVICE_OPTIMIZE_MEMORY) == 1
# ------------------------------------------------------------------ R2[59]: private=True on known_devices & mesh_self_heal Stores


def test_r2_59_stores_use_private_true(hass, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bool]] = []

    class _SpyStore:
        def __init__(self, _hass: Any, _ver: int, key: str, private: bool = False) -> None:
            calls.append((key, private))

    monkeypatch.setattr("homeassistant.helpers.storage.Store", _SpyStore)

    notices = DeviceNotices(SimpleNamespace(hass=hass, entry=SimpleNamespace(entry_id="e_sec")))
    notices._get_store()

    healer = MeshResetSelfHealer(SimpleNamespace(hass=hass, entry=SimpleNamespace(entry_id="e_sec")))
    healer._get_store()

    assert calls == [
        ("unihome.e_sec.known_devices", True),
        ("unihome.e_sec.mesh_self_heal", True),
    ]
# ------------------------------------------------------------------ DUP[8]: light_groups.py @final async_write_ha_state removal


def test_dup8_light_group_entity_uses_async_write_ha_state_hook(hass, monkeypatch: pytest.MonkeyPatch) -> None:
    from homeassistant.components.light import LightEntity

    assert "async_write_ha_state" not in UniHomeLightGroupEntity.__dict__
    assert "_async_write_ha_state" in UniHomeLightGroupEntity.__dict__

    observed_during_super: list[Any] = []

    def _fake_super_write(self: Any) -> None:
        observed_during_super.append((self._cached_raw_states, self._cached_mstates))

    monkeypatch.setattr(LightEntity, "_async_write_ha_state", _fake_super_write, raising=False)

    hass.states = SimpleNamespace(
        get=lambda eid: SimpleNamespace(state="on", attributes={"brightness": 200}) if eid == "light.m1" else None
    )
    rt = SimpleNamespace(hass=hass, manager=None)
    ent = UniHomeLightGroupEntity(rt, "lg1", {"name": "Living", "entities": ["light.m1"]})
    ent.hass = hass
    ent._async_write_ha_state()

    assert len(observed_during_super) == 1
    assert len(observed_during_super[0][1]) == 1
    assert ent._cached_raw_states is None
    assert ent._cached_mstates is None
    assert ent._last_written_edge == (True, True)
# ------------------------------------------------------------------ DUP[7]: _trigger_dids bucket cleaned on unload


async def test_dup7_trigger_dids_cleaned_on_unload(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    unreg = rt.register_trigger_did("1001")
    assert callable(unreg)
    assert hass.data[DOMAIN]["_trigger_dids"][entry.entry_id] == {"1001": 1}

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.entry_id not in hass.data[DOMAIN].get("_trigger_dids", {})
# ------------------------------------------------------------------ R1[50] part 5: router_wan first-enable mounts entities


async def test_r1_50_router_wan_first_enable_reloads_and_mounts_entities(
    hass, harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeCore:
        @staticmethod
        def upnp_igd_discover(*_a: Any, **_kw: Any) -> list[str]:
            return []

        @staticmethod
        def upnp_igd_fetch_description(*_a: Any, **_kw: Any) -> dict[str, Any]:
            return {
                "friendly_name": "Xiaomi Router",
                "manufacturer": "Xiaomi",
                "model_name": "BE6500",
                "udn": "uuid:rw-1",
                "wan_conn_service_type": "urn:schemas-upnp-org:service:WANIPConnection:1",
                "wan_conn_control_url": "http://192.168.31.1:5351/ctl/IPConn",
            }

        @staticmethod
        def upnp_igd_poll_status(*_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"connected": True, "external_ip": "198.51.100.2"}

        @staticmethod
        def miwifi_fetch_init_info(*_a: Any, **_kw: Any) -> str:
            return "{}"

    monkeypatch.setattr("custom_components.unihome.ecosystems.router_wan.get_native_core", lambda: _FakeCore)
    assert "router_wan" in LIVE_KEYS

    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options={"router_wan": {"enabled": False, "host": "192.168.31.1"}})
    assert entry.runtime_data.attached_router_wan is None
    assert not any("router_wan_" in str(getattr(e, "unique_id", "")) for e in harness.entities(entry).values())

    # Enabling router_wan for the first time requires reload so sensor/binary_sensor platforms mount entities.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, "router_wan": {"enabled": True, "host": "192.168.31.1"}},
    )
    assert _can_apply_options_live(entry) is False
    await hass.async_block_till_done()

    assert hass.config_entries.reloads == 1
    assert entry.runtime_data.attached_router_wan is not None
    uids = {getattr(e, "unique_id", "") for e in harness.entities(entry).values()}
    assert "router_wan_192.168.31.1_wan_status" in uids
    assert "router_wan_192.168.31.1_external_ip" in uids

    # Subsequent router_wan option updates apply live without another reload.
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, "router_wan": {"enabled": True, "host": "192.168.31.1", "scan_interval_s": 30}},
    )
    assert _can_apply_options_live(entry) is True
    await hass.async_block_till_done()
    assert hass.config_entries.reloads == 1
    await _apply_live_options(hass, entry)
    assert entry.runtime_data.attached_router_wan.update_interval.total_seconds() == 30
# ------------------------------------------------------------------ R2[4]: ws/migration.py coverage


async def test_r2_4_ws_migration_backup_import_switch_as_x_and_cache(
    hass, monkeypatch: pytest.MonkeyPatch
) -> None:
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    dev_reg.devices = {"d1": SimpleNamespace(id="d1")}
    ent_reg.entities["light.a"] = SimpleNamespace(entity_id="light.a")
    assert ws_mig._registry_counts(hass) == (1, 1)

    snap_payload = {"sources": ["xiaomi_miot"], "files": {}}
    ws_mig._store_scan_snapshot(hass, ["xiaomi_miot"], snap_payload)
    assert ws_mig._take_cached_scan_snapshot(hass, ["xiaomi_miot"]) == snap_payload
    assert ws_mig._take_cached_scan_snapshot(hass, ["xiaomi_home"]) is None

    # Registry count drift invalidates cached snapshot.
    ent_reg.entities["light.b"] = SimpleNamespace(entity_id="light.b")
    assert ws_mig._take_cached_scan_snapshot(hass, ["xiaomi_miot"]) is None

    # TTL (> 15s) invalidates cached snapshot.
    ws_mig._store_scan_snapshot(hass, ["xiaomi_miot"], snap_payload)
    ts, src_key, counts, snap = hass.data[DOMAIN]["_mig_scan_snap"]
    hass.data[DOMAIN]["_mig_scan_snap"] = (ts - 20.0, src_key, counts, snap)
    assert ws_mig._take_cached_scan_snapshot(hass, ["xiaomi_miot"]) is None

    # ws_migration_backup: both scan-on-demand and cached-plan path.
    scan_mock = AsyncMock(return_value=({"sources": ["xiaomi_miot"], "devices": []}, snap_payload))
    create_mock = AsyncMock(return_value={"backup_id": "bk_1"})
    monkeypatch.setattr("custom_components.unihome.migration._async_scan_migration_with_snapshot", scan_mock)
    monkeypatch.setattr("custom_components.unihome.migration.async_create_backup", create_mock)

    conn = FakeConnection()
    rt = SimpleNamespace(entry=SimpleNamespace(entry_id="e1", options={}))
    hass.config_entries.entries["e1"] = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    hass.config_entries.entries["e1"].runtime_data = rt

    async def _call_ws(fn: Any, msg: dict[str, Any]) -> None:
        fn(hass, conn, msg)
        await asyncio.gather(*list(conn.tasks))
        conn.tasks.clear()
        await hass.async_block_till_done()

    await _call_ws(ws_mig.ws_migration_backup, {"id": 1, "type": "unihome/migration_backup"})
    assert conn.results[1] == {"backup_id": "bk_1"}
    assert scan_mock.await_count == 1
    assert create_mock.await_args.kwargs["snapshot"] == snap_payload

    await _call_ws(
        ws_mig.ws_migration_backup,
        {"id": 2, "type": "unihome/migration_backup", "plan": {"sources": ["xiaomi_miot"], "devices": [1]}},
    )
    assert conn.results[2] == {"backup_id": "bk_1"}
    assert scan_mock.await_count == 1
    assert create_mock.await_args.kwargs["snapshot"] == snap_payload

    # ws_migration_import: rejects non-JSON string, accepts valid backup JSON.
    await _call_ws(
        ws_mig.ws_migration_import,
        {"id": 3, "type": "unihome/migration_import", "data": "not-json"},
    )
    assert conn.errors[3][0] == "invalid_backup"

    monkeypatch.setattr(
        "custom_components.unihome.migration.import_backup",
        lambda _h, raw: {"backup_id": "bk_imp", "raw_type": type(raw).__name__},
    )
    await _call_ws(
        ws_mig.ws_migration_import,
        {"id": 4, "type": "unihome/migration_import", "data": '{"version": 1}'},
    )
    assert conn.results[4] == {"backup_id": "bk_imp", "raw_type": "str"}

    # ws_migrate_switch_as_x: dry_run=True, dry_run=False, and error mapping.
    sax_mock = AsyncMock(return_value={"candidates": 2, "migrated": 0})
    monkeypatch.setattr("custom_components.unihome.migration.switch_as_x.async_migrate_switch_as_x", sax_mock)
    await _call_ws(
        ws_mig.ws_migrate_switch_as_x,
        {"id": 5, "type": "unihome/migrate_switch_as_x", "dry_run": False, "entry_ids": ["sax_1"]},
    )
    assert conn.results[5] == {"candidates": 2, "migrated": 0}
    assert sax_mock.await_args.kwargs["apply_changes"] is True

    monkeypatch.setattr(
        "custom_components.unihome.migration.switch_as_x.async_migrate_switch_as_x",
        AsyncMock(side_effect=ValueError("bad entry_id")),
    )
    await _call_ws(
        ws_mig.ws_migrate_switch_as_x,
        {"id": 6, "type": "unihome/migrate_switch_as_x"},
    )
    assert conn.errors[6][0] == "invalid_args"
# ------------------------------------------------------------------ R2[5]: ws/smartcore.py coverage


def test_r2_5_int_in_range() -> None:
    assert ws_sc._int_in_range(0, "port", 0, 65535) == 0
    assert ws_sc._int_in_range(65535, "port", 0, 65535) == 65535
    for bad in (True, "80", -1, 65536):
        with pytest.raises(ValueError):
            ws_sc._int_in_range(bad, "port", 0, 65535)
async def test_r2_5_ws_smartcore_hap_matter_gemini_actions(hass) -> None:
    conn = FakeConnection()
    hap = SimpleNamespace(
        async_scan_legacy=AsyncMock(return_value={"total": 1}),
        async_takeover=AsyncMock(return_value={"ok": True, "port": 21064}),
        async_rollback=AsyncMock(return_value={"ok": True}),
        async_create_bridge=AsyncMock(return_value={"ok": True, "port": 21065}),
        async_ensure_started=AsyncMock(return_value={"ok": True}),
        async_user_stop=AsyncMock(),
        _async_load_store=AsyncMock(),
        status=lambda: {"running": False, "setup_uri": "X-HM://1", "setup_qr_svg": "<svg/>"},
    )
    matter = SimpleNamespace(
        async_scan_hamh=AsyncMock(return_value=[{"bridge_id": "b1"}]),
        async_import_hamh=AsyncMock(return_value={"ok": True, "bridge_id": "b1"}),
        async_check_port=AsyncMock(return_value={"ok": True, "port": 5540}),
        async_start=AsyncMock(return_value={"ok": True}),
        async_user_stop=AsyncMock(),
        async_open_commissioning_window=AsyncMock(return_value={"ok": True}),
        async_revoke_commissioning_window=AsyncMock(return_value={"ok": True}),
        async_remove_fabric=AsyncMock(return_value={"ok": True}),
        async_update_filter=AsyncMock(return_value={"ok": True}),
        _async_load_store=AsyncMock(),
        status=lambda: {"running": False, "pairing": {"manual_code": "123"}},
    )
    gemini = SimpleNamespace(
        _async_load_store=AsyncMock(),
        status=lambda: {"enabled": True},
        async_save_config=AsyncMock(return_value={"saved": True}),
        async_sync_graph=AsyncMock(return_value={"nodes": 3}),
        async_process_command=AsyncMock(return_value={"reply": "done"}),
    )
    rt = SimpleNamespace(smartcore=SimpleNamespace(hap=hap, matter=matter, gemini=gemini))
    ce = ConfigEntry(DOMAIN, data={"mode": "local"}, options={})
    ce.runtime_data = rt
    hass.config_entries.entries[ce.entry_id] = ce

    async def _call_sc(fn: Any, msg: dict[str, Any]) -> None:
        fn(hass, conn, msg)
        await asyncio.gather(*list(conn.tasks))
        conn.tasks.clear()
        await hass.async_block_till_done()

    # HAP actions + range error
    for mid, payload in enumerate(
        [
            {"action": "scan"},
            {"action": "takeover", "entry_id": "hk1", "port": 21064},
            {"action": "rollback", "entry_id": "hk1"},
            {"action": "create_bridge", "bridge_name": "B1", "port": 21065, "pincode": "111-22-333"},
            {"action": "start"},
            {"action": "stop"},
            {"action": "qr"},
        ],
        start=1,
    ):
        await _call_sc(ws_sc.ws_smartcore_hap_action, {"id": mid, "type": "unihome/smartcore_hap_action", **payload})
        assert mid in conn.results

    await _call_sc(
        ws_sc.ws_smartcore_hap_action,
        {"id": 99, "type": "unihome/smartcore_hap_action", "action": "create_bridge", "port": 70000},
    )
    assert conn.errors[99][0] == "invalid_args"

    # Matter actions + validation errors
    for mid, payload in enumerate(
        [
            {"action": "scan_hamh", "storage_path": "/tmp/hamh"},
            {"action": "import_hamh", "bridge_id": "b1", "storage_path": "/tmp/hamh"},
            {"action": "check_port", "port": 5540, "http_port": 8482},
            {"action": "start", "port": 5540, "passcode": 20202021, "discriminator": 3840, "strip_global_ipv6": True, "node_label": "UH"},
            {"action": "stop"},
            {"action": "open_commissioning", "timeout_secs": 300, "passcode": 20202021, "discriminator": 100},
            {"action": "revoke_commissioning"},
            {"action": "remove_fabric", "fabric_index": 1},
            {"action": "update_filter", "filter": {"include_domains": ["light"]}},
            {"action": "qr"},
        ],
        start=101,
    ):
        await _call_sc(ws_sc.ws_smartcore_matter_action, {"id": mid, "type": "unihome/smartcore_matter_action", **payload})
        assert mid in conn.results

    for mid, bad_payload in (
        (190, {"action": "remove_fabric"}),
        (191, {"action": "remove_fabric", "fabric_index": 255}),
        (192, {"action": "start", "passcode": 0}),
        (193, {"action": "start", "discriminator": 5000}),
    ):
        await _call_sc(
            ws_sc.ws_smartcore_matter_action,
            {"id": mid, "type": "unihome/smartcore_matter_action", **bad_payload},
        )
        assert conn.errors[mid][0] == "invalid_args"

    # Gemini actions + text validation
    for mid, payload in enumerate(
        [
            {"action": "status"},
            {"action": "save", "config": {"enabled": True}},
            {"action": "sync_graph"},
            {"action": "test_fast_intent", "text": "开灯", "lang": "zh"},
            {"action": "command", "text": "关灯", "lang": "zh"},
        ],
        start=201,
    ):
        await _call_sc(ws_sc.ws_smartcore_gemini_action, {"id": mid, "type": "unihome/smartcore_gemini_action", **payload})
        assert mid in conn.results

    await _call_sc(
        ws_sc.ws_smartcore_gemini_action,
        {"id": 290, "type": "unihome/smartcore_gemini_action", "action": "test_fast_intent", "text": "   "},
    )
    assert conn.errors[290][0] == "invalid_args"
    await _call_sc(
        ws_sc.ws_smartcore_gemini_action,
        {"id": 291, "type": "unihome/smartcore_gemini_action", "action": "command", "text": "x" * 2001},
    )
    assert conn.errors[291][0] == "invalid_args"


# ------------------------------------------------------------------ R2[38]: omni_bridge.py _resolve_eids_for_did & _drain_loop


async def test_r2_38_omni_resolve_eids_for_did_and_drain_loop(hass, monkeypatch: pytest.MonkeyPatch) -> None:
    mgr_objs = {
        "k1": SimpleNamespace(did="d_obj", entity_id="light.from_obj"),
        "k2": SimpleNamespace(did="d_other", entity_id="light.other"),
    }
    bo_desc = EntityDesc(platform=Platform.SWITCH, key="switch_2", siid=2, name="Switch", disabled=False)
    bo_desc_dis = EntityDesc(platform=Platform.SWITCH, key="switch_3", siid=3, name="Disabled", disabled=True)

    class _Mgr:
        objects = mgr_objs
        descs = {"d_bo": [bo_desc, bo_desc_dis]}

        @staticmethod
        def entity_rows(did: str) -> list[dict[str, str]]:
            return [{"entity_id": "sensor.from_row"}] if did == "d_row" else []

    rt = SimpleNamespace(hass=hass, manager=_Mgr(), bridge_only={"d_bo"})
    omni = SmartCoreOmniManager(hass, rt)

    # 1. mgr.objects lookup + cache hit
    assert omni._resolve_eids_for_did("d_obj") == ("light.from_obj",)
    mgr_objs.clear()
    assert omni._resolve_eids_for_did("d_obj") == ("light.from_obj",)

    # 2. mgr.entity_rows fallback
    assert omni._resolve_eids_for_did("d_row") == ("sensor.from_row",)

    # 3. bridge_only fallback (skips disabled descs and populates _bridge_only_desc_map)
    bo_eids = omni._resolve_eids_for_did("d_bo")
    assert len(bo_eids) == 1
    assert omni._bridge_only_desc_map[bo_eids[0]] == ("d_bo", bo_desc)

    # 4. _drain_loop handles active batch, idle backoff, and stop
    seq = iter([True, False, False])
    sleep_calls: list[float] = []

    async def _fake_drain_once(_self: Any) -> bool:
        try:
            return next(seq)
        except StopIteration:
            omni._stopped = True
            return False

    async def _fake_sleep(sec: float) -> None:
        sleep_calls.append(sec)

    monkeypatch.setattr(SmartCoreOmniManager, "_drain_once", _fake_drain_once)
    monkeypatch.setattr("custom_components.unihome.bridges.omni_bridge.asyncio.sleep", _fake_sleep)
    await omni._drain_loop()
    assert len(sleep_calls) >= 2
    assert sleep_calls[1] > sleep_calls[0]


# ------------------------------------------------------------------ DUP[11]: smartcore_hap.py lifecycle


async def test_dup11_smartcore_hap_create_wait_refresh_and_ensure_started(
    hass, harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.hass.config.config_dir = str(tmp_path)
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    hap = entry.runtime_data.smartcore.hap

    # 1. async_create_bridge isolates import_state and resets _trimmed_import_state
    hap._trimmed_import_state = True
    res = await hap.async_create_bridge(bridge_name="Fresh Bridge", port=0, pincode="123-45-678")
    assert res["ok"] is True
    assert hap._trimmed_import_state is False
    assert hap._config["active"]["import_state"] is None

    # 2. async_refresh_devices advertises mDNS when config_version changes
    adv_calls: list[int] = []

    async def _spy_adv(self: Any, _srv: Any, port: int) -> None:
        adv_calls.append(port)

    monkeypatch.setattr(type(hap), "_async_advertise_mdns", _spy_adv)
    snap = {"entity_id": "light.test_new", "domain": "light", "name": "Test New", "state": "on", "attributes": {}}
    hap.omni._push_snapshots_to_switchboard(hap.omni.switchboard, [snap], "ha")
    await hap.async_refresh_devices(snapshots=[snap])
    assert len(adv_calls) == 1

    # 3. async_ensure_started returns already_running when active, and recovers after stop
    st_running = await hap.async_ensure_started()
    assert st_running["already_running"] is True
    await hap.async_stop()
    assert hap._running is False
    st_restarted = await hap.async_ensure_started()
    assert st_restarted["ok"] is True and hap._running is True
    await hap.async_stop()

    # 4. _wait_port_free: succeeds on ephemeral free port, returns False when bound
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    busy_port = sock.getsockname()[1]
    sock.close()
    assert await hap._wait_port_free(busy_port, timeout_s=0.3) is True

    bound_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    bound_sock.bind(("0.0.0.0", 0))
    held_port = bound_sock.getsockname()[1]
    try:
        assert await hap._wait_port_free(held_port, timeout_s=0.2) is False
    finally:
        bound_sock.close()


# ------------------------------------------------------------------ R2[60] part 2: stack_adapter.py


async def test_r2_60_stack_adapter_scan_yaml_bt_proxies_and_zeroconf_standby_filter(
    hass, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _scan_yaml_bt_proxies("") == []

    y_ok = tmp_path / "proxy1.yaml"
    y_ok.write_text("esphome:\n  name: proxy1\nbluetooth_proxy:\n  active: true\n", encoding="utf-8")
    y_no_bt = tmp_path / "sensor1.yaml"
    y_no_bt.write_text("esphome:\n  name: sensor1\n", encoding="utf-8")

    fake_specs = [
        SimpleNamespace(official_active=True, host="192.168.1.10", yaml_path=str(y_ok), node_id="off1", port=6053),
        SimpleNamespace(official_active=False, host="192.168.1.11", yaml_path=str(y_no_bt), node_id="s1", port=6053),
        SimpleNamespace(
            official_active=False,
            host="192.168.1.12",
            yaml_path=str(y_ok),
            node_id="proxy1",
            port=6053,
            noise_psk="abc123==",
        ),
    ]
    monkeypatch.setattr("unihome.platforms.esphome.scan_yaml_dir", lambda _d: fake_specs)
    proxies = _scan_yaml_bt_proxies(str(tmp_path))
    assert proxies == [
        {
            "host": "192.168.1.12",
            "port": 6053,
            "proxy_id": "proxy1",
            "name": "proxy1",
            "noise_psk": "abc123==",
        }
    ]

    # DiscoveredCentralHubs._from_ha_zeroconf filters standby (usable=False) hubs
    class _FakeDNSPointer:
        def __init__(self, alias: str) -> None:
            self.alias = alias

    class _FakeAsyncServiceInfo:
        def __init__(self, _stype: str, name: str) -> None:
            self.name = name
            self.port = 18883
            if "standby" in name:
                self.properties = {b"profile": b"standby"}
                self.addresses = [socket.inet_aton("192.168.1.99")]
            else:
                self.properties = {b"profile": b"primary"}
                self.addresses = [socket.inet_aton("192.168.1.88")]

        def load_from_cache(self, _zc: Any) -> bool:
            return True

        async def async_request(self, _zc: Any, _timeout_ms: int) -> bool:
            return True

    class _FakeBrowser:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        async def async_cancel(self) -> None:
            return None

    fake_zc_pkg = SimpleNamespace(
        DNSPointer=_FakeDNSPointer,
        ServiceStateChange=SimpleNamespace(Added="added", Updated="updated"),
    )
    fake_zc_aio = SimpleNamespace(
        AsyncServiceBrowser=_FakeBrowser,
        AsyncServiceInfo=_FakeAsyncServiceInfo,
    )
    fake_zc_inst = SimpleNamespace(
        zeroconf=SimpleNamespace(
            cache=SimpleNamespace(
                async_entries_with_name=lambda _st: [
                    _FakeDNSPointer("hub-standby._miio._tcp.local."),
                    _FakeDNSPointer("hub-primary._miio._tcp.local."),
                ]
            )
        )
    )
    fake_ha_zc = SimpleNamespace(async_get_async_instance=AsyncMock(return_value=fake_zc_inst))
    monkeypatch.setitem(sys.modules, "zeroconf", fake_zc_pkg)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", fake_zc_aio)
    monkeypatch.setitem(sys.modules, "homeassistant.components.zeroconf", fake_ha_zc)
    monkeypatch.setattr(
        "unihome.transports.central_mips.mdns.decode_profile",
        lambda p: SimpleNamespace(usable=(p == "primary")),
    )

    hubs = DiscoveredCentralHubs([], hass=hass)
    recs = await hubs._from_ha_zeroconf("_miio._tcp.local.", 0.3)
    assert len(recs) == 1
    assert recs[0].host == "192.168.1.88"
    assert recs[0].port == 18883
    assert hubs._standby_hosts == {"192.168.1.99"}
