"""Unit and simulation tests for Phase-2 power-aware BLE Mesh health monitor."""
from __future__ import annotations



from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.ble import mesh
from unihome.ble.ad import Advertisement
from unihome.ble.adapter import BleAdapter
from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.types import DeviceInfo, PropValue, TransportKind
from unihome.transports.cloud.http_transport import CloudHttpTransport
from unihome.transports.esphome_mesh.health import (
    HealthMonitorConfig,
    HealthState,
    LifeguardObserver,
    MeshHealthTracker,
    MeshProbeScheduler,
    PowerSource,
    PowerSupplyBinding,
    ProbeOutcome,
    SupplyBindingMode,
    TrafficSource,
    classify_power_source,
)
from unihome.transports.esphome_mesh.pool import EspHomeProxyPool, ProxyConfig
from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport
NET = bytes.fromhex("00112233445566778899aabbccddeeff")
APP = bytes.fromhex("ffeeddccbbaa99887766554433221100")


def test_proxy_snapshot_reuses_built_rows_for_summary_fields() -> None:
    class SnapshotPool(EspHomeProxyPool):
        @property
        def has_connected_proxy(self) -> bool:
            raise AssertionError("snapshot must not rescan clients for connected state")

        @property
        def has_adv_tx(self) -> bool:
            raise AssertionError("snapshot must not rescan clients for ADV-TX state")

        @property
        def adv_tx_proxy_keys(self) -> list[str]:
            raise AssertionError("snapshot must not rescan clients for ADV-TX keys")

    pool = SnapshotPool(BleAdapter(EventBus()), MeshStateStore(auto_load=False))
    cfg = ProxyConfig(host="proxy.invalid", name="proxy-a")
    pool.set_proxies([cfg])
    pool._clients[cfg.key] = SimpleNamespace(
        connected=True,
        supports_adv_tx=True,
        connections_free=2,
        connections_limit=3,
        subscription_confirmed=True,
        subscription_conflict=True,
        scanner_state="running",
        scanner_mode="active",
        rtt_ms=5.0,
    )

    snapshot = pool.snapshot()

    assert snapshot["connected"] is True
    assert snapshot["adv_tx"] is True
    assert snapshot["adv_tx_proxies"] == ["proxy-a"]
    assert snapshot["subscription_conflicts"] == ["proxy-a"]


def test_classify_power_source_variants() -> None:
    assert classify_power_source("lemesh.light.wy0c15", "light") is PowerSource.MAINS
    assert classify_power_source("linp.switch.s2", "switch") is PowerSource.MAINS
    assert classify_power_source("lumi.curtain.acn002", "curtain") is PowerSource.MAINS
    assert classify_power_source("cuco.plug.v3", "plug") is PowerSource.MAINS
    assert classify_power_source("rhj.sensor_occupy.l730a", "sensor") is PowerSource.MAINS
    assert classify_power_source("linp.sensor_occupy.es4b", "sensor") is PowerSource.MAINS
    assert classify_power_source("miaomiaoce.sensor_ht.t2", "sensor") is PowerSource.BATTERY
    assert classify_power_source("loock.lock.v5", "lock") is PowerSource.BATTERY
    assert classify_power_source("lumi.remote.b186acn01", "remote") is PowerSource.EVENT_ONLY
    assert classify_power_source("custom.dev.btn", None, is_event_only=True) is PowerSource.EVENT_ONLY
    assert classify_power_source("custom.dev.x1", None, has_battery_service=True) is PowerSource.BATTERY
    assert (
        classify_power_source("custom.dev.x2", None, has_battery_service=True, has_ac_service=True)
        is PowerSource.MAINS
    )
    assert classify_power_source("vendor.mystery.z9", None) is PowerSource.UNKNOWN
    assert (
        classify_power_source("miaomiaoce.sensor_ht.t2", "sensor", override=PowerSource.MAINS)
        is PowerSource.MAINS
    )
