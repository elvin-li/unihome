"""Import filters and the home picker.

Stored in the entry options under ``filters`` and edited only in the panel (there is no options
flow). Shape::

    {
      "homes":      ["Home", ...],                       # empty = every home
      "rooms":      {"mode": "include"|"exclude", "items": [...]},
      "connection": {"mode": ..., "items": ["wifi", "ble", "mesh", "zigbee", ...]},
      "models":     {"mode": ..., "items": ["lumi.sensor_magnet.v2", ...]},
      "devices":    {"mode": ..., "items": ["<did>", ...]},
      "logic":      "or" | "and",
    }

How a device is judged:

* A device with a known home outside the picked homes is out. Devices with no home (found only
  on the LAN, never seen in the cloud list) are never dropped by the home picker.
* Every category with ``mode: include`` and at least one item makes one "include" set; the
  include sets are joined with OR (any of them) or AND (all of them). No include category means
  everything is included.
* The ``exclude`` categories are joined the same way and taken away from the result.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from ..const import fast_copy

CATEGORIES: tuple[str, ...] = ("rooms", "connection", "models", "devices")
MODES = ("include", "exclude")
LOGICS = ("or", "and")
MAX_ITEMS = 2000
MAX_ITEM_LEN = 128

DEFAULT_FILTERS: dict[str, Any] = {
    "homes": [],
    **{c: {"mode": "exclude", "items": []} for c in CATEGORIES},
    "logic": "or",
}


class FilterError(ValueError):
    pass


def default_filters() -> dict[str, Any]:
    return fast_copy(DEFAULT_FILTERS)


def _items(v: Any, what: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple)) or len(v) > MAX_ITEMS:
        raise FilterError(f"{what} must be a list")
    out: list[str] = []
    seen: set[str] = set()
    for x in v:
        if isinstance(x, bool) or not isinstance(x, (str, int)):
            raise FilterError(f"{what} items must be text")
        s = str(x).strip()
        if not s or len(s) > MAX_ITEM_LEN:
            raise FilterError(f"{what} has an empty or too long item")
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def normalize(raw: Any) -> dict[str, Any]:
    """Validate a filter object from the panel (or the store); missing parts get defaults."""
    if raw is None:
        return default_filters()
    if not isinstance(raw, Mapping):
        raise FilterError("filters must be an object")
    unknown = set(raw) - set(DEFAULT_FILTERS)
    if unknown:
        raise FilterError(f"unknown filter {min(unknown)}")
    out = default_filters()
    out["homes"] = _items(raw.get("homes"), "homes")
    for c in CATEGORIES:
        body = raw.get(c)
        if body is None:
            continue
        if not isinstance(body, Mapping) or set(body) - {"mode", "items"}:
            raise FilterError(f"{c} must be {{mode, items}}")
        mode = body.get("mode", "exclude")
        if mode not in MODES:
            raise FilterError(f"{c}.mode must be include or exclude")
        out[c] = {"mode": mode, "items": _items(body.get("items"), c)}
    logic = raw.get("logic", "or")
    if logic not in LOGICS:
        raise FilterError("logic must be or / and")
    out["logic"] = logic
    return out


def stored(options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Filters from stored entry options; a damaged value falls back to "everything"."""
    try:
        return normalize((options or {}).get("filters"))
    except FilterError:
        return default_filters()


def is_default(f: Mapping[str, Any]) -> bool:
    return not f.get("homes") and not any((f.get(c) or {}).get("items") for c in CATEGORIES)


# ------------------------------------------------------------------ facts

def connection_of(info: Any) -> str:
    proto = str(getattr(info, "protocol", "") or "").lower()
    if proto:
        return proto
    model = str(getattr(info, "model", "") or "")
    if getattr(info, "parent_did", None):
        return "subdevice"
    return "wifi" if model else "unknown"


def facts(info: Any) -> dict[str, str]:
    extra = getattr(info, "extra", None) or {}
    return {
        "did": str(info.did),
        "home": str(extra.get("home") or extra.get("home_name") or ""),
        "rooms": str(extra.get("room") or extra.get("room_name") or ""),
        "connection": connection_of(info),
        "models": str(getattr(info, "model", "") or ""),
        "devices": str(info.did),
    }


def _join(sets: list[set[str]], logic: str) -> set[str]:
    if not sets:
        return set()
    return set.union(*sets) if logic == "or" else set.intersection(*sets)


