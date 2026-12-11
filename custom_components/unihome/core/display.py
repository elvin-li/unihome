"""Per-entity display options, edited in the panel and applied live.

Stored in the entry options as ``display = {unique_id: {...}}``:

* binary sensors: ``{"binary": "bool" | "text" | "both"}``. ``text`` shows the state as a word
  ("Open", "Detected") in a sensor entity whose unique id is the binary sensor's plus ``_text``;
  ``both`` keeps the binary sensor next to it. Default ``bool``.
* covers: ``{"dead_zone": 0..5, "reverse": bool}``. Positions within ``dead_zone`` percent of an
  end read as fully closed / open; ``reverse`` swaps open and closed for motors mounted the other
  way round. Defaults 0 and false.
* climate: ``{"temp_sensor": entity_id}``. Optional external temperature sensor entity id to use
  as ``current_temperature`` (for AC companions without an indoor temp probe). Defaults ``""``.
* switch: ``{"expose_as_light": bool}``. Optional flag to expose a switch as a light in voice/bridge
  integrations. Defaults ``False``.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

BINARY_MODES = ("bool", "text", "both")
MAX_DEAD_ZONE = 5
MAX_ENTRIES = 5000
TEXT_SUFFIX = "_text"
_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")

DEFAULTS: dict[str, dict[str, Any]] = {
    "binary_sensor": {"binary": "bool"},
    "cover": {"dead_zone": 0, "reverse": False},
    "climate": {"temp_sensor": ""},
}
OPTIONAL_DEFAULTS: dict[str, dict[str, Any]] = {
    "switch": {"expose_as_light": False},
}


class DisplayError(ValueError):
    pass


def normalize_one(platform: str, body: Any) -> dict[str, Any]:
    """Validate the options of one entity; returns only the non-default values."""
    defaults = DEFAULTS.get(platform)
    if defaults is None:
        if platform in OPTIONAL_DEFAULTS and isinstance(body, Mapping) and body:
            defaults = OPTIONAL_DEFAULTS[platform]
        else:
            raise DisplayError("this entity has no display options")
    if not isinstance(body, Mapping):
        raise DisplayError("display options must be an object")
    for k in body:
        if k not in defaults:
            unknown = min(x for x in body if x not in defaults)
            raise DisplayError(f"unknown display option {unknown}")
    out: dict[str, Any] = {}
    if "binary" in body:
        if body["binary"] not in BINARY_MODES:
            raise DisplayError("binary must be bool, text or both")
        out["binary"] = body["binary"]
    if "dead_zone" in body:
        v = body["dead_zone"]
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_DEAD_ZONE:
            raise DisplayError(f"dead_zone must be a whole number 0..{MAX_DEAD_ZONE}")
        out["dead_zone"] = v
    if "reverse" in body:
        if not isinstance(body["reverse"], bool):
            raise DisplayError("reverse must be true or false")
        out["reverse"] = body["reverse"]
    if "temp_sensor" in body:
        raw_eid = body["temp_sensor"]
        if not isinstance(raw_eid, str):
            raise DisplayError("temp_sensor must be an entity_id string")
        val = raw_eid.strip().lower()
        if val and (len(val) > 255 or not _ENTITY_ID_RE.fullmatch(val)):
            raise DisplayError("temp_sensor must be a valid entity_id")
        out["temp_sensor"] = val
    if "expose_as_light" in body:
        if not isinstance(body["expose_as_light"], bool):
            raise DisplayError("expose_as_light must be true or false")
        out["expose_as_light"] = body["expose_as_light"]
    return {k: v for k, v in out.items() if defaults[k] != v}


def expose_as_light(stored_body: Mapping[str, Any] | None) -> bool:
    """Return True when ``stored_body`` enables ``expose_as_light``."""
    return bool((stored_body or {}).get("expose_as_light", False))


def stored(options: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    raw = (options or {}).get("display")
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, Mapping) and v}


def effective(platform: str, stored_body: Mapping[str, Any] | None) -> dict[str, Any]:
    base = DEFAULTS.get(platform) or OPTIONAL_DEFAULTS.get(platform) or {}
    return {**base, **stored_body} if stored_body else dict(base)


# ------------------------------------------------------------------ cover maths

def cover_position(pos: int | None, dead_zone: int, reverse: bool) -> int | None:
    if pos is None:
        return None
    if reverse:
        pos = 100 - pos
    if dead_zone:
        if pos <= dead_zone:
            return 0
        if pos >= 100 - dead_zone:
            return 100
    return pos


def cover_target(pos: int, reverse: bool) -> int:
    return 100 - pos if reverse else pos


# ------------------------------------------------------------------ binary words

# our own wording; device class -> (on, off). zh-Hans / zh-Hant / en, other languages use en.
_WORDS: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "door": ("Open", "Closed"), "window": ("Open", "Closed"), "opening": ("Open", "Closed"),
        "garage_door": ("Open", "Closed"), "motion": ("Detected", "Clear"),
        "occupancy": ("Detected", "Clear"), "presence": ("Home", "Away"), "moisture": ("Wet", "Dry"),
        "smoke": ("Detected", "Clear"), "gas": ("Detected", "Clear"),
        "carbon_monoxide": ("Detected", "Clear"), "battery": ("Low", "Normal"),
        "battery_charging": ("Charging", "Not charging"), "problem": ("Problem", "OK"),
        "tamper": ("Tampered", "Clear"), "vibration": ("Vibrating", "Still"),
        "": ("On", "Off"),
    },
    "zh-Hans": {
        "door": ("打开", "关闭"), "window": ("打开", "关闭"), "opening": ("打开", "关闭"),
        "garage_door": ("打开", "关闭"), "motion": ("有人", "无人"), "occupancy": ("有人", "无人"),
        "presence": ("在家", "离家"), "moisture": ("浸水", "干燥"), "smoke": ("有烟雾", "正常"),
        "gas": ("有燃气", "正常"), "carbon_monoxide": ("超标", "正常"), "battery": ("电量低", "正常"),
        "battery_charging": ("充电中", "未充电"), "problem": ("故障", "正常"),
        "tamper": ("被拆动", "正常"), "vibration": ("振动", "静止"), "": ("开", "关"),
    },
    "zh-Hant": {
        "door": ("開啟", "關閉"), "window": ("開啟", "關閉"), "opening": ("開啟", "關閉"),
        "garage_door": ("開啟", "關閉"), "motion": ("有人", "無人"), "occupancy": ("有人", "無人"),
        "presence": ("在家", "離家"), "moisture": ("浸水", "乾燥"), "smoke": ("有煙霧", "正常"),
        "gas": ("有燃氣", "正常"), "carbon_monoxide": ("超標", "正常"), "battery": ("電量低", "正常"),
        "battery_charging": ("充電中", "未充電"), "problem": ("故障", "正常"),
        "tamper": ("被拆動", "正常"), "vibration": ("振動", "靜止"), "": ("開", "關"),
    },
}


_LANG_MAP: dict[str, str] = {
    "en": "en",
    "zh": "zh-Hans",
    "zh-cn": "zh-Hans",
    "zh-hans": "zh-Hans",
    "zh-sg": "zh-Hans",
    "zh-hant": "zh-Hant",
    "zh-tw": "zh-Hant",
    "zh-hk": "zh-Hant",
}


def _lang(lang: str | None) -> str:
    if not lang:
        return "en"
    low = lang.lower()
    mapped = _LANG_MAP.get(low)
    if mapped is not None:
        return mapped
    return "zh-Hans" if low.startswith("zh") else "en"


def words(device_class: str | None, lang: str | None) -> tuple[str, str]:
    table = _WORDS[_lang(lang)]
    return table.get(device_class or "", table[""])


def tally_entity_groups(
    rows: Iterable[Mapping[str, Any]],
    counts: dict[str, int] | None = None,
) -> dict[str, int]:
    """Accumulate panel entity-group counts (``control``, ``sensor``, ``config``, ``diagnostic``)."""
    grp = (
        counts
        if counts is not None
        else {"control": 0, "sensor": 0, "config": 0, "diagnostic": 0}
    )
    for er_row in rows:
        ec = er_row.get("entity_category")
        if ec in ("config", "diagnostic"):
            grp[ec] = grp.get(ec, 0) + 1
        elif er_row.get("platform") in ("sensor", "binary_sensor"):
            grp["sensor"] = grp.get("sensor", 0) + 1
        else:
            grp["control"] = grp.get("control", 0) + 1
    return grp


__all__ = [
    "BINARY_MODES",
    "DEFAULTS",
    "OPTIONAL_DEFAULTS",
    "TEXT_SUFFIX",
    "DisplayError",
    "cover_position",
    "cover_target",
    "effective",
    "expose_as_light",
    "normalize_one",
    "stored",
    "tally_entity_groups",
    "words",
]
