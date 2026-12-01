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


# The name sets depend only on a few strings and ids, and the same specs are matched against
# every global converter for every device, so they are built once per distinct element.

@lru_cache(maxsize=4096)
def _service_names(name: str, siid: int, description: str) -> frozenset[str]:
    n = fmt(name)
    out = {n, f"{n}-{siid}", name.lower()}
    d = _desc(description)
    if d:
        out.add(d)
    return frozenset(x for x in out if x)


@lru_cache(maxsize=16384)
def _element_names(sname: str, siid: int, name: str, iid: int, description: str, prop: bool) -> frozenset[str]:
    sn = fmt(sname)
    en = fmt(name)
    names = {en, name.lower(), f"{en}-{iid}", f"{sn}.{en}", f"{sn}-{siid}.{en}-{iid}", f"{sn}-{siid}.{en}"}
    if prop:
        names.add(f"{sn}.{en}-{iid}")
    d = _desc(description)
    if d:
        names.update({d, f"{sn}.{d}"})
    return frozenset(names)


def _svc_key(svc: SpecService) -> frozenset[str]:
    return _service_names(svc.name, svc.siid, svc.description)


def _prop_key(svc: SpecService, prop: SpecProperty) -> frozenset[str]:
    return _element_names(svc.name, svc.siid, prop.name, prop.piid, prop.description, True)


def _act_key(svc: SpecService, act: SpecAction) -> frozenset[str]:
    return _element_names(svc.name, svc.siid, act.name, act.aiid, act.description, False)


def service_names(svc: SpecService) -> set[str]:
    return set(_svc_key(svc))


def prop_names(svc: SpecService, prop: SpecProperty) -> set[str]:
    return set(_prop_key(svc, prop))


def action_names(svc: SpecService, act: SpecAction) -> set[str]:
    return set(_act_key(svc, act))


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(fnmatch.translate(pattern.strip().lower()))


@lru_cache(maxsize=2048)
def _compile_any(patterns: tuple[str, ...]) -> re.Pattern[str] | None:
    """One regex matching a name when any of the globs does (``None``: no usable glob)."""
    parts = [_compile(p).pattern for p in patterns if p and p.strip()]
    return re.compile("|".join(f"(?:{x})" for x in parts)) if parts else None


@lru_cache(maxsize=16384)       # same bound as _element_names: about 2.5 MB when full
def _hit_cached(names: frozenset[str], patterns: tuple[str, ...]) -> bool:
    rx = _compile_any(patterns)
    if rx is None:
        return False
    return any(rx.match(n) for n in names)


def _hit(names: Iterable[str], patterns: Iterable[str]) -> bool:
    pats = patterns if isinstance(patterns, tuple) else tuple(patterns)
    if isinstance(names, frozenset):
        # the name sets are shared per distinct element (see _element_names), so the answer
        # for one (element, pattern list) pair is computed once and then looked up
        return _hit_cached(names, pats)
    rx = _compile_any(pats)
    if rx is None:
        return False
    return any(rx.match(n) for n in names)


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
    pats = tuple(patterns)
    return [s for s in spec.services.values() if _hit(_svc_key(s), pats)]


def match_props(
    spec: DeviceSpec,
    patterns: Iterable[str],
    *,
    services: Iterable[SpecService] | None = None,
    only_format: Iterable[str] | None = None,
    exclude_format: Iterable[str] | None = None,
) -> list[SpecProperty]:
    """All properties whose name matches any pattern (spec order)."""
    pats = tuple(patterns)
    out: list[SpecProperty] = []
    for svc in (spec.services.values() if services is None else services):
        for p in svc.properties.values():
            if _hit(_prop_key(svc, p), pats) and _only_exclude(p, only_format, exclude_format):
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
    pats = tuple(patterns)
    out: list[SpecAction] = []
    for svc in spec.services.values():
        for a in svc.actions.values():
            if _hit(_act_key(svc, a), pats):
                out.append(a)
    return out
