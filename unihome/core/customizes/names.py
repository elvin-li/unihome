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
from collections.abc import Iterable
from functools import lru_cache

from unihome.core.native import NativeKernelUnavailableError, get_native_core
from unihome.core.spec import DeviceSpec, SpecAction, SpecProperty, SpecService

try:
    _nc_names = get_native_core()
    _NATIVE_CLEAN_SPEC_LABEL = getattr(_nc_names, "clean_spec_label_py", None)
    _NATIVE_FMT_CUSTOMIZE_NAME = getattr(_nc_names, "fmt_customize_name_py", None)
    _NATIVE_PATTERN_SPECIFICITY = getattr(_nc_names, "pattern_specificity_py", None)
    _NATIVE_BUILD_SERVICE_NAMES = getattr(_nc_names, "build_service_match_names_py", None)
    _NATIVE_BUILD_ELEMENT_NAMES = getattr(_nc_names, "build_element_match_names_py", None)
except NativeKernelUnavailableError:
    _NATIVE_CLEAN_SPEC_LABEL = None
    _NATIVE_FMT_CUSTOMIZE_NAME = None
    _NATIVE_PATTERN_SPECIFICITY = None
    _NATIVE_BUILD_SERVICE_NAMES = None
    _NATIVE_BUILD_ELEMENT_NAMES = None

_NON_WORD = re.compile(r"\W+")
_LABEL_PAREN_RE = re.compile(r"\s*[（(]([^（）()]+)[）)]")
_LABEL_BITMASK_RE = re.compile(
    r"(?:[，,;；:\s]+字节(?:\s*\[|\d|$)|[，,;；:\s]*字节\s*\[|[，,;；:\s]*(?<![a-z])bit\d+\s*[-:：]?|^字节(?:\s*\[|\d|$)|^(?<![a-z])bit\d+\s*[-:：]?).*$",
    re.IGNORECASE,
)
_LABEL_TRAILING_NOTE_RE = re.compile(r"[，,]\s*(?:单位|單位|即|上报|上報|格式|范围|範圍|注[:：]|例如).*$")
_LABEL_PRESENCE_ENUM_RE = re.compile(r"[，,;；:\s]*无人\s*0\s*[,，;；/\s]*有人\s*1\s*[-~～]\s*\d+.*$")
_LABEL_FAULT_ENUM_RE = re.compile(
    r"^((?:.*[^\d])?)[，,;；:\s]*0\s*[:：]\s*(?:无故障|正常|无)\s*[,，;；\s]*1\s*[-~～]\s*\d+\s*[:：]?\s*(?:具体)?(.+?)\s*$"
)
_LABEL_TRAILING_ENUM_RE = re.compile(
    r"(?:[，,;；:\s]+|(?<=[^\d\s]))0\s*[:：]\s*[^;；,，\s]+(?:[;；,，\s]+\d+\s*[:：]\s*[^;；,，\s]+)+.*$"
)
_LABEL_ENUM_PAIR_RE = re.compile(r"(\d+)\s*[:：]\s*([^;；,，\s]+)")
_LABEL_BIT_MARKER_RE = re.compile(r"(?<![a-z])bit(?:\d|\b)", re.IGNORECASE)
_LABEL_NOISY_MARKERS = ("字节", "极客", "0:", "0：", "1-")
_LABEL_CODE_PREFIX_RE = re.compile(r"^[A-Z]\d+[a-z]?\.\s*")
_LABEL_TRAILING_EXTRA_RE = re.compile(
    r"(?:：按照bit.*|：同上.*|：0：无人.*|，累计\d+小时.*|，水泵暂停\d+分钟.*|"
    r"，0表示关闭.*|-0恢复默认.*|\s+0-1分钟\s+1-3分钟.*|\s*1:电量低于.*|：?\s*0:普通状态.*)$"
)
_LABEL_SPACES_RE = re.compile(r"\s{2,}")
_LABEL_ZERO_ENUM_PREFIX_RE = re.compile(r"^0\s*[:：]")
_LABEL_REMOTE_CMD_RE = re.compile(r"遥控cmd\b", re.IGNORECASE)
_LABEL_PPC_FILTER_RE = re.compile(r"PPC复合滤芯\s+\d+滤芯剩余寿命")
_LABEL_RO_FILTER_RE = re.compile(r"RO反渗透滤芯\s+\d+滤芯剩余寿命")


def _ref(p: SpecProperty) -> tuple[int, int]:
    return (p.siid, p.piid)

__all__ = [
    "action_names",
    "clean_spec_label",
    "clear_caches",
    "first_prop",
    "fmt",
    "has_glob",
    "match_actions",
    "match_props",
    "match_services",
    "pattern_specificity",
    "prop_names",
    "service_names",
]


def has_glob(pattern: str) -> bool:
    """True when ``pattern`` contains fnmatch glob wildcards."""
    return "*" in pattern or "?" in pattern or "[" in pattern


