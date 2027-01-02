"""Per-model *behaviour* hints that are not entities: polling cadence, batch size,
properties that make a device unresponsive, spec type overrides, cloud quirks.

Transports and the router read these; nothing here touches the network.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Any

from unihome.core.customizes.names import _ref, first_prop, match_props, match_services
from unihome.core.customizes.store import Customizes, load_customizes
from unihome.core.spec import DeviceSpec
from unihome.core.values import safe_float

Ref = tuple[int, int]

_KNOWN_HINT_KEYS = frozenset({
    "miot_type",
    "interval_seconds",
    "chunk_properties",
    "parallel_updates",
    "unreadable_properties",
    "auto_cloud",
    "cloud_delay_update",
    "local_delay_update",
    "chunk_coordinators",
    "state_property",
    "exclude_miot_properties",
    "exclude_miot_services",
})


@dataclass(frozen=True, slots=True)
class PollChunk:
    """Properties that should be polled together every ``interval`` seconds."""

    interval: float
    props: tuple[Ref, ...]


@dataclass(slots=True)
class DeviceHints:
    model: str
    miot_type: str | None = None          # spec urn to use instead of the registry one
    poll_interval: float | None = None    # seconds between full polls
    batch_size: int | None = None         # max props per get_properties request (1 = one by one)
    chunks: tuple[PollChunk, ...] = ()
    parallel_updates: int | None = None   # max concurrent requests to this device
    state_property: Ref | None = None     # prop whose value defines "device is alive"
    unreadable: bool = False              # device lies about read access: never poll, rely on push
    auto_cloud: bool = False              # prefer cloud path for this model
    cloud_delay_update: float | None = None
    local_delay_update: float | None = None
    exclude_props: frozenset[Ref] = frozenset()   # never poll / expose
    stat_power_cost: dict[str, Any] = field(default_factory=dict)  # statistics source for energy
    extra: dict[str, Any] = field(default_factory=dict)            # other upstream keys, kept verbatim

    def poll_plan(self, spec: DeviceSpec) -> list[PollChunk]:
        """Chunks to poll, or every readable property as one chunk when the model has none.

        Excluded properties are removed. Chunk props that are not in the spec are dropped.
        """
        if self.unreadable:
            return []
        valid = {(p.siid, p.piid) for p in spec.iter_props() if p.readable or p.notifiable}
        valid -= self.exclude_props
        if self.chunks:
            out = []
            for c in self.chunks:
                refs = tuple(r for r in c.props if r in valid)
                if refs:
                    out.append(PollChunk(c.interval, refs))
            return out
        refs = tuple(sorted(r for r in valid if (spec.prop(*r) and spec.prop(*r).readable)))  # type: ignore[union-attr]
        interval = self.poll_interval or 0.0
        return [PollChunk(interval, refs)] if refs else []

    def batches(self, refs: tuple[Ref, ...], default: int = 16) -> list[tuple[Ref, ...]]:
        """Split ``refs`` into request sized groups."""
        n = max(1, self.batch_size or default)
        return [refs[i:i + n] for i in range(0, len(refs), n)]


def device_hints(
    spec: DeviceSpec | None,
    model: str,
    customizes: Customizes | None = None,
    *,
    allow_io: bool = True,
) -> DeviceHints:
    """Collect the behaviour hints for ``model``. ``spec`` may be None (names then stay unresolved)."""
    cz = customizes or load_customizes(allow_io=allow_io)
    opts = cz.model_options(model)
    h = DeviceHints(model=model)
    h.miot_type = opts.get("miot_type") or None
    h.poll_interval = safe_float(opts.get("interval_seconds"))
    cp = opts.get("chunk_properties")
    if cp is not None and not isinstance(cp, bool):
        with contextlib.suppress(TypeError, ValueError, OverflowError):
            h.batch_size = max(1, int(cp))
    pu = opts.get("parallel_updates")
    h.parallel_updates = int(pu) if isinstance(pu, int) and not isinstance(pu, bool) else None
    h.unreadable = bool(opts.get("unreadable_properties"))
    h.auto_cloud = bool(opts.get("auto_cloud"))
    h.cloud_delay_update = safe_float(opts.get("cloud_delay_update"))
    h.local_delay_update = safe_float(opts.get("local_delay_update"))
    h.stat_power_cost = {k: v for k, v in opts.items() if k.startswith("stat_power_cost") or k == "miio_prop_cal_day_power_cost_template"}

    h.extra = {k: v for k, v in opts.items() if k not in _KNOWN_HINT_KEYS and not k.startswith("stat_power_cost")}

    if spec is not None:
        excluded: set[Ref] = set()
        if opts.get("exclude_miot_properties"):
            excluded.update(_ref(p) for p in match_props(spec, opts["exclude_miot_properties"]))
        if opts.get("exclude_miot_services"):
            for s in match_services(spec, opts["exclude_miot_services"]):
                excluded.update((s.siid, i) for i in s.properties)
        h.exclude_props = frozenset(excluded)
        if opts.get("state_property"):
            p = first_prop(spec, str(opts["state_property"]))
            h.state_property = _ref(p) if p else None
        chunks = []
        for c in opts.get("chunk_coordinators") or []:
            refs = tuple(dict.fromkeys(_ref(p) for p in match_props(spec, c.get("props") or [])))
            iv = safe_float(c.get("interval"))
            if refs and iv:
                chunks.append(PollChunk(iv, refs))
        h.chunks = tuple(chunks)
    return h
