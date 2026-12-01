"""Per-path circuit breaker with half-open probing."""
from __future__ import annotations

import enum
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

    __slots__ = ("failures", "cooldown", "max_cooldown", "_clock", "_state",
                 "_consecutive", "_opened_at", "_cur_cooldown", "_probe_in_flight",
                 "trips")

    def __init__(self, failures: int, cooldown: float, max_cooldown: float,
                 clock: Callable[[], float]) -> None:
        self.failures = max(1, failures)
        self.cooldown = cooldown
        self.max_cooldown = max(cooldown, max_cooldown)
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._opened_at = 0.0
        self._cur_cooldown = cooldown
        self._probe_in_flight = False
        self.trips = 0

    @property
    def state(self) -> BreakerState:
        if self._state is BreakerState.OPEN and self._clock() - self._opened_at >= self._cur_cooldown:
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

    @property
    def consecutive_failures(self) -> int:
        """Failures since the last success (0 = the last verdict was a success)."""
        return self._consecutive

    def release(self) -> None:
        """Attempt ended without a verdict (cancelled, NotSupported)."""
        self._probe_in_flight = False

    def record_success(self) -> None:
        self._state = BreakerState.CLOSED
        self._consecutive = 0
        self._cur_cooldown = self.cooldown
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
        """Push signal says the path is down (e.g. availability=False)."""
        if self._state is not BreakerState.OPEN:
            self._cur_cooldown = self.cooldown
            self._trip()

    def _trip(self) -> None:
        self._state = BreakerState.OPEN
        self._opened_at = self._clock()
        self._consecutive = 0
        self.trips += 1