def pattern_specificity(pattern: str, model: str) -> int | None:
    """None = no match. Exact match wins, then longer literal part."""
    if pattern == model:
        return 10**6
    if not has_glob(pattern):
        return None
    if _NATIVE_PATTERN_SPECIFICITY is not None:
        return _NATIVE_PATTERN_SPECIFICITY(pattern, model)
    if fnmatch.fnmatchcase(model, pattern):
        return len(pattern.replace("*", "").replace("?", ""))
    return None


def clear_caches() -> None:
    """Release cached name sets and compiled glob matchers to reclaim RAM."""
    _service_names.cache_clear()
    _element_names.cache_clear()
    _compile.cache_clear()
    _match_plan.cache_clear()
    _hit_cached.cache_clear()


def _is_noisy_paren(inner: str) -> bool:
    if len(inner) > 8:
        return True
    if any(m in inner for m in _LABEL_NOISY_MARKERS):
        return True
    return bool(_LABEL_BIT_MARKER_RE.search(inner))


def clean_spec_label(text: str) -> str:
    """Strip developer/engineering annotations from a localized MIoT spec label."""
    if not isinstance(text, str) or not text:
        return ""
    if _NATIVE_CLEAN_SPEC_LABEL is not None:
        return _NATIVE_CLEAN_SPEC_LABEL(text)
    s = text.strip()
    if not s:
        return ""
    orig = s
    if len(s) >= 3 and "A" <= s[0] <= "Z" and s[1].isascii() and s[1].isdigit():
        s = _LABEL_CODE_PREFIX_RE.sub("", s).strip()
    if "(" in s or "（" in s:
        s = _LABEL_PAREN_RE.sub(lambda m: "" if _is_noisy_paren(m.group(1).strip()) else m.group(0), s).strip()
    if "字节" in s or "bit" in s.lower():
        s = _LABEL_BITMASK_RE.sub("", s).strip()
    if "," in s or "，" in s:
        s = _LABEL_TRAILING_NOTE_RE.sub("", s).strip()
    if "：" in s or ":" in s or "，" in s or "-" in s:
        s = _LABEL_TRAILING_EXTRA_RE.sub("", s).strip()
    if "无人" in s:
        s = _LABEL_PRESENCE_ENUM_RE.sub("", s).strip()
    if ":" in s or "：" in s:
        fault_m = _LABEL_FAULT_ENUM_RE.match(s)
        if fault_m:
            prefix = fault_m.group(1).strip(" \t\r\n:：,，;；")
            s = prefix or fault_m.group(2).strip()
        else:
            s = _LABEL_TRAILING_ENUM_RE.sub("", s).strip()
            if s.startswith("0") and _LABEL_ZERO_ENUM_PREFIX_RE.match(s):
                pairs = _LABEL_ENUM_PAIR_RE.findall(s)
                if len(pairs) >= 2:
                    labels = [lbl.strip() for _, lbl in pairs if lbl.strip()]
                    if 2 <= len(labels) <= 3 and sum(len(x) for x in labels) <= 12:
                        s = "/".join(labels)
                    else:
                        s = ""
    if "  " in s or "\t" in s or "\n" in s or "\r" in s:
        s = _LABEL_SPACES_RE.sub(" ", s).strip()
    if "遥控" in s:
        s = _LABEL_REMOTE_CMD_RE.sub("遥控指令", s)
    if "PPC复合滤芯" in s:
        s = _LABEL_PPC_FILTER_RE.sub("PPC复合滤芯剩余寿命", s)
    if "RO反渗透滤芯" in s:
        s = _LABEL_RO_FILTER_RE.sub("RO反渗透滤芯剩余寿命", s)
    if s != orig:
        s = s.strip(" \t\r\n:：,，;；")
    return s


def fmt(name: str) -> str:
    """Normalise one name part: ``Fan-Level`` -> ``fan_level``."""
    s = name if type(name) is str else str(name)
    if _NATIVE_FMT_CUSTOMIZE_NAME is not None:
        return _NATIVE_FMT_CUSTOMIZE_NAME(s)
    return _NON_WORD.sub("_", s.strip()).lower()


def _desc(text: str) -> str:
    if not text:
        return ""
    s = text.strip()
    if not s or (not s[0].isascii() and s[0] != "（"):
        return ""
    cleaned = clean_spec_label(s)
    return fmt(cleaned) if cleaned and cleaned.isascii() else ""


# The name sets depend only on a few strings and ids, and the same specs are matched against
# every global converter for every device, so they are built once per distinct element.

@lru_cache(maxsize=4096)
def _service_names(name: str, siid: int, description: str) -> frozenset[str]:
    if _NATIVE_BUILD_SERVICE_NAMES is not None:
        return frozenset(_NATIVE_BUILD_SERVICE_NAMES(name, int(siid), description or ""))
    n = fmt(name)
    out = {n, f"{n}-{siid}", name.lower()}
    d = _desc(description)
    if d:
        out.add(d)
    return frozenset(x for x in out if x)