@pytest.mark.asyncio
async def test_1_mains_silence_suspect_two_failed_probes_marks_offline() -> None:
    now = [100.0]
    cfg = HealthMonitorConfig(
        min_silence_timeout_s=15.0,
        fallback_silence_timeout_s=60.0,
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_jitter_max_s=0.0,
        probe_max_retries=2,
        retry_backoff_base_s=0.5,
        probe_min_interval_s=0.5,
        offline_backoff_s=180.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot2", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("spot2", 2, 1, verified=True)
    # Feed periodic PASSIVE_BEACON traffic every 5s -> EMA interval = 5s -> silence_timeout = 15s.
    for _ in range(3):
        now[0] += 5.0
        assert tracker.record_seen("spot2", source=TrafficSource.PASSIVE_BEACON, now=now[0]) is False

    events: list[tuple[str, str]] = []
    probed: list[str] = []

    async def _probe(did: str, _timeout_s: float) -> bool:
        probed.append(did)
        return False

    async def _sleep(dt: float) -> None:
        now[0] += dt

    sched = MeshProbeScheduler(
        tracker,
        _probe,
        on_offline=lambda d: events.append(("offline", d)),
        on_online=lambda d: events.append(("online", d)),
        clock=lambda: now[0],
        sleep_fn=_sleep,
    )

    now[0] += 14.0
    assert await sched.run_once() is False
    assert tracker.state_of("spot2") is HealthState.ONLINE
    assert events == []

    now[0] += 2.0
    assert await sched.run_once() is True
    assert tracker.state_of("spot2") is HealthState.SUSPECT
    assert events == []
    assert len(probed) == 1

    # Advance past retry backoff for 2nd probe.
    now[0] += 1.0
    assert await sched.run_once() is True
    assert tracker.state_of("spot2") is HealthState.OFFLINE
    assert events == [("offline", "spot2")]
    assert len(probed) == 2

    now[0] += 10.0
    assert await sched.run_once() is False
    assert len(probed) == 2
@pytest.mark.asyncio
async def test_2_transient_packet_loss_recovers_on_first_probe_without_offline() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_jitter_max_s=0.0,
        fallback_silence_timeout_s=60.0,
        probe_max_retries=2,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("lamp1", PowerSource.MAINS, now=now[0])
    events: list[tuple[str, str]] = []

    async def _probe(_did: str, _timeout_s: float) -> bool:
        return True

    sched = MeshProbeScheduler(
        tracker,
        _probe,
        on_offline=lambda d: events.append(("offline", d)),
        on_online=lambda d: events.append(("online", d)),
        clock=lambda: now[0],
    )

    now[0] = 61.0
    assert await sched.run_once() is True
    assert tracker.state_of("lamp1") is HealthState.ONLINE
    assert events == []
@pytest.mark.asyncio
async def test_3_power_on_recovery_wakes_immediately_on_trusted_frame() -> None:
    now = [10.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        probe_max_retries=1,
        offline_backoff_s=180.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot2", PowerSource.MAINS, now=now[0], initial_online=False)
    assert tracker.state_of("spot2") is HealthState.OFFLINE

    now[0] += 0.1
    assert tracker.record_seen("spot2", source=TrafficSource.PASSIVE_PROP_EVENT, now=now[0]) is True
    assert tracker.state_of("spot2") is HealthState.ONLINE
    dims = tracker.dimensions_of("spot2")
    assert dims is not None and dims.alive and dims.reachable and dims.controllable and dims.fresh

    now[0] += 2.0
    assert tracker.record_seen("spot2", source=TrafficSource.PASSIVE_PROP_EVENT, now=now[0]) is False
@pytest.mark.asyncio
async def test_4_battery_and_event_only_never_probed() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        battery_timeout_s=24.0 * 3600.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("th_sensor", PowerSource.BATTERY, now=now[0])
    tracker.register("remote1", PowerSource.EVENT_ONLY, now=now[0])
    events: list[tuple[str, str]] = []
    probed: list[str] = []

    async def _probe(did: str, _timeout_s: float) -> bool:
        probed.append(did)
        return False

    sched = MeshProbeScheduler(
        tracker,
        _probe,
        on_offline=lambda d: events.append(("offline", d)),
        clock=lambda: now[0],
    )

    now[0] = 2.0 * 3600.0
    assert await sched.run_once() is False
    assert tracker.state_of("th_sensor") is HealthState.ONLINE
    assert tracker.state_of("remote1") is HealthState.ONLINE
    assert probed == []
    assert events == []

    now[0] = 24.0 * 3600.0 + 1.0
    assert await sched.run_once() is False
    assert tracker.state_of("th_sensor") is HealthState.OFFLINE
    # EVENT_ONLY must NEVER be marked offline solely from silence.
    assert tracker.state_of("remote1") is HealthState.ONLINE
    assert probed == []
    assert events == [("offline", "th_sensor")]
@pytest.mark.asyncio
async def test_5_avalanche_100_mains_canary_and_serialization() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_jitter_max_s=0.0,
        fallback_silence_timeout_s=60.0,
        probe_min_interval_s=0.5,
        probe_max_retries=2,
        avalanche_suspect_threshold=5,
        breaker_cooldown_s=30.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    for i in range(100):
        tracker.register(f"d{i}", PowerSource.MAINS, now=now[0])
        tracker.register_probe_candidate(f"d{i}", 2, 1, verified=True)

    gw_connected = [False]
    probe_times: list[float] = []
    events: list[tuple[str, str]] = []

    async def _probe(_did: str, _timeout_s: float) -> bool:
        probe_times.append(now[0])
        return False

    async def _sleep(dt: float) -> None:
        now[0] += dt

    observer = LifeguardObserver()
    sched = MeshProbeScheduler(
        tracker,
        _probe,
        on_offline=lambda d: events.append(("offline", d)),
        is_gateway_connected=lambda: gw_connected[0],
        observer=observer,
        clock=lambda: now[0],
        sleep_fn=_sleep,
    )

    now[0] = 61.0
    assert await sched.run_once() is False
    assert tracker.avalanche_detected() is True
    assert probe_times == []
    assert events == []

    # Reconnect gateway: probes are strictly serialized at >= 0.5s spacing (<= 2 probes/sec).
    gw_connected[0] = True
    for _ in range(6):
        assert await sched.run_once() is True
        now[0] += 0.01
    assert sched.max_observed_inflight == 1
    assert len(probe_times) == 6
    for prev_t, cur_t in zip(probe_times, probe_times[1:], strict=False):
        assert (cur_t - prev_t) >= 0.5 - 1e-9

    # Failed canary trips circuit breaker and prevents mass probing/offline.
    tracker.register("canary_ok", PowerSource.MAINS, now=now[0])
    tracker.record_seen("canary_ok", source=TrafficSource.PASSIVE_PROP_EVENT, now=now[0])
    observer.last_canary_ok_ts = 0.0
    count_before = len(probe_times)
    assert await sched.run_once() is False
    assert observer.is_breaker_open(now[0]) is True
    assert observer.canary_failures == 1
    assert len(probe_times) == count_before + 1  # only the canary probe ran
@pytest.mark.asyncio
async def test_6_control_preemption_and_immediate_suspect_on_timeout() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_silence_timeout_s=60.0,
        probe_min_interval_s=0.5,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot2", PowerSource.MAINS, now=now[0])
    tracker.register("sensor1", PowerSource.BATTERY, now=now[0])

    assert tracker.submit_suspect_evidence("sensor1", reason="set_timeout", now=now[0]) is False
    assert tracker.submit_suspect_evidence("spot2", reason="set_timeout", now=now[0]) is True
    assert tracker.state_of("spot2") is HealthState.SUSPECT

    control_busy = [True]
    probed: list[str] = []

    async def _probe(did: str, _timeout_s: float) -> bool:
        probed.append(did)
        return True

    sched = MeshProbeScheduler(
        tracker,
        _probe,
        is_control_busy=lambda: control_busy[0],
        clock=lambda: now[0],
    )

    assert await sched.run_once() is False
    assert probed == []

    control_busy[0] = False
    assert await sched.run_once() is True
    assert probed == ["spot2"]
    assert tracker.state_of("spot2") is HealthState.ONLINE
@pytest.mark.asyncio
async def test_7_end_to_end_esphome_mesh_hub_cloud_no_suspect_flap() -> None:
    now = [1000.0]
    cfg = HealthMonitorConfig(
        min_silence_timeout_s=15.0,
        fallback_silence_timeout_s=15.0,
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_jitter_max_s=0.0,
        probe_timeout_s=0.05,
        probe_max_retries=2,
        retry_backoff_base_s=0.5,
        probe_min_interval_s=0.5,
        offline_backoff_s=180.0,
    )

    class _FakeCloudApi:
        async def open(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def device_list(self) -> list[DeviceInfo]:
            return [DeviceInfo(did="m_spot2", model="lemesh.light.wy0c15", name="Spot 2", online=True)]

        async def prop_get(self, keys: Any, source: Any) -> list[PropValue]:
            return [PropValue(k, False, code=0, source=source) for k in keys]

        async def prop_set(self, values: Any, source: Any) -> list[PropValue]:
            return [PropValue(v.key, v.value, code=1, source=source) for v in values]

        async def action(self, call: Any) -> dict[str, Any]:
            return {"code": 0}

    bus = EventBus()
    state = MeshStateStore(
        net_key=NET,
        app_key=APP,
        devices={
            "m_spot2": MeshDeviceSpec(
                did="m_spot2",
                mac="AA:BB:CC:DD:EE:02",
                pri_address=0x0022,
                category="light",
                model="lemesh.light.wy0c15",
            )
        },
    )
    tr = EspHomeMeshTransport(
        bus,
        state,
        ack_timeout_s=0.05,
        command_verify=False,
        clock=lambda: now[0],
        health_config=cfg,
        health_monitor=False,
    )

    async def _noop_close() -> None:
        return None

    tr.pool._clients = {
        "px1": SimpleNamespace(connected=True, connections_free=1, supports_adv_tx=True, close=_noop_close)
    }

    async def _fake_send(_pdus: Any, **_kw: Any) -> tuple[bool, str, str]:
        return True, "adv_0x2a", "ok"

    tr.pool.send_mesh_pdus_detailed = _fake_send  # type: ignore[method-assign]
    cloud = CloudHttpTransport(bus, _FakeCloudApi(), list_on_start=False, clock=lambda: now[0])  # type: ignore[arg-type]

    class _DummyRouter:
        def __init__(self, transports: list[Any]) -> None:
            self._transports = transports

        async def get_props(self, keys: Any) -> list[PropValue]:
            return []

        async def set_props(self, values: Any) -> list[PropValue]:
            return []

        async def call_action(self, call: Any) -> dict[str, Any]:
            return {}

    hub = Hub(bus, _DummyRouter([tr, cloud]), validate=False)
    hub.start()
    avail_log: list[tuple[str, bool, TransportKind | None]] = []
    bus.subscribe(topics.AVAILABILITY, lambda ev: avail_log.append((ev[0], ev[1], ev[2])))
    await cloud.list_devices()
    await tr.start()
    try:
        # Mark probe command (2,1) verified via real message.
        tr._learn_from_message(mesh.MeshMessage(0x0022, 0x0001, "onoff", {"on": True}), "px1")
        assert hub.device("m_spot2").online is True
        avail_log.clear()

        now[0] += 20.0
        assert await tr._probe_scheduler.run_once() is True
        assert tr._health_tracker.state_of("m_spot2") is HealthState.SUSPECT
        assert hub.device("m_spot2").online is True
        assert not any(not on for _, on, _ in avail_log)

        now[0] += 1.0
        assert await tr._probe_scheduler.run_once() is True
        assert tr._health_tracker.state_of("m_spot2") is HealthState.OFFLINE
        assert hub.device("m_spot2").online is False

        # MAC-only ADV does NOT unconditionally restore controllable=True; moves OFFLINE -> SUSPECT.
        now[0] += 6.0
        tr._on_adv_seen(Advertisement(mac="aa:bb:cc:dd:ee:02", rssi=-55, source_node="px1"))
        assert tr._health_tracker.state_of("m_spot2") is HealthState.SUSPECT
        assert hub.device("m_spot2").online is False

        # Decrypted Mesh packet immediately restores ONLINE.
        tr._learn_from_message(mesh.MeshMessage(0x0022, 0x0001, "onoff", {"on": True}), "px1")
        assert tr._health_tracker.state_of("m_spot2") is HealthState.ONLINE
        assert hub.device("m_spot2").online is True
    finally:
        await tr.stop()
        await cloud.stop()
        hub.stop()
@pytest.mark.asyncio
async def test_8_lifeguard_tx_fail_and_scanner_unhealthy_never_mark_offline() -> None:
    now = [10.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        probe_max_retries=1,
        tx_fail_breaker_threshold=2,
        breaker_cooldown_s=30.0,
        retry_backoff_base_s=0.5,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot1", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("spot1", 2, 1, verified=True)
    tracker.submit_suspect_evidence("spot1", reason="set_timeout", now=now[0])

    outcome_seq = [ProbeOutcome.SCANNER_UNHEALTHY, ProbeOutcome.TX_FAILED, ProbeOutcome.TX_FAILED]
    observer = LifeguardObserver()

    async def _probe(_did: str, _timeout: float, **_kw: Any) -> tuple[ProbeOutcome, str, str, float | None]:
        return outcome_seq.pop(0), "", "gatt_proxy", None

    sched = MeshProbeScheduler(tracker, _probe, observer=observer, clock=lambda: now[0])
    for _ in range(3):
        await sched.run_once()
        now[0] += 2.0
    assert tracker.state_of("spot1") is HealthState.SUSPECT
    assert tracker.get("spot1").retry_count == 0
    assert observer.is_breaker_open(now[0]) is True
@pytest.mark.asyncio
async def test_9_generation_race_cancels_stale_probe_and_cache_replay_ignored() -> None:
    now = [50.0]
    cfg = HealthMonitorConfig(probe_max_retries=1)
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot1", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("spot1", 2, 1, verified=True)
    rec = tracker.get("spot1")
    assert rec is not None
    tracker.submit_suspect_evidence("spot1", reason="set_timeout", now=now[0])
    start_gen = rec.generation
    start_trusted = rec.last_trusted_ts

    # CACHED_OR_REPLAY must be completely ignored.
    assert tracker.record_seen("spot1", source=TrafficSource.CACHED_OR_REPLAY, now=now[0] + 1.0) is False
    assert rec.generation == start_gen
    assert rec.state is HealthState.SUSPECT

    # Delayed fresh message arrives while probe is in flight.
    tracker.record_seen("spot1", source=TrafficSource.PASSIVE_PROP_EVENT, now=now[0] + 2.0)
    assert rec.state is HealthState.ONLINE
    res = tracker.record_probe_result(
        "spot1",
        outcome=ProbeOutcome.NO_RESPONSE,
        start_generation=start_gen,
        start_trusted_ts=start_trusted,
        now=now[0] + 3.0,
    )
    assert res is None
    assert rec.state is HealthState.ONLINE
def test_10_passive_ema_isolation_adaptive_timeouts_and_unverified_command() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        min_silence_timeout_s=15.0,
        max_silence_timeout_s=180.0,
        direct_jitter_max_s=0.0,
        probe_max_retries=1,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("lamp1", PowerSource.MAINS, now=now[0])
    rec = tracker.get("lamp1")
    assert rec is not None

    # Passive beacons establish EMA = 10s.
    for _ in range(4):
        now[0] += 10.0
        tracker.record_seen("lamp1", source=TrafficSource.PASSIVE_BEACON, now=now[0])
    ema_before = rec.ema_interval
    assert ema_before is not None

    # Probe replies MUST NOT pollute passive EMA.
    now[0] += 80.0
    tracker.record_seen("lamp1", source=TrafficSource.PROBE_REPLY, now=now[0], rtt_ms=1200.0)
    assert rec.ema_interval == ema_before
    # High RTT widens probe timeout.
    assert tracker.probe_timeout_for(rec) > cfg.probe_timeout_s

    # Unverified command MUST NOT mark device offline!
    tracker.register_probe_candidate("lamp1", 3, 2, verified=False)
    unv = next(c for c in rec.probe_commands if c.siid == 3 and c.piid == 2)
    tracker.submit_suspect_evidence("lamp1", reason="set_timeout", now=now[0])
    base_silence = tracker.silence_timeout_for(rec)
    res = tracker.record_probe_result("lamp1", outcome=ProbeOutcome.NO_RESPONSE, cmd=unv, now=now[0])
    assert res is None
    assert rec.state is HealthState.SUSPECT

    # Once verified, failed probe updates packet loss rate and widens silence timeout.
    unv.verified = True
    tracker.record_probe_result("lamp1", outcome=ProbeOutcome.NO_RESPONSE, cmd=unv, now=now[0])
    assert tracker.silence_timeout_for(rec) >= base_silence
@pytest.mark.asyncio
async def test_11_multi_proxy_bearer_switch_independent_path_and_late_proxy() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_silence_timeout_s=15.0,
        probe_max_retries=2,
        retry_backoff_base_s=0.1,
        probe_min_interval_s=0.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot1", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("spot1", 2, 1, verified=True)

    tx_ready = [False]
    fresh_other = [False]
    calls: list[tuple[int, str]] = []

    async def _probe(
        _did: str,
        _timeout: float,
        *,
        attempt: int = 0,
        last_bearer: str = "",
        **_kw: Any,
    ) -> tuple[ProbeOutcome, str, str, float | None]:
        calls.append((attempt, last_bearer))
        return ProbeOutcome.NO_RESPONSE, f"px{attempt}", "gatt_proxy" if attempt == 0 else "adv_0x2a", None

    sched = MeshProbeScheduler(
        tracker,
        _probe,
        is_tx_ready=lambda: tx_ready[0],
        is_fresh_on_other_path=lambda _d: fresh_other[0],
        clock=lambda: now[0],
    )

    # Late proxy: while tx_ready=False, scheduler waits without error.
    now[0] = 20.0
    assert await sched.run_once() is False
    assert calls == []

    # Independent path fresh online rescues device without probing.
    tx_ready[0] = True
    fresh_other[0] = True
    assert await sched.run_once() is False
    assert tracker.state_of("spot1") is HealthState.ONLINE

    # When independent path is stale, retries advance attempt & pass last_bearer for switching.
    fresh_other[0] = False
    tracker.submit_suspect_evidence("spot1", reason="set_timeout", now=now[0])
    assert await sched.run_once() is True
    now[0] += 1.0
    assert await sched.run_once() is True
    assert calls == [(0, ""), (1, "gatt_proxy")]
def test_12_supply_binding_hardwired_vs_flex_and_shadow_mode() -> None:
    now = [0.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        probe_max_retries=1,
        shadow_mode=True,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("light_hw", PowerSource.MAINS, now=now[0])
    tracker.register("light_flex", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("light_hw", 2, 1, verified=True)
    tracker.register_supply_binding(
        PowerSupplyBinding("sw1", 2, ("light_hw",), SupplyBindingMode.EXPLICIT_HARDWIRED)
    )
    tracker.register_supply_binding(
        PowerSupplyBinding("sw2", 2, ("light_flex",), SupplyBindingMode.FLEX_SWITCH)
    )

    # Flex switch OFF does NOT trigger suspect.
    assert tracker.on_switch_state_change("sw2", 2, False, now=now[0]) == []
    assert tracker.state_of("light_flex") is HealthState.ONLINE

    # Hardwired switch OFF with is_flex_mode=True is ignored.
    assert tracker.on_switch_state_change("sw1", 2, False, is_flex_mode=True, now=now[0]) == []
    assert tracker.state_of("light_hw") is HealthState.ONLINE

    # Real hardwired switch OFF puts light into SUSPECT (NOT direct offline!).
    assert tracker.on_switch_state_change("sw1", 2, False, now=now[0]) == ["light_hw"]
    assert tracker.state_of("light_hw") is HealthState.SUSPECT

    # Shadow mode suppresses real offline transition while recording delta.
    res = tracker.record_probe_result("light_hw", outcome=ProbeOutcome.NO_RESPONSE, now=now[0])
    assert res is None
    assert tracker.state_of("light_hw") is HealthState.SUSPECT
    diag = tracker.diagnostics()
    assert diag["shadow_mode"] is True
    assert diag["shadow_deltas"] == 1


def test_13_offline_non_failure_probe_advances_backoff() -> None:
    now = [100.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        offline_backoff_s=180.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("spot_off", PowerSource.MAINS, now=now[0], initial_online=False)
    rec = tracker.get("spot_off")
    assert rec is not None
    rec.next_probe_at = now[0]

    assert tracker.record_probe_result("spot_off", outcome=ProbeOutcome.TX_FAILED, now=now[0]) is None
    assert rec.next_probe_at == pytest.approx(280.0)

    rec.next_probe_at = now[0]
    from unihome.transports.esphome_mesh.health import ProbeCommand

    assert (
        tracker.record_probe_result(
            "spot_off",
            outcome=ProbeOutcome.NO_RESPONSE,
            cmd=ProbeCommand(2, 1, verified=False),
            now=now[0],
        )
        is None
    )
    assert rec.next_probe_at == pytest.approx(280.0)


@pytest.mark.asyncio
async def test_14_ingest_metadata_update_marks_meta_dirty(tmp_path: Path) -> None:
    from unihome.core.bus import EventBus
    from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
    from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport

    bus = EventBus()
    state = MeshStateStore(tmp_path / "mesh_state.json", net_key=bytes([1]) * 16, app_key=bytes([2]) * 16)
    tr = EspHomeMeshTransport(bus, state)
    tr.state.register_device(
        MeshDeviceSpec(did="d1", mac="AA:BB:CC:DD:EE:01", pri_address=0x0010, model="lemesh.light.wy0c15")
    )
    tr.state._meta_dirty = False
    tr.state._dirty = False
    tr._key_provider = lambda: {
        "d1": {"mac": "AA:BB:CC:DD:EE:02", "pri_address": 0x0010, "model": "lemesh.light.wy0c15"}
    }
    assert tr._ingest_key_provider(persist=False) is True
    assert tr.state._meta_dirty is True
    assert tr.state.devices["d1"].mac == "AA:BB:CC:DD:EE:02"


async def test_stack_fresh_online_checker_suppresses_stale_mesh_probe(tmp_path: Path) -> None:
    import time as _time
    from types import SimpleNamespace

    from unihome.core.bus import EventBus
    from unihome.core.types import TransportKind
    from unihome.stack import Stack, StackParts
    from unihome.transports.esphome_mesh.state import MeshDeviceSpec, MeshStateStore
    from unihome.transports.esphome_mesh.transport import EspHomeMeshTransport

    bus = EventBus()
    state = MeshStateStore(tmp_path / "mesh_state.json", net_key=bytes([1]) * 16, app_key=bytes([2]) * 16)
    tr = EspHomeMeshTransport(bus, state)
    tr.state.register_device(
        MeshDeviceSpec(did="sw1", mac="AA:BB:CC:DD:EE:11", pri_address=0x0020, model="lemesh.switch.sw0a02")
    )

    now = _time.monotonic()
    fake_central = SimpleNamespace(
        kind=TransportKind.CENTRAL_MIPS,
        connected=True,
        _confirmed_online_dids={"sw1": now - 10.0},
    )
    stack = Stack(options={}, bus=bus, providers=SimpleNamespace(), parts=StackParts())
    stack.transports = [fake_central, tr]
    stack._wire_esphome_mesh_fresh_checker(tr)

    assert tr._fresh_online_checker is not None
    assert tr._probe_scheduler._is_fresh_on_other_path is tr._fresh_online_checker
    # Fresh within 45s -> suppressed.
    assert tr._fresh_online_checker("sw1") is True
    # Older than 45s -> probe allowed.
    fake_central._confirmed_online_dids["sw1"] = now - 60.0
    assert tr._fresh_online_checker("sw1") is False
    # Disconnected central hub -> probe allowed.
    fake_central._confirmed_online_dids["sw1"] = now - 5.0
    fake_central.connected = False
    assert tr._fresh_online_checker("sw1") is False


def test_15_unverified_command_rotation_backoff_and_silence_offline_plus_rust_engine() -> None:
    from unihome.core.native import get_native_core

    now = [100.0]
    cfg = HealthMonitorConfig(
        startup_grace_min_s=0.0,
        startup_grace_jitter_s=0.0,
        direct_jitter_max_s=0.0,
        fallback_jitter_max_s=0.0,
        fallback_silence_timeout_s=60.0,
        probe_max_retries=1,
        retry_backoff_base_s=0.6,
        offline_backoff_s=180.0,
        unverified_offline_timeout_s=300.0,
    )
    tracker = MeshHealthTracker(cfg, clock=lambda: now[0], rng=lambda: 0.0)
    tracker.register("unv_dev", PowerSource.MAINS, now=now[0])
    tracker.register_probe_candidate("unv_dev", 2, 1, verified=False)
    tracker.register_probe_candidate("unv_dev", 3, 1, verified=False)

    now[0] = 165.0
    due, off = tracker.evaluate_due(now=now[0])
    assert due == ["unv_dev"] and off == []
    c1 = tracker.select_probe_command("unv_dev")
    assert c1 is not None and (c1.siid, c1.piid) == (2, 1)
    assert tracker.record_probe_result("unv_dev", outcome=ProbeOutcome.NO_RESPONSE, cmd=c1, now=now[0]) is None

    # Candidate rotation: next probe selects untried (3, 1) instead of stuck on (2, 1)
    c2 = tracker.select_probe_command("unv_dev")
    assert c2 is not None and (c2.siid, c2.piid) == (3, 1)
    assert tracker.record_probe_result("unv_dev", outcome=ProbeOutcome.NO_RESPONSE, cmd=c2, now=now[0] + 0.6) is None
    assert tracker.state_of("unv_dev") is HealthState.SUSPECT

    # Once all unverified candidates are exhausted and total radio silence exceeds 300s -> OFFLINE
    now[0] = 405.0
    due2, off2 = tracker.evaluate_due(now=now[0])
    assert off2 == ["unv_dev"]
    assert tracker.state_of("unv_dev") is HealthState.OFFLINE
    assert tracker.get("unv_dev").offline_reason == "unverified_silence_timeout"

    # Verify standalone Rust MeshHealthEngine parity
    core = get_native_core()
    eng = core.MeshHealthEngine(probe_max_retries=1, unverified_offline_timeout_s=300.0)
    eng.register("unv_dev", "mains", 100.0, 100.0, 0.0, True)
    eng.register_probe_candidate("unv_dev", 2, 1, False)
    eng.register_probe_candidate("unv_dev", 3, 1, False)
    assert eng.evaluate_due(165.0) == (["unv_dev"], [])
    assert eng.select_probe_command("unv_dev")[:2] == (2, 1)
    assert eng.record_probe_no_response("unv_dev", 165.0, (2, 1, False)) is None
    assert eng.select_probe_command("unv_dev")[:2] == (3, 1)
    assert eng.record_probe_no_response("unv_dev", 165.6, (3, 1, False)) is None
    assert eng.evaluate_due(405.0)[1] == ["unv_dev"]
    assert eng.state_of("unv_dev") == "offline"
