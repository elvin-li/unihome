"""Per-path circuit breaker with half-open probing and jittered cooldown."""
from __future__ import annotations

import enum
import math
import random
import time
from collections.abc import Callable

from unihome.core.native import get_native_core

_NATIVE_BREAKER_CLS = getattr(get_native_core(), "NativeCircuitBreaker", None)


class BreakerState(enum.StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


_STATE_BY_NAME: dict[str, BreakerState] = {
    "closed": BreakerState.CLOSED,
    "open": BreakerState.OPEN,
    "half_open": BreakerState.HALF_OPEN,
}


class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (cooldown) -> half_open.

    In half_open exactly one probe may be in flight. Probe success closes the
    circuit; probe failure re-opens it with a doubled cooldown (capped).
    """

    __slots__ = ("_clock", "_core", "_rng")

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
        if isinstance(failures, bool):
            raise TypeError("failures must be an int, not bool")
        if isinstance(cooldown, bool) or not math.isfinite(float(cooldown)) or float(cooldown) < 0.0:
            raise ValueError(f"cooldown must be finite and >= 0, got {cooldown!r}")
        if isinstance(max_cooldown, bool) or not math.isfinite(float(max_cooldown)) or float(max_cooldown) < 0.0:
            raise ValueError(f"max_cooldown must be finite and >= 0, got {max_cooldown!r}")
        cd = float(cooldown)
        mcd = float(max_cooldown)
        if jitter is None:
            resolved_jitter = 0.25 if clock is time.monotonic else 0.0
        else:
            if isinstance(jitter, bool) or not math.isfinite(float(jitter)):
                raise ValueError(f"jitter must be finite, got {jitter!r}")
            resolved_jitter = max(0.0, min(0.95, float(jitter)))
        self._clock = clock
        self._rng = rng
        self._core = _NATIVE_BREAKER_CLS(
            max(1, int(failures)),
            cd,
            max(cd, mcd),
            resolved_jitter,
        )

    @property
    def failures(self) -> int:
        return int(self._core.failures)

    @failures.setter
    def failures(self, v: int) -> None:
        if isinstance(v, bool):
            raise TypeError("failures must be an int, not bool")
        self._core.failures = max(1, int(v))

    @property
    def cooldown(self) -> float:
        return float(self._core.cooldown)

    @cooldown.setter
    def cooldown(self, v: float) -> None:
        if isinstance(v, bool) or not math.isfinite(float(v)) or float(v) < 0.0:
            raise ValueError(f"cooldown must be finite and >= 0, got {v!r}")
        self._core.cooldown = float(v)

    @property
    def max_cooldown(self) -> float:
        return float(self._core.max_cooldown)

    @max_cooldown.setter
    def max_cooldown(self, v: float) -> None:
        if isinstance(v, bool) or not math.isfinite(float(v)) or float(v) < 0.0:
            raise ValueError(f"max_cooldown must be finite and >= 0, got {v!r}")
        self._core.max_cooldown = float(v)

    @property
    def jitter(self) -> float:
        return float(self._core.jitter)

    @jitter.setter
    def jitter(self, v: float) -> None:
        if isinstance(v, bool) or not math.isfinite(float(v)):
            raise ValueError(f"jitter must be finite, got {v!r}")
        self._core.jitter = min(max(float(v), 0.0), 0.95)

    @property
    def trips(self) -> int:
        return int(self._core.trips)

    @trips.setter
    def trips(self, v: int) -> None:
        self._core.trips = max(0, int(v))

    @property
    def _cur_cooldown(self) -> float:
        return float(self._core.cur_cooldown)

    @_cur_cooldown.setter
    def _cur_cooldown(self, v: float) -> None:
        self._core.cur_cooldown = float(v)

    @property
    def _open_wait(self) -> float:
        return float(self._core.open_wait)

    @_open_wait.setter
    def _open_wait(self, v: float) -> None:
        self._core.open_wait = float(v)

    @property
    def _opened_at(self) -> float:
        return float(self._core.opened_at)

    @_opened_at.setter
    def _opened_at(self, v: float) -> None:
        self._core.opened_at = float(v)

    @property
    def _probe_in_flight(self) -> bool:
        return bool(self._core.probe_in_flight)

    @_probe_in_flight.setter
    def _probe_in_flight(self, v: bool) -> None:
        self._core.probe_in_flight = bool(v)

    @property
    def _consecutive(self) -> int:
        return int(self._core.consecutive_failures())

    @_consecutive.setter
    def _consecutive(self, v: int) -> None:
        self._core.set_consecutive(max(0, int(v)))

    @property
    def _state(self) -> BreakerState:
        return _STATE_BY_NAME[self._core.peek_raw_state()]

    @_state.setter
    def _state(self, v: BreakerState | str) -> None:
        self._core.set_raw_state(str(v.value if isinstance(v, BreakerState) else v))

    @property
    def state(self) -> BreakerState:
        return _STATE_BY_NAME[self._core.state_at(float(self._clock()))]

    @property
    def healthy(self) -> bool:
        return bool(self._core.healthy(float(self._clock())))

    def acquire(self) -> bool:
        """True if a request may use this path now. Must be paired with
        record_success / record_failure / release."""
        return bool(self._core.acquire_slot(float(self._clock()))[0])

    def acquire_slot(self) -> tuple[bool, bool]:
        """Acquire a request slot, returning ``(acquired, is_probe)``."""
        return self._core.acquire_slot(float(self._clock()))

    @property
    def consecutive_failures(self) -> int:
        """Failures since the last success (0 = the last verdict was a success)."""
        return int(self._core.consecutive_failures())

    def release(self, is_probe: bool = True) -> None:
        """Attempt ended without a verdict (cancelled, NotSupported)."""
        self._core.release(bool(is_probe))

    def record_success(self) -> None:
        self._core.record_success()

    def record_failure(self) -> None:
        now = float(self._clock())
        r = float(self._rng()) if self._core.needs_rng_on_failure(now) else 0.5
        self._core.record_failure(now, r)

    def force_open(self) -> None:
        """Push signal says the path is down (e.g. availability=False); preserves escalated cooldown."""
        now = float(self._clock())
        if self._core.state_at(now) != "open":
            r = float(self._rng()) if self._core.jitter > 0.0 else 0.5
            self._core.force_open(now, r)
