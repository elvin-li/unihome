"""SmartCore Gemini Home Manager: Rust zero-GIL semantic graph & local fast-intent hub."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable, Mapping
from contextlib import suppress
import logging
import secrets
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from unihome.net.jsonwire import dumps_compact as _json_dumps, loads as _json_loads

from .._util import iter_entity_entries, run_blocking, validate_int_range as _validate_int_range
from ..bridges.hap_storage import extract_ha_assistant_metadata
from ..core.redact import resolve_masked_secret
from ..native import get_native_core

_LOG = logging.getLogger(__name__)
_STORE_VERSION = 1
_STORE_KEY = "unihome.smartcore_gemini"
_VALID_PROTOCOLS = frozenset({"auto", "gemini", "openai"})
_UNSET = object()


def _default_gemini_cfg() -> dict[str, Any]:
    return {
        "enabled": False,
        "protocol": "auto",
        "api_key": "",
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-2.5-flash",
        "local_fast_intent": True,
        "exposed_entities": None,
        "timeout_ms": 15000,
        "stream": False,
        "max_context_chars": 24000,
    }


def _validate_bool(val: Any, name: str) -> bool:
    if not isinstance(val, bool):
        raise ValueError(f"{name} must be a boolean")
    return val



def _validate_exposed_entities(val: Any) -> list[str] | None:
    if val is None:
        return None
    if isinstance(val, (str, bytes, Mapping)) or not isinstance(val, Iterable):
        raise ValueError("exposed_entities must be a list of entity_id strings or null")
    out: list[str] = []
    seen: set[str] = set()
    for item in val:
        if not isinstance(item, str):
            raise ValueError("exposed_entities entries must be strings")
        eid = item.strip()
        if not eid or "." not in eid:
            raise ValueError("exposed_entities entries must be valid entity_id strings")
        if eid not in seen:
            seen.add(eid)
            out.append(eid)
    return out


def _validate_gemini_patch(patch: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and merge *patch* onto *base* without mutating *base*."""
    cand = dict(base)
    if "enabled" in patch:
        cand["enabled"] = _validate_bool(patch["enabled"], "enabled")
    if "local_fast_intent" in patch:
        cand["local_fast_intent"] = _validate_bool(patch["local_fast_intent"], "local_fast_intent")
    if "stream" in patch:
        cand["stream"] = _validate_bool(patch["stream"], "stream")
    if "protocol" in patch:
        proto = patch["protocol"]
        if not isinstance(proto, str):
            raise ValueError("protocol must be a string")
        norm_proto = proto.strip().lower()
        if norm_proto not in _VALID_PROTOCOLS:
            raise ValueError("protocol must be auto, gemini, or openai")
        cand["protocol"] = norm_proto
    if "base_url" in patch:
        burl = patch["base_url"]
        if not isinstance(burl, str):
            raise ValueError("base_url must be a string")
        burl_s = burl.strip()
        if burl_s and not burl_s.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        cand["base_url"] = burl_s
    if "model" in patch:
        mdl = patch["model"]
        if not isinstance(mdl, str) or not mdl.strip():
            raise ValueError("model must be a non-empty string")
        cand["model"] = mdl.strip()
    if "timeout_ms" in patch:
        cand["timeout_ms"] = _validate_int_range(patch["timeout_ms"], "timeout_ms", 1, 600_000)
    if "max_context_chars" in patch:
        cand["max_context_chars"] = _validate_int_range(
            patch["max_context_chars"], "max_context_chars", 1, 1_000_000
        )
    if "exposed_entities" in patch:
        cand["exposed_entities"] = _validate_exposed_entities(patch["exposed_entities"])
    if "api_key" in patch and patch.get("api_key") is not None:
        raw_key = patch.get("api_key")
        if not isinstance(raw_key, str):
            raise ValueError("api_key must be a string")
        cand["api_key"] = resolve_masked_secret(
            raw_key.strip(),
            str(base.get("api_key") or ""),
        )
    return cand


