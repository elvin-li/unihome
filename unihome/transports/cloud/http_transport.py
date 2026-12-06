"""CLOUD_HTTP transport: request/response fallback through the Xiaomi cloud."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_task
from unihome.net.pathlog import short_reason, warn_path
from unihome.transports._common import normalize_excluded
from unihome.transports.base import DeviceOffline, Transport, TransportError
from unihome.transports.cloud.api import CloudApi

_LOG = logging.getLogger(__name__)

T = TypeVar("T")
_EWMA = 0.2
_OUTAGE_CONSEC_FAILS = 3
_OUTAGE_WINDOW_S = 30.0
SLOW_S = 3.0   # one cloud call slower than this is logged (once per window) with what it was


class CloudHttpTransport(Transport):
    kind = TransportKind.CLOUD_HTTP

    @property
    def read_batch(self) -> int:  # type: ignore[override]
        """One cloud call carries as many keys as the API allows (a refresh is one round trip)."""
        return max(1, int(getattr(self.api, "max_batch", 100) or 100))

    def __init__(self, bus: EventBus, api: CloudApi, *, list_on_start: bool = True,
                 initial_devices: Iterable[DeviceInfo] = (), retry_delay_s: float = 5.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(bus)
        self.api = api
        self._list_on_start = list_on_start
        self._retry_delay_s = float(retry_delay_s)
        self._retry_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._clock = clock
        self._outage_reason: str | None = None
        self._sem = asyncio.Semaphore(12)
        self._consec_fail_times: list[float] = []
        self._devices: dict[str, DeviceInfo] = {
            d.did: d for d in initial_devices if getattr(d, "did", None)
        }
        reg = getattr(api, "register_device_models", None)
        if callable(reg) and self._devices:
            reg(self._devices.values())
        self._excluded: set[str] = set()

    async def start(self) -> None:
        self._stopping = False
        try:
            await self.api.open()
            if self._list_on_start:
                try:
                    await self.list_devices()
                except TransportError:
                    # Seeded devices remain reachable while background retry refreshes the live list.
                    if self._retry_task is None or self._retry_task.done():
                        self._retry_task = asyncio.create_task(self._retry_list_devices())
        except asyncio.CancelledError:
            # A cancelled start closes the HTTP session (and its pooled connection) even if stop() is never called.
            await asyncio.shield(self.stop())
            raise

    async def _retry_list_devices(self) -> None:
        backoff = Backoff(max(0.05, self._retry_delay_s), 60.0)
        while not self._stopping:
            await asyncio.sleep(backoff.next())
            if self._stopping:
                return
            try:
                await self.list_devices()
                return
            except asyncio.CancelledError:
                raise
            except TransportError:
                pass

    async def stop(self) -> None:
        self._stopping = True
        await cancel_task(self._retry_task)
        self._retry_task = None
        await self.api.close()
        self.health.connected = False
        self.health.state = "idle"

    def _log_outage(self, what: str, exc: BaseException) -> None:
        reason = short_reason(f"{type(exc).__name__}: {exc}")
        if self._outage_reason != reason:
            self._outage_reason = reason
            _LOG.warning("cloud HTTP unavailable during %s: %s", what, reason)
        else:
            _LOG.debug("cloud HTTP still unavailable during %s: %s", what, reason)

    def _clear_outage(self, what: str) -> None:
        self._consec_fail_times.clear()
        if self._outage_reason is not None:
            _LOG.info("cloud HTTP recovered during %s (previous: %s)", what, self._outage_reason)
            self._outage_reason = None

    def _record_outage_failure(self, now: float) -> bool:
        cutoff = now - _OUTAGE_WINDOW_S
        self._consec_fail_times = [ts for ts in self._consec_fail_times if ts >= cutoff]
        self._consec_fail_times.append(now)
        return self.health.connected and len(self._consec_fail_times) >= _OUTAGE_CONSEC_FAILS

    async def _timed(self, coro: Awaitable[T], what: str = "request") -> T:
        t0 = self._clock()
        try:
            async with self._sem:
                res = await coro
        except asyncio.CancelledError:
            raise
        except DeviceOffline:
            # the cloud answered; the device is offline. The path is fine: keep its health
            # (no error, no disconnect) and let the router move on.
            self._clear_outage(what)
            now = self._clock()
            self._record_rtt((now - t0) * 1000.0, alpha=_EWMA, clock=lambda: now, update_state=True)
            raise
        except TransportError as e:
            self._log_outage(what, e)
            now = self._clock()
            disc = (not self.health.connected) or self._record_outage_failure(now)
            self._record_error(e, disconnect=disc)
            if self.health.state != "error":
                self.health.state = "error"
            raise
        except Exception as e:  # unexpected: surface as TransportError for failover
            self._log_outage(what, e)
            now = self._clock()
            disc = (not self.health.connected) or self._record_outage_failure(now)
            self._record_error(type(e).__name__, disconnect=disc)
            if self.health.state != "error":
                self.health.state = "error"
            raise TransportError(f"cloud request failed: {type(e).__name__}") from e
        self._clear_outage(what)
        now = self._clock()
        # last_error stays: with 70 devices polled, the next call succeeds a moment after a
        # failure and would erase the reason before anyone saw it. A new error replaces it.
        self._record_rtt((now - t0) * 1000.0, alpha=_EWMA, clock=lambda: now, update_state=True)
        if now - t0 >= SLOW_S:
            warn_path(self.health, "slow", "SlowCall", f"{what} took {now - t0:.1f} s")
        return res

    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks."""
        self._excluded = normalize_excluded(excluded)

    async def list_devices(self) -> list[DeviceInfo]:
        devs = await self._timed(self.api.device_list(), "device list")
        self._devices = {d.did: d for d in devs}
        reg = getattr(self.api, "register_device_models", None)
        if callable(reg):
            reg(devs)
        self.bus.publish(topics.DEVICES, (self.kind, list(devs)))
        for d in devs:
            if d.online is not None:
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(d.did, d.online, self.kind, origin=self),
                )
        return devs

    def can_reach(self, did: str) -> bool:
        return did not in self._excluded and did in self._devices

    @property
    def devices(self) -> dict[str, DeviceInfo]:
        return dict(self._devices)

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not keys:
            return []
        reg = getattr(self.api, "register_device_models", None)
        if callable(reg) and self._devices:
            known = getattr(self.api, "_did_models", None)
            missing = [
                self._devices[k.did]
                for k in keys
                if k.did.startswith("lumi.")
                and k.siid == 2
                and k.piid == 1
                and k.did in self._devices
                and (not known or k.did not in known)
            ]
            if missing:
                reg(missing)
        return await self._timed(self.api.prop_get(keys, self.kind), f"read of {len(keys)} props")

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        return await self._timed(self.api.prop_set(values, self.kind), f"write of {len(values)} props")

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        return await self._timed(self.api.action(call), "action")
