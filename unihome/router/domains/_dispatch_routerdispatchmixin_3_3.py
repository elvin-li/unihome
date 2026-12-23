# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'dispatch' == '__init__' else _il.import_module('.dispatch', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

class _RouterDispatchMixinSplitMixin3:
    __slots__ = ()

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
                if _is_timeout(exc):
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