class SmartCoreGeminiManager:
    """High-speed Rust Gemini Home semantic controller & HA Assist backend."""

    __slots__ = (
        "_config",
        "_engine",
        "_last_saved_json",
        "_last_sync_report",
        "_lifecycle_lock",
        "_loaded",
        "_resolved_exposed",
        "_running",
        "_store",
        "_undo_history",
        "hass",
        "omni",
    )

    def __init__(self, hass: HomeAssistant, omni: Any) -> None:
        self.hass = hass
        self.omni = omni
        self._store: Store[dict[str, Any]] = Store(hass, _STORE_VERSION, _STORE_KEY, private=True)
        self._config: dict[str, Any] = _default_gemini_cfg()
        self._engine: Any = None
        self._last_sync_report: dict[str, Any] = {}
        self._running = False
        self._loaded = False
        self._resolved_exposed: list[str] | None = None
        self._lifecycle_lock: asyncio.Lock | None = None
        self._last_saved_json: str | None = None
        self._undo_history: deque[dict[str, Any]] = deque(maxlen=16)

    def _get_lock(self) -> asyncio.Lock:
        if self._lifecycle_lock is None:
            self._lifecycle_lock = asyncio.Lock()
        return self._lifecycle_lock

    def _effective_exposed(self) -> list[str] | None:
        pinned = self._config.get("exposed_entities")
        if pinned is not None:
            return list(pinned)
        if self._resolved_exposed is not None:
            return list(self._resolved_exposed)
        return None

    def _engine_config_json(self, effective_exposed: Any = _UNSET) -> str:
        eff = self._effective_exposed() if effective_exposed is _UNSET else effective_exposed
        payload = {**self._config, "exposed_entities": eff}
        return _json_dumps(payload, ensure_ascii=False)

    async def _async_load_store_locked(self) -> dict[str, Any]:
        if self._loaded:
            return self._config
        loaded = await self._store.async_load()
        if isinstance(loaded, dict):
            merged = {**_default_gemini_cfg(), **loaded}
            try:
                self._config = _validate_gemini_patch(merged, _default_gemini_cfg())
            except ValueError:
                self._config = merged
            self._last_saved_json = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
        else:
            gem_opt = self.omni.smartcore_options().get("gemini")
            if isinstance(gem_opt, Mapping) and gem_opt.get("enabled"):
                try:
                    self._config = _validate_gemini_patch(
                        {k: v for k, v in gem_opt.items() if v is not None},
                        _default_gemini_cfg(),
                    )
                except ValueError:
                    self._config = _default_gemini_cfg()
        self._loaded = True
        return self._config

    async def _async_load_store(self) -> dict[str, Any]:
        async with self._get_lock():
            return await self._async_load_store_locked()

    async def _async_save_store(self) -> None:
        serialized = _json_dumps(self._config, sort_keys=True, ensure_ascii=False)
        if serialized == self._last_saved_json:
            return
        await self._store.async_save(self._config)
        self._last_saved_json = serialized

    def _ensure_engine(self) -> Any:
        if self._engine is None:
            nat = self.omni._native or get_native_core()
            self._engine = nat.GeminiEngine(self._engine_config_json(), self.omni.switchboard)
        return self._engine

    async def async_save_config(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        async with self._get_lock():
            await self._async_load_store_locked()
            candidate = _validate_gemini_patch(patch, self._config)
            self._config = candidate
            await self._async_save_store()

            self.omni.update_module_options(
                "gemini",
                {
                    "enabled": bool(self._config.get("enabled", False)),
                    "protocol": str(self._config.get("protocol") or "auto"),
                    "base_url": str(self._config.get("base_url") or ""),
                    "model": str(self._config.get("model") or "gemini-2.5-flash"),
                    "local_fast_intent": bool(self._config.get("local_fast_intent", True)),
                },
            )

            if self._engine is not None:
                await run_blocking(self.hass, self._engine.update_config_json, self._engine_config_json())
            if self._config.get("enabled"):
                if self._running:
                    await self._async_sync_graph_locked()
                else:
                    await self._async_start_locked()
            else:
                await self._async_stop_locked()
            return self.status()

    async def async_apply_module_options(
        self,
        gem_opt: Mapping[str, Any],
        *,
        enabled: bool,
        sync_snapshots: bool = True,
    ) -> None:
        """Apply live ``entry.options['smartcore']['gemini']`` transitions under lifecycle lock."""
        async with self._get_lock():
            await self._async_load_store_locked()
            patch: dict[str, Any] = {"enabled": bool(enabled)}
            for k in ("protocol", "base_url", "model", "local_fast_intent"):
                if k in gem_opt and gem_opt[k] is not None:
                    patch[k] = gem_opt[k]
            self._config = _validate_gemini_patch(patch, self._config)
            await self._async_save_store()
            if self._engine is not None:
                await run_blocking(self.hass, self._engine.update_config_json, self._engine_config_json())
            if enabled:
                if not self._running:
                    await self._async_start_locked(sync_snapshots=sync_snapshots)
                else:
                    await self._async_sync_graph_locked(sync_snapshots=sync_snapshots)
            else:
                await self._async_stop_locked()

    async def _async_start_locked(self, *, sync_snapshots: bool = True) -> dict[str, Any]:
        await self._async_load_store_locked()
        if self._running:
            return self.status()
        self.omni.ensure_active()
        if sync_snapshots:
            self.omni.sync_all_to_switchboard("ha")
        eng = await run_blocking(self.hass, self._ensure_engine)
        await run_blocking(self.hass, eng.update_config_json, self._engine_config_json())
        await run_blocking(self.hass, eng.start)
        self._running = True
        try:
            await self._async_sync_graph_locked(sync_snapshots=False, recompute_tracked=False)
        except BaseException:
            self._running = False
            raise
        self.omni.recompute_tracked_entities()
        return self.status()

    async def async_start(self, *, sync_snapshots: bool = True) -> dict[str, Any]:
        async with self._get_lock():
            return await self._async_start_locked(sync_snapshots=sync_snapshots)

    def _read_live_er_exposed(self) -> tuple[set[str], set[str], bool]:
        exposed: set[str] = set()
        explicit_disabled: set[str] = set()
        saw_er = False
        try:
            from homeassistant.helpers import entity_registry as er

            ent_reg = er.async_get(self.hass)
            for entry in iter_entity_entries(ent_reg):
                saw_er = True
                eid = str(getattr(entry, "entity_id", "") or "").strip()
                opts = getattr(entry, "options", None)
                if not eid or not isinstance(opts, Mapping):
                    continue
                for asst in ("conversation", "cloud.google_assistant"):
                    acfg = opts.get(asst)
                    if not isinstance(acfg, Mapping) or "should_expose" not in acfg:
                        continue
                    if acfg.get("should_expose") is True:
                        exposed.add(eid)
                    elif acfg.get("should_expose") is False:
                        explicit_disabled.add(eid)
        except Exception:
            pass
        return exposed, explicit_disabled, saw_er

    async def _async_sync_graph_locked(
        self,
        *,
        sync_snapshots: bool = True,
        recompute_tracked: bool = True,
    ) -> dict[str, Any]:
        await self._async_load_store_locked()
        pinned = self._config.get("exposed_entities")
        if pinned is not None:
            effective_exposed: list[str] | None = list(pinned)
        else:
            er_exposed, er_disabled, _ = self._read_live_er_exposed()

            def _extract_disk() -> list[str]:
                meta = extract_ha_assistant_metadata(self.hass)
                ents = meta.get("entities") or {}
                return [
                    eid
                    for eid, info in ents.items()
                    if any(
                        a in (info.get("exposed_assistants") or ())
                        for a in ("conversation", "cloud.google_assistant")
                    )
                ]

            disk_exposed = await run_blocking(self.hass, _extract_disk)
            merged = sorted((er_exposed | set(disk_exposed)) - er_disabled)
            if merged:
                self._resolved_exposed = merged
            elif er_disabled:
                self._resolved_exposed = []
            else:
                self._resolved_exposed = None
            effective_exposed = self._resolved_exposed

        if sync_snapshots:
            self.omni.sync_all_to_switchboard("ha")
        eng = await run_blocking(self.hass, self._ensure_engine)
        await run_blocking(
            self.hass,
            eng.update_config_json,
            self._engine_config_json(effective_exposed),
        )
        count = await run_blocking(self.hass, eng.sync_graph)
        max_chars = int(self._config.get("max_context_chars") or 24000)
        rep = dict(
            await run_blocking(
                self.hass,
                eng.compile_compact_context,
                max_chars,
                effective_exposed,
            )
        )
        self._last_sync_report = {
            "compression_pct": float(rep.get("compression_pct") or 0.0),
            "token_estimate_compact": int(rep.get("token_estimate_compact") or 0),
            "token_estimate_verbose_baseline": int(rep.get("token_estimate_verbose_baseline") or 0),
            "entity_count": int(rep.get("entity_count") or 0),
        }
        if recompute_tracked:
            self.omni.recompute_tracked_entities()
        return {
            "synced_devices": count,
            "compression_pct": self._last_sync_report["compression_pct"],
            "token_estimate_compact": self._last_sync_report["token_estimate_compact"],
            "token_estimate_verbose_baseline": self._last_sync_report["token_estimate_verbose_baseline"],
        }

    async def async_sync_graph(self, *, sync_snapshots: bool = True) -> dict[str, Any]:
        async with self._get_lock():
            return await self._async_sync_graph_locked(sync_snapshots=sync_snapshots)

    async def async_process_command(
        self,
        text: str,
        *,
        lang: str = "zh",
        skip_llm: bool = False,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        async with self._get_lock():
            await self._async_load_store_locked()
            if not self._config.get("enabled"):
                zh = str(lang or "zh").lower().startswith("zh")
                return {
                    "ok": False,
                    "enabled": False,
                    "error": "gemini_disabled",
                    "answer": "SmartCore Gemini Home 未启用。" if zh else "SmartCore Gemini Home is not enabled.",
                    "used_fast_intent": False,
                    "skipped_llm": bool(skip_llm or dry_run),
                    "dry_run": bool(dry_run),
                    "needs_confirm": False,
                    "matched_rule": None,
                    "latency_us": 0,
                    "executed_actions": [],
                    "dispatch_results": [],
                    "blocked_confirm_actions": [],
                    "delayed_actions": [],
                    "history_results": [],
                    "tool_calls": [],
                }
            eng = await run_blocking(self.hass, self._ensure_engine)
            if not self._running:
                if not dry_run:
                    self.omni.ensure_active()
                self.omni.sync_all_to_switchboard("ha")
                await self._async_sync_graph_locked(sync_snapshots=False, recompute_tracked=False)

            pre_states = self._snapshot_controllable_ha_states() if not dry_run else {}

            def _exec() -> dict[str, Any]:
                if dry_run:
                    raw = eng.match_fast_intent_json(text, lang)
                    out = dict(_json_loads(raw))
                    out["dry_run"] = True
                    return out
                raw = eng.process_command_json(text, lang, bool(skip_llm))
                return dict(_json_loads(raw))

            res = await run_blocking(self.hass, _exec)
            if not dry_run:
                undo_rec = self._build_undo_record(text, res, pre_states)
                if undo_rec is not None:
                    self._undo_history.append(undo_rec)
                    res["undo_token"] = undo_rec["token"]
                    res["undo_expires_at"] = undo_rec["expires_at"]
                    res["undo_window_secs"] = 15
            return res

    def _snapshot_controllable_ha_states(self) -> dict[str, dict[str, Any]]:
        states_obj = getattr(self.hass, "states", None)
        async_all = getattr(states_obj, "async_all", None) if states_obj is not None else None
        if not callable(async_all):
            return {}
        snap: dict[str, dict[str, Any]] = {}
        for st in async_all() or ():
            eid = str(getattr(st, "entity_id", "") or "")
            dom = eid.partition(".")[0]
            if dom not in ("light", "switch", "fan", "cover", "climate", "humidifier", "media_player", "valve", "siren"):
                continue
            attrs = dict(getattr(st, "attributes", None) or {})
            snap[eid] = {"state": str(getattr(st, "state", "")), "attributes": attrs}
        return snap

    def _build_undo_record(
        self,
        command_text: str,
        res: Mapping[str, Any],
        pre_states: Mapping[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        executed = res.get("executed_actions") or ()
        if not isinstance(executed, Iterable):
            return None
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for act in executed:
            if not isinstance(act, Mapping):
                continue
            eid = str(act.get("entity_id") or act.get("did") or "").strip()
            dom = eid.partition(".")[0]
            if not eid or eid in seen or dom in ("lock", "alarm_control_panel"):
                continue
            before = pre_states.get(eid)
            if before is None:
                continue
            seen.add(eid)
            items.append({
                "entity_id": eid,
                "domain": dom,
                "before_state": before["state"],
                "before_attrs": before["attributes"],
            })
        if not items:
            return None
        now = time.time()
        return {
            "token": secrets.token_hex(8),
            "created_at": now,
            "expires_at": round(now + 15.0, 3),
            "command": command_text[:120],
            "undone": False,
            "items": items,
        }

    async def async_undo_last(self, undo_token: str = "") -> dict[str, Any]:
        """Revert entity states captured before the most recent Gemini Home action within the 15s Undo window."""
        now = time.time()
        tok = str(undo_token or "").strip()
        target: dict[str, Any] | None = None
        for rec in reversed(self._undo_history):
            if rec.get("undone"):
                continue
            if tok and rec.get("token") != tok:
                continue
            target = rec
            break
        if target is None:
            return {"ok": False, "error": "nothing_to_undo", "restored": [], "skipped": []}
        if now > float(target.get("expires_at") or 0.0):
            return {"ok": False, "error": "undo_window_expired", "token": target["token"], "restored": [], "skipped": []}

        services = getattr(self.hass, "services", None)
        async_call = getattr(services, "async_call", None) if services is not None else None
        if not callable(async_call):
            return {"ok": False, "error": "ha_services_unavailable", "restored": [], "skipped": []}

        restored: list[str] = []
        skipped: list[dict[str, str]] = []
        for item in target.get("items") or ():
            eid = item["entity_id"]
            dom = item["domain"]
            bst = item["before_state"]
            battrs = item["before_attrs"]
            try:
                if bst in ("unavailable", "unknown", ""):
                    skipped.append({"entity_id": eid, "why": "previous_state_unknown"})
                    continue
                if dom in ("light", "switch", "fan", "humidifier", "siren"):
                    svc = "turn_off" if bst == "off" else "turn_on"
                    data: dict[str, Any] = {"entity_id": eid}
                    if dom == "light" and svc == "turn_on":
                        if battrs.get("brightness") is not None:
                            data["brightness"] = battrs["brightness"]
                        if battrs.get("color_temp_kelvin") is not None:
                            data["color_temp_kelvin"] = battrs["color_temp_kelvin"]
                    await async_call(dom, svc, data, blocking=False)
                    restored.append(eid)
                elif dom in ("cover", "valve"):
                    pos_key = "current_position" if "current_position" in battrs else "position"
                    if battrs.get(pos_key) is not None:
                        svc = "set_cover_position" if dom == "cover" else "set_valve_position"
                        await async_call(dom, svc, {"entity_id": eid, "position": int(battrs[pos_key])}, blocking=False)
                    else:
                        svc_map = {
                            ("cover", "closed"): "close_cover",
                            ("cover", "open"): "open_cover",
                            ("valve", "closed"): "close_valve",
                            ("valve", "open"): "open_valve",
                        }
                        svc = svc_map.get((dom, bst), "open_cover" if dom == "cover" else "open_valve")
                        await async_call(dom, svc, {"entity_id": eid}, blocking=False)
                    restored.append(eid)
                elif dom == "climate":
                    await async_call("climate", "set_hvac_mode", {"entity_id": eid, "hvac_mode": bst}, blocking=False)
                    if battrs.get("temperature") is not None:
                        await async_call("climate", "set_temperature", {"entity_id": eid, "temperature": battrs["temperature"]}, blocking=False)
                    restored.append(eid)
                else:
                    skipped.append({"entity_id": eid, "why": "unsupported_undo_domain"})
            except Exception as err:
                skipped.append({"entity_id": eid, "why": type(err).__name__})
        target["undone"] = True
        return {"ok": True, "token": target["token"], "restored": restored, "skipped": skipped}

    async def _async_stop_locked(self) -> None:
        if self._engine is not None:
            with suppress(Exception):
                await run_blocking(self.hass, self._engine.stop)
        self._running = False
        self.omni.recompute_tracked_entities()

    async def async_stop(self) -> None:
        async with self._get_lock():
            await self._async_stop_locked()

    def status(self) -> dict[str, Any]:
        metrics = dict(self._engine.metrics()) if self._engine is not None else {}
        if self._last_sync_report:
            if not metrics.get("last_compression_pct"):
                metrics["last_compression_pct"] = self._last_sync_report.get("compression_pct", 0.0)
            if not metrics.get("graph_devices"):
                metrics["graph_devices"] = self._last_sync_report.get("entity_count", 0)
        exposed = (
            self._config.get("exposed_entities")
            if self._config.get("exposed_entities") is not None
            else self._resolved_exposed
        )
        return {
            "enabled": bool(self._config.get("enabled", False)),
            "running": self._running,
            "protocol": str(self._config.get("protocol") or "auto"),
            "base_url": str(self._config.get("base_url") or ""),
            "model": str(self._config.get("model") or "gemini-2.5-flash"),
            "local_fast_intent": bool(self._config.get("local_fast_intent", True)),
            "key_set": bool(self._config.get("api_key")),
            "exposed_count": len(exposed or ()),
            "metrics": metrics,
        }


__all__ = ["SmartCoreGeminiManager"]
