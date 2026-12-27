"""Four-plane device state model: Identity, Capabilities, Availability, and Control Authority.

Separating these four orthogonal planes prevents mesh joining or primary/backup
transport failover from overwriting device identity, downgrading capabilities,
or corrupting control authority.
"""
from __future__ import annotations

import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.core.types import DEFAULT_PRIORITY, DeviceInfo, TransportKind

_UNRANKED = 1000

IDENTITY_PRIORITY: dict[TransportKind, int] = {
    TransportKind.CLOUD_HTTP: 10,
    TransportKind.CLOUD_MQTT: 20,
    TransportKind.CENTRAL_MIPS: 30,
    TransportKind.XIAOMIHUB: 40,
    TransportKind.GATEWAY_ROOT: 50,
    TransportKind.MIIO_LAN: 60,
    TransportKind.ESPHOME_MESH: 70,
    TransportKind.BLE: 80,
}

DEFAULT_READONLY_SOURCES: frozenset[TransportKind] = frozenset({TransportKind.BLE})


def identity_rank(source: TransportKind | None) -> int:
    return IDENTITY_PRIORITY.get(source, _UNRANKED) if source is not None else _UNRANKED


def transport_rank(source: TransportKind | None) -> int:
    return DEFAULT_PRIORITY.get(source, _UNRANKED) if source is not None else _UNRANKED


def _norm_pdid(raw: Any) -> int:
    if isinstance(raw, bool) or not raw:
        return 0
    try:
        v = int(raw)
    except (TypeError, ValueError, OverflowError):
        return 0
    return v if v > 0 else 0


@dataclass(slots=True)
class DeviceIdentity:
    """Rank-protected device identity plane (never clobbered by lower-rank failovers)."""

    did: str
    name: str = ""
    model: str = ""
    urn: str = ""
    mac: str = ""
    room: str = ""
    home_id: str = ""
    field_rank: dict[str, int] = field(default_factory=dict)

    def _can_write(self, field_name: str, rank: int, current_is_empty: bool) -> bool:
        if current_is_empty:
            return True
        cur_rank = self.field_rank.get(field_name)
        return cur_rank is None or rank <= cur_rank

    def seed_urn_from_spec(self, urn: str) -> None:
        if urn and not self.urn:
            self.urn = urn

    def merge(
        self,
        info: DeviceInfo,
        new: DeviceInfo,
        source: TransportKind | None,
        *,
        is_placeholder_model_fn: Callable[[str | None], bool],
        is_placeholder_name_fn: Callable[[str | None, ...], bool],
    ) -> tuple[bool, bool]:
        """Merge identity fields into ``self`` and ``info``. Returns ``(changed, urn_replaced)``."""
        changed = False
        urn_replaced = False
        rank = identity_rank(source)

        v_model = new.model
        if v_model:
            cur_empty = is_placeholder_model_fn(self.model or info.model)
            new_placeholder = is_placeholder_model_fn(v_model)
            if not (new_placeholder and not cur_empty) and self._can_write("model", rank, cur_empty):
                interned_m = sys.intern(v_model) if type(v_model) is str else v_model
                if info.model != interned_m:
                    info.model = interned_m
                    changed = True
                self.model = interned_m
                self.field_rank["model"] = rank
            elif not self.model and info.model:
                self.model = info.model

        v_name = new.name
        if v_name:
            cur_empty = is_placeholder_name_fn(self.name or info.name, did=self.did, model=self.model or info.model)
            new_placeholder = is_placeholder_name_fn(v_name, did=self.did, model=v_model)
            if not (new_placeholder and not cur_empty) and self._can_write("name", rank, cur_empty):
                if info.name != v_name:
                    info.name = v_name
                    changed = True
                self.name = v_name
                self.field_rank["name"] = rank
            elif not self.name and info.name:
                self.name = info.name

        extra_urn = new.extra.get("urn") if new.extra else None
        v_urn = new.urn or (extra_urn.strip() if isinstance(extra_urn, str) and extra_urn.strip() else "")
        if v_urn:
            cur_urn = self.urn or info.urn
            if self._can_write("urn", rank, not cur_urn):
                interned_u = sys.intern(v_urn) if type(v_urn) is str else v_urn
                if info.urn != interned_u:
                    if info.urn:
                        urn_replaced = True
                    info.urn = interned_u
                    changed = True
                self.urn = interned_u
                self.field_rank["urn"] = rank

        v_mac = new.mac
        if v_mac and self._can_write("mac", rank, not (self.mac or info.mac)):
            if info.mac != v_mac:
                info.mac = v_mac
                changed = True
            self.mac = v_mac
            self.field_rank["mac"] = rank

        if new.extra:
            if "room" in new.extra:
                v_room = str(new.extra.get("room") or "").strip()
                cur_room = self.room or str(info.extra.get("room") or "").strip()
                if v_room and self._can_write("room", rank, not cur_room):
                    if info.extra.get("room") != v_room:
                        info.extra["room"] = v_room
                        changed = True
                    self.room = v_room
                    self.field_rank["room"] = rank
            if "home_id" in new.extra:
                v_home = str(new.extra.get("home_id") or "").strip()
                cur_home = self.home_id or str(info.extra.get("home_id") or "").strip()
                if v_home and self._can_write("home_id", rank, not cur_home):
                    if info.extra.get("home_id") != v_home:
                        info.extra["home_id"] = v_home
                        changed = True
                    self.home_id = v_home
                    self.field_rank["home_id"] = rank

        return changed, urn_replaced


