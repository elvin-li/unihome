"""Resolve customization names (``fan_level``, ``fan_control.mode``, ``curtain-2.mode-5``,
``*.speed_level``) to elements of a :class:`DeviceSpec`.

The name forms are the ones documented by hass-xiaomi-miot, so a user's existing
``device_customizes`` keep working:

* ``prop``                 property name, ``-`` written as ``_``
* ``service.prop``         service and property name
* ``service-<siid>.prop-<piid>``  fully qualified (also ``prop-<piid>``)
* the ASCII part of the description, formatted the same way
* ``*`` and ``?`` globs on any of the above (case-insensitive)
"""
from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache

from unihome.core.spec import DeviceSpec, SpecAction, SpecProperty, SpecService

_NON_WORD = re.compile(r"\W+")


def fmt(name: str) -> str:
    """Normalise one name part: ``Fan-Level`` -> ``fan_level``."""
    return _NON_WORD.sub("_", str(name).strip()).lower()


def _desc(text: str) -> str:
    text = (text or "").strip()
    return fmt(text) if text and text.isascii() else ""


def service_names(svc: SpecService) -> set[str]:
    n = fmt(svc.name)
    out = {n, f"{n}-{svc.siid}", svc.name.lower()}
    d = _desc(svc.description)
    if d:
        out.add(d)
    return {x for x in out if x}


def prop_names(svc: SpecService, prop: SpecProperty) -> set[str]:
    sn = fmt(svc.name)
    pn = fmt(prop.name)
    names = {pn, prop.name.lower(), f"{pn}-{prop.piid}", f"{sn}.{pn}", f"{sn}-{svc.siid}.{pn}-{prop.piid}",
             f"{sn}-{svc.siid}.{pn}", f"{sn}.{pn}-{prop.piid}"}
    d = _desc(prop.description)
    if d:
        names.update({d, f"{sn}.{d}"})
    return names


def action_names(svc: SpecService, act: SpecAction) -> set[str]:
    sn = fmt(svc.name)
    an = fmt(act.name)
    names = {an, act.name.lower(), f"{an}-{act.aiid}", f"{sn}.{an}", f"{sn}-{svc.siid}.{an}-{act.aiid}",
             f"{sn}-{svc.siid}.{an}"}
    d = _desc(act.description)
    if d:
        names.update({d, f"{sn}.{d}"})
    return names


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(fnmatch.translate(pattern.strip().lower()))


def _hit(names: Iterable[str], patterns: Iterable[str]) -> bool:
    pats = [_compile(p) for p in patterns if p and p.strip()]
    if not pats:
        return False
    return any(p.match(n) for n in names for p in pats)


def _only_exclude(prop: SpecProperty, only: Iterable[str] | None, exclude: Iterable[str] | None) -> bool:
    kinds = {prop.format}
    if prop.value_list:
        kinds.add("list")
    elif prop.value_range:
        kinds.add("range")
    if only and not (set(only) & kinds):
        return False
    return not (exclude and set(exclude) & kinds)


def iter_services(spec: DeviceSpec) -> Iterator[SpecService]:
    yield from spec.services.values()


def match_services(spec: DeviceSpec, patterns: Iterable[str]) -> list[SpecService]:
    pats = list(patterns)
    return [s for s in spec.services.values() if _hit(service_names(s), pats)]


def match_props(
    spec: DeviceSpec,
    patterns: Iterable[str],
    *,
    services: Iterable[SpecService] | None = None,
    only_format: Iterable[str] | None = None,
    exclude_format: Iterable[str] | None = None,
) -> list[SpecProperty]:
    """All properties whose name matches any pattern (spec order)."""
    pats = list(patterns)
    out: list[SpecProperty] = []
    for svc in (spec.services.values() if services is None else services):
        for p in svc.properties.values():
            if _hit(prop_names(svc, p), pats) and _only_exclude(p, only_format, exclude_format):
                out.append(p)
    return out


def first_prop(spec: DeviceSpec, *patterns: str) -> SpecProperty | None:
    """First match, trying the patterns in the given order (like upstream ``get_property``)."""
    for pat in patterns:
        hits = match_props(spec, [pat])
        if hits:
            return hits[0]
    return None


def match_actions(spec: DeviceSpec, patterns: Iterable[str]) -> list[SpecAction]:
    pats = list(patterns)
    out: list[SpecAction] = []
    for svc in spec.services.values():
        for a in svc.actions.values():
            if _hit(action_names(svc, a), pats):
                out.append(a)
    return out
