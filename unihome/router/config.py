"""Tunables for the transport router."""
from __future__ import annotations

from dataclasses import dataclass, field

from unihome.core.types import DEFAULT_PRIORITY, TransportKind


@dataclass(slots=True)
class RouterConfig:
    # ordering
    priority: dict[TransportKind, int] = field(default_factory=lambda: dict(DEFAULT_PRIORITY))
    # per-instance override by router name ("gateway_root#2"); wins over ``priority``
    transport_priority: dict[str, int] = field(default_factory=dict)
    faster_ratio: float = 2.0           # lower-priority path wins only if > ratio x faster
    min_samples: int = 3                # samples before a path's own latency is trusted

    # demotion: a path whose recent attempts for (device, op) fail this often goes after
    # the paths that work, until its failures age out of ``failure_memory`` seconds
    demote_fail_rate: float = 0.3
    demote_min_attempts: int = 5
    failure_memory: float = 60.0

    # push: reads go first to paths that pushed state for the device within push_fresh_s,
    # since their cache is current and a read there costs no device traffic
    prefer_push_reads: bool = True
    push_fresh_s: float = 600.0
    event_dup_window: float = 2.0       # same event from two paths within this = one event

    # per-attempt timeout (seconds); None disables. Per-kind overrides win.
    attempt_timeout: float | None = 10.0
    attempt_timeout_by_kind: dict[TransportKind, float] = field(default_factory=dict)

    # hedged reads
    hedge_reads: bool = False
    hedge_default_delay: float = 0.050  # used before p95 is known
    hedge_min_delay: float = 0.005
    hedge_max_delay: float = 1.0

    # circuit breaker, per (transport kind, did)
    breaker_failures: int = 3           # consecutive failures that open the circuit
    breaker_cooldown: float = 5.0       # first open period (s)
    breaker_max_cooldown: float = 60.0  # cap after repeated failed probes

    # write coalescing / read de-dup
    coalesce_window: float = 0.005      # timer mode only: merge set_props within 5 ms
    # leading edge (default): send the first write at once; writes that arrive while it is
    # in flight are merged and sent as the next write. False: wait coalesce_window first.
    coalesce_leading_edge: bool = True
    dedup_reads: bool = True

    # failover of call_action after a timeout is ambiguous (the action may have run)
    failover_actions_on_timeout: bool = False

    latency_window: int = 512           # samples kept per path

    def timeout_for(self, kind: TransportKind) -> float | None:
        return self.attempt_timeout_by_kind.get(kind, self.attempt_timeout)
