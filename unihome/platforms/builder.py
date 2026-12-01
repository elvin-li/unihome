"""Turn ``options["platforms"]`` into transports, so the stack needs no per-platform code.

Options shape (every key optional)::

    {"aqara": {
        "enabled": true,
        "transports": {
            "rooted": [{"host": "10.0.0.5", "model": "lumi.gateway.aqcn02"}],
            "lan":    {"host": "10.0.0.6", "password": "<from secret store>"},
            "cloud":  {"enabled": false}
        }}}

A transport entry is a dict or a list of dicts (one transport per hub). An entry
with ``"enabled": false`` or missing a required key is skipped and reported; a
factory that raises is reported and never stops the others. Nothing here does I/O.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import DEFAULT_PRIORITY
from unihome.transports.base import Transport

from .base import Platform, TransportSpec
from .registry import PlatformRegistry

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class BuiltTransport:
    platform: str
    spec: TransportSpec
    transport: Transport
    options: dict[str, Any]
    priority: int


@dataclass(slots=True)
class BuildReport:
    transports: list[BuiltTransport] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _entries(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        return [dict(raw)]
    if isinstance(raw, list):
        return [dict(x) for x in raw if isinstance(x, Mapping)]
    return []


def build_platform_transports(
    registry: PlatformRegistry,
    platforms_options: Mapping[str, Any] | None,
    bus: EventBus,
    providers: Any = None,
) -> BuildReport:
    rep = BuildReport()
    for pname, popts in (platforms_options or {}).items():
        if not isinstance(popts, Mapping):
            rep.errors.append(f"{pname}: options must be an object")
            continue
        if popts.get("enabled") is False:
            rep.skipped.append(f"{pname}: disabled")
            continue
        if pname not in registry:
            rep.errors.append(f"{pname}: unknown platform")
            continue
        platform = registry.get(pname)
        _build_one(platform, popts.get("transports") or {}, bus, providers, rep)
    return rep


def _build_one(platform: Platform, topts: Mapping[str, Any], bus: EventBus,
               providers: Any, rep: BuildReport) -> None:
    specs = {s.name: s for s in platform.transports()}
    for tname in topts:
        if tname not in specs:
            rep.errors.append(f"{platform.name}.{tname}: unknown transport")
    for tname, spec in specs.items():
        for i, opts in enumerate(_entries(topts.get(tname))):
            label = f"{platform.name}.{tname}[{i}]"
            if opts.pop("enabled", True) is False:
                rep.skipped.append(f"{label}: disabled")
                continue
            missing = spec.missing(opts)
            if missing:
                rep.skipped.append(f"{label}: missing {', '.join(missing)}")
                continue
            prio = opts.pop("priority", None)
            if prio is None:
                prio = spec.priority if spec.priority is not None else DEFAULT_PRIORITY.get(spec.kind, 1000)
            try:
                t = spec.factory(bus, opts, providers)
            except Exception as exc:
                rep.errors.append(f"{label}: {type(exc).__name__}: {exc}")
                _LOG.warning("platform transport %s failed to build: %s", label, type(exc).__name__)
                continue
            rep.transports.append(BuiltTransport(platform.name, spec, t, opts, int(prio)))
