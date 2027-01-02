"""CLOUD_HTTP transport: request/response fallback through the Xiaomi cloud."""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import math
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.device_classify import is_sleepy_device_info
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_tasks, clamp_rtt_spike, finish_cleanup
from unihome.net.pathlog import short_reason, warn_path
from unihome.transports._common import normalize_excluded
from unihome.transports.base import DEVICE_OFFLINE_CODES, DeviceOffline, Transport, TransportError
from unihome.transports.cloud.api import CloudApi

_LOG = logging.getLogger(__name__)

T = TypeVar("T")
_EWMA = 0.2
_OUTAGE_CONSEC_FAILS = 3
_OUTAGE_WINDOW_S = 30.0
_CONFIRMED_ONLINE_TTL_S = 1800.0
SLOW_S = 3.0   # one cloud call slower than this is logged (once per window) with what it was

_STATELESS_BLT_MODEL_TOKENS: tuple[str, ...] = (
    ".remote.",
    ".button.",
    ".knob.",
    ".sensor_occupy.",
    ".sensor_motion.",
    ".motion.",
    ".lock.",
    ".ks1bp",
)
_STATELESS_BLT_URN_TOKENS: tuple[str, ...] = (
    ":occupancy-sensor:",
    ":motion-sensor:",
    ":remote-control:",
    ":switch-sensor:",
    ":lock:",
)


def _is_stateless_event_or_presence_blt(dev: DeviceInfo) -> bool:
    """Return True for quiet event/presence BLE ``blt.*`` models whose cloud ``isOnline`` is unreliable."""
    if not dev.did.startswith("blt."):
        return False
    m = str(dev.model or "").strip().lower()
    if any(tok in m for tok in _STATELESS_BLT_MODEL_TOKENS):
        return True
    u = str(dev.urn or "").strip().lower()
    return any(tok in u for tok in _STATELESS_BLT_URN_TOKENS)


