"""BLE Mesh factory-reset self-healing engine for accidentally reset switches & relays."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field
import inspect
import ipaddress
import json
import logging
import re
import time
from typing import Any

from .. import _util
from ..const import MESH_GATEWAY_MODEL_TOKENS
from .proximity_room import is_ble_or_mesh_device

_LOG = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_GATEWAY_MODEL_TOKENS = MESH_GATEWAY_MODEL_TOKENS
_FLEX_ENABLED_VAL_RE = re.compile(r"^(?:on|open|enable|enabled|1|true)$", re.I)
_DEFAULT_POWER_PROP_RE = re.compile(r"^(?:default|default[-_]?power[-_]?on[-_]?state)$")
_NEG_CACHE_TTL_S = 3600.0
_MAC_COOLDOWN_S = 60.0
_SNAP_STR_FIELDS = (
    "old_did", "mac", "model", "name", "room", "home", "old_token", "old_bindkey", "old_mesh_key_fp",
)

RpcSender = Callable[[str, str, str, dict[str, Any], float], Awaitable[dict[str, Any]]]


def _did_prefixes(did: str) -> tuple[str, ...]:
    return tuple(f"{did}{s}" for s in "_:-.")


def _ha_registries(hass: Any) -> tuple[Any, Any, Any, Any]:
    if hass is None:
        return None, None, None, None
    with contextlib.suppress(Exception):
        from homeassistant.helpers import (
            area_registry as ar,
            device_registry as dr,
            entity_registry as er,
        )

        return dr.async_get(hass), ar.async_get(hass), er.async_get(hass), er
    return None, None, None, None


@dataclass(slots=True)
class KnownDeviceSnapshot:
    """Captured identity and configuration for a known BLE/Mesh device."""

    old_did: str
    mac: str
    model: str
    name: str
    room: str
    home: str
    had_flex_on: bool = False
    had_user_name: bool = False
    power_on_prop: tuple[int, int, Any] | None = None
    entity_map: dict[tuple[str, str], str] = field(default_factory=dict)
    old_token: str = ""
    old_bindkey: str = ""
    old_mesh_key_fp: str = ""
    detected_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            **{f: getattr(self, f) for f in (*_SNAP_STR_FIELDS, "had_flex_on", "had_user_name", "detected_ts")},
            "power_on_prop": list(self.power_on_prop) if self.power_on_prop is not None else None,
            "entity_map": [[d, s, eid] for (d, s), eid in self.entity_map.items()],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> KnownDeviceSnapshot:
        pop_raw = raw.get("power_on_prop")
        pop = (int(pop_raw[0]), int(pop_raw[1]), pop_raw[2]) if isinstance(pop_raw, (list, tuple)) and len(pop_raw) == 3 else None
        emap = {
            (str(r[0]), str(r[1])): str(r[2])
            for r in (raw.get("entity_map") or ())
            if isinstance(r, (list, tuple)) and len(r) == 3
        }
        s = {k: str(raw.get(k) or "") for k in _SNAP_STR_FIELDS}
        s["mac"] = _util.norm_mac_colon(s["mac"]) or s["mac"]
        return cls(
            **s,
            had_flex_on=bool(raw.get("had_flex_on")),
            had_user_name=bool(raw.get("had_user_name")),
            power_on_prop=pop,
            entity_map=emap,
            detected_ts=float(raw.get("detected_ts") or 0.0),
        )


def _cred_snapshot(acct: Any, did: str, info: Any = None) -> tuple[str, str, str]:
    tok = str(getattr(info, "token", "") or "")
    bk = mesh_fp = ""
    if acct is not None:
        data = acct.data if isinstance(getattr(acct, "data", None), Mapping) else {}
        if not tok:
            for row in data.get("devices") or ():
                if isinstance(row, Mapping) and str(row.get("did") or "") == did:
                    tok = str(row.get("token") or "")
                    break
        bks = acct.ble_bindkeys() if callable(getattr(acct, "ble_bindkeys", None)) else (data.get("bindkeys") or {})
        if isinstance(bks, Mapping):
            bk = str(bks.get(did) or "")
        mks = acct.ble_mesh_keys() if callable(getattr(acct, "ble_mesh_keys", None)) else (data.get("ble_mesh_keys") or {})
        mk = mks.get(did) if isinstance(mks, Mapping) else None
        if isinstance(mk, Mapping) and mk:
            mesh_fp = json.dumps(mk, sort_keys=True, ensure_ascii=False)
    return tok, bk, mesh_fp


@dataclass(slots=True)
class GatewayScanHit:
    """One unprovisioned device sighting reported by a Xiaomi BLE Mesh gateway."""

    gw_did: str
    gw_name: str
    gw_ip: str
    gw_token: str
    scan_did: str
    pdid: int
    raw_mac: str
    norm_mac: str
    rssi: int


def _valid_ipv4(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return ""
    return s if isinstance(addr, ipaddress.IPv4Address) and addr.is_private else ""


def _valid_token(raw: Any) -> str:
    s = str(raw or "").strip()
    return s if _TOKEN_RE.fullmatch(s) else ""


def _looks_like_mesh_gateway(model: str) -> bool:
    ml = str(model or "").lower()
    return any(tok in ml for tok in _GATEWAY_MODEL_TOKENS)


def _send_miio_rpc_sync(
    ip: str, token: str, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any]:
    from unihome.transports.gateway_root.root import _send_miio_udp_sync

    raw_params = json.dumps(params, ensure_ascii=False)
    last_err = ""
    for attempt in range(2):
        res = _send_miio_udp_sync(ip, token, method, raw_params, timeout)
        if res.exit_code == 0 and res.stdout:
            try:
                body = json.loads(res.stdout)
                if isinstance(body, dict):
                    return body
            except ValueError:
                pass
        last_err = res.stderr or f"exit={res.exit_code}"
        if attempt == 0 and ("timed out" in last_err.lower() or "timeout" in last_err.lower()):
            time.sleep(0.12)
            continue
        break
    return {"error": {"code": -1, "message": last_err or "miio rpc failed"}}


async def _default_rpc_sender(
    ip: str, token: str, method: str, params: dict[str, Any], timeout: float
) -> dict[str, Any]:
    return await asyncio.to_thread(_send_miio_rpc_sync, ip, token, method, params, timeout)


def _is_unsupported_rpc_error(reply: Mapping[str, Any]) -> bool:
    err = reply.get("error")
    if not isinstance(err, Mapping):
        if isinstance(err, str):
            low = err.lower()
            return "-32601" in low or "method not found" in low or "not support" in low
        return False
    code = err.get("code")
    msg = str(err.get("message") or "").lower()
    return code in (-32601, -4001) or "method not found" in msg or "not support" in msg


def _is_flex_currently_on(cur: Any) -> bool:
    if cur is None or isinstance(cur, bool):
        return bool(cur)
    if isinstance(cur, (int, float)):
        return cur == 1
    return bool(_FLEX_ENABLED_VAL_RE.match(str(cur).strip()))


def _find_default_power_prop(spec: Any, cur_val_fn: Callable[[int, int], Any]) -> tuple[int, int, Any] | None:
    if spec is None:
        return None
    for svc in (getattr(spec, "services", None) or {}).values():
        for p in (getattr(svc, "properties", None) or {}).values():
            if not getattr(p, "writable", False):
                continue
            p_norm = str(getattr(p, "name", "") or "").replace("_", "-").lower()
            if not _DEFAULT_POWER_PROP_RE.match(p_norm):
                continue
            siid = int(getattr(p, "siid", getattr(svc, "siid", 0)))
            piid = int(getattr(p, "piid", 0))
            val = cur_val_fn(siid, piid)
            if val is not None:
                return (siid, piid, val)
    return None


class MeshResetSelfHealer:
    """Detects factory-reset BLE Mesh devices and restores them into Xiaomi Cloud & HA."""

    __slots__ = (
        "runtime",
        "_rpc_fn",
        "_poll_delays",
        "_rescan_delay_s",
        "_config_retry_delay_s",
        "_lock",
        "_neg_cache",
        "_mac_cooldown",
        "_history",
        "_snapshots",
        "_pending_reset_macs",
        "_known_macs_fp",
        "_known_macs_cache",
        "_store",
        "_store_loaded",
        "_require_live_read",
        "_last_pending_sync_ts",
    )

    def __init__(
        self,
        runtime: Any,
        *,
        rpc_fn: RpcSender | None = None,
        poll_delays: tuple[float, ...] = (5.0, 6.0, 7.0, 8.0),
        rescan_delay_s: float = 2.0,
        config_retry_delay_s: float = 2.0,
        store: Any | None = None,
        require_live_read: bool = True,
    ) -> None:
        self.runtime = runtime
        self._rpc_fn: RpcSender = rpc_fn or _default_rpc_sender
        self._poll_delays = tuple(float(x) for x in poll_delays)
        self._rescan_delay_s = float(rescan_delay_s)
        self._config_retry_delay_s = float(config_retry_delay_s)
        self._lock = asyncio.Lock()
        self._neg_cache: dict[str, float] = {}
        self._mac_cooldown: dict[str, float] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=20)
        self._snapshots: dict[str, KnownDeviceSnapshot] = {}
        self._pending_reset_macs: dict[str, dict[str, Any]] = {}
        self._known_macs_fp: Any = None
        self._known_macs_cache: frozenset[str] | None = None
        self._store = store
        self._store_loaded = False
        self._require_live_read = bool(require_live_read)
        self._last_pending_sync_ts: float = -999.0

    def _get_store(self) -> Any | None:
        if self._store is not None:
            return self._store
        hass = getattr(self.runtime, "hass", None)
        if hass is None:
            return None
        entry_id = str(getattr(getattr(self.runtime, "entry", None), "entry_id", "") or "default")
        with contextlib.suppress(Exception):
            from homeassistant.helpers.storage import Store

            self._store = Store(hass, 1, f"unihome.{entry_id}.mesh_self_heal")
            return self._store
        return None

    async def async_load(self) -> None:
        """Load persisted self-heal snapshots, pending tasks, and history from HA Store."""
        if self._store_loaded:
            return
        self._store_loaded = True
        st = self._get_store()
        if st is None:
            return
        raw: Any = None
        with contextlib.suppress(Exception):
            raw = await st.async_load()
        if not isinstance(raw, Mapping):
            return
        for mac_k, sraw in (raw.get("snapshots") or {}).items():
            if not isinstance(sraw, Mapping):
                continue
            mac = _util.norm_mac_colon(str(mac_k or sraw.get("mac") or ""))
            if mac and mac not in self._snapshots:
                snap = KnownDeviceSnapshot.from_dict(sraw)
                snap.mac = mac
                self._snapshots[mac] = snap
        for mac_k, praw in (raw.get("pending") or {}).items():
            mac = _util.norm_mac_colon(str(mac_k or ""))
            if not mac or mac in self._pending_reset_macs:
                continue
            if isinstance(praw, Mapping):
                self._pending_reset_macs[mac] = {
                    "ts": float(praw.get("ts") or 0.0),
                    "stage": str(praw.get("stage") or "detected"),
                    "target_did": str(praw.get("target_did") or ""),
                    "last_error": str(praw.get("last_error") or ""),
                }
            elif isinstance(praw, (int, float)):
                self._pending_reset_macs[mac] = {"ts": float(praw), "stage": "detected", "target_did": "", "last_error": ""}
        if not self._history and isinstance(raw.get("history"), list):
            for h in raw["history"]:
                if isinstance(h, Mapping):
                    self._history.append(dict(h))
        for mac in list(self._pending_reset_macs):
            if (snap := self._snapshots.get(mac)) is not None and snap.old_did:
                self._sync_mesh_reset_state(snap.old_did, True)

    async def async_save(self) -> None:
        """Persist active pending resets, frozen snapshots, and recovery history."""
        st = self._get_store()
        if st is None:
            return
        payload = {
            "pending": {m: dict(v) for m, v in self._pending_reset_macs.items()},
            "snapshots": {
                m: s.to_dict()
                for m, s in self._snapshots.items()
                if m in self._pending_reset_macs
            },
            "history": list(self._history),
        }
        with contextlib.suppress(Exception):
            await st.async_save(payload)

    def _schedule_save(self) -> None:
        if self._get_store() is None:
            return
        spawn = getattr(self.runtime, "_spawn", None)
        if callable(spawn):
            with contextlib.suppress(Exception):
                spawn(self.async_save())

    def _drop_mac(self, mac: str) -> bool:
        snap = self._snapshots.pop(mac, None)
        self._neg_cache.pop(mac, None)
        self._mac_cooldown.pop(mac, None)
        was_pending = self._pending_reset_macs.pop(mac, None) is not None
        if was_pending and snap is not None and snap.old_did:
            self._sync_mesh_reset_state(snap.old_did, False)
        return was_pending

    def is_pending_reset_did(self, did: str) -> bool:
        """Return True when *did* belongs to a device currently pending factory-reset recovery."""
        if not did:
            return False
        for mac, st in self._pending_reset_macs.items():
            if isinstance(st, Mapping) and st.get("stage") == "live_verified":
                continue
            snap = self._snapshots.get(mac)
            if snap is not None and snap.old_did == did:
                return True
        return False

    def _sync_mesh_reset_state(self, did: str, is_reset: bool, *, notify: bool = True) -> None:
        if not did:
            return
        stack = getattr(self.runtime, "stack", None)
        transports = getattr(stack, "transports", None) or getattr(getattr(stack, "router", None), "transports", None) or ()
        fn_name = "mark_device_reset" if is_reset else "clear_device_reset"
        for tr in transports:
            if callable(fn := getattr(tr, fn_name, None)):
                with contextlib.suppress(Exception):
                    fn(did)
        if notify and callable(notify_fn := getattr(self.runtime, "_notify", None)):
            with contextlib.suppress(Exception):
                notify_fn(did, "avail", None)

    def forget_device(self, *, did: str = "", mac: str = "") -> None:
        """Drop stale self-heal snapshots when a device is removed or excluded by the user."""
        changed = False
        if mac and (norm := _util.norm_mac_colon(mac)):
            changed |= self._drop_mac(norm)
        if did:
            for k in [k for k, snap in self._snapshots.items() if snap.old_did == did]:
                changed |= self._drop_mac(k)
        self._known_macs_fp = self._known_macs_cache = None
        if changed:
            self._schedule_save()

    def note_reset_detected(self, mac: str) -> KnownDeviceSnapshot | None:
        """Freeze pre-reset config for a known BLE/Mesh MAC as soon as a reset beacon arrives."""
        norm = _util.norm_mac_colon(mac)
        if not norm or not self.is_known_mac(norm):
            return None
        if norm in self._pending_reset_macs and norm in self._snapshots:
            return self._snapshots.get(norm)
        snaps = self.refresh_known_snapshots()
        now = time.time()
        snap = snaps.get(norm)
        if snap is not None and not snap.detected_ts:
            snap.detected_ts = now
        added_pending = norm not in self._pending_reset_macs
        if added_pending:
            self._pending_reset_macs[norm] = {"ts": now, "stage": "detected", "target_did": "", "last_error": ""}
            self._schedule_save()
        if snap is not None and snap.old_did:
            self._sync_mesh_reset_state(snap.old_did, True)
        if added_pending:
            if callable(stop_wd := getattr(self.runtime, "stop_ble_mesh_self_heal_watchdog", None)) and callable(
                start_wd := getattr(self.runtime, "start_ble_mesh_self_heal_watchdog", None)
            ):
                with contextlib.suppress(Exception):
                    stop_wd()
                    start_wd()
            self._push_devices()
        return snap

    def _pending_manual_rows(self, exclude_macs: set[str] | frozenset[str] = frozenset()) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for mac, state in list(self._pending_reset_macs.items()):
            if mac in exclude_macs:
                continue
            snap = self._snapshots.get(mac)
            stage = state.get("stage", "detected") if isinstance(state, Mapping) else "detected"
            ts_val = state.get("ts", 0.0) if isinstance(state, Mapping) else float(state or 0.0)
            out.append({
                "mac": mac,
                "did": snap.old_did if snap is not None else "",
                "name": snap.name if snap is not None else mac,
                "room": snap.room if snap is not None else "",
                "model": snap.model if snap is not None else "",
                "stage": stage,
                "detected_ts": int(ts_val or 0),
                "reason": "mesh_v1_manual_rebind",
            })
        return out

    def _has_target_join_evidence(
        self,
        snap: KnownDeviceSnapshot,
        candidate_did: str,
        candidate_info: Any,
        added_dids: Iterable[str] = (),
        updated_key_dids: Iterable[str] = (),
    ) -> bool:
        if not candidate_did:
            return False
        added_set = {str(d) for d in added_dids if d}
        updated_set = {str(d) for d in updated_key_dids if d}
        if candidate_did != snap.old_did or candidate_did in added_set or candidate_did in updated_set:
            return True
        acct = getattr(self.runtime, "account", None)
        new_tok, new_bk, new_mesh_fp = _cred_snapshot(acct, candidate_did, candidate_info)
        return (
            bool(snap.old_token and new_tok and new_tok != snap.old_token)
            or bool(snap.old_bindkey and new_bk and new_bk != snap.old_bindkey)
            or bool(snap.old_mesh_key_fp and new_mesh_fp and new_mesh_fp != snap.old_mesh_key_fp)
        )

    def _iter_known_objs(self) -> list[Any]:
        rt = self.runtime
        out: list[Any] = list(getattr(getattr(rt, "hub", None), "devices", {}).values())
        acct = getattr(rt, "account", None)
        if acct is not None and callable(getattr(acct, "devices", None)):
            seen = {str(getattr(d, "did", "")) for d in out}
            out.extend(d for d in (acct.devices() or ()) if str(getattr(d, "did", "")) not in seen)
        return out

    async def _complete_restore(
        self, snap: KnownDeviceSnapshot, restored_did: str, restored_info: Any | None, gateway: str
    ) -> dict[str, Any] | None:
        self._set_pending_state(snap.mac, stage="rebound", target_did=restored_did)
        await self.async_save()
        if not await self._restore_runtime_and_ha(snap, restored_did, restored_info):
            return None
        flex_ok = await self._restore_switch_settings(snap, restored_did)
        self._pending_reset_macs.pop(snap.mac, None)
        if restored_did != snap.old_did:
            self._snapshots.pop(snap.mac, None)
        self._sync_mesh_reset_state(restored_did, False)
        if snap.old_did and snap.old_did != restored_did:
            self._sync_mesh_reset_state(snap.old_did, False)
        entry = {
            "ts": int(time.time()),
            "mac": snap.mac,
            "old_did": snap.old_did,
            "did": restored_did,
            "name": snap.name,
            "room": snap.room,
            "gateway": gateway,
            "flex_restored": flex_ok,
            "ok": True,
        }
        self._history.append(entry)
        await self.async_save()
        return entry

    async def async_restore_rebound_devices(
        self, *, added_dids: Iterable[str] = (), updated_keys: int = 0, updated_key_dids: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        """Restore HA/cloud state for any pending reset Mesh 1.0 device re-added via Mi Home App."""
        _ = updated_keys  # Only per-DID evidence counts; ignore global key counters.
        await self.async_load()
        if not self._pending_reset_macs or getattr(self.runtime, "_stopped", False):
            return []
        by_mac: dict[str, tuple[str, Any]] = {}
        for info in self._iter_known_objs():
            nmac = _util.norm_mac_colon(getattr(info, "mac", "") or "")
            if nmac:
                by_mac[nmac] = (str(getattr(info, "did", "") or ""), info)
        restored: list[dict[str, Any]] = []
        for mac in list(self._pending_reset_macs):
            snap, hit = self._snapshots.get(mac), by_mac.get(mac)
            if snap is None or hit is None:
                continue
            restored_did, restored_info = hit
            if not self._has_target_join_evidence(snap, restored_did, restored_info, added_dids, updated_key_dids):
                continue
            entry = await self._complete_restore(snap, restored_did, restored_info, "mi_home_app")
            if entry is not None:
                restored.append(entry)
        if restored:
            self._push_devices()
        return restored

    def _push_devices(self) -> None:
        rt = self.runtime
        if not getattr(rt, "_stopped", False) and callable(getattr(rt, "panel_push", None)):
            with contextlib.suppress(Exception):
                rt.panel_push("devices", rt.devices_payload())

    async def _ensure_spec(self, did: str) -> Any:
        hub = self.runtime.hub
        spec = hub.spec_for(did) if hasattr(hub, "spec_for") else None
        if spec is None and hasattr(hub, "ensure_spec"):
            with contextlib.suppress(Exception):
                spec = await hub.ensure_spec(did)
        return spec

    def known_ble_macs(self) -> frozenset[str]:
        """Return cached colon-normalized MACs for known BLE/Mesh devices."""
        rt = self.runtime
        hub_devs = getattr(getattr(rt, "hub", None), "devices", None)
        acct = getattr(rt, "account", None)
        acct_data = getattr(acct, "data", None) if acct is not None else None
        raw_devs = acct_data.get("devices") if isinstance(acct_data, Mapping) else None

        use_raw = bool(raw_devs)
        hub_fp = (
            (id(hub_devs), len(hub_devs), next(reversed(hub_devs), None) if hub_devs else None)
            if isinstance(hub_devs, Mapping)
            else None
        )
        if use_raw:
            first_did = raw_devs[0].get("did") if isinstance(raw_devs[0], Mapping) else None
            last_did = raw_devs[-1].get("did") if isinstance(raw_devs[-1], Mapping) else None
            fp = (hub_fp, (id(raw_devs), len(raw_devs), first_did, last_did))
            if self._known_macs_fp == fp and self._known_macs_cache is not None:
                return self._known_macs_cache
        else:
            fp = None

        macs: set[str] = set()

        def _add_objs(objs: Iterable[Any]) -> None:
            for info in objs:
                if is_ble_or_mesh_device(info):
                    if mac := _util.norm_mac_colon(getattr(info, "mac", "") or ""):
                        macs.add(mac)

        if isinstance(hub_devs, Mapping):
            _add_objs(hub_devs.values())
        if use_raw:
            for row in raw_devs:
                if not isinstance(row, Mapping):
                    continue
                did = str(row.get("did") or "")
                proto = str(row.get("protocol") or "").strip().lower()
                if not did or did.startswith("group.") or proto == "mesh_group":
                    continue
                m = str(row.get("model") or "").lower()
                u = str(row.get("urn") or "").lower()
                if not (did.startswith("blt.") or proto in ("ble", "bt", "mesh", "ble_mesh") or ".ble." in m or ".mesh." in m or ":ble" in u or ":mesh" in u):
                    continue
                if mac := _util.norm_mac_colon(str(row.get("mac") or "")):
                    macs.add(mac)
        elif acct is not None and callable(getattr(acct, "devices", None)):
            _add_objs(acct.devices() or ())

        res = frozenset(macs)
        if fp is not None:
            self._known_macs_fp = fp
            self._known_macs_cache = res
        else:
            self._known_macs_fp = None
            self._known_macs_cache = None
        return res

    def is_known_mac(self, norm_mac: str) -> bool:
        """Return True when *norm_mac* matches a known BLE/Mesh device."""
        if not norm_mac:
            return False
        macs = self.known_ble_macs()
        if norm_mac in macs or norm_mac in self._snapshots:
            return True
        canon = _util.norm_mac_colon(norm_mac)
        return bool(canon) and (canon in macs or canon in self._snapshots)

    def history_list(self) -> list[dict[str, Any]]:
        """Return recent self-heal recovery records (newest first)."""
        return list(reversed(self._history))

    def _entity_suffix(self, ent_entry: Any, did: str) -> str:
        uid = str(getattr(ent_entry, "unique_id", "") or "")
        for prefix in _did_prefixes(did):
            if uid.startswith(prefix):
                return uid[len(prefix):]
        return uid or str(getattr(ent_entry, "entity_id", "") or "")

    def refresh_known_snapshots(self) -> dict[str, KnownDeviceSnapshot]:
        """Snapshot all known BLE/Mesh devices keyed by normalized MAC address."""
        from ..runtime import find_switch_flex_prop, room_of

        rt = self.runtime
        dev_reg, area_reg, ent_reg, er_mod = _ha_registries(getattr(rt, "hass", None))
        snaps: dict[str, KnownDeviceSnapshot] = dict(self._snapshots)
        candidates = self._iter_known_objs()
        acct = getattr(rt, "account", None)

        auto_flex = bool(rt.option("auto_enable_switch_flex_mode", False)) if callable(getattr(rt, "option", None)) else False
        lookup_ha_dev = getattr(rt, "_lookup_ha_device", None)

        for info in candidates:
            if not is_ble_or_mesh_device(info):
                continue
            did = str(getattr(info, "did", "") or "")
            mac = _util.norm_mac_colon(getattr(info, "mac", "") or "")
            if not mac:
                continue
            model = str(getattr(info, "model", "") or "")
            name = str(getattr(info, "name", "") or did).strip() or did
            extra = getattr(info, "extra", None)
            home = str(extra.get("home") or "") if isinstance(extra, Mapping) else ""
            room = room_of(info) or ""

            had_user_name = False
            entity_map: dict[tuple[str, str], str] = {}
            if dev_reg is not None and callable(lookup_ha_dev):
                ha_dev = lookup_ha_dev(dev_reg, did)
                if ha_dev is not None:
                    if getattr(ha_dev, "name_by_user", None):
                        user_name = str(ha_dev.name_by_user).strip()
                        if user_name:
                            name = user_name
                            had_user_name = True
                    if area_reg is not None and getattr(ha_dev, "area_id", None):
                        area = area_reg.async_get_area(ha_dev.area_id)
                        if area is not None and getattr(area, "name", None):
                            room = str(area.name).strip() or room
                    if ent_reg is not None and er_mod is not None:
                        with contextlib.suppress(Exception):
                            for e in er_mod.async_entries_for_device(ent_reg, ha_dev.id, include_disabled_entities=True):
                                entity_map[(str(e.domain), self._entity_suffix(e, did))] = str(e.entity_id)

            spec = rt.hub.spec_for(did) if hasattr(rt.hub, "spec_for") else None
            val_fn = getattr(rt, "value", None)
            had_flex_on = auto_flex
            flex_hit = find_switch_flex_prop(spec, model)
            if flex_hit is not None and callable(val_fn):
                cur_flex = val_fn(did, flex_hit[0], flex_hit[1])
                if cur_flex is not None:
                    had_flex_on = _is_flex_currently_on(cur_flex) or auto_flex
            power_prop = _find_default_power_prop(
                spec,
                (lambda s, p, _fn=val_fn, _d=did: _fn(_d, s, p))
                if callable(val_fn)
                else (lambda _s, _p: None),
            )
            prev = snaps.get(mac)
            old_tok, old_bk, old_mesh_fp = _cred_snapshot(acct, did, info)
            if mac in self._pending_reset_macs and prev is not None:
                if not prev.old_token and old_tok:
                    prev.old_token = old_tok
                if not prev.old_bindkey and old_bk:
                    prev.old_bindkey = old_bk
                if not prev.old_mesh_key_fp and old_mesh_fp:
                    prev.old_mesh_key_fp = old_mesh_fp
                if not prev.entity_map and entity_map:
                    prev.entity_map = entity_map
                continue
            if prev is not None and prev.old_did == did:
                had_flex_on = had_flex_on or prev.had_flex_on
                had_user_name = had_user_name or prev.had_user_name
                power_prop = power_prop or prev.power_on_prop
                if not room and prev.room:
                    room = prev.room
                if not entity_map and prev.entity_map:
                    entity_map = prev.entity_map
                old_tok = old_tok or prev.old_token
                old_bk = old_bk or prev.old_bindkey
                old_mesh_fp = old_mesh_fp or prev.old_mesh_key_fp
            snaps[mac] = KnownDeviceSnapshot(
                old_did=did,
                mac=mac,
                model=model,
                name=name,
                room=room,
                home=home,
                had_flex_on=had_flex_on,
                had_user_name=had_user_name,
                power_on_prop=power_prop,
                entity_map=entity_map,
                old_token=old_tok,
                old_bindkey=old_bk,
                old_mesh_key_fp=old_mesh_fp,
                detected_ts=prev.detected_ts if prev is not None else 0.0,
            )
        self._snapshots = snaps
        return snaps

    def _candidate_gateways(self) -> list[tuple[str, str, str, str]]:
        """Return ``[(did, name, ip, token), ...]`` for online Xiaomi BLE Mesh gateways."""
        rt = self.runtime
        now = time.monotonic()
        if self._neg_cache:
            for expired_did in [k for k, until in self._neg_cache.items() if until <= now]:
                self._neg_cache.pop(expired_did, None)
        by_did: dict[str, tuple[str, str, str, str]] = {}

        def _consider(raw_obj: Any) -> None:
            g = raw_obj.get if isinstance(raw_obj, Mapping) else (lambda k, d=None: getattr(raw_obj, k, d))
            did = str(g("did") or "")
            model = str(g("model") or "")
            if not did or did in by_did or not _looks_like_mesh_gateway(model) or self._neg_cache.get(did, 0.0) > now:
                return
            name = str(g("name") or did)
            ip = _valid_ipv4(g("localip") or g("ip"))
            token = _valid_token(g("token"))
            if ip and token:
                by_did[did] = (did, name, ip, token)

        for info in getattr(rt.hub, "devices", {}).values():
            _consider(info)
        acct = getattr(rt, "account", None)
        if acct is not None:
            acct_data = getattr(acct, "data", None)
            raw_devs = acct_data.get("devices") if isinstance(acct_data, Mapping) else None
            if raw_devs:
                for raw in raw_devs:
                    _consider(raw)
            elif callable(getattr(acct, "devices", None)):
                for info in acct.devices() or ():
                    _consider(info)
        return list(by_did.values())

    async def async_scan_gateways(self) -> dict[str, list[GatewayScanHit]]:
        """Poll ``miIO.miot_scan_device`` across LAN BLE Mesh gateways."""
        gateways = self._candidate_gateways()
        if not gateways:
            return {}
        sem = asyncio.Semaphore(4)
        hits_by_mac: dict[str, list[GatewayScanHit]] = {}

        async def _scan_one(did: str, name: str, ip: str, token: str) -> None:
            async with sem:
                reply = await self._rpc_fn(
                    ip,
                    token,
                    "miIO.miot_scan_device",
                    {"connect_type": 16, "rssi_threshold": -95, "time_offset": 180, "limit_num": 16},
                    1.6,
                )
            if _is_unsupported_rpc_error(reply):
                self._neg_cache[did] = time.monotonic() + _NEG_CACHE_TTL_S
                return
            rows = reply.get("result")
            if not isinstance(rows, list):
                return
            for r in rows:
                if not isinstance(r, Mapping):
                    continue
                raw_mac = str(r.get("mac") or "").strip()
                norm_mac = _util.norm_mac_colon(raw_mac)
                scan_did = str(r.get("did") or "").strip()
                pdid = int(r.get("pdid") or 0)
                if not norm_mac or not scan_did:
                    continue
                rssi = int(r.get("rssi") if r.get("rssi") is not None else -75)
                hits_by_mac.setdefault(norm_mac, []).append(
                    GatewayScanHit(
                        gw_did=did,
                        gw_name=name,
                        gw_ip=ip,
                        gw_token=token,
                        scan_did=scan_did,
                        pdid=pdid,
                        raw_mac=raw_mac,
                        norm_mac=norm_mac,
                        rssi=rssi,
                    )
                )

        await asyncio.gather(*(_scan_one(d, n, ip, tok) for d, n, ip, tok in gateways))
        for lst in hits_by_mac.values():
            lst.sort(key=lambda h: h.rssi, reverse=True)
        return hits_by_mac

    async def _provision_via_best_gateway(self, hits: list[GatewayScanHit]) -> GatewayScanHit | None:
        for hit in hits[:2]:
            reply = await self._rpc_fn(
                hit.gw_ip,
                hit.gw_token,
                "miIO.miot_bind_device",
                {
                    "connect_type": 16,
                    "list": [{"did": hit.scan_did, "mac": hit.raw_mac, "pdid": hit.pdid}],
                },
                3.0,
            )
            if "error" in reply:
                _LOG.debug(
                    "miIO.miot_bind_device via %s failed for %s: %s",
                    hit.gw_name,
                    hit.norm_mac,
                    reply.get("error"),
                )
                continue
            res = reply.get("result")
            unknown_dev = res.get("unknown_dev") if isinstance(res, Mapping) else None
            if isinstance(unknown_dev, list) and hit.scan_did in [str(x) for x in unknown_dev]:
                continue
            return hit
        return None

    def _set_pending_state(self, mac: str, *, stage: str = "", target_did: str = "", last_error: str = "") -> None:
        rec = self._pending_reset_macs.get(mac)
        if not isinstance(rec, dict):
            return
        if stage:
            rec["stage"] = stage
        if target_did:
            rec["target_did"] = target_did
        rec["last_error"] = last_error

    async def _refresh_and_find_did(
        self, snap: KnownDeviceSnapshot
    ) -> tuple[str, Any | None]:
        rt = self.runtime
        acct = getattr(rt, "account", None)
        if acct is None or not callable(getattr(acct, "async_refresh_devices_incremental", None)):
            return "", None

        delays = self._poll_delays or (5.0, 6.0, 7.0, 8.0)
        for wait_s in delays:
            if getattr(rt, "_stopped", False):
                break
            if wait_s > 0:
                await asyncio.sleep(wait_s)
            sync_res = await acct.async_refresh_devices_incremental()
            matched = None
            for d in acct.devices() or ():
                if _util.norm_mac_colon(getattr(d, "mac", "") or "") == snap.mac:
                    matched = d
                    break
            if matched is None:
                continue
            cand_did = str(getattr(matched, "did", "") or "")
            if self._has_target_join_evidence(
                snap,
                cand_did,
                matched,
                (sync_res or {}).get("added_dids") or (),
                (sync_res or {}).get("updated_key_dids") or (),
            ):
                return cand_did, matched
        return "", None

    def _pick_live_read_prop(self, spec: Any) -> tuple[int, int]:
        services = getattr(spec, "services", None) or {}
        fallback: tuple[int, int] | None = None
        for svc in services.values():
            svc_name = str(getattr(svc, "name", "") or "").lower()
            siid = int(getattr(svc, "siid", 0) or 0)
            for p in (getattr(svc, "properties", None) or {}).values():
                if not getattr(p, "readable", True):
                    continue
                acc = getattr(p, "access", None)
                if isinstance(acc, (list, tuple, set)) and "read" not in acc:
                    continue
                pair = (int(getattr(p, "siid", siid) or siid), int(getattr(p, "piid", 0) or 0))
                if not pair[0] or not pair[1]:
                    continue
                pname = str(getattr(p, "name", "") or "").lower()
                if pname == "on" and ("switch" in svc_name or "light" in svc_name):
                    return pair
                if fallback is None:
                    fallback = pair
        return fallback or (2, 1)

    async def _verify_live_read(self, did: str, spec: Any) -> bool:
        """Read one live property bypassing cache without toggling power state."""
        hub = getattr(self.runtime, "hub", None)
        get_props = getattr(hub, "get_props", None)
        if not callable(get_props):
            return not self._require_live_read
        siid, piid = self._pick_live_read_prop(spec)
        from unihome.core.types import PropKey

        for attempt in range(2):
            try:
                pvs = await get_props([PropKey(did, siid, piid)], max_age=None)
                if pvs and any(getattr(pv, "code", -1) == 0 for pv in pvs):
                    return True
            except Exception:
                _LOG.debug("self-heal live read failed for %s (%s.%s)", did, siid, piid, exc_info=True)
            if attempt == 0 and self._config_retry_delay_s > 0:
                await asyncio.sleep(min(self._config_retry_delay_s, 1.5))
                continue
            break
        return False

    async def _restore_runtime_and_ha(
        self,
        snap: KnownDeviceSnapshot,
        restored_did: str,
        restored_info: Any | None,
    ) -> bool:
        rt = self.runtime
        acct = getattr(rt, "account", None)

        if acct is not None:
            apply_acc = getattr(rt.stack, "apply_account", None)
            if callable(apply_acc):
                cloud_fn = getattr(acct, "cloud", None)
                session = cloud_fn() if callable(cloud_fn) else None
                with contextlib.suppress(Exception):
                    n_params = len(inspect.signature(apply_acc).parameters)
                    if n_params >= 2:
                        await _util.maybe_await(apply_acc(None, session))
                    elif n_params == 1:
                        await _util.maybe_await(apply_acc(None))
                    else:
                        await _util.maybe_await(apply_acc())
            elif callable(getattr(rt, "invalidate_ble_cache", None)):
                rt.invalidate_ble_cache()

        ble = getattr(getattr(rt, "stack", None), "ble", None)
        unknown_seen = getattr(ble, "_unknown_seen", None)
        if isinstance(unknown_seen, dict):
            unknown_seen.pop(snap.mac, None)
            unknown_seen.pop(snap.mac.upper(), None)

        orig_cloud_name = str(getattr(restored_info, "name", "") or "") if restored_info is not None else ""
        if restored_info is not None and callable(getattr(rt.hub, "merge_devices", None)):
            if getattr(restored_info, "name", "") and snap.name:
                restored_info.name = snap.name
            extra = getattr(restored_info, "extra", None)
            if isinstance(extra, dict) and snap.room:
                extra["room"] = snap.room
            if isinstance(extra, dict) and snap.home:
                extra.setdefault("home", snap.home)
            with contextlib.suppress(Exception):
                rt.hub.merge_devices(None, [restored_info])

        hub_info = rt.hub.device(restored_did) if hasattr(rt.hub, "device") else None
        if hub_info is not None:
            if snap.name:
                hub_info.name = snap.name
            if isinstance(getattr(hub_info, "extra", None), dict) and snap.room:
                hub_info.extra["room"] = snap.room

        if acct is not None:
            if snap.room and callable(getattr(acct, "async_record_device_room", None)):
                with contextlib.suppress(Exception):
                    await acct.async_record_device_room(restored_did, snap.room, snap.home)
            api = getattr(acct, "api", None)
            if (
                api is not None
                and callable(getattr(api, "_call", None))
                and snap.name
                and restored_info is not None
                and orig_cloud_name != snap.name
            ):
                with contextlib.suppress(Exception):
                    await api._call("/v2/device/set_device_nick", {"did": restored_did, "name": snap.name})

        excluded = getattr(rt, "excluded", set())
        if restored_did not in excluded and callable(getattr(rt, "async_add_device", None)):
            with contextlib.suppress(Exception):
                await rt.async_add_device(restored_did, force_retry=True)

        spec = await self._ensure_spec(restored_did)

        async def _fail(stage: str, err: str) -> bool:
            self._set_pending_state(snap.mac, stage=stage, target_did=restored_did, last_error=err)
            await self.async_save()
            return False

        self._set_pending_state(snap.mac, stage="verifying_live_read", target_did=restored_did)
        if restored_did == snap.old_did:
            self._sync_mesh_reset_state(restored_did, False, notify=False)
        if not await self._verify_live_read(restored_did, spec):
            if restored_did == snap.old_did:
                self._sync_mesh_reset_state(restored_did, True, notify=False)
            return await _fail("live_read_failed", "live_read_failed")
        self._set_pending_state(snap.mac, stage="live_verified", target_did=restored_did)
        if hub_info is not None and getattr(hub_info, "online", None) is False:
            hub_info.online = True
        self._sync_mesh_reset_state(restored_did, False, notify=True)

        hass = getattr(rt, "hass", None)
        if hass is not None:
            dev_reg, area_reg, ent_reg, er = _ha_registries(hass)

            if dev_reg is not None and ent_reg is not None and er is not None:
                lookup_ha_dev = getattr(rt, "_lookup_ha_device", None)
                new_dev = lookup_ha_dev(dev_reg, restored_did) if callable(lookup_ha_dev) else None
                old_dev = lookup_ha_dev(dev_reg, snap.old_did) if (restored_did != snap.old_did and callable(lookup_ha_dev)) else None
                if new_dev is None and (snap.entity_map or old_dev is not None):
                    return await _fail("ha_pending", "new_device_missing")
                if new_dev is not None:
                    area_id = getattr(area_reg.async_get_or_create(snap.room), "id", None) if (snap.room and area_reg is not None) else None
                    kw: dict[str, Any] = {}
                    if snap.name and not getattr(new_dev, "name_by_user", None) and (snap.had_user_name or getattr(new_dev, "name", None) != snap.name):
                        kw["name_by_user"] = snap.name
                    if area_id is not None and getattr(new_dev, "area_id", None) != area_id:
                        kw["area_id"] = area_id
                    if kw:
                        with contextlib.suppress(Exception):
                            dev_reg.async_update_device(new_dev.id, **kw)

                    new_entries = list(er.async_entries_for_device(ent_reg, new_dev.id, include_disabled_entities=True))
                    get_state = getattr(getattr(hass, "states", None), "get", None)
                    check_eids: list[str] = []
                    if restored_did != snap.old_did and snap.entity_map:
                        matches = [
                            (ne, snap.entity_map[(str(ne.domain), self._entity_suffix(ne, restored_did))])
                            for ne in new_entries
                            if (str(ne.domain), self._entity_suffix(ne, restored_did)) in snap.entity_map
                        ]
                        if not matches:
                            return await _fail("ha_pending", "entities_not_ready")
                        for ne, want_eid in matches:
                            if ne.entity_id != want_eid:
                                existing = ent_reg.async_get(want_eid)
                                if existing is not None:
                                    if old_dev is not None and getattr(existing, "device_id", None) == old_dev.id:
                                        ent_reg.async_remove(existing.entity_id)
                                    elif getattr(existing, "device_id", None) != new_dev.id:
                                        return await _fail("ha_pending", "entity_id_conflict")
                                ent_reg.async_update_entity(ne.entity_id, new_entity_id=want_eid)
                            mapped = ent_reg.async_get(want_eid)
                            if mapped is None or getattr(mapped, "device_id", None) != new_dev.id:
                                return await _fail("ha_pending", "entity_remap_failed")
                            check_eids.append(want_eid)
                    elif snap.entity_map and new_entries:
                        check_eids = list(snap.entity_map.values())
                    if callable(get_state):
                        for want_eid in check_eids:
                            st_obj = get_state(want_eid)
                            if st_obj is not None and str(getattr(st_obj, "state", "")).lower() == "unavailable":
                                return await _fail("ha_pending", "entity_unavailable")

                if old_dev is not None:
                    same_ha_dev = new_dev is not None and old_dev.id == new_dev.id
                    old_uid_prefixes = _did_prefixes(snap.old_did)
                    with contextlib.suppress(Exception):
                        for oe in list(er.async_entries_for_device(ent_reg, old_dev.id, include_disabled_entities=True)):
                            uid = str(getattr(oe, "unique_id", "") or "")
                            if not same_ha_dev or uid == snap.old_did or uid.startswith(old_uid_prefixes):
                                ent_reg.async_remove(oe.entity_id)
                        if not same_ha_dev:
                            dev_reg.async_remove_device(old_dev.id)

        if restored_did != snap.old_did:
            hub_devs = getattr(rt.hub, "devices", None)
            if isinstance(hub_devs, dict):
                hub_devs.pop(snap.old_did, None)
        return True

    async def _restore_switch_settings(
        self, snap: KnownDeviceSnapshot, restored_did: str
    ) -> bool:
        from ..runtime import find_switch_flex_prop

        rt = self.runtime
        flex_applied = getattr(rt, "_flex_applied", None)
        if isinstance(flex_applied, set):
            flex_applied.discard(snap.old_did)
            flex_applied.discard(restored_did)

        spec = await self._ensure_spec(restored_did)

        flex_ok = False
        want_flex = snap.had_flex_on or (
            bool(rt.option("auto_enable_switch_flex_mode", False))
            if callable(getattr(rt, "option", None))
            else False
        )
        flex_hit = find_switch_flex_prop(spec, snap.model) if want_flex else None
        if flex_hit is not None and callable(getattr(rt, "async_set", None)):
            siid, piid, target_val = flex_hit
            for attempt in range(2):
                try:
                    await rt.async_set(restored_did, {(siid, piid): target_val})
                    if isinstance(flex_applied, set):
                        flex_applied.add(restored_did)
                    flex_ok = True
                    break
                except Exception:
                    if attempt == 0 and self._config_retry_delay_s > 0:
                        await asyncio.sleep(self._config_retry_delay_s)
                        continue
                    _LOG.debug("self-heal flex restore failed for %s", restored_did, exc_info=True)

        if snap.power_on_prop is not None and callable(getattr(rt, "async_set", None)):
            p_siid, p_piid, p_val = snap.power_on_prop
            with contextlib.suppress(Exception):
                await rt.async_set(restored_did, {(p_siid, p_piid): p_val})

        return flex_ok

    async def _scan_with_retry(self, norm_target: str) -> dict[str, list[GatewayScanHit]]:
        hits_by_mac = await self.async_scan_gateways()
        if norm_target and norm_target not in hits_by_mac and self.is_known_mac(norm_target):
            for _ in range(2):
                if self._rescan_delay_s > 0:
                    await asyncio.sleep(self._rescan_delay_s)
                hits_by_mac = await self.async_scan_gateways()
                if norm_target in hits_by_mac:
                    break
        return hits_by_mac

    async def _sync_and_restore_pending_rebounds(self, *, force: bool) -> list[dict[str, Any]]:
        if not self._pending_reset_macs or getattr(self.runtime, "_stopped", False):
            return []
        now = time.monotonic()
        if not force and (now - self._last_pending_sync_ts) < 20.0:
            return []
        self._last_pending_sync_ts = now
        rt = self.runtime
        acct = getattr(rt, "account", None)
        inc_fn = getattr(acct, "async_refresh_devices_incremental", None) if acct is not None else None
        if acct is None or getattr(acct, "api", None) is None or not callable(inc_fn):
            return []
        try:
            sync_res = await inc_fn()
        except Exception:
            _LOG.debug("pending reset cloud sync failed", exc_info=True)
            return []
        if not isinstance(sync_res, Mapping):
            sync_res = {}
        added = sync_res.get("added_dids") or ()
        updated_key_dids = sync_res.get("updated_key_dids") or ()
        if (added or updated_key_dids) and callable(apply_fn := getattr(rt, "_async_apply_account", None)):
            with contextlib.suppress(Exception):
                await apply_fn(acct)
        excluded = getattr(rt, "excluded", set())
        add_fn = getattr(rt, "async_add_device", None)
        if callable(add_fn):
            for did in added:
                if did and did not in excluded:
                    with contextlib.suppress(Exception):
                        await add_fn(str(did), force_retry=True)
        return await self.async_restore_rebound_devices(
            added_dids=added,
            updated_key_dids=updated_key_dids,
        )

    async def async_check_and_heal(
        self, *, target_mac: str = "", force: bool = False
    ) -> dict[str, Any]:
        """Scan LAN gateways for reset known BLE Mesh devices, re-bind, and restore state."""
        rt = self.runtime
        if getattr(rt, "_stopped", False):
            return {"ok": False, "healed_count": 0, "healed": []}
        acct = getattr(rt, "account", None)
        if acct is None or getattr(acct, "api", None) is None:
            return {"ok": False, "reason": "not_logged_in", "healed_count": 0, "healed": []}

        norm_target = _util.norm_mac_colon(target_mac) if target_mac else ""
        async with self._lock:
            await self.async_load()
            cands_fn = getattr(rt, "ble_discovered_candidates", None)
            if callable(cands_fn):
                with contextlib.suppress(Exception):
                    for cand in cands_fn() or ():
                        if isinstance(cand, Mapping) and cand.get("factory_reset") and cand.get("mac"):
                            self.note_reset_detected(str(cand["mac"]))
            if norm_target:
                self.note_reset_detected(norm_target)
            hits_by_mac = await self._scan_with_retry(norm_target)
            if (
                not hits_by_mac
                or (norm_target and norm_target not in hits_by_mac)
                or (not norm_target and not any(self.is_known_mac(m) for m in hits_by_mac))
            ):
                rebound_healed = await self._sync_and_restore_pending_rebounds(force=force)
                rebound_macs = {h["mac"] for h in rebound_healed}
                return {
                    "ok": True,
                    "scanned_unprovisioned": len(hits_by_mac),
                    "healed_count": len(rebound_healed),
                    "healed": rebound_healed,
                    "pending_manual": self._pending_manual_rows(exclude_macs=rebound_macs),
                    "history": self.history_list(),
                }

            snaps = self.refresh_known_snapshots()
            if not snaps:
                return {"ok": True, "healed_count": 0, "healed": [], "pending_manual": self._pending_manual_rows()}

            now = time.monotonic()
            if self._mac_cooldown:
                for expired_mac in [
                    m for m, ts in self._mac_cooldown.items() if (now - ts) >= _MAC_COOLDOWN_S
                ]:
                    self._mac_cooldown.pop(expired_mac, None)
            healed: list[dict[str, Any]] = []
            for mac, hits in hits_by_mac.items():
                if norm_target and mac != norm_target:
                    continue
                snap = snaps.get(mac)
                if snap is None:
                    continue
                cur_now = time.monotonic()
                if not force and (cur_now - self._mac_cooldown.get(mac, -999.0)) < _MAC_COOLDOWN_S:
                    continue
                self._mac_cooldown[mac] = cur_now
                chosen = await self._provision_via_best_gateway(hits)
                if chosen is None:
                    continue
                restored_did, restored_info = await self._refresh_and_find_did(snap)
                if not restored_did or restored_info is None:
                    self._set_pending_state(mac, stage="bind_unconfirmed", last_error="cloud_rejoin_unconfirmed")
                    await self.async_save()
                    continue
                entry = await self._complete_restore(snap, restored_did, restored_info, chosen.gw_name)
                if entry is None:
                    continue
                healed.append(entry)
                _LOG.info(
                    "Self-healed reset BLE Mesh device %s (%s -> %s) via %s (room=%s, flex=%s)",
                    snap.name,
                    snap.old_did,
                    restored_did,
                    chosen.gw_name,
                    snap.room,
                    entry["flex_restored"],
                )

            if self._pending_reset_macs:
                healed.extend(await self._sync_and_restore_pending_rebounds(force=force))
            if healed:
                self._push_devices()
            healed_macs = {h["mac"] for h in healed}
            return {
                "ok": True,
                "scanned_unprovisioned": len(hits_by_mac),
                "healed_count": len(healed),
                "healed": healed,
                "pending_manual": self._pending_manual_rows(exclude_macs=healed_macs),
                "history": self.history_list(),
            }
