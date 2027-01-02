"""Regression tests for full-sweep cancellation-safe stop()/close() cleanup and shared helpers."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ble.router_ssh_proxy import RouterBleProxyManager
from unihome.daemon.bridge import MqttBridge as DaemonMqttBridge
from unihome.platforms.esphome.native_client import _set_typed_params
from unihome.platforms.gree.cipher import (
    GENERIC_KEY_V1,
    GENERIC_KEY_V2,
    CipherV1,
    CipherV2,
    _BaseGreeCipher,
)
from unihome.platforms.haier.cloud import HaierCloudWsSession
from unihome.platforms.haier.transport import HaierLanTransport
from unihome.platforms.haier.uss import HaierUssSession
from unihome.platforms.homeconnect.client import HomeConnectLanClient
from unihome.platforms.panasonic.transport import PanasonicChinaCloudTransport
from unihome.platforms.yeelight.client import YeelightLanClient
from unihome.platforms.zhonghong.transport import ZhongHongTransport
from unihome.transports.cloud.mqtt_transport import CloudMqttTransport
from unihome.transports.esphome_mesh.pool import EspHomeProxyPool
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
from unihome.transports.gateway_root.mqtt_bridge import (
    GatewayRootTransport,
    MqttBridge as GatewayMqttBridge,
)
from unihome.voice.xiaoai_bridge import XiaoAiBridge


async def _cancel_mid_call(coro: Any, entered: asyncio.Event, release: asyncio.Event) -> None:
    task = asyncio.create_task(coro)
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _start_blocked(entered: asyncio.Event, release: asyncio.Event) -> asyncio.Task[None]:
    started = asyncio.Event()

    async def _run() -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            entered.set()
            await release.wait()

    t = asyncio.create_task(_run())
    await started.wait()
    return t


@pytest.mark.asyncio
async def test_xiaoai_bridge_async_stop_clears_state_on_cancel() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    loop_task = await _start_blocked(entered, release)
    spk_task = asyncio.create_task(asyncio.sleep(60))
    spk = SimpleNamespace(task=spk_task)
    bridge = XiaoAiBridge.__new__(XiaoAiBridge)
    bridge._stopped = False
    bridge._loop_task = loop_task
    bridge._speakers = {"s1": spk}
    bridge.state = "on"

    await _cancel_mid_call(bridge.async_stop(), entered, release)
    assert bridge._stopped is True
    assert bridge._loop_task is None
    assert spk.task is None
    assert bridge.state == "off"
    assert loop_task.done() and spk_task.done()


@pytest.mark.asyncio
async def test_daemon_mqtt_bridge_stop_publishes_offline_on_cancel() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    sync_task = await _start_blocked(entered, release)
    published: list[tuple[Any, ...]] = []
    unsubbed = False

    def _unsub() -> None:
        nonlocal unsubbed
        unsubbed = True

    class _FakeMqtt:
        async def publish(self, topic: str, payload: str, **kw: Any) -> None:
            published.append((topic, payload, kw))

    bridge = DaemonMqttBridge.__new__(DaemonMqttBridge)
    bridge._started = True
    bridge._unsubs = [_unsub]
    bridge._sync_task = sync_task
    bridge._ha_status_task = None
    bridge._reset_on_next_sync = True
    bridge._flusher = None
    bridge._bg = set()
    bridge._cmd_workers = {}
    bridge._cmd_queues = {"k": object()}
    bridge._drop_warn_at = {"k": 1.0}
    bridge._pending = {"k": object()}
    bridge.mqtt = _FakeMqtt()
    bridge.status_topic = "unihome/status"

    await _cancel_mid_call(bridge.stop(), entered, release)
    assert unsubbed
    assert bridge._sync_task is None
    assert not bridge._cmd_queues and not bridge._pending and not bridge._drop_warn_at
    assert published == [("unihome/status", "offline", {"qos": 1, "retain": True})]


@pytest.mark.asyncio
async def test_router_ble_proxy_manager_stop_closes_clients_on_cancel() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    pending = await _start_blocked(entered, release)
    stopped: list[bool] = []

    class _FakeClient:
        async def stop(self, *, restore_router: bool = False) -> None:
            stopped.append(restore_router)

    mgr = RouterBleProxyManager.__new__(RouterBleProxyManager)
    mgr._running = True
    mgr._stop_tasks = {pending}
    mgr._pending_stop_by_pid = {"p1": pending}
    mgr._clients = {"c1": _FakeClient()}
    mgr._stopping_clients = set()

    await _cancel_mid_call(mgr.stop(restore_router=True), entered, release)
    assert mgr._running is False
    assert not mgr._stop_tasks and not mgr._clients
    assert stopped == [True]


@pytest.mark.asyncio
async def test_haier_cloud_and_uss_and_transport_stop_on_cancel() -> None:
    # 1. HaierCloudWsSession
    entered1, release1 = asyncio.Event(), asyncio.Event()
    ws_closed = False

    class _FakeWs:
        async def close(self) -> None:
            nonlocal ws_closed
            entered1.set()
            await release1.wait()
            ws_closed = True

    cws = HaierCloudWsSession.__new__(HaierCloudWsSession)
    cws._stopped = False
    cws._connected = True
    cws._hb_task = None
    cws._task = asyncio.create_task(asyncio.sleep(60))
    cws._ws = _FakeWs()
    cws._last_cloud_attrs = {"d1": {"a": 1}}
    cws._schema_synced = {"d1"}
    cws._last_fallback_fetch_at = 42.0

    await _cancel_mid_call(cws.stop(), entered1, release1)
    assert ws_closed and cws._ws is None and cws._task is None
    assert not cws._last_cloud_attrs and not cws._schema_synced

    # 2. HaierUssSession
    entered2, release2 = asyncio.Event(), asyncio.Event()
    states: list[tuple[bool, Any]] = []
    writer_closed = False

    class _TestUss(HaierUssSession):
        def _fail_waiters(self, err: Exception) -> None:
            del err

        def _emit_state(self, ok: bool, err: Exception | None) -> None:
            states.append((ok, err))

        async def _close_writer(self) -> None:
            nonlocal writer_closed
            writer_closed = True

    uss = _TestUss.__new__(_TestUss)
    uss._stopped = False
    uss._ka_task = None
    uss._task = await _start_blocked(entered2, release2)
    uss._last_error = None
    uss._ready_ev = asyncio.Event()
    uss._connected = True

    await _cancel_mid_call(uss.stop(), entered2, release2)
    assert writer_closed and uss._task is None and uss._connected is False
    assert states == [(False, None)]

    # 3. HaierLanTransport
    entered3, release3 = asyncio.Event(), asyncio.Event()
    jc_closed = False
    sess_stopped = False

    class _FakeJC:
        async def close(self) -> None:
            nonlocal jc_closed
            entered3.set()
            await release3.wait()
            jc_closed = True

    class _FakeSess:
        async def stop(self) -> None:
            nonlocal sess_stopped
            sess_stopped = True

    dev = SimpleNamespace(timer=None, pending={"x": 1}, json_client=_FakeJC(), session=_FakeSess())
    tr = HaierLanTransport.__new__(HaierLanTransport)
    tr._started = True
    tr._enforce_tasks = set()
    tr._bg_tasks = set()
    tr._cloud_ws = None
    tr._cloud_online = {"d1": True}
    tr._last_op_rtt_ms = {"d1": 12.0}
    tr._rtt_spike_pending = True
    tr._last_dm_sig = {"d1": "sig"}
    tr._devs = {"d1": dev}
    tr.health = SimpleNamespace(state="ok", connected=True)

    await _cancel_mid_call(tr.stop(), entered3, release3)
    assert jc_closed and sess_stopped
    assert dev.json_client is None and dev.session is None and not dev.pending
    assert tr.health.state == "disabled" and tr.health.connected is False


@pytest.mark.asyncio
async def test_homeconnect_panasonic_yeelight_zhonghong_stop_on_cancel() -> None:
    # 1. HomeConnectLanClient
    entered1, release1 = asyncio.Event(), asyncio.Event()
    ws_closed = False
    sess_closed = False

    class _FakeClose:
        def __init__(self, flag: str) -> None:
            self._flag = flag

        async def close(self) -> None:
            nonlocal ws_closed, sess_closed
            if self._flag == "ws":
                ws_closed = True
            else:
                sess_closed = True

    hc = HomeConnectLanClient.__new__(HomeConnectLanClient)
    hc._closing = False
    hc._ready = True
    hc._last_rx_mono = 1.0
    hc._sid = "s"
    hc._last_msg_id = 5
    hc.service_versions = {"a": 1}
    hc._pong_waiter = None
    hc._pending = {}
    hc._recv_task = await _start_blocked(entered1, release1)
    hc._ws = _FakeClose("ws")
    hc._session = _FakeClose("sess")

    await _cancel_mid_call(hc.close(), entered1, release1)
    assert ws_closed and sess_closed and hc._ws is None and hc._session is None

    # 2. PanasonicChinaCloudTransport
    entered2, release2 = asyncio.Event(), asyncio.Event()
    pan_closed = False

    class _PanSess:
        _owns_session = True

        async def close(self) -> None:
            nonlocal pan_closed
            pan_closed = True

    md = SimpleNamespace(online=True)
    pan = PanasonicChinaCloudTransport.__new__(PanasonicChinaCloudTransport)
    pan._started = True
    pan._poll_task = await _start_blocked(entered2, release2)
    pan._static_session = _PanSess()
    pan._devs = {"d1": md}
    pan.health = SimpleNamespace(state="ok", connected=True)

    await _cancel_mid_call(pan.stop(), entered2, release2)
    assert pan_closed and pan._poll_task is None and md.online is None
    assert pan.health.state == "disabled" and pan.health.connected is False

    # 3. YeelightLanClient
    entered3, release3 = asyncio.Event(), asyncio.Event()
    cleaned = False

    class _TestYeelight(YeelightLanClient):
        async def _cleanup_connection(self, *, notify_disconnect: bool = True) -> None:
            nonlocal cleaned
            cleaned = not notify_disconnect

    yl = _TestYeelight.__new__(_TestYeelight)
    yl._closing = False
    yl._connect_lock = asyncio.Lock()
    yl._reader_task = await _start_blocked(entered3, release3)

    await _cancel_mid_call(yl.close(), entered3, release3)
    assert cleaned and yl._reader_task is None

    # 4. ZhongHongTransport
    entered4, release4 = asyncio.Event(), asyncio.Event()
    zh_client_stopped = False

    class _ZhClient:
        async def stop(self) -> None:
            nonlocal zh_client_stopped
            zh_client_stopped = True

    unit = SimpleNamespace(timer=None, pending={"a": 1}, raw_status=b"123")
    zh = ZhongHongTransport.__new__(ZhongHongTransport)
    zh._started = True
    zh._bg_tasks = {await _start_blocked(entered4, release4)}
    zh._readback_task = None
    zh._readback_addrs = {1}
    zh.client = _ZhClient()
    zh._cancel_offline = lambda: None  # type: ignore[method-assign]
    zh._pending_addrs = {1}
    zh._pending_discovery = {1}
    zh._rejected_bus_addrs = {1}
    zh._bus_addrs = {1}
    zh._bus_known = True
    zh._bus_query_cooldown = 1.0
    zh._st_all_since_bus_query = 2
    zh._last_all_payload = b"x"
    zh._last_op_rtt_ms = {"u": 1.0}
    zh._units = {1: unit}
    zh.health = SimpleNamespace(state="ok", connected=True)

    await _cancel_mid_call(zh.stop(), entered4, release4)
    assert zh_client_stopped and not zh._bg_tasks and not zh._pending_addrs
    assert unit.raw_status is None and not unit.pending
    assert zh.health.state == "disabled" and zh.health.connected is False


@pytest.mark.asyncio
async def test_cloud_esphome_and_gateway_root_stop_on_cancel() -> None:
    # 1. CloudMqttTransport
    entered1, release1 = asyncio.Event(), asyncio.Event()
    cloud_stopped = False

    class _CloudClient:
        session = None

        async def stop(self) -> None:
            nonlocal cloud_stopped
            cloud_stopped = True

    cm = CloudMqttTransport.__new__(CloudMqttTransport)
    cm._stopped = False
    cm._mark_all_offline = lambda: None  # type: ignore[method-assign]
    cm._unsub_devices = None
    cm._unsub_prop = None
    cm._watch_tasks = {await _start_blocked(entered1, release1)}
    cm._start_task = None
    cm._pending_watch = {"d1"}
    cm._confirmed_topics = {"t"}
    cm._refused_retry_at = {"t": 1.0}
    cm._unwatched_dids = {"d1"}
    cm._pushed_dids = {"d1"}
    cm._pushed_keys = {("d1", "k")}
    cm._prop_diff = {"d1": {}}
    cm.client = _CloudClient()
    cm.health = SimpleNamespace(connected=True, state="connected")

    await _cancel_mid_call(cm.stop(), entered1, release1)
    assert cloud_stopped and not cm._pending_watch and not cm._confirmed_topics
    assert cm.health.connected is False and cm.health.state == "idle"

    # 2. EspHomeProxyPool
    entered2, release2 = asyncio.Event(), asyncio.Event()
    proxy_closed = False

    class _FakeProxy:
        connected = False

        async def close(self) -> None:
            nonlocal proxy_closed
            proxy_closed = True

    pool = EspHomeProxyPool.__new__(EspHomeProxyPool)
    pool._running = True
    pool._proxy_gens = {"p1": 1}
    pool._gatt_wake = asyncio.Event()
    pool._proxy_disc_events = {}
    pool.correlator = SimpleNamespace(cancel_all=lambda: None)
    pool._mgr_unsubs = []
    pool._attached_managers = set()
    pool._adv_unsub = None
    pool._mesh_unsub = None
    pool._manager_task = await _start_blocked(entered2, release2)
    pool._bg_tasks = set()
    pool._inflight_seg_acks = {1: 2}
    pool._sessions = {}
    pool._session = None
    pool._reconcile_sessions = lambda: None  # type: ignore[method-assign]
    pool._clear_session = lambda notify=False: None  # type: ignore[method-assign]
    pool._clients = {"p1": _FakeProxy()}
    pool._tasks = {}
    pool._snapshot_client_rtt = lambda k, cl: None  # type: ignore[method-assign]
    pool._shared_nodes = set()
    pool._unbind_shared_node = lambda nid: None  # type: ignore[method-assign]

    await _cancel_mid_call(pool.stop(), entered2, release2)
    assert proxy_closed and not pool._clients and pool._manager_task is None

    # 3. EspHomeMeshTransport
    entered3, release3 = asyncio.Event(), asyncio.Event()
    pool_stopped = False
    flushed = False
    avail_events: list[Any] = []

    class _FakeProbeSched:
        async def stop(self) -> None:
            entered3.set()
            await release3.wait()

    class _FakePool:
        async def stop(self) -> None:
            nonlocal pool_stopped
            pool_stopped = True

        def export_health_seeds(self) -> dict[str, Any]:
            return {}

    class _FakeState:
        proxy_health_seeds: dict[str, Any] = {}
        devices = {"d1": SimpleNamespace(did="d1", pri_address=1)}

        async def flush(self, *, fsync: bool = False) -> None:
            nonlocal flushed
            flushed = fsync

    em = EspHomeMeshTransport.__new__(EspHomeMeshTransport)
    em._stopped = False
    em._probe_scheduler = _FakeProbeSched()
    em._pending_cmd_verify = {}
    em._cmd_verify_tasks = set()
    em._unsub_mesh_learn = None
    em._unsub_adv_health = None
    em._unsub_bus_prop = None
    em._mgr_detach = None
    em.pool = _FakePool()
    em.state = _FakeState()
    em.health = SimpleNamespace(connected=True, state="connected")
    em._write_locks = {"d1": object()}
    em._heard_dids = {"d1"}
    em._heard_ts = {"d1": 1.0}
    em._unacked_streak = {"d1": 1}
    em._last_adv_seen_ts = {"d1": 1.0}
    em._last_wake_rx_ts = {"d1": 1.0}
    em._wake_callbacks = {"d1": []}
    em._health_tracker = {"d1": 1}
    em._heard_prop_dids = {"d1"}
    em._heard_prop_keys = {("d1", "k")}
    em._heard_prop_key_ts = {("d1", "k"): 1.0}
    em.kind = "esphome_mesh"
    em.bus = SimpleNamespace(publish=lambda topic, ev: avail_events.append((topic, ev)))

    await _cancel_mid_call(em.stop(), entered3, release3)
    assert pool_stopped and flushed and not em._heard_dids and len(avail_events) == 1

    # 4. GatewayRoot MqttBridge & GatewayRootTransport
    entered4, release4 = asyncio.Event(), asyncio.Event()
    gw_disconnected = False

    class _GwClient:
        async def disconnect(self) -> None:
            nonlocal gw_disconnected
            gw_disconnected = True

    gb = GatewayMqttBridge.__new__(GatewayMqttBridge)
    gb._stopping = False
    gb._unsub_prop = None
    gb._force_pair_until = 5.0
    gb._disconnect_grace = None
    gb._bg_tasks = {await _start_blocked(entered4, release4)}
    gb._reconnect_task = None
    gb._set_connected = lambda ok: None  # type: ignore[method-assign]
    gb._native_mqtt_sess = lambda: None  # type: ignore[method-assign]
    gb._recent_events = {"e": 1}
    gb._ble_frm_dedup = {"f": 1}
    gb.client = _GwClient()

    await _cancel_mid_call(gb.stop(), entered4, release4)
    assert gw_disconnected and not gb._recent_events and not gb._ble_frm_dedup

    entered5, release5 = asyncio.Event(), asyncio.Event()
    bridge_stopped = False

    class _SlowBridge:
        async def stop(self) -> None:
            nonlocal bridge_stopped
            entered5.set()
            await release5.wait()
            bridge_stopped = True

    gt = GatewayRootTransport.__new__(GatewayRootTransport)
    gt._cancel_ping_probe = lambda: None  # type: ignore[method-assign]
    gt.bridge = _SlowBridge()
    gt._last_op_rtt_ms = {"d1": 1.0}
    gt._clear_active_mesh_state = lambda: None  # type: ignore[method-assign]
    gt._has_ping_rtt = True
    gt._rtt_spike_pending = True
    gt.health = SimpleNamespace(connected=True, state="connected")

    await _cancel_mid_call(gt.stop(), entered5, release5)
    assert bridge_stopped and not gt._last_op_rtt_ms and gt.health.connected is False


@pytest.mark.asyncio
async def test_esphome_gree_hue_panasonic_session_cleanup_on_cancel() -> None:
    from unihome.platforms.esphome.manager import _SimpleReconnectLoop
    from unihome.platforms.gree.transport import GreeTransport
    from unihome.platforms.hue.client import HueBridgeClient
    from unihome.platforms.panasonic.china_cloud import PanasonicChinaSession

    # 1. _SimpleReconnectLoop.stop
    e1, r1 = asyncio.Event(), asyncio.Event()
    disconnected = False

    class _Runner:
        async def stop(self) -> None:
            e1.set()
            await r1.wait()

    class _Client:
        async def disconnect(self) -> None:
            nonlocal disconnected
            disconnected = True

    loop_obj = _SimpleReconnectLoop.__new__(_SimpleReconnectLoop)
    loop_obj._disconnect_ev = asyncio.Event()
    loop_obj._runner = _Runner()
    loop_obj._client = _Client()
    await _cancel_mid_call(loop_obj.stop(), e1, r1)
    assert disconnected and loop_obj._disconnect_ev.is_set()

    # 2. GreeTransport.stop
    e2, r2 = asyncio.Event(), asyncio.Event()
    closed_clients = False
    gt = GreeTransport.__new__(GreeTransport)
    gt._started = True
    gt._clients = {"a": object()}

    async def _close_clients(clients: Any) -> None:
        nonlocal closed_clients
        closed_clients = True
        clients.clear()

    async def _stop_impl() -> None:
        e2.set()
        await r2.wait()

    gt._close_clients = _close_clients  # type: ignore[method-assign]
    gt._stop_impl = _stop_impl  # type: ignore[method-assign]
    await _cancel_mid_call(gt.stop(), e2, r2)
    assert closed_clients and not gt._clients

    # 3. HueBridgeClient.close
    e3, r3 = asyncio.Event(), asyncio.Event()
    hue_sess_closed = False

    class _HueSess:
        async def close(self) -> None:
            nonlocal hue_sess_closed
            hue_sess_closed = True

    class _TestHue(HueBridgeClient):
        async def stop_eventstream(self) -> None:
            e3.set()
            await r3.wait()

    hue = _TestHue.__new__(_TestHue)
    hue._external_session = None
    hue._session = _HueSess()
    await _cancel_mid_call(hue.close(), e3, r3)
    assert hue_sess_closed and hue._session is None

    # 4. PanasonicChinaSession.close
    e4, r4 = asyncio.Event(), asyncio.Event()
    pan_sess_closed = False

    class _PanHttp:
        closed = False

        async def close(self) -> None:
            nonlocal pan_sess_closed
            e4.set()
            await r4.wait()
            pan_sess_closed = True

    ps = PanasonicChinaSession.__new__(PanasonicChinaSession)
    ps._owns_session = True
    ps._session = _PanHttp()
    await _cancel_mid_call(ps.close(), e4, r4)
    assert pan_sess_closed and ps._session is None and ps._owns_session is False


def test_gree_base_cipher_and_esphome_set_typed_params() -> None:
    c1 = CipherV1()
    c2 = CipherV2()
    assert isinstance(c1, _BaseGreeCipher) and isinstance(c2, _BaseGreeCipher)
    assert c1.key == GENERIC_KEY_V1
    assert c2.key == GENERIC_KEY_V2
    c1.set_key("0123456789abcdef")
    assert c1.key == b"0123456789abcdef"
    with pytest.raises(ValueError):
        c2.set_key("short")

    params: dict[str, Any] = {}
    _set_typed_params(params, (("a", None), ("b", 0), ("c", "42")), int)
    _set_typed_params(params, (("f", False), ("g", None)), bool)
    assert params == {"b": 0, "c": 42, "f": False}