def matches(info: Any, f: Mapping[str, Any]) -> bool:
    """Return True when single *info* passes normalized filter *f* without dict allocations."""
    if is_default(f):
        return True
    homes = f.get("homes") or ()
    extra = getattr(info, "extra", None) or {}
    if homes:
        home = str(extra.get("home") or extra.get("home_name") or "")
        if home and home not in homes:
            return False
    logic = f.get("logic", "or")
    is_and = logic == "and"
    has_inc = False
    inc_hit = False
    has_exc = False
    exc_hit = is_and  # for "and", starts True and clears on first miss; for "or", starts False
    did_val: str | None = None
    room_val: str | None = None
    conn_val: str | None = None
    model_val: str | None = None

    for c in CATEGORIES:
        body = f.get(c) or {}
        items = body.get("items") or ()
        if not items:
            continue
        if c == "devices":
            if did_val is None:
                did_val = str(info.did)
            val = did_val
        elif c == "rooms":
            if room_val is None:
                room_val = str(extra.get("room") or extra.get("room_name") or "")
            val = room_val
        elif c == "connection":
            if conn_val is None:
                conn_val = connection_of(info)
            val = conn_val
        else:
            if model_val is None:
                model_val = str(getattr(info, "model", "") or "")
            val = model_val
        hit = val in items
        if body.get("mode") == "include":
            has_inc = True
            if is_and:
                if not hit:
                    return False
                inc_hit = True
            elif hit:
                inc_hit = True
        else:
            has_exc = True
            if is_and:
                if not hit:
                    exc_hit = False
            elif hit:
                return False
    if has_inc and not inc_hit:
        return False
    return not (has_exc and exc_hit)


def included(devices: Iterable[Any], f: Mapping[str, Any]) -> set[str]:
    """dids that pass the filter (``f`` must already be normalized)."""
    if is_default(f):
        return {str(d.did) for d in devices}
    homes = set(f.get("homes") or ())
    by_did: dict[str, dict[str, str]] = {}
    for d in devices:
        r = facts(d)
        if not homes or not r["home"] or r["home"] in homes:
            by_did[r["did"]] = r
    if not by_did:
        return set()
    logic = f.get("logic", "or")
    inc: list[set[str]] = []
    exc: list[set[str]] = []
    for c in CATEGORIES:
        body = f.get(c) or {}
        items = set(body.get("items") or ())
        if not items:
            continue
        if c == "devices":
            hit = items & by_did.keys()
        else:
            hit = {did for did, r in by_did.items() if r[c] in items}
        (inc if body.get("mode") == "include" else exc).append(hit)
    keep = _join(inc, logic) if inc else set(by_did)
    if exc:
        keep -= _join(exc, logic)
    return keep


def preview(devices: Iterable[Any], f: Mapping[str, Any]) -> dict[str, Any]:
    devs = devices if isinstance(devices, Collection) else list(devices)
    keep = included(devs, f)
    return {"total": len(devs), "included": len(keep), "excluded": len(devs) - len(keep),
            "included_dids": sorted(keep)}


def choices(
    devices: Iterable[Any],
    *,
    model_names: Mapping[str, str] | None = None,
    lang: str = "zh",
) -> dict[str, Any]:
    """What the panel offers in each picker, with device counts and localized product names."""
    counts: dict[str, dict[str, int]] = {k: {} for k in ("home", "rooms", "connection", "models")}
    rows = []
    for d in devices:
        r = facts(d)
        for k in counts:
            if r[k]:
                counts[k][r[k]] = counts[k].get(r[k], 0) + 1
        rows.append({"did": r["did"], "name": str(getattr(d, "name", "") or r["models"] or r["did"]),
                     "model": r["models"], "room": r["rooms"], "home": r["home"],
                     "connection": r["connection"]})

    def lst(k: str) -> list[dict[str, Any]]:
        return [{"value": v, "count": n} for v, n in sorted(counts[k].items())]

    if model_names is not None:
        mnames = {k: v for k, v in model_names.items() if isinstance(k, str) and isinstance(v, str) and v}
    else:
        from unihome.core.customizes.product_names import disambiguate_model_names

        mnames = disambiguate_model_names(counts["models"].keys(), lang=lang)

    return {"homes": lst("home"), "rooms": lst("rooms"), "connection": lst("connection"),
            "models": lst("models"), "model_names": mnames,
            "devices": sorted(rows, key=lambda x: (x["home"], x["room"], x["name"]))}


__all__ = ["CATEGORIES", "DEFAULT_FILTERS", "FilterError", "choices", "default_filters", "facts",
           "included", "is_default", "matches", "normalize", "preview", "stored"]
