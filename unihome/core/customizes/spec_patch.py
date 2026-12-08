"""UniHome spec patches: fix broken miot-spec definitions with data instead of code.

Patches are stored in a single urn-keyed, schema-validated JSON document (shipped defaults
plus an optional user override file). All transforms are declarative data operations with no
expression evaluation.

File shape::

    {"format": "unihome-spec-patch", "version": 1,
     "patches": {
        "<urn with or without :version>": {
            "drop":   ["s:4", "p:2.3", "p:9.*", "e:2.1", "a:5.*", "s:*"],
            "modify": {"p:2.2": {"name": "ac-mode", "format": "string", "access": ["read"],
                                  "unit": null, "value_range": [0, 100, 1],
                                  "value_list": [{"value": 1, "description": "Cool"}],
                                  "icon": "mdi:fan",
                                  "transform": {"mul": 1, "div": 100, "add": 0, "round": 2}}},
            "add":    [<miot-spec service document>, ...]},
        "<urn>": "<another urn whose patch applies too>"}}

Order: drop, then add (added elements are never dropped), then modify. A key without the
version matches every version; a full-urn entry is applied after it. ``transform`` is one of
``{"mul","div","add","round"}`` (arithmetic, in that order), ``{"map": {...}}`` or
``{"not_equal": x}``; it runs on values read from the device, after format decoding. There is
no expression evaluation.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

FORMAT_TAG = "unihome-spec-patch"
VERSION = 1
SHIPPED = Path(__file__).parent / "data" / "spec_patches.json"
TRANSFORM_KEY = "x-unihome-transform"      # set on a property document by ``modify.transform``
ICON_KEY = "x-unihome-icon"

_SELECTOR = re.compile(r"^(s):(\d+|\*)$|^([pea]):(\d+)\.(\d+|\*)$")
_MODIFY_KEY = re.compile(r"^p:(\d+)\.(\d+)$")
_FORMATS = {"bool", "uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64",
            "float", "string", "hex"}
_ACCESS = {"read", "write", "notify"}
_MODIFY_FIELDS = {"name", "format", "access", "unit", "value_range", "value_list", "icon", "transform"}
_ARITH = ("mul", "div", "add", "round")
MAX_PATCH_BYTES = 4 * 1024 * 1024
MAX_ROUND_DIGITS = 15


class SpecPatchError(ValueError):
    """The patch document does not follow the schema."""


def _fast_copy(v: Any) -> Any:
    """Clone nested dict/list containers without ``copy.deepcopy`` overhead."""
    if isinstance(v, Mapping):
        return {k: _fast_copy(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_fast_copy(x) for x in v]
    return v


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_transform(t: Any, where: str, errs: list[str]) -> None:
    if not isinstance(t, Mapping) or not t:
        errs.append(f"{where}: transform must be a non-empty object")
        return
    keys = set(t)
    if keys <= set(_ARITH):
        errs.extend(
            f"{where}: transform.{k} is not a valid number"
            for k in keys
            if (
                not _num(t[k])
                or (k == "div" and t[k] == 0)
                or (
                    k == "round"
                    and (
                        not isinstance(t[k], int)
                        or not (-MAX_ROUND_DIGITS <= t[k] <= MAX_ROUND_DIGITS)
                    )
                )
            )
        )
    elif keys == {"map"}:
        if not isinstance(t["map"], Mapping) or not t["map"]:
            errs.append(f"{where}: transform.map must be a non-empty object")
    elif keys == {"not_equal"}:
        pass
    else:
        errs.append(f"{where}: unknown transform {sorted(keys)}")


def _check_service(sd: Any, where: str, errs: list[str]) -> None:
    if not isinstance(sd, Mapping) or not isinstance(sd.get("iid"), int) or not isinstance(sd.get("type"), str):
        errs.append(f"{where}: an added service needs integer iid and a type")
        return
    for kind in ("properties", "actions", "events"):
        items = sd.get(kind) or []
        if not isinstance(items, list):
            errs.append(f"{where}.{kind}: must be a list")
            continue
        for i, d in enumerate(items):
            if not isinstance(d, Mapping) or not isinstance(d.get("iid"), int) or not isinstance(d.get("type"), str):
                errs.append(f"{where}.{kind}[{i}]: needs integer iid and a type")


def validate(doc: Any) -> list[str]:
    """Every schema problem in ``doc``; empty when it is valid."""
    errs: list[str] = []
    if not isinstance(doc, Mapping):
        return ["document is not an object"]
    if doc.get("format") != FORMAT_TAG:
        errs.append(f"format must be {FORMAT_TAG!r}")
    if doc.get("version") != VERSION:
        errs.append(f"version must be {VERSION}")
    patches = doc.get("patches")
    if not isinstance(patches, Mapping):
        return errs + ["patches must be an object"]
    for urn, entry in patches.items():
        if not isinstance(urn, str) or not urn.startswith("urn:"):
            errs.append(f"{urn!r}: key is not an urn")
            continue
        if isinstance(entry, str):
            if not entry.startswith("urn:") or entry == urn:
                errs.append(f"{urn}: alias must name another urn")
            continue
        if not isinstance(entry, Mapping):
            errs.append(f"{urn}: entry must be an object or an alias urn")
            continue
        extra = set(entry) - {"drop", "modify", "add", "note"}
        if extra:
            errs.append(f"{urn}: unknown keys {sorted(extra)}")
        drop = entry.get("drop") or []
        if not isinstance(drop, list):
            errs.append(f"{urn}: drop must be a list of selectors")
            drop = []
        errs.extend(
            f"{urn}: bad drop selector {str(sel)[:40]!r}"
            for sel in drop
            if not isinstance(sel, str) or not _SELECTOR.match(sel)
        )
        mod = entry.get("modify") or {}
        if not isinstance(mod, Mapping):
            errs.append(f"{urn}: modify must be an object")
            mod = {}
        for key, fields in mod.items():
            where = f"{urn} {key}"
            if not isinstance(key, str) or not _MODIFY_KEY.match(key):
                errs.append(f"{where}: modify key must look like p:<siid>.<piid>")
                continue
            if not isinstance(fields, Mapping) or not fields:
                errs.append(f"{where}: modify fields must be a non-empty object")
                continue
            bad = set(fields) - _MODIFY_FIELDS
            if bad:
                errs.append(f"{where}: unknown fields {sorted(bad)}")
            if "name" in fields and not (isinstance(fields["name"], str) and re.fullmatch(r"[a-z0-9-]+", fields["name"])):
                errs.append(f"{where}: name must be a lower-case spec name")
            if "format" in fields and not (isinstance(fields["format"], str) and fields["format"] in _FORMATS):
                errs.append(f"{where}: unknown format {str(fields['format'])[:40]!r}")
            if "access" in fields and (not isinstance(fields["access"], list)
                                       or not all(isinstance(a, str) and a in _ACCESS for a in fields["access"])):
                errs.append(f"{where}: access must be a list of read/write/notify")
            if "unit" in fields and fields["unit"] is not None and not isinstance(fields["unit"], str):
                errs.append(f"{where}: unit must be text or null")
            if "value_range" in fields:
                vr = fields["value_range"]
                if not (isinstance(vr, list) and len(vr) in (2, 3) and all(_num(x) for x in vr) and vr[0] <= vr[1]):
                    errs.append(f"{where}: value_range must be [min, max(, step)]")
            if "value_list" in fields:
                vl = fields["value_list"]
                if not (isinstance(vl, list) and vl and all(isinstance(x, Mapping) and "value" in x
                                                           and isinstance(x.get("description"), str) for x in vl)):
                    errs.append(f"{where}: value_list must be a list of {{value, description}}")
            if "transform" in fields:
                _check_transform(fields["transform"], where, errs)
        add = entry.get("add") or []
        if not isinstance(add, list):
            errs.append(f"{urn}: add must be a list of services")
            add = []
        for i, sd in enumerate(add):
            _check_service(sd, f"{urn} add[{i}]", errs)
    return errs


def urn_base(urn: str) -> str:
    """The urn without its trailing version number (first six fields)."""
    parts = (urn or "").split(":")
    return ":".join(parts[:6]) if len(parts) > 6 else (urn or "")


class SpecPatches:
    """Patch data merged from the shipped file and optional user files (later files win)."""

    __slots__ = ("errors", "patches")

    def __init__(self, patches: Mapping[str, Any] | None = None, *, errors: Iterable[str] = ()) -> None:
        self.patches: dict[str, Any] = dict(patches or {})
        self.errors: list[str] = list(errors)

    def __len__(self) -> int:
        return len(self.patches)

    def entries_for(self, urn: str) -> list[dict[str, Any]]:
        """Entries that apply to ``urn``: base (no version) first, then the exact urn."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for key in dict.fromkeys((urn_base(urn), urn)):
            k, hops = key, 0
            chain: list[dict[str, Any]] = []
            while isinstance(k, str) and k in self.patches and k not in seen and hops < 5:
                seen.add(k)
                v = self.patches[k]
                if isinstance(v, str):
                    k, hops = v, hops + 1
                    continue
                chain.append(v)
                break
            out.extend(chain)
        return out

    def has(self, urn: str) -> bool:
        return bool(self.entries_for(urn))

    def summary(self) -> dict[str, Any]:
        """Return compact counts and validation errors for diagnostics."""
        aliases = sum(1 for v in self.patches.values() if isinstance(v, str))
        return {
            "entries": len(self.patches),
            "rules": len(self.patches) - aliases,
            "aliases": aliases,
            "errors": list(self.errors[:20]),
        }

    def apply(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        """A patched copy of one spec instance document (the input is not changed)."""
        if not isinstance(doc, Mapping):
            return doc  # type: ignore[return-value]
        entries = [e for e in self.entries_for(str(doc.get("type") or "")) if isinstance(e, Mapping)]
        if not entries:
            return doc  # type: ignore[return-value]
        out = _fast_copy(doc)
        raw = out.get("services")
        services = _clean_services(raw if isinstance(raw, list) else [])
        for e in entries:
            services = _drop(services, _listed(e.get("drop")))
        for e in entries:
            services = _add(services, _listed(e.get("add")))
        for e in entries:
            mod = e.get("modify")
            _modify(services, mod if isinstance(mod, Mapping) else {})
        out["services"] = services
        return out


def _listed(v: Any) -> list[Any]:
    return list(v) if isinstance(v, (list, tuple)) else []


def _ident(v: Any) -> bool:
    return isinstance(v, (int, str)) and not isinstance(v, bool)


def _clean_services(services: list[Any]) -> list[dict[str, Any]]:
    """Only the services and elements that can be addressed by an id: a patch never has to
    guess what to do with a malformed one (parsing the document rejects it later)."""
    out = []
    for sd in services:
        if not isinstance(sd, dict) or not _ident(sd.get("iid")):
            continue
        for kind in _KIND.values():
            items = sd.get(kind)
            if items is None:
                continue
            sd[kind] = ([d for d in items if isinstance(d, dict) and _ident(d.get("iid"))]
                        if isinstance(items, list) else [])
        out.append(sd)
    return out


def _iid_key(d: Mapping[str, Any]) -> int:
    try:
        return int(d.get("iid") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _drops(sel: Iterable[str]) -> tuple[set[str], set[tuple[str, str, str]]]:
    svc: set[str] = set()
    elem: set[tuple[str, str, str]] = set()
    for s in sel:
        m = _SELECTOR.match(s) if isinstance(s, str) else None
        if not m:
            continue
        if m.group(1):
            svc.add(m.group(2))
        else:
            elem.add((m.group(3), m.group(4), m.group(5)))
    return svc, elem


_KIND = {"p": "properties", "a": "actions", "e": "events"}


def _drop(services: list[dict[str, Any]], sel: Iterable[str]) -> list[dict[str, Any]]:
    svc, elem = _drops(sel)
    if not svc and not elem:
        return services
    kept = []
    for sd in services:
        siid = str(sd.get("iid"))
        if "*" in svc or siid in svc:
            continue
        for k, kind in _KIND.items():
            items = sd.get(kind)
            if not items:
                continue
            sd[kind] = [d for d in items if (k, siid, "*") not in elem and (k, siid, str(d.get("iid"))) not in elem]
        kept.append(sd)
    return kept


def _add(services: list[dict[str, Any]], add: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_iid = {sd.get("iid"): sd for sd in services}
    for new in add:
        if not isinstance(new, Mapping) or not _ident(new.get("iid")):
            continue
        new = _clean_services([_fast_copy(new)])[0]
        cur = by_iid.get(new.get("iid"))
        if cur is None:
            services.append(new)
            by_iid[new.get("iid")] = new
            continue
        for kind in _KIND.values():          # same siid: merge elements, the patch wins per iid
            if not new.get(kind):
                continue
            items = {d.get("iid"): d for d in cur.get(kind) or ()}
            for d in new[kind]:
                items[d.get("iid")] = d
            cur[kind] = sorted(items.values(), key=_iid_key)
    return sorted(services, key=_iid_key)


def _rename(type_urn: str, name: str) -> str:
    parts = (type_urn or "").split(":")
    if len(parts) >= 4:
        parts[3] = name
        return ":".join(parts)
    return f"urn:miot-spec-v2:property:{name}:00000000"


def _modify(services: list[dict[str, Any]], mod: Mapping[str, Mapping[str, Any]]) -> None:
    if not mod:
        return
    index: dict[tuple[int, int], dict[str, Any]] = {}
    for sd in services:
        for pd in sd.get("properties") or ():
            index[(sd.get("iid"), pd.get("iid"))] = pd
    for key, fields in mod.items():
        m = _MODIFY_KEY.match(key) if isinstance(key, str) else None
        pd = index.get((int(m.group(1)), int(m.group(2)))) if m else None
        if pd is None or not isinstance(fields, Mapping):
            continue
        for f, v in fields.items():
            try:
                _set_field(pd, f, v)
            except (TypeError, ValueError, AttributeError):
                _LOG.warning("spec patch field %s of %s ignored", str(f)[:20], str(key)[:20])


def _set_field(pd: dict[str, Any], f: str, v: Any) -> None:
    if f == "name":
        pd["type"] = _rename(str(pd.get("type") or ""), v)
    elif f == "unit":
        if v is None:
            pd.pop("unit", None)
        else:
            pd["unit"] = v
    elif f == "value_range":
        pd["value-range"] = list(v)
        pd.pop("value-list", None)
    elif f == "value_list":
        pd["value-list"] = [dict(x) for x in v]
        pd.pop("value-range", None)
    elif f == "transform":
        pd[TRANSFORM_KEY] = dict(v)
    elif f == "icon":
        pd[ICON_KEY] = v
    else:
        pd[f] = _fast_copy(v)


# ------------------------------------------------------------------ values


def apply_transform(t: Mapping[str, Any] | None, value: Any) -> Any:
    """Run a patch ``transform`` on a value read from a device (never raises)."""
    if not isinstance(t, Mapping) or not t or value is None:
        return value
    try:
        if "map" in t:
            m = t["map"]
            if not isinstance(m, Mapping):
                return value
            try:
                if value in m:
                    return m[value]
            except TypeError:
                pass
            return m.get(str(value), value)
        if "not_equal" in t:
            return value != t["not_equal"]
        mul = t.get("mul", 1)
        div = t.get("div", 1)
        add = t.get("add", 0)
        if not (_num(mul) and _num(div) and div != 0 and _num(add)):
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            num: int | float = float(value)
        else:
            num = value
        if not math.isfinite(num):
            return value
        v = num * mul / div + add
        if not math.isfinite(v):
            return value
        if "round" in t:
            r = t["round"]
            if not _num(r) or not isinstance(r, int) or not (-MAX_ROUND_DIGITS <= r <= MAX_ROUND_DIGITS):
                return value
            v = round(v, r) if r > 0 else round(v)     # round(x) is already an int
        return v
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return value


def _modify_sort_key(key: str) -> tuple[int, int, str]:
    m = _MODIFY_KEY.match(key)
    if m:
        return (int(m.group(1)), int(m.group(2)), key)
    return (0, 0, key)


def normalize_document(
    doc: Mapping[str, Any],
    *,
    source: str | None = None,
) -> dict[str, Any]:
    """Validate and return a canonically ordered copy of a spec patch document."""
    errs = validate(doc)
    if errs:
        raise SpecPatchError("; ".join(errs[:5]))
    patches_in = doc["patches"]
    normalized_patches: dict[str, Any] = {}
    for urn in sorted(patches_in):
        entry = patches_in[urn]
        if isinstance(entry, str):
            normalized_patches[urn] = entry
            continue
        norm_entry: dict[str, Any] = {}
        if "note" in entry:
            norm_entry["note"] = entry["note"]
        if entry.get("drop"):
            norm_entry["drop"] = list(dict.fromkeys(entry["drop"]))
        if entry.get("add"):
            norm_entry["add"] = sorted(
                (_fast_copy(s) for s in entry["add"]),
                key=_iid_key,
            )
        if entry.get("modify"):
            mod_in = entry["modify"]
            norm_entry["modify"] = {
                k: _fast_copy(mod_in[k])
                for k in sorted(mod_in, key=_modify_sort_key)
            }
        normalized_patches[urn] = norm_entry
    out: dict[str, Any] = {
        "format": FORMAT_TAG,
        "version": VERSION,
    }
    chosen_source = source if source is not None else doc.get("source")
    if isinstance(chosen_source, str) and chosen_source.strip():
        out["source"] = chosen_source.strip()
    out["patches"] = normalized_patches
    return out


# ------------------------------------------------------------------ loading


def _read(path: Path) -> Any:
    if path.suffix == ".gz":
        import gzip

        with gzip.open(path, "rt", encoding="utf-8") as fh:
            text = fh.read(MAX_PATCH_BYTES + 1)
        if len(text.encode("utf-8")) > MAX_PATCH_BYTES:
            raise ValueError("patch file too large")
        return json.loads(text)
    if path.stat().st_size > MAX_PATCH_BYTES:
        raise ValueError("patch file too large")
    return json.loads(path.read_text(encoding="utf-8"))


def load_patches(*paths: str | Path | None, shipped: bool = True) -> SpecPatches:
    """Shipped data plus each existing user file in order. An invalid file is skipped as a
    whole (its errors are kept on the result and logged); missing files are ignored."""
    merged: dict[str, Any] = {}
    errors: list[str] = []
    shipped_files: list[Path] = []
    if shipped:
        shipped_gz = SHIPPED.with_suffix(".json.gz")
        shipped_files.append(SHIPPED if SHIPPED.is_file() else shipped_gz)
    files: list[Path] = shipped_files + [Path(p) for p in paths if p]
    for path in files:
        if not path.is_file():
            continue
        try:
            doc = _read(path)
        except (OSError, ValueError, RecursionError) as e:
            errors.append(f"{path.name}: unreadable ({type(e).__name__})")
            continue
        errs = validate(doc)
        if errs:
            errors.extend(f"{path.name}: {e}" for e in errs[:20])
            _LOG.warning("spec patch file %s ignored: %d schema error(s), first: %s", path.name, len(errs), errs[0])
            continue
        merged.update(doc["patches"])
    return SpecPatches(merged, errors=errors)
