"""Bus event observation, route snapshots, explain(), latency seed export/import, and metrics."""
from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from unihome.core.types import Event, PropKey, PropValue, TransportKind
from unihome.transports.base import Transport

from ..breaker import BreakerState
from ..config import is_cloud
from ..metrics import PathStats
from ..router import OPS, _ALL_KINDS, _ORDER_OPS, _ZERO_PATH_SNAPSHOT, _r, _reason

if TYPE_CHECKING:
    from ..router import TransportRouter


class RouterDiagnosticsMixin:
    """EventBus subscribers, explain/snapshot introspection, and warm-start latency seeding."""

    def _matches_origin(self, t: Transport, origin: Any) -> bool:
        if t is origin:
            return True
        if getattr(t, "bridge", None) is origin or getattr(t, "_bridge", None) is origin:
            return True
        if isinstance(origin, str) and origin:
            iid = getattr(getattr(t, "health", None), "instance_id", "")
            if iid and iid == origin:
                return True
            if self.name_of(t) == origin:
                return True
        return False

    def _on_availability(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        origin = None if type(payload) is tuple else getattr(payload, "origin", None)
        for t in self._by_kind.get(source, ()):
            if origin is not None and not self._matches_origin(t, origin):
                continue
            sn = self.stats_name(t)
            base_n = self._names[id(t)]
            if online:
                tbr = self._transport_breakers.get(sn)
                if tbr is not None:
                    tbr.record_success()
                recovered_any = False
                for k in list(self._breakers_by_did.get(did, ())):
                    bn = k[0]
                    if bn == base_n or bn.startswith(base_n + "@"):
                        br = self._breakers.get(k)
                        if br is None:
                            continue
                        if br.state is not BreakerState.CLOSED:
                            recovered_any = True
                        br.record_success()
                if recovered_any:
                    self._clear_demotion(t, did)
                    self._bump_did(did)
            else:
                self._breaker(t, did, sn).force_open()
                self._bump_did(did)

    def _seen_push(self, kind: Any, did: Any, *, origin: Any = None) -> float | None:
        if (type(kind) is not TransportKind and not isinstance(kind, TransportKind)) or type(did) is not str:
            return None
        if origin == "ble_virtual":
            origin = None
        ts_of_kind = self._by_kind.get(kind, ())
        matched_names: list[str] | None = None
        extra_name: str | None = None
        if len(ts_of_kind) == 1:
            t = ts_of_kind[0]
            reaches = self._reaches(t, did)
            if reaches:
                push_for = self._is_push_for(t, did)
                if not push_for:
                    return None
                if origin is None or self._matches_origin(t, origin):
                    extra_name = self._names[id(t)]
            else:
                if not self._is_push(t):
                    return None
                if origin is None or self._matches_origin(t, origin):
                    extra_name = self._names[id(t)]
        elif ts_of_kind:
            found_reach = False
            push_reach = False
            push_any = False
            matched_list: list[str] = []
            fallback_list: list[str] = []
            for t in ts_of_kind:
                reaches = self._reaches(t, did)
                if reaches:
                    found_reach = True
                    push_for = self._is_push_for(t, did)
                    if push_for:
                        push_reach = True
                else:
                    push_for = False
                is_p = push_for if reaches else self._is_push(t)
                if is_p:
                    push_any = True
                if origin is not None:
                    if self._matches_origin(t, origin):
                        matched_list.append(self._names[id(t)])
                elif reaches and push_for:
                    matched_list.append(self._names[id(t)])
                elif is_p:
                    fallback_list.append(self._names[id(t)])
            if found_reach:
                if not push_reach:
                    return None
            elif not push_any:
                return None
            matched_names = matched_list or fallback_list

        now = self._clock()
        fresh_s = self.config.push_fresh_s
        push = self._push
        k = (kind, did)
        prev = push.get(k)
        push[k] = (now, (prev[1] if prev else 0) + 1)
        bumped = prev is None or now - prev[0] > fresh_s
        if extra_name is not None:
            k2 = (extra_name, did)
            prev2 = push.get(k2)
            push[k2] = (now, (prev2[1] if prev2 else 0) + 1)
            if prev2 is None or now - prev2[0] > fresh_s:
                bumped = True
        elif matched_names:
            for key_src in matched_names:
                k2 = (key_src, did)
                prev2 = push.get(k2)
                push[k2] = (now, (prev2[1] if prev2 else 0) + 1)
                if prev2 is None or now - prev2[0] > fresh_s:
                    bumped = True
        if bumped:
            self._bump_did(did)
        rks = self._reads_by_did.pop(did, None)
        if rks:
            for rk in rks:
                self._reads.pop(rk, None)
        self._last_push_did[did] = now
        self._touch_did(did)
        if len(push) > 65536:          # bound memory: drop the oldest half
            for key, _ in sorted(push.items(), key=lambda kv: kv[1][0])[:32768]:
                del push[key]
        if len(self._last_push_did) > 65536:
            for d_old, _ in sorted(self._last_push_did.items(), key=lambda kv: kv[1])[:32768]:
                del self._last_push_did[d_old]
        return now

    def _note_confirmed(self, key: PropKey, value: Any, source: TransportKind | None) -> None:
        now = self._clock()
        confirmed = self._confirmed
        confirmed.pop(key, None)
        confirmed[key] = (value, now, source)
        self._confirmed_by_did.setdefault(key.did, set()).add(key)
        if len(confirmed) > 65536:
            win = self.config.write_noop_window
            if win > 0:
                cut = now - win
                for k in [k for k, v in confirmed.items() if v[1] < cut]:
                    del confirmed[k]
                    s = self._confirmed_by_did.get(k.did)
                    if s is not None:
                        s.discard(k)
                        if not s:
                            del self._confirmed_by_did[k.did]
            if len(confirmed) > 65536:
                from itertools import islice
                drop_n = len(confirmed) // 2
                for k in tuple(islice(confirmed, drop_n)):
                    del confirmed[k]
                    s = self._confirmed_by_did.get(k.did)
                    if s is not None:
                        s.discard(k)
                        if not s:
                            del self._confirmed_by_did[k.did]

    def _forget_confirmed(self, key: PropKey) -> None:
        if self._confirmed.pop(key, None) is not None:
            s = self._confirmed_by_did.get(key.did)
            if s is not None:
                s.discard(key)
                if not s:
                    del self._confirmed_by_did[key.did]

    def _on_prop(self, pv: Any) -> None:
        if type(pv) is PropValue or isinstance(pv, PropValue):
            src = pv.source
            origin = getattr(pv, "origin", None)
            pushed_at = self._seen_push(src, pv.key.did, origin=origin) if src is not None else None
            if pv.code == 0:
                if self._guards:
                    self._guard_seen(pv)
                if self.config.write_noop_window > 0 and pushed_at is not None:
                    self._note_confirmed(pv.key, pv.value, src)

    def _on_event(self, ev: Any) -> None:
        if not isinstance(ev, Event):
            return
        now = self._seen_push(ev.source, ev.did, origin=getattr(ev, "origin", None))
        if now is None:
            return
        # lateness of this path against the first path that delivered the same event
        key = (ev.did, ev.siid, ev.eiid)
        rec = self._recent_events.get(key)
        late = 0.0
        if rec is not None and now - rec[0] <= self.config.event_dup_window:
            if ev.source in rec[1]:
                rec = None                   # same path again: a new event
            else:
                rec[1].add(ev.source)
                late = (now - rec[0]) * 1000.0
        else:
            rec = None
        if rec is None:
            if self._recent_events.pop(key, None) is None:
                self._recent_events_known += 1
            self._recent_events[key] = (now, {ev.source})
            self._recent_events_by_did.setdefault(ev.did, set()).add(key)
            if len(self._recent_events) > 4096:
                cut = now - self.config.event_dup_window
                for k2 in [k2 for k2, v in self._recent_events.items() if v[0] < cut]:
                    del self._recent_events[k2]
                    self._recent_events_known -= 1
                    s_ev = self._recent_events_by_did.get(k2[0])
                    if s_ev is not None:
                        s_ev.discard(k2)
                        if not s_ev:
                            del self._recent_events_by_did[k2[0]]
                if len(self._recent_events) > 4096:
                    from itertools import islice
                    drop_n = len(self._recent_events) // 2
                    for k2 in tuple(islice(self._recent_events, drop_n)):
                        del self._recent_events[k2]
                        self._recent_events_known -= 1
                        s_ev = self._recent_events_by_did.get(k2[0])
                        if s_ev is not None:
                            s_ev.discard(k2)
                            if not s_ev:
                                del self._recent_events_by_did[k2[0]]
        s = self._ostats(ev.source.value, ev.did, "event")
        s.ok += 1
        s.add_latency(late)

    # ------------------------------------------------------------ web panel
    def path_summary(self, t: Transport, did: str, name: str | None = None) -> tuple[float | None, bool]:
        """Fast ``(p50_ms, is_circuit_open)`` lookup for one transport on ``did`` without building
        full per-op snapshots."""
        sname = name if name else self.stats_name(t)
        ps = self._path_stats.get((sname, did))
        br = self._breakers.get((sname, did))
        tbr = self._transport_breakers.get(sname)
        is_open = (br is not None and br.state is BreakerState.OPEN) or (
            tbr is not None and tbr.state is BreakerState.OPEN
        )
        return (ps.p50() if ps is not None else None), is_open

    def _event_sources(self, did: str, now: float) -> list[dict[str, Any]]:
        if not self._push:
            return []
        fresh_s = self.config.push_fresh_s
        sources = []
        for k in _ALL_KINDS:
            hit = self._push.get((k, did))
            if hit is None:
                continue
            ts, n = hit
            es = self._op_stats.get((k.value, did, "event"))
            sources.append({
                "name": k.value, "kind": k.value, "local": not is_cloud(k), "pushes": n,
                "events": es.ok if es else 0,
                "late_p50_ms": _r(es.p50()) if es else None,
                "late_p95_ms": _r(es.p95()) if es else None,
                "last_age_s": round(now - ts, 1),
                "fresh": now - ts <= fresh_s,
            })
        if len(sources) > 1:
            sources.sort(key=lambda r: (not r["fresh"], r["late_p50_ms"] if r["late_p50_ms"] is not None
                                        else 1e18, r["last_age_s"]))
        return sources

    def _snapshot_one(self, did: str, custom_explain: bool) -> dict[str, Any]:
        if custom_explain:
            cands = self.candidates(did)
            best = cands[0] if cands else None
            sname_b = self.stats_name(best) if best else None
            ps = self._path_stats.get((sname_b, did)) if sname_b else None
            br = self._breakers.get((sname_b, did)) if sname_b else None
            p50_val = ps.p50() if ps is not None else None
            if p50_val is None and best is not None:
                p50_val = self._transport_rtt(best)
            row = {
                "path": self.name_of(best) if best else None,
                "kind": best.kind.value if best else None,
                "channel": self.channel_of(best) if best else None,
                "p50_ms": p50_val,
                "p95_ms": ps.p95() if ps else None,
                "circuit": (br.state.value if br else BreakerState.CLOSED.value) if best else None,
                "fallbacks": [self.name_of(t) for t in cands[1:]],
                "pinned": self._pins.get(did),
            }
            ex = self.explain(did)
            row["badge"] = ex["badge"]
            row["reason"] = ex["reason"]
            return row

        reach_meta = self._compute_reach_meta(did)
        meta_by_tid = {m[1]: m for m in reach_meta}
        read_why: dict[int, list[str]] = defaultdict(list)
        read_order = self._order(did, "read", read_why, _reach_meta=reach_meta)
        best = read_order[0][0] if read_order else None
        if best is not None:
            _, _tid_b, best_name, _cloud_b, _kind_b, best_ch, best_sname, _st_b, _sb_b = meta_by_tid[id(best)]
            ps = self._path_stats.get((best_sname, did))
            br = self._breakers.get((best_sname, did))
            p50_val = ps.p50() if ps is not None else None
            if p50_val is None:
                p50_val = self._transport_rtt(best)
            row = {
                "path": best_name,
                "kind": best.kind.value,
                "channel": best_ch,
                "p50_ms": p50_val,
                "p95_ms": ps.p95() if ps is not None else None,
                "circuit": br.state.value if br is not None else BreakerState.CLOSED.value,
                "fallbacks": [meta_by_tid[id(t)][2] for t, _ in read_order[1:]],
                "pinned": self._pins.get(did),
            }
        else:
            best_name = None
            row = {
                "path": None,
                "kind": None,
                "channel": None,
                "p50_ms": None,
                "p95_ms": None,
                "circuit": None,
                "fallbacks": [],
                "pinned": self._pins.get(did),
            }
        if read_order:
            write_why: dict[int, list[str]] = defaultdict(list)
            write_order = self._order(did, "write", write_why, _reach_meta=reach_meta)
            if write_order:
                op_used, chosen_order, chosen_why = "write", write_order, write_why
            else:
                op_used, chosen_order, chosen_why = "read", read_order, read_why
            t0, _ = chosen_order[0]
            _, tid0, t0_name, t0_cloud, t0_kind, _ch0, t0_sname, _st0, _sb0 = meta_by_tid[id(t0)]
            codes0 = list(chosen_why[tid0])
            p50_0, src0 = self._latency_src(t0, did, "p50", op_used, t0_sname)
            if not codes0:
                codes0.append("priority")
            if src0 == "none":
                codes0.append("unmeasured")
            if (
                op_used == "write"
                and best_name == t0_name
                and "push_fresh" in read_why[id(best)]
            ):
                codes0.append("push_fresh")
            main_local = not t0_cloud
            rmain = {
                "name": t0_name,
                "kind": t0_kind.value,
                "local": main_local,
                "why": codes0,
                "p50_ms": _r(p50_0),
            }
            if main_local:
                rest_paths: list[dict[str, Any]] = []
            else:
                rest_paths = [
                    {
                        "name": meta_by_tid[id(tr)][2],
                        "local": not meta_by_tid[id(tr)][3],
                        "why": chosen_why[id(tr)],
                    }
                    for tr, _ in chosen_order[1:]
                ]
            row["badge"] = "local" if main_local else "cloud"
            row["reason"] = _reason(op_used, rmain, {op_used: {"paths": [rmain, *rest_paths]}})
            return row

        sources = self._event_sources(did, self._clock())
        if sources:
            s0 = sources[0]
            row["badge"] = "local" if s0["local"] else "cloud"
            row["reason"] = _reason("event", s0, {"event": {"sources": sources}})
        else:
            row["badge"] = None
            row["reason"] = _reason("no_path", None, None)
        return row

    def snapshot(self, dids: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
        """Per device: the path the router would use now and its latency.

        ``dids`` defaults to every device the router has routed so far.
        ``{did: {"path": name | None, "kind": str | None, "p50_ms", "p95_ms",
        "circuit": "closed"|"open"|"half_open"|None, "fallbacks": [names],
        "pinned": name | None, "badge": "local"|"cloud"|None, "reason": {...}}}``
        (``badge`` / ``reason`` as in ``explain``). Pinned devices are always included.
        Sync and I/O-free, safe to call from a web handler.
        """
        if dids is None:
            seen: dict[str, None] = {}
            for _, d in self._path_stats:
                seen.setdefault(d, None)
            for _, d in self._breakers:
                seen.setdefault(d, None)
            for d in self._pins:
                seen.setdefault(d, None)
            dids = seen
        custom_explain = "explain" in self.__dict__ or type(self).explain is not TransportRouter.explain
        prev_memo = self._stall_memo
        self._stall_memo = {}
        try:
            return {did: self._snapshot_one(did, custom_explain) for did in dids}
        finally:
            self._stall_memo = prev_memo

    # ------------------------------------------------------------ explain
    def explain(self, did: str) -> dict[str, Any]:
        """Why the router picks what it picks for ``did``, per operation. For the panel badge.

        Returns::

            {"did", "pinned", "badge": "local" | "cloud" | None,
             "path", "kind",            # first path for writes (control), else read, else push
             "reason": {"code", "text_en", "text_zh"},
             "ops": {"read" | "write" | "action": {"order": [name], "paths": [row]},
                     "event": {"order": [name], "sources": [source row]}}}

        A path row has ``name kind local rank circuit why p50_ms p95_ms latency_from
        samples fail_rate timeout_s timeout_from hedge_s push``. ``why`` codes: ``pinned``,
        ``push_fresh``, ``faster`` (moved ahead by the 2x rule), ``demoted_failures``,
        ``stalled`` (attempt pending past its adaptive timeout), ``write_guard`` (writes skip
        it after a cut write), ``circuit_open``, ``priority`` (kept its place), ``unmeasured``. A source row has
        ``name kind local events late_p50_ms late_p95_ms last_age_s``. Sync, I/O-free.
        """
        c = self.config
        now = self._clock()
        reach_meta = self._compute_reach_meta(did)
        meta_by_tid = {m[1]: m for m in reach_meta}
        ops: dict[str, Any] = {}
        for op in ("read", "write", "action"):
            why: dict[int, list[str]] = defaultdict(list)
            order = self._order(did, op, why, _reach_meta=reach_meta)
            rows = []
            for rank, (t, st) in enumerate(order):
                _, tid, tname, cloud, kind, ch, sname, _st, _sb = meta_by_tid[id(t)]
                codes = why[tid]
                p50, src = self._latency_src(t, did, "p50", op, sname)
                if not codes:
                    codes.append("priority")
                if src == "none":
                    codes.append("unmeasured")
                has_next = rank + 1 < len(order) and order[rank + 1][1] is not BreakerState.OPEN
                to, to_src = self._timeout_src(t, did, op, has_next, sname)
                hedge = (self._hedge_delay(t, did, op, _sname=sname)
                         if op == "read" and c.hedge_reads and has_next
                         and self._hedge_allowed_for(t, did)
                         and self._may_hedge(order[rank + 1][0], did) and self._has_tail(t, did, _sname=sname)
                         else None)
                fr = self._fail_rate(t, did, op, sname)
                ps = self._op_stats.get((sname, did, op))
                rows.append({
                    "name": tname, "kind": kind.value, "channel": ch,
                    "local": not cloud,
                    "rank": rank, "circuit": st.value, "why": list(codes),
                    "p50_ms": _r(p50), "p95_ms": _r(self._latency(t, did, "p95", op, sname)),
                    "latency_from": src, "samples": ps.samples if ps else 0,
                    "fail_rate": None if fr is None else round(fr, 3),
                    "timeout_s": None if to is None else round(to, 3), "timeout_from": to_src,
                    "hedge_s": None if hedge is None else round(hedge, 4),
                    "push": self._push_fresh(t, did, tname) if op == "read" else self._is_push_for(t, did),
                })
            ops[op] = {"order": [r["name"] for r in rows], "paths": rows}
        sources = self._event_sources(did, now)
        ops["event"] = {"order": [r["name"] for r in sources], "sources": sources}

        main, op_used = None, None
        for op in ("write", "read"):
            if ops[op]["paths"]:
                main, op_used = ops[op]["paths"][0], op
                break
        if main is None and sources:
            main, op_used = sources[0], "event"
        out: dict[str, Any] = {"did": did, "pinned": self._pins.get(did), "ops": ops,
                               "badge": None, "path": None, "kind": None,
                               "reason": _reason("no_path", None, None)}
        if main is not None:
            rmain = main
            rd = ops["read"]["paths"]
            if op_used == "write" and rd and rd[0]["name"] == main["name"] and "push_fresh" in rd[0]["why"]:
                # same path serves state by push: say so (writes never rank by push)
                rmain = {**main, "why": [*main["why"], "push_fresh"]}
            out.update(badge="local" if main["local"] else "cloud", path=main["name"], kind=main["kind"],
                       reason=_reason(op_used, rmain, ops))
        return out

    # ------------------------------------------------------------ metrics
    def export_latency_seeds(
        self,
        max_devices: int = 1024,
        *,
        include_ops: bool = False,
        include_saved_at: bool = False,
    ) -> dict[str, Any]:
        """Export per-device, per-path p50 latency seeds (ms) for warm-start persistence.

        When ``include_ops`` is True, exports per-op maps ``{sname: {op: ms}}``;
        when ``include_saved_at`` is True, wraps the result with ``{"saved_at": ..., "seeds": ...}``.
        """
        if max_devices <= 0:
            return {}
        if include_ops:
            by_did_ops: dict[str, dict[str, dict[str, float]]] = {}
            for (sname, did, op), ps in self._op_stats.items():
                if not did or not sname or op not in _ORDER_OPS or ps.samples < 1:
                    continue
                p50 = ps.p50()
                if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                    continue
                by_did_ops.setdefault(did, {}).setdefault(sname, {})[op] = max(0.01, round(float(p50), 2))
            for (sname, did), ps in self._path_stats.items():
                if not did or not sname or ps.samples < 1:
                    continue
                if sname in by_did_ops.get(did, {}):
                    continue
                p50 = ps.p50()
                if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                    continue
                by_did_ops.setdefault(did, {}).setdefault(sname, {})["read"] = max(0.01, round(float(p50), 2))
            if not by_did_ops:
                return {}
            out_ops: dict[str, dict[str, dict[str, float]]] = {}
            for did in reversed(self._tracked_dids):
                paths = by_did_ops.pop(did, None)
                if paths:
                    out_ops[did] = paths
                    if len(out_ops) >= max_devices:
                        break
            if len(out_ops) < max_devices:
                for did, paths in reversed(list(by_did_ops.items())):
                    out_ops[did] = paths
                    if len(out_ops) >= max_devices:
                        break
            return {"saved_at": time.time(), "seeds": out_ops} if include_saved_at else out_ops

        by_did: dict[str, dict[str, float]] = {}
        for (sname, did), ps in self._path_stats.items():
            if not did or not sname or ps.samples < 1:
                continue
            p50 = ps.p50()
            if p50 is None or not math.isfinite(p50) or p50 <= 0.0 or p50 > 5000.0:
                continue
            by_did.setdefault(did, {})[sname] = max(0.01, round(float(p50), 2))
        if not by_did:
            return {}
        out: dict[str, dict[str, float]] = {}
        for did in reversed(self._tracked_dids):
            paths = by_did.pop(did, None)
            if paths:
                out[did] = paths
                if len(out) >= max_devices:
                    return {"saved_at": time.time(), "seeds": out} if include_saved_at else out
        for did, paths in reversed(list(by_did.items())):
            out[did] = paths
            if len(out) >= max_devices:
                break
        return {"saved_at": time.time(), "seeds": out} if include_saved_at else out

    @staticmethod
    def _seed_expired(saved_at: Any, max_age_s: float | None, now_wall: float) -> bool:
        if max_age_s is None or max_age_s <= 0 or saved_at is None:
            return False
        if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
            return False
        ts = float(saved_at)
        return not math.isfinite(ts) or (now_wall - ts) > max_age_s

    def seed_latencies(
        self,
        seeds: Mapping[str, Any],
        *,
        max_age_s: float | None = 86400.0 * 7,
    ) -> int:
        """Warm-seed per-device / per-op latency windows without inflating ``ok`` counters."""
        if not isinstance(seeds, Mapping):
            return 0
        now_wall = time.time()
        if "seeds" in seeds and isinstance(seeds.get("seeds"), Mapping):
            if self._seed_expired(seeds.get("saved_at"), max_age_s, now_wall):
                return 0
            seeds = seeds["seeds"]
        max_dids = self.config.max_tracked_devices if self.config.max_tracked_devices > 0 else 8192
        n_samples = max(1, min(int(self.config.min_samples), 3))
        seeded_pairs = 0
        seeded_dids = 0
        for did, by_path in seeds.items():
            if seeded_dids >= max_dids:
                break
            if not isinstance(did, str) or not did or not isinstance(by_path, Mapping):
                continue
            if self._seed_expired(by_path.get("saved_at"), max_age_s, now_wall):
                continue
            did_seeded = False
            for sname, ms_val in by_path.items():
                if not isinstance(sname, str) or not sname or sname == "saved_at":
                    continue
                if isinstance(ms_val, Mapping):
                    if self._seed_expired(ms_val.get("saved_at"), max_age_s, now_wall):
                        continue
                    op_map = ms_val.get("ops") if isinstance(ms_val.get("ops"), Mapping) else ms_val
                    for op_name, op_ms in op_map.items():
                        if op_name not in _ORDER_OPS:
                            continue
                        if isinstance(op_ms, bool) or not isinstance(op_ms, (int, float)):
                            continue
                        ms = float(op_ms)
                        if not math.isfinite(ms) or ms <= 0.0 or ms > 5000.0:
                            continue
                        cur_op = self._op_stats.get((sname, did, op_name))
                        if cur_op is not None and cur_op.samples > 0:
                            continue
                        ops = self._ostats(sname, did, op_name)
                        for _ in range(n_samples):
                            ops.add_latency(ms)
                        if op_name == "read":
                            cur = self._path_stats.get((sname, did))
                            if cur is None or cur.samples == 0:
                                ps = self._stats(sname, did)
                                for _ in range(n_samples):
                                    ps.add_latency(ms)
                        seeded_pairs += 1
                        did_seeded = True
                    continue
                if isinstance(ms_val, bool) or not isinstance(ms_val, (int, float)):
                    continue
                ms = float(ms_val)
                if not math.isfinite(ms) or ms <= 0.0 or ms > 5000.0:
                    continue
                cur = self._path_stats.get((sname, did))
                if cur is not None and cur.samples > 0:
                    continue
                cur_op = self._op_stats.get((sname, did, "read"))
                if cur_op is not None and cur_op.samples > 0:
                    continue
                ps = self._stats(sname, did)
                ops = self._ostats(sname, did, "read")
                for _ in range(n_samples):
                    ps.add_latency(ms)
                    ops.add_latency(ms)
                seeded_pairs += 1
                did_seeded = True
            if did_seeded:
                seeded_dids += 1
        return seeded_pairs

    def metrics(self, did: str | None = None) -> dict[str, Any]:
        """Per-path counters and p50/p95 latency (ms).

        Without ``did``: aggregated per transport path name. With ``did``: that
        device's paths, including circuit state and ``ops`` (per operation counters,
        latency and recent ``fail_rate``). A multi-channel path (see ``stats_name``) shows
        its current channel's numbers, ``channel``, and every channel it has used under
        ``channels`` (same shape, keyed by channel).
        """
        c = self.config
        if did is None:
            open_by_name: dict[str, int] = defaultdict(int)
            for (bn, _), b in self._breakers.items():
                if b.state is not BreakerState.CLOSED:
                    open_by_name[bn.partition("@")[0]] += 1
            chans_by_name: dict[str, dict[str, Any]] = defaultdict(dict)
            for k, v in self._name_stats.items():
                if "@" in k:
                    base_n, _, ch = k.partition("@")
                    chans_by_name[base_n][ch] = v.snapshot()
            out: dict[str, Any] = {}
            for t in self._transports:
                n = self.name_of(t)
                s = self._name_stats.get(self.stats_name(t))
                snap = s.snapshot() if s is not None else dict(_ZERO_PATH_SNAPSHOT)
                snap["open_circuits"] = open_by_name.get(n, 0)
                chans = chans_by_name.get(n, {})
                if chans or self.channel_of(t) is not None:
                    snap["channel"] = self.channel_of(t)
                    snap["channels"] = chans
                out[n] = snap
            return out
        now = self._clock()
        dev: dict[str, Any] = {}
        for t in self._transports:
            n = self.name_of(t)
            sname = self.stats_name(t)
            b = self._breakers.get((sname, did)) or self._breakers.get((n, did))
            seen_ch = self._multi_channels.get(n)
            chans = sorted(ch for ch in seen_ch if (ch, did) in self._path_stats) if seen_ch else []
            s = self._path_stats.get((sname, did))
            if s is None and b is None and not chans:
                continue

            def one(name: str, s: PathStats | None) -> dict[str, Any]:
                snap = s.snapshot() if s is not None else dict(_ZERO_PATH_SNAPSHOT)
                ops: dict[str, Any] = {}
                for op in OPS:
                    os_ = self._op_stats.get((name, did, op))
                    if os_ is not None:
                        o = os_.snapshot()
                        o["fail_rate"] = os_.fail_rate(now, c.failure_memory, 1)
                        ops[op] = o
                snap["ops"] = ops
                return snap

            snap = one(sname, s)
            snap["circuit"] = (b.state.value if b else BreakerState.CLOSED.value)
            if chans or self.channel_of(t) is not None:
                snap["channel"] = self.channel_of(t)
                snap["channels"] = {k.partition("@")[2]: one(k, self._path_stats.get((k, did))) for k in chans}
            dev[n] = snap
        return dev
