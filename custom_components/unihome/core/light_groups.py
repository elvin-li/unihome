"""Local Light Group entities and manager for UniHome."""
from __future__ import annotations



import asyncio
import collections
from collections.abc import Callable, Mapping, Sequence
import contextlib
import hashlib
import logging
import math
import re
import time
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ATTR_TRANSITION,
    ColorMode,
    LightEntity,
    LightEntityFeature,
    filter_supported_color_modes,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, callback
from homeassistant.helpers.device_registry import DeviceInfo

from unihome.core.native import NativeKernelUnavailableError, get_native_core

from .._util import get_device_by_did, iter_device_entries, iter_entity_entries, iter_pairs
from ..const import DOMAIN
from .light_group_state import GroupMemberStore
from .primary_label import apply_primary_label, feature_enabled

try:
    _NC = get_native_core()
    _NATIVE_AGG_LIGHT_GROUP = getattr(_NC, "aggregate_light_group_py", None)
    _NATIVE_BUCKET_TURN_ON = getattr(_NC, "bucket_light_group_turn_on_py", None)
except NativeKernelUnavailableError:
    _NATIVE_AGG_LIGHT_GROUP = None
    _NATIVE_BUCKET_TURN_ON = None

_LOG = logging.getLogger(__name__)

_ENTITY_ID_RE = re.compile(r"^(light|switch)\.[a-z0-9_]+$")
_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_MAX_GROUPS = 128
_MAX_MEMBERS = 64
_COLOR_CAPABLE_MODES = frozenset({"rgb", "hs", "xy", "rgbw", "rgbww"})
_BRIGHT_CAPABLE_MODES = _COLOR_CAPABLE_MODES | frozenset({"brightness", "color_temp", "white"})
_SYNC_DEBOUNCE_HA_S = 0.03
_SYNC_DEBOUNCE_LOCAL_S = 0.12
_SYNC_DEBOUNCE_MESH_CLOUD_S = 0.20
_LOCAL_NON_MESH_TRANSPORTS = frozenset({"miio_lan", "central_mips", "xiaomihub", "gateway_root"})
_MESH_CLOUD_TRANSPORTS = frozenset({"esphome_mesh", "cloud_mqtt", "cloud_http"})
_NON_UNIHOME_LOCAL_PLATFORMS = frozenset({
    "aqara",
    "daikin",
    "demo",
    "esphome",
    "gree",
    "group",
    "haier",
    "homeconnect_local",
    "homeconnect_ws",
    "homekit_controller",
    "hue",
    "kasa",
    "lifx",
    "light",
    "localtuya",
    "lutron_caseta",
    "matter",
    "midea_ac_lan",
    "mqtt",
    "nanoleaf",
    "roborock",
    "shelly",
    "sonos",
    "switch",
    "template",
    "tplink",
    "tuya_local",
    "wiz",
    "wled",
    "yeelight",
    "zha",
    "zigbee2mqtt",
})
_SYNC_CMD_VERIFY_S = 1.0
_SYNC_CMD_WINDOW_S = 3.5
_MAX_SYNC_RETRIES = 2
_SYNC_COOLDOWN_S = 15.0
_EXPOSE_ASSISTANTS = ("conversation", "cloud.alexa", "cloud.google_assistant")


def _slug_gid(raw: str, fallback_seed: str = "") -> str:
    slug = _SLUG_RE.sub("_", str(raw or "").strip().lower()).strip("_")[:48]
    if slug:
        return slug
    seed = fallback_seed or str(raw or "group")
    return f"lg_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:8]}"


def _norm_entity_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        eid = str(item or "").strip().lower()
        if not eid or eid in seen or not _ENTITY_ID_RE.match(eid):
            continue
        seen.add(eid)
        out.append(eid)
        if len(out) >= _MAX_MEMBERS:
            break
    return out


def validate_light_group_entities(raw: Any) -> tuple[list[str], str | None]:
    """Validate and normalize light-group member entity IDs without silently truncating."""
    if not isinstance(raw, (list, tuple, set)):
        return [], "entities 必须是列表"
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        eid = str(item or "").strip().lower()
        if not eid or not _ENTITY_ID_RE.match(eid):
            return [], f"无效的实体 ID: {eid or item}"
        if eid in seen:
            continue
        seen.add(eid)
        out.append(eid)
    if len(out) < 2:
        return [], "请至少选择 2 个灯或开关实体组成灯组"
    if len(out) > _MAX_MEMBERS:
        return [], f"灯组成员不能超过 {_MAX_MEMBERS} 个实体"
    return out, None


def detect_light_group_cycle(
    gid: str,
    entities: Sequence[str],
    groups: Mapping[str, Mapping[str, Any]],
    *,
    hass: Any = None,
    lg_mgr: Any = None,
) -> bool:
    """Return True if ``gid`` references itself directly or transitively through other groups."""
    eid_to_gid: dict[str, str] = {}
    all_gids = {str(g) for g in groups if str(g)}
    if gid:
        all_gids.add(gid)
    for g in all_gids:
        for alias in (f"group.uh_{g}", f"light.unihome_lg_{g}", f"light.uh_{g}", f"light.{g}"):
            eid_to_gid[alias.lower()] = g
        if lg_mgr is not None:
            ent = (getattr(lg_mgr, "_entities", None) or {}).get(g)
            ent_eid = str(getattr(ent, "entity_id", "") or "").strip().lower()
            if ent_eid:
                eid_to_gid[ent_eid] = g
    if hass is not None:
        with contextlib.suppress(Exception):
            from homeassistant.helpers import entity_registry as er

            ereg = er.async_get(hass)
            for reg_e in iter_entity_entries(ereg):
                uid = str(getattr(reg_e, "unique_id", "") or "")
                if uid.startswith("unihome_lg_"):
                    g = uid.removeprefix("unihome_lg_")
                    reid = str(getattr(reg_e, "entity_id", "") or "").strip().lower()
                    if reid:
                        eid_to_gid[reid] = g
            for g in all_gids:
                reg_eid = ereg.async_get_entity_id("light", DOMAIN, f"unihome_lg_{g}")
                if reg_eid:
                    eid_to_gid[str(reg_eid).strip().lower()] = g

    adj: dict[str, set[str]] = {}
    for g in all_gids:
        raw_eids = entities if g == gid else ((groups.get(g) or {}).get("entities") or ())
        targets: set[str] = set()
        for e in raw_eids:
            e_low = str(e or "").strip().lower()
            if not e_low:
                continue
            target_g = eid_to_gid.get(e_low)
            if target_g is not None:
                targets.add(target_g)
            elif e_low == gid.lower():
                targets.add(gid)
        adj[g] = targets

    visited: set[str] = set()
    stack = list(adj.get(gid, ()))
    while stack:
        cur = stack.pop()
        if cur == gid:
            return True
        if cur in visited:
            continue
        visited.add(cur)
        stack.extend(adj.get(cur, ()))
    return False


def _norm_did_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        did = str(item or "").strip()[:128]
        if did and did not in seen:
            seen.add(did)
            out.append(did)
            if len(out) >= _MAX_MEMBERS:
                break
    return out


def _norm_member_did_map(raw: Any, entities: Sequence[str]) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    allowed = {str(e or "").strip().lower() for e in entities if str(e or "").strip()}
    out: dict[str, str] = {}
    for raw_eid, raw_did in raw.items():
        eid = str(raw_eid or "").strip().lower()
        did = str(raw_did or "").strip()[:128]
        if eid and eid in allowed and did:
            out[eid] = did
    return out


