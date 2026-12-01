"""Entity names in the user's language (backlog P0-10).

The miot-spec site publishes per-instance translations as ``{lang: {tag: text}}`` where a tag
names one spec element: ``service:002``, ``service:002:property:001``, ``service:002:action:001``,
``service:002:event:001`` or ``service:002:property:001:valuelist:000`` (value-list *position*).
:func:`pick_language` turns that into short keys for one language, :func:`localize` rewrites the
English names the entity rules built. Entity keys (and so unique ids) never change.

Only names are translated. Value-list descriptions inside the spec stay English, because the
entity rules read them (cover status words, alarm modes); translated value labels are attached
as ``options["value_labels"]`` for display only.
"""
from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.spec import DeviceSpec

# HA language code -> keys the miot-spec site uses, best first
_SPECIAL: dict[str, tuple[str, ...]] = {
    "zh-hans": ("zh_cn",),
    "zh": ("zh_cn",),
    "zh-cn": ("zh_cn",),
    "zh-hant": ("zh_hk", "zh_tw"),
    "zh-tw": ("zh_tw", "zh_hk"),
    "zh-hk": ("zh_hk", "zh_tw"),
    "pt-br": ("pt_br", "pt"),
}


def site_keys(lang: str) -> tuple[str, ...]:
    low = lang.strip().lower()
    if low in _SPECIAL:
        return _SPECIAL[low]
    base = low.split("-")[0]
    out = [low.replace("-", "_"), low, base]
    return tuple(dict.fromkeys(out))


def _short(tag: str) -> str | None:
    parts = tag.split(":")
    try:
        nums = [int(x) for x in parts[1::2]]
    except ValueError:
        return None
    kinds = parts[0::2]
    if kinds[:1] != ["service"] or not nums:
        return None
    if len(parts) == 2:
        return f"s:{nums[0]}"
    if len(parts) == 4:
        letter = {"property": "p", "action": "a", "event": "e"}.get(kinds[1])
        return f"{letter}:{nums[0]}:{nums[1]}" if letter else None
    if len(parts) == 6 and kinds[1] == "property" and kinds[2] == "valuelist":
        return f"v:{nums[0]}:{nums[1]}:{nums[2]}"
    return None


def pick_language(raw: Mapping[str, Mapping[str, str]] | None, lang: str) -> dict[str, str]:
    """``{lang: {tag: text}}`` -> ``{short key: text}`` for ``lang`` (empty when absent)."""
    if not raw or not isinstance(raw, Mapping):
        return {}
    lower = {str(k).lower(): v for k, v in raw.items()}
    body: Mapping[str, str] | None = None
    for k in site_keys(str(lang)):
        if lower.get(k) and isinstance(lower[k], Mapping):
            body = lower[k]
            break
    out: dict[str, str] = {}
    for tag, text in (body or {}).items():
        if not isinstance(text, str) or not text.strip():
            continue
        key = _short(str(tag))
        if key:
            out[key] = text.strip()
    return out


def _sub(name: str, en: str, tr: str | None) -> str:
    if not tr or not en or en not in name:
        return name
    return name.replace(en, tr, 1)


def _cjk(text: str) -> bool:
    return any("\u3000" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af" for ch in text)


def _elements(spec: DeviceSpec, key: str) -> tuple[int | None, str | None]:
    """(siid, short key of the element) from an entity key built by the core rules."""
    parts = key.split("_")
    nums = []
    for p in reversed(parts):
        if p.isdigit():
            nums.insert(0, int(p))
        else:
            break
    kind = "_".join(parts[: len(parts) - len(nums)])
    if len(nums) == 1:
        return nums[0], None
    if len(nums) == 2:
        letter = {"button": "a", "notify": "a", "event": "e"}.get(kind, "p")
        return nums[0], f"{letter}:{nums[0]}:{nums[1]}"
    return None, None


def _english(spec: DeviceSpec, short: str) -> str:
    kind, siid, iid = short.split(":")
    s, i = int(siid), int(iid)
    if kind == "p":
        el: Any = spec.prop(s, i)
    elif kind == "a":
        el = spec.action(s, i)
    else:
        el = spec.event(s, i)
    return (getattr(el, "description", "") or getattr(el, "name", "")) if el is not None else ""


def localize(spec: DeviceSpec, descs: Iterable[Any], tr: Mapping[str, str],
             locked: Iterable[str] = ()) -> list[Any]:
    """Copies of ``descs`` with names in the translated language.

    The English spec text inside each generated name is swapped for its translation; a name that
    does not contain it (a hand written override, keys in ``locked``) is left as it is. Keys and
    roles are untouched, so unique ids stay the same in every language."""
    locked = set(locked)
    out = []
    for d in descs:
        if not tr or d.key in locked:
            out.append(d)
            continue
        nd = copy.copy(d)
        nd.options = dict(getattr(d, "options", None) or {})
        siid, short = _elements(spec, d.key)
        name = d.name or ""
        svc = spec.service(siid) if siid is not None else None
        tr_svc = tr.get(f"s:{siid}") if svc is not None else None
        el_tr = tr.get(short) if short else None
        if short:
            name = _sub(name, _english(spec, short), el_tr)
        if svc is not None and tr_svc:
            en_svc = svc.description or svc.name
            if el_tr and tr_svc in el_tr and name.startswith(en_svc + " "):
                name = name[len(en_svc) + 1:]          # "环境 环境温度" -> "环境温度"
            else:
                name = _sub(name, en_svc, tr_svc)
            if el_tr and name == f"{tr_svc} {el_tr}" and _cjk(tr_svc) and _cjk(el_tr):
                name = tr_svc + el_tr                   # CJK names are written without a space
        nd.name = name
        labels = _value_labels(spec, d, tr)
        if labels:
            nd.options["value_labels"] = labels
        out.append(nd)
    return out


def _value_labels(spec: DeviceSpec, d: Any, tr: Mapping[str, str]) -> dict[Any, str]:
    ref = (getattr(d, "props", None) or {}).get("value")
    if ref is None:
        return {}
    p = spec.prop(int(ref.siid), int(ref.piid))
    if p is None or not p.value_list:
        return {}
    out = {}
    for idx, item in enumerate(p.value_list):
        t = tr.get(f"v:{p.siid}:{p.piid}:{idx}")
        if t:
            out[item.value] = t
    return out


__all__ = ["localize", "pick_language", "site_keys"]
