"""Regression tests for UniHome v0.2.4 forum fixes (multi-account, large homes, ZSWG01CM, 150ms RTT, appliances UI)."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome.core import latency_store
from custom_components.unihome.core.cloud import CloudAccountManager, SNAPSHOT_KEY
from custom_components.unihome.core.login_flow import CloudLoginSteps, XH_OPT_QR, XH_OPT_SKIP
from custom_components.unihome.ecosystems.payload import build_ecosystems_payload
from custom_components.unihome.migration.import_xh import (
    async_discover_all_from_ha,
    discover_all_xiaomi_home_storage,
)
from custom_components.unihome.runtime import UniHomeRuntime
from custom_components.unihome.ws.cloud import (
    ws_cloud_import_xh,
    ws_cloud_logout,
    ws_cloud_xh_accounts,
)
from tests.central.fakes import FakeHub, Pki
from tests.xh_import.test_import_xh import _MemStore, _populate_fake_xh_storage
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo
from unihome.platforms.esphome import EspHomeManager
from unihome.transports.central_mips.transport import (
    CentralMipsTransport,
    _select_cert_client_id,
)
from unihome.transports.gateway_root import _resolve_gateway_seed
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, GatewayRootTransport
from unihome.transports.miio_lan.transport import MiioLanTransport, _Dev
from unihome.transports.xiaomihub.config import XhubConfig
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


_ROOT = Path(__file__).parents[2]


class _TestFlow(CloudLoginSteps):
    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self.created: list[dict] = []

    def async_create_entry(self, *, title: str, data: dict, options: dict) -> dict:
        res = {"type": "create_entry", "title": title, "data": data, "options": options}
        self.created.append(res)
        return res

    def async_show_form(self, **kw) -> dict:
        return {"type": "form", **kw}

    def async_abort(self, *, reason: str) -> dict:
        return {"type": "abort", "reason": reason}


@pytest.mark.asyncio
async def test_multi_xiaomi_home_account_picker_qr_isolation_and_home_filter(tmp_path: Path) -> None:
    _populate_fake_xh_storage(tmp_path, uid="11111111", region="cn")
    _populate_fake_xh_storage(tmp_path, uid="22222222", region="sg")
    _populate_fake_xh_storage(tmp_path, uid="33333333", region="cn")

    xh_entry = SimpleNamespace(
        entry_id="xh_2",
        domain="xiaomi_home",
        title="Main Mi Home",
        disabled_by=None,
        data={"uid": "22222222", "cloud_server": "sg", "virtual_did": "9988776655443322"},
    )
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path), language="zh-Hans"),
        config_entries=SimpleNamespace(async_entries=lambda dom: [xh_entry] if dom == "xiaomi_home" else []),
        data={"unihome": {}},
    )

    found_sync = discover_all_xiaomi_home_storage(tmp_path)
    assert {a.user_id for a in found_sync} == {"11111111", "22222222", "33333333"}
    found_ha = await async_discover_all_from_ha(hass)
    assert found_ha[0].user_id == "22222222" and found_ha[0].active is True
    assert found_ha[0].nick_name == "Main Mi Home"

    stores: dict[str, _MemStore] = {}
    multi_home_devices = [
        DeviceInfo(did=f"d{i}", model="yeelink.light.lamp1", extra={"home": "Villa" if i < 60 else "Studio"})
        for i in range(90)
    ]

    async def fake_sync(api, region: str, **kw):
        from unihome.transports.cloud.account import AccountSnapshot, Home

        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="33333333",
            homes=[
                Home(id="h1", name="Villa", uid="33333333", dids=[f"d{i}" for i in range(60)]),
                Home(id="h2", name="Studio", uid="33333333", dids=[f"d{i}" for i in range(60, 90)]),
            ],
            devices=multi_home_devices,
        )

    hass.data["unihome"]["account_factory"] = lambda h, e: CloudAccountManager(
        h, store_factory=lambda k: stores.setdefault(k, _MemStore()), sync=fake_sync,
    )

    # Choosing account 33333333:cn from multi-account picker leads to cloud_homes filter step.
    flow = _TestFlow(hass)
    step1 = await flow.async_step_cloud_qr(None)
    assert step1["type"] == "form" and step1["step_id"] == "cloud_xh_pick"

    step2 = await flow.async_step_cloud_xh_pick({"xh_account": "33333333:cn"})
    assert step2["type"] == "form" and step2["step_id"] == "cloud_homes"

    step3 = await flow.async_step_cloud_homes({"homes": ["Studio"], "defer_entities": False})
    assert step3["type"] == "create_entry"
    assert step3["options"]["filters"] == {"homes": ["Studio"]}

    # Choosing QR option skips auto-import and opens cloud_qr form.
    flow_qr = _TestFlow(hass)
    s1 = await flow_qr.async_step_cloud_qr(None)
    assert s1["step_id"] == "cloud_xh_pick"
    s2 = await flow_qr.async_step_cloud_xh_pick({"xh_account": XH_OPT_QR})
    assert s2["step_id"] in ("cloud_qr",)

    # Choosing skip creates local-deferred entry with auto_import_xh=False.
    flow_skip = _TestFlow(hass)
    await flow_skip.async_step_cloud_qr(None)
    s_done = await flow_skip.async_step_cloud_xh_pick({"xh_account": XH_OPT_SKIP})
    assert s_done["type"] == "create_entry" and s_done["options"]["auto_import_xh"] is False


@pytest.mark.asyncio
async def test_ws_cloud_accounts_logout_and_switch(tmp_path: Path) -> None:
    _populate_fake_xh_storage(tmp_path, uid="44444444", region="cn")
    stores: dict[str, _MemStore] = {}
    reloads: list[str] = []
    entry_data = {"mode": "cloud"}
    entry_opts = {"central_client_id": "111", "auto_import_xh": True}

    async def fake_sync(api, region: str, **kw):
        from unihome.transports.cloud.account import AccountSnapshot

        return AccountSnapshot(region=region, auth_style="oauth", user_id="44444444", devices=[])

    class _Conn:
        def __init__(self) -> None:
            self.user = SimpleNamespace(is_admin=True)
            self.tasks: list[asyncio.Task] = []
            self.results: list[tuple[int, dict]] = []
            self.errors: list[tuple[int, str, str]] = []

        def send_result(self, mid: int, res: dict) -> None:
            self.results.append((mid, res))

        def send_error(self, mid: int, code: str, msg: str) -> None:
            self.errors.append((mid, code, msg))

    conn = _Conn()

    def _bg_task(coro: Any, *_a: Any, **_kw: Any) -> asyncio.Task:
        t = asyncio.create_task(coro)
        conn.tasks.append(t)
        return t

    entry = SimpleNamespace(entry_id="e1", domain="unihome", data=entry_data, options=entry_opts)
    hass = SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        data={},
        config_entries=SimpleNamespace(
            async_entries=lambda dom: [entry] if dom == "unihome" else [],
            async_update_entry=lambda ent, **kw: (
                entry_data.update(kw["data"]) if "data" in kw else None,
                entry_opts.update(kw["options"]) if "options" in kw else None,
            ),
            async_reload=lambda eid: asyncio.sleep(0, result=reloads.append(eid)),
        ),
        async_create_task=lambda coro: asyncio.create_task(coro),
        async_create_background_task=_bg_task,
    )
    acc = CloudAccountManager(hass, store_factory=lambda k: stores.setdefault(k, _MemStore()), sync=fake_sync)
    rt = SimpleNamespace(
        entry=entry,
        account=acc,
        reload_scheduled=False,
        pending_region=None,
        applied_options=dict(entry_opts),
        panel_push=lambda *a: None,
        cloud_payload=lambda: acc.summary(),
    )
    entry.runtime_data = rt

    ws_cloud_xh_accounts(hass, conn, {"id": 1, "type": "unihome/cloud_xh_accounts"})
    await asyncio.gather(*conn.tasks)
    conn.tasks.clear()
    assert conn.results[-1][1]["accounts"][0]["user_id"] == "44444444"

    ws_cloud_import_xh(
        hass, conn, {"id": 2, "type": "unihome/cloud_import_xh", "user_id": "44444444", "region": "cn"}
    )
    await asyncio.gather(*conn.tasks)
    conn.tasks.clear()
    assert conn.results[-1][1]["ok"] is True
    assert entry_opts["auto_import_xh"] is True

    ws_cloud_logout(hass, conn, {"id": 3, "type": "unihome/cloud_logout"})
    await asyncio.gather(*conn.tasks)
    conn.tasks.clear()
    assert conn.results[-1][1]["logged_in"] is False
    assert entry_opts["auto_import_xh"] is False
    assert stores[SNAPSHOT_KEY].val == {"logged_out": True}
    await asyncio.sleep(0)
    assert "e1" in reloads
    await acc.async_close()


@pytest.mark.asyncio
async def test_async_add_all_batches_and_defers_large_installations() -> None:
    dids = {f"d{i}": DeviceInfo(did=f"d{i}", model="yeelink.light.v1") for i in range(95)}
    dids["gw0"] = DeviceInfo(did="gw0", model="xiaomi.gateway.hub1")
    added: list[str] = []
    pushed: list[str] = []
    pins_applied = [0]

    rt = UniHomeRuntime.__new__(UniHomeRuntime)
    rt._stopped = False
    rt._tasks = set()
    rt._trim_handle = None
    rt._initial_sync_done = False
    rt.excluded = set()
    rt.filters = {"devices": {"mode": "exclude", "items": ["d0", "d1"]}}
    rt.hass = SimpleNamespace(
        loop=asyncio.get_running_loop(),
        async_create_task=lambda coro: asyncio.create_task(coro),
    )
    rt.hub = SimpleNamespace(
        devices=dids,
        device=lambda did: dids.get(did),
        spec_for=lambda did: object() if did in ("gw0", "d2") else None,
        specs=None,
    )
    rt.stack = None
    rt._async_ensure_seeds = AsyncMock()
    rt._async_sync_transport_exclusions = AsyncMock()
    rt.apply_pins = lambda: pins_applied.__setitem__(0, pins_applied[0] + 1)
    rt.panel_push = lambda k, _p: pushed.append(k)
    rt.devices_payload = lambda: []

    async def fake_add_device(did: str, force_retry: bool = False) -> int:
        added.append(did)
        return 2

    rt.async_add_device = fake_add_device
    n_sync = await rt.async_add_all(background_threshold=64)
    # Excluded d0, d1 skipped; first 48 prioritized with gw0 first!
    assert "d0" not in added and "d1" not in added
    assert added[0] == "gw0" and added[1] == "d2"
    assert len(added) == 48 and n_sync == 96

    # Background task completes remaining 46 devices without blocking async_setup_entry.
    await asyncio.gather(*tuple(rt._tasks), return_exceptions=True)
    assert len(added) == 94
    assert pins_applied[0] == 1 and "devices" in pushed


@pytest.mark.asyncio
async def test_central_mips_cert_cn_alignment_and_cloud_seeded_devlist_fallback() -> None:
    # 1. Cert CN SHA-1 alignment chooses bundle_cid when cfg_cid differs.
    cid_a = "1111111111111111"
    cid_b = "2222222222222222"
    cn_a = f"mips.1000001.{hashlib.sha1(cid_a.encode()).hexdigest()}.2"
    pki = Pki(client_cn=cn_a)
    assert _select_cert_client_id(pki.client_bundle(client_id=cid_a), cid_b, cid_b) == cid_a

    # 2. Standalone hub timing out on proxy/getDevList stays alive with cloud-seeded devices + ping.
    hub = FakeHub(pki.server_context())
    hub.mute.add("proxy/getDevList")
    await hub.start()
    seed = [
        DeviceInfo(did="1001", model="yeelink.light.fake", name="Lamp", protocol="wifi"),
        DeviceInfo(did="haier:112233", model="haier.washer", name="Casarte", protocol="haier"),
    ]
    tr = CentralMipsTransport(
        EventBus(),
        {
            "host": "127.0.0.1",
            "port": hub.port,
            "request_timeout": 0.12,
            "reconnect_min": 0.02,
            "reconnect_max": 0.05,
        },
        cert_provider=SimpleNamespace(get_certs=AsyncMock(return_value=pki.client_bundle(client_id=cid_a))),
        seed_devices=lambda: seed,
    )
    try:
        await tr.start()
        assert tr.connected is True
        assert "1001" in tr._devices and "haier:112233" not in tr._devices
        assert tr.can_reach("1001") is True
        assert tr._devlist_known is False
        assert tr.idle_hub is False
    finally:
        await tr.stop()
        await hub.stop()


@pytest.mark.asyncio
async def test_wifi_multimode_150ms_latency_fixes() -> None:
    # 1. _resolve_gateway_seed skips standalone Wi-Fi devices with parent_did == gw.did.
    gw = DeviceInfo(did="gw1", model="lumi.gateway.mgl03", ip="192.0.2.10")
    wifi_child = DeviceInfo(
        did="w1",
        model="zhimi.airp.rmb1",
        protocol="wifi",
        ip="192.0.2.21",
        token="00" * 16,
        parent_did="gw1",
    )
    zb_child = DeviceInfo(did="lumi.z1", model="lumi.sensor_ht", protocol="zigbee", parent_did="gw1")
    prov = SimpleNamespace(tokens=SimpleNamespace(devices=lambda: [gw, wifi_child, zb_child]))
    _gw_did, seeded = _resolve_gateway_seed({"host": "192.0.2.10"}, prov)
    assert {d.did for d in seeded} == {"gw1", "lumi.z1"}

    # 2. gateway_root _record_arrival_rtt clamps indirect IPC delay when ping RTT is active.
    fake_mqtt = SimpleNamespace(
        connected=True,
        on_message=lambda _cb: None,
        on_close=lambda _cb: None,
        on_ping=lambda _cb: None,
    )
    gw_tr = GatewayRootTransport(
        EventBus(),
        GatewayRootConfig(host="192.0.2.10", gateway_did="gw1", devices=[gw, zb_child]),
        mqtt_client=fake_mqtt,
    )
    gw_tr._has_ping_rtt = True
    gw_tr.health.rtt_ms_ewma = 2.4
    import time
    gw_tr._record_arrival_rtt({("lumi.z1", 2, 1): None}, {}, time.monotonic() - 0.16)
    assert gw_tr.pop_op_rtt_ms("lumi.z1") == pytest.approx(2.4, abs=0.1)

    # 3. miio_lan _hello performs warm follow-up probe when cold probe hits DTIM sleep (>40ms).
    lan = MiioLanTransport(EventBus(), subscribe=False)
    dev_info = DeviceInfo(did="w1", model="zhimi.airp.rmb1", ip="192.0.2.21", token="00" * 16)
    dev = _Dev(info=dev_info, addr=("192.0.2.21", 54321), codec=None, sem=asyncio.Semaphore(1))
    calls = [0]

    async def fake_probe(_dev, _to, *, loop=None, record_rtt=True):
        calls[0] += 1
        return 0.155 if calls[0] == 1 else 0.004

    lan._probe_dev = fake_probe
    await lan._hello(dev, 1.0)
    assert calls[0] == 1
    lan._devs["w1"] = dev
    lan._udp = object()
    dev.rtt_ms_ewma = None
    await lan.ping("w1")
    assert calls[0] == 2
    assert dev.rtt_ms_ewma is not None and dev.rtt_ms_ewma < 20.0

    # 4. xiaomihub LinkedXiaomiHubTransport _note_rtt preserves existing link ping RTT.
    link = LinkedXiaomiHubTransport(EventBus(), XhubConfig(host="192.0.2.10"))
    link.health.rtt_ms_ewma = 1.8
    link._note_rtt(time.perf_counter() - 0.16)
    assert link.health.rtt_ms_ewma == 1.8

    # 5. latency_store rejects stale 150ms seeds for LAN / hub paths.
    assert latency_store._reject_stale_path_seed("miio_lan@192.0.2.21", "w1", 150.0) is True
    assert latency_store._reject_stale_path_seed("gateway_root", "lumi.z1", 150.0) is True
    assert latency_store._reject_stale_path_seed("xiaomihub", "lumi.z1", 150.0) is True
    assert latency_store._reject_stale_path_seed("miio_lan", "w1", 12.0) is False


def test_appliances_payload_and_frontend_onboarding_links() -> None:
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: (
                [SimpleNamespace(entry_id="hc1", domain="home_connect", title="Bosch", disabled_by=None, data={})]
                if dom == "home_connect"
                else []
            )
        ),
        states=SimpleNamespace(async_all=lambda: []),
    )
    payload = build_ecosystems_payload(hass, EspHomeManager(), options={"esphome": {"enabled": False}})
    assert payload["appliance_sources"]["home_connect"]["configured"] is True
    assert payload["appliance_sources"]["smartthings"]["configured"] is False

    eco_js = (_ROOT / "custom_components" / "unihome" / "frontend" / "ecosystems-view.js").read_text(encoding="utf-8")
    assert "/config/integrations/dashboard/add?domain=home_connect" in eco_js
    assert "/config/integrations/dashboard/add?domain=smartthings" in eco_js

    man = json.loads((_ROOT / "custom_components" / "unihome" / "manifest.json").read_text(encoding="utf-8"))
    assert tuple(int(p) for p in man["version"].split(".")[:3]) >= (0, 2, 4)
