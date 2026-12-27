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
import os
import re
import stat
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from unihome.core.customizes.store import _clone

_LOG = logging.getLogger(__name__)

FORMAT_TAG = "unihome-spec-patch"
VERSION = 1
SHIPPED = Path(__file__).parent / "data" / "spec_patches.json"
_DEFAULT_SHIPPED = SHIPPED
TRANSFORM_KEY = "x-unihome-transform"      # set on a property document by ``modify.transform``
ICON_KEY = "x-unihome-icon"

_SELECTOR = re.compile(r"^(s):(\d+|\*)$|^([pea]):(\d+)\.(\d+|\*)$")
_MODIFY_KEY = re.compile(r"^p:(\d+)\.(\d+)$")
_SPEC_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_FORMATS = {"bool", "uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64",
            "float", "string", "hex"}
_ACCESS = {"read", "write", "notify"}
_MODIFY_FIELDS = {"name", "format", "access", "unit", "value_range", "value_list", "icon", "transform"}
_ARITH = ("mul", "div", "add", "round")
_ARITH_SET = frozenset(_ARITH)
_ENTRY_KEYS = frozenset({"drop", "modify", "add", "note"})
MAX_PATCH_BYTES = 4 * 1024 * 1024
MAX_ROUND_DIGITS = 15
_PATCH_CACHE_MAX = 8
_PATCH_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()
_CACHE_LOCK = threading.RLock()


class SpecPatchError(ValueError):
    """The patch document does not follow the schema."""


def is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


_num = is_finite_number


def clear_cache() -> None:
    """Release cached parsed spec patch files."""
    with _CACHE_LOCK:
        _PATCH_CACHE.clear()


