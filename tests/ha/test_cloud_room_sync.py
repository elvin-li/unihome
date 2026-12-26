"""Regression tests for syncing Mi Home app room changes into Home Assistant / UniHome."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr

from custom_components.unihome.core.cloud import CloudAccountManager
from custom_components.unihome.runtime import UniHomeRuntime


class _MemStore:
    def __init__(self, _key: str) -> None:
        self.data: dict = {}

    async def async_load(self):
        return self.data or None

    async def async_save(self, data) -> None:
        self.data = dict(data)


async def test_incremental_refresh_reports_updated_rooms(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k), client_id="c1")
    mgr._allow_session = True
    mgr.api = SimpleNamespace()
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [
            {"did": "1001", "model": "lemesh.light.wy0c15", "name": "Lamp 1", "room": "客厅", "home": "家"},
            {"did": "1002", "model": "lemesh.light.wy0c15", "name": "Lamp 2", "room": "书房", "home": "家"},
            {"did": "1003", "model": "lemesh.light.wy0c15", "name": "Lamp 3", "room": "", "home": "家"},
        ],
        "ble_mesh_keys": {"1001": {"dev_key": "aa" * 16}},
        "bindkeys": {},
    }

    async def _fake_run_sync(_api, _region, *, want_central_cert: bool = False):
        _ = want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[
                SimpleNamespace(did="1001", model="lemesh.light.wy0c15", name="Lamp 1"),
                SimpleNamespace(did="1002", model="lemesh.light.wy0c15", name="Lamp 2"),
                SimpleNamespace(did="1003", model="lemesh.light.wy0c15", name="Lamp 3"),
            ],
            homes=[
                SimpleNamespace(
                    id="h1",
                    name="家",
                    dids=[],
                    rooms=[
                        SimpleNamespace(id="r1", name="主卧", dids=["1001"]),
                        SimpleNamespace(id="r2", name="书房", dids=["1002"]),
                        SimpleNamespace(id="r3", name="厨房", dids=["1003"]),
                    ],
                )
            ],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_run_sync)
    res = await mgr.async_refresh_devices_incremental()
    assert res["ok"] is True
    assert res["updated_rooms"] == {
        "1001": {"old_room": "客厅", "room": "主卧", "home": "家"},
        "1003": {"old_room": "", "room": "厨房", "home": "家"},
    }


async def test_async_sync_cloud_rooms_updates_matching_or_empty_and_preserves_manual_override(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    area_reg = ar.async_get(hass)
    dev_reg = dr.async_get(hass)

    area_living = area_reg.async_get_or_create("客厅")
    area_balcony = area_reg.async_get_or_create("阳台")

    dev1 = SimpleNamespace(id="dev_1", area_id=area_living.id)
    dev2 = SimpleNamespace(id="dev_2", area_id=None)
    dev3 = SimpleNamespace(id="dev_3", area_id=area_balcony.id)
    devs = {"1001": dev1, "1002": dev2, "1003": dev3}

    updated_calls: list[tuple[str, str]] = []

    def _upd_device(dev_id: str, **kw):
        aid = kw.get("area_id")
        updated_calls.append((dev_id, aid))
        for d in devs.values():
            if d.id == dev_id:
                d.area_id = aid
                return d
        return None

    monkeypatch.setattr(dev_reg, "async_update_device", _upd_device)

    hub_infos = {
        "1001": SimpleNamespace(did="1001", extra={"room": "客厅", "home": "家"}),
        "1002": SimpleNamespace(did="1002", extra={}),
        "1003": SimpleNamespace(did="1003", extra={"room": "客厅", "home": "家"}),
    }

    rt = object.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._stopped = False
    rt.excluded = set()
    rt._dev_reg_sig = {"1001": ("sig",), "1002": ("sig",)}
    rt._panel_subs = None
    rt.hub = SimpleNamespace(device=lambda did: hub_infos.get(did))
    rt._lookup_ha_device = lambda _reg, did: devs.get(did)
    rt.panel_push = MagicMock()

    moved = await rt.async_sync_cloud_rooms({
        "1001": {"old_room": "客厅", "room": "主卧", "home": "家"},
        "1002": {"old_room": "", "room": "厨房", "home": "家"},
        "1003": {"old_room": "客厅", "room": "书房", "home": "家"},
    })
    assert moved == 2
    assert hub_infos["1001"].extra["room"] == "主卧"
    assert hub_infos["1002"].extra["room"] == "厨房"
    assert area_reg.async_get_area(dev1.area_id).name == "主卧"
    assert area_reg.async_get_area(dev2.area_id).name == "厨房"
    # Manual HA area override ("阳台" != old_room "客厅") is preserved unless force=True.
    assert area_reg.async_get_area(dev3.area_id).name == "阳台"
    assert "1001" not in rt._dev_reg_sig
    assert "1002" not in rt._dev_reg_sig

    moved_force = await rt.async_sync_cloud_rooms(
        {"1003": {"old_room": "客厅", "room": "书房", "home": "家"}},
        force=True,
    )
    assert moved_force == 1
    assert area_reg.async_get_area(dev3.area_id).name == "书房"


async def test_incremental_refresh_reports_removed_dids_and_guards_empty_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k), client_id="c1")
    mgr._allow_session = True
    mgr.api = SimpleNamespace()
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [
            {"did": "1001", "model": "lemesh.light.wy0c15", "name": "Lamp 1", "room": "客厅", "home": "家"},
            {"did": "1002", "model": "lemesh.light.wy0c15", "name": "Lamp 2", "room": "书房", "home": "家"},
        ],
        "room_overrides": {
            "1002": {"room": "书房", "home": "家"},
        },
        "ble_mesh_keys": {"1001": {"dev_key": "aa" * 16}},
        "bindkeys": {},
    }

    async def _fake_sync_one_removed(_api, _region, *, want_central_cert: bool = False):
        _ = want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[SimpleNamespace(did="1001", model="lemesh.light.wy0c15", name="Lamp 1")],
            homes=[
                SimpleNamespace(
                    id="h1",
                    name="家",
                    dids=[],
                    rooms=[SimpleNamespace(id="r1", name="客厅", dids=["1001"])],
                )
            ],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_sync_one_removed)
    res = await mgr.async_refresh_devices_incremental()
    assert res["ok"] is True
    assert res["removed_dids"] == ["1002"]
    assert "room_overrides" not in mgr.data or "1002" not in (mgr.data.get("room_overrides") or {})

    # Empty response with >=2 existing devices must NOT wipe devices.
    mgr.data["devices"] = [
        {"did": "1001", "model": "lemesh.light.wy0c15", "name": "Lamp 1", "room": "客厅", "home": "家"},
        {"did": "1002", "model": "lemesh.light.wy0c15", "name": "Lamp 2", "room": "书房", "home": "家"},
    ]

    async def _fake_sync_empty(_api, _region, *, want_central_cert: bool = False):
        _ = want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[],
            homes=[],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_sync_empty)
    res_empty = await mgr.async_refresh_devices_incremental()
    assert res_empty["ok"] is True
    assert res_empty["removed_dids"] == []


async def test_async_renew_records_pending_removed_dids(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k), client_id="c1")
    mgr._allow_session = True
    mgr.api = SimpleNamespace()
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [
            {"did": "1001", "model": "lemesh.light.wy0c15", "name": "Lamp 1"},
            {"did": "1002", "model": "lemesh.light.wy0c15", "name": "Lamp 2"},
        ],
    }

    async def _fake_sync(_api, _region, *, want_central_cert: bool = False):
        _ = want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[SimpleNamespace(did="1001", model="lemesh.light.wy0c15", name="Lamp 1")],
            homes=[],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_sync)
    await mgr.async_renew()
    assert mgr.consume_removed_dids() == ["1002"]
    assert mgr.consume_removed_dids() == []


async def test_async_sync_cloud_removed_devices_drops_only_deleted_xiaomi_devices(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev_reg = dr.async_get(hass)
    removed_reg_ids: list[str] = []
    monkeypatch.setattr(dev_reg, "async_remove_device", lambda did: removed_reg_ids.append(did))

    hub_devs = {
        "1002": SimpleNamespace(did="1002", mac="AA:BB:CC:DD:EE:02"),
        "1003": SimpleNamespace(did="1003", mac="AA:BB:CC:DD:EE:03"),
        "aqara:999": SimpleNamespace(did="aqara:999", mac=""),
        "midea:888": SimpleNamespace(did="midea:888", mac=""),
    }
    forgotten_hub: list[tuple[str, bool]] = []
    forgotten_router: list[str] = []
    removed_ents: list[str] = []

    class _FakeEnt:
        def __init__(self, eid: str) -> None:
            self.eid = eid

        async def async_remove(self, *, force_remove: bool = False) -> None:
            assert force_remove is True
            removed_ents.append(self.eid)

    class _FakeMgr:
        def forget(self, did: str):
            return [_FakeEnt(f"ent_{did}")] if did == "1002" else []

    def _forget_hub(did: str, *, keep_device: bool = False) -> None:
        forgotten_hub.append((did, keep_device))
        if not keep_device:
            hub_devs.pop(did, None)

    rt = object.__new__(UniHomeRuntime)
    rt.hass = hass
    rt._stopped = False
    rt.excluded = set()
    rt._refreshed = {"1002"}
    rt._refreshing = set()
    rt._refresh_failed_at = {}
    rt._panel_subs = {"sub1"}
    rt._drop_vrf_device = lambda _did: None
    rt._invalidate_reg_cache = lambda: None
    rt.account = SimpleNamespace(data={"devices": [{"did": "1001"}, {"did": "1003"}]})
    rt.manager = _FakeMgr()
    rt.stack = SimpleNamespace(router=SimpleNamespace(forget_device=forgotten_router.append))
    rt.hub = SimpleNamespace(
        devices=hub_devs,
        device=lambda did: hub_devs.get(did),
        forget_device=_forget_hub,
    )
    rt._lookup_ha_device = lambda _reg, did: SimpleNamespace(id=f"ha_{did}") if did == "1002" else None
    rt.panel_push = MagicMock()
    rt.devices_payload = lambda: {"devices": []}
    rt.transport_rows = lambda: []
    rt.counts = lambda: {}
    rt.hubs_payload = lambda _rows: {}

    removed = await rt.async_sync_cloud_removed_devices(
        ["1002", "1002", "1003", "aqara:999", "midea:888"]
    )
    assert removed == 1
    assert removed_ents == ["ent_1002"]
    assert removed_reg_ids == ["ha_1002"]
    assert forgotten_router == ["1002"]
    assert forgotten_hub == [("1002", False)]
    assert "1002" not in hub_devs
    assert "1003" in hub_devs
    assert "aqara:999" in hub_devs
    assert "midea:888" in hub_devs
    pushed_topics = [call.args[0] for call in rt.panel_push.call_args_list]
    assert "devices" in pushed_topics
    assert "status" in pushed_topics


async def test_run_cloud_room_sync_and_discover_prune_removed_devices() -> None:
    calls: list[tuple[str, object]] = []

    async def _fake_refresh():
        return {
            "ok": True,
            "added_dids": [],
            "removed_dids": ["1002"],
            "updated_keys": 0,
            "updated_key_dids": [],
            "updated_rooms": {"1001": {"old_room": "客厅", "room": "主卧", "home": "家"}},
        }

    async def _fake_sync_rooms(rooms):
        calls.append(("rooms", rooms))
        return 1

    async def _fake_sync_removed(dids):
        calls.append(("removed", list(dids)))
        return 1

    async def _fake_apply(acct):
        calls.append(("apply", acct is not None))
        return True

    rt = object.__new__(UniHomeRuntime)
    rt.account = SimpleNamespace(
        api=object(),
        async_refresh_devices_incremental=_fake_refresh,
        devices=lambda: [],
    )
    rt.async_sync_cloud_rooms = _fake_sync_rooms
    rt.async_sync_cloud_removed_devices = _fake_sync_removed
    rt._async_apply_account = _fake_apply

    await rt._run_cloud_room_sync()
    assert calls == [
        ("rooms", {"1001": {"old_room": "客厅", "room": "主卧", "home": "家"}}),
        ("removed", ["1002"]),
        ("apply", True),
    ]

    # Verify async_discover_new_devices also calls async_sync_cloud_removed_devices.
    calls.clear()
    rt._stopped = False
    rt._last_auto_ble_join_ts = 0.0
    rt._panel_subs = None
    rt.excluded = set()
    rt.entry = None
    rt.hub = SimpleNamespace(devices={}, device=lambda _d: None)
    rt.apply_ble_discovery_options = lambda: None
    rt.invalidate_ble_cache = lambda: None
    rt.option = lambda _k, default=None: False if _k == "ble_mesh_reset_self_heal" else default
    rt.ble_discovered_candidates = lambda: []
    import asyncio
    rt._auto_ble_join_lock = asyncio.Lock()

    res = await rt.async_discover_and_join_ble_mesh(force=True)
    assert res["ok"] is True
    assert res["removed_devices"] == 1
    assert ("removed", ["1002"]) in calls
    assert ("rooms", {"1001": {"old_room": "客厅", "room": "主卧", "home": "家"}}) in calls


async def test_reconcile_cloud_deleted_devices_and_blocklist_reannouncement(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dev_reg = dr.async_get(hass)
    removed_reg_ids: list[str] = []
    monkeypatch.setattr(dev_reg, "async_remove_device", lambda did: removed_reg_ids.append(did))

    fake_reg_entries = [
        SimpleNamespace(id="reg_plug", identifiers={("unihome", "1089505014")}),
        SimpleNamespace(id="reg_blt", identifiers={("unihome", "blt.3.uthsb0no4800")}),
        SimpleNamespace(id="reg_alive", identifiers={("unihome", "1001")}),
        SimpleNamespace(id="reg_lg", identifiers={("unihome", "group.uh_lg_331ed477")}),
        SimpleNamespace(id="reg_rwan", identifiers={("unihome", "router_wan_192.168.1.202")}),
        SimpleNamespace(id="reg_esp", identifiers={("unihome", "esphome:DC:4F:22:27:01:3C")}),
        SimpleNamespace(id="reg_aqara", identifiers={("unihome", "aqara:999")}),
    ]
    monkeypatch.setattr(dr, "async_entries_for_config_entry", lambda _reg, _eid: list(fake_reg_entries), raising=False)
    reg_by_did = {
        next(iter(e.identifiers))[1]: e for e in fake_reg_entries
    }

    hub_devs = {
        "1089505014": SimpleNamespace(did="1089505014", mac=""),
        "1001": SimpleNamespace(did="1001", mac=""),
        "group.uh_lg_331ed477": SimpleNamespace(did="group.uh_lg_331ed477", mac=""),
        "router_wan_192.168.1.202": SimpleNamespace(did="router_wan_192.168.1.202", mac=""),
        "esphome:DC:4F:22:27:01:3C": SimpleNamespace(did="esphome:DC:4F:22:27:01:3C", mac=""),
        "aqara:999": SimpleNamespace(did="aqara:999", mac=""),
    }

    class _FakeMgr:
        def __init__(self) -> None:
            self.descs: dict = {}
            self.added: list[str] = []

        def forget(self, _did: str):
            return []

        async def async_add_device(self, did: str) -> int:
            self.added.append(did)
            return 1

    def _forget_hub(did: str, *, keep_device: bool = False) -> None:
        if not keep_device:
            hub_devs.pop(did, None)

    rt = object.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.entry = SimpleNamespace(entry_id="entry_1", options={})
    rt._stopped = False
    rt.excluded = set()
    rt._refreshed = set()
    rt._refreshing = set()
    rt._refresh_failed_at = {}
    rt._panel_subs = None
    rt._drop_vrf_device = lambda _did: None
    rt._invalidate_reg_cache = lambda: None
    rt._judge = lambda _did: False
    rt.async_register_device = lambda _info: None
    rt.account = SimpleNamespace(
        logged_in=True,
        api=None,
        data={"devices": [{"did": "1001"}]},
    )
    rt.manager = _FakeMgr()
    rt.stack = SimpleNamespace(router=SimpleNamespace(forget_device=lambda _d: None))
    rt.hub = SimpleNamespace(
        devices=hub_devs,
        device=lambda did: hub_devs.get(did),
        forget_device=_forget_hub,
        spec_for=lambda _did: None,
    )
    rt._lookup_ha_device = lambda _reg, did: reg_by_did.get(did)
    rt.panel_push = MagicMock()

    removed = await rt.async_reconcile_cloud_deleted_devices()
    assert removed == 2
    assert set(removed_reg_ids) == {"reg_plug", "reg_blt"}
    assert "1089505014" not in hub_devs
    assert "blt.3.uthsb0no4800" not in hub_devs
    # Live Xiaomi device, UniHome virtual devices, and non-Xiaomi ecosystems stay untouched.
    assert "1001" in hub_devs
    assert "group.uh_lg_331ed477" in hub_devs
    assert "router_wan_192.168.1.202" in hub_devs
    assert "esphome:DC:4F:22:27:01:3C" in hub_devs
    assert "aqara:999" in hub_devs

    # Simulate local.xiaomihub re-announcing the deleted plug -> dropped immediately.
    hub_devs["1089505014"] = SimpleNamespace(did="1089505014", mac="")
    added_deleted = await rt.async_add_device("1089505014")
    assert added_deleted == 0
    assert "1089505014" not in hub_devs
    assert "1089505014" not in rt.manager.added

    # Brand-new numeric DID not in blocklist is NOT blocked.
    hub_devs["9999999999"] = SimpleNamespace(did="9999999999", mac="")
    added_new = await rt.async_add_device("9999999999")
    assert added_new == 1
    assert "9999999999" in rt.manager.added

    # Once 1089505014 reappears in Xiaomi Cloud snapshot, it is unblocked.
    rt.account.data["devices"].append({"did": "1089505014"})
    hub_devs["1089505014"] = SimpleNamespace(did="1089505014", mac="")
    added_repaired = await rt.async_add_device("1089505014")
    assert added_repaired == 1
    assert "1089505014" in rt.manager.added


def _make_issue138_runtime(hass, *, cloud_devices: list[dict] | None = None, logged_in: bool = True):
    from unittest.mock import AsyncMock

    from unihome.core.bus import EventBus
    from unihome.core.hub import Hub

    bus = EventBus()
    router = SimpleNamespace(
        transports=[],
        forget_device=lambda _d: None,
        get_props=AsyncMock(return_value=[]),
        set_props=AsyncMock(return_value=[]),
        call_action=AsyncMock(return_value={"code": 0}),
    )
    hub = Hub(bus, router, validate=False)
    hub.start()

    rt = object.__new__(UniHomeRuntime)
    rt.hass = hass
    rt.bus = bus
    rt.entry = SimpleNamespace(entry_id="entry_138", options={})
    rt._stopped = False
    rt._started_at = 0.0
    rt.excluded = set()
    rt._refreshed = set()
    rt._refreshing = set()
    rt._refresh_failed_at = {}
    rt._panel_subs = None
    rt._drop_vrf_device = lambda _did: None
    rt._invalidate_reg_cache = lambda: None
    rt._judge = lambda _did: False
    rt.async_register_device = MagicMock()
    rt.account = (
        None
        if cloud_devices is None and not logged_in
        else SimpleNamespace(
            logged_in=logged_in,
            api=None,
            data={"devices": list(cloud_devices or [])},
        )
    )
    added_dids: list[str] = []
    rt.manager = SimpleNamespace(
        descs={},
        forget=lambda _did: [],
        async_add_device=AsyncMock(side_effect=lambda d: (added_dids.append(d) or 1)),
        added=added_dids,
    )
    rt.stack = SimpleNamespace(router=router, transports=[])
    rt.hub = hub
    rt.panel_push = MagicMock()
    return rt, hub, bus, router


async def test_issue138_1_local_only_central_mips_numeric_did_preserved(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    monkeypatch.setattr(dr, "async_entries_for_config_entry", lambda _reg, _eid: [], raising=False)
    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="100", model="yeelink.light.ceil26", name="客厅灯", online=True)],
    )
    drop_mock = AsyncMock(return_value=1)
    rt.async_drop_device = drop_mock

    removed = await rt.async_reconcile_cloud_deleted_devices()
    assert removed == 0
    drop_mock.assert_not_awaited()
    assert "100" not in (rt._cloud_deleted_dids or set())
    assert hub.device("100") is not None


async def test_issue138_2_mixed_cloud_and_local_source_leaves_cloud_scope_preserved(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    monkeypatch.setattr(dr, "async_entries_for_config_entry", lambda _reg, _eid: [], raising=False)
    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [DeviceInfo(did="100", model="dmaker.fan.p33", name="风扇", online=True)],
    )
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="100", model="dmaker.fan.p33", name="风扇", online=True)],
    )
    drop_mock = AsyncMock(return_value=1)
    rt.async_drop_device = drop_mock

    removed = await rt.async_reconcile_cloud_deleted_devices()
    assert removed == 0
    drop_mock.assert_not_awaited()
    assert "100" not in (rt._cloud_deleted_dids or set())
    assert hub.sources("100") == {TransportKind.CENTRAL_MIPS}


async def test_issue138_3_pure_cloud_only_did_missing_from_snapshot_pruned(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    monkeypatch.setattr(dr, "async_entries_for_config_entry", lambda _reg, _eid: [], raising=False)
    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="100", model="yeelink.light.ceil26", name="本地灯", online=True)],
    )
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [
            DeviceInfo(did="103", model="chuangmi.plug.212a01", name="在云插座", online=True),
            DeviceInfo(did="104", model="chuangmi.plug.212a01", name="已删纯云插座", online=True),
        ],
    )
    drop_mock = AsyncMock(side_effect=lambda did, *, keep_hub_device=True: (hub.forget_device(did, keep_device=keep_hub_device) or 1))
    rt.async_drop_device = drop_mock

    removed = await rt.async_reconcile_cloud_deleted_devices()
    assert removed == 1
    drop_mock.assert_awaited_once_with("104", keep_hub_device=False)
    assert rt._cloud_deleted_dids == {"104"}
    assert hub.device("100") is not None
    assert hub.device("103") is not None
    assert hub.device("104") is None


async def test_issue138_4_explicit_removed_dids_distinguishes_cloud_unbind_from_local_availability(
    hass,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    # "100": unbound from cloud account, but still actively online on central_mips -> preserved
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [DeviceInfo(did="100", model="yeelink.light.ceil26", name="跨范围灯", online=True)],
    )
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="100", model="yeelink.light.ceil26", name="跨范围灯", online=True)],
    )
    # "104": pure cloud device removed -> dropped
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [DeviceInfo(did="104", model="chuangmi.plug.212a01", name="纯云插座", online=True)],
    )
    # "105": local source already offline (powered off / factory reset) when unbound -> dropped
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="105", model="yeelink.light.lamp4", name="退役台灯", online=False)],
    )
    dropped_calls: list[tuple[str, bool]] = []

    async def _fake_drop(did: str, *, keep_hub_device: bool = True) -> int:
        dropped_calls.append((did, keep_hub_device))
        hub.forget_device(did, keep_device=keep_hub_device)
        return 1

    rt.async_drop_device = AsyncMock(side_effect=_fake_drop)

    removed = await rt.async_sync_cloud_removed_devices(["100", "104", "105"])
    assert removed == 2
    assert dropped_calls == [("104", False), ("105", False)]
    assert "100" not in (rt._cloud_deleted_dids or set())
    assert rt._cloud_deleted_dids == {"104", "105"}
    assert hub.device("100") is not None
    assert hub.sources("100") == {TransportKind.CENTRAL_MIPS}


async def test_issue138_5_boot_order_race_waits_for_known_local_sources_without_blocking_retirement(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from unittest.mock import AsyncMock

    from custom_components.unihome.core.device_notices import DeviceNotices
    from unihome.core.bus import DEVICES, DevicesEvent
    from unihome.core.types import DeviceInfo, TransportKind

    fake_reg_entries = [
        SimpleNamespace(id="reg_100", identifiers={("unihome", "100")}),
        SimpleNamespace(id="reg_103", identifiers={("unihome", "103")}),
    ]
    monkeypatch.setattr(
        dr,
        "async_entries_for_config_entry",
        lambda _reg, _eid: list(fake_reg_entries),
        raising=False,
    )
    rt, _hub, bus, router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    rt._started_at = time.monotonic()

    fake_central = SimpleNamespace(
        kind=TransportKind.CENTRAL_MIPS,
        _stopped=False,
        _stopping=False,
        _devlist_known=False,
        _devices={},
    )
    router.transports = [fake_central]
    rt.stack.transports = [fake_central]

    store = _MemStore("known_devices")
    store.data = {
        "devices": {
            "100": {"name": "中枢灯", "model": "yeelink.light.ceil26", "sources": ["central_mips"]},
        }
    }
    rt.notices = DeviceNotices(rt, store=store)
    bus.subscribe(DEVICES, rt.notices.on_devices)
    # Deliberately do NOT await rt.notices.async_start() beforehand: reconcile must await loading!
    drop_mock = AsyncMock(return_value=1)
    rt.async_drop_device = drop_mock

    # 5a: Reconcile runs before central_mips discovers "100" -> protected by notices.known!
    removed_boot = await rt.async_reconcile_cloud_deleted_devices()
    assert rt.notices.loaded is True
    assert removed_boot == 0
    drop_mock.assert_not_awaited()
    assert "100" not in (rt._cloud_deleted_dids or set())

    # 5b: central_mips connects and publishes a non-empty device list WITHOUT "100" (genuinely retired).
    fake_central._devlist_known = True
    fake_central._devices = {"200": DeviceInfo(did="200", model="yeelink.light.ceil26", name="其他灯")}
    bus.publish(
        DEVICES,
        DevicesEvent(
            TransportKind.CENTRAL_MIPS,
            [fake_central._devices["200"]],
            origin=fake_central,
        ),
    )
    removed_after_settle = await rt.async_reconcile_cloud_deleted_devices()
    assert removed_after_settle == 1
    drop_mock.assert_awaited_once_with("100", keep_hub_device=False)
    assert "100" in rt._cloud_deleted_dids


async def test_issue138_6_rediscovery_clears_stale_deleted_mark_and_readds_local_device(
    hass,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    rt._cloud_deleted_dids = {"100"}
    drop_mock = AsyncMock(return_value=1)
    rt.async_drop_device = drop_mock

    # Local central_mips discovers "100" while cloud list remains [{"did": "103"}].
    hub.merge_devices(
        TransportKind.CENTRAL_MIPS,
        [DeviceInfo(did="100", model="yeelink.light.ceil26", name="客厅灯", online=True)],
    )
    added = await rt.async_add_device("100")
    assert added == 1
    assert "100" not in rt._cloud_deleted_dids
    drop_mock.assert_not_awaited()
    rt.async_register_device.assert_called_once()
    assert rt.manager.added == ["100"]


async def test_issue138_7_missing_or_empty_cloud_snapshot_is_noop(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    fake_reg_entries = [SimpleNamespace(id="reg_104", identifiers={("unihome", "104")})]
    monkeypatch.setattr(
        dr,
        "async_entries_for_config_entry",
        lambda _reg, _eid: list(fake_reg_entries),
        raising=False,
    )
    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[])
    hub.merge_devices(
        TransportKind.CLOUD_HTTP,
        [DeviceInfo(did="104", model="chuangmi.plug.212a01", name="插座", online=True)],
    )
    drop_mock = AsyncMock(return_value=1)
    rt.async_drop_device = drop_mock

    # Empty snapshot while logged in -> no-op
    assert await rt.async_reconcile_cloud_deleted_devices() == 0
    # Logged out -> no-op
    rt.account.logged_in = False
    rt.account.data = {"devices": [{"did": "103"}]}
    assert await rt.async_reconcile_cloud_deleted_devices() == 0
    # Missing account -> no-op
    rt.account = None
    assert await rt.async_reconcile_cloud_deleted_devices() == 0
    drop_mock.assert_not_awaited()


async def test_issue139_detach_cloud_sources_unwatches_cloud_mqtt_and_prunes_cloud_http(
    hass,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #139: when a dual-source device leaves cloud scope, _detach_cloud_sources unwatches cloud_mqtt."""
    import asyncio
    from unittest.mock import AsyncMock

    from unihome.core.types import DeviceInfo, TransportKind

    monkeypatch.setattr(
        dr,
        "async_entries_for_config_entry",
        lambda _reg, _eid: [SimpleNamespace(id="reg_105", identifiers={("unihome", "105")})],
        raising=False,
    )
    rt, hub, _bus, _router = _make_issue138_runtime(hass, cloud_devices=[{"did": "103"}])
    dev105 = DeviceInfo(did="105", model="lumi.switch.dual", name="双源开关", online=True)
    hub.merge_devices(TransportKind.CLOUD_HTTP, [dev105])
    hub.merge_devices(TransportKind.CENTRAL_MIPS, [dev105])

    unwatched: list[str] = []

    async def _unwatch(d: str) -> None:
        unwatched.append(d)
        fake_mqtt._known_dids.discard(d)
        fake_mqtt._watched.discard(d)

    fake_http = SimpleNamespace(
        kind=TransportKind.CLOUD_HTTP,
        _devices={"105": dev105, "103": DeviceInfo(did="103", model="m", name="n")},
        _seeded_dids={"105", "103"},
        _confirmed_online_dids={"105": 1.0},
    )
    fake_mqtt = SimpleNamespace(
        kind=TransportKind.CLOUD_MQTT,
        _known_dids={"105", "103"},
        _watched={"105", "103"},
        _pending_watch=set(),
        unwatch=_unwatch,
    )
    rt.stack.transports = [fake_http, fake_mqtt]
    rt.async_drop_device = AsyncMock(return_value=1)

    assert await rt.async_reconcile_cloud_deleted_devices() == 0
    await asyncio.sleep(0)

    rt.async_drop_device.assert_not_awaited()
    assert hub.sources("105") == {TransportKind.CENTRAL_MIPS}
    assert unwatched == ["105"]
    assert "105" not in fake_http._devices
    assert "105" not in fake_http._seeded_dids
    assert "105" not in fake_mqtt._known_dids