@dataclass(slots=True)
class DeviceCapabilities:
    """Non-destructive capability plane aggregated across transports."""

    protocol: str = ""
    protocols: set[str] = field(default_factory=set)
    pdid: int = 0
    urn: str = ""
    spec_loaded: bool = False
    per_source: dict[TransportKind, dict[str, Any]] = field(default_factory=dict)

    def merge(self, info: DeviceInfo, new: DeviceInfo, source: TransportKind | None) -> bool:
        changed = False
        v_proto = (new.protocol or "").strip().lower()
        if v_proto:
            self.protocols.add(v_proto)
            cur_proto = (self.protocol or info.protocol or "").strip().lower()
            should_set = (
                not cur_proto
                or (cur_proto == "ble" and v_proto != "ble")
                or (v_proto == "mesh" and cur_proto != "mesh")
            )
            if should_set and v_proto != cur_proto:
                interned_p = sys.intern(v_proto) if type(v_proto) is str else v_proto
                self.protocol = interned_p
                if info.protocol != interned_p:
                    info.protocol = interned_p
                    changed = True
            elif not self.protocol and cur_proto:
                self.protocol = cur_proto

        if info.urn and not self.urn:
            self.urn = info.urn
        pdid = _norm_pdid(new.extra.get("pdid")) if new.extra else 0
        if pdid and not self.pdid:
            self.pdid = pdid
        if source is not None:
            snap: dict[str, Any] = {}
            if v_proto:
                snap["protocol"] = v_proto
            if new.model:
                snap["model"] = new.model
            if new.urn:
                snap["urn"] = new.urn
            if pdid:
                snap["pdid"] = pdid
            if snap:
                prev_snap = self.per_source.get(source)
                if prev_snap is None:
                    self.per_source[source] = snap
                else:
                    prev_snap.update(snap)
        return changed


@dataclass(slots=True)
class DeviceAvailability:
    """Ephemeral per-source online/offline state plane."""

    by_source: dict[Any, bool] = field(default_factory=dict)
    online: bool | None = None
    last_seen: float = field(default_factory=time.monotonic)
    last_online_at: float = 0.0
    last_offline_at: float = 0.0
    source_last_seen: dict[TransportKind, float] = field(default_factory=dict)
    alive: bool | None = None
    reachable: bool | None = None
    controllable: bool | None = None
    fresh: bool | None = None

    def touch(self, source: TransportKind | None, now: float) -> None:
        self.last_seen = now
        if source is not None:
            self.source_last_seen[source] = now

    def update_dimensions(
        self,
        *,
        alive: bool | None = None,
        reachable: bool | None = None,
        controllable: bool | None = None,
        fresh: bool | None = None,
    ) -> None:
        if alive is not None:
            self.alive = bool(alive)
        if reachable is not None:
            self.reachable = bool(reachable)
        if controllable is not None:
            self.controllable = bool(controllable)
        if fresh is not None:
            self.fresh = bool(fresh)

    def set_merged_online(self, merged: bool, now: float) -> None:
        self.online = merged
        self.last_seen = now
        if merged:
            self.last_online_at = now
            self.alive = True
            self.reachable = True
            self.fresh = True
        else:
            self.last_offline_at = now
            self.alive = False
            self.reachable = False
            self.controllable = False
            self.fresh = False