def _check_transform(t: Any, where: str, errs: list[str]) -> None:
    if not isinstance(t, Mapping) or not t:
        errs.append(f"{where}: transform must be a non-empty object")
        return
    keys = set(t)
    if keys <= _ARITH_SET:
        errs.extend(
            f"{where}: transform.{k} is not a valid number"
            for k in keys
            if (
                not _num(t[k])
                or (k == "div" and t[k] == 0)
                or (
                    k == "round"
                    and (
                        isinstance(t[k], bool)
                        or not isinstance(t[k], int)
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
    if (
        not isinstance(sd, Mapping)
        or isinstance(sd.get("iid"), bool)
        or not isinstance(sd.get("iid"), int)
        or not isinstance(sd.get("type"), str)
    ):
        errs.append(f"{where}: an added service needs integer iid and a type")
        return
    for kind in ("properties", "actions", "events"):
        items = sd.get(kind) or []
        if not isinstance(items, list):
            errs.append(f"{where}.{kind}: must be a list")
            continue
        for i, d in enumerate(items):
            if (
                not isinstance(d, Mapping)
                or isinstance(d.get("iid"), bool)
                or not isinstance(d.get("iid"), int)
                or not isinstance(d.get("type"), str)
            ):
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
        extra = set(entry) - _ENTRY_KEYS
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
            if "name" in fields and not (isinstance(fields["name"], str) and _SPEC_NAME_RE.fullmatch(fields["name"])):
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
                if not (
                    isinstance(vr, list)
                    and len(vr) in (2, 3)
                    and all(_num(x) for x in vr)
                    and vr[0] <= vr[1]
                    and (len(vr) == 2 or vr[2] > 0)
                ):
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

    __slots__ = ("_rodata_shipped", "errors", "patches")

    def __init__(
        self,
        patches: Mapping[str, Any] | None = None,
        *,
        errors: Iterable[str] = (),
        rodata_shipped: bool = False,
    ) -> None:
        self.patches: dict[str, Any] = dict(patches or {})
        self.errors: list[str] = list(errors)
        self._rodata_shipped: bool = bool(rodata_shipped)

    def __len__(self) -> int:
        if not self._rodata_shipped:
            return len(self.patches)
        from unihome.core.spec_store import get_spec_store

        shipped_cnt = int(get_spec_store().manifest().get("patch_count", 0))
        return max(shipped_cnt, len(self.patches))

    def entries_for(self, urn: str) -> list[dict[str, Any]]:
        """Entries that apply to ``urn``: base (no version) first, then the exact urn."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        if not self._rodata_shipped:
            for key in dict.fromkeys((urn_base(urn), urn)):
                k, hops = key, 0
                while isinstance(k, str) and k in self.patches and k not in seen and hops < 5:
                    seen.add(k)
                    v = self.patches[k]
                    if isinstance(v, str):
                        k, hops = v, hops + 1
                        continue
                    if isinstance(v, dict):
                        out.append(v)
                    break
            return out

        from unihome.core.spec_store import get_spec_store
        from unihome.net.jsonwire import loads as _fast_loads

        store = get_spec_store()
        if not self.patches:
            return store.spec_patch_entries(urn)
        for key in dict.fromkeys((urn_base(urn), urn)):
            k: Any = key
            hops = 0
            while isinstance(k, str) and k and k not in seen and hops < 5:
                seen.add(k)
                if k in self.patches:
                    v = self.patches[k]
                else:
                    raw = store._eng.get_spec_patch_bytes(k)
                    if raw is None:
                        break
                    v = _fast_loads(raw)
                if isinstance(v, str):
                    k, hops = v, hops + 1
                    continue
                if isinstance(v, dict):
                    out.append(v)
                break
        return out

    def has(self, urn: str) -> bool:
        return bool(self.entries_for(urn))

    def summary(self) -> dict[str, Any]:
        """Return compact counts and validation errors for diagnostics."""
        user_aliases = sum(1 for v in self.patches.values() if isinstance(v, str))
        user_entries = len(self.patches)
        user_rules = user_entries - user_aliases
        if not self._rodata_shipped:
            return {
                "entries": user_entries,
                "rules": user_rules,
                "aliases": user_aliases,
                "errors": list(self.errors[:20]),
            }
        from unihome.core.spec_store import get_spec_store

        store = get_spec_store()
        manifest = store.manifest()
        shipped_entries = int(manifest.get("patch_count", 0))
        shipped_aliases = int(manifest.get("patch_alias_count", 0))
        shipped_rules = max(0, shipped_entries - shipped_aliases)
        overridden_entries = 0
        overridden_aliases = 0
        for key in self.patches:
            raw = store._eng.get_spec_patch_bytes(key)
            if raw is not None:
                overridden_entries += 1
                if raw.lstrip().startswith(b'"'):
                    overridden_aliases += 1
        overridden_rules = overridden_entries - overridden_aliases
        entries = max(0, shipped_entries - overridden_entries) + user_entries
        aliases = max(0, shipped_aliases - overridden_aliases) + user_aliases
        rules = max(0, shipped_rules - overridden_rules) + user_rules
        return {
            "entries": entries,
            "rules": rules,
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
        out = dict(doc)
        raw = out.get("services")
        services = _clean_services(raw if isinstance(raw, list) else [])
        for e in entries:
            services = _drop(services, _listed(e.get("drop")))
        for e in entries:
            services = _add(services, _listed(e.get("add")))
        for e in entries:
            mod = e.get("modify")
            _modify(services, mod if isinstance(mod, Mapping) else {}, copy_on_write=True)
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
        sd_copy = dict(sd)
        for kind in _KIND.values():
            items = sd_copy.get(kind)
            if items is None:
                continue
            if isinstance(items, list):
                if not all(isinstance(d, dict) and _ident(d.get("iid")) for d in items):
                    sd_copy[kind] = [d for d in items if isinstance(d, dict) and _ident(d.get("iid"))]
            else:
                sd_copy[kind] = []
        out.append(sd_copy)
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
        if elem:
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
        new = _clean_services([_clone(new)])[0]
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


def _modify(
    services: list[dict[str, Any]],
    mod: Mapping[str, Mapping[str, Any]],
    *,
    copy_on_write: bool = False,
) -> None:
    if not mod:
        return
    index: dict[tuple[Any, Any], tuple[dict[str, Any], int, dict[str, Any]]] = {}
    for sd in services:
        props = sd.get("properties")
        if not props:
            continue
        siid = sd.get("iid")
        for idx, pd in enumerate(props):
            index[(siid, pd.get("iid"))] = (sd, idx, pd)
    copied_lists: set[int] = set()
    copied_pds: set[tuple[Any, Any]] = set()
    for key, fields in mod.items():
        m = _MODIFY_KEY.match(key) if isinstance(key, str) else None
        if not m:
            continue
        ref = (int(m.group(1)), int(m.group(2)))
        hit = index.get(ref)
        if hit is None or not isinstance(fields, Mapping):
            continue
        sd, idx, pd = hit
        if copy_on_write:
            sd_id = id(sd)
            if sd_id not in copied_lists:
                sd["properties"] = list(sd["properties"])
                copied_lists.add(sd_id)
            if ref not in copied_pds:
                pd = dict(pd)
                sd["properties"][idx] = pd
                index[ref] = (sd, idx, pd)
                copied_pds.add(ref)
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
        pd[f] = _clone(v)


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
            v = round(v, r) if r > 0 else int(round(v, r))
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
                (_clone(s) for s in entry["add"]),
                key=_iid_key,
            )
        if entry.get("modify"):
            mod_in = entry["modify"]
            norm_entry["modify"] = {
                k: _clone(mod_in[k])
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


def _stat_regular(path: Path) -> os.stat_result | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _read(path: Path, *, st_size: int | None = None) -> Any:
    if path.suffix == ".gz":
        import gzip

        with gzip.open(path, "rb") as fh:
            raw = fh.read(MAX_PATCH_BYTES + 1)
        if len(raw) > MAX_PATCH_BYTES:
            raise ValueError("patch file too large")
        return json.loads(raw)
    size = path.stat().st_size if st_size is None else st_size
    if size > MAX_PATCH_BYTES:
        raise ValueError("patch file too large")
    return json.loads(path.read_bytes())


def load_patches(
    *paths: str | Path | None,
    shipped: bool = True,
    lazy_shipped: bool = False,
) -> SpecPatches:
    """Shipped data plus each existing user file in order. An invalid file is skipped as a
    whole (its errors are kept on the result and logged); missing files are ignored."""
    merged: dict[str, Any] = {}
    errors: list[str] = []
    candidates: list[tuple[Path, os.stat_result]] = []
    use_rodata = bool(shipped and lazy_shipped and SHIPPED == _DEFAULT_SHIPPED)
    if shipped and not use_rodata:
        st = _stat_regular(SHIPPED)
        if st is not None:
            candidates.append((SHIPPED, st))
        else:
            shipped_gz = SHIPPED.with_suffix(".json.gz")
            st = _stat_regular(shipped_gz)
            if st is not None:
                candidates.append((shipped_gz, st))
    for p in paths:
        if not p:
            continue
        path = Path(p)
        st = _stat_regular(path)
        if st is not None:
            candidates.append((path, st))
    for path, st in candidates:
        cache_key = (str(path), st.st_mtime_ns, st.st_size)
        with _CACHE_LOCK:
            cached = _PATCH_CACHE.get(cache_key)
            if cached is not None:
                _PATCH_CACHE.move_to_end(cache_key)
                merged.update(cached)
                continue
        try:
            doc = _read(path, st_size=st.st_size)
        except (OSError, ValueError, RecursionError) as e:
            errors.append(f"{path.name}: unreadable ({type(e).__name__})")
            continue
        errs = validate(doc)
        if errs:
            errors.extend(f"{path.name}: {e}" for e in errs[:20])
            _LOG.warning("spec patch file %s ignored: %d schema error(s), first: %s", path.name, len(errs), errs[0])
            continue
        patches = doc["patches"]
        with _CACHE_LOCK:
            _PATCH_CACHE[cache_key] = patches
            _PATCH_CACHE.move_to_end(cache_key)
            while len(_PATCH_CACHE) > _PATCH_CACHE_MAX:
                _PATCH_CACHE.popitem(last=False)
        merged.update(patches)
    return SpecPatches(merged, errors=errors, rodata_shipped=use_rodata)
