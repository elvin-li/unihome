"""Fast path: simple commands on allowed devices without calling the language model.

Handled (Chinese and English), on one device named in the text:

* on / off: ``打开客厅灯``, ``把风扇关掉``, ``turn on the desk lamp``, ``turn the fan off``
* brightness: ``把台灯亮度调到 50``, ``set the desk lamp brightness to 50%``
* temperature: ``空调调到 26 度``, ``set the heater to 24 degrees``

The text must be exactly such a command, plus polite filler. Anything else (questions,
several devices, "all lights", "a bit brighter", extra clauses) returns ``None`` and goes to the
model. The step is checked by the same :func:`~unihome.ai.plan.validate_plan` as a model reply, so
allowed devices, value ranges, risk confirms and the lock rule apply unchanged; a step the
validator rejects also returns ``None`` (the model then answers instead).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .catalog import AiDevice, AiProp, Catalog, clean_text, is_zh
from .plan import Plan, PlanError, validate_plan

MAX_TEXT = 120               # a spoken command is short; longer text is for the model
KIND_ON, KIND_OFF, KIND_BRIGHTNESS, KIND_TEMPERATURE = "on", "off", "brightness", "temperature"
_MARK = "\ue000"             # stands for the device in the text (a private-use character)

_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9}
_ZH_NUM_CHARS = frozenset("零〇一二两三四五六七八九十百")
_ZH_NUM: re.Pattern[str] | None = None
_PERCENT_ZH: re.Pattern[str] | None = None
_FILLER_ZH: re.Pattern[str] | None = None
_FILLER_EN: re.Pattern[str] | None = None
_PUNCT: re.Pattern[str] | None = None

_ON = r"(?:turn on|switch on|power on|打开|开启|开)"
_OFF = r"(?:turn off|switch off|power off|shut off|关闭|关掉|关)"
_NUM = r"(\d+(?:\.\d+)?)"
_TO = r"(?:调到|调至|调成|设为|设置为|设成|设到|调整到|改成|改为|到|to|at)"
_KEY = r"(?P<key>亮度|brightness|温度|temperature|temp)"
_UNIT = r"\s*(?P<unit>%|percent|pct|度|°c|°|℃|degrees?|celsius)?"
_D = _MARK

_PAT_ON: tuple[re.Pattern[str], ...] | None = None
_PAT_OFF: tuple[re.Pattern[str], ...] | None = None
_PAT_SET: tuple[re.Pattern[str], ...] | None = None
_BRIGHT_WORDS = ("亮度", "brightness")
_PCT_UNITS = ("%", "percent", "pct")
_DEG_UNITS = ("度", "°c", "°", "℃", "degree", "degrees", "celsius")


def _punct_re() -> re.Pattern[str]:
    global _PUNCT
    if _PUNCT is None:
        _PUNCT = re.compile(r"[,;:!?，。；：！？、\"'“”‘’()（）\[\]]|(?<!\d)\.|\.(?!\d)")
    return _PUNCT


def _compile_text_res() -> None:
    global _ZH_NUM, _PERCENT_ZH, _FILLER_ZH, _FILLER_EN
    if _ZH_NUM is None:
        _ZH_NUM = re.compile(r"[零〇一二两三四五六七八九十百]+")
        _PERCENT_ZH = re.compile(r"百分之\s*([0-9零〇一二两三四五六七八九十百]+)")
        _FILLER_ZH = re.compile(r"请|麻烦|帮我|帮忙|给我|替我|把|将|的|吧|一下|下|啊|呀|了|哦|呢")
        _FILLER_EN = re.compile(
            r"\b(?:please|kindly|could you|can you|would you|will you|hey|ok|okay|"
            r"now|the|my|for me|to be)\b"
        )


def _compile_intent_res() -> None:
    global _PAT_ON, _PAT_OFF, _PAT_SET
    if _PAT_ON is None:
        _PAT_ON = (
            re.compile(rf"^{_D}\s*{_ON}$"), re.compile(rf"^{_ON}\s*{_D}$"),
            re.compile(rf"^turn\s+{_D}\s+on$"), re.compile(rf"^switch\s+{_D}\s+on$"),
            re.compile(rf"^{_D}\s+on$"),
        )
        _PAT_OFF = (
            re.compile(rf"^{_D}\s*{_OFF}$"), re.compile(rf"^{_OFF}\s*{_D}$"),
            re.compile(rf"^turn\s+{_D}\s+off$"), re.compile(rf"^switch\s+{_D}\s+off$"),
            re.compile(rf"^{_D}\s+off$"),
        )
        _PAT_SET = (
            re.compile(rf"^(?:set\s+)?{_D}\s*{_KEY}\s*(?:{_TO}\s*)?{_NUM}{_UNIT}$"),
            re.compile(rf"^(?:set\s+|dim\s+|brighten\s+)?{_D}\s*(?:{_KEY}\s*)?{_TO}\s*{_NUM}{_UNIT}$"),
            re.compile(rf"^(?:set\s+)?{_KEY}\s+(?:of\s+)?{_D}\s*{_TO}\s*{_NUM}{_UNIT}$"),
        )


@dataclass(slots=True)
class FastPlan:
    plan: Plan
    kind: str
    name: str
    value: Any = None

    def answer(self, lang: str | None) -> str:
        zh = is_zh(lang)
        n, v = self.name, self.value
        if self.kind == KIND_ON:
            return f"好的，{n}已打开。" if zh else f"Okay, {n} is on."
        if self.kind == KIND_OFF:
            return f"好的，{n}已关闭。" if zh else f"Okay, {n} is off."
        if self.kind == KIND_BRIGHTNESS:
            return f"好的，{n}亮度已调到 {v}。" if zh else f"Okay, {n} brightness is {v}."
        return f"好的，{n}已调到 {v} 度。" if zh else f"Okay, {n} is set to {v} degrees."


_NATIVE_CORE = __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core()
_NATIVE_ZH_INT = getattr(_NATIVE_CORE, "parse_zh_int", None)
_NATIVE_ZH_NUMERALS = getattr(_NATIVE_CORE, "replace_zh_numerals", None)
_NATIVE_CLEAN_FILLERS = getattr(_NATIVE_CORE, "fast_clean_fillers_py", None)
_NATIVE_PARSE_INTENT = getattr(_NATIVE_CORE, "fast_parse_intent_py", None)


def zh_int(s: str) -> int | None:
    """Chinese numerals up to a few hundred: 五, 十五, 二十, 二十五, 一百."""
    if _NATIVE_ZH_INT is not None:
        return _NATIVE_ZH_INT(s)
    total, cur = 0, None
    for ch in s:
        if ch in _DIGITS:
            cur = _DIGITS[ch] if cur is None else cur * 10 + _DIGITS[ch]
        elif ch == "十":
            total += (1 if cur is None else cur) * 10
            cur = None
        elif ch == "百":
            total += (1 if cur is None else cur) * 100
            cur = None
        else:
            return None
    return total + (cur or 0) if s else None


def normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    s = _punct_re().sub(" ", s)
    return " ".join(s.split())


def _numerals(s: str) -> str:
    """Spoken numbers to digits: ``百分之五十`` -> ``50%``, ``二十六度`` -> ``26度``."""
    if _NATIVE_ZH_NUMERALS is not None:
        return _NATIVE_ZH_NUMERALS(s)
    if not any(ch in _ZH_NUM_CHARS for ch in s):
        return s
    _compile_text_res()
    assert _ZH_NUM is not None and _PERCENT_ZH is not None

    def pct(m: re.Match[str]) -> str:
        raw = m.group(1)
        n = int(raw) if raw.isdigit() else zh_int(raw)
        return f"{n}%" if n is not None else m.group(0)

    def num(m: re.Match[str]) -> str:
        n = zh_int(m.group(0))
        return str(n) if n is not None else m.group(0)

    return _ZH_NUM.sub(num, _PERCENT_ZH.sub(pct, s))


def _name_pattern(norm_nospace: str) -> str:
    chars = [re.escape(c) for c in norm_nospace]
    pat = r"\s*".join(chars)
    if chars and chars[0].isalnum() and chars[0].isascii():
        pat = r"(?<![a-z0-9])" + pat
    if chars and chars[-1].isalnum() and chars[-1].isascii():
        pat = pat + r"(?![a-z0-9])"
    return pat


@dataclass(slots=True)
class _MatchCandidate:
    start: int
    end: int
    alias: str
    device: AiDevice
    with_room: bool


@lru_cache(maxsize=256)
def _device_matcher(name: str, room: str) -> tuple[str, re.Pattern[str] | None, str]:
    norm_name = normalize(name).replace(" ", "")
    if not norm_name:
        return "", None, ""
    base = _name_pattern(norm_name)
    if room:
        norm_room = normalize(room).replace(" ", "")
        if norm_room:
            room_pat = _name_pattern(norm_room)
            return norm_name, re.compile(rf"(?:{room_pat}\s*(?:的|'s)?\s*)?(?:{base})"), norm_room
    return norm_name, re.compile(base), ""


def _find_device(text: str, cat: Catalog) -> tuple[str, AiDevice, int, int] | None:
    """The one device the text is about (alias, device, start, end), or ``None``."""
    hits: list[_MatchCandidate] = []
    text_nospace = text.replace(" ", "")
    for alias, d in cat.devices.items():
        norm_name, pat, room_nospace = _device_matcher(d.name, d.room)
        if pat is None or norm_name not in text_nospace:
            continue
        hits.extend(
            _MatchCandidate(
                m.start(),
                m.end(),
                alias,
                d,
                bool(room_nospace and room_nospace in m.group(0).replace(" ", "")),
            )
            for m in pat.finditer(text)
        )
    if not hits:
        return None
    # longest spans first; a span inside a longer one (a name inside another name) is dropped
    hits.sort(key=lambda h: (-(h.end - h.start), h.start))
    kept: list[_MatchCandidate] = []
    for h in hits:
        if not any(h.start < k.end and k.start < h.end for k in kept if (k.start, k.end) != (h.start, h.end)):
            kept.append(h)
    spans = {(k.start, k.end) for k in kept}
    if len(spans) != 1:
        return None                          # two places named: several devices, go to the model
    span = next(iter(spans))
    here = [k for k in kept if (k.start, k.end) == span]
    if len({k.alias for k in here}) > 1:
        roomed = [k for k in here if k.with_room]
        here = roomed if len({k.alias for k in roomed}) == 1 else here
    if len({k.alias for k in here}) != 1:
        return None                          # two devices with that name, and no room told them apart
    k = here[0]
    return k.alias, k.device, k.start, k.end


# services that are a side feature of a device (its LED, its screen), never "the device itself"
_SECONDARY = ("indicator", "night-light", "screen", "display", "led", "backlight", "ambient", "buzzer")


def _service(p: AiProp) -> str:
    return p.id.rsplit(".", 1)[0].rstrip("0123456789")


def _leaf(p: AiProp) -> str:
    return p.id.rsplit(".", 1)[-1]


def _pick(d: AiDevice, leaf: str, types: tuple[str, ...]) -> AiProp | None:
    """The one writable prop called ``leaf``: the only one, or the main service's one."""
    found = [p for p in d.props if p.writable and p.type in types and _leaf(p) == leaf]
    if len(found) == 1:
        return found[0]
    main = [p for p in found if not any(w in _service(p) for w in _SECONDARY)]
    if len(main) == 1:
        return main[0]
    same = [p for p in main if _service(p) == d.kind]
    return same[0] if len(same) == 1 else None


