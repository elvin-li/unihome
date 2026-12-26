"""BLE Mesh factory-reset self-healing engine for accidentally reset switches & relays."""
from __future__ import annotations



import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
import contextlib
from dataclasses import dataclass, field
import hashlib
import inspect
import ipaddress
import json
import logging
import math
import re
import sys
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from unihome.ble.mesh_provision import ProvisionResult

from .. import _util
from unihome.net.jsonwire import dumps_compact as _json_dumps, loads as _json_loads
from ..const import MESH_GATEWAY_MODEL_TOKENS
from ..ecosystems.payload import find_mesh_pool_and_transport
from .proximity_room import is_ble_or_mesh_device
from .supervisor import is_sleepy_or_passive_device

_MESH_PROVISION_EXPORTS = frozenset({
    "BleakClient",
    "BleakGattSession",
    "EspHomeGattSession",
    "ProvisionResult",
    "RouterMiioCloudRpc",
    "async_provision_mesh_secure",
    "select_best_esphome_proxies",
})


def __getattr__(name: str) -> Any:
    if name in _MESH_PROVISION_EXPORTS:
        from unihome.ble import mesh_provision as _mp

        val = getattr(_mp, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

_LOG = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_GATEWAY_MODEL_TOKENS = MESH_GATEWAY_MODEL_TOKENS
_FLEX_ENABLED_VAL_RE = re.compile(r"^(?:on|open|enable|enabled|1|true)$", re.I)
_DEFAULT_POWER_PROP_RE = re.compile(r"^(?:default|default[-_]?power[-_]?on[-_]?state)$")
_NEG_CACHE_TTL_S = 3600.0
_MAC_COOLDOWN_S = 60.0
_BEACON_TS_TTL_S = 86400.0
_BEACON_TS_MAX = 256
_MAC_COOLDOWN_SCHEDULE_S = (60.0, 120.0, 300.0, 900.0, 1800.0)
_MAX_GATT_RETRIES = 5
_RECENT_OFFLINE_WINDOW_S = 900.0
_SAVE_DEBOUNCE_S = 3.0
_MAX_META_RETRIES = 5
_CRED_HASH_PREFIX = "b2b:"
_MESH_BINDING_FIELDS = ("dev_key", "unicast_addr", "pri_address", "net_key", "app_key")
_PERMANENT_ROOM_SKIP_REASONS = frozenset({
    "cross_home_mismatch",
    "shared_home_not_owner",
    "target_room_ambiguous_or_missing",
    "nothing_to_restore",
})
_NON_BLOCKING_RESET_STAGES = frozenset({"live_verified", "metadata_pending", "rebound"})
_SUSPECTED_RESET_STAGES = frozenset({"detected", "mesh_v1_prov_failed"})
_LIVE_CLEAR_SOURCES = frozenset({
    "ble", "esphome_mesh", "central_mips", "gateway_root", "xiaomihub", "miio_lan", "cloud_mqtt", "user_write",
})
_QUIET_CLOUD_ONLINE_CLEAR_AGE_S = 180.0
_SNAP_STR_FIELDS = (
    "old_did", "mac", "model", "name", "room", "home", "home_id", "room_id", "old_token", "old_bindkey", "old_mesh_key_fp",
)

RpcSender = Callable[[str, str, str, dict[str, Any], float], Awaitable[dict[str, Any]]]


async def _call_incremental_refresh(
    inc_fn: Callable[..., Awaitable[Any]],
    refresh_mesh_dids: Iterable[str] = (),
) -> Any:
    dids = tuple(dict.fromkeys(str(d).strip() for d in refresh_mesh_dids if str(d).strip()))
    try:
        params = inspect.signature(inc_fn).parameters
    except (TypeError, ValueError):
        params = {}
    if dids and (
        "refresh_mesh_dids" in params
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    ):
        return await inc_fn(refresh_mesh_dids=dids)
    return await inc_fn()


def _parse_key_hex_and_idx(raw: Any, default_idx: int = 0) -> tuple[bytes, int, int | None]:
    idx = default_idx
    bind_idx: int | None = None
    key_hex = ""
    if isinstance(raw, Mapping):
        key_hex = str(raw.get("key") or raw.get("value") or "").strip()
        for field_name, target in (("id", "idx"), ("bind_id", "bind")):
            v = raw.get(field_name)
            parsed: int | None = None
            if isinstance(v, int) and not isinstance(v, bool):
                parsed = v
            elif isinstance(v, str) and v.strip():
                with contextlib.suppress(ValueError):
                    parsed = int(v.strip(), 16)
            if parsed is not None:
                if target == "idx":
                    idx = parsed & 0x0FFF
                else:
                    bind_idx = parsed & 0x0FFF
    elif isinstance(raw, str):
        key_hex = raw.strip()
    if len(key_hex) == 32:
        with contextlib.suppress(ValueError):
            return bytes.fromhex(key_hex), idx & 0x0FFF, bind_idx
    return b"", idx & 0x0FFF, bind_idx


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


def _coerce_subclass_id(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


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
    home_id: str = ""
    room_id: str = ""
    subclass_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **{f: getattr(self, f) for f in (*_SNAP_STR_FIELDS, "had_flex_on", "had_user_name", "detected_ts")},
            "subclass_id": self.subclass_id,
            "power_on_prop": list(self.power_on_prop) if self.power_on_prop is not None else None,
            "entity_map": [[d, s, eid] for (d, s), eid in sorted(self.entity_map.items())],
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
            subclass_id=_coerce_subclass_id(raw.get("subclass_id")),
        )


def _hash_cred(raw: str) -> str:
    if not raw:
        return ""
    if raw.startswith(_CRED_HASH_PREFIX):
        return raw
    digest = hashlib.sha256(f"unihome-cred-v1:{raw}".encode()).hexdigest()[:32]
    return f"{_CRED_HASH_PREFIX}{digest}"


def _mesh_binding_digest(mk: Any) -> str:
    if not isinstance(mk, Mapping) or not mk:
        return ""
    binding = {k: mk[k] for k in _MESH_BINDING_FIELDS if mk.get(k) not in (None, "")}
    if not binding:
        return ""
    canonical = json.dumps(binding, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(f"unihome-mesh-v1:{canonical}".encode()).hexdigest()[:32]
    return f"{_CRED_HASH_PREFIX}{digest}"


def _normalize_legacy_mesh_fp(raw: str) -> str:
    if not raw:
        return ""
    if raw.startswith(_CRED_HASH_PREFIX):
        return raw
    if raw.lstrip().startswith("{"):
        with contextlib.suppress(Exception):
            parsed = _json_loads(raw)
            if isinstance(parsed, Mapping):
                return _mesh_binding_digest(parsed)
    return _hash_cred(raw)


def _cred_snapshot(
    acct: Any,
    did: str,
    info: Any = None,
    *,
    dev_rows: Mapping[str, Mapping[str, Any]] | None = None,
    bindkeys: Mapping[str, Any] | None = None,
    mesh_keys: Mapping[str, Any] | None = None,
) -> tuple[str, str, str]:
    tok = str(getattr(info, "token", "") or "")
    bk = mesh_fp = ""
    if acct is not None:
        data = acct.data if isinstance(getattr(acct, "data", None), Mapping) else {}
        if not tok:
            if dev_rows is not None:
                row = dev_rows.get(did)
                if isinstance(row, Mapping):
                    tok = str(row.get("token") or "")
            else:
                for row in data.get("devices") or ():
                    if isinstance(row, Mapping) and str(row.get("did") or "") == did:
                        tok = str(row.get("token") or "")
                        break
        bks = bindkeys if bindkeys is not None else (
            acct.ble_bindkeys() if callable(getattr(acct, "ble_bindkeys", None)) else (data.get("bindkeys") or {})
        )
        if isinstance(bks, Mapping):
            bk = str(bks.get(did) or "")
        mks = mesh_keys if mesh_keys is not None else (
            acct.ble_mesh_keys() if callable(getattr(acct, "ble_mesh_keys", None)) else (data.get("ble_mesh_keys") or {})
        )
        mk = mks.get(did) if isinstance(mks, Mapping) else None
        if isinstance(mk, Mapping) and mk:
            mesh_fp = _mesh_binding_digest(mk)
    return _hash_cred(tok), _hash_cred(bk), mesh_fp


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

    raw_params = _json_dumps(params, ensure_ascii=False)
    last_err = ""
    for attempt in range(2):
        res = _send_miio_udp_sync(ip, token, method, raw_params, timeout)
        if res.exit_code == 0 and res.stdout:
            try:
                body = _json_loads(res.stdout)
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


def _is_flex_currently_on(cur: Any, target_val: Any = None) -> bool:
    if cur is None:
        return False
    if target_val is not None and not isinstance(cur, bool):
        if isinstance(cur, (int, float)) and isinstance(target_val, (int, float)) and not isinstance(target_val, bool):
            return cur == target_val
        if str(cur).strip().lower() == str(target_val).strip().lower():
            return True
    if isinstance(cur, bool):
        return cur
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


def _self_heal_payload_sig(payload: Mapping[str, Any]) -> str:
    raw = _json_dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


class MeshResetSelfHealer:
    """Detects factory-reset BLE Mesh devices and restores them into Xiaomi Cloud & HA."""
    __slots__ = (
        "runtime",
        "_rpc_fn",
        "_poll_delays",
        "_rescan_delay_s",
        "_config_retry_delay_s",
        "_lock",
        "_save_lock",
        "_neg_cache",
        "_mac_cooldown",
        "_mac_cooldown_step",
        "_mac_gatt_attempts",
        "_last_beacon_ts",
        "_offline_seen_at",
        "_logged_warn_keys",
        "_history",
        "_snapshots",
        "_pending_reset_macs",
        "_known_macs_fp",
        "_known_macs_cache",
        "_store",
        "_store_loaded",
        "_persisted_sig",
        "_save_timer",
        "_save_task",
        "_save_dirty",
        "_require_live_read",
        "_last_pending_sync_ts",
        "_mac_restore_locks",
        "_last_meta_failures",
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
        self._save_lock = asyncio.Lock()
        self._neg_cache: dict[str, float] = {}
        self._mac_cooldown: dict[str, float] = {}
        self._mac_cooldown_step: dict[str, int] = {}
        self._mac_gatt_attempts: dict[str, int] = {}
        self._last_beacon_ts: dict[str, float] = {}
        self._offline_seen_at: dict[str, float] = {}
        self._logged_warn_keys: dict[Any, Any] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=20)
        self._snapshots: dict[str, KnownDeviceSnapshot] = {}
        self._pending_reset_macs: dict[str, dict[str, Any]] = {}
        self._known_macs_fp: Any = None
        self._known_macs_cache: frozenset[str] | None = None
        self._store = store
        self._store_loaded = False
        self._persisted_sig: str | None = None
        self._save_timer: asyncio.TimerHandle | None = None
        self._save_task: asyncio.Task[None] | None = None
        self._save_dirty = False
        self._require_live_read = bool(require_live_read)
        self._last_pending_sync_ts: float = -999.0
        self._mac_restore_locks: dict[str, asyncio.Lock] = {}
        self._last_meta_failures: dict[str, list[str]] = {}
    async def async_flush_save(self) -> None:
        """Cancel any debounced save timer and flush dirty state immediately."""
        self._cancel_save_timer()
        if self._save_task is not None and not self._save_task.done():
            with contextlib.suppress(Exception):
                await self._save_task
        if self._save_dirty or _self_heal_payload_sig(self._build_persist_payload()) != self._persisted_sig:
            await self.async_save()
    async_close = async_flush_save

    def _mac_restore_lock(self, mac: str) -> asyncio.Lock:
        lk = self._mac_restore_locks.get(mac)
        if lk is None:
            lk = asyncio.Lock()
            self._mac_restore_locks[mac] = lk
        return lk
    def _get_store(self) -> Any | None:
        if self._store is not None:
            return self._store
        hass = getattr(self.runtime, "hass", None)
        if hass is None:
            return None
        entry_id = str(getattr(getattr(self.runtime, "entry", None), "entry_id", "") or "default")
        with contextlib.suppress(Exception):
            from homeassistant.helpers.storage import Store

            self._store = Store(hass, 1, f"unihome.{entry_id}.mesh_self_heal", private=True)
            return self._store
        return None
    def _build_persist_payload(self) -> dict[str, Any]:
        return {
            "pending": {m: dict(self._pending_reset_macs[m]) for m in sorted(self._pending_reset_macs)},
            "snapshots": {
                m: self._snapshots[m].to_dict()
                for m in sorted(self._pending_reset_macs)
                if m in self._snapshots
            },
            "history": list(self._history),
        }
    def _cancel_save_timer(self) -> None:
        h = self._save_timer
        if h is not None:
            h.cancel()
            self._save_timer = None
    def _track_save_task(self, task: Any) -> None:
        if not isinstance(task, asyncio.Task):
            return
        self._save_task = task

        def _clear(done_t: asyncio.Task[None]) -> None:
            if self._save_task is done_t:
                self._save_task = None

        task.add_done_callback(_clear)
    def _fire_scheduled_save(self) -> None:
        self._save_timer = None
        if getattr(self.runtime, "_stopped", False):
            return
        spawn = getattr(self.runtime, "_spawn", None)
        if callable(spawn):
            with contextlib.suppress(Exception):
                t = spawn(self.async_save())
                self._track_save_task(t)
                return
        with contextlib.suppress(RuntimeError):
            self._track_save_task(asyncio.create_task(self.async_save()))
    def _spawn_save(self) -> None:
        self._cancel_save_timer()
        self._save_dirty = True
        if self._get_store() is None:
            return
        self._fire_scheduled_save()
    def _warn_once_per_change(self, key: Any, signature: Any, msg: str, *args: Any) -> None:
        if self._logged_warn_keys.get(key) != signature:
            if len(self._logged_warn_keys) >= 512:
                self._logged_warn_keys.clear()
            self._logged_warn_keys[key] = signature
            _LOG.warning(msg, *args)
        else:
            _LOG.debug(msg, *args)
    def _clear_warn_keys_for_mac(self, mac: str) -> None:
        if not self._logged_warn_keys:
            return
        for k in [k for k in self._logged_warn_keys if isinstance(k, tuple) and mac in k]:
            self._logged_warn_keys.pop(k, None)
    def _mac_cooldown_wait_s(self, mac: str) -> float:
        step = self._mac_cooldown_step.get(mac, 0)
        if step <= 0:
            return 0.0
        idx = min(step - 1, len(_MAC_COOLDOWN_SCHEDULE_S) - 1)
        return _MAC_COOLDOWN_SCHEDULE_S[idx]
    def _is_mac_on_cooldown(self, mac: str, now: float) -> bool:
        ts = self._mac_cooldown.get(mac)
        if ts is None:
            return False
        wait_s = self._mac_cooldown_wait_s(mac) or _MAC_COOLDOWN_S
        return (now - ts) < wait_s
    def _prune_beacon_ts(self, now: float | None = None) -> None:
        if not self._last_beacon_ts:
            return
        cur = time.time() if now is None else float(now)
        cutoff = cur - _BEACON_TS_TTL_S
        for m in [m for m, ts in self._last_beacon_ts.items() if ts < cutoff]:
            self._last_beacon_ts.pop(m, None)
        while len(self._last_beacon_ts) > _BEACON_TS_MAX:
            oldest = min(self._last_beacon_ts, key=lambda k: self._last_beacon_ts[k])
            self._last_beacon_ts.pop(oldest, None)
    def _record_mac_attempt(self, mac: str, now: float) -> None:
        self._mac_cooldown[mac] = now
        self._mac_cooldown_step[mac] = self._mac_cooldown_step.get(mac, 0) + 1
    def _has_recent_offline_mesh_switch(self, now: float) -> bool:
        rt = self.runtime
        hub_devs = getattr(getattr(rt, "hub", None), "devices", None)
        if not isinstance(hub_devs, Mapping) or not hub_devs:
            return False
        spec_fn = getattr(rt.hub, "spec_for", None)
        excluded = getattr(rt, "excluded", ()) or ()
        recent = False
        seen_dids: set[str] = set()
        for did, info in hub_devs.items():
            if did in excluded or not is_ble_or_mesh_device(info):
                continue
            spec = spec_fn(did) if callable(spec_fn) else None
            if is_sleepy_or_passive_device(info, spec):
                continue
            seen_dids.add(did)
            if getattr(info, "online", None) is False:
                first_ts = self._offline_seen_at.setdefault(did, now)
                if (now - first_ts) <= _RECENT_OFFLINE_WINDOW_S:
                    recent = True
            else:
                self._offline_seen_at.pop(did, None)
        for stale_did in [d for d in self._offline_seen_at if d not in seen_dids]:
            self._offline_seen_at.pop(stale_did, None)
        return recent
    async def async_load(self) -> None:
        """Load persisted self-heal snapshots, pending tasks, and history from HA Store."""
        if self._store_loaded:
            return
        st = self._get_store()
        if st is None:
            self._store_loaded = True
            return
        try:
            raw: Any = await st.async_load()
        except Exception:
            _LOG.debug("self-heal store load failed", exc_info=True)
            return
        self._store_loaded = True
        if not isinstance(raw, Mapping):
            self._persisted_sig = _self_heal_payload_sig(self._build_persist_payload())
            return
        migrated_legacy = False
        for mac_k, sraw in (raw.get("snapshots") or {}).items():
            if not isinstance(sraw, Mapping):
                continue
            mac = _util.norm_mac_colon(str(mac_k or sraw.get("mac") or ""))
            if mac and mac not in self._snapshots:
                snap = KnownDeviceSnapshot.from_dict(sraw)
                snap.mac = mac
                raw_tok, raw_bk, raw_fp = snap.old_token, snap.old_bindkey, snap.old_mesh_key_fp
                snap.old_token = _hash_cred(raw_tok)
                snap.old_bindkey = _hash_cred(raw_bk)
                snap.old_mesh_key_fp = _normalize_legacy_mesh_fp(raw_fp)
                if (snap.old_token, snap.old_bindkey, snap.old_mesh_key_fp) != (raw_tok, raw_bk, raw_fp):
                    migrated_legacy = True
                self._snapshots[mac] = snap
        for mac_k, praw in (raw.get("pending") or {}).items():
            mac = _util.norm_mac_colon(str(mac_k or ""))
            if not mac or mac in self._pending_reset_macs:
                continue
            if isinstance(praw, Mapping):
                rec: dict[str, Any] = {
                    "ts": float(praw.get("ts") or 0.0),
                    "stage": str(praw.get("stage") or "detected"),
                    "target_did": str(praw.get("target_did") or ""),
                    "last_error": str(praw.get("last_error") or ""),
                }
                if isinstance(praw.get("pending_meta_items"), (list, tuple)):
                    rec["pending_meta_items"] = [str(x) for x in praw["pending_meta_items"] if str(x)]
                if praw.get("meta_retries") is not None:
                    rec["meta_retries"] = int(praw.get("meta_retries") or 0)
                if praw.get("gateway"):
                    rec["gateway"] = str(praw["gateway"])
                self._pending_reset_macs[mac] = rec
            elif isinstance(praw, (int, float)) and not isinstance(praw, bool) and math.isfinite(praw):
                self._pending_reset_macs[mac] = {"ts": float(praw), "stage": "detected", "target_did": "", "last_error": ""}
        if not self._history and isinstance(raw.get("history"), list):
            for h in raw["history"]:
                if isinstance(h, Mapping):
                    self._history.append(dict(h))
        hub_devs = getattr(getattr(self.runtime, "hub", None), "devices", None)
        dropped_non_ble = False
        if isinstance(hub_devs, Mapping):
            for mac in list(self._pending_reset_macs):
                snap = self._snapshots.get(mac)
                cur_info = hub_devs.get(snap.old_did) if (snap is not None and snap.old_did) else None
                if cur_info is not None and not is_ble_or_mesh_device(cur_info):
                    self._pending_reset_macs.pop(mac, None)
                    self._snapshots.pop(mac, None)
                    dropped_non_ble = True
        if not migrated_legacy and not dropped_non_ble:
            self._persisted_sig = _self_heal_payload_sig(self._build_persist_payload())
        elif dropped_non_ble:
            self._schedule_save()
        for mac, rec in list(self._pending_reset_macs.items()):
            if rec.get("stage") in _NON_BLOCKING_RESET_STAGES:
                continue
            if (snap := self._snapshots.get(mac)) is not None and snap.old_did:
                self._sync_mesh_reset_state(snap.old_did, True)
    async def async_save(self) -> None:
        """Persist active pending resets, frozen snapshots, and recovery history."""
        st = self._get_store()
        if st is None:
            return
        self._cancel_save_timer()
        async with self._save_lock:
            for _ in range(3):
                payload = self._build_persist_payload()
                sig = _self_heal_payload_sig(payload)
                if sig == self._persisted_sig:
                    self._save_dirty = False
                    return
                try:
                    await st.async_save(payload)
                except Exception:
                    self._save_dirty = True
                    return
                self._persisted_sig = sig
                cur_sig = _self_heal_payload_sig(self._build_persist_payload())
                if cur_sig == sig:
                    self._save_dirty = False
                    return
                self._save_dirty = True
    def _schedule_save(self, *, delay_s: float = _SAVE_DEBOUNCE_S) -> None:
        self._save_dirty = True
        if self._get_store() is None:
            return
        if self._save_timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            spawn = getattr(self.runtime, "_spawn", None)
            if callable(spawn):
                with contextlib.suppress(Exception):
                    self._track_save_task(spawn(self.async_save()))
            return
        self._save_timer = loop.call_later(max(0.0, delay_s), self._fire_scheduled_save)
    def _clear_mac_runtime_state(self, mac: str) -> None:
        self._mac_cooldown.pop(mac, None)
        self._mac_cooldown_step.pop(mac, None)
        self._mac_gatt_attempts.pop(mac, None)
        self._last_beacon_ts.pop(mac, None)
        self._clear_warn_keys_for_mac(mac)
    def _drop_mac(self, mac: str) -> bool:
        snap = self._snapshots.pop(mac, None)
        self._neg_cache.pop(mac, None)
        self._clear_mac_runtime_state(mac)
        self._mac_restore_locks.pop(mac, None)
        was_pending = self._pending_reset_macs.pop(mac, None) is not None
        if was_pending and snap is not None and snap.old_did:
            self._sync_mesh_reset_state(snap.old_did, False)
        return was_pending
    def is_pending_reset_did(self, did: str) -> bool:
        """Return True when *did* belongs to a device currently pending factory-reset recovery."""
        if not did:
            return False
        for mac, st in self._pending_reset_macs.items():
            if isinstance(st, Mapping) and st.get("stage") in _NON_BLOCKING_RESET_STAGES:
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
    def _has_active_unprov_ble_candidate(self, norm_mac: str) -> bool:
        if not norm_mac or self._has_fresh_registered_evidence(norm_mac):
            return False
        ble = getattr(getattr(self.runtime, "stack", None), "ble", None)
        unknown_seen = getattr(ble, "_unknown_seen", None)
        if isinstance(unknown_seen, Mapping):
            rec = unknown_seen.get(norm_mac.upper()) or unknown_seen.get(norm_mac)
            if rec is not None and bool(getattr(rec, "unprovisioned", False)):
                last_seen = float(getattr(rec, "last_seen", 0.0) or 0.0)
                if (time.monotonic() - last_seen) <= 120.0:
                    return True
        return False
    def note_live_device_activity(self, *, did: str = "", mac: str = "", source: str = "") -> bool:
        """Immediately clear unconfirmed reset suspicion when direct/local/authenticated device traffic arrives."""
        if not getattr(self, "_pending_reset_macs", None):
            return False
        src = str(source or "").strip().lower()
        if src and src not in _LIVE_CLEAR_SOURCES:
            return False
        norm_mac = _util.norm_mac_colon(mac) if mac else ""
        did_str = str(did or "").strip()
        if not norm_mac and not did_str:
            return False
        now_mono = time.monotonic()
        cleared_any = False
        for pmac, rec in list(self._pending_reset_macs.items()):
            stage = str(rec.get("stage") or "detected") if isinstance(rec, Mapping) else "detected"
            if stage not in _SUSPECTED_RESET_STAGES:
                continue
            snap = self._snapshots.get(pmac)
            snap_did = snap.old_did if snap is not None else ""
            target_did = str(rec.get("target_did") or "") if isinstance(rec, Mapping) else ""
            if norm_mac and pmac != norm_mac:
                continue
            if not norm_mac and did_str not in (snap_did, target_did):
                continue
            if src not in ("ble", "user_write"):
                mono_ts = float(rec.get("mono_ts") or 0.0) if isinstance(rec, Mapping) else 0.0
                if mono_ts > 0.0 and now_mono < (mono_ts + 0.5):
                    continue
                if self._has_active_unprov_ble_candidate(pmac):
                    continue
            self._pending_reset_macs.pop(pmac, None)
            self._clear_mac_runtime_state(pmac)
            if snap_did:
                self._sync_mesh_reset_state(snap_did, False, notify=True)
            if target_did and target_did != snap_did:
                self._sync_mesh_reset_state(target_did, False, notify=True)
            cleared_any = True
        if cleared_any:
            self._schedule_save()
            self._push_devices()
        return cleared_any
    def note_reset_detected(self, mac: str, *, reset_backoff: bool = False) -> KnownDeviceSnapshot | None:
        """Freeze pre-reset config for a known BLE/Mesh MAC as soon as a reset beacon arrives."""
        norm = _util.norm_mac_colon(mac)
        if not norm or not self.is_known_mac(norm):
            return None
        if norm in self._pending_reset_macs and norm in self._snapshots:
            if reset_backoff:
                self._mac_gatt_attempts.pop(norm, None)
                self._mac_cooldown_step.pop(norm, None)
                self._mac_cooldown.pop(norm, None)
            return self._snapshots.get(norm)
        snaps = self.refresh_known_snapshots()
        now = time.time()
        snap = snaps.get(norm)
        if snap is not None and not snap.detected_ts:
            snap.detected_ts = now
        added_pending = norm not in self._pending_reset_macs
        if added_pending:
            self._pending_reset_macs[norm] = {
                "ts": now,
                "mono_ts": time.monotonic(),
                "stage": "detected",
                "target_did": "",
                "last_error": "",
            }
            self._spawn_save()
        if snap is not None and snap.old_did:
            self._sync_mesh_reset_state(snap.old_did, True)
        if added_pending:
            if callable(stop_wd := getattr(self.runtime, "stop_ble_mesh_self_heal_watchdog", None)) and callable(
                start_wd := getattr(self.runtime, "start_ble_mesh_self_heal_watchdog", None)
            ):
                with contextlib.suppress(Exception):
                    try:
                        stop_wd(include_pending=False)
                    except TypeError:
                        stop_wd()
                    start_wd()
            self._push_devices()
        return snap
    def _pending_manual_rows(self, exclude_macs: set[str] | frozenset[str] = frozenset()) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for mac, state in list(self._pending_reset_macs.items()):
            if mac in exclude_macs:
                continue
            stage = state.get("stage", "detected") if isinstance(state, Mapping) else "detected"
            if stage in _NON_BLOCKING_RESET_STAGES:
                continue
            snap = self._snapshots.get(mac)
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
        old_tok = _hash_cred(snap.old_token)
        old_bk = _hash_cred(snap.old_bindkey)
        old_mesh_fp = _normalize_legacy_mesh_fp(snap.old_mesh_key_fp)
        return (
            bool(old_tok and new_tok and new_tok != old_tok)
            or bool(old_bk and new_bk and new_bk != old_bk)
            or bool(old_mesh_fp and new_mesh_fp and new_mesh_fp != old_mesh_fp)
        )
    def _iter_known_objs(self) -> list[Any]:
        rt = self.runtime
        out: list[Any] = list(getattr(getattr(rt, "hub", None), "devices", {}).values())
        acct = getattr(rt, "account", None)
        if acct is not None and callable(getattr(acct, "devices", None)):
            seen = {str(getattr(d, "did", "")) for d in out}
            out.extend(d for d in (acct.devices() or ()) if str(getattr(d, "did", "")) not in seen)
        return out
    async def _complete_restore_locked(
        self, snap: KnownDeviceSnapshot, restored_did: str, restored_info: Any | None, gateway: str
    ) -> dict[str, Any] | None:
        self._last_meta_failures.pop(snap.mac, None)
        self._set_pending_state(snap.mac, stage="rebound", target_did=restored_did)
        if not await self._restore_runtime_and_ha(snap, restored_did, restored_info):
            self._last_meta_failures.pop(snap.mac, None)
            return None
        meta_failed = self._last_meta_failures.pop(snap.mac, [])
        flex_ok = await self._restore_switch_settings(snap, restored_did)
        self._sync_mesh_reset_state(restored_did, False)
        if snap.old_did and snap.old_did != restored_did:
            self._sync_mesh_reset_state(snap.old_did, False)
        if meta_failed:
            pending_items = sorted(set(meta_failed))
            prev_rec = self._pending_reset_macs.get(snap.mac)
            ts_val = float(prev_rec.get("ts") or time.time()) if isinstance(prev_rec, Mapping) else time.time()
            self._pending_reset_macs[snap.mac] = {
                "ts": ts_val,
                "stage": "metadata_pending",
                "target_did": restored_did,
                "pending_meta_items": pending_items,
                "meta_retries": 1,
                "gateway": gateway,
                "last_error": f"metadata_pending:{','.join(pending_items)}",
            }
            entry = {
                "ts": int(time.time()),
                "mac": snap.mac,
                "old_did": snap.old_did,
                "did": restored_did,
                "name": snap.name,
                "room": snap.room,
                "gateway": gateway,
                "flex_restored": flex_ok,
                "device_restored": True,
                "metadata_pending": pending_items,
                "ok": False,
            }
        else:
            self._pending_reset_macs.pop(snap.mac, None)
            self._clear_mac_runtime_state(snap.mac)
            if restored_did != snap.old_did:
                self._snapshots.pop(snap.mac, None)
            entry = {
                "ts": int(time.time()),
                "mac": snap.mac,
                "old_did": snap.old_did,
                "did": restored_did,
                "name": snap.name,
                "room": snap.room,
                "gateway": gateway,
                "flex_restored": flex_ok,
                "device_restored": True,
                "metadata_pending": [],
                "ok": True,
            }
        self._history.append(entry)
        await self.async_save()
        return entry
    async def _complete_restore(
        self, snap: KnownDeviceSnapshot, restored_did: str, restored_info: Any | None, gateway: str
    ) -> dict[str, Any] | None:
        async with self._mac_restore_lock(snap.mac):
            return await self._complete_restore_locked(snap, restored_did, restored_info, gateway)
    def _find_known_by_mac(
        self,
        mac: str,
        *,
        prefer_dids: Iterable[str] = (),
        old_did: str = "",
    ) -> tuple[str, Any] | None:
        norm = _util.norm_mac_colon(mac)
        if not norm:
            return None
        rt = self.runtime
        acct = getattr(rt, "account", None)
        sources: list[Iterable[Any]] = []
        if acct is not None and callable(getattr(acct, "devices", None)):
            sources.append(acct.devices() or ())
        hub_devs = getattr(getattr(rt, "hub", None), "devices", None)
        if isinstance(hub_devs, Mapping):
            sources.append(hub_devs.values())
        matches: list[tuple[str, Any]] = []
        seen_ids: set[int] = set()
        for src in sources:
            for info in src:
                if id(info) in seen_ids:
                    continue
                seen_ids.add(id(info))
                if _util.norm_mac_colon(getattr(info, "mac", "") or "") == norm:
                    matches.append((str(getattr(info, "did", "") or ""), info))
        if not matches:
            return None
        prefer_set = {str(d) for d in prefer_dids if d}
        if prefer_set:
            for did, info in matches:
                if did in prefer_set:
                    return did, info
        if old_did:
            for did, info in matches:
                if did and did != old_did:
                    return did, info
        return matches[0]
    async def async_restore_rebound_devices(
        self, *, added_dids: Iterable[str] = (), updated_keys: int = 0, updated_key_dids: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        """Restore HA/cloud state for any pending reset Mesh 1.0 device re-added via Mi Home App."""
        async with self._lock:
            return await self._async_restore_rebound_devices_locked(
                added_dids=added_dids,
                updated_keys=updated_keys,
                updated_key_dids=updated_key_dids,
            )
    async def _async_restore_rebound_devices_locked(
        self, *, added_dids: Iterable[str] = (), updated_keys: int = 0, updated_key_dids: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        _ = updated_keys  # Only per-DID evidence counts; ignore global key counters.
        added_list = list(added_dids)
        updated_list = list(updated_key_dids)
        prefer = (*added_list, *updated_list)
        await self.async_load()
        if not self._pending_reset_macs or getattr(self.runtime, "_stopped", False):
            return []
        restored: list[dict[str, Any]] = []
        for mac in list(self._pending_reset_macs):
            async with self._mac_restore_lock(mac):
                rec = self._pending_reset_macs.get(mac)
                if rec is None or (
                    isinstance(rec, Mapping) and rec.get("stage") == "metadata_pending"
                ):
                    continue
                snap = self._snapshots.get(mac)
                if snap is None:
                    continue
                hit = self._find_known_by_mac(mac, prefer_dids=prefer, old_did=snap.old_did)
                if hit is None:
                    continue
                restored_did, restored_info = hit
                if not self._has_target_join_evidence(
                    snap, restored_did, restored_info, added_list, updated_list
                ):
                    continue
                entry = await self._complete_restore_locked(snap, restored_did, restored_info, "mi_home_app")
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
                if isinstance(row, Mapping) and is_ble_or_mesh_device(row):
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
        acct_rows_by_did: dict[str, Mapping[str, Any]] = {}
        acct_bindkeys: Mapping[str, Any] = {}
        acct_mesh_keys: Mapping[str, Any] = {}
        if acct is not None:
            acct_data = getattr(acct, "data", None)
            if isinstance(acct_data, Mapping):
                for row in acct_data.get("devices") or ():
                    if isinstance(row, Mapping) and (rdid := str(row.get("did") or "")):
                        acct_rows_by_did.setdefault(rdid, row)
                if isinstance(acct_data.get("bindkeys"), Mapping):
                    acct_bindkeys = acct_data["bindkeys"]
                if isinstance(acct_data.get("ble_mesh_keys"), Mapping):
                    acct_mesh_keys = acct_data["ble_mesh_keys"]
            if callable(getattr(acct, "ble_bindkeys", None)):
                bks = acct.ble_bindkeys()
                if isinstance(bks, Mapping):
                    acct_bindkeys = bks
            if callable(getattr(acct, "ble_mesh_keys", None)):
                mks = acct.ble_mesh_keys()
                if isinstance(mks, Mapping):
                    acct_mesh_keys = mks

        auto_flex = bool(rt.option("auto_enable_switch_flex_mode", False)) if callable(getattr(rt, "option", None)) else False
        lookup_ha_dev = getattr(rt, "_lookup_ha_device", None)

        for info in candidates:
            if not is_ble_or_mesh_device(info):
                continue
            did = str(getattr(info, "did", "") or "")
            mac = _util.norm_mac_colon(getattr(info, "mac", "") or "")
            if not mac:
                continue
            prev = snaps.get(mac)
            if mac in self._pending_reset_macs and prev is not None:
                continue
            model = str(getattr(info, "model", "") or "")
            name = str(getattr(info, "name", "") or did).strip() or did
            extra = getattr(info, "extra", None)
            home = str(extra.get("home") or "") if isinstance(extra, Mapping) else ""
            home_id = str(extra.get("home_id") or "") if isinstance(extra, Mapping) else ""
            room = room_of(info) or ""
            room_id = str(extra.get("room_id") or "") if isinstance(extra, Mapping) else ""
            subclass_id = _coerce_subclass_id(extra.get("subclass_id")) if isinstance(extra, Mapping) else None
            if (subclass_id is None or not home_id or not room_id) and did in acct_rows_by_did:
                row = acct_rows_by_did[did]
                if subclass_id is None:
                    subclass_id = _coerce_subclass_id(row.get("subclass_id"))
                if not home_id and row.get("home_id"):
                    home_id = str(row.get("home_id") or "")
                if not room_id and row.get("room_id"):
                    room_id = str(row.get("room_id") or "")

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
                    had_flex_on = _is_flex_currently_on(cur_flex, flex_hit[2]) or auto_flex
            power_prop = _find_default_power_prop(
                spec,
                (lambda s, p, _fn=val_fn, _d=did: _fn(_d, s, p))
                if callable(val_fn)
                else (lambda _s, _p: None),
            )
            old_tok, old_bk, old_mesh_fp = _cred_snapshot(
                acct,
                did,
                info,
                dev_rows=acct_rows_by_did,
                bindkeys=acct_bindkeys,
                mesh_keys=acct_mesh_keys,
            )
            if prev is not None and prev.old_did == did:
                had_flex_on = had_flex_on or prev.had_flex_on
                had_user_name = had_user_name or prev.had_user_name
                power_prop = power_prop or prev.power_on_prop
                if not room and prev.room:
                    room = prev.room
                if not home_id and prev.home_id:
                    home_id = prev.home_id
                if not room_id and prev.room_id:
                    room_id = prev.room_id
                if not entity_map and prev.entity_map:
                    entity_map = prev.entity_map
                old_tok = old_tok or _hash_cred(prev.old_token)
                old_bk = old_bk or _hash_cred(prev.old_bindkey)
                old_mesh_fp = old_mesh_fp or _normalize_legacy_mesh_fp(prev.old_mesh_key_fp)
                if subclass_id is None:
                    subclass_id = prev.subclass_id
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
                home_id=home_id,
                room_id=room_id,
                subclass_id=subclass_id,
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
            try:
                async with sem:
                    reply = await self._rpc_fn(
                        ip,
                        token,
                        "miIO.miot_scan_device",
                        {"connect_type": 16, "rssi_threshold": -95, "time_offset": 180, "limit_num": 16},
                        1.6,
                    )
            except Exception:
                _LOG.debug("gateway scan failed for %s (%s)", name, did, exc_info=True)
                return
            if not isinstance(reply, Mapping):
                return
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
                try:
                    raw_pdid = r.get("pdid")
                    pdid = int(raw_pdid) if raw_pdid is not None and raw_pdid != "" else 0
                except (TypeError, ValueError):
                    pdid = 0
                if not norm_mac or not scan_did:
                    continue
                try:
                    raw_rssi = r.get("rssi")
                    rssi = int(raw_rssi) if raw_rssi is not None and raw_rssi != "" else -75
                except (TypeError, ValueError):
                    rssi = -75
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

        await asyncio.gather(
            *(_scan_one(d, n, ip, tok) for d, n, ip, tok in gateways),
            return_exceptions=True,
        )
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
        self,
        snap: KnownDeviceSnapshot,
        *,
        extra_dids: Iterable[str] = (),
    ) -> tuple[str, Any | None]:
        rt = self.runtime
        acct = getattr(rt, "account", None)
        inc_fn = getattr(acct, "async_refresh_devices_incremental", None) if acct is not None else None
        if acct is None or not callable(inc_fn):
            return "", None

        refresh_dids = [d for d in dict.fromkeys((snap.old_did, *(str(x) for x in extra_dids))) if d]
        delays = self._poll_delays or (5.0, 6.0, 7.0, 8.0)
        for wait_s in delays:
            if getattr(rt, "_stopped", False):
                break
            if wait_s > 0:
                await asyncio.sleep(wait_s)
            sync_res = await _call_incremental_refresh(inc_fn, refresh_dids)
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
    def _has_fresh_registered_evidence(self, mac: str) -> bool:
        ble = getattr(getattr(self.runtime, "stack", None), "ble", None)
        fn = getattr(ble, "has_fresh_registered", None) if ble is not None else None
        if callable(fn):
            with contextlib.suppress(Exception):
                return bool(fn(mac))
        return False
    def _resolve_mesh_v1_params(self, snap: KnownDeviceSnapshot) -> tuple[bytes, int, int, bytes, int, int]:
        rt = self.runtime
        acct = getattr(rt, "account", None)
        bmk_fn = getattr(acct, "ble_mesh_keys", None) if acct is not None else None
        bmk: Mapping[str, Any] = (bmk_fn() if callable(bmk_fn) else None) or {}
        did_home: dict[str, str] = {}
        all_homes: set[str] = set()
        if acct is not None and callable(getattr(acct, "devices", None)):
            for dev in acct.devices() or ():
                ddid = str(getattr(dev, "did", "") or "")
                extra = getattr(dev, "extra", None)
                dhome = str(
                    getattr(dev, "home", "")
                    or (extra.get("home") if isinstance(extra, Mapping) else "")
                    or ""
                ).strip()
                if ddid:
                    did_home[ddid] = dhome
                if dhome:
                    all_homes.add(dhome)

        target_row = bmk.get(snap.old_did) if isinstance(bmk.get(snap.old_did), Mapping) else None
        if target_row is None:
            for row in bmk.values():
                if isinstance(row, Mapping) and _util.norm_mac_colon(str(row.get("mac") or "")) == snap.mac:
                    target_row = row
                    break

        snap_home = str(snap.home or did_home.get(snap.old_did) or "").strip()
        rows_to_scan: list[Mapping[str, Any]] = []
        if target_row is not None:
            rows_to_scan.append(target_row)
        for rdid, r in bmk.items():
            if not isinstance(r, Mapping) or r is target_row:
                continue
            rhome = did_home.get(str(rdid), "")
            if snap_home:
                if rhome and rhome != snap_home:
                    continue
                if not rhome and len(all_homes) > 1:
                    continue
            elif len(all_homes) > 1:
                continue
            rows_to_scan.append(r)

        net_key = app_key = b""
        nk_idx = ak_idx = iv_index = pdid = 0
        iv_found = False
        for row in rows_to_scan:
            if not net_key:
                nk, nidx, _ = _parse_key_hex_and_idx(row.get("net_key"), 0)
                if nk:
                    net_key, nk_idx = nk, nidx
            if not app_key:
                ak, aidx, bind_idx = _parse_key_hex_and_idx(row.get("app_key"), 0)
                if ak:
                    app_key, ak_idx = ak, aidx
                    if bind_idx is not None and not net_key:
                        nk_idx = bind_idx
            if not iv_found and row.get("iv_index") is not None:
                with contextlib.suppress(TypeError, ValueError):
                    iv_index = int(row["iv_index"]) & 0xFFFFFFFF
                    iv_found = True

        pool, _ = find_mesh_pool_and_transport(rt)
        state = getattr(pool, "state", None)
        allow_pool_fallback = len(all_homes) <= 1
        if state is not None and allow_pool_fallback:
            if not net_key and isinstance(getattr(state, "net_key", None), (bytes, bytearray)):
                if len(state.net_key) == 16:
                    net_key = bytes(state.net_key)
            if not app_key and isinstance(getattr(state, "app_key", None), (bytes, bytearray)):
                if len(state.app_key) == 16:
                    app_key = bytes(state.app_key)
            if not iv_found:
                raw_iv = getattr(state, "tx_iv_index", None)
                if raw_iv is None:
                    raw_iv = getattr(state, "iv_index", None)
                if isinstance(raw_iv, int) and not isinstance(raw_iv, bool):
                    iv_index = raw_iv & 0xFFFFFFFF

        if target_row is not None:
            with contextlib.suppress(TypeError, ValueError):
                pdid = int(target_row.get("pdid") or 0)
        if pdid <= 0:
            cands_fn = getattr(rt, "ble_discovered_candidates", None)
            if callable(cands_fn):
                with contextlib.suppress(Exception):
                    for cand in cands_fn() or ():
                        if (
                            isinstance(cand, Mapping)
                            and _util.norm_mac_colon(str(cand.get("mac") or "")) == snap.mac
                        ):
                            pdid = int(cand.get("product_id") or cand.get("pdid") or 0)
                            if pdid > 0:
                                break
        if pdid <= 0 and acct is not None and callable(getattr(acct, "devices", None)):
            for dev in acct.devices() or ():
                if str(getattr(dev, "did", "") or "") == snap.old_did or (
                    _util.norm_mac_colon(getattr(dev, "mac", "") or "") == snap.mac
                ):
                    raw_dev = getattr(dev, "raw", None)
                    cand_pdid = getattr(dev, "pdid", None) or (
                        raw_dev.get("pdid") if isinstance(raw_dev, Mapping) else 0
                    )
                    with contextlib.suppress(TypeError, ValueError):
                        pdid = int(cand_pdid or 0)
                    if pdid > 0:
                        break
        return net_key, nk_idx, iv_index, app_key, ak_idx, pdid
    def _iter_router_rpc_configs(self, *, preferred_room: str = "") -> list[tuple[str, dict[str, Any]]]:
        rt = self.runtime
        opt_fn = getattr(rt, "option", None)
        if not callable(opt_fn):
            return []
        default_kh = str(getattr(getattr(rt, "router_ble", None), "_known_hosts", "") or "")
        out: list[tuple[str, dict[str, Any]]] = []
        seen: set[tuple[str, int]] = set()

        def _append(label: str, row: Any, *, gate_key: str) -> None:
            if not isinstance(row, Mapping):
                return
            if gate_key == "control_enabled":
                if not bool(row.get("control_enabled", True)):
                    return
            elif not bool(row.get("enabled", True)):
                return
            host = str(row.get("host") or row.get("ssh_host") or "").strip()
            if not host:
                return
            try:
                port = int(row.get("port") or row.get("ssh_port") or 22)
            except (TypeError, ValueError):
                port = 22
            if (host, port) in seen:
                return
            seen.add((host, port))
            cfg = dict(row)
            if default_kh and not cfg.get("known_hosts"):
                cfg["known_hosts"] = default_kh
            out.append((label or host, cfg))

        proxies = opt_fn("ble_ssh_proxies")
        if isinstance(proxies, Iterable) and not isinstance(proxies, (str, bytes, Mapping)):
            for row in proxies:
                if isinstance(row, Mapping):
                    label = str(row.get("name") or row.get("proxy_id") or row.get("host") or "")
                    _append(label, row, gate_key="control_enabled")
        cssh = opt_fn("central_ssh")
        if isinstance(cssh, Mapping):
            raw_cssh = cssh.get("central_ssh") if "central_ssh" in cssh else cssh
            if isinstance(raw_cssh, Mapping) and bool(raw_cssh.get("enabled", False)):
                _append("central_ssh", raw_cssh, gate_key="enabled")
        want_room = str(preferred_room or "").strip().lower()
        if want_room and len(out) > 1:
            out.sort(
                key=lambda item: 0
                if str(item[1].get("room") or item[1].get("area") or "").strip().lower() == want_room
                else 1
            )
        return out

    async def _try_mesh_v1_secure_provision(
        self, snap: KnownDeviceSnapshot
    ) -> tuple[ProvisionResult | None, str]:
        net_key, nk_idx, iv_index, app_key, ak_idx, pdid = self._resolve_mesh_v1_params(snap)
        router_cfgs = self._iter_router_rpc_configs(preferred_room=snap.room)
        if len(net_key) != 16 or pdid <= 0 or not router_cfgs:
            return None, ""

        mod = sys.modules[__name__]
        pool, _ = find_mesh_pool_and_transport(self.runtime)
        ble_adapter = getattr(getattr(self.runtime, "stack", None), "ble", None)
        sessions: list[tuple[str, Any, float]] = []
        if pool is not None:
            for pkey, rssi, atype in mod.select_best_esphome_proxies(
                pool, snap.mac, did=snap.old_did, ble_adapter=ble_adapter
            )[:3]:
                sessions.append(
                    (
                        pkey,
                        mod.EspHomeGattSession(pool, pkey, snap.mac, address_type=atype),
                        8.0 if rssi <= -999 else 15.0,
                    )
                )
        if mod.BleakClient is not None:
            sessions.append(("local_bleak", mod.BleakGattSession(snap.mac), 15.0))
        if not sessions:
            return None, ""

        last_res: ProvisionResult | None = None
        errs: list[str] = []
        rpc_err_tokens = ("cloud error", "router", "ssh", "miio_client")
        rpc_cls = mod.RouterMiioCloudRpc
        prov_fn = mod.async_provision_mesh_secure
        for router_label, rcfg in router_cfgs[:2]:
            saw_rpc_err = False
            try:
                async with rpc_cls.from_router_config(rcfg) as rpc:
                    for proxy_label, sess, conn_to in sessions:
                        try:
                            res = await prov_fn(
                                session=sess,
                                cloud_rpc=rpc,
                                mac=snap.mac,
                                pdid=pdid,
                                net_key=net_key,
                                net_key_index=nk_idx,
                                iv_index=iv_index,
                                default_app_key=app_key,
                                default_app_key_index=ak_idx,
                                connect_timeout=conn_to,
                            )
                        except Exception as exc:
                            err_msg = str(exc) or exc.__class__.__name__
                            self._warn_once_per_change(
                                ("prov_exc", snap.mac, router_label, proxy_label),
                                err_msg,
                                "Mesh 1.0 secure provision failed (%s / %s -> %s): %s",
                                router_label,
                                proxy_label,
                                snap.mac,
                                err_msg,
                            )
                            errs.append(f"{proxy_label}:{err_msg}")
                            if any(tok in err_msg.lower() for tok in rpc_err_tokens):
                                saw_rpc_err = True
                            continue
                        last_res = res
                        if res.ok or res.device_confirmed:
                            return res, f"{router_label}/{proxy_label}"
                        err_msg = res.error or "mesh_v1_prov_failed"
                        self._warn_once_per_change(
                            ("prov_res", snap.mac, router_label, proxy_label),
                            err_msg,
                            "Mesh 1.0 secure provision failed (%s / %s -> %s): %s",
                            router_label,
                            proxy_label,
                            snap.mac,
                            err_msg,
                        )
                        errs.append(f"{proxy_label}:{err_msg}")
                        if any(tok in err_msg.lower() for tok in rpc_err_tokens):
                            saw_rpc_err = True
                if not saw_rpc_err:
                    break
            except Exception as exc:
                err_msg = str(exc) or exc.__class__.__name__
                self._warn_once_per_change(
                    ("router_rpc", snap.mac, router_label),
                    err_msg,
                    "Router cloud RPC %s unavailable for %s: %s",
                    router_label,
                    snap.mac,
                    err_msg,
                )
                errs.append(f"{router_label}:{err_msg}")

        if errs:
            self._set_pending_state(snap.mac, stage="mesh_v1_prov_failed", last_error=" | ".join(errs)[:240])
            self._schedule_save()
        return last_res, ""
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
    async def _probe_live_mesh_prop(self, did: str, siid: int, piid: int) -> bool:
        """Query the device directly via ``EspHomeMeshTransport.get_props`` (no cloud cache)."""
        _pool, mesh_tr = find_mesh_pool_and_transport(self.runtime)
        tr_get = getattr(mesh_tr, "get_props", None) if mesh_tr is not None else None
        if not callable(tr_get):
            return False
        from unihome.core.types import PropKey

        with contextlib.suppress(Exception):
            pvs = await tr_get([PropKey(did, siid, piid)])
            return bool(pvs and any(getattr(pv, "code", -1) == 0 for pv in pvs))
        return False
    async def _probe_direct_live_transports(self, did: str, siid: int, piid: int) -> bool:
        """Probe only non-shadow local transports (Mesh, Central Hub, LAN, Gateway Root, XiaomiHub Link RPC)."""
        if await self._probe_live_mesh_prop(did, siid, piid):
            return True
        from unihome.core.types import PropKey

        stack = getattr(self.runtime, "stack", None)
        transports = (
            getattr(stack, "transports", None)
            or getattr(getattr(stack, "router", None), "transports", None)
            or ()
        )
        direct_kinds = {"central_mips", "miio_lan", "gateway_root", "xiaomihub"}
        for tr in transports:
            raw_kind = getattr(tr, "kind", "")
            kind = str(getattr(raw_kind, "value", raw_kind) or "").strip().lower()
            if kind not in direct_kinds:
                continue
            if kind == "xiaomihub":
                link_fn = getattr(tr, "_link", None)
                if not callable(link_fn) or link_fn() is None:
                    continue
            can_reach = getattr(tr, "can_reach", None)
            if callable(can_reach):
                with contextlib.suppress(Exception):
                    if not can_reach(did):
                        continue
            tr_get = getattr(tr, "get_props", None)
            if not callable(tr_get):
                continue
            with contextlib.suppress(Exception):
                params = inspect.signature(tr_get).parameters
                if kind == "gateway_root" and "allow_active_mesh" in params:
                    pvs = await tr_get([PropKey(did, siid, piid)], allow_active_mesh=True)
                elif kind == "gateway_root":
                    bridge = getattr(tr, "bridge", None)
                    fresh_fn = getattr(bridge, "fresh", None)
                    if callable(fresh_fn) and fresh_fn((did, siid, piid)):
                        continue
                    pvs = await tr_get([PropKey(did, siid, piid)])
                else:
                    pvs = await tr_get([PropKey(did, siid, piid)])
                if pvs and any(getattr(pv, "code", -1) == 0 for pv in pvs):
                    return True
        return False
    async def _verify_quiet_pending_alive(self, mac: str, snap: KnownDeviceSnapshot) -> bool:
        """Clear a suspected pending reset when zero unprovisioned ads exist and the device answers live."""
        rec = self._pending_reset_macs.get(mac)
        if not isinstance(rec, Mapping):
            return False
        stage = str(rec.get("stage") or "detected")
        if stage not in _SUSPECTED_RESET_STAGES:
            return False
        hit = self._find_known_by_mac(mac)
        probe_did = str(rec.get("target_did") or "").strip() or (hit[0] if hit is not None else "") or snap.old_did
        probe_info = hit[1] if hit is not None else None
        if not probe_did:
            return False
        hub_devs = getattr(getattr(self.runtime, "hub", None), "devices", None)
        hub_info = hub_devs.get(probe_did) if isinstance(hub_devs, Mapping) else None
        if hub_info is not None and not is_ble_or_mesh_device(hub_info):
            self._pending_reset_macs.pop(mac, None)
            self._snapshots.pop(mac, None)
            self._clear_mac_runtime_state(mac)
            self._sync_mesh_reset_state(probe_did, False, notify=True)
            self._schedule_save()
            return True
        spec = await self._ensure_spec(probe_did)
        siid, piid = self._pick_live_read_prop(spec)
        self._sync_mesh_reset_state(probe_did, False, notify=False)
        alive = await self._probe_direct_live_transports(probe_did, siid, piid)
        if not alive:
            rec_ts = float(rec.get("ts") or 0.0)
            mono_ts = float(rec.get("mono_ts") or 0.0)
            info_obj = probe_info if probe_info is not None else hub_info
            if (
                (mono_ts <= 0.0 or (rec_ts > 0.0 and (time.time() - rec_ts) >= _QUIET_CLOUD_ONLINE_CLEAR_AGE_S))
                and getattr(info_obj, "online", None) is True
            ):
                alive = await self._verify_live_read(probe_did, spec)
        if not alive:
            self._sync_mesh_reset_state(probe_did, True, notify=False)
            return False
        self._sync_mesh_reset_state(probe_did, False, notify=True)
        if snap.old_did and snap.old_did != probe_did:
            self._sync_mesh_reset_state(snap.old_did, False, notify=True)
        self._pending_reset_macs.pop(mac, None)
        self._clear_mac_runtime_state(mac)
        self._schedule_save()
        return True
    async def _verify_live_read(self, did: str, spec: Any) -> bool:
        """Read one live property preferring direct Mesh RPC, else bypassing hub cache."""
        hub = getattr(self.runtime, "hub", None)
        dev_fn = getattr(hub, "device", None)
        hub_devs = getattr(hub, "devices", None)
        info = dev_fn(did) if callable(dev_fn) else (hub_devs.get(did) if isinstance(hub_devs, Mapping) else None)
        if info is not None and is_sleepy_or_passive_device(info, spec):
            return True
        siid, piid = self._pick_live_read_prop(spec)
        get_props = getattr(hub, "get_props", None)
        _pool, mesh_tr = find_mesh_pool_and_transport(self.runtime)
        tr_get = getattr(mesh_tr, "get_props", None) if mesh_tr is not None else None
        if not callable(get_props) and not callable(tr_get):
            return not self._require_live_read
        from unihome.core.types import PropKey

        for attempt in range(2):
            if callable(tr_get) and await self._probe_live_mesh_prop(did, siid, piid):
                return True
            if callable(get_props):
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
    async def _apply_cloud_meta_and_room(
        self,
        snap: KnownDeviceSnapshot,
        restored_did: str,
        restored_info: Any | None,
        *,
        orig_cloud_name: str | None = None,
        orig_subclass_id: int | None = None,
        want_items: Iterable[str] | None = None,
    ) -> tuple[list[str], set[str]]:
        acct = getattr(self.runtime, "account", None)
        if acct is None or not restored_did:
            return [], set()

        items_filter = {str(x) for x in want_items if str(x)} if want_items is not None else None
        failed: list[str] = []
        perm_skipped: set[str] = set()

        info_name = (
            orig_cloud_name
            if orig_cloud_name is not None
            else (str(getattr(restored_info, "name", "") or "") if restored_info is not None else "")
        )
        want_rename = (
            (items_filter is None or "rename" in items_filter)
            and bool(snap.name)
            and (items_filter is not None or info_name != snap.name)
        )
        want_sub = (
            (items_filter is None or "subclass" in items_filter)
            and snap.subclass_id is not None
            and (items_filter is not None or orig_subclass_id != snap.subclass_id)
        )
        restore_meta_fn = getattr(acct, "async_restore_cloud_device_metadata", None)
        if (want_rename or want_sub) and callable(restore_meta_fn):
            meta_res: Any = None
            meta_exc = False
            try:
                meta_res = await restore_meta_fn(
                    restored_did,
                    name=snap.name if want_rename else "",
                    subclass_id=snap.subclass_id if want_sub else None,
                )
            except Exception:
                meta_exc = True
                _LOG.debug("self-heal cloud metadata restore failed for %s", restored_did, exc_info=True)
            if meta_exc or not isinstance(meta_res, Mapping):
                if want_rename:
                    failed.append("rename")
                if want_sub:
                    failed.append("subclass")
            else:
                rename_ok = (
                    bool(meta_res.get("renamed"))
                    if "renamed" in meta_res
                    else bool(meta_res.get("ok"))
                )
                if "subclass_restored" in meta_res:
                    sub_ok = bool(meta_res.get("subclass_restored"))
                elif "subclass_updated" in meta_res:
                    sub_ok = bool(meta_res.get("subclass_updated"))
                else:
                    sub_ok = bool(meta_res.get("ok"))
                if want_rename and not rename_ok:
                    failed.append("rename")
                if want_sub and not sub_ok:
                    failed.append("subclass")
        elif want_rename:
            call_fn = getattr(getattr(acct, "api", None), "_call", None)
            if callable(call_fn):
                try:
                    rename_res = await _util.maybe_await(
                        call_fn("/v2/device/rename", {"did": restored_did, "newName": snap.name})
                    )
                    if isinstance(rename_res, Mapping) and rename_res.get("code", 0) != 0:
                        failed.append("rename")
                except Exception:
                    failed.append("rename")
                    _LOG.debug("self-heal legacy rename failed for %s", restored_did, exc_info=True)

        want_room = (items_filter is None or "room" in items_filter) and bool(snap.room_id or snap.room)
        if want_room:
            restore_room_fn = getattr(acct, "async_restore_cloud_device_room", None)
            record_room_fn = getattr(acct, "async_record_device_room", None)
            if callable(restore_room_fn):
                room_res: Any = None
                room_exc = False
                try:
                    room_res = await restore_room_fn(
                        restored_did,
                        home_id=snap.home_id,
                        home_name=snap.home,
                        room_id=snap.room_id,
                        room_name=snap.room,
                    )
                except Exception:
                    room_exc = True
                    _LOG.debug("self-heal cloud room restore failed for %s", restored_did, exc_info=True)
                if not room_exc and isinstance(room_res, Mapping) and room_res.get("ok"):
                    if callable(record_room_fn):
                        with contextlib.suppress(Exception):
                            await _util.maybe_await(
                                record_room_fn(
                                    restored_did,
                                    str(room_res.get("room_name") or snap.room),
                                    snap.home,
                                )
                            )
                else:
                    reason = (
                        str(room_res.get("reason") or "room_restore_failed")
                        if isinstance(room_res, Mapping)
                        else "room_restore_failed"
                    )
                    if reason in _PERMANENT_ROOM_SKIP_REASONS:
                        perm_skipped.add("room")
                    else:
                        failed.append("room")
            elif snap.room and callable(record_room_fn):
                with contextlib.suppress(Exception):
                    await _util.maybe_await(record_room_fn(restored_did, snap.room, snap.home))

        return list(dict.fromkeys(failed)), perm_skipped
    async def _retry_pending_metadata(self, *, force: bool = False) -> list[dict[str, Any]]:
        _ = force
        if not self._pending_reset_macs or getattr(self.runtime, "_stopped", False):
            return []
        acct = getattr(self.runtime, "account", None)
        if acct is None:
            return []
        retried: list[dict[str, Any]] = []
        changed = False
        for mac in list(self._pending_reset_macs):
            async with self._mac_restore_lock(mac):
                rec = self._pending_reset_macs.get(mac)
                if not isinstance(rec, Mapping) or rec.get("stage") != "metadata_pending":
                    continue
                snap = self._snapshots.get(mac)
                hit = self._find_known_by_mac(mac)
                restored_did = str(rec.get("target_did") or "").strip() or (hit[0] if hit else "")
                restored_info = hit[1] if hit else None
                items = [str(x) for x in (rec.get("pending_meta_items") or ()) if str(x)]
                retries = int(rec.get("meta_retries") or 0)
                gw_label = str(rec.get("gateway") or "mi_home_app")
                if snap is None or not restored_did or not items:
                    self._pending_reset_macs.pop(mac, None)
                    self._clear_mac_runtime_state(mac)
                    changed = True
                    continue
                if retries >= _MAX_META_RETRIES:
                    self._pending_reset_macs.pop(mac, None)
                    self._clear_mac_runtime_state(mac)
                    if restored_did != snap.old_did:
                        self._snapshots.pop(mac, None)
                    self._history.append({
                        "ts": int(time.time()),
                        "mac": snap.mac,
                        "old_did": snap.old_did,
                        "did": restored_did,
                        "name": snap.name,
                        "room": snap.room,
                        "gateway": gw_label,
                        "flex_restored": True,
                        "device_restored": True,
                        "metadata_pending": items,
                        "metadata_exhausted": True,
                        "retries": retries,
                        "ok": False,
                    })
                    changed = True
                    continue
                failed_retryable, _perm = await self._apply_cloud_meta_and_room(
                    snap, restored_did, restored_info, want_items=items
                )
                if not failed_retryable:
                    self._pending_reset_macs.pop(mac, None)
                    self._clear_mac_runtime_state(mac)
                    if restored_did != snap.old_did:
                        self._snapshots.pop(mac, None)
                    entry = {
                        "ts": int(time.time()),
                        "mac": snap.mac,
                        "old_did": snap.old_did,
                        "did": restored_did,
                        "name": snap.name,
                        "room": snap.room,
                        "gateway": gw_label,
                        "flex_restored": True,
                        "device_restored": True,
                        "metadata_retried": True,
                        "metadata_pending": [],
                        "ok": True,
                    }
                    self._history.append(entry)
                    retried.append(entry)
                    changed = True
                else:
                    next_retries = retries + 1
                    pending_items = sorted(set(failed_retryable))
                    if next_retries >= _MAX_META_RETRIES:
                        self._pending_reset_macs.pop(mac, None)
                        self._clear_mac_runtime_state(mac)
                        if restored_did != snap.old_did:
                            self._snapshots.pop(mac, None)
                        self._history.append({
                            "ts": int(time.time()),
                            "mac": snap.mac,
                            "old_did": snap.old_did,
                            "did": restored_did,
                            "name": snap.name,
                            "room": snap.room,
                            "gateway": gw_label,
                            "flex_restored": True,
                            "device_restored": True,
                            "metadata_pending": pending_items,
                            "metadata_exhausted": True,
                            "retries": next_retries,
                            "ok": False,
                        })
                    else:
                        self._pending_reset_macs[mac] = {
                            "ts": float(rec.get("ts") or time.time()),
                            "stage": "metadata_pending",
                            "target_did": restored_did,
                            "pending_meta_items": pending_items,
                            "meta_retries": next_retries,
                            "gateway": gw_label,
                            "last_error": f"metadata_pending:{','.join(pending_items)}",
                        }
                    changed = True
        if changed:
            self._schedule_save()
        if retried:
            self._push_devices()
        return retried
    async def _verify_registered_pending(
        self,
        mac: str,
        snap: KnownDeviceSnapshot,
        *,
        discovered_reset: bool,
    ) -> dict[str, Any] | None:
        if discovered_reset:
            return None
        rec = self._pending_reset_macs.get(mac)
        if not isinstance(rec, Mapping) or rec.get("stage") in ("metadata_pending", "rebound"):
            return None
        target_did = str(rec.get("target_did") or "").strip()
        hit = self._find_known_by_mac(mac)
        probe_did = target_did or (hit[0] if hit is not None else "") or snap.old_did
        probe_info = hit[1] if hit is not None else None
        if not probe_did:
            return None
        spec = await self._ensure_spec(probe_did)
        self._sync_mesh_reset_state(probe_did, False, notify=False)
        if not await self._verify_live_read(probe_did, spec):
            self._sync_mesh_reset_state(probe_did, True, notify=False)
            return None
        stage = str(rec.get("stage") or "detected")
        if stage in ("device_confirmed_cloud_pending", "bind_unconfirmed", "live_read_failed", "ha_pending"):
            entry = await self._complete_restore(
                snap, probe_did, probe_info, str(rec.get("gateway") or "mi_home_app")
            )
            if entry is not None:
                return entry
        self._sync_mesh_reset_state(probe_did, False, notify=True)
        if snap.old_did and snap.old_did != probe_did:
            self._sync_mesh_reset_state(snap.old_did, False, notify=True)
        self._pending_reset_macs.pop(mac, None)
        self._schedule_save()
        return None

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
        restored_extra = getattr(restored_info, "extra", None) if restored_info is not None else None
        orig_subclass_id = (
            _coerce_subclass_id(restored_extra.get("subclass_id"))
            if isinstance(restored_extra, Mapping)
            else None
        )
        if restored_info is not None and callable(getattr(rt.hub, "merge_devices", None)):
            if snap.name:
                restored_info.name = snap.name
            extra = getattr(restored_info, "extra", None)
            if isinstance(extra, dict) and snap.room:
                extra["room"] = snap.room
            if isinstance(extra, dict) and snap.home:
                extra.setdefault("home", snap.home)
            if isinstance(extra, dict) and snap.subclass_id is not None:
                extra["subclass_id"] = snap.subclass_id
            with contextlib.suppress(Exception):
                rt.hub.merge_devices(None, [restored_info])

        hub_info = rt.hub.device(restored_did) if hasattr(rt.hub, "device") else None
        if hub_info is not None:
            if snap.name:
                hub_info.name = snap.name
            if isinstance(getattr(hub_info, "extra", None), dict):
                if snap.room:
                    hub_info.extra["room"] = snap.room
                if snap.subclass_id is not None:
                    hub_info.extra["subclass_id"] = snap.subclass_id

        failed_retryable, _perm_skipped = await self._apply_cloud_meta_and_room(
            snap, restored_did, restored_info, orig_cloud_name=orig_cloud_name, orig_subclass_id=orig_subclass_id
        )
        self._last_meta_failures[snap.mac] = failed_retryable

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
            pending_dids: list[str] = []
            for mac, rec in self._pending_reset_macs.items():
                if isinstance(rec, Mapping):
                    for candidate_did in (rec.get("old_did"), rec.get("target_did")):
                        cdid = str(candidate_did or "").strip()
                        if cdid:
                            pending_dids.append(cdid)
                snap = self._snapshots.get(mac)
                if snap is not None and snap.old_did:
                    pending_dids.append(snap.old_did)
            sync_res = await _call_incremental_refresh(inc_fn, pending_dids)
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
        return await self._async_restore_rebound_devices_locked(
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
            discovered_reset_macs: set[str] = set()
            cands_fn = getattr(rt, "ble_discovered_candidates", None)
            if callable(cands_fn):
                with contextlib.suppress(Exception):
                    for cand in cands_fn() or ():
                        if isinstance(cand, Mapping) and cand.get("factory_reset") and cand.get("mac"):
                            cmac = _util.norm_mac_colon(str(cand["mac"]))
                            if cmac:
                                discovered_reset_macs.add(cmac)
                                cand_ts = cand.get("last_seen")
                                if isinstance(cand_ts, (int, float)) and not isinstance(cand_ts, bool):
                                    prev_ts = self._last_beacon_ts.get(cmac, -1.0)
                                    if float(cand_ts) > prev_ts:
                                        self._last_beacon_ts[cmac] = float(cand_ts)
                                        self._prune_beacon_ts(float(cand_ts))
                                        if prev_ts >= 0.0:
                                            self._mac_gatt_attempts.pop(cmac, None)
                                if cmac not in self._pending_reset_macs or cmac not in self._snapshots:
                                    self.note_reset_detected(cmac)
            if norm_target and not self._has_fresh_registered_evidence(norm_target):
                if norm_target not in self._pending_reset_macs or norm_target not in self._snapshots:
                    self.note_reset_detected(norm_target)
            now = time.monotonic()
            has_active_pending = any(
                not (isinstance(rec, Mapping) and rec.get("stage") == "metadata_pending")
                for rec in self._pending_reset_macs.values()
            )
            should_scan = bool(
                force
                or norm_target
                or has_active_pending
                or discovered_reset_macs
                or self._has_recent_offline_mesh_switch(now)
            )
            hits_by_mac = await self._scan_with_retry(norm_target) if should_scan else {}
            snaps = self.refresh_known_snapshots()
            meta_retried = await self._retry_pending_metadata(force=force)
            if not snaps:
                rebound_healed = await self._sync_and_restore_pending_rebounds(force=force)
                combined_healed = [*meta_retried, *rebound_healed]
                rebound_macs = {h["mac"] for h in combined_healed}
                return {
                    "ok": True,
                    "scanned_unprovisioned": len(hits_by_mac),
                    "healed_count": len(combined_healed),
                    "healed": combined_healed,
                    "pending_manual": self._pending_manual_rows(exclude_macs=rebound_macs),
                    "history": self.history_list(),
                }

            now = time.monotonic()
            if self._mac_cooldown:
                for expired_mac in [
                    m for m in list(self._mac_cooldown) if not self._is_mac_on_cooldown(m, now)
                ]:
                    self._mac_cooldown.pop(expired_mac, None)
            healed: list[dict[str, Any]] = list(meta_retried)
            healed_macs: set[str] = {str(h["mac"]) for h in healed if h.get("mac")}
            gw_attempted_macs: set[str] = set()
            registered_verify_macs: set[str] = set()
            for mac, hits in hits_by_mac.items():
                if norm_target and mac != norm_target:
                    continue
                pending_rec = self._pending_reset_macs.get(mac)
                if isinstance(pending_rec, Mapping) and pending_rec.get("stage") == "metadata_pending":
                    continue
                snap = snaps.get(mac)
                if snap is None:
                    continue
                if self._has_fresh_registered_evidence(mac):
                    registered_verify_macs.add(mac)
                    continue
                cur_now = time.monotonic()
                if not force and self._is_mac_on_cooldown(mac, cur_now):
                    continue
                gw_attempted_macs.add(mac)
                chosen = await self._provision_via_best_gateway(hits)
                if chosen is None:
                    continue
                self._record_mac_attempt(mac, time.monotonic())
                restored_did, restored_info = await self._refresh_and_find_did(snap)
                if not restored_did or restored_info is None:
                    self._set_pending_state(mac, stage="bind_unconfirmed", last_error="cloud_rejoin_unconfirmed")
                    self._schedule_save()
                    continue
                entry = await self._complete_restore(snap, restored_did, restored_info, chosen.gw_name)
                if entry is None:
                    continue
                healed.append(entry)
                healed_macs.add(mac)
                _LOG.info(
                    "Self-healed reset BLE Mesh device %s (%s -> %s) via %s (room=%s, flex=%s)",
                    snap.name,
                    snap.old_did,
                    restored_did,
                    chosen.gw_name,
                    snap.room,
                    entry["flex_restored"],
                )

            v1_candidates: list[str]
            if norm_target:
                v1_candidates = [norm_target] if (norm_target in snaps and norm_target not in healed_macs) else []
            else:
                v1_candidates = [
                    m
                    for m in snaps
                    if m not in healed_macs and (m in self._pending_reset_macs or m in discovered_reset_macs)
                ]
            for mac in v1_candidates:
                pending_rec = self._pending_reset_macs.get(mac)
                if isinstance(pending_rec, Mapping) and pending_rec.get("stage") == "metadata_pending":
                    continue
                snap = snaps.get(mac)
                if snap is None:
                    continue
                if self._has_fresh_registered_evidence(mac):
                    self._warn_once_per_change(
                        ("fresh_reg_block", mac),
                        snap.name,
                        "Blocking Mesh 1.0 re-provision for %s (%s): fresh registered=1 / 0x1828 evidence present; verifying cloud & live state",
                        snap.name,
                        mac,
                    )
                    registered_verify_macs.add(mac)
                    continue
                cur_now = time.monotonic()
                if not force and self._is_mac_on_cooldown(mac, cur_now):
                    continue
                if not force and self._mac_gatt_attempts.get(mac, 0) >= _MAX_GATT_RETRIES:
                    continue
                self._record_mac_attempt(mac, cur_now)
                self._mac_gatt_attempts[mac] = self._mac_gatt_attempts.get(mac, 0) + 1
                res, gw_label = await self._try_mesh_v1_secure_provision(snap)
                if res is None or not (res.ok or res.device_confirmed):
                    continue
                if res.device_confirmed and not res.cloud_done_confirmed:
                    self._set_pending_state(
                        mac,
                        stage="device_confirmed_cloud_pending",
                        target_did=res.did,
                        last_error=res.error[:120],
                    )
                    await self.async_save()
                restored_did, restored_info = await self._refresh_and_find_did(
                    snap, extra_dids=(res.did, snap.old_did)
                )
                if not restored_did or restored_info is None:
                    self._set_pending_state(
                        mac,
                        stage="device_confirmed_cloud_pending"
                        if (res.device_confirmed and not res.cloud_done_confirmed)
                        else "bind_unconfirmed",
                        target_did=res.did,
                        last_error="cloud_rejoin_unconfirmed",
                    )
                    self._schedule_save()
                    continue
                entry = await self._complete_restore(snap, restored_did, restored_info, gw_label)
                if entry is None:
                    continue
                healed.append(entry)
                healed_macs.add(mac)
                _LOG.info(
                    "Self-healed reset Mesh 1.0 device %s (%s -> %s) via %s (room=%s, flex=%s)",
                    snap.name,
                    snap.old_did,
                    restored_did,
                    gw_label,
                    snap.room,
                    entry["flex_restored"],
                )
            for mac in gw_attempted_macs:
                if mac not in healed_macs and mac not in self._mac_cooldown:
                    self._record_mac_attempt(mac, time.monotonic())

            if self._pending_reset_macs:
                for entry in await self._sync_and_restore_pending_rebounds(
                    force=force or bool(registered_verify_macs)
                ):
                    if entry.get("mac") not in healed_macs:
                        healed.append(entry)
                        healed_macs.add(str(entry["mac"]))
            cleared_false_positive = False
            for mac in sorted(registered_verify_macs):
                if mac in healed_macs or mac not in self._pending_reset_macs:
                    continue
                snap = snaps.get(mac)
                if snap is None:
                    continue
                was_in_pending = mac in self._pending_reset_macs
                entry = await self._verify_registered_pending(
                    mac, snap, discovered_reset=mac in discovered_reset_macs
                )
                if entry is not None and entry.get("mac") not in healed_macs:
                    healed.append(entry)
                    healed_macs.add(str(entry["mac"]))
                elif was_in_pending and mac not in self._pending_reset_macs:
                    cleared_false_positive = True
            for mac in list(self._pending_reset_macs):
                if (
                    mac in healed_macs
                    or mac in registered_verify_macs
                    or mac in hits_by_mac
                    or mac in discovered_reset_macs
                ):
                    continue
                snap = snaps.get(mac) or self._snapshots.get(mac)
                if snap is None:
                    continue
                if await self._verify_quiet_pending_alive(mac, snap):
                    cleared_false_positive = True
            if healed or cleared_false_positive:
                self._push_devices()
            return {
                "ok": True,
                "scanned_unprovisioned": len(hits_by_mac),
                "healed_count": len(healed),
                "healed": healed,
                "pending_manual": self._pending_manual_rows(exclude_macs=healed_macs),
                "history": self.history_list(),
            }
