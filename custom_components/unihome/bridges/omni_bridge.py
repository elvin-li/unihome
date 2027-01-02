"""SmartCore OmniSwitchboard manager unifying HAP, Matter, Gemini, Drivers, and HA via Rust OmniStateEngine."""
from __future__ import annotations



import asyncio
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from contextlib import suppress
import logging
import math
import re
import time
from typing import Any
import uuid

from homeassistant.core import Context, HomeAssistant, callback

from unihome.net.jsonwire import dumps_compact as _json_dumps, loads as _json_loads

from .._util import (
    accepts_kw,
    enum_str,
    get_entity_entry,
    iter_area_entries,
    iter_device_entries,
    run_blocking,
    update_entry_options,
)
from .base import ManagedBridge

_LOG = logging.getLogger(__name__)
_DRAIN_INTERVAL_S = 0.05
_DRAIN_IDLE_MAX_S = 0.25
_SELF_CTX_TTL_MS = 2500

_INGEST_NOOP = 0
_INGEST_PUSHED = 1 << 0
_INGEST_REMOVED = 1 << 1
_INGEST_NEED_META = 1 << 2
_INGEST_ADMITTED_HAP = 1 << 3
_INGEST_ADMITTED_MATTER = 1 << 4


def _get_native() -> Any:
    from ..native import get_native_core

    return get_native_core()


class _RustLastPushedView(MutableMapping[str, tuple[str, dict[str, Any]]]):
    """Zero-duplication MutableMapping proxy reading `(state, attrs)` straight from Rust `OmniStateEngine`."""

    __slots__ = ("_fallback", "_mgr")

    def __init__(self, mgr: SmartCoreOmniManager) -> None:
        self._mgr = mgr
        self._fallback: dict[str, tuple[str, dict[str, Any]]] = {}

    def __getitem__(self, key: str) -> tuple[str, dict[str, Any]]:
        eng = self._mgr._state_engine
        if eng is not None:
            got = eng.get_last_pushed(key)
            if got is not None:
                return (str(got[0]), dict(got[1]))
        if key in self._fallback:
            return self._fallback[key]
        raise KeyError(key)

    def __setitem__(self, key: str, value: tuple[str, dict[str, Any]]) -> None:
        self._fallback[key] = value

    def __delitem__(self, key: str) -> None:
        removed = False
        eng = self._mgr._state_engine
        if eng is not None:
            removed = bool(eng.drop_last_pushed(key))
        if key in self._fallback:
            del self._fallback[key]
            removed = True
        if not removed:
            raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        eng = self._mgr._state_engine
        seen: set[str] = set()
        if eng is not None:
            for k in eng.all_last_pushed_eids():
                seen.add(k)
                yield k
        for k in self._fallback:
            if k not in seen:
                yield k

    def __len__(self) -> int:
        eng = self._mgr._state_engine
        if eng is None:
            return len(self._fallback)
        eids = set(eng.all_last_pushed_eids())
        eids.update(self._fallback)
        return len(eids)

    def clear(self) -> None:
        self._fallback.clear()
        eng = self._mgr._state_engine
        if eng is not None:
            for k in eng.all_last_pushed_eids():
                eng.drop_last_pushed(k)


def _compile_hap_rust_filters(nat: Any, hap_mgr: Any) -> list[Any]:
    """Compile running primary & sub-bridge HAP filter dicts into Rust `CompiledEntityFilter`s."""
    flt_cls = getattr(nat, "CompiledEntityFilter", None)
    if not callable(flt_cls) or hap_mgr is None:
        return []
    out: list[Any] = []
    cfg = getattr(hap_mgr, "_config", None) or {}
    if getattr(hap_mgr, "_server", None) is not None:
        active = cfg.get("active")
        flt = active.get("filter") if isinstance(active, Mapping) else None
        out.append(flt_cls(flt if isinstance(flt, Mapping) else None))
    bridges = cfg.get("bridges") or {}
    for bid in getattr(hap_mgr, "_sub_servers", ()) or ():
        bcfg = bridges.get(bid)
        flt = bcfg.get("filter") if isinstance(bcfg, Mapping) else None
        out.append(flt_cls(flt if isinstance(flt, Mapping) else None))
    return out


def _compile_matter_rust_filter(nat: Any, mat_mgr: Any) -> Any:
    """Compile simple single-clause Matter filters into Rust `CompiledEntityFilter`, else `None` for fallback."""
    flt_cls = getattr(nat, "CompiledEntityFilter", None)
    if not callable(flt_cls) or mat_mgr is None or not getattr(mat_mgr, "_running", False):
        return None
    if getattr(mat_mgr, "_bridged_eids", None) is None:
        return None
    flt = (getattr(mat_mgr, "_config", None) or {}).get("filter")
    if not isinstance(flt, Mapping) or not flt:
        return flt_cls(None)
    raw_flt = flt.get("raw_hamh_filter")
    raw_inc_mode = raw_flt.get("includeMode") if isinstance(raw_flt, Mapping) else None
    inc_all = (
        str(flt.get("include_mode") or flt.get("includeMode") or raw_inc_mode or "any")
        .strip()
        .lower()
        == "all"
    )
    has_sec_inc = bool(flt.get("areas") or flt.get("labels") or flt.get("platforms"))
    has_pri_inc = bool(flt.get("domains") or flt.get("include_entities") or flt.get("include_patterns"))
    mode = str(flt.get("mode") or ("include" if (has_pri_inc or has_sec_inc) else "all")).strip().lower()
    if not has_pri_inc and not has_sec_inc and mode == "include":
        return None
    if inc_all or (has_pri_inc and has_sec_inc):
        return None
    translated = {
        "include_domains": list(flt.get("domains") or ()),
        "include_entities": list(flt.get("include_entities") or ()),
        "include_entity_globs": list(flt.get("include_patterns") or ()),
        "include_areas": list(flt.get("areas") or ()),
        "include_labels": list(flt.get("labels") or ()),
        "include_platforms": list(flt.get("platforms") or ()),
        "exclude_domains": list(flt.get("exclude_domains") or ()),
        "exclude_entities": list(flt.get("exclude_entities") or ()),
        "exclude_entity_globs": list(flt.get("exclude_patterns") or ()),
        "exclude_areas": list(flt.get("exclude_areas") or ()),
        "exclude_labels": list(flt.get("exclude_labels") or ()),
        "exclude_platforms": list(flt.get("exclude_platforms") or ()),
    }
    return flt_cls(translated)