async def test_stale_ble_mesh_ghost_device_pruned_across_cloud_mesh_and_reconcile(
    hass,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retired cloud BLE Mesh device (e.g. 1089505014) is pruned from cloud keys, MeshStateStore, and HA."""
    import time
    from unittest.mock import AsyncMock

    from custom_components.unihome.core.cloud import CloudAccountManager
    from unihome.core.bus import EventBus
    from unihome.core.types import DeviceInfo, TransportKind
    from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
    from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport

    net_hex = "11" * 16
    app_hex = "22" * 16
    dev_hex = "33" * 16

    # 1. _merge_same_user prunes old deleted DIDs while keeping fresh keys and __family__ net/app keys.
    merged = {
        "user_id": "u1",
        "devices": [{"did": "2001", "model": "yeelink.light.ml2", "name": "筒灯"}],
        "bindkeys": {"blt.fresh": "aa" * 16},
    }
    old_data = {
        "user_id": "u1",
        "devices": [
            {"did": "2001", "model": "yeelink.light.ml2", "name": "筒灯"},
            {"did": "1089505014", "model": "giot.plug.v6shsm", "name": "厨余垃圾清理器"},
        ],
        "bindkeys": {"1089505014": "bb" * 16, "2001": "cc" * 16},
        "ble_mesh_keys": {
            "1089505014": {
                "net_key": net_hex,
                "app_key": app_hex,
                "dev_key": dev_hex,
                "unicast_addr": 84,
                "mac": "B8:50:D8:16:E8:25",
                "iv_index": 5,
            }
        },
    }
    CloudAccountManager._merge_same_user(merged, old_data)
    assert "1089505014" not in merged["bindkeys"]
    assert merged["bindkeys"]["2001"] == "cc" * 16
    assert merged["bindkeys"]["blt.fresh"] == "aa" * 16
    assert "1089505014" not in merged["ble_mesh_keys"]
    assert merged["ble_mesh_keys"]["__family__"]["net_key"] == net_hex
    assert merged["ble_mesh_keys"]["__family__"]["app_key"] == app_hex

    # 2. CloudAccountManager.async_load prunes pre-existing stale keys from stored snapshot and saves.
    saved_snaps: list[dict] = []

    class _MemStore:
        def __init__(self, initial: dict | None = None) -> None:
            self._data = initial

        async def async_load(self):
            return self._data

        async def async_save(self, data):
            self._data = dict(data)
            saved_snaps.append(self._data)

    stores = {
        "unihome.cloud_account": _MemStore(
            {
                "user_id": "u1",
                "devices": [{"did": "2001", "model": "yeelink.light.ml2", "name": "筒灯"}],
                "ble_mesh_keys": {
                    "1089505014": {
                        "net_key": net_hex,
                        "app_key": app_hex,
                        "dev_key": dev_hex,
                        "unicast_addr": 84,
                    }
                },
            }
        )
    }
    acct = CloudAccountManager(
        hass,
        store_factory=lambda k: stores.setdefault(k, _MemStore()),
        restore=None,
    )
    await acct.async_load(auto_import=False, allow_session=False)
    assert "1089505014" not in acct.data["ble_mesh_keys"]
    assert acct.data["ble_mesh_keys"]["__family__"]["net_key"] == net_hex
    assert len(saved_snaps) == 1

    # 3. EspHomeMeshTransport._ingest_key_provider evicts cloud-deleted DID from MeshStateStore.
    state = MeshStateStore(tmp_path / "mesh_state.json", auto_load=False)
    state._loaded = True
    state.register_device(
        MeshDeviceSpec(
            did="1089505014",
            mac="B8:50:D8:16:E8:25",
            pri_address=84,
            ele_num=1,
            pdid=16415,
            model="",
            category="switch",
            dev_key=bytes.fromhex(dev_hex),
        )
    )
    fake_prov = SimpleNamespace(
        devices=lambda: [DeviceInfo(did="2001", model="yeelink.light.ml2", name="筒灯")],
        ble_mesh_keys=lambda: {
            "1089505014": {
                "net_key": net_hex,
                "app_key": app_hex,
                "dev_key": dev_hex,
                "unicast_addr": 84,
            }
        },
    )
    mesh_tr = EspHomeMeshTransport(EventBus(), state, key_provider=fake_prov)
    mesh_tr.sync_keys(persist=False)
    assert "1089505014" not in mesh_tr.state.devices
    assert mesh_tr.state.net_key == bytes.fromhex(net_hex)

    # 4. async_reconcile_cloud_deleted_devices drops unconfirmed cloud-deleted Mesh ghost during boot window.
    monkeypatch.setattr(
        dr,
        "async_entries_for_config_entry",
        lambda _reg, _eid: [SimpleNamespace(id="reg_ghost", identifiers={("unihome", "1089505014")})],
        raising=False,
    )
    from custom_components.unihome.core.device_notices import DeviceNotices

    rt, hub, _bus, router = _make_issue138_runtime(hass, cloud_devices=[{"did": "2001"}])
    rt._started_at = time.monotonic()
    rt.notices = DeviceNotices(rt)
    rt.notices.loaded = True
    rt.notices.known["1089505014"] = {"name": "厨余垃圾清理器", "model": "giot.plug.v6shsm", "sources": ["esphome_mesh"]}

    ghost_state = MeshStateStore(None, auto_load=False)
    ghost_state._loaded = True
    ghost_state.register_device(
        MeshDeviceSpec(did="1089505014", mac="B8:50:D8:16:E8:25", pri_address=84)
    )
    fake_mesh_tr = SimpleNamespace(
        kind=TransportKind.ESPHOME_MESH,
        state=ghost_state,
        health=SimpleNamespace(connected=True),
        _reset_dids=set(),
        _unreachable_dids=set(),
        is_device_confirmed_online=lambda _d: False,
        remove_device=lambda d: ghost_state.devices.pop(d, None),
    )
    router.transports = [fake_mesh_tr]
    rt.stack.transports = [fake_mesh_tr]
    hub.merge_devices(
        TransportKind.ESPHOME_MESH,
        [DeviceInfo(did="1089505014", model="giot.plug.v6shsm", name="厨余垃圾清理器", online=False)],
    )
    rt.async_drop_device = AsyncMock(return_value=1)

    removed_n = await rt.async_reconcile_cloud_deleted_devices()
    assert removed_n == 1
    rt.async_drop_device.assert_awaited_once_with("1089505014", keep_hub_device=False)

    rt.notices.forget("1089505014")
    assert "1089505014" not in rt.notices.known

    # 5. Stale xiaomihub snapshot (online=True, can_reach=True, but is_device_confirmed_online=False)
    #    for a cloud-deleted Xiaomi DID must also be pruned and blocked from re-announcement.
    rt_xh, hub_xh, _bus_xh, router_xh = _make_issue138_runtime(hass, cloud_devices=[{"did": "2001"}])
    rt_xh._started_at = time.monotonic()
    rt_xh.notices = DeviceNotices(rt_xh)
    rt_xh.notices.loaded = True
    rt_xh.notices.known["1089505014"] = {
        "name": "厨余垃圾清理器",
        "model": "giot.plug.v6shsm",
        "sources": ["xiaomihub"],
    }
    confirmed_live = [False]
    stale_dev = DeviceInfo(did="1089505014", model="giot.plug.v6shsm", name="厨余垃圾清理器", online=True)
    fake_xh_tr = SimpleNamespace(
        kind=TransportKind.XIAOMIHUB,
        health=SimpleNamespace(connected=True),
        _devs={"1089505014": stale_dev},
        can_reach=lambda d: d == "1089505014",
        is_device_confirmed_online=lambda d: d == "1089505014" and confirmed_live[0],
    )
    router_xh.transports = [fake_xh_tr]
    rt_xh.stack.transports = [fake_xh_tr]
    hub_xh.merge_devices(TransportKind.XIAOMIHUB, [stale_dev], origin=fake_xh_tr)
    rt_xh.async_drop_device = AsyncMock(
        side_effect=lambda did, *, keep_hub_device=True: (
            hub_xh.forget_device(did, keep_device=keep_hub_device) or 1
        )
    )

    assert await rt_xh.async_reconcile_cloud_deleted_devices() == 1
    assert hub_xh.device("1089505014") is None
    assert "1089505014" in rt_xh._cloud_deleted_dids

    # Re-announcement from stale xiaomihub snapshot without live confirmation is immediately dropped.
    hub_xh.merge_devices(TransportKind.XIAOMIHUB, [stale_dev], origin=fake_xh_tr)
    assert await rt_xh.async_add_device("1089505014") == 0
    assert hub_xh.device("1089505014") is None

    # Real live traffic on xiaomihub (confirmed_online=True) unblocks and re-adds cleanly.
    confirmed_live[0] = True
    hub_xh.merge_devices(TransportKind.XIAOMIHUB, [stale_dev], origin=fake_xh_tr)
    assert await rt_xh.async_add_device("1089505014") == 1
    assert "1089505014" not in rt_xh._cloud_deleted_dids