def _on_prop(d: AiDevice) -> AiProp | None:
    return _pick(d, "on", ("bool",))


def _bright_prop(d: AiDevice) -> AiProp | None:
    return _pick(d, "brightness", ("int", "float"))


def _temp_prop(d: AiDevice) -> AiProp | None:
    return _pick(d, "target-temperature", ("int", "float"))


def _number_kind(d: AiDevice, key: str, unit: str) -> str | None:
    """Brightness or temperature: by the word said, else the unit, else what the device has."""
    if key in _BRIGHT_WORDS:
        return KIND_BRIGHTNESS
    if key:
        return KIND_TEMPERATURE
    if unit in _PCT_UNITS:
        return KIND_BRIGHTNESS
    if unit in _DEG_UNITS:
        return KIND_TEMPERATURE
    has_b, has_t = _bright_prop(d) is not None, _temp_prop(d) is not None
    if has_b != has_t:
        return KIND_BRIGHTNESS if has_b else KIND_TEMPERATURE
    return None


def _clean(s: str) -> str:
    if _NATIVE_CLEAN_FILLERS is not None:
        return _NATIVE_CLEAN_FILLERS(s)
    _compile_text_res()
    assert _FILLER_EN is not None and _FILLER_ZH is not None
    s = _FILLER_EN.sub(" ", _FILLER_ZH.sub(" ", s))
    return " ".join(s.split())


