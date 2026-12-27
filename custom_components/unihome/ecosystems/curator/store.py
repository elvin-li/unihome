"""Persistent storage for multi-ecosystem room mapping, preferences, and rollback snapshots."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
import time
from typing import Any
import uuid

from unihome.net import jsonwire

from ..._util import clone_json as _clone_json
from ...const import DOMAIN
from ..base import make_private_store

_LOG = logging.getLogger(__name__)

STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.ecosystem_curator"
SNAPSHOTS_STORE_KEY = f"{DOMAIN}.ecosystem_curator_snapshots"
DATA_KEY = f"{DOMAIN}.ecosystem_curator_store"
MAX_SNAPSHOTS = 20
HOT_SAVE_DELAY_S = 1.5

_VALID_PREFIX_POLICIES = frozenset({"strip_for_hk_keep_for_voice", "keep", "strip"})


def _clone_room_mapping(rm: Mapping[str, Mapping[str, str]]) -> dict[str, dict[str, str]]:
    return {k: dict(v) for k, v in rm.items()}


def _default_data() -> dict[str, Any]:
    return {
        "room_mapping": {},
        "prefs": {},
        "snapshots": [],
    }


def _normalize_room_entry(raw: Mapping[str, Any], area_id: str) -> dict[str, str]:
    ha_name = str(raw.get("ha_name") or area_id).strip()
    policy = str(raw.get("name_prefix_policy") or "strip_for_hk_keep_for_voice").strip()
    if policy not in _VALID_PREFIX_POLICIES:
        policy = "strip_for_hk_keep_for_voice"
    return {
        "ha_name": ha_name,
        "google_room": str(raw.get("google_room") or "").strip(),
        "homekit_room": str(raw.get("homekit_room") or "").strip(),
        "matter_room": str(raw.get("matter_room") or "").strip(),
        "name_prefix_policy": policy,
    }


def _normalize_snapshots(raw_snaps: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_snaps, list):
        return []
    snaps: list[dict[str, Any]] = []
    for item in raw_snaps[-MAX_SNAPSHOTS:]:
        if isinstance(item, Mapping) and item.get("snapshot_id"):
            snaps.append(_clone_json(dict(item)))
    return snaps


def _normalize_store_data(raw: Any) -> dict[str, Any]:
    data = _default_data()
    if not isinstance(raw, Mapping):
        return data
    raw_rm = raw.get("room_mapping")
    if isinstance(raw_rm, Mapping):
        clean_rm: dict[str, dict[str, str]] = {}
        for aid, row in raw_rm.items():
            key = str(aid or "").strip()
            if key and isinstance(row, Mapping):
                clean_rm[key] = _normalize_room_entry(row, key)
        data["room_mapping"] = clean_rm
    raw_prefs = raw.get("prefs")
    if isinstance(raw_prefs, Mapping):
        data["prefs"] = _clone_json(dict(raw_prefs))
    data["snapshots"] = _normalize_snapshots(raw.get("snapshots"))
    return data


class CuratorStore:
    """Manage persistent room mapping & strategy preferences (hot Store) separated from rollback snapshots (cold Store)."""

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self._store = make_private_store(hass, STORE_VERSION, STORE_KEY)
        self._snap_store = make_private_store(hass, STORE_VERSION, SNAPSHOTS_STORE_KEY)
        self._lock = asyncio.Lock()
        self._data: dict[str, Any] | None = None
        self._last_saved_hot_json: str | None = None
        self._last_saved_snap_json: str | None = None

    @staticmethod
    def _serialize(data: Mapping[str, Any]) -> str:
        return jsonwire.dumps_compact(data, sort_keys=True, ensure_ascii=False)

    def _hot_payload(self) -> dict[str, Any]:
        d = self._data or _default_data()
        return {
            "room_mapping": _clone_room_mapping(d.get("room_mapping") or {}),
            "prefs": _clone_json(d.get("prefs") or {}),
        }

    def _snap_payload(self) -> dict[str, Any]:
        d = self._data or _default_data()
        return {"snapshots": _clone_json(d.get("snapshots") or [])}

    async def _async_ensure_loaded_locked(self) -> dict[str, Any]:
        if self._data is None:
            raw = await self._store.async_load()
            snap_raw = await self._snap_store.async_load()
            norm = _normalize_store_data(raw)
            legacy_snaps = norm["snapshots"]
            cold_snaps = (
                _normalize_snapshots(snap_raw.get("snapshots"))
                if isinstance(snap_raw, Mapping)
                else []
            )
            merged_snaps = cold_snaps if cold_snaps else legacy_snaps
            norm["snapshots"] = merged_snaps
            self._data = norm
            if raw is not None and not legacy_snaps:
                self._last_saved_hot_json = self._serialize(self._hot_payload())
            if snap_raw is not None:
                self._last_saved_snap_json = self._serialize(self._snap_payload())
            # Transparently migrate inline legacy snapshots out of the hot store once
            if legacy_snaps and not cold_snaps:
                await self._async_save_snapshots_locked()
                await self._async_save_hot_locked(immediate=True)
        return self._data

    async def async_load(self) -> dict[str, Any]:
        async with self._lock:
            return _clone_json(await self._async_ensure_loaded_locked())

    def _can_delay_save(self) -> bool:
        return (
            callable(getattr(self._store, "async_delay_save", None))
            and self._hass is not None
            and hasattr(self._hass, "loop")
            and getattr(self._hass, "state", None) is not None
        )

    async def _async_save_hot_locked(self, *, immediate: bool = False) -> None:
        if self._data is None:
            return
        hot = self._hot_payload()
        serialized = self._serialize(hot)
        if serialized == self._last_saved_hot_json:
            return
        if not immediate and self._can_delay_save():
            self._last_saved_hot_json = serialized
            self._store.async_delay_save(self._hot_payload, HOT_SAVE_DELAY_S)
        else:
            await self._store.async_save(hot)
            self._last_saved_hot_json = serialized

    async def _async_save_snapshots_locked(self) -> None:
        if self._data is None:
            return
        cold = self._snap_payload()
        serialized = self._serialize(cold)
        if serialized == self._last_saved_snap_json:
            return
        await self._snap_store.async_save(cold)
        self._last_saved_snap_json = serialized

    async def async_get_room_mapping(self) -> dict[str, dict[str, str]]:
        async with self._lock:
            data = await self._async_ensure_loaded_locked()
            return _clone_room_mapping(data.get("room_mapping") or {})

    async def async_set_room_mapping(
        self,
        mapping: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, dict[str, str]]:
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            clean: dict[str, dict[str, str]] = {}
            for aid, row in mapping.items():
                key = str(aid or "").strip()
                if key and isinstance(row, Mapping):
                    clean[key] = _normalize_room_entry(row, key)
            self._data["room_mapping"] = clean
            await self._async_save_hot_locked()
            return _clone_room_mapping(clean)

    async def async_merge_room_mapping(
        self,
        mapping: Mapping[str, Mapping[str, Any]],
        *,
        scope: str = "all",
    ) -> dict[str, dict[str, str]]:
        """Update only the requested ecosystem room field(s) while preserving other ecosystems."""
        sc = str(scope or "all").strip().lower()
        if sc not in ("homekit", "google_assistant", "matter_bridge"):
            return await self.async_set_room_mapping(mapping)
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            rm = dict(self._data.get("room_mapping") or {})
            for aid, row in mapping.items():
                key = str(aid or "").strip()
                if not key or not isinstance(row, Mapping):
                    continue
                prev = dict(rm.get(key) or {})
                merged = dict(prev)
                if row.get("ha_name") or not merged.get("ha_name"):
                    merged["ha_name"] = row.get("ha_name") or prev.get("ha_name") or key
                if sc == "homekit":
                    if "homekit_room" in row:
                        merged["homekit_room"] = str(row.get("homekit_room") or "").strip()
                    if row.get("name_prefix_policy"):
                        merged["name_prefix_policy"] = row.get("name_prefix_policy")
                elif sc == "google_assistant":
                    if "google_room" in row:
                        merged["google_room"] = str(row.get("google_room") or "").strip()
                elif sc == "matter_bridge":
                    if "matter_room" in row:
                        merged["matter_room"] = str(row.get("matter_room") or "").strip()
                rm[key] = _normalize_room_entry(merged, key)
            self._data["room_mapping"] = rm
            await self._async_save_hot_locked()
            return _clone_room_mapping(rm)

    async def async_upsert_room_entry(self, area_id: str, row: Mapping[str, Any]) -> dict[str, str]:
        """Insert or update a single *area_id* entry in persistent ``room_mapping``."""
        key = str(area_id or "").strip()
        if not key:
            raise ValueError("area_id is required")
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            rm = dict(self._data.get("room_mapping") or {})
            merged = dict(rm.get(key) or {})
            merged.update({k: v for k, v in row.items() if v is not None})
            entry = _normalize_room_entry(merged, key)
            rm[key] = entry
            self._data["room_mapping"] = rm
            await self._async_save_hot_locked()
            return dict(entry)

    async def async_remove_room_entry(self, area_id: str) -> None:
        """Delete a single *area_id* entry from persistent ``room_mapping`` if present."""
        key = str(area_id or "").strip()
        if not key:
            return
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            rm = dict(self._data.get("room_mapping") or {})
            if key in rm:
                del rm[key]
                self._data["room_mapping"] = rm
                await self._async_save_hot_locked()

    async def async_get_prefs(self) -> dict[str, Any]:
        async with self._lock:
            data = await self._async_ensure_loaded_locked()
            return _clone_json(data.get("prefs") or {})

    async def async_set_pref(self, key: str, value: Any) -> None:
        pkey = str(key or "").strip()
        if not pkey:
            return
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            cur = dict(self._data.get("prefs") or {})
            cur[pkey] = _clone_json(value)
            self._data["prefs"] = cur
            await self._async_save_hot_locked()

    async def async_set_target_prefs(self, target: str, prefs: Mapping[str, Any]) -> None:
        tkey = str(target or "").strip().lower()
        if not tkey:
            return
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            cur = dict(self._data.get("prefs") or {})
            cur[tkey] = _clone_json(dict(prefs))
            self._data["prefs"] = cur
            await self._async_save_hot_locked()

    async def async_save_snapshot(
        self,
        target: str,
        *,
        entry_id: str = "",
        mode: str = "",
        previous_data: Any = None,
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        snap = {
            "snapshot_id": f"{target}_{int(time.time())}_{uuid.uuid4().hex[:8]}",
            "created_at": int(time.time()),
            "target": str(target),
            "entry_id": str(entry_id or ""),
            "mode": str(mode or ""),
            "previous_data": _clone_json(previous_data),
            "summary": _clone_json(dict(summary)) if isinstance(summary, Mapping) else {},
        }
        async with self._lock:
            await self._async_ensure_loaded_locked()
            assert self._data is not None
            snaps = list(self._data.get("snapshots") or [])
            snaps.append(snap)
            if len(snaps) > MAX_SNAPSHOTS:
                snaps = snaps[-MAX_SNAPSHOTS:]
            self._data["snapshots"] = snaps
            await self._async_save_snapshots_locked()
        return _clone_json(snap)

    async def async_list_snapshots(self, target: str | None = None) -> list[dict[str, Any]]:
        async with self._lock:
            data = await self._async_ensure_loaded_locked()
            snaps = data.get("snapshots") or ()
            tkey = str(target or "").strip().lower()
            return [
                {k: _clone_json(v) for k, v in item.items() if k != "previous_data"}
                for item in reversed(snaps)
                if not tkey or str(item.get("target") or "").lower() == tkey
            ]

    async def async_get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        sid = str(snapshot_id or "").strip()
        if not sid:
            return None
        async with self._lock:
            data = await self._async_ensure_loaded_locked()
            for item in reversed(data.get("snapshots") or ()):
                if item.get("snapshot_id") == sid:
                    return _clone_json(item)
        return None


def get_curator_store(hass: Any) -> CuratorStore:
    """Return shared :class:`CuratorStore` instance bound to *hass*."""
    if hass is None:
        return CuratorStore(None)
    data = getattr(hass, "data", None)
    if isinstance(data, dict):
        store = data.get(DATA_KEY)
        if isinstance(store, CuratorStore):
            return store
        store = CuratorStore(hass)
        data[DATA_KEY] = store
        return store
    return CuratorStore(hass)
