"""Per-path circuit breaker with half-open probing and jittered cooldown."""
from __future__ import annotations

import enum
import random
import time
from collections.abc import Callable


class BreakerState(str, enum.Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (cooldown) -> half_open.

    In half_open exactly one probe may be in flight. Probe success closes the
    circuit; probe failure re-opens it with a doubled cooldown (capped).
    """

    __slots__ = (
        "_clock",
        "_consecutive",
        "_cur_cooldown",
        "_open_wait",
        "_opened_at",
        "_probe_in_flight",
        "_rng",
        "_state",
        "cooldown",
        "failures",
        "jitter",
        "max_cooldown",
        "trips",
    )

    def __init__(
        self,
        failures: int,
        cooldown: float,
        max_cooldown: float,
        clock: Callable[[], float],
        *,
        jitter: float | None = None,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.failures = max(1, failures)
        self.cooldown = cooldown
        self.max_cooldown = max(cooldown, max_cooldown)
        self.jitter = (
            (0.25 if clock is time.monotonic else 0.0)
            if jitter is None
            else max(0.0, min(0.95, float(jitter)))
        )
        self._rng = rng
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._opened_at = 0.0
        self._cur_cooldown = cooldown
        self._open_wait = float(cooldown)
        self._probe_in_flight = False
        self.trips = 0

    @property
    def state(self) -> BreakerState:
        if self._state is BreakerState.OPEN and self._clock() - self._opened_at >= self._open_wait:
            self._state = BreakerState.HALF_OPEN
            self._probe_in_flight = False
        return self._state

    @property
    def healthy(self) -> bool:
        return self.state is BreakerState.CLOSED

    def acquire(self) -> bool:
        """True if a request may use this path now. Must be paired with
        record_success / record_failure / release."""
        st = self.state
        if st is BreakerState.CLOSED:
            return True
        if st is BreakerState.HALF_OPEN and not self._probe_in_flight:
            self._probe_in_flight = True
            return True
        return False

    def acquire_slot(self) -> tuple[bool, bool]:
        """Acquire a request slot, returning ``(acquired, is_probe)``."""
        st = self.state
        if st is BreakerState.CLOSED:
            return True, False
        if st is BreakerState.HALF_OPEN and not self._probe_in_flight:
            self._probe_in_flight = True
            return True, True
        return False, False

    @property
    def consecutive_failures(self) -> int:
        """Failures since the last success (0 = the last verdict was a success)."""
        return self._consecutive

    def release(self, is_probe: bool = True) -> None:
        """Attempt ended without a verdict (cancelled, NotSupported)."""
        if is_probe:
            self._probe_in_flight = False

    def record_success(self) -> None:
        if (
            self._state is BreakerState.CLOSED
            and self._consecutive == 0
            and not self._probe_in_flight
        ):
            return
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._cur_cooldown = self.cooldown
        self._open_wait = float(self.cooldown)
        self._probe_in_flight = False

    def record_failure(self) -> None:
        st = self.state
        self._probe_in_flight = False
        if st is BreakerState.HALF_OPEN:
            self._cur_cooldown = min(self._cur_cooldown * 2, self.max_cooldown)
            self._trip()
            return
        if st is BreakerState.OPEN:
            return
        self._consecutive += 1
        if self._consecutive >= self.failures:
            self._cur_cooldown = self.cooldown
            self._trip()

    def force_open(self) -> None:
        """Push signal says the path is down (e.g. availability=False); preserves escalated cooldown."""
        if self._state is not BreakerState.OPEN:
            self._probe_in_flight = False
            self._trip()

    def _trip(self) -> None:
        self._state = BreakerState.OPEN
        self._opened_at = self._clock()
        self._consecutive = 0
        self.trips += 1
        if self.jitter > 0.0:
            factor = 1.0 + (2.0 * self._rng() - 1.0) * self.jitter
            self._open_wait = max(0.01, self._cur_cooldown * factor)
        else:
            self._open_wait = float(self._cur_cooldown)