@lru_cache(maxsize=16384)
def _element_names(sname: str, siid: int, name: str, iid: int, description: str, prop: bool) -> frozenset[str]:
    if _NATIVE_BUILD_ELEMENT_NAMES is not None:
        res = _NATIVE_BUILD_ELEMENT_NAMES(sname, int(siid), name, int(iid), description or "", bool(prop))
        if not name or not name.strip():
            return frozenset((*res, "", name.lower()))
        return frozenset(res)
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


@lru_cache(maxsize=512)
def _match_plan(
    patterns: tuple[str, ...],
) -> tuple[frozenset[str], tuple[str, ...], tuple[str, ...], tuple[str, ...], re.Pattern[str] | None]:
    """Compile ``patterns`` into fast exact/prefix/suffix/substr checks plus fallback regex."""
    exact: list[str] = []
    prefixes: list[str] = []
    suffixes: list[str] = []
    substrs: list[str] = []
    complex_parts: list[str] = []
    for raw in patterns:
        p = raw.strip().lower() if raw else ""
        if not p:
            continue
        if "?" not in p and "[" not in p:
            stars = p.count("*")
            if stars == 0:
                exact.append(p)
                continue
            if stars == 1:
                if p.endswith("*"):
                    prefixes.append(p[:-1])
                    continue
                if p.startswith("*"):
                    suffixes.append(p[1:])
                    continue
            elif stars == 2 and p.startswith("*") and p.endswith("*"):
                substrs.append(p[1:-1])
                continue
        complex_parts.append(_compile(p).pattern)
    rx = re.compile("|".join(f"(?:{x})" for x in complex_parts)) if complex_parts else None
    return frozenset(exact), tuple(prefixes), tuple(suffixes), tuple(substrs), rx


def _plan_matches(
    names: Iterable[str],
    plan: tuple[frozenset[str], tuple[str, ...], tuple[str, ...], tuple[str, ...], re.Pattern[str] | None],
) -> bool:
    exact, prefixes, suffixes, substrs, rx = plan
    if exact:
        if isinstance(names, (frozenset, set)):
            if not exact.isdisjoint(names):
                return True
        elif any(n in exact for n in names):
            return True
    if not (prefixes or suffixes or substrs or rx is not None):
        return False
    for n in names:
        if prefixes and n.startswith(prefixes):
            return True
        if suffixes and n.endswith(suffixes):
            return True
        if substrs and any(sub in n for sub in substrs):
            return True
        if rx is not None and rx.match(n):
            return True
    return False


@lru_cache(maxsize=16384)       # same bound as _element_names: about 2.5 MB when full
def _hit_cached(names: frozenset[str], patterns: tuple[str, ...]) -> bool:
    return _plan_matches(names, _match_plan(patterns))


def _hit(names: Iterable[str], patterns: Iterable[str]) -> bool:
    pats = patterns if isinstance(patterns, tuple) else tuple(patterns)
    if isinstance(names, frozenset):
        return _hit_cached(names, pats)
    return _plan_matches(names, _match_plan(pats))


def _only_exclude(prop: SpecProperty, only_s: set[str] | None, excl_s: set[str] | None) -> bool:
    if only_s is None and excl_s is None:
        return True
    kinds = {prop.format}
    if prop.value_list:
        kinds.add("list")
    elif prop.value_range:
        kinds.add("range")
    if only_s and only_s.isdisjoint(kinds):
        return False
    return not (excl_s and not excl_s.isdisjoint(kinds))


def match_services(spec: DeviceSpec, patterns: Iterable[str]) -> list[SpecService]:
    plan = _match_plan(patterns if isinstance(patterns, tuple) else tuple(patterns))
    return [s for s in spec.services.values() if _plan_matches(_svc_key(s), plan)]


def match_props(
    spec: DeviceSpec,
    patterns: Iterable[str],
    *,
    services: Iterable[SpecService] | None = None,
    only_format: Iterable[str] | None = None,
    exclude_format: Iterable[str] | None = None,
) -> list[SpecProperty]:
    """All properties whose name matches any pattern (spec order)."""
    plan = _match_plan(patterns if isinstance(patterns, tuple) else tuple(patterns))
    only_s = set(only_format) if only_format else None
    excl_s = set(exclude_format) if exclude_format else None
    out = [
        p
        for svc in (spec.services.values() if services is None else services)
        for p in svc.properties.values()
        if _plan_matches(_prop_key(svc, p), plan) and _only_exclude(p, only_s, excl_s)
    ]
    return out


def first_prop(spec: DeviceSpec, *patterns: str) -> SpecProperty | None:
    """First match, trying the patterns in the given order (like upstream ``get_property``)."""
    for pat in patterns:
        plan = _match_plan((pat,))
        for svc in spec.services.values():
            for p in svc.properties.values():
                if _plan_matches(_prop_key(svc, p), plan):
                    return p
    return None


def match_actions(spec: DeviceSpec, patterns: Iterable[str]) -> list[SpecAction]:
    plan = _match_plan(patterns if isinstance(patterns, tuple) else tuple(patterns))
    return [
        a
        for svc in spec.services.values()
        for a in svc.actions.values()
        if _plan_matches(_act_key(svc, a), plan)
    ]
