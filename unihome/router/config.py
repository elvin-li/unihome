"""Tunables for the transport router."""
from __future__ import annotations

from dataclasses import dataclass, field

from unihome.core.types import DEFAULT_PRIORITY, TransportKind

K = TransportKind

#: Lowest adaptive read timeout per path kind (s). Local MQTT paths answer from a cache or
#: one hop away; miio and the central hub go to the device and may retry once inside the
#: transport; cloud is a WAN round trip. A path never times out a read below its floor.
DEFAULT_TIMEOUT_FLOOR: dict[TransportKind, float] = {
    K.XIAOMIHUB: 0.75,
    K.GATEWAY_ROOT: 0.75,
    K.CENTRAL_MIPS: 1.0,
    K.ESPHOME_MESH: 1.5,
    K.MIIO_LAN: 1.0,
    K.BLE: 0.5,
    K.CLOUD_MQTT: 2.0,
    K.CLOUD_HTTP: 2.0,
}
_CLOUD_HTTP = K.CLOUD_HTTP
_CLOUD_MQTT = K.CLOUD_MQTT
_CLOUD = frozenset({_CLOUD_HTTP, _CLOUD_MQTT})


@dataclass(slots=True)
class RouterConfig:
    # ordering
    priority: dict[TransportKind, int] = field(default_factory=lambda: dict(DEFAULT_PRIORITY))
    # per-instance override by router name ("gateway_root#2"); wins over ``priority``
    transport_priority: dict[str, int] = field(default_factory=dict)
    # lower-priority path wins only if > ratio x faster (never promotes cloud over healthy local)
    faster_ratio: float = 2.0
    min_samples: int = 3                # samples before a path's own latency is trusted

    # demotion: a path whose recent attempts for (device, op) fail this often goes after
    # the paths that work, until its failures age out of ``failure_memory`` seconds
    demote_fail_rate: float = 0.3
    demote_min_attempts: int = 5
    failure_memory: float = 60.0

    # push: reads go first to healthy local paths that pushed state for the device within
    # push_fresh_s, since their cache is current and a read there costs no device traffic
    # (cloud push never overtakes a healthy local path)
    prefer_push_reads: bool = True
    push_fresh_s: float = 600.0
    event_dup_window: float = 2.0       # same event from two paths within this = one event

    # A push-only local cache (xiaomihub) answers -4001 for props that never pushed. The read
    # then falls through to the other paths, cloud last. For a device a local path reaches,
    # that cloud call is made at most once per this many seconds (0 = every time), so
    # a refresh of a device the home already serves locally does not become a cloud call.
    cloud_miss_gap_s: float = 300.0

    # exploration: a read path that is never first is never measured. Every
    # ``explore_every``-th read of a device goes first to the next local, healthy path whose
    # read latency for the device is unmeasured or older than ``explore_stale_s`` (normal
    # failover order behind it). 0 disables.
    explore_every: int = 16
    explore_stale_s: float = 300.0
    # skip exploration probes when the primary path is already a healthy local push path
    # whose measured read p50 is at or below this threshold (ms); 0 disables skipping.
    explore_skip_push_p50_ms: float = 15.0

    # per-attempt timeout (seconds); None disables. Per-kind overrides win. This is the cap
    # for every op and the only timeout for writes, actions and the last path of a read.
    attempt_timeout: float | None = 10.0
    attempt_timeout_by_kind: dict[TransportKind, float] = field(default_factory=dict)

    # adaptive read timeout: when another path is left to try, a read gives up on a path
    # after max(floor, timeout_p99_mult x its measured read p99), capped by the timeout
    # above.
    adaptive_read_timeout: bool = True
    # adaptive write timeout: the same for ``set_props`` (never actions), from the path's
    # measured *write* p99 (per device, else per path) with at least ``write_timeout_floor``.
    # A write cut short can still land after the next one, so after a cut the router keeps
    # later writes for that device off the cut path and re-sends the newest values once
    # the cut path's cap window has passed (see ``TransportRouter`` "ordering guard").
    adaptive_write_timeout: bool = True
    write_timeout_floor: float = 1.5
    # stall signal: a path goes last for a device whose own attempt on it is stuck past the
    # adaptive timeout, and for every device once this many devices that were healthy on it
    # are stuck (a hung hub). One quiet device on a direct LAN path never pushes it back.
    stall_min_devices: int = 2
    timeout_p99_mult: float = 4.0
    timeout_min_samples: int = 20
    timeout_floor_by_kind: dict[TransportKind, float] = field(
        default_factory=lambda: dict(DEFAULT_TIMEOUT_FLOOR))
    # per-instance floor by router name ("miio_lan#2" for an Aqara LAN hub); wins over kind
    timeout_floor_by_name: dict[str, float] = field(default_factory=dict)

    # hedged reads: when the first path has not answered after its measured read p95,
    # the next path is asked too and the first answer wins. Never for writes or actions.
    hedge_reads: bool = True
    hedge_to_cloud: bool = False        # hedging into a cloud path spends cloud quota
    # hedge only paths with a slow tail: once ``timeout_min_samples`` reads are measured, a
    # path whose read p99 <= hedge_tail_ratio x p50, or p99 <= its hedge delay, is read
    # inline without a hedge timer
    # (the adaptive timeout still covers a stall). 0 = always hedge.
    hedge_tail_ratio: float = 4.0
    hedge_default_delay: float = 0.050  # used before p95 is known
    hedge_min_delay: float = 0.005
    hedge_max_delay: float = 1.0

    # circuit breaker, per (stats_name, did) and transport-level burst breaker
    breaker_failures: int = 3           # consecutive failures that open the circuit
    breaker_cooldown: float = 5.0       # first open period (s)
    breaker_max_cooldown: float = 60.0  # cap after repeated failed probes
    breaker_jitter: float | None = None # +/- fraction jitter on cooldown (None = 0.25 with monotonic clock)
    transport_breaker_failures: int = 6 # consecutive failures across devices that trip transport burst breaker
    rtt_stale_s: float = 300.0          # max age of transport health RTT before router ignores it

    # write coalescing / read & write de-dup
    coalesce_window: float = 0.005      # timer mode only: merge set_props within 5 ms
    # leading edge (default): send the first write at once; writes that arrive while it is
    # in flight are merged and sent as the next write. False: wait coalesce_window first.
    coalesce_leading_edge: bool = True
    dedup_reads: bool = True
    dedup_writes: bool = True           # coalesce identical in-flight writes to the same device
    # optional confirmed-state same-value no-op guard (seconds); 0.0 disables.
    write_noop_window: float = 0.0

    latency_window: int = 512           # samples kept per path
    max_tracked_devices: int = 8192     # bound per-device tracking dicts across device churn (0 = unlimited)

    def timeout_for(self, kind: TransportKind) -> float | None:
        return self.attempt_timeout_by_kind.get(kind, self.attempt_timeout)

    def timeout_floor(self, kind: TransportKind, name: str = "") -> float:
        f = self.timeout_floor_by_name.get(name)
        if f is not None:
            return f
        return self.timeout_floor_by_kind.get(kind, 1.0)


def is_cloud(kind: TransportKind) -> bool:
    return kind is _CLOUD_HTTP or kind is _CLOUD_MQTT or (type(kind) is not K and kind in _CLOUD)