def _intent(rest: str) -> tuple[str, float | None, str, str] | None:
    """(kind, number, key, unit) of a command whose device is already replaced by the marker."""
    if _NATIVE_PARSE_INTENT is not None:
        return _NATIVE_PARSE_INTENT(rest)
    _compile_intent_res()
    assert _PAT_ON is not None and _PAT_OFF is not None and _PAT_SET is not None
    if any(p.match(rest) for p in _PAT_ON):
        return KIND_ON, None, "", ""
    if any(p.match(rest) for p in _PAT_OFF):
        return KIND_OFF, None, "", ""
    for p in _PAT_SET:
        m = p.match(rest)
        if m:
            return "set", float(m.group(2)), m.group("key") or "", m.group("unit") or ""
    return None


def fast_plan(text: str, cat: Catalog) -> FastPlan | None:
    """A validated plan for ``text`` when it is a simple command, else ``None``."""
    raw = str(text or "")
    if not raw.strip() or len(raw) > MAX_TEXT or not cat.devices:
        return None
    norm = normalize(raw)
    if _MARK in norm:
        return None
    hit = _find_device(norm, cat)
    if hit is None:
        return None
    alias, dev, a, b = hit
    rest = _clean(_numerals(norm[:a] + _MARK + norm[b:]))
    intent = _intent(rest)
    if intent is None:
        return None
    kind, num, key, unit = intent
    prop: AiProp | None
    value: Any
    if kind in (KIND_ON, KIND_OFF):
        prop = _on_prop(dev)
        value = kind == KIND_ON
    else:
        kind = _number_kind(dev, key, unit)
        if kind is None or num is None:
            return None
        prop = _bright_prop(dev) if kind == KIND_BRIGHTNESS else _temp_prop(dev)
        if prop is not None and prop.type == "int" and not float(num).is_integer():
            return None                      # "50.5" on a whole-number prop: let the model decide
        value = num
        if prop is not None and kind == KIND_BRIGHTNESS and unit in _PCT_UNITS \
                and prop.max is not None and prop.max > 100:
            lo = prop.min or 0.0
            value = lo + num / 100.0 * (prop.max - lo)       # "50 %" of a 0..255 scale
        if prop is not None and prop.type == "int":
            value = round(value)
        elif float(value).is_integer():
            value = int(value)
    if prop is None:
        return None
    obj = {"actions": [{"device": alias, "prop": prop.id, "value": value}], "reason": "fast path"}
    try:
        plan = validate_plan(obj, cat, max_actions=1)
    except PlanError:
        return None
    if len(plan.steps) != 1 or plan.rejected:
        return None
    return FastPlan(plan=plan, kind=kind, name=clean_text(dev.name), value=value)


__all__ = [
    "KIND_BRIGHTNESS",
    "KIND_OFF",
    "KIND_ON",
    "KIND_TEMPERATURE",
    "FastPlan",
    "fast_plan",
    "normalize",
    "zh_int",
]