@dataclass(slots=True)
class DeviceControlAuthority:
    """Routing & control authority plane: primary/backup role & writable source tracking."""

    transport_rank: dict[str, int] = field(default_factory=dict)
    writable_sources: set[TransportKind] = field(default_factory=set)
    readonly_sources: set[TransportKind] = field(default_factory=set)
    primary_source: TransportKind | None = None
    backup_sources: tuple[TransportKind, ...] = ()
    role_by_source: dict[TransportKind, str] = field(default_factory=dict)

    def merge_transport_fields(
        self,
        info: DeviceInfo,
        new: DeviceInfo,
        source: TransportKind | None,
    ) -> tuple[bool, bool]:
        """Merge ip/token/parent_did using control transport priority. Returns ``(changed, parent_changed)``."""
        changed = False
        parent_changed = False
        rank = transport_rank(source)
        fr = self.transport_rank

        v_ip = new.ip
        if v_ip:
            cur_rank = fr.get("ip")
            if info.ip is None or cur_rank is None or rank <= cur_rank:
                if info.ip != v_ip:
                    info.ip = v_ip
                    changed = True
                fr["ip"] = rank

        v_tok = new.token
        if v_tok:
            cur_rank = fr.get("token")
            if info.token is None or cur_rank is None or rank <= cur_rank:
                if info.token != v_tok:
                    info.token = v_tok
                    changed = True
                fr["token"] = rank

        v_par = new.parent_did
        if v_par:
            cur_rank = fr.get("parent_did")
            if info.parent_did is None or cur_rank is None or rank <= cur_rank:
                if info.parent_did != v_par:
                    info.parent_did = v_par
                    parent_changed = True
                    changed = True
                fr["parent_did"] = rank

        return changed, parent_changed

    def update_source(
        self,
        source: TransportKind | None,
        *,
        writable: bool | None = None,
        availability: Mapping[Any, bool] | None = None,
    ) -> None:
        if source is not None:
            if writable is None:
                is_writable = source not in DEFAULT_READONLY_SOURCES
            else:
                is_writable = bool(writable)
            if is_writable:
                self.writable_sources.add(source)
                self.readonly_sources.discard(source)
            else:
                # Passive/observer sighting must never revoke an existing writable source.
                if source not in self.writable_sources:
                    self.readonly_sources.add(source)
        self.recompute_roles(availability)

    def _source_online(self, src: TransportKind, availability: Mapping[Any, bool] | None) -> bool | None:
        if not availability:
            return None
        matched = False
        for k, val in availability.items():
            k_src = k[0] if isinstance(k, tuple) else k
            if k_src is src:
                if val is True:
                    return True
                matched = True
        return False if matched else None

    def recompute_roles(self, availability: Mapping[Any, bool] | None = None) -> None:
        ordered_w = sorted(self.writable_sources, key=transport_rank)
        src_online: dict[Any, bool] = {}
        if availability and ordered_w:
            for k, val in availability.items():
                k_src = k[0] if isinstance(k, tuple) else k
                if val is True:
                    src_online[k_src] = True
                elif k_src not in src_online:
                    src_online[k_src] = False
        online_w = [s for s in ordered_w if src_online.get(s) is True]
        if online_w:
            primary = online_w[0]
        else:
            not_offline_w = [s for s in ordered_w if src_online.get(s) is not False]
            primary = not_offline_w[0] if not_offline_w else (ordered_w[0] if ordered_w else None)
        self.primary_source = primary
        self.backup_sources = tuple(s for s in ordered_w if s is not primary)
        roles: dict[TransportKind, str] = {}
        for s in ordered_w:
            roles[s] = "primary" if s is primary else "backup"
        for s in self.readonly_sources:
            if s not in roles:
                roles[s] = "observer"
        self.role_by_source = roles


__all__ = [
    "DEFAULT_READONLY_SOURCES",
    "IDENTITY_PRIORITY",
    "DeviceAvailability",
    "DeviceCapabilities",
    "DeviceControlAuthority",
    "DeviceIdentity",
    "identity_rank",
    "transport_rank",
]