class CloudHttpTransport(Transport):
    kind = TransportKind.CLOUD_HTTP
    multi_device_batch = True

    @property
    def read_batch(self) -> int:  # type: ignore[override]
        """One cloud call carries as many keys as the API allows (a refresh is one round trip)."""
        return max(1, int(getattr(self.api, "max_batch", 100) or 100))

    def __init__(self, bus: EventBus, api: CloudApi, *, list_on_start: bool = True,
                 initial_devices: Iterable[DeviceInfo] = (), retry_delay_s: float = 5.0,
                 refresh_interval_s: float = 300.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(bus)
        self.api = api
        self._list_on_start = list_on_start
        rd = 5.0 if isinstance(retry_delay_s, bool) else float(retry_delay_s)
        ri = 300.0 if isinstance(refresh_interval_s, bool) else float(refresh_interval_s)
        self._retry_delay_s = rd if math.isfinite(rd) and rd >= 0.0 else 5.0
        self._refresh_interval_s = ri if math.isfinite(ri) and ri >= 0.0 else 300.0
        self._retry_task: asyncio.Task[None] | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._clock = clock
        self._outage_reason: str | None = None
        self._sem = asyncio.Semaphore(12)
        self._consec_fail_times: list[float] = []
        self._devices: dict[str, DeviceInfo] = {
            d.did: d for d in initial_devices if getattr(d, "did", None)
        }
        self._seeded_dids: set[str] = set(self._devices)
        self._confirmed_online_dids: dict[str, float] = {}
        reg = getattr(api, "register_device_models", None)
        self._models_registered = False
        if callable(reg) and self._devices:
            reg(self._devices.values())
            self._models_registered = True
        self._excluded: set[str] = set()
        self._http_rtt_samples: int = 0
        self._rtt_spike_pending: bool = False
        if isinstance(api, CloudApi) or hasattr(api, "on_http_rtt"):
            with contextlib.suppress(AttributeError, TypeError):
                api.on_http_rtt = self._on_http_rtt

    def _record_cloud_rtt(self, rtt_ms: float, *, clock: Callable[[], float]) -> None:
        sample, self._rtt_spike_pending = clamp_rtt_spike(
            self.health.rtt_ms_ewma,
            rtt_ms,
            self._rtt_spike_pending,
            trigger_mult=5.0,
            trigger_floor_ms=250.0,
            cap_mult=2.5,
            cap_floor_ms=150.0,
        )
        self._record_rtt(sample, alpha=_EWMA, clock=clock, update_state=True)

    def _on_http_rtt(self, rtt_ms: float) -> None:
        self._http_rtt_samples += 1
        self._record_cloud_rtt(rtt_ms, clock=self._clock)

    async def start(self) -> None:
        self._stopping = False
        try:
            await self.api.open()
            if self._stopping:
                return
            if self._list_on_start:
                try:
                    await self.list_devices()
                except TransportError:
                    # Seeded devices remain reachable while background retry refreshes the live list.
                    if not self._stopping and (self._retry_task is None or self._retry_task.done()):
                        self._retry_task = asyncio.create_task(self._retry_list_devices())
                if self._stopping:
                    return
                if self._refresh_interval_s > 0 and (self._refresh_task is None or self._refresh_task.done()):
                    self._refresh_task = asyncio.create_task(self._periodic_refresh_devices())
        except asyncio.CancelledError:
            # A cancelled start closes the HTTP session (and its pooled connection) even if stop() is never called.
            await asyncio.shield(self.stop())
            raise

    async def _periodic_refresh_devices(self) -> None:
        import random

        while not self._stopping:
            delay = (
                self._refresh_interval_s * random.uniform(0.85, 1.15)
                if self._refresh_interval_s >= 10.0
                else self._refresh_interval_s
            )
            await asyncio.sleep(delay)
            if self._stopping:
                return
            try:
                await self.list_devices()
            except asyncio.CancelledError:
                raise
            except TransportError:
                pass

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
        await finish_cleanup(self._stop_impl())

    async def _stop_impl(self) -> None:
        retry_task = self._retry_task
        refresh_task = self._refresh_task
        try:
            await cancel_tasks((retry_task, refresh_task), exclude_current=True)
        finally:
            if self._retry_task is retry_task:
                self._retry_task = None
            if self._refresh_task is refresh_task:
                self._refresh_task = None
            self._rtt_spike_pending = False
            try:
                close_fn = getattr(self.api, "close", None)
                if callable(close_fn):
                    await close_fn()
            finally:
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
            _LOG.info("cloud HTTP recovered during %s (last error: %s)", what, self._outage_reason)
            self._outage_reason = None

    def _record_outage_failure(self, now: float) -> bool:
        cutoff = now - _OUTAGE_WINDOW_S
        self._consec_fail_times = [ts for ts in self._consec_fail_times if ts >= cutoff]
        self._consec_fail_times.append(now)
        return self.health.connected and len(self._consec_fail_times) >= _OUTAGE_CONSEC_FAILS

    def _record_call_failure(self, what: str, exc: BaseException, recorded: Any) -> None:
        self._log_outage(what, exc)
        now = self._clock()
        disc = (not self.health.connected) or self._record_outage_failure(now)
        self._record_error(recorded, disconnect=disc)
        if self.health.state != "error":
            self.health.state = "error"

    async def _timed(
        self,
        target: Callable[[], Awaitable[T]] | Awaitable[T],
        what: str = "request",
    ) -> T:
        try:
            async with self._sem:
                before_samples = self._http_rtt_samples
                before_observed = int(getattr(self.api, "_http_rtt_observed", 0))
                coro = target() if callable(target) else target
                t0 = self._clock()
                try:
                    res = await coro
                except asyncio.CancelledError:
                    raise
                except DeviceOffline:
                    # The cloud answered that the device is offline, so the transport path stays healthy.
                    self._clear_outage(what)
                    now = self._clock()
                    self.health.connected = True
                    self.health.state = "connected"
                    self.health.last_ok = now
                    raise
                except TransportError as e:
                    self._record_call_failure(what, e, e)
                    raise
                except Exception as e:  # unexpected: surface as TransportError for failover
                    self._record_call_failure(what, e, type(e).__name__)
                    raise TransportError(f"cloud request failed: {type(e).__name__}") from e
                self._clear_outage(what)
                now = self._clock()
                # last_error stays: with 70 devices polled, the next call succeeds a moment after a
                # failure and would erase the reason before anyone saw it. A new error replaces it.
                observed = int(getattr(self.api, "_http_rtt_observed", 0))
                has_offline_prop = isinstance(res, list) and any(
                    getattr(pv, "code", 0) in DEVICE_OFFLINE_CODES for pv in res
                )
                if (
                    self._http_rtt_samples == before_samples
                    and observed == before_observed
                    and not has_offline_prop
                ):
                    self._record_cloud_rtt((now - t0) * 1000.0, clock=lambda: now)
                else:
                    self.health.connected = True
                    self.health.state = "connected"
                    self.health.last_ok = now
                if now - t0 >= SLOW_S:
                    warn_path(self.health, "slow", "SlowCall", f"{what} took {now - t0:.1f} s")
                return res
        except BaseException:
            if not callable(target) and asyncio.iscoroutine(target):
                target.close()
            raise

    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks."""
        self._excluded = normalize_excluded(excluded)

    def sync_account_devices(self, devices: Iterable[DeviceInfo]) -> None:
        """Reconcile cached cloud device inventory against a non-empty account snapshot."""
        incoming = [d for d in devices if getattr(d, "did", None)]
        if not incoming:
            return
        new_dids = {d.did for d in incoming}
        for stale_did in list(self._devices):
            if stale_did not in new_dids:
                self._devices.pop(stale_did, None)
                self._confirmed_online_dids.pop(stale_did, None)
        self._seeded_dids = set(new_dids)
        added: list[DeviceInfo] = []
        for d in incoming:
            if d.did not in self._devices:
                self._devices[d.did] = d
                added.append(d)
        reg = getattr(self.api, "register_device_models", None)
        if callable(reg) and incoming:
            reg(incoming)
            self._models_registered = True
        if added and not self._stopping:
            self.bus.publish(topics.DEVICES, topics.DevicesEvent(self.kind, list(self._devices.values()), origin=self))

    async def list_devices(self) -> list[DeviceInfo]:
        async def _fetch_devices() -> list[DeviceInfo]:
            res = await self.api.device_list()
            if res is None:
                raise TransportError("device list: empty result (null)")
            return res

        devs = await self._timed(_fetch_devices, "device list")
        present_dids = {d.did for d in devs}
        seeded_dids = getattr(self, "_seeded_dids", None)
        if seeded_dids:
            missing_seeded = [
                d for d in seeded_dids
                if d not in present_dids and d not in self._excluded
            ]
            by_dids = getattr(self.api, "devices_by_dids", None)
            if missing_seeded and callable(by_dids):
                try:
                    extra_devs = await self._timed(lambda: by_dids(missing_seeded), "home device list")
                except TransportError:
                    extra_devs = [self._devices[d] for d in missing_seeded if d in self._devices]
                else:
                    found_extra = {d.did for d in (extra_devs or ())}
                    for gone_did in missing_seeded:
                        if gone_did not in found_extra:
                            seeded_dids.discard(gone_did)
                if extra_devs:
                    devs = [*devs, *(d for d in extra_devs if d.did not in present_dids)]
        for d in devs:
            if d.online is False and _is_stateless_event_or_presence_blt(d):
                d.online = True
        prev_devices = self._devices
        new_devices = {d.did: d for d in devs}
        kept: list[DeviceInfo] = []
        if getattr(self.api, "last_device_list_complete", True) is False:
            # Some shared-home pages failed: a device missing from this list may still
            # exist, so keep the previous entry and do not report it offline.
            kept = [d for did, d in prev_devices.items() if did not in new_devices]
            if kept:
                new_devices.update((d.did, d) for d in kept)
                devs = [*devs, *kept]
        self._devices = new_devices
        reg = getattr(self.api, "register_device_models", None)
        if callable(reg):
            reg(devs)
            self._models_registered = True
        self.bus.publish(topics.DEVICES, topics.DevicesEvent(self.kind, devs, origin=self))
        for d in devs[: len(devs) - len(kept)]:
            if d.online is False:
                self._confirmed_online_dids.pop(d.did, None)
            if d.online is not None:
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(d.did, d.online, self.kind, origin=self),
                )
        for did in prev_devices:
            if did not in new_devices:
                self._confirmed_online_dids.pop(did, None)
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(did, False, self.kind, origin=self),
                )
        return devs

    def is_device_confirmed_online(self, did: str) -> bool:
        ts = self._confirmed_online_dids.get(did)
        return ts is not None and (self._clock() - ts) < _CONFIRMED_ONLINE_TTL_S

    async def probe_device_live(self, did: str, key: PropKey) -> bool | None:
        """Issue a strict live ``datasource=1`` probe for *did* with no cache fallback."""
        if self._stopping or not self.health.connected or did in self._excluded:
            return None
        dev = self._devices.get(did)
        if dev is None:
            return None
        if not self._models_registered and self._devices:
            reg = getattr(self.api, "register_device_models", None)
            if callable(reg):
                reg(self._devices.values())
            self._models_registered = True
        try:
            prop_get = getattr(self.api, "prop_get", None)
        except AttributeError:
            return None
        if not callable(prop_get):
            return None
        use_strict_kw = False
        try:
            params = inspect.signature(prop_get).parameters
            use_strict_kw = "allow_cache_fallback" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            use_strict_kw = False

        def _invoke() -> Awaitable[list[PropValue]]:
            if use_strict_kw:
                return prop_get([key], self.kind, datasource=1, allow_cache_fallback=False)
            return prop_get([key], self.kind)

        try:
            res = await self._timed(_invoke, f"live probe {did}")
        except DeviceOffline:
            self._confirmed_online_dids.pop(did, None)
            if dev.online is not False:
                dev.online = False
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(did, False, self.kind, origin=self),
                )
            return False
        except (TransportError, AttributeError, TimeoutError, OSError):
            return None
        codes = [
            int(getattr(pv, "code", 0) or 0)
            for pv in (res or ())
            if pv.key.did == did
        ]
        if any(c == 0 for c in codes):
            was_confirmed = self.is_device_confirmed_online(did)
            self._confirmed_online_dids[did] = self._clock()
            if dev.online is False or not was_confirmed:
                dev.online = True
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(did, True, self.kind, origin=self),
                )
            return True
        if codes and all(c in DEVICE_OFFLINE_CODES for c in codes):
            self._confirmed_online_dids.pop(did, None)
            if dev.online is not False:
                dev.online = False
                self.bus.publish(
                    topics.AVAILABILITY,
                    topics.AvailEvent(did, False, self.kind, origin=self),
                )
            return False
        return None

    def can_reach(self, did: str) -> bool:
        return did not in self._excluded and did in self._devices

    @property
    def devices(self) -> dict[str, DeviceInfo]:
        return dict(self._devices)

    def _sync_avail_from_results(self, results: list[PropValue], *, allow_online: bool = False) -> None:
        by_did: dict[str, list[int]] = {}
        for pv in results:
            did = pv.key.did
            if not did or did in self._excluded:
                continue
            by_did.setdefault(did, []).append(int(getattr(pv, "code", 0) or 0))
        for did, codes in by_did.items():
            dev = self._devices.get(did)
            if dev is None:
                continue
            if codes and all(c in DEVICE_OFFLINE_CODES for c in codes):
                if not allow_online and is_sleepy_device_info(dev):
                    continue
                self._confirmed_online_dids.pop(did, None)
                if dev.online is not False:
                    dev.online = False
                    self.bus.publish(
                        topics.AVAILABILITY,
                        topics.AvailEvent(did, False, self.kind, origin=self),
                    )
            elif allow_online and any(c == 0 for c in codes):
                was_confirmed = self.is_device_confirmed_online(did)
                self._confirmed_online_dids[did] = self._clock()
                if dev.online is False or not was_confirmed:
                    dev.online = True
                    self.bus.publish(
                        topics.AVAILABILITY,
                        topics.AvailEvent(did, True, self.kind, origin=self),
                    )

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not isinstance(keys, (list, tuple)):
            keys = list(keys)
        if not keys:
            return []
        if not self._models_registered and self._devices:
            reg = getattr(self.api, "register_device_models", None)
            if callable(reg):
                reg(self._devices.values())
            self._models_registered = True
        res = await self._timed(
            lambda: self.api.prop_get(keys, self.kind), f"read of {len(keys)} props"
        )
        self._sync_avail_from_results(res, allow_online=False)
        return res

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        if not isinstance(values, (list, tuple)):
            values = list(values)
        if not values:
            return []
        res = await self._timed(
            lambda: self.api.prop_set(values, self.kind), f"write of {len(values)} props"
        )
        self._sync_avail_from_results(res, allow_online=True)
        return res

    async def call_action(self, call: ActionCall) -> dict[str, Any]:
        res = await self._timed(lambda: self.api.action(call), "action")
        self._confirmed_online_dids[call.did] = self._clock()
        return res