def normalize_light_groups(raw: Any) -> dict[str, dict[str, Any]]:
    """Return normalized ``options['light_groups']`` mapping."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for raw_k, row in raw.items():
        if not isinstance(row, Mapping):
            continue
        gid = _slug_gid(str(row.get("id") or raw_k or ""))
        if not gid or gid in out:
            continue
        entities = _norm_entity_list(row.get("entities"))
        if not entities:
            continue
        name = str(row.get("name") or gid).strip()[:120]
        if not name:
            continue
        out[gid] = {
            "id": gid,
            "name": name,
            "room": str(row.get("room") or "").strip()[:64],
            "home": str(row.get("home") or "").strip()[:128],
            "entities": entities,
            "member_dids": _norm_did_list(row.get("member_dids")),
            "member_did_map": _norm_member_did_map(row.get("member_did_map"), entities),
            "all_mode": bool(row.get("all_mode", False)),
            "sync_on_off": bool(row.get("sync_on_off", False)),
            "hide_members": bool(row.get("hide_members", False)),
        }
        if len(out) >= _MAX_GROUPS:
            break
    return out


def _member_mode_strs(attrs: Mapping[str, Any]) -> set[str]:
    raw = attrs.get("supported_color_modes")
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {str(m).strip().lower() for m in raw if m}


def _mode_strs_to_color_modes(ms: set[str]) -> set[ColorMode]:
    modes: set[ColorMode] = set()
    if ms & _COLOR_CAPABLE_MODES:
        modes.add(ColorMode.RGB)
    if "color_temp" in ms:
        modes.add(ColorMode.COLOR_TEMP)
    if "brightness" in ms:
        modes.add(ColorMode.BRIGHTNESS)
    if "onoff" in ms:
        modes.add(ColorMode.ONOFF)
    return modes


def _filter_color_modes(modes: set[ColorMode]) -> set[ColorMode]:
    if not modes:
        return {ColorMode.ONOFF}
    with contextlib.suppress(Exception):
        filtered = filter_supported_color_modes(modes)
        if filtered:
            return set(filtered)
    non_basic = {m for m in modes if m not in (ColorMode.ONOFF, ColorMode.BRIGHTNESS)}
    if non_basic:
        return non_basic
    if ColorMode.BRIGHTNESS in modes:
        return {ColorMode.BRIGHTNESS}
    return {ColorMode.ONOFF}


def _safe_int_attr(attrs: Mapping[str, Any], key: str) -> int | None:
    val = attrs.get(key)
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return round(f) if math.isfinite(f) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_rgb_attr(attrs: Mapping[str, Any]) -> tuple[int, int, int] | None:
    rgb = attrs.get("rgb_color")
    if isinstance(rgb, (list, tuple)) and len(rgb) == 3:
        with contextlib.suppress(TypeError, ValueError, OverflowError):
            r0, g0, b0 = float(rgb[0]), float(rgb[1]), float(rgb[2])
            if math.isfinite(r0) and math.isfinite(g0) and math.isfinite(b0):
                return (
                    max(0, min(255, round(r0))),
                    max(0, min(255, round(g0))),
                    max(0, min(255, round(b0))),
                )
    return None


class _UniHomeLightGroupBase(LightEntity):
    __slots__ = ()

    @property
    def unique_id(self) -> str:
        return f"unihome_lg_{self.group_id}"
    @property
    def device_info(self) -> DeviceInfo:
        room = str(self._cfg.get("room") or "").strip()
        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, f"group.uh_{self.group_id}")},
            "name": str(self._cfg.get("name") or self.group_id),
            "manufacturer": "UniHome",
            "model": "unihome.light.group",
        }
        if room:
            kw["suggested_area"] = room
        return DeviceInfo(**kw)
    def _reset_sync_cycle(self) -> None:
        self._sync_retries = 0
        self._sync_cooldown_until = 0.0
        self._sync_sending = False
        self._sync_target_on = None
        self._sync_target_until = 0.0
        self._pending_sync_eids.clear()
        self._sync_reschedule = False
        self._split_since = 0.0
        self._first_edge_eid = None
        self._own_sync_ctx_ids.clear()
        self._group_cmd_count = 0
        self._group_cmd_inflight = False
    def update_group_config(self, cfg: Mapping[str, Any]) -> None:
        old_eids = list(self._entity_ids)
        self._cfg = dict(cfg)
        self._entity_ids = list(cfg.get("entities") or ())
        self._member_dids = list(cfg.get("member_dids") or ())
        self._all_mode = bool(cfg.get("all_mode", False))
        self._sync_on_off = bool(cfg.get("sync_on_off", False))
        self._hide_members = bool(cfg.get("hide_members", False))
        self._disabled = False
        self._cancel_coalesce()
        self._cancel_sync_work()
        self._reset_sync_cycle()
        self._target_on = None
        self._group_cmd_until = 0.0
        self._last_member_edge_on = None
        self._consensus_on = None
        self._member_did_map = self._resolve_member_did_map(cfg)
        rebound_eids = self._members.sync_members(
            self._entity_ids,
            self._member_dids,
            member_did_map=self._member_did_map,
            hide_members=self._hide_members,
            sync_on_off=self._sync_on_off,
            room=str(cfg.get("room") or ""),
        )
        if rebound_eids:
            self._pending_sync_eids.difference_update(rebound_eids)
        self._cached_mstates = None
        self._cached_raw_states = None
        if rebound_eids and getattr(self, "hass", None) is not None:
            self._observe_member_states(self._member_states())
        else:
            self._sync_legacy_cap_views()
        if old_eids != self._entity_ids:
            self._flex_skew_s = 0.0
            self._flex_clean_syncs = 0
        self._last_written_edge = None
        self._refresh_consensus()
        if old_eids != self._entity_ids and getattr(self, "hass", None) is not None:
            self._resubscribe()
        if getattr(self, "hass", None) is not None:
            self._safe_write_ha_state()
    def mark_disabled(self) -> None:
        self._disabled = True
        self._unsub()
    def _cancel_coalesce(self) -> None:
        handle, self._coalesce_handle = self._coalesce_handle, None
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()
    def _cancel_sync_timer(self) -> None:
        handle, self._sync_handle = self._sync_handle, None
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()
    def _cancel_sync_work(self) -> None:
        self._cancel_sync_timer()
        task, self._sync_task = self._sync_task, None
        if task is not None:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
    def _unsub(self) -> None:
        self._cancel_coalesce()
        self._cancel_sync_work()
        self._reset_sync_cycle()
        self._cached_mstates = None
        self._cached_raw_states = None
        self._last_written_edge = None
        unsub, self._unsub_track = self._unsub_track, None
        if callable(unsub):
            with contextlib.suppress(Exception):
                unsub()
    def _resubscribe(self) -> None:
        self._unsub()
        hass = getattr(self, "hass", None)
        if hass is None or not self._entity_ids or self._disabled:
            return
        with contextlib.suppress(Exception):
            from homeassistant.helpers.event import async_track_state_change_event

            self._unsub_track = async_track_state_change_event(hass, self._entity_ids, self._on_member_event)
            return
        bus = getattr(hass, "bus", None)
        listen = getattr(bus, "async_listen", None) if bus is not None else None
        if callable(listen):
            wanted = set(self._entity_ids)

            @callback
            def _on_bus_state(ev: Any) -> None:
                eid = (getattr(ev, "data", None) or {}).get("entity_id")
                if eid in wanted:
                    self._on_member_event(ev)

            self._unsub_track = listen("state_changed", _on_bus_state)
    def _safe_write_ha_state(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        if not hasattr(LightEntity, "_async_write_ha_state"):
            # Custom stub Entity.async_write_ha_state does not invoke _async_write_ha_state:
            # populate the single-write snapshot cache around async_write_ha_state().
            self._cancel_coalesce()
            raw_states, m_states = self._snapshot_member_states()
            self._cached_raw_states = raw_states
            self._cached_mstates = m_states
            self._observed_in_write = False
            try:
                self._last_written_edge = (self.is_on, self.available)
                self.async_write_ha_state()
            finally:
                self._cached_raw_states = None
                self._cached_mstates = None
                self._cached_agg = None
                self._observed_in_write = False
            return
        self.async_write_ha_state()
    def _snapshot_member_states(self) -> tuple[list[Any], list[tuple[str, Any]]]:
        hass = getattr(self, "hass", None)
        states = getattr(hass, "states", None) if hass is not None else None
        raw_states: list[Any] = []
        m_states: list[tuple[str, Any]] = []
        if states is not None:
            for eid in self._entity_ids:
                st = states.get(eid)
                raw_states.append(st)
                if st is not None:
                    m_states.append((eid, st))
        return raw_states, m_states
    @callback
    def _flush_coalesced_state(self) -> None:
        self._coalesce_handle = None
        if not self._disabled and getattr(self, "hass", None) is not None:
            self._safe_write_ha_state()
    def _fast_edge_pair(self) -> tuple[bool | None, bool]:
        if not self._entity_ids:
            return (None, False)
        hass = getattr(self, "hass", None)
        states = getattr(hass, "states", None) if hass is not None else None
        if states is None:
            return (None, False)
        raw_states = [states.get(eid) for eid in self._entity_ids]
        avail = (
            False
            if self._disabled
            else any(st is not None and str(getattr(st, "state", "")) != STATE_UNAVAILABLE for st in raw_states)
        )
        mode = all if self._all_mode else any
        valid = mode(
            st is not None
            and str(getattr(st, "state", "")).lower() not in (STATE_UNAVAILABLE, STATE_UNKNOWN, "")
            for st in raw_states
        )
        if not valid:
            return (None, avail)
        is_on_val = mode(
            st is not None and str(getattr(st, "state", "")).lower() == "on"
            for st in raw_states
        )
        return (is_on_val, avail)
    def _avail_on_off_members(self) -> tuple[list[str], list[str]]:
        hass = getattr(self, "hass", None)
        states = getattr(hass, "states", None) if hass is not None else None
        if states is None or not self._entity_ids:
            return [], []
        on_eids: list[str] = []
        off_eids: list[str] = []
        for eid in self._entity_ids:
            st = states.get(eid)
            if st is None:
                continue
            val = str(getattr(st, "state", "") or "").strip().lower()
            if val == "on":
                on_eids.append(eid)
            elif val == "off":
                off_eids.append(eid)
        return on_eids, off_eids
    def _refresh_consensus(self) -> None:
        on_eids, off_eids = self._avail_on_off_members()
        if len(on_eids) + len(off_eids) >= 2 and (not on_eids or not off_eids):
            self._consensus_on = bool(on_eids)
            self._sync_retries = 0
    def _build_eid_did_map(self) -> dict[str, str]:
        eid_to_did: dict[str, str] = {}
        rt = getattr(self, "rt", None)
        rt_mgr = getattr(rt, "manager", None) if rt is not None else None
        if rt_mgr is not None:
            ents = getattr(rt_mgr, "entities", None)
            if isinstance(ents, Mapping):
                for did, ent in ents.items():
                    eeid = str(getattr(ent, "entity_id", "") or "").strip().lower()
                    if eeid:
                        eid_to_did[eeid] = str(did)
            objs = getattr(rt_mgr, "objects", None)
            if isinstance(objs, Mapping):
                for ent in objs.values():
                    eeid = str(getattr(ent, "entity_id", "") or "").strip().lower()
                    edid = str(getattr(ent, "did", "") or "").strip()
                    if eeid and edid:
                        eid_to_did[eeid] = edid
        return eid_to_did
    def _lookup_authoritative_dids(self, eids: Sequence[str]) -> dict[str, str]:
        """Resolve explicit ``entity_id -> did`` bindings from manager and HA registries only."""
        want = {e for raw in eids if (e := str(raw or "").strip().lower())}
        if not want:
            return {}
        mgr_map = self._build_eid_did_map()
        out = {e: mgr_map[e] for e in want if mgr_map.get(e)}
        hass = getattr(self, "hass", None)
        if hass is not None and len(out) < len(want):
            with contextlib.suppress(Exception):
                from homeassistant.helpers import device_registry as dr, entity_registry as er

                ereg = er.async_get(hass)
                dreg = dr.async_get(hass)
                for eid in want:
                    if eid in out:
                        continue
                    reg_e = ereg.async_get(eid) if hasattr(ereg, "async_get") else None
                    if reg_e is None or not getattr(reg_e, "device_id", None):
                        continue
                    dev = dreg.async_get(reg_e.device_id) if hasattr(dreg, "async_get") else None
                    if dev is None:
                        continue
                    for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                        if ns == DOMAIN and ident:
                            out[eid] = ident
                            break
                    else:
                        if getattr(dev, "id", None):
                            out[eid] = f"ha_{dev.id}"
        return out
    def _resolve_member_did_map(self, cfg: Mapping[str, Any]) -> dict[str, str]:
        """Bind each member entity_id explicitly without positional guessing on compressed lists."""
        auth_map = self._lookup_authoritative_dids(self._entity_ids)
        explicit_map = _norm_member_did_map(cfg.get("member_did_map"), self._entity_ids)
        raw_dids = [str(x or "").strip()[:128] for x in (cfg.get("member_dids") or ())]
        use_positional = len(raw_dids) == len(self._entity_ids)
        prev_eids = getattr(self, "_member_did_map", {}) or {}
        prev_pos = [prev_eids.get(e, "") for e in self._entity_ids]
        prefer_raw_dids = (
            use_positional
            and raw_dids != prev_pos
            and bool(explicit_map)
            and explicit_map == prev_eids
        )
        out: dict[str, str] = {}
        for idx, raw_eid in enumerate(self._entity_ids):
            eid = str(raw_eid or "").strip().lower()
            if not eid:
                continue
            did = auth_map.get(eid, "")
            if not did:
                if prefer_raw_dids and use_positional:
                    did = raw_dids[idx]
                elif explicit_map:
                    did = explicit_map.get(eid, "")
                elif use_positional:
                    did = raw_dids[idx]
            if did:
                out[eid] = did
        return out
    def _reconcile_member_identities(self) -> set[str]:
        """Detect runtime manager/registry DID changes and clear stale member state immediately."""
        auth_map = self._lookup_authoritative_dids(self._entity_ids)
        if not auth_map:
            return set()
        rebound: set[str] = set()
        for eid, new_did in auth_map.items():
            rec = self._members.member(eid)
            if rec is not None and rec.identity.did != new_did:
                if self._members.reset_member_for_rebind(eid, new_did):
                    self._member_did_map[eid] = new_did
                    self._pending_sync_eids.discard(eid)
                    rebound.add(eid)
        if rebound:
            self._sync_legacy_cap_views()
        return rebound
    @staticmethod
    def _norm_transport_kind(raw: Any) -> str:
        val = getattr(raw, "value", raw)
        s = str(val or "").strip().lower()
        if not s:
            return ""
        return s.split("#", 1)[0].split("@", 1)[0]
    def _member_transport_kind(
        self,
        eid: str,
        *,
        eid_to_did: Mapping[str, str],
        ereg: Any = None,
        dreg: Any = None,
    ) -> str:
        eid_low = eid.strip().lower()
        did = eid_to_did.get(eid_low, "")
        if not did and ereg is not None and hasattr(ereg, "async_get"):
            reg_e = None
            with contextlib.suppress(Exception):
                reg_e = ereg.async_get(eid_low)
            if reg_e is not None:
                plat = str(getattr(reg_e, "platform", "") or "").strip().lower()
                if plat and plat != DOMAIN:
                    if plat in _NON_UNIHOME_LOCAL_PLATFORMS or "local" in plat:
                        return "non_unihome_local"
                    return "unknown"
                dev_id = getattr(reg_e, "device_id", None)
                if dev_id and dreg is not None and hasattr(dreg, "async_get"):
                    with contextlib.suppress(Exception):
                        dev = dreg.async_get(dev_id)
                        for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                            if ns == DOMAIN and ident:
                                did = ident
                                break
        if not did:
            rec = self._members.member(eid_low)
            did = (rec.identity.did if rec is not None else "") or self._member_did_map.get(eid_low, "")
        if not did:
            return "unknown"

        rt = getattr(self, "rt", None)
        if rt is None:
            return "unknown"

        raw_k: Any = None
        route_fn = getattr(rt, "route", None)
        if callable(route_fn):
            with contextlib.suppress(Exception):
                route = route_fn(did)
                if isinstance(route, Mapping):
                    raw_k = route.get("kind") or route.get("path")

        if not raw_k:
            router = getattr(getattr(rt, "stack", None), "router", None)
            if router is not None:
                active_tr = getattr(router, "active_transport", None)
                if callable(active_tr):
                    with contextlib.suppress(Exception):
                        raw_k = active_tr(did)
                elif isinstance(active_tr, Mapping):
                    raw_k = active_tr.get(did)
                if not raw_k:
                    snap_fn = getattr(router, "snapshot", None)
                    if callable(snap_fn):
                        with contextlib.suppress(Exception):
                            snap = snap_fn([did])
                            if isinstance(snap, Mapping) and isinstance(snap.get(did), Mapping):
                                raw_k = snap[did].get("kind") or snap[did].get("path")
                if not raw_k:
                    push_fn = getattr(router, "push_sources", None)
                    if callable(push_fn):
                        with contextlib.suppress(Exception):
                            srcs = [self._norm_transport_kind(s) for s in (push_fn(did) or ())]
                            for s in srcs:
                                if s in _MESH_CLOUD_TRANSPORTS:
                                    return s
                            for s in srcs:
                                if s in _LOCAL_NON_MESH_TRANSPORTS:
                                    return s

        if not raw_k:
            hub = getattr(rt, "hub", None)
            sources_fn = getattr(hub, "sources", None) if hub is not None else None
            if callable(sources_fn):
                with contextlib.suppress(Exception):
                    srcs = [self._norm_transport_kind(s) for s in (sources_fn(did) or ())]
                    for s in srcs:
                        if s in _MESH_CLOUD_TRANSPORTS:
                            return s
                    for s in srcs:
                        if s in _LOCAL_NON_MESH_TRANSPORTS:
                            return s

        k = self._norm_transport_kind(raw_k)
        if k in _MESH_CLOUD_TRANSPORTS:
            return k
        if k in _LOCAL_NON_MESH_TRANSPORTS or k in ("local", "non_unihome_local"):
            return k
        if did.startswith("esphome:") and not k:
            return "non_unihome_local"
        return "unknown"
    def _base_sync_debounce_s(self, *, is_ha_origin: bool, avail_eids: Sequence[str]) -> float:
        if is_ha_origin:
            return _SYNC_DEBOUNCE_HA_S
        if not avail_eids:
            return _SYNC_DEBOUNCE_MESH_CLOUD_S
        eid_to_did = self._build_eid_did_map()
        ereg = dreg = None
        hass = getattr(self, "hass", None)
        if hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import device_registry as dr, entity_registry as er

                ereg = er.async_get(hass)
                dreg = dr.async_get(hass)
        for eid in avail_eids:
            k = self._member_transport_kind(eid, eid_to_did=eid_to_did, ereg=ereg, dreg=dreg)
            if k not in _LOCAL_NON_MESH_TRANSPORTS and k not in ("local", "non_unihome_local"):
                return _SYNC_DEBOUNCE_MESH_CLOUD_S
        return _SYNC_DEBOUNCE_LOCAL_S
    def _schedule_sync_check(self, delay_s: float) -> None:
        if self._disabled or not self._sync_on_off or getattr(self, "hass", None) is None:
            return
        if self._group_cmd_inflight:
            self._pending_sync_eids.clear()
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._sync_reschedule = False
            return
        self._cancel_sync_timer()
        loop = getattr(self.hass, "loop", None)
        if loop is None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
        if loop is not None and callable(getattr(loop, "call_later", None)):
            self._sync_handle = loop.call_later(max(0.01, float(delay_s)), self._on_sync_timer)
    @callback
    def _on_sync_timer(self) -> None:
        self._sync_handle = None
        if self._disabled or not self._sync_on_off or getattr(self, "hass", None) is None:
            return
        if self._group_cmd_inflight:
            self._pending_sync_eids.clear()
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._sync_reschedule = False
            return
        prev = self._sync_task
        if prev is not None and not prev.done():
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            spawn = asyncio.create_task
        task = spawn(self._async_enforce_sync_on_off())
        self._sync_task = task

        def _done(done_task: asyncio.Task[None]) -> None:
            if self._sync_task is done_task:
                self._sync_task = None
            if not done_task.cancelled():
                exc = done_task.exception()
                if exc is not None:
                    _LOG.warning(
                        "light group %s sync_on_off task failed: %s",
                        self.group_id,
                        exc,
                        exc_info=exc,
                    )

        task.add_done_callback(_done)
    async def _async_run_branch_calls(
        self, calls: Sequence[Any], *, label: str
    ) -> list[BaseException]:
        if not calls:
            return []
        tasks = [asyncio.ensure_future(c) for c in calls]
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        errors: list[BaseException] = []
        for res in results:
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, BaseException):
                errors.append(res)
                _LOG.warning("light group %s %s branch failed: %s", self.group_id, label, res)
        return errors
    async def _async_call_eids_on_off(self, eids: Sequence[str], turn_on: bool) -> None:
        hass = getattr(self, "hass", None)
        svcs = getattr(hass, "services", None) if hass is not None else None
        if svcs is None or not eids:
            return
        svc = "turn_on" if turn_on else "turn_off"
        ctx = Context()
        if getattr(ctx, "id", None):
            self._own_sync_ctx_ids.append(str(ctx.id))
        tasks: list[Any] = []
        light_eids = [e for e in eids if e.startswith("light.")]
        sw_eids = [e for e in eids if e.startswith("switch.")]
        if light_eids:
            tasks.append(svcs.async_call("light", svc, {"entity_id": light_eids}, blocking=True, context=ctx))
        if sw_eids:
            tasks.append(svcs.async_call("switch", svc, {"entity_id": sw_eids}, blocking=True, context=ctx))
        errors = await self._async_run_branch_calls(tasks, label=f"sync_{svc}")
        if errors:
            raise errors[0]
    async def _async_enforce_sync_on_off(self) -> None:
        if self._disabled or not self._sync_on_off or getattr(self, "hass", None) is None:
            return
        if self._group_cmd_inflight:
            self._pending_sync_eids.clear()
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._sync_reschedule = False
            return
        if self._group_cmd_inflight:
            return
        on_eids, off_eids = self._avail_on_off_members()
        if not on_eids or not off_eids:
            if len(on_eids) + len(off_eids) >= 2:
                self._consensus_on = bool(on_eids)
            self._sync_retries = 0
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._pending_sync_eids.clear()
            self._sync_reschedule = False
            self._split_since = 0.0
            self._first_edge_eid = None
            return
        now = time.monotonic()
        if now < self._sync_cooldown_until:
            return
        if self._sync_retries >= _MAX_SYNC_RETRIES:
            self._sync_cooldown_until = now + _SYNC_COOLDOWN_S
            self._sync_retries = 0
            return
        if self._target_on is not None and now < self._group_cmd_until:
            want_on = self._target_on
        elif self._sync_target_on is not None and now < self._sync_target_until:
            want_on = self._sync_target_on
        elif self._consensus_on is not None:
            want_on = not self._consensus_on
        elif self._last_member_edge_on is not None:
            want_on = self._last_member_edge_on
        elif len(on_eids) != len(off_eids):
            want_on = len(on_eids) > len(off_eids)
        else:
            want_on = True
        stragglers = off_eids if want_on else on_eids
        was_single_member_sync = bool(self._first_edge_eid)
        self._sync_retries += 1
        self._pending_sync_eids = set(stragglers)
        self._sync_target_on = want_on
        self._sync_target_until = now + _SYNC_CMD_WINDOW_S
        self._sync_reschedule = False
        self._sync_sending = True
        call_failed = False
        try:
            await self._async_call_eids_on_off(stragglers, want_on)
        except Exception as err:
            call_failed = True
            _LOG.debug("light group %s sync_on_off call failed: %s", self.group_id, err)
        finally:
            self._sync_sending = False
        if self._disabled or not self._sync_on_off or getattr(self, "hass", None) is None:
            return
        if self._group_cmd_inflight:
            self._pending_sync_eids.clear()
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._sync_reschedule = False
            return
        on2, off2 = self._avail_on_off_members()
        if self._sync_reschedule:
            self._sync_reschedule = False
            self._pending_sync_eids.clear()
            self._schedule_sync_check(0.05)
        elif not call_failed and not (on2 and off2):
            if len(on2) + len(off2) >= 2:
                self._consensus_on = bool(on2)
            self._sync_target_on = None
            self._sync_target_until = 0.0
            self._pending_sync_eids.clear()
            self._sync_retries = 0
            self._split_since = 0.0
            self._first_edge_eid = None
            if was_single_member_sync:
                self._flex_clean_syncs += 1
                if self._flex_skew_s > 0.0 and self._flex_clean_syncs >= 3:
                    base = self._base_sync_debounce_s(is_ha_origin=False, avail_eids=(*on2, *off2))
                    if self._flex_skew_s <= base + 0.01:
                        self._flex_skew_s = 0.0
                    else:
                        decayed = self._flex_skew_s - max(0.02, (self._flex_skew_s - base) * 0.35)
                        self._flex_skew_s = 0.0 if decayed <= base + 0.005 else decayed
        else:
            self._schedule_sync_check(_SYNC_CMD_VERIFY_S)

    @callback
    def _on_member_event(self, event: Any = None) -> None:
        hass = getattr(self, "hass", None)
        if self._disabled or hass is None:
            return
        now = time.monotonic()
        eid = ""
        is_edge = False
        is_recovery_edge = False
        is_own_sync = False
        is_ha_origin = False
        is_straggler_rollback = False
        edge_on = False
        new_s = ""

        if event is not None:
            ev_data = getattr(event, "data", None) or {}
            eid = str(
                ev_data.get("entity_id")
                or getattr(ev_data.get("new_state"), "entity_id", "")
                or getattr(ev_data.get("old_state"), "entity_id", "")
                or ""
            ).strip().lower()
            old_s = str(getattr(ev_data.get("old_state"), "state", "") or "").lower()
            new_s = str(getattr(ev_data.get("new_state"), "state", "") or "").lower()
            is_edge = old_s in ("on", "off") and new_s in ("on", "off") and old_s != new_s
            is_recovery_edge = old_s in (STATE_UNAVAILABLE, STATE_UNKNOWN, "") and new_s in ("on", "off")

            ev_ctx = getattr(event, "context", None)
            ev_ctx_id = str(getattr(ev_ctx, "id", "") or "") if ev_ctx is not None else ""
            ev_parent_id = str(getattr(ev_ctx, "parent_id", "") or "") if ev_ctx is not None else ""
            ev_user_id = str(getattr(ev_ctx, "user_id", "") or "") if ev_ctx is not None else ""

            own_ids = self._own_sync_ctx_ids
            is_own_sync = bool(
                (ev_ctx_id and ev_ctx_id in own_ids)
                or (ev_parent_id and ev_parent_id in own_ids)
                or (self._sync_sending and eid and eid in self._pending_sync_eids)
            )
            grp_ctx_id = str(getattr(getattr(self, "_context", None), "id", "") or "")
            is_group_cmd_echo = bool(
                self._group_cmd_inflight
                or (
                    grp_ctx_id
                    and (ev_ctx_id == grp_ctx_id or ev_parent_id == grp_ctx_id)
                    and now < self._group_cmd_until
                )
            )
            is_ha_origin = bool((ev_user_id or ev_parent_id) and not is_own_sync and not is_group_cmd_echo)

            if is_edge:
                edge_on = new_s == "on"
                is_straggler_rollback = bool(
                    not is_own_sync
                    and not is_ha_origin
                    and self._sync_target_on is not None
                    and now < self._sync_target_until
                    and eid
                    and eid in self._pending_sync_eids
                    and edge_on != self._sync_target_on
                    and (self._sync_sending or self._sync_retries > 0)
                )

        prev_edge_on = self._last_member_edge_on
        if is_edge and not is_own_sync and not self._group_cmd_inflight and not is_straggler_rollback:
            self._last_member_edge_on = edge_on
            if is_ha_origin and self._target_on is not None and edge_on != self._target_on:
                self._target_on = None
                self._group_cmd_until = 0.0
            in_active_cycle = bool(
                (self._sync_task is not None and not self._sync_task.done())
                or self._sync_retries > 0
                or now < self._sync_cooldown_until
                or now < self._sync_target_until
            )
            if self._sync_target_on is not None and in_active_cycle and edge_on != self._sync_target_on:
                self._sync_target_on = edge_on
                self._sync_target_until = now + _SYNC_CMD_WINDOW_S
                if not self._group_cmd_inflight:
                    self._target_on = None
                    self._group_cmd_until = 0.0
                self._sync_retries = 0
                self._sync_cooldown_until = 0.0
                self._sync_reschedule = True
                self._split_since = 0.0
                self._first_edge_eid = None
            elif not self._sync_sending and now >= self._sync_cooldown_until:
                self._sync_retries = 0

        if self._sync_on_off and not self._group_cmd_inflight:
            on_eids, off_eids = self._avail_on_off_members()
            if on_eids and off_eids:
                if is_edge and not is_own_sync and not is_straggler_rollback:
                    base = self._base_sync_debounce_s(
                        is_ha_origin=is_ha_origin,
                        avail_eids=(*on_eids, *off_eids),
                    )
                    if (
                        not is_ha_origin
                        and self._split_since > 0.0
                        and (now - self._split_since) <= 1.0
                        and self._first_edge_eid
                        and eid
                        and eid != self._first_edge_eid
                        and prev_edge_on is not None
                        and edge_on == prev_edge_on
                    ):
                        ema = max(base, self._flex_skew_s)
                        self._flex_skew_s = min(0.55, max(base, ema * 1.4 + 0.04))
                        self._flex_clean_syncs = 0
                        self._first_edge_eid = ""

                    debounce_s = base if is_ha_origin else max(base, self._flex_skew_s)
                    if self._split_since <= 0.0 or (now - self._split_since) > 1.0:
                        self._split_since = now
                        self._first_edge_eid = eid or None
                        delay_s = debounce_s
                    else:
                        max_window = min(0.55, debounce_s + 0.15)
                        delay_s = min(debounce_s, max(0.03, self._split_since + max_window - now))

                    if self._sync_task is None or self._sync_task.done():
                        self._schedule_sync_check(delay_s)
                elif (
                    is_recovery_edge
                    and not is_own_sync
                    and self._consensus_on is not None
                    and (new_s == "on") != self._consensus_on
                ):
                    if self._sync_target_on is None or now >= self._sync_target_until:
                        self._sync_target_on = self._consensus_on
                        self._sync_target_until = now + _SYNC_CMD_WINDOW_S
                    if self._sync_task is None or self._sync_task.done():
                        self._schedule_sync_check(0.05)
            elif not self._sync_sending:
                self._cancel_sync_timer()
                if len(on_eids) + len(off_eids) >= 2:
                    self._consensus_on = bool(on_eids)
                self._sync_retries = 0
                self._sync_target_on = None
                self._sync_target_until = 0.0
                self._pending_sync_eids.clear()
                self._sync_reschedule = False
                self._split_since = 0.0
                self._first_edge_eid = None

        if self._coalesce_handle is not None:
            last_on = self._last_written_edge[0] if self._last_written_edge is not None else None
            # Only probe all member states during an armed coalesce window if an on/off
            # edge event could plausibly flip the group's on/off edge.
            next_on = edge_on if is_edge else (new_s == "on")
            if not ((is_edge or is_recovery_edge) and (last_on is None or next_on != last_on or self._all_mode)):
                return
        cur_edge = self._fast_edge_pair()
        if self._last_written_edge is None or cur_edge != self._last_written_edge:
            self._cancel_coalesce()
            self._safe_write_ha_state()
            return
        if self._coalesce_handle is not None:
            return
        loop = getattr(hass, "loop", None)
        if loop is None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
        if loop is not None and callable(getattr(loop, "call_later", None)):
            self._coalesce_handle = loop.call_later(0.15, self._flush_coalesced_state)
        else:
            self._safe_write_ha_state()
    def _member_states(self) -> list[tuple[str, Any]]:
        if self._cached_mstates is not None:
            return self._cached_mstates
        hass = getattr(self, "hass", None)
        states = getattr(hass, "states", None) if hass is not None else None
        if states is None:
            return []
        out: list[tuple[str, Any]] = []
        for eid in self._entity_ids:
            st = states.get(eid)
            if st is not None:
                out.append((eid, st))
        return out
    def _compute_rust_agg(self) -> tuple[Any, ...] | None:
        if _NATIVE_AGG_LIGHT_GROUP is None or not self._entity_ids:
            return None
        if self._cached_agg is not None:
            return self._cached_agg
        if self._cached_raw_states is not None:
            raw_states = self._cached_raw_states
        else:
            hass = getattr(self, "hass", None)
            states = getattr(hass, "states", None) if hass is not None else None
            if states is None:
                return None
            raw_states = [states.get(eid) for eid in self._entity_ids]
        snaps: list[tuple[bool, str, int | None, int | None, tuple[int, int, int] | None, str, str]] = []
        any_present = False
        for eid, st in zip(self._entity_ids, raw_states, strict=False):
            is_light = eid.startswith("light.")
            if st is None:
                snaps.append((is_light, STATE_UNAVAILABLE, None, None, None, "", ""))
                continue
            any_present = True
            st_val = str(getattr(st, "state", "") or "")
            attrs = getattr(st, "attributes", None) or {}
            if is_light and st_val.lower() == "on":
                br = _safe_int_attr(attrs, "brightness")
                ct = _safe_int_attr(attrs, "color_temp_kelvin")
                rgb = _safe_rgb_attr(attrs)
                cm = str(attrs.get("color_mode") or "")
                fx_raw = attrs.get("effect")
                fx = fx_raw.strip() if isinstance(fx_raw, str) else ""
            else:
                br = None
                ct = None
                rgb = None
                cm = ""
                fx = ""
            snaps.append((is_light, st_val, br, ct, rgb, cm, fx))
        if not any_present:
            agg: tuple[Any, ...] = (False, None, None, None, None, False, None)
        else:
            agg = _NATIVE_AGG_LIGHT_GROUP(snaps, bool(self._all_mode))
        if self._cached_raw_states is not None:
            self._cached_agg = agg
        return agg
    @property
    def available(self) -> bool:
        if self._disabled:
            return False
        agg = self._compute_rust_agg()
        if agg is not None:
            return bool(agg[0])
        m_states = self._member_states()
        return any(str(getattr(st, "state", "")) != STATE_UNAVAILABLE for _, st in m_states)
    @property
    def is_on(self) -> bool | None:
        if not self._entity_ids:
            return None
        agg = self._compute_rust_agg()
        if agg is not None:
            return agg[1]
        if self._cached_raw_states is not None:
            raw_states = self._cached_raw_states
        else:
            hass = getattr(self, "hass", None)
            states = getattr(hass, "states", None) if hass is not None else None
            if states is None:
                return None
            raw_states = [states.get(eid) for eid in self._entity_ids]
        mode = all if self._all_mode else any
        valid = mode(
            st is not None
            and str(getattr(st, "state", "")).lower() not in (STATE_UNAVAILABLE, STATE_UNKNOWN, "")
            for st in raw_states
        )
        if not valid:
            return None
        return mode(
            st is not None and str(getattr(st, "state", "")).lower() == "on"
            for st in raw_states
        )
    def _member_int_attrs(self, attr: str, *, on_only: bool = False) -> list[int]:
        vals: list[int] = []
        for eid, st in self._member_states():
            if not eid.startswith("light."):
                continue
            if on_only and str(getattr(st, "state", "")).lower() != "on":
                continue
            v = _safe_int_attr(getattr(st, "attributes", None) or {}, attr)
            if v is not None and v > 0:
                vals.append(v)
        return vals
    def _sync_legacy_cap_views(self) -> None:
        self._cap_modes = self._members.aggregate_color_modes()
        self._cap_min_k = self._members.aggregate_min_k()
        self._cap_max_k = self._members.aggregate_max_k()
        self._cap_effects = self._members.aggregate_effects()
    def _observe_member_states(self, m_states: list[tuple[str, Any]]) -> None:
        now = time.monotonic()
        for eid, st in m_states:
            attrs = getattr(st, "attributes", None) or {}
            is_light = eid.startswith("light.")
            ms = _member_mode_strs(attrs) if is_light else set()
            cmodes = _mode_strs_to_color_modes(ms) if ms else set()
            lo_k = _safe_int_attr(attrs, "min_color_temp_kelvin") if is_light else None
            hi_k = _safe_int_attr(attrs, "max_color_temp_kelvin") if is_light else None
            raw_fx = attrs.get("effect_list") if is_light else None
            effects = (
                [str(fx).strip() for fx in raw_fx if str(fx or "").strip()]
                if isinstance(raw_fx, (list, tuple))
                else ()
            )
            sf = int(attrs.get("supported_features") or 0) if is_light else 0
            self._members.observe_state(
                eid,
                st,
                mode_strs=ms,
                color_modes=cmodes,
                min_k=lo_k,
                max_k=hi_k,
                effects=effects,
                supported_features=sf,
                now=now,
            )
        self._sync_legacy_cap_views()
    def _ensure_observed(self) -> None:
        if self._observed_in_write:
            return
        self._observe_member_states(self._member_states())
        if self._cached_mstates is not None:
            self._observed_in_write = True
    @property
    def supported_color_modes(self) -> set[ColorMode]:
        self._ensure_observed()
        return _filter_color_modes(set(self._cap_modes))
    @property
    def min_color_temp_kelvin(self) -> int:
        self._ensure_observed()
        return self._cap_min_k if self._cap_min_k is not None else 2700
    @property
    def max_color_temp_kelvin(self) -> int:
        self._ensure_observed()
        return self._cap_max_k if self._cap_max_k is not None else 6500
    def _agg_mean_int(self, attr: str, agg_idx: int) -> int | None:
        agg = self._compute_rust_agg()
        if agg is not None:
            return agg[agg_idx]
        vals = self._member_int_attrs(attr, on_only=True)
        return round(sum(vals) / len(vals)) if vals else None
    @property
    def brightness(self) -> int | None:
        return self._agg_mean_int("brightness", 2)
    @property
    def color_temp_kelvin(self) -> int | None:
        return self._agg_mean_int("color_temp_kelvin", 3)
    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        agg = self._compute_rust_agg()
        if agg is not None:
            return agg[4]
        vals: list[tuple[int, int, int]] = []
        for eid, st in self._member_states():
            if eid.startswith("light.") and str(getattr(st, "state", "")).lower() == "on":
                rgb = _safe_rgb_attr(getattr(st, "attributes", None) or {})
                if rgb is not None:
                    vals.append(rgb)
        if not vals:
            return None
        n = len(vals)
        return (
            round(sum(c[0] for c in vals) / n),
            round(sum(c[1] for c in vals) / n),
            round(sum(c[2] for c in vals) / n),
        )
    @property
    def color_mode(self) -> ColorMode:
        supported = self.supported_color_modes
        if ColorMode.RGB in supported:
            agg = self._compute_rust_agg()
            if agg is not None:
                if agg[5]:
                    return ColorMode.RGB
            else:
                for eid, st in self._member_states():
                    if eid.startswith("light.") and str(getattr(st, "state", "")).lower() == "on":
                        cm = str((getattr(st, "attributes", None) or {}).get("color_mode") or "").lower()
                        if cm in _COLOR_CAPABLE_MODES:
                            return ColorMode.RGB
        if ColorMode.COLOR_TEMP in supported:
            return ColorMode.COLOR_TEMP
        return next(iter(supported))
    @property
    def effect_list(self) -> list[str] | None:
        self._ensure_observed()
        return list(self._cap_effects) if self._cap_effects else None
    @property
    def effect(self) -> str | None:
        agg = self._compute_rust_agg()
        if agg is not None:
            return agg[6]
        for eid, st in self._member_states():
            if eid.startswith("light.") and str(getattr(st, "state", "")).lower() == "on":
                fx = (getattr(st, "attributes", None) or {}).get("effect")
                if isinstance(fx, str) and fx.strip():
                    return fx
        return None
    @property
    def supported_features(self) -> LightEntityFeature:
        feat = LightEntityFeature(LightEntityFeature.TRANSITION)
        if self.effect_list:
            feat |= LightEntityFeature.EFFECT
        return feat
    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "entity_id": list(self._entity_ids),
            "member_dids": list(self._member_dids),
            "all_mode": self._all_mode,
            "sync_on_off": self._sync_on_off,
            "hide_members": self._hide_members,
            "group_id": self.group_id,
        }
    async def async_turn_on(self, **kwargs: Any) -> None:
        hass = getattr(self, "hass", None)
        if hass is None or not self._entity_ids:
            return
        self._cancel_sync_timer()
        self._target_on = True
        self._group_cmd_until = time.monotonic() + _SYNC_CMD_WINDOW_S
        self._sync_retries = 0
        self._sync_cooldown_until = 0.0
        self._sync_target_on = None
        self._sync_target_until = 0.0
        self._sync_reschedule = False
        self._split_since = 0.0
        self._first_edge_eid = None
        ctx = getattr(self, "_context", None)
        attr_t = ATTR_TRANSITION
        tasks: list[Any] = []
        sw_eids = [e for e in self._entity_ids if e.startswith("switch.")]
        if sw_eids:
            for se in sw_eids:
                self._members.mark_command(se)
            tasks.append(
                hass.services.async_call("switch", "turn_on", {"entity_id": sw_eids}, blocking=True, context=ctx)
            )
        rebound = self._reconcile_member_identities()
        if rebound:
            self._observe_member_states(self._member_states())
        states = getattr(hass, "states", None)
        if callable(_NATIVE_BUCKET_TURN_ON):
            has_trans = attr_t in kwargs
            req_bright = int(kwargs[ATTR_BRIGHTNESS]) if ATTR_BRIGHTNESS in kwargs else None
            req_kelvin = max(1, round(float(kwargs[ATTR_COLOR_TEMP_KELVIN]))) if ATTR_COLOR_TEMP_KELVIN in kwargs else None
            req_rgb = (
                (int(kwargs[ATTR_RGB_COLOR][0]) & 0xFF, int(kwargs[ATTR_RGB_COLOR][1]) & 0xFF, int(kwargs[ATTR_RGB_COLOR][2]) & 0xFF)
                if ATTR_RGB_COLOR in kwargs
                else None
            )
            has_fx = ATTR_EFFECT in kwargs
            cap_specs: list[tuple[str, bool, bool, bool, bool, int, int, bool]] = []
            for le in self._entity_ids:
                if not le.startswith("light."):
                    continue
                st = states.get(le) if states is not None else None
                attrs = getattr(st, "attributes", None) or {}
                st_low = str(getattr(st, "state", "") or "").lower()
                is_online = st is not None and st_low in ("on", "off")
                learned = self._members.member_caps(le)
                ms = _member_mode_strs(attrs)
                has_live_modes = is_online and bool(ms)
                if not ms and learned is not None and learned.raw_mode_strs:
                    ms = set(learned.raw_mode_strs)
                sf = int(attrs.get("supported_features") or 0)
                if sf <= 0 and not has_live_modes and learned is not None and learned.supported_features > 0:
                    sf = learned.supported_features
                lo_k = (
                    _safe_int_attr(attrs, "min_color_temp_kelvin")
                    or (None if has_live_modes else (learned.min_color_temp_kelvin if learned is not None else None))
                    or 2000
                )
                hi_k = (
                    _safe_int_attr(attrs, "max_color_temp_kelvin")
                    or (None if has_live_modes else (learned.max_color_temp_kelvin if learned is not None else None))
                    or 6500
                )
                sup_fx = False
                if has_fx:
                    live_fx = attrs.get("effect_list")
                    if isinstance(live_fx, (list, tuple)) and live_fx:
                        fx_list: Any = live_fx
                    elif not has_live_modes and learned is not None and learned.effect_list:
                        fx_list = learned.effect_list
                    else:
                        fx_list = ()
                    sup_fx = kwargs[ATTR_EFFECT] in fx_list
                self._members.mark_command(le)
                cap_specs.append((
                    le,
                    bool(sf & int(LightEntityFeature.TRANSITION)),
                    bool(not ms or (ms & _BRIGHT_CAPABLE_MODES)),
                    bool(not ms or "color_temp" in ms),
                    bool(ms & _COLOR_CAPABLE_MODES),
                    int(lo_k),
                    int(hi_k),
                    sup_fx,
                ))
            for eids, use_t, b_val, ct_val, rgb_val, use_fx in _NATIVE_BUCKET_TURN_ON(
                cap_specs, has_trans, req_bright, req_kelvin, req_rgb, has_fx
            ):
                params: dict[str, Any] = {}
                if use_t:
                    params[attr_t] = kwargs[attr_t]
                if b_val is not None:
                    params[ATTR_BRIGHTNESS] = kwargs[ATTR_BRIGHTNESS]
                if ct_val is not None:
                    params[ATTR_COLOR_TEMP_KELVIN] = int(ct_val)
                if rgb_val is not None:
                    params[ATTR_RGB_COLOR] = tuple(kwargs[ATTR_RGB_COLOR])
                if use_fx:
                    params[ATTR_EFFECT] = kwargs[ATTR_EFFECT]
                target: str | list[str] = eids[0] if len(eids) == 1 else eids
                tasks.append(
                    hass.services.async_call(
                        "light",
                        "turn_on",
                        {"entity_id": target, **params},
                        blocking=True,
                        context=ctx,
                    )
                )
        else:
            buckets: dict[tuple[tuple[str, Any], ...], tuple[dict[str, Any], list[str]]] = {}
            for le in self._entity_ids:
                if not le.startswith("light."):
                    continue
                st = states.get(le) if states is not None else None
                attrs = getattr(st, "attributes", None) or {}
                st_low = str(getattr(st, "state", "") or "").lower()
                is_online = st is not None and st_low in ("on", "off")
                learned = self._members.member_caps(le)
                ms = _member_mode_strs(attrs)
                has_live_modes = is_online and bool(ms)
                if not ms and learned is not None and learned.raw_mode_strs:
                    ms = set(learned.raw_mode_strs)
                sf = int(attrs.get("supported_features") or 0)
                if sf <= 0 and not has_live_modes and learned is not None and learned.supported_features > 0:
                    sf = learned.supported_features
                params = {}
                if attr_t in kwargs and (sf & int(LightEntityFeature.TRANSITION)):
                    params[attr_t] = kwargs[attr_t]
                if ATTR_BRIGHTNESS in kwargs and (not ms or (ms & _BRIGHT_CAPABLE_MODES)):
                    params[ATTR_BRIGHTNESS] = kwargs[ATTR_BRIGHTNESS]
                if ATTR_COLOR_TEMP_KELVIN in kwargs and (not ms or "color_temp" in ms):
                    lo_k = (
                        _safe_int_attr(attrs, "min_color_temp_kelvin")
                        or (None if has_live_modes else (learned.min_color_temp_kelvin if learned is not None else None))
                        or 2000
                    )
                    hi_k = (
                        _safe_int_attr(attrs, "max_color_temp_kelvin")
                        or (None if has_live_modes else (learned.max_color_temp_kelvin if learned is not None else None))
                        or 6500
                    )
                    req_k = round(float(kwargs[ATTR_COLOR_TEMP_KELVIN]))
                    params[ATTR_COLOR_TEMP_KELVIN] = max(lo_k, min(hi_k, req_k))
                if ATTR_RGB_COLOR in kwargs and (ms & _COLOR_CAPABLE_MODES):
                    params[ATTR_RGB_COLOR] = tuple(kwargs[ATTR_RGB_COLOR])
                if ATTR_EFFECT in kwargs:
                    live_fx = attrs.get("effect_list")
                    if isinstance(live_fx, (list, tuple)) and live_fx:
                        fx_list = live_fx
                    elif not has_live_modes and learned is not None and learned.effect_list:
                        fx_list = learned.effect_list
                    else:
                        fx_list = ()
                    if kwargs[ATTR_EFFECT] in fx_list:
                        params[ATTR_EFFECT] = kwargs[ATTR_EFFECT]
                self._members.mark_command(le)
                bkey = tuple(sorted(params.items()))
                bucket = buckets.get(bkey)
                if bucket is None:
                    buckets[bkey] = (params, [le])
                else:
                    bucket[1].append(le)
            for params, eids in buckets.values():
                target = eids[0] if len(eids) == 1 else eids
                tasks.append(
                    hass.services.async_call(
                        "light",
                        "turn_on",
                        {"entity_id": target, **params},
                        blocking=True,
                        context=ctx,
                    )
                )
        errors: list[BaseException] = []
        self._group_cmd_count += 1
        self._group_cmd_inflight = True
        try:
            if tasks:
                errors = await self._async_run_branch_calls(tasks, label="turn_on")
        finally:
            self._group_cmd_count = max(0, self._group_cmd_count - 1)
            self._group_cmd_inflight = self._group_cmd_count > 0
        if self._sync_on_off and not self._disabled:
            self._schedule_sync_check(_SYNC_CMD_VERIFY_S)
        if errors:
            raise errors[0]
    async def async_turn_off(self, **kwargs: Any) -> None:
        hass = getattr(self, "hass", None)
        if hass is None or not self._entity_ids:
            return
        self._cancel_sync_timer()
        self._target_on = False
        self._group_cmd_until = time.monotonic() + _SYNC_CMD_WINDOW_S
        self._sync_retries = 0
        self._sync_cooldown_until = 0.0
        self._sync_target_on = None
        self._sync_target_until = 0.0
        self._sync_reschedule = False
        self._split_since = 0.0
        self._first_edge_eid = None
        ctx = getattr(self, "_context", None)
        attr_t = ATTR_TRANSITION
        tasks: list[Any] = []
        light_eids = [e for e in self._entity_ids if e.startswith("light.")]
        sw_eids = [e for e in self._entity_ids if e.startswith("switch.")]
        if light_eids:
            svc_data: dict[str, Any] = {"entity_id": light_eids}
            if attr_t in kwargs:
                svc_data[attr_t] = kwargs[attr_t]
            tasks.append(
                hass.services.async_call("light", "turn_off", svc_data, blocking=True, context=ctx)
            )
        if sw_eids:
            tasks.append(
                hass.services.async_call("switch", "turn_off", {"entity_id": sw_eids}, blocking=True, context=ctx)
            )
        errors: list[BaseException] = []
        self._group_cmd_count += 1
        self._group_cmd_inflight = True
        try:
            if tasks:
                errors = await self._async_run_branch_calls(tasks, label="turn_off")
        finally:
            self._group_cmd_count = max(0, self._group_cmd_count - 1)
            self._group_cmd_inflight = self._group_cmd_count > 0
        if self._sync_on_off and not self._disabled:
            self._schedule_sync_check(_SYNC_CMD_VERIFY_S)
        if errors:
            raise errors[0]


class UniHomeLightGroupEntity(_UniHomeLightGroupBase):
    """Unified Home Assistant ``light`` group entity supporting mixed lights & light switches."""
    __slots__ = (
        "_all_mode",
        "_cached_mstates",
        "_cached_raw_states",
        "_cap_effects",
        "_cap_max_k",
        "_cap_min_k",
        "_cap_modes",
        "_cfg",
        "_coalesce_handle",
        "_consensus_on",
        "_disabled",
        "_entity_ids",
        "_first_edge_eid",
        "_flex_clean_syncs",
        "_flex_skew_s",
        "_group_cmd_count",
        "_group_cmd_inflight",
        "_group_cmd_until",
        "_hide_members",
        "_last_member_edge_on",
        "_last_written_edge",
        "_member_did_map",
        "_member_dids",
        "_members",
        "_observed_in_write",
        "_own_sync_ctx_ids",
        "_pending_sync_eids",
        "_split_since",
        "_sync_cooldown_until",
        "_sync_handle",
        "_sync_on_off",
        "_sync_reschedule",
        "_sync_retries",
        "_sync_sending",
        "_sync_target_on",
        "_sync_target_until",
        "_sync_task",
        "_target_on",
        "_unsub_track",
        "group_id",
        "rt",
    )
    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _unrecorded_attributes = getattr(LightEntity, "_unrecorded_attributes", frozenset()) | frozenset(
        {"entity_id", "member_dids", "all_mode", "sync_on_off", "hide_members", "group_id"}
    )
    def __init__(self, rt: Any, group_id: str, cfg: Mapping[str, Any]) -> None:
        cam_or_base = getattr(LightEntity, "__init__", None)
        if callable(cam_or_base) and cam_or_base is not object.__init__:
            LightEntity.__init__(self)
        self.rt = rt
        self.group_id = group_id
        self._cfg: dict[str, Any] = dict(cfg)
        self._entity_ids: list[str] = list(cfg.get("entities") or ())
        self._member_dids: list[str] = list(cfg.get("member_dids") or ())
        self._all_mode: bool = bool(cfg.get("all_mode", False))
        self._sync_on_off: bool = bool(cfg.get("sync_on_off", False))
        self._hide_members: bool = bool(cfg.get("hide_members", False))
        self._disabled = False
        self._unsub_track: Callable[[], None] | None = None
        self._cached_mstates: list[tuple[str, Any]] | None = None
        self._cached_agg: tuple[Any, ...] | None = None
        self._cached_raw_states: list[Any] | None = None
        self._observed_in_write: bool = False
        self._coalesce_handle: Any = None
        self._last_written_edge: tuple[bool | None, bool] | None = None
        self._consensus_on: bool | None = None
        self._target_on: bool | None = None
        self._group_cmd_until: float = 0.0
        self._group_cmd_count: int = 0
        self._group_cmd_inflight: bool = False
        self._last_member_edge_on: bool | None = None
        self._sync_handle: Any = None
        self._sync_task: asyncio.Task[None] | None = None
        self._sync_retries: int = 0
        self._sync_cooldown_until: float = 0.0
        self._sync_sending: bool = False
        self._own_sync_ctx_ids: collections.deque[str] = collections.deque(maxlen=8)
        self._sync_target_on: bool | None = None
        self._sync_target_until: float = 0.0
        self._pending_sync_eids: set[str] = set()
        self._sync_reschedule: bool = False
        self._split_since: float = 0.0
        self._flex_skew_s: float = 0.0
        self._first_edge_eid: str | None = None
        self._flex_clean_syncs: int = 0
        self._cap_modes: set[ColorMode] = set()
        self._cap_min_k: int | None = None
        self._cap_max_k: int | None = None
        self._cap_effects: list[str] = []
        self._member_did_map: dict[str, str] = {}
        self._members = GroupMemberStore()
        self._member_did_map = self._resolve_member_did_map(cfg)
        self._members.sync_members(
            self._entity_ids,
            self._member_dids,
            member_did_map=self._member_did_map,
            hide_members=self._hide_members,
            sync_on_off=self._sync_on_off,
            room=str(cfg.get("room") or ""),
        )
    @callback
    def _async_write_ha_state(self) -> None:
        """Cache member states for a single write pass so properties avoid re-reading hass.states."""
        self._cancel_coalesce()
        raw_states, m_states = self._snapshot_member_states()
        self._cached_raw_states = raw_states
        self._cached_mstates = m_states
        self._observed_in_write = False
        try:
            self._last_written_edge = (self.is_on, self.available)
            sup = getattr(super(), "_async_write_ha_state", None)
            if callable(sup):
                sup()
        finally:
            self._cached_raw_states = None
            self._cached_mstates = None
            self._cached_agg = None
            self._observed_in_write = False
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._refresh_consensus()
        self._resubscribe()
        if feature_enabled(self.rt, "primary_labels"):
            apply_primary_label(getattr(self, "hass", None), getattr(self, "entity_id", None))
    async def async_will_remove_from_hass(self) -> None:
        self._unsub()
        await super().async_will_remove_from_hass()


class LightGroupManager:
    """Entry-scoped manager for user-configured UniHome Light Groups."""
    def __init__(self, hass: Any, entry: Any, runtime: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.runtime = runtime
        self._light_adder: Callable[[list[Any]], None] | None = None
        self._entities: dict[str, UniHomeLightGroupEntity] = {}
        self._last_reg_sync_sig: tuple[Any, ...] | None = None
        self._last_applied_config: dict[str, dict[str, Any]] | None = None
        self._managed_hidden_eids: set[str] = set()
        self._hidden_store_loaded: bool = False
        self._hidden_store_task: asyncio.Task[None] | None = None
        self._hidden_store_lock: asyncio.Lock = asyncio.Lock()
        self._hidden_store_dirty: bool = False
        self._latest_wanted_hidden: set[str] = set()
        self._hidden_store: Any = None
        self._hidden_store_retry_handle: Any = None
        self._hidden_store_retry_attempts: int = 0
        self._stopped: bool = False

    def config(self) -> dict[str, dict[str, Any]]:
        return normalize_light_groups(self.runtime.option("light_groups"))
    def attach_light_platform(self, async_add_entities: Callable[[list[Any]], None]) -> None:
        self._light_adder = async_add_entities
        self.sync_entities()
    def apply_options(self) -> None:
        self._last_reg_sync_sig = None
        self.sync_entities()
        self._sync_registries()
        self._last_applied_config = self.config()
    def apply_options_if_needed(self) -> None:
        """Apply light-group options only when config has changed since last application."""
        if self._last_applied_config == self.config():
            return
        self.apply_options()
    def _cancel_hidden_store_retry(self) -> None:
        handle, self._hidden_store_retry_handle = self._hidden_store_retry_handle, None
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.cancel()
    async def async_stop(self) -> None:
        self._stopped = True
        self._cancel_hidden_store_retry()
        self._hidden_store_retry_attempts = 0
        for ent in self._entities.values():
            ent.mark_disabled()
        self._entities.clear()
        self._light_adder = None
        self._last_reg_sync_sig = None
        self._last_applied_config = None
        self._managed_hidden_eids.clear()
        htask, self._hidden_store_task = self._hidden_store_task, None
        if htask is not None:
            if not htask.done():
                htask.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await htask
            elif not htask.cancelled():
                htask.exception()
    def sync_entities(self) -> None:
        if self._light_adder is None:
            return
        want = self.config()
        to_add: list[UniHomeLightGroupEntity] = []
        for gid, row in want.items():
            ent = self._entities.get(gid)
            if ent is None:
                ent = UniHomeLightGroupEntity(self.runtime, gid, row)
                self._entities[gid] = ent
                to_add.append(ent)
            else:
                ent.update_group_config(row)
        for gid in [k for k in self._entities if k not in want]:
            ent = self._entities.pop(gid)
            ent.mark_disabled()
            rem = getattr(ent, "async_remove", None)
            if callable(rem) and getattr(ent, "hass", None) is not None and self.hass is not None:
                spawn = getattr(self.hass, "async_create_task", None)
                if callable(spawn):
                    with contextlib.suppress(Exception):
                        rem_task = spawn(rem(force_remove=True))
                        if rem_task is not None and hasattr(rem_task, "add_done_callback"):
                            rem_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        if to_add:
            self._light_adder(to_add)
        self._sync_registries()
        self._last_applied_config = want
    def _expand_group_hidden_entities(
        self,
        direct_eids: set[str],
        *,
        dreg: Any,
        ereg: Any,
        er_mod: Any,
    ) -> set[str]:
        """Expand member entity IDs to include dedicated single-lamp device sibling entities."""
        expanded = set(direct_eids)
        seen_devs: set[str] = set()
        entries_for_dev = getattr(er_mod, "async_entries_for_device", None)
        for eid in list(direct_eids):
            reg_e = ereg.async_get(eid) if hasattr(ereg, "async_get") else None
            dev_id = getattr(reg_e, "device_id", None) if reg_e is not None else None
            if not dev_id or dev_id in seen_devs:
                continue
            seen_devs.add(dev_id)
            dev = dreg.async_get(dev_id) if hasattr(dreg, "async_get") else None
            if dev is None:
                continue
            idents = getattr(dev, "identifiers", ()) or ()
            is_unihome_dev = any(
                isinstance(pair, (tuple, list))
                and len(pair) >= 2
                and pair[0] == DOMAIN
                and not str(pair[1]).startswith("group.uh_")
                for pair in idents
            )
            if not is_unihome_dev or not callable(entries_for_dev):
                continue
            dev_model = str(getattr(dev, "model", "") or "").lower()
            if any(k in dev_model for k in (".bhf_light.", "bath-heater", "bath_heater")):
                continue
            dev_ents = list(entries_for_dev(ereg, dev_id, include_disabled_entities=True))
            ctrl_eids = [
                str(getattr(e, "entity_id", "") or "")
                for e in dev_ents
                if getattr(e, "disabled_by", None) is None
                and getattr(e, "entity_category", None) is None
                and str(getattr(e, "entity_id", "") or "").split(".", 1)[0]
                in (
                    "light",
                    "switch",
                    "climate",
                    "fan",
                    "cover",
                    "humidifier",
                    "water_heater",
                    "vacuum",
                    "lock",
                    "media_player",
                    "valve",
                    "alarm_control_panel",
                )
            ]
            if ctrl_eids and all(ce in direct_eids for ce in ctrl_eids):
                for e in dev_ents:
                    seid = str(getattr(e, "entity_id", "") or "")
                    if seid:
                        expanded.add(seid)
        return expanded
    def _sync_member_hiding(
        self,
        want: Mapping[str, Mapping[str, Any]],
        *,
        dreg: Any,
        ereg: Any,
        er_mod: Any,
        active_lg_eids: set[str],
    ) -> None:
        hider_cls = getattr(er_mod, "RegistryEntryHider", None)
        int_hider = getattr(hider_cls, "INTEGRATION", "integration") if hider_cls is not None else "integration"
        resolve_fn = getattr(er_mod, "async_resolve_entity_id", None)
        direct_wanted: set[str] = set()
        for gid, row in want.items():
            if not row.get("hide_members"):
                continue
            own_eid = str(getattr(self._entities.get(gid), "entity_id", "") or "")
            if not own_eid and hasattr(ereg, "async_get_entity_id"):
                own_eid = str(ereg.async_get_entity_id("light", DOMAIN, f"unihome_lg_{gid}") or "")
            for raw_eid in row.get("entities") or ():
                eid = str(raw_eid or "").strip().lower()
                if not eid:
                    continue
                if callable(resolve_fn):
                    with contextlib.suppress(Exception):
                        resolved = resolve_fn(ereg, eid)
                        if resolved:
                            eid = str(resolved).strip().lower()
                if own_eid and eid == own_eid.lower():
                    continue
                direct_wanted.add(eid)
        wanted_hidden = self._expand_group_hidden_entities(direct_wanted, dreg=dreg, ereg=ereg, er_mod=er_mod)
        entry_id = str(getattr(self.entry, "entry_id", None) or "_default")
        hass_data = getattr(self.hass, "data", None)
        cache_hidden: set[str] = set()
        if isinstance(hass_data, dict):
            hidden_by_entry = hass_data.get(f"{DOMAIN}._lg_hidden")
            if isinstance(hidden_by_entry, Mapping) and isinstance(hidden_by_entry.get(entry_id), (set, list, tuple)):
                cache_hidden = {str(e).strip().lower() for e in hidden_by_entry[entry_id] if e}
        prev_eids = set(self._managed_hidden_eids) | cache_hidden
        if self._last_applied_config:
            prev_direct: set[str] = set()
            for row in self._last_applied_config.values():
                if row.get("hide_members"):
                    for raw_eid in row.get("entities") or ():
                        if raw_eid:
                            prev_direct.add(str(raw_eid).strip().lower())
            if prev_direct:
                prev_eids |= self._expand_group_hidden_entities(prev_direct, dreg=dreg, ereg=ereg, er_mod=er_mod)

        upd_ent = getattr(ereg, "async_update_entity", None)
        if not callable(upd_ent):
            return

        exposed_data = getattr(self.hass, "data", {})
        ee_mod: Any = None
        if isinstance(exposed_data, Mapping) and "homeassistant.exposed_entities" in exposed_data:
            with contextlib.suppress(Exception):
                from homeassistant.components.homeassistant import exposed_entities as ee_mod

        before_managed = set(self._managed_hidden_eids)
        for eid in wanted_hidden:
            reg_e = ereg.async_get(eid) if hasattr(ereg, "async_get") else None
            if reg_e is None:
                continue
            cur_hidden = getattr(reg_e, "hidden_by", None)
            if cur_hidden is None:
                upd_ent(eid, hidden_by=int_hider)
                cur_hidden = int_hider
            if cur_hidden == int_hider or str(cur_hidden) == str(int_hider):
                self._managed_hidden_eids.add(eid)
            if ee_mod is not None:
                for assistant in _EXPOSE_ASSISTANTS:
                    with contextlib.suppress(Exception):
                        if ee_mod.async_should_expose(self.hass, assistant, eid):
                            ee_mod.async_expose_entity(self.hass, assistant, eid, False)

        for eid in (prev_eids - wanted_hidden) | (active_lg_eids - wanted_hidden):
            reg_e = ereg.async_get(eid) if hasattr(ereg, "async_get") else None
            if reg_e is not None:
                cur_hidden = getattr(reg_e, "hidden_by", None)
                if cur_hidden == int_hider or str(cur_hidden) == str(int_hider):
                    upd_ent(eid, hidden_by=None)
            self._managed_hidden_eids.discard(eid)
        if isinstance(hass_data, dict):
            hass_data.setdefault(f"{DOMAIN}._lg_hidden", {})[entry_id] = set(self._managed_hidden_eids)
        self._schedule_hidden_store_sync(
            entry_id=entry_id,
            wanted_hidden=wanted_hidden,
            changed=(self._managed_hidden_eids != before_managed or bool(cache_hidden - wanted_hidden)),
        )
    def _get_hidden_store(self, entry_id: str) -> Any:
        if self._hidden_store is not None:
            return self._hidden_store
        if self.hass is None:
            return None
        try:
            from homeassistant.helpers.storage import Store

            try:
                self._hidden_store = Store(self.hass, 1, f"{DOMAIN}.{entry_id}.lg_hidden", private=True)
            except TypeError:
                self._hidden_store = Store(self.hass, 1, f"{DOMAIN}.{entry_id}.lg_hidden")
        except Exception:
            return None
        return self._hidden_store
    def _schedule_hidden_store_retry(self, *, entry_id: str, delay_s: float) -> None:
        self._cancel_hidden_store_retry()
        if self.hass is None or getattr(self.runtime, "_stopped", False) or getattr(self, "_stopped", False):
            return
        loop = getattr(self.hass, "loop", None)
        if loop is None:
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
        if loop is None or not callable(getattr(loop, "call_later", None)):
            return

        def _retry() -> None:
            self._hidden_store_retry_handle = None
            if self.hass is None or getattr(self.runtime, "_stopped", False) or getattr(self, "_stopped", False):
                return
            self._schedule_hidden_store_sync(
                entry_id=entry_id,
                wanted_hidden=self._latest_wanted_hidden,
                changed=False,
                _from_retry=True,
            )

        with contextlib.suppress(Exception):
            self._hidden_store_retry_handle = loop.call_later(delay_s, _retry)
    def _schedule_hidden_store_sync(
        self, *, entry_id: str, wanted_hidden: set[str], changed: bool, _from_retry: bool = False
    ) -> None:
        if self.hass is None or getattr(self.runtime, "_stopped", False) or getattr(self, "_stopped", False):
            self._cancel_hidden_store_retry()
            return
        self._latest_wanted_hidden = set(wanted_hidden)
        if changed:
            self._hidden_store_dirty = True
            self._hidden_store_retry_attempts = 0
            self._cancel_hidden_store_retry()
        if self._hidden_store_loaded and not changed and not self._hidden_store_dirty:
            return
        if not changed and not _from_retry and (
            self._hidden_store_retry_handle is not None or self._hidden_store_retry_attempts >= 5
        ):
            return
        spawn = getattr(self.hass, "async_create_task", None)
        if not callable(spawn):
            return
        if self._hidden_store_task is not None and not self._hidden_store_task.done():
            return

        async def _sync_store() -> None:
            lock = getattr(self, "_hidden_store_lock", None)
            if lock is None:
                lock = self._hidden_store_lock = asyncio.Lock()
            save_failed = False
            try:
                async with lock:
                    st = self._get_hidden_store(entry_id)
                    if st is None:
                        save_failed = True
                        return
                    if not self._hidden_store_loaded:
                        raw = None
                        with contextlib.suppress(Exception):
                            raw = await st.async_load()
                        self._hidden_store_loaded = True
                        if isinstance(raw, Mapping) and isinstance(raw.get("hidden"), (list, tuple)):
                            persisted = {str(e).strip().lower() for e in raw["hidden"] if e}
                            orphan = persisted - self._latest_wanted_hidden
                            if orphan and not getattr(self.runtime, "_stopped", False) and not getattr(self, "_stopped", False):
                                with contextlib.suppress(Exception):
                                    from homeassistant.helpers import entity_registry as er

                                    ereg = er.async_get(self.hass)
                                    hider_cls = getattr(er, "RegistryEntryHider", None)
                                    int_hider = (
                                        getattr(hider_cls, "INTEGRATION", "integration")
                                        if hider_cls is not None
                                        else "integration"
                                    )
                                    upd_ent = getattr(ereg, "async_update_entity", None)
                                    if callable(upd_ent):
                                        for eid in orphan:
                                            reg_e = ereg.async_get(eid) if hasattr(ereg, "async_get") else None
                                            cur_hidden = getattr(reg_e, "hidden_by", None) if reg_e is not None else None
                                            if cur_hidden == int_hider or str(cur_hidden) == str(int_hider):
                                                upd_ent(eid, hidden_by=None)
                        self._hidden_store_dirty = True
                    while (
                        self._hidden_store_dirty
                        and not getattr(self.runtime, "_stopped", False)
                        and not getattr(self, "_stopped", False)
                    ):
                        self._hidden_store_dirty = False
                        cur_list = sorted(self._managed_hidden_eids)
                        try:
                            await st.async_save({"hidden": cur_list})
                        except Exception:
                            self._hidden_store_dirty = True
                            save_failed = True
                            break
                        self._hidden_store_retry_attempts = 0
                        self._cancel_hidden_store_retry()
            finally:
                self._hidden_store_task = None
                stopped = bool(getattr(self.runtime, "_stopped", False) or getattr(self, "_stopped", False))
                if stopped:
                    self._cancel_hidden_store_retry()
                elif self._hidden_store_dirty:
                    if save_failed:
                        attempt = self._hidden_store_retry_attempts + 1
                        if attempt <= 5:
                            self._hidden_store_retry_attempts = attempt
                            self._schedule_hidden_store_retry(
                                entry_id=entry_id,
                                delay_s=min(60.0, 2.0 ** attempt),
                            )
                    elif callable(getattr(self.hass, "async_create_task", None)):
                        with contextlib.suppress(Exception):
                            t2 = self.hass.async_create_task(_sync_store())
                            if isinstance(t2, asyncio.Task):
                                self._hidden_store_task = t2
                                t2.add_done_callback(lambda done_t: None if done_t.cancelled() else done_t.exception())

        with contextlib.suppress(Exception):
            t = spawn(_sync_store())
            if isinstance(t, asyncio.Task):
                self._hidden_store_task = t
                t.add_done_callback(lambda done_t: None if done_t.cancelled() else done_t.exception())
    def _sync_registries(self) -> None:
        if self.hass is None or getattr(self.runtime, "_stopped", False):
            return
        want = self.config()
        entry_id = getattr(self.entry, "entry_id", None)
        sig = (
            entry_id,
            tuple(
                (
                    gid,
                    row["name"],
                    row["room"],
                    tuple(row["entities"]),
                    bool(row.get("sync_on_off", False)),
                    bool(row.get("hide_members", False)),
                )
                for gid, row in sorted(want.items())
            ),
        )
        if sig == self._last_reg_sync_sig:
            return
        try:
            from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

            dreg = dr.async_get(self.hass)
            ereg = er.async_get(self.hass)
            areg = ar.async_get(self.hass)
            valid_uids = {f"unihome_lg_{gid}" for gid in want}
            valid_dev_idents = {f"group.uh_{gid}" for gid in want}

            ent_for_entry = getattr(er, "async_entries_for_config_entry", None)
            ent_entries = (
                list(ent_for_entry(ereg, entry_id))
                if callable(ent_for_entry) and entry_id
                else list(iter_entity_entries(ereg))
            )
            active_lg_eids: set[str] = set()
            for reg_e in ent_entries:
                if getattr(reg_e, "platform", "") != DOMAIN:
                    continue
                if entry_id and getattr(reg_e, "config_entry_id", None) != entry_id:
                    continue
                uid = str(getattr(reg_e, "unique_id", "") or "")
                if uid.startswith("unihome_lg_"):
                    if uid not in valid_uids:
                        ereg.async_remove(reg_e.entity_id)
                    elif getattr(reg_e, "entity_id", None):
                        active_lg_eids.add(str(reg_e.entity_id).lower())

            dev_for_entry = getattr(dr, "async_entries_for_config_entry", None)
            dev_entries = (
                list(dev_for_entry(dreg, entry_id))
                if callable(dev_for_entry) and entry_id
                else list(iter_device_entries(dreg))
            )
            rm_dev = getattr(dreg, "async_remove_device", None)
            for dev in dev_entries:
                for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                    if ns == DOMAIN and ident.startswith("group.uh_"):
                        if ident not in valid_dev_idents and callable(rm_dev):
                            rm_dev(dev.id)
                        break

            upd_dev = getattr(dreg, "async_update_device", None)
            area_map = {
                str(getattr(aobj, "name", "") or "").strip(): str(aid)
                for aid, aobj in (getattr(areg, "areas", None) or {}).items()
                if str(getattr(aobj, "name", "") or "").strip()
            }
            for gid, row in want.items():
                dev = get_device_by_did(dreg, f"group.uh_{gid}", entry_id)
                if dev is not None and callable(upd_dev):
                    kwargs: dict[str, Any] = {}
                    want_name = str(row.get("name") or gid)
                    if getattr(dev, "name", None) != want_name:
                        kwargs["name"] = want_name
                    want_area = area_map.get(str(row.get("room") or "").strip())
                    if want_area and getattr(dev, "area_id", None) != want_area:
                        kwargs["area_id"] = want_area
                    if kwargs:
                        upd_dev(dev.id, **kwargs)
            self._sync_member_hiding(
                want,
                dreg=dreg,
                ereg=ereg,
                er_mod=er,
                active_lg_eids=active_lg_eids,
            )
            self._last_reg_sync_sig = sig
        except Exception:
            self._last_reg_sync_sig = None
            _LOG.debug("light group registry sync deferred", exc_info=True)
    def resolve_members_meta_map(
        self,
        entities: Sequence[str],
        *,
        explicit_dids: Sequence[str] = (),
        explicit_did_map: Mapping[str, str] | None = None,
    ) -> tuple[list[str], dict[str, str], str, str]:
        """Resolve explicit ``entity_id -> did`` bindings plus inferred ``(room, home)``."""
        norm_entities = _norm_entity_list(entities)
        want_eids = set(norm_entities)
        raw_explicit_dids = [str(x or "").strip()[:128] for x in explicit_dids]
        explicit_map = _norm_member_did_map(explicit_did_map, norm_entities)
        rooms: set[str] = set()
        homes: set[str] = set()

        eid_to_did: dict[str, str] = {}
        eid_area_room: dict[str, str] = {}
        dreg = areg = None
        rt_mgr = getattr(self.runtime, "manager", None)
        for did, ent in (getattr(rt_mgr, "entities", None) or {}).items():
            eid = str(getattr(ent, "entity_id", "") or "").strip().lower()
            if eid and eid in want_eids:
                eid_to_did[eid] = str(did)
        for ent in (getattr(rt_mgr, "objects", None) or {}).values():
            eid = str(getattr(ent, "entity_id", "") or "").strip().lower()
            edid = str(getattr(ent, "did", "") or "").strip()
            if eid and edid and eid in want_eids:
                eid_to_did[eid] = edid
        if self.hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

                ereg = er.async_get(self.hass)
                dreg = dr.async_get(self.hass)
                areg = ar.async_get(self.hass)
                area_map = {
                    str(aid): str(getattr(aobj, "name", "") or "").strip()
                    for aid, aobj in (getattr(areg, "areas", None) or {}).items()
                    if str(getattr(aobj, "name", "") or "").strip()
                }
                for eid in want_eids:
                    reg_e = ereg.async_get(eid)
                    if reg_e is None:
                        continue
                    dev = dreg.async_get(reg_e.device_id) if getattr(reg_e, "device_id", None) else None
                    aid = str(getattr(reg_e, "area_id", None) or getattr(dev, "area_id", None) or "")
                    if aid and aid in area_map:
                        eid_area_room[eid] = area_map[aid]
                    if eid in eid_to_did or dev is None:
                        continue
                    for ns, ident in iter_pairs(getattr(dev, "identifiers", ())):
                        if ns == DOMAIN and ident:
                            eid_to_did[eid] = ident
                            break
                    else:
                        eid_to_did[eid] = f"ha_{dev.id}"

        hub_devs = getattr(getattr(self.runtime, "hub", None), "devices", None) or {}
        room_of_fn = None
        with contextlib.suppress(Exception):
            from ..runtime import room_of as room_of_fn
        reg_name_room_fn = getattr(self.runtime, "_reg_name_and_room", None)
        batch_home_fn = getattr(self.runtime, "resolve_devices_home_batch", None)
        home_fn = getattr(self.runtime, "resolve_device_home_for_did", None)

        use_positional = len(raw_explicit_dids) == len(norm_entities)
        did_map: dict[str, str] = {}
        dids: list[str] = []
        seen_dids: set[str] = set()
        member_queries: list[tuple[str, str | None]] = []
        for idx, eid in enumerate(norm_entities):
            mdid = eid_to_did.get(eid, "")
            if not mdid and eid in explicit_map:
                mdid = explicit_map[eid]
            if not mdid and use_positional:
                mdid = raw_explicit_dids[idx]
            if mdid:
                did_map[eid] = mdid
                if mdid not in seen_dids:
                    seen_dids.add(mdid)
                    dids.append(mdid)
            rm_val = eid_area_room.get(eid, "")
            if not rm_val and mdid and mdid in hub_devs:
                info = hub_devs[mdid]
                if callable(reg_name_room_fn):
                    with contextlib.suppress(Exception):
                        rm_val = str(
                            reg_name_room_fn(mdid, info, _dev_reg=dreg, _area_reg=areg)[1] or ""
                        ).strip()
                if not rm_val and callable(room_of_fn):
                    rm_val = str(room_of_fn(info) or "").strip()
            if rm_val:
                rooms.add(rm_val)
            member_queries.append((mdid, rm_val or None))

        if callable(batch_home_fn):
            for hm_val in batch_home_fn(member_queries):
                hm_s = str(hm_val or "").strip()
                if hm_s:
                    homes.add(hm_s)
        elif callable(home_fn):
            for mdid, rm_opt in member_queries:
                if mdid or rm_opt:
                    hm_val = str(home_fn(mdid, room=rm_opt) or "").strip()
                    if hm_val:
                        homes.add(hm_val)

        inferred_room = next(iter(rooms)) if len(rooms) == 1 else ""
        inferred_home = next(iter(homes)) if len(homes) == 1 else ""
        return dids, did_map, inferred_room, inferred_home
    def resolve_members_meta(
        self,
        entities: Sequence[str],
        *,
        explicit_dids: Sequence[str] = (),
        explicit_did_map: Mapping[str, str] | None = None,
    ) -> tuple[list[str], str, str]:
        """Resolve member DIDs plus unambiguous inferred ``(room, home)`` from member entities."""
        dids, _did_map, inferred_room, inferred_home = self.resolve_members_meta_map(
            entities, explicit_dids=explicit_dids, explicit_did_map=explicit_did_map
        )
        return dids, inferred_room, inferred_home

    def _build_panel_device_row(
        self,
        gid: str,
        cfg_row: Mapping[str, Any],
        *,
        dreg: Any,
        ereg: Any,
        area_map: Mapping[str, str],
        states: Any,
        excluded: set[str],
        resolved_home: str | None = None,
    ) -> dict[str, Any]:
        did = f"group.uh_{gid}"
        entry_id = getattr(self.entry, "entry_id", None)
        ha_dev = get_device_by_did(dreg, did, entry_id) if dreg is not None else None
        custom_name = str(getattr(ha_dev, "name_by_user", None) or "").strip() if ha_dev is not None else ""
        room = (
            area_map.get(str(getattr(ha_dev, "area_id", "") or ""), "")
            if ha_dev is not None
            else ""
        ) or str(cfg_row.get("room") or "").strip()
        disp_name = custom_name or str(cfg_row.get("name") or gid)
        ent = self._entities.get(gid)
        eid = str(getattr(ent, "entity_id", "") or "")
        if not eid and ereg is not None:
            with contextlib.suppress(Exception):
                eid = ereg.async_get_entity_id("light", DOMAIN, f"unihome_lg_{gid}") or ""
        st_obj = states.get(eid) if (states is not None and eid) else None
        if st_obj is not None:
            st_val = str(getattr(st_obj, "state", "") or "unknown")
            attrs = dict(getattr(st_obj, "attributes", None) or {})
            online = st_val != STATE_UNAVAILABLE
        elif ent is not None:
            ent_on = ent.is_on
            st_val = "on" if ent_on is True else ("off" if ent_on is False else "unknown")
            online = ent.available
            attrs = {
                "supported_color_modes": [str(m) for m in ent.supported_color_modes],
                "min_color_temp_kelvin": ent.min_color_temp_kelvin,
                "max_color_temp_kelvin": ent.max_color_temp_kelvin,
                "brightness": ent.brightness,
                "color_temp_kelvin": ent.color_temp_kelvin,
                "rgb_color": ent.rgb_color,
                "color_mode": str(ent.color_mode),
                "effect_list": ent.effect_list,
                "effect": ent.effect,
                **ent.extra_state_attributes,
            }
        else:
            st_val = "off"
            online = True
            attrs = {
                "entity_id": list(cfg_row["entities"]),
                "member_dids": list(cfg_row.get("member_dids") or ()),
                "all_mode": bool(cfg_row.get("all_mode", False)),
                "sync_on_off": bool(cfg_row.get("sync_on_off", False)),
                "hide_members": bool(cfg_row.get("hide_members", False)),
                "group_id": gid,
            }
        lg_disabled = False
        if eid and ereg is not None:
            with contextlib.suppress(Exception):
                ent_reg_obj = ereg.async_get(eid)
                lg_disabled = ent_reg_obj is not None and getattr(ent_reg_obj, "disabled_by", None) is not None
        ent_list = [{
            "key": "light",
            "entity_id": eid,
            "name": disp_name,
            "platform": "light",
            "domain": "light",
            "primary": True,
            "disabled": lg_disabled,
            "cur_val": st_val,
            "state": st_val,
            "attributes": attrs,
        }]
        row_out: dict[str, Any] = {
            "did": did,
            "ha_device_id": str(getattr(ha_dev, "id", "") or ""),
            "name": disp_name,
            "model": "unihome.light.group",
            "model_name": "本地联动灯组",
            "room": room or None,
            "protocol": "light_group",
            "parent_did": "",
            "category": "light",
            "online": online,
            "local": True,
            "path": "light_group",
            "paths": [{"name": "light_group", "kind": "local", "available": True, "p50_ms": None, "history": []}],
            "p50_ms": None,
            "p95_ms": None,
            "badge": {
                "locality": "local",
                "code": "only_path",
                "why": None,
                "order": ["light_group"],
                "p50_ms": None,
            },
            "fallbacks": [],
            "entity_groups": {"control": 1, "sensor": 0, "config": 0, "diagnostic": 0},
            "entities": ent_list,
            "entity_count": 1,
            "excluded": did in excluded,
            "bridged_ha": True,
            "group_members": list(cfg_row.get("member_dids") or ()),
            "light_group_id": gid,
            "light_group_entities": list(cfg_row["entities"]),
            "light_group_member_dids": dict(cfg_row.get("member_did_map") or {}),
            "light_group_all_mode": bool(cfg_row.get("all_mode", False)),
            "light_group_sync_on_off": bool(cfg_row.get("sync_on_off", False)),
            "light_group_hide_members": bool(cfg_row.get("hide_members", False)),
        }
        home_val = str(cfg_row.get("home") or "").strip()
        if not home_val:
            if resolved_home is not None:
                home_val = str(resolved_home).strip()
            elif room and callable(home_fn := getattr(self.runtime, "resolve_device_home_for_did", None)):
                home_val = str(home_fn(did, room=room) or "").strip()
        if home_val:
            row_out["home"] = home_val
        return row_out
    def _panel_lookups(self) -> tuple[Any, Any, dict[str, str], Any, set[str]]:
        dreg = ereg = None
        area_map: dict[str, str] = {}
        states = getattr(self.hass, "states", None)
        if self.hass is not None:
            with contextlib.suppress(Exception):
                from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

                dreg = dr.async_get(self.hass)
                ereg = er.async_get(self.hass)
                areg = ar.async_get(self.hass)
                area_map = {
                    str(aid): str(getattr(aobj, "name", "") or "").strip()
                    for aid, aobj in (getattr(areg, "areas", None) or {}).items()
                    if str(getattr(aobj, "name", "") or "").strip()
                }
        excluded = getattr(self.runtime, "excluded", set())
        return dreg, ereg, area_map, states, excluded
    def panel_device_row(self, gid: str) -> dict[str, Any] | None:
        """Return a single configured Light Group row for incremental panel delta pushes."""
        want = self.config()
        cfg_row = want.get(gid)
        if cfg_row is None:
            return None
        dreg, ereg, area_map, states, excluded = self._panel_lookups()
        return self._build_panel_device_row(
            gid, cfg_row, dreg=dreg, ereg=ereg, area_map=area_map, states=states, excluded=excluded
        )
    def collect_panel_device_rows(self) -> list[dict[str, Any]]:
        """Return configured Light Groups formatted as UniHome main ``设备`` rows."""
        want = self.config()
        if not want:
            return []
        dreg, ereg, area_map, states, excluded = self._panel_lookups()
        resolved_by_gid: dict[str, str] = {}
        batch_home_fn = getattr(self.runtime, "resolve_devices_home_batch", None)
        if len(want) > 1 and callable(batch_home_fn):
            entry_id = getattr(self.entry, "entry_id", None)
            need_gids: list[str] = []
            need_items: list[tuple[str, str | None]] = []
            for gid, cfg_row in want.items():
                if str(cfg_row.get("home") or "").strip():
                    continue
                did = f"group.uh_{gid}"
                ha_dev = get_device_by_did(dreg, did, entry_id) if dreg is not None else None
                room = (
                    area_map.get(str(getattr(ha_dev, "area_id", "") or ""), "")
                    if ha_dev is not None
                    else ""
                ) or str(cfg_row.get("room") or "").strip()
                if room:
                    need_gids.append(gid)
                    need_items.append((did, room))
                else:
                    resolved_by_gid[gid] = ""
            if need_items:
                for gid, hm in zip(need_gids, batch_home_fn(need_items), strict=True):
                    resolved_by_gid[gid] = str(hm or "").strip()
        return [
            self._build_panel_device_row(
                gid,
                cfg_row,
                dreg=dreg,
                ereg=ereg,
                area_map=area_map,
                states=states,
                excluded=excluded,
                resolved_home=resolved_by_gid.get(gid),
            )
            for gid, cfg_row in want.items()
        ]
