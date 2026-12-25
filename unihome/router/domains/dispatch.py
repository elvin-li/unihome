"""Read/write/action execution, in-flight coalescing, hedged reads, and write ordering guard."""
from __future__ import annotations



import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any, TypeVar

from unihome.core.types import (
    CLIENT_FILLED_ORIGIN,
    SUPERSEDED_WRITE_ORIGIN,
    ActionCall,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.transports.base import (
    DEVICE_OFFLINE_CODES,
    AmbiguousTransportError,
    DeviceOffline,
    NotSupported,
    Transport,
    TransportError,
)

from ..breaker import BreakerState
from ..config import is_cloud
from ..router import (
    NoRoute,
    ROUTER_ERROR,
    _ACTION_UNSUPPORTED_CODES,
    _ACTIVE_MESH_KW_CACHE,
    _AMBIGUOUS_ACTION_CODES,
    _AttemptTimeout,
    _CLOUD_UNSUPPORTED_CODES,
    _INF,
    _LOG,
    _NO_CAP_HOLD,
    _OP_OF,
    _UNSUPPORTED_CODES,
    _WriteBatch,
    _WriteGuard,
    _action_error_code,
    _align,
    _clone_pv,
    _is_ambiguous,
    _is_timeout,
    _same_val,
)
from ._base import _UNSET

T = TypeVar("T")


class RouterDispatchMixin:
    """Transport attempt execution, read hedging, leading-edge write coalescing, and write guards."""

    async def _attempt(self, t: Transport, did: str, fn: Callable[[Transport], Awaitable[T]],
                       op: str = "read", timeout: float | str | None = "cap",
                       *, _sname: str | None = None, _th: Any = _UNSET,
                       _is_probe: bool = True, _t_probe: bool = False,
                       _released: list[bool] | None = None) -> T:
        self._touch_did(did)
        if timeout == "cap":
            timeout = self.config.timeout_for(t.kind)
        sname = _sname if _sname is not None else self.stats_name(t)
        name = self._names[id(t)]
        br = self._breaker(t, did, sname)
        tbr, _ = self._peek_tbreaker(t, sname)
        inflight_key = sname
        t0 = self._clock()
        th = self._stall_threshold(t, did, op, sname) if _th is _UNSET else _th
        tok = 0
        healthy = False
        if th is not None:
            # a device that already failed on this path does not count toward a path stall
            healthy = br.state is BreakerState.CLOSED and br.consecutive_failures == 0
            self._seq += 1
            tok = self._seq
            self._inflight.setdefault(inflight_key, {})[tok] = (t0, th, did, healthy)
            dl = t0 + th
            if dl < self._inflight_min_deadline:
                self._inflight_min_deadline = dl
        try:
            if timeout is not None:
                async with asyncio.timeout(timeout):
                    res = await fn(t)
            else:
                res = await fn(t)
        except (NotSupported, DeviceOffline):
            # no verdict on the path: it cannot serve this device (unsupported, or the device
            # is offline). Neither failure rate, circuit nor demotion may see it.
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            self._bump(t, did, "unsupported", op=op)
            raise
        except asyncio.CancelledError:
            if _released is None or not _released[0]:
                if _released is not None:
                    _released[0] = True
                br.release(_is_probe)
                if tbr is not None:
                    tbr.release(_t_probe)
            raise
        except TimeoutError as e:
            self._failed(
                t, did, op, br, "timeout", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            if th is not None:                       # cut at (or past) its threshold
                marks = self._stall.setdefault(inflight_key, {})
                ts_now = self._clock()
                marks[did] = (ts_now, healthy)
                if healthy:
                    self._stall_healthy.setdefault(inflight_key, set()).add(did)
                else:
                    hset = self._stall_healthy.get(inflight_key)
                    if hset is not None:
                        hset.discard(did)
                        if not hset:
                            del self._stall_healthy[inflight_key]
                hold = self.config.timeout_for(t.kind) or _NO_CAP_HOLD
                dl_stall = ts_now + hold
                if dl_stall < self._stall_min_expiry:
                    self._stall_min_expiry = dl_stall
                self._bump_did(did)
                if len(marks) > 4096:
                    hset = self._stall_healthy.get(inflight_key)
                    for d_old in [d_old for d_old, (ts_old, _) in marks.items() if ts_now - ts_old > hold]:
                        del marks[d_old]
                        if hset is not None:
                            hset.discard(d_old)
                    if hset is not None and not hset:
                        del self._stall_healthy[inflight_key]
                    if not marks:
                        del self._stall[inflight_key]
                        self._stall_healthy.pop(inflight_key, None)
                        if not self._stall:
                            self._stall_min_expiry = _INF
            raise _AttemptTimeout(f"{name} timed out") from e
        except TransportError:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            raise
        except Exception as e:
            self._failed(
                t, did, op, br, "error", sname,
                tbr=tbr or self._tbreaker(t, sname),
            )
            _LOG.warning("unexpected %s from %s", type(e).__name__, name)
            raise TransportError(f"{name}: {type(e).__name__}") from e
        finally:
            if tok:
                fl = self._inflight.get(inflight_key)
                if fl is not None:
                    fl.pop(tok, None)
                    if not fl:
                        del self._inflight[inflight_key]
                        if not self._inflight:
                            self._inflight_min_deadline = _INF
        now = self._clock()
        ms = (now - t0) * 1000.0
        pop_rtt = self._pop_rtt_fns.get(id(t))
        wire_ms: float | None = None
        if pop_rtt is not None:
            wire_ms = pop_rtt(did)
            if wire_ms is not None:
                ms = wire_ms
        is_read_op = op in ("read", "get_props")
        is_ram_cache_read = (
            is_read_op
            and pop_rtt is not None
            and wire_ms is None
            and self._is_push_for(t, did)
        )
        is_cache_hit = is_ram_cache_read or (
            is_read_op
            and pop_rtt is None
            and t.kind in (TransportKind.XIAOMIHUB, TransportKind.GATEWAY_ROOT, TransportKind.BLE)
            and self._is_push_for(t, did)
        )
        recovered = br.state is not BreakerState.CLOSED
        br.record_success()
        if tbr is not None:
            tbr.record_success()
        if recovered:
            self._clear_demotion(t, did)
            self._bump_did(did)
        if self._stall:
            marks = self._stall.get(inflight_key)
            if marks:
                marks.pop(did, None)
                hset = self._stall_healthy.pop(inflight_key, None)
                self._bump_did(did)
                if not marks:
                    del self._stall[inflight_key]
                    if not self._stall:
                        self._stall_min_expiry = _INF
                elif hset:
                    for d_rem in hset:
                        prev_m = marks.get(d_rem)
                        if prev_m is not None and prev_m[1]:
                            marks[d_rem] = (prev_m[0], False)
                else:
                    for d_rem, prev_m in list(marks.items()):
                        if prev_m[1]:
                            marks[d_rem] = (prev_m[0], False)
        if self._guards:
            g = self._guards.get(did, {}).get(name)
            if g is not None:
                if not is_cache_hit:
                    if op in ("read", "get_props") and isinstance(res, Iterable):
                        for pv in res:
                            if isinstance(pv, PropValue) and pv.code == 0:
                                self._guard_seen(pv, seen_at=t0)
                    self._end_guard(g)                 # live wire op answers again
        sname = self._end_name(t, sname)
        cached_stats = self._all_stats_c.get((sname, did, op))
        if cached_stats is not None:
            s_path, s_name, s_op, s_nop = cached_stats
        else:
            s_path, s_name, s_op, s_nop = self._all_stats(t, did, op, sname)
        s_path.ok += 1
        s_name.ok += 1
        s_op.ok += 1
        s_op.add_outcome(True, now)
        s_nop.ok += 1
        if not is_ram_cache_read:
            self._record_route_sample(sname, did, op, ms, True)
            s_path.add_latency(ms, now)
            s_name.add_latency(ms, now)
            s_op.add_latency(ms, now)
            s_nop.add_latency(ms, now)
        return res
    def _retrieve_bg(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            task.exception()
    def _has_usable_next(
        self,
        did: str,
        cands: Sequence[Transport],
        start: int = 0,
        snames: Sequence[str] | None = None,
    ) -> bool:
        n = len(cands)
        for j in range(start, n):
            cj = cands[j]
            snj = snames[j] if snames is not None else self.stats_name(cj)
            if self._combine_states(
                self._peek_breaker(cj, did, snj)[1],
                self._peek_tbreaker(cj, snj)[1],
            ) is not BreakerState.OPEN:
                return True
        return False
    # ------------------------------------------------------------ routing loop
    async def _route(
        self,
        did: str,
        op: str,
        fn: Callable[[Transport], Awaitable[T]],
        *,
        hedge: bool = False,
        timeout_failover: bool = True,
        cuts: list[tuple[Transport, float]] | None = None,
    ) -> tuple[T, Transport]:
        kind_op = _OP_OF.get(op, "read")
        cands_t, _, snames_t = self._get_order_cached(did, kind_op)
        if not cands_t:
            raise NoRoute(f"{op} {did}: no transport can reach it")
        cands: Sequence[Transport] = cands_t
        if kind_op == "write" and len(cands_t) > 1 and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands if self.name_of(t) not in gs]
                if kept:                              # ordering guard: skip the cut path
                    cands = kept
        if kind_op == "read" and len(cands) > 1 and self.config.explore_every > 0:
            cands = self._explore(did, cands)
        n_cands = len(cands)
        use_snames = cands is cands_t
        if n_cands <= 1 or not timeout_failover or not self._hedge_allowed_for(cands[0], did):
            hedge = False
        if hedge:
            can_hedge = False
            for idx in range(1, n_cands):
                ht = cands[idx]
                if self._may_hedge(ht, did):
                    hsn = snames_t[idx] if use_snames else self.stats_name(ht)
                    if self._combine_states(
                        self._peek_breaker(ht, did, hsn)[1],
                        self._peek_tbreaker(ht, hsn)[1],
                    ) is not BreakerState.OPEN:
                        can_hedge = True
                        break
            first_has_tail = (
                self._has_tail(cands[0], did, _sname=(snames_t[0] if use_snames else None))
                if can_hedge else False
            )
            if not can_hedge or not first_has_tail:
                hedge = False                # nothing to hedge into / no tail: cheap path
        if not hedge:
            # Without hedging only one attempt runs at a time, so await it inline
            # instead of paying for a task and asyncio.wait per attempt (and avoid closure allocs).
            qi = 0
            skipped = 0
            errors_fast: list[tuple[Transport, BaseException]] | None = None
            while qi < n_cands:
                idx_used = qi
                t = cands[qi]
                qi += 1
                sname = snames_t[idx_used] if use_snames else self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if not ok_acq:
                    skipped += 1
                    self._bump(t, did, "skipped_open", op=kind_op)
                    continue
                attempt_entered = False
                try:
                    adaptive = self._adaptive(t, did, kind_op, sname)
                    if adaptive is None:
                        to = self.config.timeout_for(t.kind)
                        th = None
                    else:
                        cap = self.config.timeout_for(t.kind)
                        th = adaptive if cap is None else min(adaptive, cap)
                        has_next = qi < n_cands and self._has_usable_next(
                            did, cands, qi, snames_t if use_snames else None
                        )
                        to = th if has_next else cap
                    attempt_entered = True
                    return await self._attempt(
                        t, did, fn, kind_op, to, _sname=sname, _th=th,
                        _is_probe=d_probe, _t_probe=t_probe,
                    ), t
                except asyncio.CancelledError:
                    self._bump(t, did, "cancelled", op=kind_op)
                    raise
                except NotSupported:
                    continue
                except Exception as exc:
                    if errors_fast is None:
                        errors_fast = []
                    errors_fast.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if cuts is not None and _is_timeout(exc):
                        cuts.append((t, self._clock()))
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        break
                finally:
                    if not attempt_entered:
                        self._release_path(t, did, d_probe, t_probe, sname)
            return self._route_failed(op, did, errors_fast or [], skipped, timeout_failover=timeout_failover)

        remaining = list(cands)
        errors: list[tuple[Transport, BaseException]] = []
        skipped = 0

        def next_path() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            while remaining:
                t = remaining.pop(0)
                sname = self.stats_name(t)
                ok_acq, d_probe, t_probe = self._acquire_path(t, did, sname)
                if ok_acq:
                    return t, d_probe, t_probe, sname
                skipped += 1
                self._bump(t, did, "skipped_open", op=kind_op)
            return None

        def peek_hedge() -> Transport | None:
            for cand in remaining:
                if self._may_hedge(cand, did):
                    csn = self.stats_name(cand)
                    if self._combine_states(
                        self._peek_breaker(cand, did, csn)[1],
                        self._peek_tbreaker(cand, csn)[1],
                    ) is not BreakerState.OPEN:
                        return cand
            return None

        def pop_hedge() -> tuple[Transport, bool, bool, str] | None:
            nonlocal skipped
            i = 0
            while i < len(remaining):
                cand = remaining[i]
                if not self._may_hedge(cand, did):
                    i += 1
                    continue
                remaining.pop(i)
                sname = self.stats_name(cand)
                ok_acq, d_probe, t_probe = self._acquire_path(cand, did, sname)
                if ok_acq:
                    return cand, d_probe, t_probe, sname
                skipped += 1
                self._bump(cand, did, "skipped_open", op=kind_op)
            return None

        running: dict[asyncio.Task, tuple[Transport, bool, bool, bool, list[bool], float, str]] = {}

        def launch(t: Transport, is_hedge: bool, d_probe: bool, t_probe: bool, sname: str) -> None:
            entered = False
            try:
                to, th = self._timeout_and_th(
                    t, did, kind_op, self._has_usable_next(did, remaining), sname
                )
                released = [False]
                launch_t0 = self._clock()

                async def _run_attempt() -> T:
                    return await self._attempt(
                        t, did, fn, kind_op, to, _sname=sname, _th=th,
                        _is_probe=d_probe, _t_probe=t_probe, _released=released,
                    )

                task = asyncio.ensure_future(_run_attempt())
                running[task] = (t, is_hedge, d_probe, t_probe, released, launch_t0, sname)
                entered = True
            finally:
                if not entered:
                    self._release_path(t, did, d_probe, t_probe, sname)

        first = next_path()
        cur_has_tail = False
        if first is not None:
            launched = False
            try:
                cur_has_tail = (
                    first_has_tail
                    if first[0] is cands[0]
                    else self._has_tail(first[0], did, _sname=first[3])
                )
                launched = True
                launch(first[0], False, first[1], first[2], first[3])
            finally:
                if not launched:
                    self._release_path(first[0], did, first[1], first[2], first[3])
        winner_found = False
        try:
            while running:
                done: set[asyncio.Task]
                if (
                    hedge
                    and len(running) == 1
                    and len(self._bg_tasks) < 512
                    and cur_has_tail
                    and self._hedge_allowed_for(next(iter(running.values()))[0], did)
                    and peek_hedge() is not None
                ):
                    (only_t, _, _, _, _, _, only_sname), = running.values()
                    done, _ = await asyncio.wait(
                        running,
                        timeout=self._hedge_delay(only_t, did, kind_op, _sname=only_sname),
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        hp = pop_hedge()
                        if hp is not None:
                            h, d_p, t_p, h_sname = hp
                            launched = False
                            try:
                                self._bump(h, did, "hedged", op=kind_op)
                                launched = True
                                launch(h, True, d_p, t_p, h_sname)
                            finally:
                                if not launched:
                                    self._release_path(h, did, d_p, t_p, h_sname)
                        continue
                else:
                    done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                stop_failover = False
                for task in done:
                    t, is_hedge, _, _, _, _, _ = running.pop(task)
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is None:
                        winner_found = True
                        if is_hedge:
                            self._bump(t, did, "hedge_wins", op=kind_op)
                            now_win = self._clock()
                            for lt, l_is_hedge, _, _, _, l_t0, l_sname in running.values():
                                if not l_is_hedge:
                                    lose_ms = max(0.0, (now_win - l_t0) * 1000.0)
                                    for st_obj in self._all_stats(lt, did, kind_op, l_sname):
                                        st_obj.add_latency(lose_ms, now_win)
                                    self._record_route_sample(l_sname, did, kind_op, lose_ms, False)
                        return task.result(), t
                    if isinstance(exc, NotSupported):
                        continue
                    errors.append((t, exc))
                    _LOG.debug("%s %s via %s failed: %s", op, did, self.name_of(t), type(exc).__name__)
                    if not timeout_failover and (_is_timeout(exc) or _is_ambiguous(exc)):
                        stop_failover = True
                if stop_failover and not running:
                    break
                if not running and not stop_failover:
                    nxt = next_path()
                    if nxt is not None:
                        launched = False
                        try:
                            cur_has_tail = self._has_tail(nxt[0], did, _sname=nxt[3])
                            launched = True
                            launch(nxt[0], False, nxt[1], nxt[2], nxt[3])
                        finally:
                            if not launched:
                                self._release_path(nxt[0], did, nxt[1], nxt[2], nxt[3])
        finally:
            to_wait: list[asyncio.Task] = []
            for task, (t, _, d_p, t_p, released, _, l_sname) in running.items():
                if not task.done():
                    if not released[0]:
                        released[0] = True
                        self._release_path(t, did, d_p, t_p, l_sname)
                    task.cancel()
                    to_wait.append(task)
                    self._bump(t, did, "cancelled", op=kind_op)
                elif not task.cancelled():
                    task.exception()
            if to_wait:
                if winner_found:
                    for ltask in to_wait:
                        self._bg_tasks.add(ltask)
                        ltask.add_done_callback(self._retrieve_bg)
                else:
                    await asyncio.gather(*to_wait, return_exceptions=True)

        return self._route_failed(op, did, errors, skipped, timeout_failover=timeout_failover)
    def _route_failed(
        self,
        op: str,
        did: str,
        errors: list[tuple[Transport, BaseException]],
        skipped: int,
        *,
        timeout_failover: bool = True,
    ) -> Any:
        if errors:
            detail = ", ".join(f"{self.name_of(t)}: {type(e).__name__}" for t, e in errors)
            last = errors[-1][1]
            if not timeout_failover and (_is_ambiguous(last) or _is_timeout(last)):
                raise AmbiguousTransportError(f"{op} {did}: outcome unknown ({detail})") from last
            raise TransportError(f"{op} {did}: all paths failed ({detail})") from last
        if skipped:
            raise NoRoute(f"{op} {did}: every usable circuit is open")
        raise NotSupported(f"{op} {did}: no transport supports it")

    # ------------------------------------------------------------ reads
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        if not isinstance(keys, list):
            keys = list(keys)
        if not keys:
            return []
        if len(keys) == 1:
            return await self._get_did(keys[0].did, keys)
        d0 = keys[0].did
        if len(keys) == 2 and keys[1].did == d0:
            if keys[0] != keys[1]:
                return await self._get_did(d0, keys)
            res = await self._get_did(d0, [keys[0]])
            pv0 = res[0]
            return [pv0, _clone_pv(pv0)]
        if all(k.did == d0 for k in keys):
            uniq = list(dict.fromkeys(keys))
            res = await self._get_did(d0, uniq)
            if len(uniq) == len(keys):
                return res
            got0 = {pv.key: pv for pv in res}
            return [_clone_pv(got0[k]) for k in keys]
        by_did: dict[str, dict[PropKey, None]] = {}
        for k in keys:
            by_did.setdefault(k.did, {})[k] = None
        dids = list(by_did)

        got: dict[PropKey, PropValue] = {}
        first_err: BaseException | None = None
        failed = 0
        fallback_dids: list[str] = []

        groups: dict[int, tuple[Transport, list[tuple[str, tuple[Transport, ...], str]]]] = {}
        for d in dids:
            if self.config.dedup_reads and d in self._reads_by_did:
                fallback_dids.append(d)
                continue
            cands_t, order_t, snames_t = self._get_order_cached(d, "read")
            if not cands_t:
                fallback_dids.append(d)
                continue
            primary = cands_t[0]
            if not getattr(primary, "multi_device_batch", False) or order_t[0][1] is not BreakerState.CLOSED:
                fallback_dids.append(d)
                continue
            if (
                len(cands_t) > 1
                and self.config.explore_every > 0
                and self._pins.get(d) is None
                and (self._read_count.get(d, 0) + 1) % self.config.explore_every == 0
            ):
                fallback_dids.append(d)
                continue
            groups.setdefault(id(primary), (primary, []))[1].append((d, cands_t, snames_t[0]))

        batched_groups: list[tuple[Transport, list[tuple[str, tuple[Transport, ...], str]]]] = []
        for primary, entries in groups.values():
            if len(entries) >= 2:
                batched_groups.append((primary, entries))
            else:
                fallback_dids.append(entries[0][0])

        async def _run_multi_batch(
            t: Transport, entries: list[tuple[str, tuple[Transport, ...], str]]
        ) -> list[str]:
            batch_dids = [d for d, _, _ in entries]
            for d in batch_dids:
                if d in self._open_batch or d in self._last_batch:
                    await self._wait_writes(d)
            sn0 = entries[0][2]
            tbr, _ = self._peek_tbreaker(t, sn0)
            t_probe = False
            if tbr is not None:
                t_ok, t_probe = tbr.acquire_slot()
                if not t_ok:
                    return batch_dids
            group_keys = [k for d in batch_dids for k in by_did[d]]
            to = self.config.timeout_for(t.kind)
            t0 = self._clock()
            try:
                if to is not None:
                    async with asyncio.timeout(to):
                        res = await t.get_props(group_keys)
                else:
                    res = await t.get_props(group_keys)
            except asyncio.CancelledError:
                if tbr is not None:
                    tbr.release(t_probe)
                raise
            except Exception as exc:
                if tbr is not None:
                    tbr.release(t_probe)
                _LOG.debug("multi-DID batch get_props via %s failed (%s); falling back per-DID",
                           self.name_of(t), type(exc).__name__)
                return batch_dids

            now = self._clock()
            ms = (now - t0) * 1000.0
            if tbr is not None:
                tbr.record_success()
            by_res: dict[str, list[PropValue]] = {}
            for pv in res:
                by_res.setdefault(pv.key.did, []).append(pv)

            pop_rtt = self._pop_rtt_fns.get(id(t))
            retry_dids: list[str] = []
            for d, cands_t, sname_d in entries:
                d_keys = list(by_did[d])
                d_out = _align(d_keys, by_res.get(d, ()), t.kind)
                if len(cands_t) > 1 and any(pv.code != 0 for pv in d_out):
                    retry_dids.append(d)
                    continue
                self._touch_did(d)
                rc = self._read_count.get(d, 0) + 1
                self._read_count[d] = rc
                if len(self._read_count) > 65536:
                    self._read_count.clear()
                br = self._breaker(t, d, sname_d)
                recovered = br.state is not BreakerState.CLOSED
                br.record_success()
                if recovered:
                    self._clear_demotion(t, d)
                    self._bump_did(d)
                end_sname = self._end_name(t, sname_d)
                wire_ms = pop_rtt(d) if pop_rtt is not None else None
                did_ms = wire_ms if wire_ms is not None else ms
                is_ram_cache = pop_rtt is not None and wire_ms is None and self._is_push_for(t, d)
                s_path, s_name, s_op, s_nop = self._all_stats(t, d, "read", end_sname)
                s_path.ok += 1
                s_name.ok += 1
                s_op.ok += 1
                s_op.add_outcome(True, now)
                s_nop.ok += 1
                if not is_ram_cache:
                    self._record_route_sample(end_sname, d, "read", did_ms, True)
                    s_path.add_latency(did_ms, now)
                    s_name.add_latency(did_ms, now)
                    s_op.add_latency(did_ms, now)
                    s_nop.add_latency(did_ms, now)
                if self._guards and d in self._guards:
                    for pv in d_out:
                        if pv.code == 0:
                            self._guard_seen(pv, seen_at=t0)
                    g = self._guards.get(d, {}).get(self.name_of(t))
                    if g is not None and not is_ram_cache:
                        self._end_guard(g)
                if self.config.write_noop_window > 0:
                    for pv in d_out:
                        if pv.code == 0:
                            cur = self._confirmed.get(pv.key)
                            pushed = self._push.get((pv.source, d)) if pv.source is not None else None
                            if cur is not None and cur[1] >= t0:
                                continue
                            if pushed is not None and pushed[0] >= t0:
                                continue
                            self._note_confirmed(pv.key, pv.value, pv.source)
                for pv in d_out:
                    got[pv.key] = _clone_pv(pv)
            return retry_dids

        if batched_groups:
            batch_retries = await asyncio.gather(
                *(_run_multi_batch(t, entries) for t, entries in batched_groups)
            )
            for rlist in batch_retries:
                fallback_dids.extend(rlist)

        if fallback_dids:
            res_all = await asyncio.gather(
                *(self._get_did(d, list(by_did[d])) for d in fallback_dids), return_exceptions=True
            )
            for d, r in zip(fallback_dids, res_all, strict=True):
                if isinstance(r, BaseException):
                    if isinstance(r, asyncio.CancelledError):
                        raise r
                    failed += 1
                    first_err = first_err or r
                    for k in by_did[d]:
                        got[k] = PropValue(key=k, value=None, code=ROUTER_ERROR)
                else:
                    for pv in r:
                        got[pv.key] = pv
        if first_err is not None and failed == len(dids):
            raise first_err
        if len(got) == len(keys):
            return [got[k] for k in keys]
        seen_k: set[PropKey] = set()
        out_multi: list[PropValue] = []
        for k in keys:
            pv = got[k]
            if k in seen_k:
                out_multi.append(_clone_pv(pv))
            else:
                seen_k.add(k)
                out_multi.append(pv)
        return out_multi
    def _cloud_miss_held(self, did: str) -> bool:
        """True when a cache-miss fall-through is inside its hold/backoff window."""
        gap = self.config.cloud_miss_gap_s
        if gap <= 0:
            return False
        until = self._cloud_miss.get(did)
        return until is not None and self._clock() < until
    def read_batch_size(self, did: str, default: int) -> int:
        """Keys per ``get_props`` call for a full read of ``did``: the first path's own
        ``read_batch`` (cloud sends them all in one call), else ``default``."""
        cands = self.candidates(did, "read")
        n = getattr(cands[0], "read_batch", None) if cands else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else default
    async def _get_did(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        if did in self._open_batch or did in self._last_batch:
            await self._wait_writes(did)
        if not self.config.dedup_reads:
            res = await self._read(did, keys)
            return [_clone_pv(res[0])] if len(res) == 1 else [_clone_pv(pv) for pv in res]
        rk = (did, tuple(keys))
        task = self._reads.get(rk)
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(self._read(did, keys))
            self._reads[rk] = task
            self._reads_by_did.setdefault(did, set()).add(rk)
            self._read_waiters[task] = 0
            self._active_reads.add(task)

            def _done(t: asyncio.Task, _rk: tuple[str, tuple[PropKey, ...]] = rk, _did: str = did) -> None:
                self._active_reads.discard(t)
                if self._reads.get(_rk) is t:
                    del self._reads[_rk]
                    rks = self._reads_by_did.get(_did)
                    if rks is not None:
                        rks.discard(_rk)
                        if not rks:
                            del self._reads_by_did[_did]
                self._read_waiters.pop(t, None)
                if not t.cancelled():
                    t.exception()  # mark retrieved
            task.add_done_callback(_done)
        self._read_waiters[task] = self._read_waiters.get(task, 0) + 1
        try:
            res = await asyncio.shield(task)
        finally:
            cur = self._read_waiters.get(task)
            if cur is not None:
                left = cur - 1
                if left > 0:
                    self._read_waiters[task] = left
                else:
                    self._read_waiters.pop(task, None)
                    if self._reads.get(rk) is task:
                        del self._reads[rk]
                        rks = self._reads_by_did.get(did)
                        if rks is not None:
                            rks.discard(rk)
                            if not rks:
                                del self._reads_by_did[did]
                    if not task.done():
                        task.cancel()
        return [_clone_pv(res[0])] if len(res) == 1 else [_clone_pv(pv) for pv in res]
    @staticmethod
    def _supports_active_mesh_kw(tr: Transport) -> bool:
        if not getattr(tr, "supports_active_mesh_read", False):
            return False
        fn = getattr(tr, "get_props", None)
        if not callable(fn):
            return False
        cls = type(tr)
        if fn is getattr(cls, "get_props", None):
            cached = _ACTIVE_MESH_KW_CACHE.get(cls)
            if cached is not None:
                return cached
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            res = False
        else:
            res = "allow_active_mesh" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        if fn is getattr(cls, "get_props", None):
            _ACTIVE_MESH_KW_CACHE[cls] = res
        return res
    async def _read(self, did: str, keys: list[PropKey]) -> list[PropValue]:
        _ERR_NO_VALUE = -4001
        read_t0 = self._clock()
        is_pinned = self._pins.get(did) is not None
        cands_r, _, _ = self._get_order_cached(did, "read")
        prefer_active_mesh = is_pinned or len(cands_r) <= 1
        res, t = await self._route(
            did,
            "get_props",
            lambda tr: (
                tr.get_props(keys, allow_active_mesh=True)
                if (prefer_active_mesh and self._supports_active_mesh_kw(tr))
                else tr.get_props(keys)
            ),
            hedge=self.config.hedge_reads,
        )
        out = _align(keys, res, t.kind)
        missing = [pv.key for pv in out if pv.code == _ERR_NO_VALUE]
        if missing and not is_pinned and len(self._transports) > 1:
            # Push-only caches (e.g. xiaomihub) return -4001 before any push arrived.
            # Fall through to remaining readable paths without penalizing t's breaker.
            rest = [c for c in cands_r if c is not t] if len(cands_r) > 1 else []
            if rest:
                by_key = {pv.key: pv for pv in out}

                def _merge_sub(raw_res: list[PropValue], src_kind: TransportKind) -> None:
                    for pv in _align(missing, raw_res, src_kind):
                        if pv.code == 0 or by_key[pv.key].code == _ERR_NO_VALUE:
                            by_key[pv.key] = pv

                local_rest = [c for c in rest if not is_cloud(c.kind)]
                cloud_rest = [c for c in rest if is_cloud(c.kind)]

                async def _run_rest_candidates(cands: list[Transport]) -> None:
                    nonlocal missing
                    for nxt in cands:
                        if not missing:
                            break
                        sn_nxt = self.stats_name(nxt)
                        ok_acq, d_probe, t_probe = self._acquire_path(nxt, did, sn_nxt)
                        if not ok_acq:
                            self._bump(nxt, did, "skipped_open", op="read")
                            continue
                        attempt_entered = False
                        try:
                            has_key_fn = getattr(t, "has_pushed_key", None)
                            push_only_fn = getattr(t, "is_push_only_read", None)
                            per_key_unpushed = (
                                bool(missing)
                                and callable(has_key_fn)
                                and callable(push_only_fn)
                                and bool(push_only_fn(did))
                                and any(not has_key_fn(did, k.siid, k.piid) for k in missing)
                            )
                            per_dev_unpushed = (
                                callable(getattr(t, "has_push", None))
                                and not self._is_push_for(t, did)
                                and len(missing) == len(keys)
                            )
                            cloud_miss_probe = (
                                is_cloud(nxt.kind)
                                and not is_cloud(t.kind)
                                and not per_dev_unpushed
                                and not per_key_unpushed
                            )
                            if cloud_miss_probe and self._cloud_miss_held(did):
                                continue            # the local path answered; the cloud was asked lately
                            nxt_idx = rest.index(nxt)
                            has_more = self._has_usable_next(did, rest, nxt_idx + 1)
                            to = self.attempt_timeout(nxt, did, "read", has_more)
                            attempt_entered = True
                            try:
                                sub_res = await self._attempt(
                                    nxt, did, lambda tr, ks=list(missing): tr.get_props(ks), "read", to,
                                    _sname=sn_nxt, _is_probe=d_probe, _t_probe=t_probe,
                                )
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                if cloud_miss_probe and self.config.cloud_miss_gap_s > 0:
                                    self._cloud_miss[did] = self._clock() + min(15.0, self.config.cloud_miss_gap_s)
                                _LOG.debug("cache-miss fallthrough %s via %s failed: %s",
                                           did, self.name_of(nxt), type(exc).__name__)
                                continue
                            if cloud_miss_probe and self.config.cloud_miss_gap_s > 0:
                                self._cloud_miss[did] = self._clock() + self.config.cloud_miss_gap_s
                            _merge_sub(sub_res, nxt.kind)
                            missing = [k for k in missing if by_key[k].code != 0]
                        finally:
                            if not attempt_entered:
                                self._release_path(nxt, did, d_probe, t_probe, sn_nxt)

                if local_rest:
                    await _run_rest_candidates(local_rest)
                can_active_mesh = not prefer_active_mesh and self._supports_active_mesh_kw(t)
                prefer_fn = getattr(t, "prefer_local_active_mesh", None)
                active_before_cloud = bool(
                    can_active_mesh and callable(prefer_fn) and prefer_fn(did)
                )

                async def _try_active_mesh(has_cloud_fallback: bool) -> None:
                    nonlocal missing
                    sn_t = self.stats_name(t)
                    ok_acq, d_probe, t_probe = self._acquire_path(t, did, sn_t)
                    if ok_acq:
                        attempt_entered = False
                        try:
                            to = self.attempt_timeout(t, did, "read", has_cloud_fallback)
                            attempt_entered = True
                            try:
                                sub_res = await self._attempt(
                                    t,
                                    did,
                                    lambda tr, ks=list(missing): tr.get_props(ks, allow_active_mesh=True),
                                    "read",
                                    to,
                                    _sname=sn_t,
                                    _is_probe=d_probe,
                                    _t_probe=t_probe,
                                )
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                _LOG.debug("active mesh read fallback %s via %s failed: %s",
                                           did, self.name_of(t), type(exc).__name__)
                            else:
                                _merge_sub(sub_res, t.kind)
                                missing = [k for k in missing if by_key[k].code != 0]
                        finally:
                            if not attempt_entered:
                                self._release_path(t, did, d_probe, t_probe, sn_t)
                    else:
                        self._bump(t, did, "skipped_open", op="read")

                if missing and active_before_cloud:
                    await _try_active_mesh(bool(cloud_rest))
                if missing and cloud_rest:
                    await _run_rest_candidates(cloud_rest)
                if missing and can_active_mesh and not active_before_cloud:
                    await _try_active_mesh(False)
                out = [by_key[k] for k in keys]
        if self._guards and did in self._guards:
            for pv in out:
                if pv.code == 0:
                    self._guard_seen(pv, seen_at=read_t0)
        if self.config.write_noop_window > 0:
            for pv in out:
                if pv.code == 0:
                    cur = self._confirmed.get(pv.key)
                    pushed = self._push.get((pv.source, did)) if pv.source is not None else None
                    if cur is not None and cur[1] >= read_t0:
                        continue
                    if pushed is not None and pushed[0] >= read_t0:
                        continue
                    self._note_confirmed(pv.key, pv.value, pv.source)
        return out
    # ------------------------------------------------------------ writes
    async def set_props(self, values: Iterable[PropValue], *, force: bool = False) -> list[PropValue]:
        if not isinstance(values, list):
            values = list(values)
        if not values:
            return []
        if len(values) == 1:
            return await self._enqueue_write(values[0].key.did, values, force=force)
        d0 = values[0].key.did
        if all(v.key.did == d0 for v in values):
            return await self._enqueue_write(d0, values, force=force)
        by_did: dict[str, list[int]] = {}
        for i, v in enumerate(values):
            by_did.setdefault(v.key.did, []).append(i)
        dids = list(by_did)
        # enqueue synchronously so a later read/action on the device sees the batch
        futs = [self._enqueue_write(d, [values[i] for i in by_did[d]], force=force) for d in dids]
        res = await asyncio.gather(*futs, return_exceptions=True)
        out: list[PropValue | None] = [None] * len(values)
        failed = 0
        first_err: BaseException | None = None
        for d, r in zip(dids, res, strict=True):
            idxs = by_did[d]
            if isinstance(r, BaseException):
                if isinstance(r, asyncio.CancelledError):
                    raise r
                failed += 1
                first_err = first_err or r
                for i in idxs:
                    out[i] = PropValue(key=values[i].key, value=values[i].value, code=ROUTER_ERROR)
            else:
                for i, pv in zip(idxs, r, strict=False):
                    out[i] = pv
        if failed == len(dids) and first_err is not None:
            raise first_err
        return out  # type: ignore[return-value]
    def _enqueue_write(self, did: str, vals: list[PropValue], *, force: bool = False) -> asyncio.Future:
        if self._stopped:
            raise TransportError("router stopped")
        loop = asyncio.get_running_loop()
        if force and self._confirmed:
            for v in vals:
                self._confirmed.pop(v.key, None)
        b = self._open_batch.get(did)
        if b is None:
            last = self._last_batch.get(did)
            if (
                not force
                and self.config.dedup_writes
                and self.config.coalesce_window > 0
                and last is not None
                and last.closed
                and not last.done.done()
                and last.inflight_sent is not None
                and all(
                    v.key in last.inflight_sent and _same_val(last.inflight_sent[v.key], v.value)
                    for v in vals
                )
            ):
                fut: asyncio.Future = loop.create_future()
                last.extra_waiters.append((vals, fut))
                return fut
            b = _WriteBatch(did=did, done=loop.create_future(), prev=last, force=force)
            self._open_batch[did] = b
            self._last_batch[did] = b
            w = self.config.coalesce_window
            if w > 0 and not self.config.coalesce_leading_edge:
                b.handle = loop.call_later(w, self._kick, b)
            else:
                self._kick(b)
        elif force:
            b.force = True
        fut = loop.create_future()
        b.items.append((vals, fut))
        return fut
    def _kick(self, b: _WriteBatch) -> None:
        """Start the flush task now (timer expiry, read barrier or stop)."""
        if b.handle is not None:
            b.handle.cancel()
            b.handle = None
        if b.task is None:
            b.task = asyncio.get_running_loop().create_task(self._flush(b))

    async def _flush(self, b: _WriteBatch) -> None:
        try:
            if b.prev is not None and not b.prev.done.done():
                await asyncio.shield(b.prev.done)   # serialise writes per device
            b.closed = True
            if self._open_batch.get(b.did) is b:
                del self._open_batch[b.did]
            items = [(v, f) for v, f in b.items if not f.done()]
            if not items:
                for _, f in b.extra_waiters:
                    if not f.done():
                        f.cancel()
                return
            if len(items) == 1 and len(items[0][0]) == 1:
                v0 = items[0][0][0]
                merged = {v0.key: v0}
                send = items[0][0]
            else:
                merged = {}
                for vals, _ in items:
                    for v in vals:
                        merged[v.key] = v
                send = list(merged.values())
            by_key: dict[PropKey, PropValue] = {}
            to_send = send
            win = self.config.write_noop_window
            if win > 0 and not b.force and not (self._guards and b.did in self._guards):
                now = self._clock()
                remaining: list[PropValue] = []
                for v in send:
                    rec = self._confirmed.get(v.key)
                    if rec is not None and (now - rec[1]) <= win and _same_val(rec[0], v.value):
                        by_key[v.key] = PropValue(
                            key=v.key,
                            value=v.value,
                            code=0,
                            source=rec[2],
                            origin=CLIENT_FILLED_ORIGIN,
                        )
                    else:
                        remaining.append(v)
                to_send = remaining

            if to_send:
                b.inflight_sent = {v.key: v.value for v in to_send}
                cuts: list[tuple[Transport, float]] = []
                sent_at = self._clock()
                try:
                    routed_by_key, landed_batches = await self._route_write(b.did, to_send, cuts=cuts)
                except BaseException as e:  # incl. CancelledError
                    for v in to_send:
                        self._confirmed.pop(v.key, None)
                    waiters = items if not b.extra_waiters else (*items, *b.extra_waiters)
                    for _, f in waiters:
                        if not f.done():
                            if isinstance(e, asyncio.CancelledError):
                                f.cancel()
                            else:
                                f.set_exception(e)
                    if not isinstance(e, Exception):
                        raise
                    return
                by_key.update(routed_by_key)
                if cuts or (self._guards and b.did in self._guards):
                    for t_used, t_send, t_res in landed_batches:
                        self._guard_landed(b.did, t_send, t_res, t_used, cuts, sent_at)
                if win > 0:
                    for v in to_send:
                        pv = by_key.get(v.key)
                        if not cuts and pv is not None and pv.code == 0:
                            self._note_confirmed(v.key, v.value, pv.source)
                        else:
                            self._confirmed.pop(v.key, None)
                elif cuts:
                    for v in to_send:
                        self._confirmed.pop(v.key, None)

            waiters = items if not b.extra_waiters else (*items, *b.extra_waiters)
            for vals, f in waiters:
                if f.done():
                    continue
                out = []
                for v in vals:
                    r = by_key.get(v.key)
                    superseded = v.key in merged and not _same_val(merged[v.key].value, v.value)
                    has_echo = (
                        r is not None
                        and r.code == 0
                        and r.value is not None
                        and r.origin != CLIENT_FILLED_ORIGIN
                        and not superseded
                    )
                    val = r.value if has_echo and r is not None else v.value
                    origin = (
                        SUPERSEDED_WRITE_ORIGIN
                        if superseded and r is not None and r.code in (0, 1)
                        else (
                            r.origin
                            if has_echo and r is not None
                            else (
                                CLIENT_FILLED_ORIGIN
                                if r is not None and r.code == 0
                                else (r.origin if r is not None else None)
                            )
                        )
                    )
                    out.append(
                        PropValue(
                            key=v.key,
                            value=val,
                            code=r.code if r is not None else ROUTER_ERROR,
                            source=r.source if r is not None else None,
                            origin=origin,
                        )
                    )
                f.set_result(out)
        except BaseException as e:
            waiters_all = b.items if not b.extra_waiters else (*b.items, *b.extra_waiters)
            for _, f in waiters_all:
                if not f.done():
                    if isinstance(e, asyncio.CancelledError):
                        f.cancel()
                    else:
                        f.set_exception(e)
            if not isinstance(e, Exception):
                raise
        finally:
            b.inflight_sent = None
            # reads started before this write must not be shared afterwards
            rks = self._reads_by_did.pop(b.did, None)
            if rks:
                for rk in rks:
                    self._reads.pop(rk, None)
            if self._last_batch.get(b.did) is b:
                del self._last_batch[b.did]
            if not b.done.done():
                b.done.set_result(None)
    async def _route_write(
        self,
        did: str,
        send: list[PropValue],
        *,
        cuts: list[tuple[Transport, float]],
    ) -> tuple[dict[PropKey, PropValue], list[tuple[Transport, list[PropValue], list[PropValue]]]]:
        cands_t, _, snames_t = self._get_order_cached(did, "write")
        if not cands_t:
            raise NoRoute(f"set_props {did}: no transport can reach it")
        cands: Sequence[Transport] = cands_t
        use_snames = True
        if len(cands_t) > 1 and self._guards:
            gs = self._guards.get(did)
            if gs:
                kept = [t for t in cands_t if self.name_of(t) not in gs]
                if kept:
                    cands = kept
                    use_snames = False
        n_cands = len(cands)
        qi = 0
        pending: list[PropValue] = send
        landed: dict[PropKey, PropValue] = {}
        failed_pvs: dict[PropKey, PropValue] | None = None
        landed_batches: list[tuple[Transport, list[PropValue], list[PropValue]]] = []
        errors: list[tuple[Transport, BaseException]] | None = None
        skipped = 0

        while qi < n_cands and pending:
            idx_used = qi
            t = cands[qi]
            qi += 1
            sn_t = snames_t[idx_used] if use_snames else self.stats_name(t)
            ok_acq, d_probe, t_probe = self._acquire_path(t, did, sn_t)
            if not ok_acq:
                skipped += 1
                self._bump(t, did, "skipped_open", op="write")
                continue
            batch = list(pending) if pending is send else pending
            attempt_pvs: dict[PropKey, PropValue] | None = None

            async def _attempt_write(tr: Transport, *, _batch: list[PropValue] = batch) -> list[PropValue]:
                nonlocal attempt_pvs
                raw_res = await tr.set_props(_batch)
                raw = raw_res if isinstance(raw_res, list) else list(raw_res)
                if len(_batch) == 1 and len(raw) == 1 and raw[0].key == _batch[0].key:
                    v = _batch[0]
                    pv = raw[0]
                    if is_write_ok(pv.code):
                        return raw
                    attempt_pvs = {
                        v.key: PropValue(
                            key=v.key,
                            value=pv.value if pv.value is not None else v.value,
                            code=pv.code,
                            source=pv.source or tr.kind,
                        )
                    }
                    codes = [pv.code]
                else:
                    by_k = {pv.key: pv for pv in raw}
                    ok_n = 0
                    codes = []
                    for v in _batch:
                        pv = by_k.get(v.key)
                        if pv is not None:
                            if is_write_ok(pv.code):
                                ok_n += 1
                            else:
                                codes.append(pv.code)
                    if ok_n > 0:
                        return raw
                    attempt_pvs = {}
                    for v in _batch:
                        pv = by_k.get(v.key)
                        if pv is not None:
                            attempt_pvs[v.key] = PropValue(
                                key=v.key,
                                value=pv.value if pv.value is not None else v.value,
                                code=pv.code,
                                source=pv.source or tr.kind,
                            )
                if codes and all(
                    c in _UNSUPPORTED_CODES or (is_cloud(tr.kind) and c in _CLOUD_UNSUPPORTED_CODES)
                    for c in codes
                ):
                    raise NotSupported(f"{self.name_of(tr)}: write unsupported ({codes[0]})")
                # Only the cloud: its "offline" is about the device. A hub or LAN path that
                # reports it may itself be the broken leg, so those still count as failures.
                if is_cloud(tr.kind) and codes and all(c in DEVICE_OFFLINE_CODES for c in codes):
                    raise DeviceOffline(
                        f"{self.name_of(tr)}: device offline ({codes[0]})",
                        code=codes[0],
                    )
                bad_code = codes[0] if codes else ROUTER_ERROR
                raise TransportError(f"{self.name_of(tr)}: write failed (code {bad_code})")

            attempt_entered = False
            try:
                has_next = qi < n_cands and self._has_usable_next(
                    did, cands, qi, snames_t if use_snames else None
                )
                to, th = self._timeout_and_th(t, did, "write", has_next, sn_t)
                attempt_entered = True
                res = await self._attempt(
                    t, did, _attempt_write, "write", to,
                    _sname=sn_t, _th=th, _is_probe=d_probe, _t_probe=t_probe,
                )
            except asyncio.CancelledError:
                self._bump(t, did, "cancelled", op="write")
                raise
            except NotSupported:
                if attempt_pvs:
                    if failed_pvs is None:
                        failed_pvs = {}
                    for v in batch:
                        if v.key in attempt_pvs:
                            failed_pvs[v.key] = attempt_pvs[v.key]
                continue
            except Exception as exc:
                if errors is None:
                    errors = []
                errors.append((t, exc))
                _LOG.debug("set_props %s via %s failed: %s", did, self.name_of(t), type(exc).__name__)
                if attempt_pvs:
                    if failed_pvs is None:
                        failed_pvs = {}
                    for v in batch:
                        if v.key in attempt_pvs and v.key not in failed_pvs:
                            failed_pvs[v.key] = attempt_pvs[v.key]
                if _is_timeout(exc) or _is_ambiguous(exc):
                    cuts.append((t, self._clock()))
                continue
            finally:
                if not attempt_entered:
                    self._release_path(t, did, d_probe, t_probe, sn_t)

            if len(batch) == 1 and len(res) == 1 and res[0].key == batch[0].key:
                v = batch[0]
                pv = res[0]
                norm = PropValue(
                    key=v.key,
                    value=pv.value if pv.value is not None else v.value,
                    code=pv.code,
                    source=pv.source or t.kind,
                    origin=CLIENT_FILLED_ORIGIN if pv.value is None else pv.origin,
                )
                landed[v.key] = norm
                landed_batches.append((t, [v], [norm]))
                pending = []
                continue
            by_k = {pv.key: pv for pv in res}
            t_send: list[PropValue] = []
            t_res: list[PropValue] = []
            next_pending: list[PropValue] = []
            for v in batch:
                pv = by_k.get(v.key)
                if pv is not None and is_write_ok(pv.code):
                    norm = PropValue(
                        key=v.key,
                        value=pv.value if pv.value is not None else v.value,
                        code=pv.code,
                        source=pv.source or t.kind,
                        origin=CLIENT_FILLED_ORIGIN if pv.value is None else pv.origin,
                    )
                    landed[v.key] = norm
                    t_send.append(v)
                    t_res.append(norm)
                else:
                    if failed_pvs is None:
                        failed_pvs = {}
                    failed_pvs[v.key] = PropValue(
                        key=v.key,
                        value=v.value,
                        code=pv.code if pv is not None else ROUTER_ERROR,
                        source=(pv.source if pv is not None and pv.source else t.kind),
                    )
                    next_pending.append(v)
            if t_res:
                landed_batches.append((t, t_send, t_res))
            pending = next_pending

        if pending:
            if not landed:
                if not failed_pvs or errors:
                    self._route_failed("set_props", did, errors or [], skipped)
                # Every path returned an explicit per-prop rejection (e.g. -4003) without transport errors.
                return {v.key: failed_pvs[v.key] for v in send}, []
            for v in pending:
                landed[v.key] = (failed_pvs.get(v.key) if failed_pvs is not None else None) or PropValue(
                    key=v.key, value=v.value, code=ROUTER_ERROR
                )
        return landed, landed_batches
    async def _wait_writes(self, did: str) -> None:
        b = self._open_batch.get(did)
        if b is not None:
            self._kick(b)
        last = self._last_batch.get(did)
        if last is not None and not last.done.done():
            await asyncio.shield(last.done)
    # ------------------------------------------------------------ ordering guard
    def _guard_landed(self, did: str, send: list[PropValue], res: list[PropValue],
                      t: Transport, cuts: list[tuple[Transport, float]], sent_at: float) -> None:
        """Bookkeeping after a write for ``did`` (routed at ``sent_at``) landed on ``t``."""
        if self._stopped:
            return
        now = self._clock()
        ok = {pv.key for pv in res if is_write_ok(pv.code)}
        gs = self._guards.get(did)
        if gs:
            for g in gs.values():
                if now > g.until:
                    continue
                for v in send:
                    if v.key in g.cut and v.key in ok:
                        g.newest[v.key] = (v.value, sent_at)   # reports from here count
        for ct, ts in cuts:
            if ct is t:
                continue
            name = self.name_of(ct)
            until = ts + (self.config.timeout_for(ct.kind) or _NO_CAP_HOLD)
            gs = self._guards.setdefault(did, {})
            g = gs.get(name)
            if g is None:
                g = gs[name] = _WriteGuard(did=did, path=name, until=until,
                                           cut={v.key: v.value for v in send})
                self._bump_did(did)
            else:
                g.until = max(g.until, until)
                g.cut.update({v.key: v.value for v in send})
                for v in send:
                    g.newest.pop(v.key, None)
            if g.handle is not None:
                g.handle.cancel()
            g.handle = asyncio.get_running_loop().call_later(
                max(0.0, g.until - self._clock()), self._end_guard, g)
    def _guard_seen(self, pv: PropValue, *, seen_at: float | None = None) -> None:
        gs = self._guards.get(pv.key.did)
        if not gs:
            return
        now = self._clock() if seen_at is None else seen_at
        for g in gs.values():
            if pv.key in g.cut:
                g.seen[pv.key] = (pv.value, now)
    def _end_guard(self, g: _WriteGuard) -> None:
        """Lift the guard; re-send the newest values the cut write could have clobbered."""
        if self._stopped:
            return
        gs = self._guards.get(g.did)
        if gs is None or gs.get(g.path) is not g:
            return
        del gs[g.path]
        if not gs:
            del self._guards[g.did]
        self._bump_did(g.did)
        if g.handle is not None:
            g.handle.cancel()
            g.handle = None
        resend: list[PropValue] = []
        for k, (val, ts) in g.newest.items():
            old = g.cut.get(k)
            if _same_val(val, old):
                continue                     # a late landing writes the same value
            seen = g.seen.get(k)
            if seen is not None and seen[1] >= ts and not _same_val(seen[0], old):
                continue                     # device already shows newest, or a physical change
            resend.append(PropValue(key=k, value=val))
        if not resend:
            return
        self.resent_writes += 1
        _LOG.debug("re-sending %d value(s) to %s after a cut write on %s", len(resend), g.did, g.path)
        fut = self._enqueue_write(g.did, resend, force=True)
        fut.add_done_callback(lambda f: f.cancelled() or f.exception())
    # ------------------------------------------------------------ actions
    async def call_action(self, call: ActionCall) -> dict:
        if call.did in self._open_batch or call.did in self._last_batch:
            await self._wait_writes(call.did)

        async def _call(tr: Transport) -> dict:
            try:
                res = await tr.call_action(call)
            except (NotSupported, AmbiguousTransportError):
                raise
            except TimeoutError as exc:
                raise AmbiguousTransportError(f"{self.name_of(tr)}: action timed out") from exc
            except TransportError as exc:
                code = getattr(exc, "code", None)
                if isinstance(code, int) and not isinstance(code, bool):
                    if code in _ACTION_UNSUPPORTED_CODES or (
                        is_cloud(tr.kind) and code in _CLOUD_UNSUPPORTED_CODES
                    ):
                        raise NotSupported(f"{self.name_of(tr)}: action unsupported ({code})") from exc
                    if code in _AMBIGUOUS_ACTION_CODES:
                        raise AmbiguousTransportError(
                            f"{self.name_of(tr)}: action ambiguous ({code})"
                        ) from exc
                raise
            if not isinstance(res, dict):
                raise TransportError(f"{self.name_of(tr)}: invalid action reply")
            code = _action_error_code(res)
            if code is not None:
                if code in _ACTION_UNSUPPORTED_CODES or (
                    is_cloud(tr.kind) and code in _CLOUD_UNSUPPORTED_CODES
                ):
                    raise NotSupported(f"{self.name_of(tr)}: action unsupported ({code})")
                if code in _AMBIGUOUS_ACTION_CODES:
                    raise AmbiguousTransportError(f"{self.name_of(tr)}: action ambiguous ({code})")
                raise TransportError(f"{self.name_of(tr)}: action failed (code {code})")
            return res

        res, _ = await self._route(
            call.did, "call_action", _call, timeout_failover=False)
        return res