class SmartCoreOmniManager(ManagedBridge):
    """Owns the shared Rust ``OmniSwitchboard`` + ``OmniStateEngine`` & coordinates HAP, Matter, and Gemini."""
    __slots__ = (
        "_bg_tasks",
        "_bridge_only_desc_map",
        "_bridge_refresh_pending",
        "_bus_unsubs",
        "_did_to_eids",
        "_drain_pending",
        "_drain_running",
        "_drain_task",
        "_eid_to_ent_desc",
        "_entity_meta",
        "_er_mod",
        "_er_unsub",
        "_gemini",
        "_ha_started_unsub",
        "_ha_unsub",
        "_hap",
        "_internal_opt_snapshot",
        "_last_pushed",
        "_matter",
        "_mdns",
        "_native",
        "_objs_index_sig",
        "_self_ctx",
        "_stagger",
        "_started",
        "_state_engine",
        "_stopped",
        "_switchboard",
        "_tracked_eids",
        "_wakeup_fd",
        "hass",
        "rt",
    )
    def __init__(self, hass: HomeAssistant, rt: Any) -> None:
        self.hass = hass
        self.rt = rt
        self._native: Any = None
        self._switchboard: Any = None
        self._state_engine: Any = None
        self._mdns: Any = None
        self._stagger: Any = None
        self._hap: Any = None
        self._matter: Any = None
        self._gemini: Any = None
        self._drain_task: asyncio.Task[Any] | None = None
        self._drain_running = False
        self._drain_pending = False
        self._wakeup_fd: int | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._ha_started_unsub: Any = None
        self._ha_unsub: Any = None
        self._er_unsub: Any = None
        self._bus_unsubs: list[Any] = []
        self._self_ctx: dict[str, float] = {}
        self._entity_meta: dict[str, dict[str, Any]] = {}
        self._did_to_eids: dict[str, tuple[str, ...]] = {}
        self._eid_to_ent_desc: dict[str, tuple[Any, str, Any, Any]] = {}
        self._objs_index_sig: tuple[int, int] | None = None
        self._bridge_only_desc_map: dict[str, tuple[str, Any]] = {}
        self._bridge_refresh_pending = False
        self._last_pushed: MutableMapping[str, tuple[str, dict[str, Any]]] = _RustLastPushedView(self)
        self._tracked_eids: frozenset[str] | None = None
        self._er_mod: Any = None
        self._internal_opt_snapshot: str | None = None
        self._started = False
        self._stopped = False

    @property
    def bridge_id(self) -> str:
        return "smartcore_omni"
    @property
    def is_bridge_running(self) -> bool:
        return bool(self._started and not self._stopped)
    def _ensure_rust_core(self) -> Any:
        if self._switchboard is None:
            nat = _get_native()
            self._native = nat
            self._switchboard = nat.OmniSwitchboard(1500)
            eng_cls = getattr(nat, "OmniStateEngine", None)
            if callable(eng_cls):
                self._state_engine = eng_cls(self._switchboard)
            self._mdns = nat.MdnsAdvertiser(self._switchboard)
            stagger_cls = getattr(nat, "BatchStaggerQueue", None)
            if callable(stagger_cls):
                with suppress(Exception):
                    self._stagger = stagger_cls()
            with suppress(Exception):
                from unihome.net.io_hub import bind_switchboard

                bind_switchboard(self._switchboard)
            self._sync_rust_filter_topology()
        return self._switchboard
    def _sync_rust_filter_topology(self) -> None:
        eng = self._state_engine
        nat = self._native
        if eng is None or nat is None:
            return
        with suppress(Exception):
            eng.set_tracked_entities(self._tracked_eids)
            hap_dyn_en = bool(
                self._hap is not None
                and getattr(self._hap, "_running", False)
                and getattr(self._hap, "_bridged_eids", None) is not None
            )
            hap_flts = _compile_hap_rust_filters(nat, self._hap) if hap_dyn_en else []
            mat_flt = _compile_matter_rust_filter(nat, self._matter)
            allow = self._gemini_exposed_allowlist()
            eng.configure_dynamic_filters(hap_dyn_en, hap_flts, mat_flt, allow)
    def _cache_fast_path_in_rust(self, eid: str, did: str, desc: Any, ent_obj: Any) -> None:
        eng = self._state_engine
        if eng is None or not eid or not did or desc is None:
            return
        props = getattr(desc, "props", None) or {}
        hub = getattr(self.rt, "hub", None)
        spec_fn = getattr(hub, "spec_for", None) if hub is not None else None
        spec = spec_fn(did) if callable(spec_fn) else None

        def _fmt_of(siid: int, piid: int) -> str:
            if spec is not None and callable(getattr(spec, "prop", None)):
                prop = spec.prop(siid, piid)
                if prop is not None:
                    return str(getattr(prop, "format", None) or getattr(prop, "fmt", "") or "").lower()
            return ""

        on_tuple: tuple[int, int, bool, str] | None = None
        ref_on = props.get("on")
        if ref_on is not None:
            s_on, p_on = getattr(ref_on, "siid", None), getattr(ref_on, "piid", None)
            if (
                not isinstance(s_on, bool)
                and not isinstance(p_on, bool)
                and isinstance(s_on, int)
                and isinstance(p_on, int)
                and s_on > 0
                and p_on > 0
            ):
                inv = bool(getattr(ent_obj, "_invert", False)) or bool(
                    (getattr(desc, "options", None) or {}).get("invert", False)
                )
                on_tuple = (s_on, p_on, inv, _fmt_of(s_on, p_on))

        temp_tuple: tuple[int, int, str] | None = None
        ref_t = props.get("target_temperature") or props.get("temperature")
        if ref_t is not None:
            s_t, p_t = getattr(ref_t, "siid", None), getattr(ref_t, "piid", None)
            if (
                not isinstance(s_t, bool)
                and not isinstance(p_t, bool)
                and isinstance(s_t, int)
                and isinstance(p_t, int)
                and s_t > 0
                and p_t > 0
            ):
                temp_tuple = (s_t, p_t, _fmt_of(s_t, p_t))

        if on_tuple is not None or temp_tuple is not None:
            with suppress(Exception):
                eng.upsert_fast_path(eid, did, on_tuple, temp_tuple)
    def _invalidate_entity_index(self, eid: str | None = None) -> None:
        if eid is None:
            self._eid_to_ent_desc.clear()
            self._objs_index_sig = None
            if self._state_engine is not None:
                with suppress(Exception):
                    self._state_engine.invalidate_entity(None)
            return
        self._eid_to_ent_desc.pop(eid, None)
        for d_key, eids in list(self._did_to_eids.items()):
            if eid in eids:
                kept = tuple(item for item in eids if item != eid)
                if kept:
                    self._did_to_eids[d_key] = kept
                else:
                    self._did_to_eids.pop(d_key, None)
        if self._state_engine is not None:
            with suppress(Exception):
                self._state_engine.invalidate_entity(eid)
        stagger = self._stagger
        if stagger is not None and callable(getattr(stagger, "remove_target", None)):
            with suppress(Exception):
                stagger.remove_target(eid)
    def _resolve_ent_desc(self, did: str, eid: str) -> tuple[str, Any, Any]:
        mgr = getattr(self.rt, "manager", None)
        objs = getattr(mgr, "objects", None) if mgr is not None else None
        if isinstance(objs, Mapping):
            sig = (id(objs), len(objs))

            def _rebuild_idx() -> None:
                idx: dict[str, tuple[Any, str, Any, Any]] = {}
                for obj_key, ent in objs.items():
                    ent_eid = getattr(ent, "entity_id", None)
                    ent_did = str(getattr(ent, "did", "") or "")
                    ent_desc = getattr(ent, "desc", None)
                    if isinstance(ent_eid, str) and ent_eid and ent_desc is not None:
                        idx[ent_eid] = (obj_key, ent_did, ent_desc, ent)
                self._eid_to_ent_desc = idx
                self._objs_index_sig = sig

            rebuilt = False
            if self._objs_index_sig != sig:
                _rebuild_idx()
                rebuilt = True
            hit = self._eid_to_ent_desc.get(eid)
            if hit is not None:
                h_key, h_did, h_desc, h_ent = hit
                if not (
                    objs.get(h_key) is h_ent
                    and getattr(h_ent, "entity_id", None) == eid
                    and getattr(h_ent, "desc", None) is h_desc
                    and str(getattr(h_ent, "did", "") or "") == h_did
                ):
                    if not rebuilt:
                        _rebuild_idx()
                        rebuilt = True
                        hit = self._eid_to_ent_desc.get(eid)
                    else:
                        hit = None
            elif eid and not rebuilt and eid not in self._bridge_only_desc_map:
                _rebuild_idx()
                rebuilt = True
                hit = self._eid_to_ent_desc.get(eid)
            if hit is not None:
                _, h_did, h_desc, h_ent = hit
                if not did or h_did == did:
                    resolved = did or h_did
                    self._cache_fast_path_in_rust(eid, resolved, h_desc, h_ent)
                    return resolved, h_desc, h_ent
        bo_entry = self._bridge_only_desc_map.get(eid)
        if bo_entry is not None and (not did or bo_entry[0] == did):
            bo_did, bo_desc = bo_entry
            ent_obj = objs.get(f"{bo_did}_{getattr(bo_desc, 'key', '')}") if isinstance(objs, Mapping) else None
            self._cache_fast_path_in_rust(eid, bo_did, bo_desc, ent_obj)
            return bo_did, bo_desc, ent_obj
        if mgr is not None and hasattr(mgr, "entity_rows"):
            with suppress(Exception):
                rows = mgr.entity_rows(did)
                matched = next((r for r in rows if r.get("entity_id") == eid), None)
                if matched is not None:
                    descs = (getattr(mgr, "descs", None) or {}).get(did, ())
                    desc = next((d for d in descs if getattr(d, "key", None) == matched.get("key")), None)
                    if desc is not None:
                        ent_obj = objs.get(f"{did}_{getattr(desc, 'key', '')}") if isinstance(objs, Mapping) else None
                        self._cache_fast_path_in_rust(eid, did, desc, ent_obj)
                        return did, desc, ent_obj
        return did, None, None
    @property
    def switchboard(self) -> Any:
        return self._ensure_rust_core()
    @property
    def state_engine(self) -> Any:
        self._ensure_rust_core()
        return self._state_engine
    @property
    def mdns(self) -> Any:
        self._ensure_rust_core()
        return self._mdns
    @property
    def hap(self) -> Any:
        if self._hap is None:
            from .smartcore_hap import SmartCoreHapManager

            self._hap = SmartCoreHapManager(self.hass, self)
        return self._hap
    @property
    def matter(self) -> Any:
        if self._matter is None:
            from .smartcore_matter import SmartCoreMatterManager

            self._matter = SmartCoreMatterManager(self.hass, self)
        return self._matter
    @property
    def gemini(self) -> Any:
        if self._gemini is None:
            from ..ai.gemini_home import SmartCoreGeminiManager

            self._gemini = SmartCoreGeminiManager(self.hass, self)
        return self._gemini
    def is_runtime_running(self) -> bool:
        if self._switchboard is None:
            return False
        return bool(self._switchboard.is_runtime_running())
    # ------------------------------------------------------------------ HA sync

    def _get_entity_registry(self) -> Any:
        if self._er_mod is None:
            from homeassistant.helpers import entity_registry as er

            self._er_mod = er
        return self._er_mod.async_get(self.hass)
    def recompute_tracked_entities(self) -> None:
        """Restrict hot state listeners to entities exposed by active filtered bridges inside Rust."""
        sets: list[frozenset[str]] = []
        any_running = False
        unbounded = False
        if self._hap is not None and getattr(self._hap, "_running", False):
            any_running = True
            bridged = getattr(self._hap, "_bridged_eids", None)
            if bridged is None:
                unbounded = True
            else:
                sets.append(bridged)
        if not unbounded and self._matter is not None and getattr(self._matter, "_running", False):
            any_running = True
            bridged = getattr(self._matter, "_bridged_eids", None)
            if bridged is None:
                unbounded = True
            else:
                sets.append(bridged)
        if not unbounded and self._gemini is not None and getattr(self._gemini, "_running", False):
            any_running = True
            exp = getattr(self._gemini, "_resolved_exposed", None)
            cfg_exp = getattr(self._gemini, "_config", {}).get("exposed_entities")
            target = cfg_exp if cfg_exp is not None else exp
            if target is None:
                unbounded = True
            else:
                sets.append(frozenset(str(e) for e in target if e))
        if not any_running or unbounded:
            self._tracked_eids = None
            self._invalidate_entity_index()
            self._sync_rust_filter_topology()
            return
        tracked = frozenset().union(*sets) if sets else frozenset()
        self._tracked_eids = tracked
        self._invalidate_entity_index()
        self._sync_rust_filter_topology()
    def _refresh_did_index(self, did_by_eid: Mapping[str, str] | None = None) -> None:
        mapping = self._unihome_did_map() if did_by_eid is None else did_by_eid
        by_did: dict[str, list[str]] = {}
        for eid, did in mapping.items():
            by_did.setdefault(did, []).append(eid)
        self._did_to_eids = {did: tuple(eids) for did, eids in by_did.items()}
        if self._state_engine is not None:
            with suppress(Exception):
                self._state_engine.replace_did_index(list(mapping.items()))
    @staticmethod
    def _bridge_only_eid(did: str, desc: Any, ent_reg: Any = None) -> str | None:
        from ..const import DOMAIN
        from ..entity import effective_platform

        domain = effective_platform(desc)
        if domain is None:
            return None
        key = str(getattr(desc, "key", "") or "state")
        get_eid = getattr(ent_reg, "async_get_entity_id", None) if ent_reg is not None else None
        if callable(get_eid):
            with suppress(Exception):
                existing = get_eid(domain, DOMAIN, f"{did}_{key}")
                if isinstance(existing, str) and existing:
                    return existing
        slug = re.sub(r"[^a-z0-9_]+", "_", f"{did}_{key}".lower()).strip("_")
        return f"{domain}.unihome_bo_{slug}"
    def _bridge_only_state_attrs(
        self,
        did: str,
        info: Any,
        desc: Any,
    ) -> tuple[str, dict[str, Any]]:
        if not self.rt.available(did):
            return "unavailable", {}
        opts = getattr(desc, "options", None) or {}
        attrs: dict[str, Any] = {}
        dev_name = str(getattr(info, "name", None) or did).strip()
        desc_name = str(getattr(desc, "name", None) or getattr(desc, "key", "") or "").strip()
        attrs["friendly_name"] = f"{dev_name} {desc_name}".strip() if desc_name and not getattr(desc, "primary", False) else dev_name
        unit = getattr(desc, "unit", None) or opts.get("unit_of_measurement")
        if unit:
            attrs["unit_of_measurement"] = unit
        dc = getattr(desc, "device_class", None) or opts.get("device_class")
        if dc:
            attrs["device_class"] = str(dc)

        from ..entity import effective_platform

        domain = effective_platform(desc) or "sensor"
        props = getattr(desc, "props", None) or {}

        def _val(prop_key: str) -> Any:
            ref = props.get(prop_key)
            if ref is None:
                return None
            return self.rt.value(did, ref.siid, ref.piid)

        if domain in ("switch", "light", "fan"):
            raw_on = _val("on")
            if raw_on is None:
                raw_on = _val("value")
            inv = bool(opts.get("invert", False))
            state_str = "unknown" if raw_on is None else ("on" if (not bool(raw_on) if inv else bool(raw_on)) else "off")
            if domain == "light":
                from ..light import int_to_rgb, to_ha_brightness

                cmodes: list[str] = []
                if "color" in props:
                    cmodes.append("rgb")
                if "color_temp" in props:
                    cmodes.append("color_temp")
                if not cmodes:
                    cmodes.append("brightness" if "brightness" in props else "onoff")
                attrs["supported_color_modes"] = cmodes
                attrs["color_mode"] = "color_temp" if "color_temp" in cmodes else cmodes[0]
                b_range = tuple(opts.get("brightness_range") or (1, 100))
                bri = to_ha_brightness(_val("brightness"), float(b_range[0]), float(b_range[1]))
                if bri is not None:
                    attrs["brightness"] = bri
                if "color_temp" in props:
                    ct_opt = opts.get("color_temp_kelvin") or (2700, 6500)
                    ct_unit = str(opts.get("color_temp_unit") or "").strip().lower()
                    lo_k, hi_k = round(float(ct_opt[0])), round(float(ct_opt[1]))
                    is_pct = ct_unit in ("percentage", "%") or (ct_unit not in ("mired", "mireds") and lo_k < 100 and hi_k <= 1000)
                    is_mired = not is_pct and (ct_unit in ("mired", "mireds") or hi_k <= 1000)
                    if is_pct:
                        min_k, max_k = 2700, 6500
                    elif is_mired:
                        min_k = round(1_000_000 / max(1, hi_k))
                        max_k = round(1_000_000 / max(1, lo_k))
                    else:
                        min_k = lo_k if lo_k > 0 else 2700
                        max_k = max(min_k, hi_k if hi_k > 0 else 6500)
                    attrs["min_color_temp_kelvin"] = min_k
                    attrs["max_color_temp_kelvin"] = max_k
                    raw_ct = _val("color_temp")
                    if raw_ct is None:
                        raw_ct = _val("color_temp_kelvin") or _val("color_temperature")
                    if isinstance(raw_ct, (int, float)) and not isinstance(raw_ct, bool) and math.isfinite(raw_ct):
                        if is_pct:
                            span = max(1.0, float(hi_k - lo_k))
                            attrs["color_temp_kelvin"] = round(min_k + ((float(raw_ct) - lo_k) / span) * (max_k - min_k))
                        elif is_mired and raw_ct > 0:
                            attrs["color_temp_kelvin"] = round(1_000_000 / float(raw_ct))
                        elif raw_ct > 0:
                            attrs["color_temp_kelvin"] = round(float(raw_ct))
                if "color" in props:
                    rgb = int_to_rgb(_val("color"))
                    if rgb is not None:
                        attrs["rgb_color"] = list(rgb)
            elif domain == "fan":
                pct = _val("percentage")
                if pct is None:
                    pct = _val("speed")
                if pct is not None:
                    attrs["percentage"] = pct
            return state_str, attrs

        if domain == "binary_sensor":
            raw_v = _val("on")
            if raw_v is None:
                raw_v = _val("value")
            if raw_v is None and props:
                first_ref = next(iter(props.values()))
                raw_v = self.rt.value(did, first_ref.siid, first_ref.piid)
            inv = bool(opts.get("invert", False))
            state_str = "unknown" if raw_v is None else ("on" if (not bool(raw_v) if inv else bool(raw_v)) else "off")
            return state_str, attrs

        if domain == "climate":
            on_val = _val("on")
            mode_val = _val("mode")
            cur_t = _val("temperature")
            if cur_t is None:
                cur_t = _val("current_temperature")
            tgt_t = _val("target_temperature")
            if cur_t is not None:
                attrs["current_temperature"] = cur_t
            if tgt_t is not None:
                attrs["temperature"] = tgt_t
            if on_val is False:
                state_str = "off"
            elif isinstance(mode_val, str) and mode_val:
                state_str = mode_val.lower()
            elif on_val is True:
                state_str = "heat_cool"
            else:
                state_str = "unknown"
            return state_str, attrs

        if domain == "cover":
            pos = _val("current_position")
            if pos is not None:
                attrs["current_position"] = pos
            status = _val("status")
            state_str = str(status).lower() if isinstance(status, str) and status else ("open" if pos and pos > 0 else "closed" if pos == 0 else "unknown")
            return state_str, attrs

        for k in ("value", "state", "status"):
            v = _val(k)
            if v is not None:
                return str(v), attrs
        for ref in props.values():
            v = self.rt.value(did, ref.siid, ref.piid)
            if v is not None:
                return str(v), attrs
        return "unknown", attrs
    def _load_registries(self) -> tuple[dict[str, str], dict[str, str], Any]:
        area_names: dict[str, str] = {}
        dev_areas: dict[str, str] = {}
        ent_reg: Any = None
        try:
            from homeassistant.helpers import (
                area_registry as ar,
                device_registry as dr,
            )

            for area in iter_area_entries(ar.async_get(self.hass)):
                aid = str(getattr(area, "id", "") or "").strip()
                name = str(getattr(area, "name", "") or "").strip()
                if aid and name:
                    area_names[aid] = name
            for dev in iter_device_entries(dr.async_get(self.hass)):
                did_reg = str(getattr(dev, "id", "") or "").strip()
                aid = str(getattr(dev, "area_id", "") or "").strip()
                if did_reg and aid:
                    dev_areas[did_reg] = aid
            ent_reg = self._get_entity_registry()
        except Exception:
            pass
        return area_names, dev_areas, ent_reg
    @staticmethod
    def _is_entry_filtered(entry: Any) -> bool:
        if entry is None:
            return False
        return bool(
            getattr(entry, "disabled_by", None) is not None
            or getattr(entry, "hidden_by", None) is not None
            or enum_str(getattr(entry, "entity_category", None)) in ("config", "diagnostic")
        )
    @staticmethod
    def _meta_from_sources(
        eid: str,
        attrs: Mapping[str, Any],
        entry: Any,
        area_names: Mapping[str, str],
        dev_areas: Mapping[str, str],
        unihome_did: str,
        *,
        bridge_only: bool = False,
    ) -> dict[str, Any]:
        aid = str(getattr(entry, "area_id", "") or "").strip() if entry is not None else ""
        if not aid and entry is not None:
            dev_id = str(getattr(entry, "device_id", "") or "").strip()
            aid = dev_areas.get(dev_id, "")
        area_name = area_names.get(aid, "") or str(attrs.get("area_name") or "")
        raw_aliases = list(getattr(entry, "aliases", None) or ()) if entry is not None else []
        aliases = list(dict.fromkeys(str(a).strip() for a in raw_aliases if str(a).strip()))
        labels = (
            [str(x).strip() for x in (getattr(entry, "labels", None) or ()) if str(x).strip()]
            if entry is not None
            else []
        )
        platform = str(getattr(entry, "platform", "") or "").strip() if entry is not None else ""
        name = str(
            (getattr(entry, "name", None) if entry is not None else None)
            or attrs.get("friendly_name")
            or (getattr(entry, "original_name", None) if entry is not None else None)
            or eid
        ).strip()
        return {
            "did": unihome_did,
            "name": name,
            "room": area_name,
            "area_id": aid,
            "area_name": area_name,
            "domain": eid.split(".", 1)[0].lower() if "." in eid else "",
            "aliases": aliases,
            "labels": labels,
            "platform": platform,
            "filtered_out": False,
            "bridge_only": bridge_only,
        }
    def build_entity_snapshots(self) -> list[dict[str, Any]]:
        """Collect all HA states enriched with live Room, Labels, Aliases, and UniHome DID."""
        states_mgr = getattr(self.hass, "states", None)
        all_states: list[Any] = []
        if states_mgr is not None:
            with suppress(Exception):
                all_states = list(states_mgr.async_all())

        area_names, dev_areas, ent_reg = self._load_registries()
        did_by_eid = self._unihome_did_map()
        self._refresh_did_index(did_by_eid)

        snapshots: list[dict[str, Any]] = []
        new_meta: dict[str, dict[str, Any]] = {}
        seen_eids: set[str] = set()
        now_ms = int(time.time() * 1000)
        for st in all_states:
            eid = str(getattr(st, "entity_id", "") or "").strip()
            if not eid or "." not in eid:
                continue
            domain = eid.split(".", 1)[0].lower()
            raw_attrs = getattr(st, "attributes", None) or {}
            entry = get_entity_entry(ent_reg, eid) if ent_reg is not None else None
            if self._is_entry_filtered(entry):
                continue
            meta = self._meta_from_sources(
                eid, raw_attrs, entry, area_names, dev_areas, did_by_eid.get(eid, "")
            )
            seen_eids.add(eid)
            new_meta[eid] = meta
            attrs_safe = _json_safe_dict(raw_attrs)
            state_str = str(getattr(st, "state", "unknown") or "unknown")
            snapshots.append({
                "entity_id": eid,
                "did": meta["did"],
                "name": meta["name"],
                "room": meta["room"],
                "area_id": meta["area_id"],
                "area_name": meta["area_name"],
                "domain": domain,
                "aliases": list(meta["aliases"]),
                "labels": list(meta["labels"]),
                "platform": meta["platform"],
                "state": state_str,
                "attributes": attrs_safe,
                "ranges": {},
                "fast_path": bool(meta["did"]),
                "updated_at_ms": now_ms,
                "revision": 0,
            })

        bo_dids = sorted(getattr(self.rt, "bridge_only", ()) or ())
        new_bo_map: dict[str, tuple[str, Any]] = {}
        bo_eids: dict[str, list[str]] = {}
        if bo_dids:
            from ..entity import effective_platform

            hub = getattr(self.rt, "hub", None)
            mgr = getattr(self.rt, "manager", None)
            descs_by_did = getattr(mgr, "descs", None) or {}
            for did in bo_dids:
                info = hub.device(did) if hub is not None and callable(getattr(hub, "device", None)) else None
                for desc in descs_by_did.get(did, ()) or ():
                    domain = effective_platform(desc)
                    if domain is None or getattr(desc, "disabled", False):
                        continue
                    eid = self._bridge_only_eid(did, desc, ent_reg=ent_reg)
                    if not eid or eid in seen_eids:
                        continue
                    entry = get_entity_entry(ent_reg, eid) if ent_reg is not None else None
                    if self._is_entry_filtered(entry):
                        continue
                    seen_eids.add(eid)
                    new_bo_map[eid] = (did, desc)
                    bo_eids.setdefault(did, []).append(eid)
                    did_by_eid[eid] = did
                    state_str, attrs_raw = self._bridge_only_state_attrs(did, info, desc)
                    attrs_safe = _json_safe_dict(attrs_raw)
                    room = str(getattr(info, "room", "") or "").strip()
                    if entry is not None:
                        meta = self._meta_from_sources(
                            eid, attrs_raw, entry, area_names, dev_areas, did, bridge_only=True
                        )
                        if not meta["room"] and room:
                            meta["room"] = room
                            meta["area_name"] = room
                    else:
                        name = str(attrs_raw.get("friendly_name") or eid)
                        meta = {
                            "did": did,
                            "name": name,
                            "room": room,
                            "area_id": "",
                            "area_name": room,
                            "domain": domain,
                            "aliases": [],
                            "labels": [],
                            "platform": "unihome",
                            "filtered_out": False,
                            "bridge_only": True,
                        }
                    new_meta[eid] = meta
                    snapshots.append({
                        "entity_id": eid,
                        "did": did,
                        "name": meta["name"],
                        "room": meta["room"],
                        "area_id": meta["area_id"],
                        "area_name": meta["area_name"],
                        "domain": domain,
                        "aliases": list(meta["aliases"]),
                        "labels": list(meta["labels"]),
                        "platform": meta["platform"] or "unihome",
                        "state": state_str,
                        "attributes": attrs_safe,
                        "ranges": {},
                        "fast_path": True,
                        "updated_at_ms": now_ms,
                        "revision": 0,
                    })
        self._bridge_only_desc_map = new_bo_map
        if hasattr(self.rt, "bridge_only_eids"):
            self.rt.bridge_only_eids = bo_eids
        if new_bo_map:
            self._refresh_did_index(did_by_eid)
        self._entity_meta = new_meta
        return snapshots

    def _unihome_did_map(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        mgr = getattr(self.rt, "manager", None)
        if mgr is None:
            return mapping
        objs = getattr(mgr, "objects", None)
        if isinstance(objs, Mapping) and objs:
            for ent in objs.values():
                eid = getattr(ent, "entity_id", None)
                did = getattr(ent, "did", None)
                if isinstance(eid, str) and eid and did:
                    mapping[eid] = str(did)
            if mapping:
                return mapping
        hub = getattr(self.rt, "hub", None)
        if hasattr(mgr, "entity_rows") and hub is not None:
            for did in list(getattr(hub, "devices", {}) or ()):
                with suppress(Exception):
                    for row in mgr.entity_rows(did):
                        eid = row.get("entity_id")
                        if isinstance(eid, str) and eid:
                            mapping[eid] = str(did)
        for eid, (did, _desc) in self._bridge_only_desc_map.items():
            mapping.setdefault(eid, did)
        return mapping
    def _push_snapshots_to_switchboard(
        self,
        sb: Any,
        snaps: list[dict[str, Any]],
        origin: str,
    ) -> None:
        if not snaps:
            return
        batch_fn = getattr(sb, "update_states_batch_py", None)
        if callable(batch_fn):
            batch_fn(snaps, origin)
            return
        one_fn = getattr(sb, "update_state_py", None)
        if callable(one_fn):
            for s in snaps:
                one_fn(s, origin)
            return
        for s in snaps:
            sb.update_state_json(_json_dumps(s, allow_nan=False, ensure_ascii=False), origin)
    def _push_snapshot_to_switchboard(self, sb: Any, snap: dict[str, Any], origin: str) -> None:
        one_fn = getattr(sb, "update_state_py", None)
        if callable(one_fn):
            one_fn(snap, origin)
            return
        sb.update_state_json(_json_dumps(snap, allow_nan=False, ensure_ascii=False), origin)
    def sync_all_to_switchboard(
        self,
        origin: str = "ha",
        *,
        snapshots: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        self._invalidate_entity_index()
        sb = self._ensure_rust_core()
        snaps = self.build_entity_snapshots() if snapshots is None else snapshots
        eng = self._state_engine
        if eng is not None and callable(getattr(eng, "sync_full_snapshots_py", None)):
            eng.sync_full_snapshots_py(snaps, self._entity_meta, origin)
            self._sync_rust_filter_topology()
            return snaps
        self._push_snapshots_to_switchboard(sb, snaps, origin)
        return snaps
    # ------------------------------------------------------------ Start / Stop

    def _ensure_listeners(self) -> None:
        if self._started or self._stopped:
            return
        self._started = True
        self._ensure_rust_core()

        ha_bus = getattr(self.hass, "bus", None)
        listen = getattr(ha_bus, "async_listen", None)
        if callable(listen):
            if self._ha_unsub is None:
                self._ha_unsub = listen("state_changed", self._on_ha_state_changed)
            if self._er_unsub is None:
                self._er_unsub = listen("entity_registry_updated", self._on_entity_registry_updated)

        rt_bus = getattr(self.rt, "bus", None)
        if rt_bus is not None and not self._bus_unsubs:
            with suppress(Exception):
                from ..core import stack_adapter as sa

                prop_topic, *_ = sa.bus_topics()
                self._bus_unsubs.append(rt_bus.subscribe(prop_topic, self._on_unihome_prop))

        if self._wakeup_fd is None and self._drain_task is None:
            sb = self._ensure_rust_core()
            fd_fn = getattr(sb, "wakeup_fd", None)
            loop = getattr(self.hass, "loop", None)
            add_reader = getattr(loop, "add_reader", None)
            if callable(fd_fn) and callable(add_reader):
                with suppress(Exception):
                    fd = fd_fn()
                    if isinstance(fd, int) and not isinstance(fd, bool) and fd >= 0:
                        add_reader(fd, self._on_switchboard_wakeup)
                        self._wakeup_fd = fd
                        self._on_switchboard_wakeup()
        if self._wakeup_fd is None and self._drain_task is None:
            coro = self._drain_loop()
            create_bg = getattr(self.hass, "async_create_background_task", None)
            if callable(create_bg):
                self._drain_task = create_bg(coro, name="unihome_smartcore_omni_drain")
            else:
                self._drain_task = asyncio.create_task(coro)
    @callback
    def _on_entity_registry_updated(self, event: Any) -> None:
        if self._stopped or self._state_engine is None:
            return
        data = getattr(event, "data", None) or {}
        eid = str(data.get("entity_id") or "").strip()
        if not eid:
            return
        action = str(data.get("action") or "").strip().lower()
        if action == "remove":
            self._entity_meta.pop(eid, None)
            self._invalidate_entity_index(eid)
            with suppress(Exception):
                self._state_engine.drop_last_pushed(eid)
                self._switchboard.remove_device(eid)
            return
        old_eid = str(data.get("old_entity_id") or "").strip()
        if old_eid and old_eid != eid:
            self._entity_meta.pop(old_eid, None)
            self._invalidate_entity_index(old_eid)
            with suppress(Exception):
                self._state_engine.drop_last_pushed(old_eid)
                self._switchboard.remove_device(old_eid)
        self._populate_missing_entity_meta(eid, self.hass.states.get(eid) if getattr(self.hass, "states", None) else None)
    def ensure_active(self) -> None:
        """Reactivate listeners and switchboard after an earlier stop."""
        self._stopped = False
        self._ensure_listeners()
    def start_enabled(self) -> None:
        """Start only SmartCore modules explicitly enabled in ``entry.options['smartcore']``."""
        opts = self.smartcore_options()
        hap_en = bool((opts.get("hap") or {}).get("enabled"))
        mat_en = bool((opts.get("matter") or {}).get("enabled"))
        gem_en = bool((opts.get("gemini") or {}).get("enabled"))
        if not (hap_en or mat_en or gem_en):
            return
        self._stopped = False
        self._ensure_listeners()
        snaps = self.sync_all_to_switchboard("ha")
        if hap_en:
            self._spawn_bg(self.hap.async_ensure_started(snapshots=snaps))
        if mat_en:
            self._spawn_bg(self.matter.async_ensure_started(snapshots=snaps))
        if gem_en:
            self._spawn_bg(
                self.gemini.async_apply_module_options(
                    opts.get("gemini") or {}, enabled=True, sync_snapshots=False
                )
            )
        if not getattr(self.hass, "is_running", True) and self._ha_started_unsub is None:
            ha_bus = getattr(self.hass, "bus", None)
            listen_once = getattr(ha_bus, "async_listen_once", None)
            if callable(listen_once):
                self._ha_started_unsub = listen_once("homeassistant_started", self._on_ha_started)
    @callback
    def _on_ha_started(self, _event: Any = None) -> None:
        self._ha_started_unsub = None
        if self._stopped:
            return
        self._spawn_bg(self._async_post_ha_start_refresh())
    async def _async_post_ha_start_refresh(self) -> None:
        await self.async_refresh_snapshots()
    async def async_refresh_snapshots(self) -> list[dict[str, Any]]:
        if self._stopped:
            return []
        snaps = self.sync_all_to_switchboard("ha")
        if self._hap is not None and self._hap._running:
            await self._hap.async_refresh_devices(snapshots=snaps)
        if self._matter is not None and self._matter._running:
            await self._matter.async_refresh_devices(snapshots=snaps)
        return snaps
    def update_module_options(self, section: str, patch: Mapping[str, Any]) -> None:
        """Persist a SmartCore section into ``entry.options['smartcore']`` without triggering reload loops."""
        sc = dict(self.smartcore_options())
        sec = dict(sc.get(section) or {})
        sec.update(patch)
        sc[section] = sec
        self._internal_opt_snapshot = _json_dumps(sc, sort_keys=True, ensure_ascii=False, default=str)
        with suppress(Exception):
            update_entry_options(self.hass, self.rt.entry, smartcore=sc)
    async def async_apply_options(self) -> None:
        """Apply live ``entry.options['smartcore']`` enable/disable and config transitions."""
        opts = self.smartcore_options()
        if self._internal_opt_snapshot is not None:
            prev_sig = self._internal_opt_snapshot
            self._internal_opt_snapshot = None
            cur_sig = _json_dumps(opts, sort_keys=True, ensure_ascii=False, default=str)
            if cur_sig == prev_sig:
                return
        hap_opt = opts.get("hap") if isinstance(opts.get("hap"), Mapping) else {}
        mat_opt = opts.get("matter") if isinstance(opts.get("matter"), Mapping) else {}
        gem_opt = opts.get("gemini") if isinstance(opts.get("gemini"), Mapping) else {}
        hap_en = bool(hap_opt.get("enabled"))
        mat_en = bool(mat_opt.get("enabled"))
        gem_en = bool(gem_opt.get("enabled"))

        if not (hap_en or mat_en or gem_en):
            if self._hap is not None:
                await self._hap._async_load_store()
                self._hap._config["enabled"] = False
                await self._hap._async_save_store()
            if self._matter is not None:
                await self._matter._async_load_store()
                self._matter._config["enabled"] = False
                await self._matter._async_save_store()
            if self._gemini is not None:
                await self._gemini.async_apply_module_options({}, enabled=False)
            await self.async_stop()
            return

        self._stopped = False
        self._ensure_listeners()
        self.sync_all_to_switchboard("ha")

        if hap_en:
            hap_mgr = self.hap
            await hap_mgr._async_load_store(need_import_state=True)
            hap_patch: dict[str, Any] = {}
            if hap_opt.get("bridge_name"):
                hap_patch["bridge_name"] = str(hap_opt["bridge_name"]).strip()
            if hap_opt.get("port") is not None:
                raw_hp = hap_opt["port"]
                if not isinstance(raw_hp, bool):
                    with suppress(TypeError, ValueError, OverflowError):
                        hp_i = int(raw_hp)
                        if 1 <= hp_i <= 65535:
                            hap_patch["port"] = hp_i
            if hap_patch and isinstance(hap_mgr._config.get("active"), Mapping):
                active = dict(hap_mgr._config["active"])
                changed = any(active.get(k) != v for k, v in hap_patch.items())
                if changed:
                    active.update(hap_patch)
                    hap_mgr._config["active"] = active
                    hap_mgr._config["enabled"] = True
                    await hap_mgr._async_save_store()
                    await hap_mgr.async_start(active)
                else:
                    await hap_mgr.async_ensure_started()
            else:
                await hap_mgr.async_ensure_started()
        elif self._hap is not None:
            await self._hap._async_load_store()
            self._hap._config["enabled"] = False
            await self._hap._async_save_store()
            await self._hap.async_stop()

        if mat_en:
            mat_mgr = self.matter
            await mat_mgr._async_load_store()
            mat_overrides: dict[str, Any] = {}
            for k in ("listen_port", "node_label", "strip_global_ipv6"):
                if k in mat_opt and mat_opt[k] is not None:
                    mat_overrides[k] = mat_opt[k]
            changed = any(mat_mgr._config.get(k) != v for k, v in mat_overrides.items())
            if not mat_mgr._running or changed:
                await mat_mgr.async_start(mat_overrides or None)
        elif self._matter is not None:
            await self._matter._async_load_store()
            self._matter._config["enabled"] = False
            await self._matter._async_save_store()
            await self._matter.async_stop()

        if gem_en:
            await self.gemini.async_apply_module_options(gem_opt, enabled=True)
        elif self._gemini is not None:
            await self._gemini.async_apply_module_options({}, enabled=False)
    def _on_bg_task_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("SmartCore omni background task failed: %s", type(exc).__name__)

    def _spawn_bg(self, coro: Any) -> bool:
        if self._stopped:
            coro.close()
            return False
        create_bg = getattr(self.hass, "async_create_background_task", None)
        if callable(create_bg):
            task = create_bg(coro, name="unihome_smartcore_init")
        elif callable(create_t := getattr(self.hass, "async_create_task", None)):
            task = create_t(coro)
        else:
            task = asyncio.create_task(coro)
        if isinstance(task, asyncio.Task):
            self._bg_tasks.add(task)
            task.add_done_callback(self._on_bg_task_done)
        return True
    def smartcore_options(self) -> dict[str, Any]:
        opts = getattr(self.rt, "options", None)
        if callable(getattr(self.rt, "option", None)):
            raw = self.rt.option("smartcore")
        elif isinstance(opts, Mapping):
            raw = opts.get("smartcore")
        else:
            raw = None
        return dict(raw) if isinstance(raw, Mapping) else {}
    def _sync_legacy_self_ctx(self) -> None:
        """Flush any test-injected `self._self_ctx` entries into Rust `SelfContextTable`."""
        eng = self._state_engine
        if not self._self_ctx or eng is None:
            return
        now = time.monotonic()
        for cid, exp in list(self._self_ctx.items()):
            rem_ms = int((exp - now) * 1000.0)
            if rem_ms > 0:
                eng.register_self_context(cid, rem_ms)
        self._self_ctx.clear()
    def _gemini_exposed_allowlist(self) -> frozenset[str] | None:
        gem = self._gemini
        if gem is None:
            return None
        cfg_exp = getattr(gem, "_config", {}).get("exposed_entities")
        target = cfg_exp if cfg_exp is not None else getattr(gem, "_resolved_exposed", None)
        if target is None:
            return None
        return frozenset(str(e).strip() for e in target if str(e).strip())
    def _schedule_bridge_refresh(self) -> None:
        if self._bridge_refresh_pending or self._stopped:
            return
        self._bridge_refresh_pending = True

        async def _refresh() -> None:
            try:
                await asyncio.sleep(0)
                if self._stopped:
                    return
                if self._hap is not None and self._hap._running:
                    await self._hap.async_refresh_devices()
                if self._matter is not None and self._matter._running:
                    await self._matter.async_refresh_devices()
            finally:
                self._bridge_refresh_pending = False

        if not self._spawn_bg(_refresh()):
            self._bridge_refresh_pending = False
    def _populate_missing_entity_meta(
        self,
        eid: str,
        state_obj: Any = None,
    ) -> dict[str, Any] | None:
        """Resolve HA registry metadata once on cold start / dynamic entity creation and cache in Rust."""
        if not eid or "." not in eid:
            return None
        entry: Any = None
        with suppress(Exception):
            ent_reg = self._get_entity_registry()
            entry = get_entity_entry(ent_reg, eid)
        if self._is_entry_filtered(entry):
            self._entity_meta.pop(eid, None)
            if self._state_engine is not None:
                self._state_engine.mark_entity_filtered_out(eid)
            return None
        attrs = getattr(state_obj, "attributes", None) or {}
        area_names, dev_areas, _ = self._load_registries()
        unihome_did = self._unihome_did_map().get(eid, "")
        meta = self._meta_from_sources(
            eid,
            attrs,
            entry,
            area_names,
            dev_areas,
            unihome_did,
            bridge_only=(eid in self._bridge_only_desc_map),
        )
        self._entity_meta[eid] = meta
        if unihome_did and eid not in self._did_to_eids.get(unihome_did, ()):
            self._did_to_eids[unihome_did] = (*self._did_to_eids.get(unihome_did, ()), eid)
        if self._state_engine is not None:
            with suppress(Exception):
                self._state_engine.upsert_entity_meta(eid, meta)
        return meta
    def _apply_rust_admission_flags(self, eid: str, flags: int) -> None:
        admitted = False
        if (flags & _INGEST_ADMITTED_HAP) and self._hap is not None and getattr(self._hap, "_bridged_eids", None) is not None:
            self._hap._bridged_eids = self._hap._bridged_eids | {eid}
            admitted = True
        if (flags & _INGEST_ADMITTED_MATTER) and self._matter is not None and getattr(self._matter, "_bridged_eids", None) is not None:
            self._matter._bridged_eids = self._matter._bridged_eids | {eid}
            admitted = True
        if admitted:
            if self._tracked_eids is not None:
                self._tracked_eids = self._tracked_eids | {eid}
            self._schedule_bridge_refresh()
    def _admit_untracked_entity(
        self,
        eid: str,
        *,
        state_obj: Any = None,
        meta: Mapping[str, Any] | None = None,
        entry: Any = None,
    ) -> bool:
        """Fallback dynamic admission for complex multi-clause HAMH `include_mode=all` filters."""
        if not eid or "." not in eid:
            return False
        if entry is None:
            with suppress(Exception):
                ent_reg = self._get_entity_registry()
                entry = get_entity_entry(ent_reg, eid)
        if self._is_entry_filtered(entry):
            return False
        if meta is None:
            meta = self._entity_meta.get(eid) or self._populate_missing_entity_meta(eid, state_obj)
        if meta is None:
            return False
        domain = eid.split(".", 1)[0].lower()
        cand_snap = {
            "entity_id": eid,
            "domain": domain,
            "room": meta.get("room", ""),
            "area_id": meta.get("area_id", ""),
            "area_name": meta.get("area_name", ""),
            "labels": list(meta.get("labels") or ()),
            "platform": meta.get("platform", ""),
        }
        admitted = False
        if (
            self._hap is not None
            and getattr(self._hap, "_running", False)
            and getattr(self._hap, "_bridged_eids", None) is not None
            and self._hap.matches_entity(cand_snap)
        ):
            self._hap._bridged_eids = self._hap._bridged_eids | {eid}
            admitted = True
        if (
            self._matter is not None
            and getattr(self._matter, "_running", False)
            and getattr(self._matter, "_bridged_eids", None) is not None
            and self._matter.matches_entity(cand_snap)
        ):
            self._matter._bridged_eids = self._matter._bridged_eids | {eid}
            admitted = True
        if admitted:
            self.recompute_tracked_entities()
            self._schedule_bridge_refresh()
        return admitted
    def _handle_ha_event_slow_path(self, event: Any, flags: int) -> None:
        data = getattr(event, "data", None) or {}
        eid = str(data.get("entity_id") or "").strip()
        if not eid:
            return
        if flags & _INGEST_REMOVED:
            self._entity_meta.pop(eid, None)
            self._invalidate_entity_index(eid)
            return
        if flags & _INGEST_NEED_META:
            new_st = data.get("new_state")
            meta = self._populate_missing_entity_meta(eid, new_st)
            if meta is None or self._state_engine is None:
                return
            # Check complex Matter filter fallback when Rust Matter filter was None
            if (
                self._tracked_eids is not None
                and eid not in self._tracked_eids
                and self._matter is not None
                and getattr(self._matter, "_running", False)
                and getattr(self._matter, "_bridged_eids", None) is not None
                and _compile_matter_rust_filter(self._native, self._matter) is None
            ):
                self._admit_untracked_entity(eid, state_obj=new_st, meta=meta)
            flags = self._state_engine.ingest_ha_event(event)
        if (flags & _INGEST_PUSHED) and type(self)._push_snapshot_to_switchboard is not _ORIG_PUSH_ONE:
            self._notify_push_spy(event)
        if flags & (_INGEST_ADMITTED_HAP | _INGEST_ADMITTED_MATTER):
            self._apply_rust_admission_flags(eid, flags)
    @callback
    def _on_ha_state_changed(self, event: Any) -> None:
        """Ultra-thin C-call entrypoint: 99.99% of `state_changed` events execute 100% inside Rust."""
        eng = self._state_engine
        if self._stopped or eng is None:
            return
        if self._self_ctx:
            self._sync_legacy_self_ctx()
        flags = eng.ingest_ha_event(event)
        if flags == _INGEST_NOOP:
            return
        if flags == _INGEST_PUSHED:
            if type(self)._push_snapshot_to_switchboard is not _ORIG_PUSH_ONE:
                self._notify_push_spy(event)
            return
        self._handle_ha_event_slow_path(event, flags)
    def _notify_push_spy(self, event: Any) -> None:
        data = getattr(event, "data", None) or {}
        eid = str(data.get("entity_id") or "").strip()
        if not eid or self._switchboard is None:
            return
        raw_dev = self._switchboard.get_device_json(eid)
        if raw_dev:
            self._push_snapshot_to_switchboard(self._switchboard, _json_loads(raw_dev), "ha")
    def _resolve_eids_for_did(self, did: str) -> tuple[str, ...]:
        cached = self._did_to_eids.get(did)
        if cached is not None:
            return cached
        mgr = getattr(self.rt, "manager", None)
        if mgr is None:
            return ()
        eids: list[str] = []
        objs = getattr(mgr, "objects", None)
        if isinstance(objs, Mapping) and objs:
            for ent in objs.values():
                if getattr(ent, "did", None) == did:
                    eid = getattr(ent, "entity_id", None)
                    if isinstance(eid, str) and eid:
                        eids.append(eid)
        if not eids and hasattr(mgr, "entity_rows"):
            for row in mgr.entity_rows(did):
                eid = row.get("entity_id")
                if isinstance(eid, str) and eid:
                    eids.append(eid)
        if not eids and did in (getattr(self.rt, "bridge_only", ()) or ()):
            for eid, (b_did, _desc) in self._bridge_only_desc_map.items():
                if b_did == did:
                    eids.append(eid)
            if not eids:
                ent_reg = None
                with suppress(Exception):
                    ent_reg = self._get_entity_registry()
                for desc in (getattr(mgr, "descs", None) or {}).get(did, ()) or ():
                    if getattr(desc, "disabled", False):
                        continue
                    eid = self._bridge_only_eid(did, desc, ent_reg=ent_reg)
                    if not eid:
                        continue
                    entry = get_entity_entry(ent_reg, eid) if ent_reg is not None else None
                    if self._is_entry_filtered(entry):
                        continue
                    self._bridge_only_desc_map[eid] = (did, desc)
                    eids.append(eid)
        res = tuple(eids)
        if res:
            self._did_to_eids[did] = res
            if self._state_engine is not None:
                with suppress(Exception):
                    self._state_engine.set_did_eids(did, list(res))
        return res
    def _on_unihome_prop(self, msg: Any) -> None:
        eng = self._state_engine
        if self._stopped or eng is None:
            return
        msg_key = getattr(msg, "key", None)
        did = str(
            getattr(msg_key, "did", None)
            or getattr(msg, "did", None)
            or (msg.get("did") if isinstance(msg, Mapping) else "")
            or ""
        )
        if not did:
            return
        with suppress(Exception):
            eids = self._resolve_eids_for_did(did)
            if not eids:
                return
            live_ha_bus = self._ha_unsub is not None
            items: list[tuple[str, str, str, Any]] = []
            for eid in eids:
                if self._tracked_eids is not None and eid not in self._tracked_eids:
                    if not self._admit_untracked_entity(eid):
                        continue
                bo_entry = self._bridge_only_desc_map.get(eid)
                if bo_entry is not None:
                    bo_did, bo_desc = bo_entry
                    hub = getattr(self.rt, "hub", None)
                    bo_info = hub.device(bo_did) if hub is not None and callable(getattr(hub, "device", None)) else None
                    state_str, raw_attrs = self._bridge_only_state_attrs(bo_did, bo_info, bo_desc)
                    fallback_name = ""
                elif live_ha_bus:
                    continue
                else:
                    st = self.hass.states.get(eid)
                    if st is None:
                        continue
                    raw_attrs = getattr(st, "attributes", None) or {}
                    state_str = str(getattr(st, "state", "unknown") or "unknown")
                    fallback_name = str(getattr(st, "name", None) or "")
                items.append((eid, fallback_name, state_str, raw_attrs))
            if items:
                flags = eng.ingest_driver_states(did, items)
                if flags & (_INGEST_ADMITTED_HAP | _INGEST_ADMITTED_MATTER):
                    for eid, *_ in items:
                        if eng.is_entity_tracked(eid):
                            self._apply_rust_admission_flags(eid, flags)
    @callback
    def _on_switchboard_wakeup(self) -> None:
        if self._stopped or self._switchboard is None:
            return
        drain_w = getattr(self._switchboard, "drain_wakeup", None)
        if callable(drain_w):
            with suppress(Exception):
                drain_w()
        if self._drain_running:
            self._drain_pending = True
            return
        self._drain_running = True
        try:
            if not self._spawn_bg(self._drain_until_empty()):
                self._drain_running = False
        except BaseException:
            self._drain_running = False
            raise

    async def _drain_once(self) -> bool:
        eng = self._state_engine
        sb = self._switchboard
        if self._stopped or sb is None:
            return False
        if eng is not None and callable(getattr(eng, "drain_prepared_lanes_py", None)):
            lanes: Any = None
            with suppress(Exception):
                lanes = eng.drain_prepared_lanes_py(128, None, _SELF_CTX_TTL_MS)
            if not lanes:
                return False
            if len(lanes) == 1:
                for item in lanes[0]:
                    await self._execute_outbound_command(item)
                return True

            async def _run_lane(items: list[Mapping[str, Any]]) -> None:
                for item in items:
                    await self._execute_outbound_command(item)

            await asyncio.gather(*(_run_lane(lane) for lane in lanes), return_exceptions=True)
            return True

        cmds: Any = None
        with suppress(Exception):
            drain_py = getattr(sb, "drain_driver_commands_py", None)
            if callable(drain_py):
                cmds = drain_py(128)
            else:
                raw = sb.drain_driver_commands_json(128)
                if raw and raw != "[]":
                    cmds = _json_loads(raw)
        if not cmds:
            return False
        if len(cmds) == 1:
            await self._execute_outbound_command(cmds[0])
            return True
        groups: dict[str, list[Mapping[str, Any]]] = {}
        for cmd in cmds:
            key = str(cmd.get("did") or cmd.get("entity_id") or "")
            groups.setdefault(key, []).append(cmd)

        async def _run_group(items: list[Mapping[str, Any]]) -> None:
            for item in items:
                await self._execute_outbound_command(item)

        await asyncio.gather(*(_run_group(g) for g in groups.values()), return_exceptions=True)
        return True
    async def _drain_until_empty(self) -> None:
        self._drain_running = True
        try:
            while not self._stopped and self._switchboard is not None:
                self._drain_pending = False
                if not await self._drain_once() and not self._drain_pending:
                    break
        finally:
            self._drain_running = False
    async def _drain_loop(self) -> None:
        idle_sleep = _DRAIN_INTERVAL_S
        while not self._stopped:
            if await self._drain_once():
                idle_sleep = _DRAIN_INTERVAL_S
            else:
                await asyncio.sleep(idle_sleep)
                idle_sleep = min(_DRAIN_IDLE_MAX_S, idle_sleep * 1.5)
    async def _readback_prop_bg(self, hub: Any, did: str, key: tuple[int, int]) -> None:
        from unihome.core.types import PropKey

        try:
            await hub.get_props([PropKey(did, key[0], key[1])])
        except Exception as err:
            _LOG.debug(
                "Fast-path readback failed for %s %d.%d: %s",
                did,
                key[0],
                key[1],
                type(err).__name__,
            )
    async def _dispatch_hub_prop_write(
        self,
        hub: Any,
        did: str,
        eid: str,
        siid: int,
        piid: int,
        val: Any,
        *,
        generation: int = 0,
        command_id: int = 0,
    ) -> tuple[str, tuple[int, int] | None, str]:
        sb = self._switchboard
        if sb is not None and (generation > 0 or command_id > 0):
            valid_fn = getattr(sb, "is_command_valid", None)
            if callable(valid_fn) and not valid_fn(eid, did, generation):
                return ("stale", None, did)
        from unihome.core.types import PropKey, is_write_ok

        target_key = PropKey(did, siid, piid)
        try:
            res = await hub.set_props(did, {(siid, piid): val})
            if not isinstance(res, Iterable) or isinstance(res, (str, bytes)):
                return ("failed", (siid, piid), did)
            matched = [r for r in res if getattr(r, "key", None) == target_key]
            if not matched:
                return ("failed", (siid, piid), did)
            if any(not is_write_ok(getattr(r, "code", None)) for r in matched):
                return ("failed", (siid, piid), did)
            return ("ok", (siid, piid), did)
        except NotImplementedError:
            return ("not_handled", None, did)
        except TimeoutError:
            return ("timeout", (siid, piid), did)
        except Exception:
            return ("failed", (siid, piid), did)
    async def _try_hub_fast_path(
        self,
        did: str,
        eid: str,
        service: str,
        params: Mapping[str, Any],
        *,
        generation: int = 0,
        command_id: int = 0,
        pre_resolved: Any = None,
    ) -> tuple[str, tuple[int, int] | None, str]:
        """Dispatch directly through UniHome's in-memory Hub using Rust `FastPathSpec` resolution."""
        if not did and not eid:
            return ("not_handled", None, did)
        hub = getattr(self.rt, "hub", None)
        if hub is None or not callable(getattr(hub, "set_props", None)):
            return ("not_handled", None, did)

        if isinstance(pre_resolved, tuple) and len(pre_resolved) == 5:
            _kind, r_did, r_siid, r_piid, r_val = pre_resolved
            return await self._dispatch_hub_prop_write(
                hub,
                str(r_did),
                eid,
                int(r_siid),
                int(r_piid),
                r_val,
                generation=generation,
                command_id=command_id,
            )

        did, desc, ent_obj = self._resolve_ent_desc(did, eid)
        if desc is None or not did:
            return ("not_handled", None, did)
        props = getattr(desc, "props", None) or {}
        svc = service.lower()
        ref: Any = None
        val: Any = None
        if svc in ("turn_on", "turn_off"):
            if params:
                return ("not_handled", None, did)
            ref = props.get("on")
            if ref is None:
                return ("not_handled", None, did)
            inverted = bool(getattr(ent_obj, "_invert", False)) or bool(
                (getattr(desc, "options", None) or {}).get("invert", False)
            )
            val = (svc == "turn_off") if inverted else (svc == "turn_on")
        elif svc == "set_temperature":
            if "temperature" not in params or len(params) != 1:
                return ("not_handled", None, did)
            raw_t = params["temperature"]
            if isinstance(raw_t, bool) or not isinstance(raw_t, (int, float)) or not math.isfinite(raw_t):
                return ("not_handled", None, did)
            ref = props.get("target_temperature") or props.get("temperature")
            if ref is None:
                return ("not_handled", None, did)
            val = raw_t
        else:
            return ("not_handled", None, did)

        siid = getattr(ref, "siid", None)
        piid = getattr(ref, "piid", None)
        if (
            isinstance(siid, bool)
            or isinstance(piid, bool)
            or not isinstance(siid, int)
            or not isinstance(piid, int)
            or siid <= 0
            or piid <= 0
        ):
            return ("not_handled", None, did)
        spec_fn = getattr(hub, "spec_for", None)
        spec = spec_fn(did) if callable(spec_fn) else None
        if spec is not None and callable(getattr(spec, "prop", None)):
            prop = spec.prop(siid, piid)
            if prop is not None:
                fmt = str(getattr(prop, "format", None) or getattr(prop, "fmt", "") or "").lower()
                if svc in ("turn_on", "turn_off") and fmt and fmt != "bool":
                    return ("not_handled", None, did)
                if svc == "set_temperature" and fmt in ("bool", "string"):
                    return ("not_handled", None, did)

        return await self._dispatch_hub_prop_write(
            hub,
            did,
            eid,
            siid,
            piid,
            val,
            generation=generation,
            command_id=command_id,
        )
    async def _execute_outbound_command(self, cmd: Mapping[str, Any]) -> None:
        if self._stopped:
            return
        eid = str(cmd.get("entity_id") or "").strip()
        did = str(cmd.get("did") or "").strip()
        domain = str(cmd.get("domain") or (eid.split(".", 1)[0] if "." in eid else "")).strip().lower()
        service = str(cmd.get("service") or "").strip()
        params = dict(cmd.get("params") or {}) if isinstance(cmd.get("params"), Mapping) else {}
        if not eid or not domain or not service:
            return
        tracked = self._tracked_eids
        if tracked is not None and eid not in tracked:
            return
        cmd_id = int(cmd.get("id") or 0)
        gen = int(cmd.get("generation") or 0)
        sb = self._switchboard
        if sb is not None and (cmd_id > 0 or gen > 0):
            valid_fn = getattr(sb, "is_command_valid", None)
            if callable(valid_fn) and not valid_fn(eid, did, gen):
                return

        origin = str(cmd.get("origin") or "").strip().lower()
        if origin == "gemini":
            allowlist = self._gemini_exposed_allowlist()
            if allowlist is not None and eid not in allowlist:
                _LOG.debug("Blocked Gemini outbound command for unexposed entity %s", eid)
                return

        status, readback_key, resolved_did = await self._try_hub_fast_path(
            did,
            eid,
            service,
            params,
            generation=gen,
            command_id=cmd_id,
            pre_resolved=cmd.get("fast_action"),
        )
        if resolved_did and not did:
            did = resolved_did
        if status == "ok":
            if readback_key is not None and did:
                sched = getattr(self.rt, "schedule_vrf_write_confirm", None)
                if callable(sched):
                    from unihome.core.types import PropKey

                    hub = getattr(self.rt, "hub", None)
                    uw = getattr(hub, "_unconfirmed_writes", None)
                    pk = PropKey(did, readback_key[0], readback_key[1])
                    if isinstance(uw, Mapping) and pk in uw:
                        sched(did, {readback_key: uw[pk][1]})
                    elif hub is not None and callable(getattr(hub, "cached", None)):
                        pv = hub.cached(pk)
                        if pv is not None:
                            sched(did, {readback_key: pv.value})
            return
        if status == "stale":
            return
        if status in ("timeout", "failed"):
            if sb is not None and cmd_id > 0:
                report_fn = getattr(sb, "report_command_outcome", None)
                if callable(report_fn):
                    with suppress(Exception):
                        report_fn(cmd_id, status, status)
            self._last_pushed.pop(eid, None)
            if status == "timeout" and readback_key is not None and did:
                hub = getattr(self.rt, "hub", None)
                if hub is not None and callable(getattr(hub, "get_props", None)):
                    self._spawn_bg(self._readback_prop_bg(hub, did, readback_key))
            return
        if eid in self._bridge_only_desc_map or bool(cmd.get("bridge_only")):
            await self._execute_bridge_only_fallback(eid, did, domain, service, params, sb, cmd_id)
            return
        if sb is not None and (cmd_id > 0 or gen > 0):
            valid_fn = getattr(sb, "is_command_valid", None)
            if callable(valid_fn) and not valid_fn(eid, did, gen):
                return

        ctx_id = str(cmd.get("ha_context_id") or "")
        if not ctx_id:
            eng = self._state_engine
            if eng is not None:
                ctx_id = eng.generate_self_context(_SELF_CTX_TTL_MS)
            else:
                ctx_id = f"sc_{uuid.uuid4().hex[:20]}"
                self._self_ctx[ctx_id] = time.monotonic() + 2.5

        calls = self._sanitize_ha_service_calls(domain, service, params)
        svcs = getattr(self.hass, "services", None)
        if svcs is not None and hasattr(svcs, "async_call"):
            try:
                for svc_name, clean_params in calls:
                    await svcs.async_call(
                        domain,
                        svc_name,
                        {"entity_id": eid, **clean_params},
                        blocking=False,
                        context=Context(id=ctx_id),
                    )
            except TimeoutError:
                if sb is not None and cmd_id > 0 and callable(getattr(sb, "report_command_outcome", None)):
                    with suppress(Exception):
                        sb.report_command_outcome(cmd_id, "timeout", "ha_service_timeout")
                self._last_pushed.pop(eid, None)
            except Exception:
                if sb is not None and cmd_id > 0 and callable(getattr(sb, "report_command_outcome", None)):
                    with suppress(Exception):
                        sb.report_command_outcome(cmd_id, "failed", "ha_service_error")
                self._last_pushed.pop(eid, None)

    @staticmethod
    def _sanitize_ha_service_calls(
        domain: str, service: str, params: Mapping[str, Any]
    ) -> list[tuple[str, dict[str, Any]]]:
        """Sanitize & split outbound ecosystem service parameters to strictly satisfy HA 2026 Voluptuous schemas."""
        p = dict(params)
        dom = domain.lower()
        svc = service.lower()
        if dom == "light" and svc == "turn_on":
            raw_mireds = p.pop("color_temp", None)
            if "color_temp_kelvin" not in p and isinstance(raw_mireds, (int, float)) and not isinstance(raw_mireds, bool) and math.isfinite(raw_mireds) and raw_mireds > 0:
                p["color_temp_kelvin"] = max(1, round(1_000_000.0 / float(raw_mireds)))
            if "brightness" in p and "brightness_pct" in p:
                p.pop("brightness", None)
            color_keys = ("color_temp_kelvin", "rgbww_color", "rgbw_color", "rgb_color", "hs_color", "xy_color", "color_name")
            seen_color = False
            for ck in color_keys:
                if ck in p:
                    if seen_color:
                        p.pop(ck, None)
                    else:
                        seen_color = True
            return [(service, p)]
        if dom == "light" and svc == "turn_off":
            return [(service, {k: p[k] for k in ("transition", "flash") if k in p})]
        if dom == "climate":
            p.pop("rotation_speed", None)
            p.pop("percentage", None)
            if svc in ("turn_off", "turn_on"):
                return [(service, {})]
            fan_mode = p.pop("fan_mode", None)
            swing_mode = p.pop("swing_mode", None)
            out_clim: list[tuple[str, dict[str, Any]]] = []
            if svc == "set_temperature":
                t_params = {
                    k: p[k]
                    for k in ("temperature", "target_temp_high", "target_temp_low", "hvac_mode")
                    if k in p
                }
                if t_params:
                    out_clim.append(("set_temperature", t_params))
            elif svc == "set_hvac_mode":
                if "hvac_mode" in p:
                    out_clim.append(("set_hvac_mode", {"hvac_mode": p["hvac_mode"]}))
            elif svc == "set_fan_mode":
                if fan_mode is not None:
                    return [("set_fan_mode", {"fan_mode": fan_mode})]
                return []
            elif svc == "set_swing_mode":
                if swing_mode is not None:
                    return [("set_swing_mode", {"swing_mode": swing_mode})]
                return []
            else:
                out_clim.append((service, p))
            if fan_mode is not None:
                out_clim.append(("set_fan_mode", {"fan_mode": fan_mode}))
            if swing_mode is not None:
                out_clim.append(("set_swing_mode", {"swing_mode": swing_mode}))
            return out_clim or [(service, {})]
        if dom == "cover":
            tilt_pos = p.pop("tilt_position", None)
            if svc in ("open_cover", "close_cover", "stop_cover"):
                out_cov: list[tuple[str, dict[str, Any]]] = [(service, {})]
                if tilt_pos is not None:
                    out_cov.append(("set_cover_tilt_position", {"tilt_position": tilt_pos}))
                return out_cov
            if svc == "set_cover_position":
                out_cov = []
                if "position" in p:
                    out_cov.append(("set_cover_position", {"position": p["position"]}))
                if tilt_pos is not None:
                    out_cov.append(("set_cover_tilt_position", {"tilt_position": tilt_pos}))
                return out_cov or [("stop_cover", {})]
            if svc == "set_cover_tilt_position":
                return [("set_cover_tilt_position", {"tilt_position": tilt_pos})] if tilt_pos is not None else []
            return [(service, p)]
        if dom == "fan":
            if svc == "turn_off":
                return [(service, {})]
            osc = p.pop("oscillating", None)
            direction = p.pop("direction", None)
            if svc == "oscillate":
                out_fan: list[tuple[str, dict[str, Any]]] = (
                    [("oscillate", {"oscillating": bool(osc)})] if osc is not None else []
                )
                if direction is not None:
                    out_fan.append(("set_direction", {"direction": str(direction)}))
                return out_fan
            if svc == "set_direction":
                out_fan = [("set_direction", {"direction": str(direction)})] if direction is not None else []
                if osc is not None:
                    out_fan.append(("oscillate", {"oscillating": bool(osc)}))
                return out_fan
            allowed_fan = ("percentage", "preset_mode") if svc == "turn_on" else ("percentage",)
            clean_fan = {k: p[k] for k in allowed_fan if k in p}
            out_calls: list[tuple[str, dict[str, Any]]] = [(service, clean_fan)]
            if osc is not None:
                out_calls.append(("oscillate", {"oscillating": bool(osc)}))
            if direction is not None:
                out_calls.append(("set_direction", {"direction": str(direction)}))
            return out_calls
        if dom == "humidifier":
            if svc == "turn_off":
                return [(service, {})]
            hum = p.pop("humidity", None)
            mode = p.pop("mode", None)
            if svc == "turn_on":
                calls: list[tuple[str, dict[str, Any]]] = [(service, {})]
                if hum is not None:
                    calls.append(("set_humidity", {"humidity": hum}))
                if mode is not None:
                    calls.append(("set_mode", {"mode": mode}))
                return calls
            if svc == "set_humidity":
                calls = [("set_humidity", {"humidity": hum})] if hum is not None else []
                if mode is not None:
                    calls.append(("set_mode", {"mode": mode}))
                return calls
            if svc == "set_mode":
                return [("set_mode", {"mode": mode})] if mode is not None else []
            return [(service, p)]
        if dom == "valve":
            if svc in ("open_valve", "close_valve", "stop_valve"):
                return [(service, {})]
            if svc == "set_valve_position":
                return [(service, {k: p[k] for k in ("position",) if k in p})]
            return [(service, p)]
        if dom == "water_heater":
            turn_on_first = bool(p.pop("_turn_on_first", False))
            if svc in ("turn_on", "turn_off"):
                return [(service, {})]
            out_wh: list[tuple[str, dict[str, Any]]] = []
            if turn_on_first:
                out_wh.append(("turn_on", {}))
            if svc == "set_temperature":
                t_wh = {k: p[k] for k in ("temperature", "operation_mode") if k in p}
                if t_wh:
                    out_wh.append(("set_temperature", t_wh))
                return out_wh
            if svc == "set_operation_mode":
                if "operation_mode" in p:
                    out_wh.append(("set_operation_mode", {"operation_mode": p["operation_mode"]}))
                return out_wh
            return out_wh or [(service, p)]
        if svc == "set_state":
            return [("turn_on", {})]
        return [(service, p)]

    async def _execute_bridge_only_fallback(
        self,
        eid: str,
        did: str,
        domain: str,
        service: str,
        params: Mapping[str, Any],
        sb: Any,
        cmd_id: int,
    ) -> None:
        """Execute multi-attribute bridge_only light/fan commands directly through UniHomeRuntime."""
        bo_entry = self._bridge_only_desc_map.get(eid)
        if bo_entry is None:
            return
        bo_did, desc = bo_entry
        eff_did = bo_did or did
        props = getattr(desc, "props", None) or {}
        opts = getattr(desc, "options", None) or {}
        inv = bool(opts.get("invert", False))
        svc = service.lower()
        out: dict[tuple[int, int], Any] = {}
        if domain == "light":
            from ..light import from_ha_brightness, rgb_to_int

            on_ref = props.get("on") or props.get("value")
            if svc == "turn_off":
                if on_ref is not None:
                    out[(int(on_ref.siid), int(on_ref.piid))] = inv
            elif svc == "turn_on":
                if on_ref is not None:
                    out[(int(on_ref.siid), int(on_ref.piid))] = not inv
                b_ref = props.get("brightness")
                if b_ref is not None:
                    ha_bri: int | None = None
                    raw_bri = params.get("brightness")
                    raw_bri_pct = params.get("brightness_pct")
                    if isinstance(raw_bri, (int, float)) and not isinstance(raw_bri, bool) and math.isfinite(raw_bri):
                        ha_bri = max(1, min(255, round(float(raw_bri))))
                    elif isinstance(raw_bri_pct, (int, float)) and not isinstance(raw_bri_pct, bool) and math.isfinite(raw_bri_pct):
                        ha_bri = max(1, min(255, round(float(raw_bri_pct) * 255.0 / 100.0)))
                    if ha_bri is not None:
                        b_range = tuple(opts.get("brightness_range") or (1, 100))
                        out[(int(b_ref.siid), int(b_ref.piid))] = from_ha_brightness(ha_bri, float(b_range[0]), float(b_range[1]))
                ct_ref = props.get("color_temp")
                raw_k = params.get("color_temp_kelvin")
                raw_ct = params.get("color_temp")
                if raw_k is None and isinstance(raw_ct, (int, float)) and not isinstance(raw_ct, bool) and math.isfinite(raw_ct) and float(raw_ct) > 0:
                    raw_k = round(1_000_000.0 / float(raw_ct))
                if ct_ref is not None and isinstance(raw_k, (int, float)) and not isinstance(raw_k, bool) and math.isfinite(raw_k) and raw_k > 0:
                    ct_opt = opts.get("color_temp_kelvin") or (2700, 6500)
                    ct_unit = str(opts.get("color_temp_unit") or "").strip().lower()
                    lo_k, hi_k = round(float(ct_opt[0])), round(float(ct_opt[1]))
                    is_pct = ct_unit in ("percentage", "%") or (ct_unit not in ("mired", "mireds") and lo_k < 100 and hi_k <= 1000)
                    is_mired = not is_pct and (ct_unit in ("mired", "mireds") or hi_k <= 1000)
                    if is_pct:
                        clamped_k = max(2700.0, min(6500.0, float(raw_k)))
                        out[(int(ct_ref.siid), int(ct_ref.piid))] = round(lo_k + ((clamped_k - 2700.0) / 3800.0) * max(1.0, float(hi_k - lo_k)))
                    elif is_mired:
                        lo_m = max(1, lo_k)
                        hi_m = max(lo_m, hi_k)
                        out[(int(ct_ref.siid), int(ct_ref.piid))] = max(lo_m, min(hi_m, round(1_000_000.0 / float(raw_k))))
                    else:
                        min_k = lo_k if lo_k > 0 else 2700
                        max_k = max(min_k, hi_k if hi_k > 0 else 6500)
                        out[(int(ct_ref.siid), int(ct_ref.piid))] = max(min_k, min(max_k, round(float(raw_k))))
                c_ref = props.get("color")
                if c_ref is not None:
                    rgb = params.get("rgb_color")
                    if rgb is None and isinstance(params.get("hs_color"), (list, tuple)) and len(params["hs_color"]) >= 2:
                        with suppress(Exception):
                            from homeassistant.util import color as color_util

                            rgb = color_util.color_hs_to_RGB(float(params["hs_color"][0]), float(params["hs_color"][1]))
                    if (
                        isinstance(rgb, (list, tuple))
                        and len(rgb) == 3
                        and all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in rgb)
                    ):
                        out[(int(c_ref.siid), int(c_ref.piid))] = rgb_to_int(
                            (
                                max(0, min(255, round(float(rgb[0])))),
                                max(0, min(255, round(float(rgb[1])))),
                                max(0, min(255, round(float(rgb[2])))),
                            )
                        )
        elif domain == "fan":
            on_ref = props.get("on") or props.get("value")
            pct_ref = props.get("percentage") or props.get("speed")
            if svc == "turn_off":
                if on_ref is not None:
                    out[(int(on_ref.siid), int(on_ref.piid))] = inv
            elif svc in ("turn_on", "set_percentage"):
                raw_pct = params.get("percentage")
                if (
                    svc == "set_percentage"
                    and isinstance(raw_pct, (int, float))
                    and not isinstance(raw_pct, bool)
                    and math.isfinite(raw_pct)
                    and round(float(raw_pct)) <= 0
                ):
                    if on_ref is not None:
                        out[(int(on_ref.siid), int(on_ref.piid))] = inv
                else:
                    if on_ref is not None:
                        out[(int(on_ref.siid), int(on_ref.piid))] = not inv
                    if (
                        pct_ref is not None
                        and isinstance(raw_pct, (int, float))
                        and not isinstance(raw_pct, bool)
                        and math.isfinite(raw_pct)
                        and float(raw_pct) > 0
                    ):
                        out[(int(pct_ref.siid), int(pct_ref.piid))] = max(1, min(100, round(float(raw_pct))))
        if not out:
            return
        try:
            await self.rt.async_set(eff_did, out)
        except TimeoutError:
            if sb is not None and cmd_id > 0 and callable(getattr(sb, "report_command_outcome", None)):
                with suppress(Exception):
                    sb.report_command_outcome(cmd_id, "timeout", "bridge_only_timeout")
        except Exception:
            if sb is not None and cmd_id > 0 and callable(getattr(sb, "report_command_outcome", None)):
                with suppress(Exception):
                    sb.report_command_outcome(cmd_id, "failed", "bridge_only_error")

    def dispatch_command(
        self,
        entity_id: str,
        service: str,
        params: Mapping[str, Any] | None = None,
        *,
        origin: str = "ha",
    ) -> dict[str, Any]:
        if self._stopped:
            return {"dispatched": False, "error": "smartcore_stopped", "entity_id": entity_id}
        if str(origin or "").strip().lower() == "gemini":
            allowlist = self._gemini_exposed_allowlist()
            if allowlist is not None and entity_id not in allowlist:
                return {
                    "dispatched": False,
                    "blocked": True,
                    "error": "entity_not_exposed",
                    "entity_id": entity_id,
                }
        self._ensure_listeners()
        payload = {
            "id": 0,
            "entity_id": entity_id,
            "did": "",
            "domain": entity_id.split(".", 1)[0] if "." in entity_id else "",
            "service": service,
            "params": dict(params or {}),
            "origin": origin,
            "context_id": f"sc_{uuid.uuid4().hex[:12]}",
            "fast_path": False,
            "ts_ms": int(time.time() * 1000),
        }
        res_raw = self.switchboard.dispatch_command_json(_json_dumps(payload, allow_nan=False, ensure_ascii=False))
        return dict(_json_loads(res_raw))
    async def async_stop(self) -> None:
        if self._stopped and self._switchboard is None and not self._started:
            return
        self._stopped = True
        self._started = False
        if self._ha_started_unsub is not None:
            with suppress(Exception):
                self._ha_started_unsub()
            self._ha_started_unsub = None
        if self._ha_unsub is not None:
            with suppress(Exception):
                self._ha_unsub()
            self._ha_unsub = None
        if self._er_unsub is not None:
            with suppress(Exception):
                self._er_unsub()
            self._er_unsub = None
        for u in self._bus_unsubs:
            with suppress(Exception):
                u()
        self._bus_unsubs.clear()
        wfd, self._wakeup_fd = self._wakeup_fd, None
        if wfd is not None:
            rem_reader = getattr(getattr(self.hass, "loop", None), "remove_reader", None)
            if callable(rem_reader):
                with suppress(Exception):
                    rem_reader(wfd)
        task, self._drain_task = self._drain_task, None
        if task is not None:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            elif not task.cancelled():
                task.exception()
        bg_tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        for bg in bg_tasks:
            if not bg.done():
                bg.cancel()
        for bg in bg_tasks:
            with suppress(asyncio.CancelledError, Exception):
                await bg
        if self._hap is not None:
            with suppress(Exception):
                await self._hap.async_stop()
        if self._matter is not None:
            with suppress(Exception):
                await self._matter.async_stop()
        if self._gemini is not None:
            with suppress(Exception):
                await self._gemini.async_stop()
        mdns, self._mdns = self._mdns, None
        if mdns is not None:
            with suppress(Exception):
                await run_blocking(self.hass, mdns.stop)
        if self._state_engine is not None:
            with suppress(Exception):
                self._state_engine.reset()
        self._state_engine = None
        sb, self._switchboard = self._switchboard, None
        self._native = None
        self._entity_meta.clear()
        self._did_to_eids.clear()
        self._last_pushed.clear()
        self._tracked_eids = None
        if sb is not None:
            should_shutdown = True
            with suppress(Exception):
                from unihome.net.io_hub import async_release_switchboard

                should_shutdown = await async_release_switchboard(sb)
            if should_shutdown:
                with suppress(Exception):
                    await run_blocking(self.hass, sb.shutdown)
    @staticmethod
    def _module_status(mod: Any, *, include_qr: bool) -> dict[str, Any]:
        if mod is None:
            return {"enabled": False, "running": False}
        fn = mod.status
        if include_qr:
            return dict(fn())
        if accepts_kw(fn, "include_qr"):
            return dict(fn(include_qr=False))
        res = dict(fn())
        for key in ("setup_uri", "setup_qr_svg", "qr_code", "qr_svg"):
            res.pop(key, None)
        return res
    def status(self, *, include_qr: bool = True) -> dict[str, Any]:
        sb_metrics = (
            dict(self._switchboard.metrics())
            if self._switchboard is not None
            else {
                "total_devices": 0,
                "fast_path_devices": 0,
                "total_commands": 0,
                "fast_path_commands": 0,
                "ha_fallback_commands": 0,
                "echo_suppressed": 0,
                "runtime_running": False,
            }
        )
        if self._state_engine is not None:
            with suppress(Exception):
                sb_metrics["state_engine"] = dict(self._state_engine.stats())
        return {
            "runtime_running": self.is_runtime_running(),
            "switchboard": sb_metrics,
            "hap": self._module_status(self._hap, include_qr=include_qr),
            "matter": self._module_status(self._matter, include_qr=include_qr),
            "gemini": (
                self._gemini.status()
                if self._gemini is not None
                else {"enabled": False, "running": False}
            ),
        }


_ORIG_PUSH_ONE = SmartCoreOmniManager._push_snapshot_to_switchboard
_SANITIZE_FN: Any = False


def _json_safe_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    global _SANITIZE_FN
    if _SANITIZE_FN is False:
        with suppress(Exception):
            _SANITIZE_FN = getattr(_get_native(), "sanitize_ha_attrs_py", None)
        if not callable(_SANITIZE_FN):
            _SANITIZE_FN = None
    if _SANITIZE_FN is not None:
        return _SANITIZE_FN(raw)
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if str(k) in ("entity_picture", "icon", "access_token"):
            continue
        if (isinstance(v, float) and math.isfinite(v)) or isinstance(v, (str, int, bool)) or v is None:
            out[str(k)] = v
        elif isinstance(v, (list, tuple)):
            out[str(k)] = [
                x
                for x in v
                if (isinstance(x, float) and math.isfinite(x)) or isinstance(x, (str, int, bool)) or x is None
            ][:16]
    return out


__all__ = ["SmartCoreOmniManager"]
