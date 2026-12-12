"""Tests for Mesh 1.0 (pb_type=2) self-heal fallback, multi-home isolation, and key refresh."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import custom_components.unihome.core.mesh_self_heal as self_heal_mod
from custom_components.unihome import _util
from custom_components.unihome.core.cloud import CloudAccountManager
from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
from unihome.ble.adapter import BleAdapter
from unihome.ble.mesh_provision import ProvisionResult
from unihome.core.bus import EventBus


class _MemStore:
    def __init__(self, key: str = "test") -> None:
        self.key = key
        self.data: dict[str, Any] | None = None

    async def async_load(self) -> dict[str, Any] | None:
        return dict(self.data) if isinstance(self.data, dict) else None

    async def async_save(self, data: dict[str, Any]) -> None:
        self.data = dict(data)


@dataclass
class _DummyDev:
    did: str
    mac: str
    model: str
    name: str
    room: str = ""
    home: str = "Home"
    protocol: str = "ble_mesh"
    online: bool = False
    is_ble_mesh: bool = True
    token: str = ""
    raw: dict[str, Any] | None = None
    extra: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.extra is None:
            self.extra = {"room": self.room, "home": self.home}


class _FakeSyncApi:
    def __init__(self, *, rotated_dev_key: str) -> None:
        self.rotated_dev_key = rotated_dev_key
        self.ctl_calls: list[list[str]] = []

    async def blemesh_ctl_info(self, did: str, pdid: int = 0) -> dict[str, Any]:
        _ = pdid
        self.ctl_calls.append([did])
        return {
            "net_key": {"id": "00", "key": "11" * 16},
            "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
            "iv_index": 0,
        }

    async def blemesh_query_dev(self, dids: list[str], *, parent_did: str = "") -> list[dict[str, Any]]:
        _ = parent_did
        return [
            {
                "did": str(d),
                "mac": "AA:BB:CC:DD:EE:10",
                "pdid": 12261,
                "ele_num": 1,
                "unicast_addr": 168,
                "dev_key": self.rotated_dev_key,
            }
            for d in dids
        ]


async def test_cloud_refresh_incremental_syncs_explicit_mesh_dids(monkeypatch) -> None:
    stores: dict[str, _MemStore] = {}

    def _store_factory(key: str) -> _MemStore:
        st = stores.setdefault(key, _MemStore(key))
        return st

    mgr = CloudAccountManager(None, store_factory=_store_factory, client_id="client_1")
    mgr._allow_session = True
    mgr.api = _FakeSyncApi(rotated_dev_key="bb" * 16)
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [
            {
                "did": "990001001",
                "mac": "AA:BB:CC:DD:EE:10",
                "model": "linju.switch.sw0a01",
                "name": "Test Strip",
                "pid": "17",
            }
        ],
        "ble_mesh_keys": {
            "990001001": {
                "net_key": {"id": "00", "key": "11" * 16},
                "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
                "iv_index": 0,
                "dev_key": "aa" * 16,
                "pdid": 12261,
                "mac": "AA:BB:CC:DD:EE:10",
            }
        },
        "bindkeys": {},
    }

    async def _fake_run_sync(api, region, *, want_central_cert: bool = False):
        _ = api, region, want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[SimpleNamespace(**d) for d in mgr.data["devices"]],
            homes=[],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_run_sync)

    res = await mgr.async_refresh_devices_incremental(refresh_mesh_dids=["990001001"])
    assert res["ok"] is True
    assert res["added_dids"] == []
    assert "990001001" in res["updated_key_dids"]
    assert mgr.ble_mesh_keys()["990001001"]["dev_key"] == "bb" * 16


async def test_cloud_refresh_incremental_preserves_bound_mesh_keys_when_query_dev_empty(monkeypatch) -> None:
    class _EmptyQueryDevApi(_FakeSyncApi):
        async def blemesh_query_dev(self, dids: list[str], *, parent_did: str = "") -> list[dict[str, Any]]:
            _ = dids, parent_did
            return []

    stores: dict[str, _MemStore] = {}
    mgr = CloudAccountManager(None, store_factory=lambda k: stores.setdefault(k, _MemStore(k)), client_id="c2")
    mgr._allow_session = True
    mgr.api = _EmptyQueryDevApi(rotated_dev_key="cc" * 16)
    bound_rec = {
        "net_key": {"id": "00", "key": "11" * 16},
        "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
        "iv_index": 0,
        "dev_key": "aa" * 16,
        "unicast_addr": 168,
        "pdid": 12261,
        "mac": "AA:BB:CC:DD:EE:10",
    }
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [
            {
                "did": "990001001",
                "mac": "AA:BB:CC:DD:EE:10",
                "model": "linju.switch.sw0a01",
                "name": "Test Strip",
                "pid": "17",
            }
        ],
        "ble_mesh_keys": {"990001001": dict(bound_rec)},
        "bindkeys": {},
    }

    async def _fake_run_sync(api, region, *, want_central_cert: bool = False):
        _ = api, region, want_central_cert
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[SimpleNamespace(**d) for d in mgr.data["devices"]],
            homes=[],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    monkeypatch.setattr(mgr, "_run_sync", _fake_run_sync)

    res = await mgr.async_refresh_devices_incremental(refresh_mesh_dids=["990001001"])
    assert res["ok"] is True
    assert "990001001" not in res["updated_key_dids"]
    saved = mgr.ble_mesh_keys()["990001001"]
    assert saved["dev_key"] == "aa" * 16
    assert saved["unicast_addr"] == 168
    assert saved["pdid"] == 12261


def _build_self_heal_env(
    *,
    target_mac: str = "AA:BB:CC:DD:EE:20",
    target_did: str = "990002002",
    home: str = "HomeA",
    ble_adapter: BleAdapter | None = None,
    extra_devices: list[_DummyDev] = (),
    bmk: dict[str, dict[str, Any]] | None = None,
) -> tuple[Any, _DummyDev, Any, list[tuple[str, int, int, Any]], list[tuple[str, str, str]], dict[str, Any]]:
    dev_obj = _DummyDev(
        did=target_did,
        mac=target_mac,
        model="linju.switch.sw0a01",
        name="Kid Room Strip",
        room="Kid Room",
        home=home,
        online=False,
        raw={"pdid": 12261},
    )
    all_devs = [dev_obj, *extra_devices]
    spec_map = {
        "linju.switch.sw0a01": SimpleNamespace(
            urn=SimpleNamespace(name="switch"),
            services={
                2: SimpleNamespace(
                    siid=2,
                    name="switch",
                    properties={
                        1: SimpleNamespace(siid=2, piid=1, name="on", readable=True, access=["read", "write"]),
                        2: SimpleNamespace(
                            siid=2,
                            piid=2,
                            name="default-power-on-state",
                            description="默认上电状态",
                            writable=True,
                            is_bool=False,
                            format="uint8",
                            value_list=[],
                        ),
                    },
                ),
                3: SimpleNamespace(
                    siid=3,
                    name="flex-switch",
                    properties={
                        4: SimpleNamespace(
                            siid=3,
                            piid=4,
                            name="flex-switch",
                            description="灵动开关",
                            writable=True,
                            is_bool=False,
                            format="uint8",
                            value_list=[
                                SimpleNamespace(value=0, description="关闭"),
                                SimpleNamespace(value=1, description="开启"),
                            ],
                        )
                    },
                ),
            },
        )
    }
    mesh_keys = (
        bmk
        if bmk is not None
        else {
            target_did: {
                "net_key": {"id": "00", "key": "11" * 16},
                "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
                "iv_index": 3,
                "dev_key": "aa" * 16,
                "pdid": 12261,
                "mac": target_mac,
            }
        }
    )

    state: dict[str, Any] = {"post_reset": False}

    class _FakeAcct:
        api = object()

        def __init__(self) -> None:
            self.inc_calls: list[tuple[str, ...]] = []

        def devices(self) -> list[_DummyDev]:
            return list(all_devs)

        def bindkeys(self) -> dict[str, str]:
            return {}

        def ble_mesh_keys(self) -> dict[str, dict[str, Any]]:
            return mesh_keys

        async def async_refresh_devices_incremental(self, *, refresh_mesh_dids=()) -> dict[str, Any]:
            self.inc_calls.append(tuple(refresh_mesh_dids))
            dev_obj.online = True
            return {"ok": True, "added_dids": [], "updated_key_dids": [target_did]}

    acct = _FakeAcct()
    writes: list[tuple[str, int, int, Any]] = []
    named: list[tuple[str, str, str]] = []

    class _FakePool:
        def __init__(self) -> None:
            self._clients = {
                "proxy_best": SimpleNamespace(connected=True, connections_free=2),
                "proxy_second": SimpleNamespace(connected=True, connections_free=2),
            }
            self._candidates = {}
            self.state = SimpleNamespace(net_key=b"\x11" * 16, app_key=b"\x22" * 16, tx_iv_index=3)

        def _resolve_device_rssi_map(self, *, target_did: str = "", target_mac: str = "") -> dict[str, Any]:
            _ = target_did, target_mac
            return {
                "proxy_best": SimpleNamespace(ema_rssi=-55.0),
                "proxy_second": SimpleNamespace(ema_rssi=-68.0),
            }

    mesh_pool = _FakePool()

    class _FakeMeshTr:
        kind = "esphome_mesh"

        def __init__(self) -> None:
            self.pool = mesh_pool

        async def get_props(self, keys: list[Any]) -> list[Any]:
            return [SimpleNamespace(did=k.did, code=0) for k in keys]

    class _FakeRt:
        def __init__(self) -> None:
            self._stopped = False
            self.account = acct
            self.mesh_pool = mesh_pool
            self.stack = SimpleNamespace(ble=ble_adapter, mesh_pool=mesh_pool, transports={"esphome_mesh": _FakeMeshTr()})
            self.hub = SimpleNamespace(
                devices={d.did: d for d in all_devs},
                spec_for=lambda did: spec_map.get("linju.switch.sw0a01"),
                get_props=lambda keys, max_age=None: _async_ok_props(keys),
            )
            self.specs = SimpleNamespace(get=lambda m: spec_map.get(m))
            self.excluded: set[str] = set()
            self.router_ble = SimpleNamespace(_known_hosts="")

        def option(self, key: str, default: Any = None) -> Any:
            if key == "ble_ssh_proxies":
                return [{"enabled": True, "name": "RouterProxy", "host": "198.51.100.1", "port": 22, "user": "root"}]
            return default

        def ble_discovered_candidates(self) -> list[dict[str, Any]]:
            return [{"mac": target_mac, "factory_reset": True, "product_id": 12261}]

        def find_switch_flex_prop(self, did: str) -> tuple[int, int, int]:
            _ = did
            return (3, 4, 1)

        def value(self, did: str, siid: int, piid: int) -> Any:
            _ = did
            if (siid, piid) == (3, 4):
                return 0 if state["post_reset"] else 1
            if (siid, piid) == (2, 2):
                return 0 if state["post_reset"] else 2
            return None

        def get_device(self, did: str) -> _DummyDev | None:
            return next((d for d in all_devs if d.did == did), None)

        async def async_add_device(self, did: str, *, force_retry: bool = False) -> None:
            _ = did, force_retry

        async def _async_apply_account(self, a: Any) -> None:
            _ = a

        async def async_read_prop(self, did: str, siid: int, piid: int) -> Any:
            _ = did
            if (siid, piid) == (3, 4):
                return 0 if state["post_reset"] else 1
            if (siid, piid) == (2, 2):
                return 0 if state["post_reset"] else 2
            return None

        async def async_set(self, did: str, values: dict[tuple[int, int], Any]) -> None:
            for (siid, piid), val in values.items():
                writes.append((did, siid, piid, val))

        async def _async_rename_device_local_only(self, did: str, *, name: str = "", room: str = "") -> bool:
            named.append((did, name, room))
            return True

        def push_devices_now(self) -> None:
            pass

    async def _async_ok_props(keys: list[Any]) -> list[Any]:
        return [SimpleNamespace(did=k.did, code=0) for k in keys]

    return _FakeRt(), dev_obj, acct, writes, named, state


async def test_self_heal_mesh_v1_fallback_restores_same_did_device(monkeypatch) -> None:
    target_mac = "AA:BB:CC:DD:EE:20"
    target_did = "990002002"
    rt, _dev, acct, writes, named, state = _build_self_heal_env(target_mac=target_mac, target_did=target_did)

    class _FakeRpc:
        async def __aenter__(self) -> _FakeRpc:
            return self

        async def __aexit__(self, *_: Any) -> None:
            pass

        async def call(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
            _ = method, params, timeout
            return {}

    prov_calls: list[dict[str, Any]] = []

    async def _fake_prov(**kwargs: Any) -> ProvisionResult:
        prov_calls.append(kwargs)
        return ProvisionResult(
            ok=True,
            did=target_did,
            mac=target_mac,
            pdid=12261,
            pri_address=168,
            ele_num=1,
            proxy_key=kwargs["session"].proxy_key,
            device_confirmed=True,
            cloud_done_confirmed=True,
        )

    monkeypatch.setattr(self_heal_mod.RouterMiioCloudRpc, "from_router_config", classmethod(lambda cls, cfg: _FakeRpc()))
    monkeypatch.setattr(self_heal_mod, "async_provision_mesh_secure", _fake_prov)
    monkeypatch.setattr(self_heal_mod, "BleakClient", None)

    async def _empty_gw_rpc(*args: Any) -> dict[str, Any]:
        _ = args
        return {"result": []}

    healer = MeshResetSelfHealer(rt, store=_MemStore("mh"), rpc_fn=_empty_gw_rpc, poll_delays=(0.0,))
    healer.refresh_known_snapshots()
    # Initial pending record has no "old_did" key; snap.old_did must still be resolved.
    healer.note_reset_detected(target_mac)
    state["post_reset"] = True
    await healer.async_save()

    out = await healer.async_check_and_heal(target_mac=target_mac, force=True)
    assert out["ok"] is True
    assert out["healed_count"] == 1
    assert out["pending_manual"] == []
    assert len(prov_calls) == 1
    assert prov_calls[0]["pdid"] == 12261
    assert prov_calls[0]["iv_index"] == 3
    assert acct.inc_calls and target_did in acct.inc_calls[0]
    assert (target_did, 3, 4, 1) in writes
    assert (target_did, 2, 2, 2) in writes
    assert _dev.name == "Kid Room Strip"
    assert _dev.extra["room"] == "Kid Room"
    assert target_mac not in healer._pending_reset_macs
    assert _util.norm_mac_colon(target_mac) not in healer._pending_reset_macs


async def test_self_heal_stops_cross_proxy_retry_when_device_confirmed_cloud_pending(monkeypatch) -> None:
    target_mac = "AA:BB:CC:DD:EE:21"
    target_did = "990002003"
    rt, _dev, _acct, _writes, _named, _state = _build_self_heal_env(target_mac=target_mac, target_did=target_did)

    class _FakeRpc:
        async def __aenter__(self) -> _FakeRpc:
            return self

        async def __aexit__(self, *_: Any) -> None:
            pass

    attempts: list[str] = []

    async def _fake_prov(**kwargs: Any) -> ProvisionResult:
        attempts.append(kwargs["session"].proxy_key)
        return ProvisionResult(
            ok=True,
            did=target_did,
            mac=target_mac,
            pdid=12261,
            pri_address=168,
            ele_num=1,
            proxy_key=kwargs["session"].proxy_key,
            device_confirmed=True,
            cloud_done_confirmed=False,
            error="provision_done_pending: timeout",
        )

    monkeypatch.setattr(self_heal_mod.RouterMiioCloudRpc, "from_router_config", classmethod(lambda cls, cfg: _FakeRpc()))
    monkeypatch.setattr(self_heal_mod, "async_provision_mesh_secure", _fake_prov)
    monkeypatch.setattr(self_heal_mod, "BleakClient", None)

    async def _empty_gw_rpc(*args: Any) -> dict[str, Any]:
        _ = args
        return {"result": []}

    healer = MeshResetSelfHealer(rt, store=_MemStore("mh"), rpc_fn=_empty_gw_rpc, poll_delays=(0.0,))
    snap = healer.refresh_known_snapshots()[_util.norm_mac_colon(target_mac)]
    res, gw_label = await healer._try_mesh_v1_secure_provision(snap)
    assert res is not None and res.device_confirmed and not res.cloud_done_confirmed
    assert gw_label == "RouterProxy/proxy_best"
    assert attempts == ["proxy_best"]


async def test_self_heal_fresh_registered_blocks_manual_reprovision(monkeypatch) -> None:
    target_mac = "AA:BB:CC:DD:EE:22"
    target_did = "990002004"
    adp = BleAdapter(EventBus())
    adp._note_registered_seen(target_mac, time.monotonic())
    rt, _dev, _acct, _writes, _named, _state = _build_self_heal_env(
        target_mac=target_mac, target_did=target_did, ble_adapter=adp
    )

    called = False

    async def _never_prov(**kwargs: Any) -> ProvisionResult:
        nonlocal called
        called = True
        raise AssertionError("must not provision when fresh registered=1 evidence exists")

    monkeypatch.setattr(self_heal_mod, "async_provision_mesh_secure", _never_prov)

    async def _empty_gw_rpc(*args: Any) -> dict[str, Any]:
        _ = args
        return {"result": []}

    healer = MeshResetSelfHealer(rt, store=_MemStore("mh"), rpc_fn=_empty_gw_rpc, poll_delays=(0.0,))
    healer.refresh_known_snapshots()
    healer._pending_reset_macs[_util.norm_mac_colon(target_mac)] = {"ts": 1.0, "stage": "detected"}
    out = await healer.async_check_and_heal(target_mac=target_mac, force=True)
    assert out["ok"] is True
    assert called is False


async def test_self_heal_multihome_isolation_refuses_other_home_keys() -> None:
    other_dev = _DummyDev(
        did="990009999",
        mac="AA:BB:CC:DD:EE:99",
        model="linju.switch.sw0a01",
        name="Other Home Switch",
        home="HomeB",
        raw={"pdid": 12261},
    )
    rt, _dev, _acct, _writes, _named, _state = _build_self_heal_env(
        target_mac="AA:BB:CC:DD:EE:25",
        target_did="990002005",
        home="HomeA",
        extra_devices=[other_dev],
        bmk={
            "990009999": {
                "net_key": {"id": "00", "key": "11" * 16},
                "app_key": {"id": "00", "key": "22" * 16, "bind_id": "00"},
                "iv_index": 9,
                "pdid": 12261,
                "mac": "AA:BB:CC:DD:EE:99",
            }
        },
    )
    healer = MeshResetSelfHealer(rt, store=_MemStore("mh"), poll_delays=(0.0,))
    snap = healer.refresh_known_snapshots()[_util.norm_mac_colon("AA:BB:CC:DD:EE:25")]
    net_key, _nk_idx, _iv, app_key, _ak_idx, pdid = healer._resolve_mesh_v1_params(snap)
    assert net_key == b""
    assert app_key == b""
    assert pdid == 12261


async def test_subclass_id_preserved_and_cloud_metadata_restored(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from custom_components.unihome.core.cloud import CloudAccountManager, snapshot_to_dict
    from unihome.transports.cloud.api import parse_device

    raw_row = {
        "did": "990009876",
        "model": "linju.switch.sw0a01",
        "name": "Bedroom Strip",
        "mac": "AA:BB:CC:12:34:56",
        "pid": 16,
        "subclass_id": 3,
        "spec_type": "urn:miot-spec-v2:device:switch:0000A003:linju-sw0a01:1:0000C808",
    }
    parsed = parse_device(raw_row)
    assert parsed is not None
    assert parsed.extra["subclass_id"] == 3

    snap_dict = snapshot_to_dict(SimpleNamespace(devices=[parsed], homes=[], scenes=[], miio_tokens={}, ble_bindkeys={}, central_cert=None))
    assert snap_dict["devices"][0]["subclass_id"] == 3

    calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeLegacyApi:
        style = "legacy"

        async def _call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
            calls.append((path, dict(body)))
            return {"code": 0, "message": "ok", "result": True}

        async def close(self) -> None:
            pass

    acct = CloudAccountManager(hass=SimpleNamespace(data={}))
    acct.api = SimpleNamespace(style="oauth")
    acct.data = {"region": "cn", "user_id": "100", "devices": [{"did": "990009876", "model": "linju.switch.sw0a01", "name": "Default Relay", "subclass_id": 3}]}
    monkeypatch.setattr(acct, "_open_sibling_legacy_api", lambda: asyncio.sleep(0, result=_FakeLegacyApi()))

    dev_from_mgr = next(iter(acct.devices()))
    assert dev_from_mgr.extra["subclass_id"] == 3

    res = await acct.async_restore_cloud_device_metadata("990009876", name="Bedroom Strip", subclass_id=3)
    assert res == {"ok": True, "renamed": True, "subclass_restored": True}
    assert ("/v2/device/rename", {"did": "990009876", "newName": "Bedroom Strip"}) in calls
    assert ("/v2/device/set_sub_class", {"did": "990009876", "type": "update", "class_id": 3}) in calls
    assert acct.data["devices"][0]["name"] == "Bedroom Strip"

    # Self-heal captures subclass_id and restores metadata on cloud & HA
    rt, dev, _fake_acct, _writes, _named, state = _build_self_heal_env(
        target_mac="AA:BB:CC:12:34:56",
        target_did="990009876",
    )
    dev.name = "Bedroom Strip"
    dev.room = "Bedroom"
    dev.extra["subclass_id"] = 3
    restored_meta: list[tuple[str, str, int | None]] = []

    async def _fake_restore_meta(did: str, *, name: str = "", subclass_id: int | None = None) -> dict[str, Any]:
        restored_meta.append((did, name, subclass_id))
        return {"ok": True, "renamed": True, "subclass_restored": True}

    rt.account.async_restore_cloud_device_metadata = _fake_restore_meta
    healer = MeshResetSelfHealer(rt, store=_MemStore("mh_sub"), poll_delays=(0.0,))
    snaps = healer.refresh_known_snapshots()
    snap = snaps["aa:bb:cc:12:34:56"]
    assert snap.subclass_id == 3

    class _AfterResetDev:
        did = "990009876"
        model = "linju.switch.sw0a01"
        name = "Default Relay"
        mac = "AA:BB:CC:12:34:56"
        extra: dict[str, Any] = {}
        online = True

    ok = await healer._restore_runtime_and_ha(snap, "990009876", _AfterResetDev())
    assert ok is True
    assert restored_meta == [("990009876", "Bedroom Strip", 3)]


async def test_cloud_room_restore_bind_device_to_room_readback_and_guards(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from custom_components.unihome.core.cloud import CloudAccountManager, snapshot_to_dict
    from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
    from unihome.core.types import DeviceInfo

    # 1. snapshot_to_dict preserves home_id, room_id, and home.uid
    snap_dev = DeviceInfo(did="990009876", model="linju.switch.sw0a01", name="次卧灯带", mac="AA:BB:CC:12:34:56", protocol="mesh")
    snap_dict = snapshot_to_dict(
        SimpleNamespace(
            user_id="88001",
            devices=[snap_dev],
            homes=[
                SimpleNamespace(
                    id="77001",
                    name="我的家",
                    uid="88001",
                    dids=[],
                    rooms=[SimpleNamespace(id="77002", name="次卧", dids=["990009876"])],
                )
            ],
            scenes=[],
            miio_tokens={},
            ble_bindkeys={},
            central_cert=None,
        )
    )
    assert snap_dict["devices"][0]["home_id"] == "77001"
    assert snap_dict["devices"][0]["room_id"] == "77002"
    assert snap_dict["homes"][0]["uid"] == "88001"

    # 2. LegacyApi POST /homeroom/bind_device_to_room + get_homes read-back verification (corridor -> bedroom)
    state = {
        "homes": [
            {
                "id": "77001",
                "name": "我的家",
                "uid": "88001",
                "shareflag": 0,
                "dids": [],
                "roomlist": [
                    {"id": "77001_hall", "name": "走廊", "dids": ["990009876"]},
                    {"id": "77002", "name": "次卧", "dids": []},
                ],
            }
        ],
        "calls": [],
    }

    class _FakeRoomLegacyApi:
        style = "legacy"

        def account_uid(self) -> str:
            return "88001"

        async def get_homes(self) -> list[dict[str, Any]]:
            return [
                {
                    **h,
                    "roomlist": [{**r, "dids": list(r["dids"])} for r in h["roomlist"]],
                }
                for h in state["homes"]
            ]

        async def _call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
            state["calls"].append((path, dict(body)))
            if path == "/homeroom/bind_device_to_room":
                target_rid = str(body["id"])
                did = str(body["did"])
                for r in state["homes"][0]["roomlist"]:
                    if did in r["dids"]:
                        r["dids"].remove(did)
                    if str(r["id"]) == target_rid:
                        r["dids"].append(did)
                return {"code": 0, "message": "ok", "result": True}
            return {"code": -1}

        async def close(self) -> None:
            pass

    acct = CloudAccountManager(hass=SimpleNamespace(data={}))
    acct.api = SimpleNamespace(style="oauth")
    acct.data = {
        "region": "cn",
        "user_id": "88001",
        "devices": [
            {
                "did": "990009876",
                "model": "linju.switch.sw0a01",
                "name": "次卧灯带",
                "room": "走廊",
                "room_id": "77001_hall",
                "home": "我的家",
                "home_id": "77001",
                "subclass_id": 3,
            }
        ],
    }
    monkeypatch.setattr(acct, "_open_sibling_legacy_api", lambda: asyncio.sleep(0, result=_FakeRoomLegacyApi()))

    # Room_id missing (old snapshot): falls back to unique room_name inside same home
    mv = await acct.async_restore_cloud_device_room("990009876", home_name="我的家", room_name="次卧")
    assert mv == {
        "ok": True,
        "moved": True,
        "skipped": False,
        "verified": True,
        "home_id": "77001",
        "room_id": "77002",
        "room_name": "次卧",
    }
    assert state["calls"] == [("/homeroom/bind_device_to_room", {"id": "77002", "did": "990009876", "home_owner": 88001})]
    assert acct.data["devices"][0]["room"] == "次卧"
    assert acct.data["devices"][0]["room_id"] == "77002"

    # Already uniquely in target room -> skips without writing
    state["calls"].clear()
    skip_res = await acct.async_restore_cloud_device_room("990009876", home_id="77001", room_id="77002", room_name="次卧")
    assert skip_res["ok"] is True and skip_res["skipped"] is True and state["calls"] == []

    # Cross-home guard -> stops safely without writing
    cross = await acct.async_restore_cloud_device_room("990009876", home_id="99999", room_id="77002")
    assert cross["ok"] is False and cross["reason"] == "cross_home_mismatch" and state["calls"] == []

    # Shared-home guard -> stops safely without writing
    state["homes"][0]["shareflag"] = 1
    shared = await acct.async_restore_cloud_device_room("990009876", home_id="77001", room_id="77001_hall")
    assert shared["ok"] is False and shared["reason"] == "shared_home_not_owner" and state["calls"] == []
    state["homes"][0]["shareflag"] = 0

    # Ambiguous duplicate room name without room_id -> stops safely without writing
    state["homes"][0]["roomlist"].append({"id": "77003", "name": "次卧", "dids": []})
    ambig = await acct.async_restore_cloud_device_room("990009876", home_id="77001", room_name="次卧")
    assert ambig["ok"] is False and ambig["reason"] == "target_room_ambiguous_or_missing" and state["calls"] == []

    # 3. _restore_runtime_and_ha runs room restore independently of want_rename/want_sub AND ignores room errors
    rt, dev, _fake_acct, _writes, _named, _state = _build_self_heal_env(
        target_mac="AA:BB:CC:12:34:56",
        target_did="990009876",
    )
    dev.name = "Bedroom Strip"
    dev.extra["room"] = "Bedroom"
    dev.extra["home"] = "My Home"
    dev.extra["home_id"] = "77001"
    dev.extra["room_id"] = "77002"
    dev.extra["subclass_id"] = 3
    room_restore_calls: list[tuple[str, dict[str, Any]]] = []

    async def _failing_room_restore(did: str, **kw: Any) -> dict[str, Any]:
        room_restore_calls.append((did, kw))
        raise RuntimeError("cloud move blocked")

    rt.account.async_restore_cloud_device_room = _failing_room_restore
    healer = MeshResetSelfHealer(rt, store=_MemStore("mh_room"), poll_delays=(0.0,))
    snaps = healer.refresh_known_snapshots()
    snap = snaps["aa:bb:cc:12:34:56"]
    assert snap.home_id == "77001" and snap.room_id == "77002"

    class _SameMetaDiffRoomDev:
        did = "990009876"
        model = "linju.switch.sw0a01"
        name = "Bedroom Strip"  # want_rename == ""
        mac = "AA:BB:CC:12:34:56"
        extra: dict[str, Any] = {"subclass_id": 3}  # want_sub is None
        online = True

    ok = await healer._restore_runtime_and_ha(snap, "990009876", _SameMetaDiffRoomDev())
    assert ok is True  # room error must NOT fail restore or trigger re-provisioning
    assert room_restore_calls == [
        ("990009876", {"home_id": "77001", "room_id": "77002", "home_name": "My Home", "room_name": "Bedroom"})
    ]


async def test_fresh_registered_preserves_pending_syncs_and_clears_real_esphome_transport_reset() -> None:
    from unihome.core.bus import EventBus
    from unihome.transports.esphome_mesh import EspHomeMeshTransport, MeshDeviceSpec, MeshStateStore

    mac = "AA:BB:CC:11:22:90"
    did = "990011001"
    adp = BleAdapter(EventBus())
    state_store = MeshStateStore(
        net_key=b"\x11" * 16,
        app_key=b"\x22" * 16,
        devices={did: MeshDeviceSpec(did=did, mac=mac, pri_address=0x00A1, category="switch")},
    )
    mesh_tr = EspHomeMeshTransport(EventBus(), state_store, ack_timeout_s=0.05)
    assert mesh_tr.can_reach(did) is True

    rt, dev, fake_acct, _writes, _named, _state = _build_self_heal_env(
        target_mac=mac,
        target_did=did,
        ble_adapter=adp,
    )
    rt.stack.transports = (mesh_tr,)
    rt.ble_discovered_candidates = lambda: []
    live_probe = {"ok": False}
    cloud_updated = {"ready": False}

    async def _mesh_get_props(keys: list[Any]) -> list[Any]:
        if live_probe["ok"]:
            return [SimpleNamespace(did=k.did, code=0) for k in keys]
        return [SimpleNamespace(did=k.did, code=-1) for k in keys]

    async def _hub_get_props(keys: list[Any], max_age: Any = None) -> list[Any]:
        _ = max_age
        return await _mesh_get_props(keys)

    async def _sync_inc(*, refresh_mesh_dids=()) -> dict[str, Any]:
        fake_acct.inc_calls.append(tuple(refresh_mesh_dids))
        if cloud_updated["ready"]:
            dev.online = True
            return {"ok": True, "added_dids": [], "updated_key_dids": [did]}
        return {"ok": True, "added_dids": [], "updated_key_dids": []}

    mesh_tr.get_props = _mesh_get_props  # type: ignore[method-assign]
    rt.hub.get_props = _hub_get_props
    fake_acct.async_refresh_devices_incremental = _sync_inc

    store = _MemStore("mh_fresh_reg")
    healer = MeshResetSelfHealer(rt, store=store, poll_delays=(0.0,), rescan_delay_s=0.0, config_retry_delay_s=0.0)
    healer.note_reset_detected(mac)
    healer._set_pending_state(mac.lower(), stage="device_confirmed_cloud_pending", target_did=did)
    await healer.async_save()
    assert mesh_tr.can_reach(did) is False

    # Inject fresh registered=1 evidence
    adp._registered_seen[mac.upper()] = time.monotonic()
    assert healer._has_fresh_registered_evidence(mac.lower()) is True

    # 1. While cloud/live read still lagging: syncs cloud (not 0), preserves snapshot/pending, keeps reset
    res1 = await healer.async_check_and_heal()
    assert res1["ok"] is True
    assert len(fake_acct.inc_calls) == 1
    assert mac.lower() in healer._pending_reset_macs
    assert mac.lower() in healer._snapshots
    assert mesh_tr.can_reach(did) is False

    # 2. Reload after restart, then cloud catches up + live read succeeds -> restores & clears transport reset
    reloaded = MeshResetSelfHealer(rt, store=store, poll_delays=(0.0,), rescan_delay_s=0.0, config_retry_delay_s=0.0)
    await reloaded.async_load()
    assert mesh_tr.can_reach(did) is False
    cloud_updated["ready"] = True
    live_probe["ok"] = True
    res2 = await reloaded.async_check_and_heal()
    assert res2["healed_count"] == 1
    assert not reloaded._pending_reset_macs
    assert mesh_tr.can_reach(did) is True

    # 3. False alarm / reboot ("detected" stage + fresh registered=1 + live read ok, no cloud key change) -> clears reset
    cloud_updated["ready"] = False
    reloaded.note_reset_detected(mac)
    assert mesh_tr.can_reach(did) is False
    res3 = await reloaded.async_check_and_heal()
    assert res3["ok"] is True
    assert not reloaded._pending_reset_macs
    assert mesh_tr.can_reach(did) is True
    await mesh_tr.stop()


async def test_concurrent_rebound_restore_coalesced_per_mac() -> None:
    mac = "AA:BB:CC:11:22:91"
    did = "990011002"
    rt, dev, _fake_acct, writes, _named, state = _build_self_heal_env(target_mac=mac, target_did=did)
    rt.ble_discovered_candidates = lambda: []

    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_add_device(_did: str, force_retry: bool = False) -> int:
        _ = force_retry
        entered.set()
        await release.wait()
        return 1

    rt.async_add_device = _slow_add_device
    healer = MeshResetSelfHealer(rt, store=_MemStore("mh_race"), poll_delays=(0.0,), config_retry_delay_s=0.0)
    healer.note_reset_detected(mac)
    state["post_reset"] = True

    t1 = asyncio.create_task(healer.async_restore_rebound_devices(added_dids=[did]))
    await entered.wait()
    t2 = asyncio.create_task(healer.async_restore_rebound_devices(added_dids=[did]))
    await asyncio.sleep(0)
    release.set()
    r1, r2 = await asyncio.gather(t1, t2)

    assert len(r1) + len(r2) == 1
    assert len(healer.history_list()) == 1
    assert [w for w in writes if w[0] == did and (w[1], w[2]) == (3, 4)] == [(did, 3, 4, 1)]
    assert [w for w in writes if w[0] == did and (w[1], w[2]) == (2, 2)] == [(did, 2, 2, 2)]


async def test_partial_metadata_failure_retries_only_failed_items_and_exhausts() -> None:
    mac = "AA:BB:CC:11:22:92"
    did = "990011003"
    rt, dev, fake_acct, _writes, _named, _state = _build_self_heal_env(target_mac=mac, target_did=did)
    dev.name = "Strip Orig"
    dev.extra["subclass_id"] = 3
    rt.ble_discovered_candidates = lambda: []

    meta_attempts: list[tuple[str, str, int | None]] = []
    room_attempts = 0
    rename_mode = {"fail": True}

    async def _restore_meta(d: str, *, name: str = "", subclass_id: int | None = None) -> dict[str, Any]:
        meta_attempts.append((d, name, subclass_id))
        if rename_mode["fail"] and name:
            return {"ok": False, "renamed": False, "subclass_updated": subclass_id is not None}
        return {"ok": True, "renamed": bool(name), "subclass_updated": subclass_id is not None}

    async def _restore_room(d: str, **_kw: Any) -> dict[str, Any]:
        nonlocal room_attempts
        room_attempts += 1
        return {"ok": True, "room_name": "Kid Room"}

    fake_acct.async_restore_cloud_device_metadata = _restore_meta
    fake_acct.async_restore_cloud_device_room = _restore_room
    fake_acct.async_record_device_room = lambda *_a: asyncio.sleep(0)

    healer = MeshResetSelfHealer(rt, store=_MemStore("mh_meta_retry"), poll_delays=(0.0,), rescan_delay_s=0.0)
    healer.note_reset_detected(mac)
    rebound = _DummyDev(
        did=did, mac=mac, model="linju.switch.sw0a01", name="Default Name", room="", home="HomeA",
        extra={"subclass_id": 1, "room": "", "home": "HomeA"},
    )
    fake_acct.devices = lambda: [rebound]

    res1 = await healer.async_restore_rebound_devices(added_dids=[did])
    assert len(res1) == 1
    assert res1[0]["device_restored"] is True
    assert res1[0]["ok"] is False
    assert res1[0]["metadata_pending"] == ["rename"]
    assert healer._pending_reset_macs[mac.lower()]["stage"] == "metadata_pending"
    assert room_attempts == 1

    # Second run retries ONLY "rename" (not subclass or room) and clears pending
    rename_mode["fail"] = False
    res2 = await healer.async_check_and_heal()
    assert res2["healed_count"] == 1
    assert res2["healed"][0]["ok"] is True
    assert res2["healed"][0]["metadata_retried"] is True
    assert meta_attempts == [(did, "Strip Orig", 3), (did, "Strip Orig", None)]
    assert room_attempts == 1
    assert not healer._pending_reset_macs

    # Exhaustion stops after _MAX_META_RETRIES attempts
    rename_mode["fail"] = True
    fake_acct.devices = lambda: [dev]
    healer.note_reset_detected(mac)
    fake_acct.devices = lambda: [rebound]
    await healer.async_restore_rebound_devices(added_dids=[did])
    for _ in range(6):
        if mac.lower() not in healer._pending_reset_macs:
            break
        await healer.async_check_and_heal()
    assert mac.lower() not in healer._pending_reset_macs
    assert healer.history_list()[0].get("metadata_exhausted") is True
    assert healer.history_list()[0]["ok"] is False


async def test_frozen_snapshot_preserves_empty_room_id_across_refresh_and_restart(monkeypatch) -> None:
    mac = "AA:BB:CC:11:22:93"
    did = "990011004"
    rt, dev, fake_acct, _writes, _named, _state = _build_self_heal_env(target_mac=mac, target_did=did)
    rt.ble_discovered_candidates = lambda: []
    dev.extra = {"room": "Bedroom", "home": "My Home"}  # room_id deliberately absent on old snapshot
    dev.room = "Bedroom"
    dev.home = "My Home"

    store = _MemStore("mh_frozen_room")
    healer = MeshResetSelfHealer(rt, store=store, poll_delays=(0.0,))
    snap = healer.note_reset_detected(mac)
    assert snap is not None and snap.room == "Bedroom" and snap.room_id == ""
    await healer.async_save()

    # Post-reset device is temporarily synced into Hall(id="22") before restore runs
    rebound_hall = _DummyDev(
        did=did,
        mac=mac,
        model="linju.switch.sw0a01",
        name="Default",
        room="Hall",
        home="My Home",
        extra={"room": "Hall", "room_id": "22", "home": "My Home", "home_id": "10"},
    )
    fake_acct.devices = lambda: [rebound_hall]
    rt.hub.devices[did] = rebound_hall

    # Refresh AND simulate restart reload -> must NOT backfill Hall(id="22") onto frozen Bedroom snapshot
    healer.refresh_known_snapshots()
    assert healer._snapshots[mac.lower()].room_id == ""
    reloaded = MeshResetSelfHealer(rt, store=store, poll_delays=(0.0,))
    await reloaded.async_load()
    assert reloaded._snapshots[mac.lower()].room_id == ""
    assert reloaded._snapshots[mac.lower()].room == "Bedroom"

    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k))
    mgr._allow_session = True
    mgr.api = object()
    calls: list[tuple[str, dict[str, Any]]] = []
    homes_state = [
        {
            "id": "10",
            "name": "My Home",
            "uid": 88001,
            "shareflag": 0,
            "dids": [did],
            "roomlist": [
                {"id": "22", "name": "Hall", "dids": [did]},
                {"id": "23", "name": "Bedroom", "dids": []},
            ],
        }
    ]

    class _LegacyRoomApi:
        async def get_homes(self) -> list[dict[str, Any]]:
            return homes_state

        async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
            calls.append((path, dict(payload)))
            homes_state[0]["roomlist"][0]["dids"] = []
            homes_state[0]["roomlist"][1]["dids"] = [did]
            return {"code": 0}

    mgr.data = {
        "user_id": "88001",
        "devices": [{"did": did, "room": "Hall", "room_id": "22", "home": "My Home", "home_id": "10"}],
    }
    monkeypatch.setattr(mgr, "_open_sibling_legacy_api", lambda: asyncio.sleep(0, result=_LegacyRoomApi()))
    fake_acct.async_restore_cloud_device_room = mgr.async_restore_cloud_device_room
    fake_acct.async_record_device_room = mgr.async_record_device_room

    restored = await reloaded.async_restore_rebound_devices(updated_key_dids=[did])
    assert len(restored) == 1
    assert calls == [("/homeroom/bind_device_to_room", {"id": "23", "did": did, "home_owner": 88001})]
    assert mgr.data["devices"][0]["room_id"] == "23"
    assert mgr.data["devices"][0]["room"] == "Bedroom"


async def test_cloud_room_already_in_target_reconciles_local_cache_and_requires_account_uid(monkeypatch) -> None:
    did = "990011005"
    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k))
    mgr._allow_session = True
    mgr.api = object()
    calls: list[str] = []

    class _FakeLeg:
        async def get_homes(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": "10",
                    "name": "My Home",
                    "uid": 88001,
                    "shareflag": 0,
                    "dids": [did],
                    "roomlist": [{"id": "23", "name": "Bedroom", "dids": [did]}],
                }
            ]

        async def _call(self, path: str, _payload: dict[str, Any]) -> dict[str, Any]:
            calls.append(path)
            return {"code": 0}

    monkeypatch.setattr(mgr, "_open_sibling_legacy_api", lambda: asyncio.sleep(0, result=_FakeLeg()))

    # 1. Missing both user_id and api.account_uid -> fail closed, 0 cloud writes
    mgr.data = {"devices": [{"did": did, "room": "Hall", "room_id": "22", "home": "My Home", "home_id": "10"}]}
    denied = await mgr.async_restore_cloud_device_room(did, home_id="10", room_id="23", room_name="Bedroom")
    assert denied["ok"] is False and denied["reason"] == "account_uid_unverifiable"
    assert calls == []

    # 2. Matching UID & already in Bedroom in cloud -> skips bind call YET reconciles stale local Hall cache
    mgr.data["user_id"] = "88001"
    already = await mgr.async_restore_cloud_device_room(did, home_id="10", room_id="23", room_name="Bedroom")
    assert already["ok"] is True and already["skipped"] is True and already["reason"] == "already_in_target_room"
    assert calls == []
    assert mgr.data["devices"][0]["room"] == "Bedroom"
    assert mgr.data["devices"][0]["room_id"] == "23"


async def test_cred_snapshot_hashes_secrets_and_ignores_pure_iv_index_change(monkeypatch) -> None:
    mac = "AA:BB:CC:11:22:94"
    did = "990011006"
    secret_tok = "tok_secret_value_0123456789abcdef"
    secret_bk = "bk_secret_value_0123456789abcdef"
    secret_dev_key = "cc" * 16
    bmk = {
        did: {
            "net_key": {"id": "00", "key": "11" * 16},
            "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
            "iv_index": 3,
            "dev_key": secret_dev_key,
            "unicast_addr": 180,
            "mac": mac,
        }
    }
    rt, dev, fake_acct, _writes, _named, _state = _build_self_heal_env(target_mac=mac, target_did=did, bmk=bmk)
    dev.token = secret_tok
    fake_acct.ble_bindkeys = lambda: {did: secret_bk}
    store = _MemStore("mh_cred_hash")
    healer = MeshResetSelfHealer(rt, store=store, poll_delays=(0.0,))
    snap = healer.note_reset_detected(mac)
    await healer.async_save()

    assert snap is not None
    assert snap.old_token.startswith("b2b:")
    assert snap.old_bindkey.startswith("b2b:")
    assert snap.old_mesh_key_fp.startswith("b2b:")
    saved_blob = json.dumps(store.data)
    assert secret_tok not in saved_blob
    assert secret_bk not in saved_blob
    assert secret_dev_key not in saved_blob

    # Pure iv_index bump must NOT count as join evidence in self-healer or CloudAccountManager
    bmk[did]["iv_index"] = 99
    assert healer._has_target_join_evidence(snap, did, dev) is False

    mgr = CloudAccountManager(None, store_factory=lambda k: _MemStore(k))
    mgr._allow_session = True
    mgr.api = object()
    mgr.data = {
        "user_id": "u1",
        "region": "cn",
        "devices": [{"did": did, "mac": mac, "model": "linju.switch.sw0a01", "name": "Strip", "pid": "17"}],
        "ble_mesh_keys": {
            did: {
                "net_key": {"id": "00", "key": "11" * 16},
                "app_key": {"id": "0000000000000000", "key": "22" * 16, "bind_id": "00"},
                "iv_index": 3,
                "dev_key": secret_dev_key,
                "unicast_addr": 180,
            }
        },
        "bindkeys": {},
    }

    async def _fake_sync(_api, _region, *, want_central_cert: bool = False):
        return SimpleNamespace(
            user_id="u1",
            region="cn",
            devices=[SimpleNamespace(**mgr.data["devices"][0])],
            homes=[],
            rooms={},
            bindkeys={},
            central_cert=None,
        )

    async def _fake_mesh_sync(dids=None, *, _persist: bool = True) -> dict[str, Any]:
        _ = dids, _persist
        mgr.data["ble_mesh_keys"][did]["iv_index"] = 42
        return {"ok": True, "count": 0}

    monkeypatch.setattr(mgr, "_run_sync", _fake_sync)
    monkeypatch.setattr(mgr, "async_sync_ble_mesh_keys", _fake_mesh_sync)
    res = await mgr.async_refresh_devices_incremental(refresh_mesh_dids=[did])
    assert res["updated_key_dids"] == []

