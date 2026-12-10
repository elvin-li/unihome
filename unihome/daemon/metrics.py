"""Tiny Prometheus text-format registry (counters, gauges, one histogram type)."""
from __future__ import annotations

import bisect
import math
import time
from collections.abc import Callable, Iterable

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)

Labels = tuple[tuple[str, str], ...]


def _lbl(labels: dict[str, str] | None) -> Labels:
    if not labels:
        return ()
    if len(labels) == 1:
        return tuple(labels.items())
    return tuple(sorted(labels.items()))


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _fmt_labels(labels: Labels, extra: tuple[tuple[str, str], ...] = ()) -> str:
    items = labels + extra
    if not items:
        return ""
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in items) + "}"


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


class Metrics:
    __slots__ = ("_counters", "_gauge_fns", "_help", "_hists", "_start")

    def __init__(self) -> None:
        self._counters: dict[str, dict[Labels, float]] = {}
        self._hists: dict[str, dict[Labels, list[float]]] = {}  # counts..., sum
        self._help: dict[str, str] = {}
        self._gauge_fns: list[tuple[str, str, Callable[[], Iterable[tuple[dict[str, str], float]]]]] = []
        self._start = time.monotonic()

    def describe(self, name: str, text: str) -> None:
        self._help[name] = text

    def inc(self, name: str, labels: dict[str, str] | None = None, by: float = 1.0) -> None:
        if not math.isfinite(by):
            return
        d = self._counters.get(name)
        if d is None:
            d = self._counters[name] = {}
        k = _lbl(labels)
        d[k] = d.get(k, 0.0) + by

    def observe(self, name: str, seconds: float, labels: dict[str, str] | None = None) -> None:
        if not math.isfinite(seconds):
            return
        val = max(0.0, float(seconds))
        d = self._hists.get(name)
        if d is None:
            d = self._hists[name] = {}
        k = _lbl(labels)
        row = d.get(k)
        if row is None:
            row = d[k] = [0.0] * (len(LATENCY_BUCKETS) + 2)  # buckets, +Inf count, sum
        row[bisect.bisect_left(LATENCY_BUCKETS, val)] += 1
        row[-1] += val

    def gauge_fn(self, name: str, help_text: str,
                 fn: Callable[[], Iterable[tuple[dict[str, str], float]]]) -> None:
        """Register a gauge computed at scrape time (labels, value) pairs."""
        self._gauge_fns.append((name, help_text, fn))

    def counter_value(self, name: str, labels: dict[str, str] | None = None) -> float:
        return self._counters.get(name, {}).get(_lbl(labels), 0.0)

    def hist_count(self, name: str, labels: dict[str, str] | None = None) -> int:
        row = self._hists.get(name, {}).get(_lbl(labels))
        return int(sum(row[:-1])) if row else 0

    def render(self) -> str:
        out: list[str] = []
        for name in sorted(self._counters):
            if name in self._help:
                out.append(f"# HELP {name} {self._help[name]}")
            out.append(f"# TYPE {name} counter")
            for labels, v in sorted(self._counters[name].items()):
                out.append(f"{name}{_fmt_labels(labels)} {_num(v)}")
        for name in sorted(self._hists):
            if name in self._help:
                out.append(f"# HELP {name} {self._help[name]}")
            out.append(f"# TYPE {name} histogram")
            for labels, row in sorted(self._hists[name].items()):
                cum = 0.0
                for bound, cnt in zip(LATENCY_BUCKETS, row, strict=False):
                    cum += cnt
                    out.append(f"{name}_bucket{_fmt_labels(labels, (('le', _num(bound)),))} {_num(cum)}")
                cum += row[len(LATENCY_BUCKETS)]
                out.append(f"{name}_bucket{_fmt_labels(labels, (('le', '+Inf'),))} {_num(cum)}")
                out.append(f"{name}_sum{_fmt_labels(labels)} {row[-1]:.6f}")
                out.append(f"{name}_count{_fmt_labels(labels)} {_num(cum)}")
        out.append("# TYPE unihome_uptime_seconds gauge")
        out.append(f"unihome_uptime_seconds {time.monotonic() - self._start:.1f}")
        for name, help_text, fn in self._gauge_fns:
            try:
                rows = list(fn())
            except Exception:  # a broken collector must not break the scrape
                continue
            out.append(f"# HELP {name} {help_text}")
            out.append(f"# TYPE {name} gauge")
            for labels, v in rows:
                out.append(f"{name}{_fmt_labels(_lbl(labels))} {_num(v)}")
        return "\n".join(out) + "\n"
