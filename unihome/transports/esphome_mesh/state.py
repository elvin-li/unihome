"""Persisted Mesh state: SEQ/IV tracking, learned rules, 0x7E88 RPL isolation & +64 stride."""
from __future__ import annotations



import asyncio
import contextlib
import json
import logging
import math
import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from unihome.ble.mibeacon import normalize_mac
from unihome.core._io import atomic_write_bytes

_LOG = logging.getLogger(__name__)
CONTROLLER_RPL_DEFAULT = 0x7E88
STARTUP_SEQ_STRIDE = 64
SEQ_PERSIST_STEP = 32
SEQ_BLOCK_RESERVE = 4096
SEQ_REFILL_WATERMARK = 1024
_MAX_STATE_BYTES = 256 * 1024
_MAX_META_BYTES = 4 * 1024 * 1024
_META_DEBOUNCE_S = 60.0


class MeshSeqUnavailableError(RuntimeError):
    """Raised when Mesh SEQ allocation is paused due to storage failure or corruption."""



@dataclass(frozen=True, slots=True)
class MeshRule:
    """One MIoT-Spec property to Mesh opcode mapping rule."""

    siid: int
    piid: int
    fmt: str = "bool"
    index: int = 0
    notify: str = "C5"


@dataclass(slots=True)
class MeshDeviceSpec:
    """Persisted metadata and learned rules for one Mesh node."""

    did: str
    mac: str = ""
    pri_address: int = 0
    ele_num: int = 1
    pdid: int = 0
    model: str = ""
    category: str = "switch"
    proto: str = "auto"
    learned_proto: str = ""
    dev_key: bytes | None = field(default=None, repr=False)
    learned_rules: dict[tuple[int, int], MeshRule] = field(default_factory=dict)
    formats: dict[tuple[int, int], str] = field(default_factory=dict)
    prop_ranges: dict[tuple[int, int], tuple[float, float]] = field(default_factory=dict)
    mains_powered: bool | None = None


_SINGLE_LIGHT_CATEGORIES = frozenset({"light", "dimmer", "cct_light", "rgb_light"})
_SINGLE_LIGHT_SIG_PIIDS = {
    "824E": 2,
    "8260": 3,
    "8266": 3,
    "8278": 4,
}


def normalize_single_light_sig_rules(dev: MeshDeviceSpec) -> bool:
    """Relocate stale sub-element SIG light rules onto primary light service ``siid=2``."""
    if dev.category not in _SINGLE_LIGHT_CATEGORIES or not dev.learned_rules:
        return False
    changed = False
    for old_key, r in list(dev.learned_rules.items()):
        notify_u = r.notify.upper()
        default_piid = _SINGLE_LIGHT_SIG_PIIDS.get(notify_u)
        if default_piid is None:
            continue
        target_key = (2, default_piid)
        if old_key == target_key:
            continue
        dev.learned_rules.pop(old_key, None)
        dev.formats.pop(old_key, None)
        existing = dev.learned_rules.get(target_key)
        if existing is None or (existing.index == 0 and r.index > 0):
            eff_fmt = r.fmt or ("uint8" if default_piid == 2 else ("uint16" if default_piid == 3 else "uint32"))
            dev.learned_rules[target_key] = MeshRule(
                siid=target_key[0],
                piid=target_key[1],
                fmt=eff_fmt,
                index=r.index,
                notify=notify_u,
            )
            dev.formats[target_key] = eff_fmt
        changed = True
    return changed


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _serialize_payload(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


_atomic_write_bytes = atomic_write_bytes


def _read_json_capped_ex(
    path: Path, *, max_bytes: int = _MAX_STATE_BYTES
) -> tuple[str, dict[str, Any] | None, str]:
    try:
        st_l = os.lstat(path)
    except FileNotFoundError:
        return ("missing", None, "")
    except OSError as exc:
        return ("corrupt", None, str(exc))
    if stat.S_ISLNK(st_l.st_mode):
        return ("corrupt", None, "symlink not allowed")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return ("missing", None, "")
    except OSError as exc:
        return ("corrupt", None, str(exc))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return ("corrupt", None, "not a regular file")
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            part = os.read(fd, limit - total)
            if not part:
                break
            chunks.append(part)
            total += len(part)
        raw = chunks[0] if len(chunks) == 1 else b"".join(chunks)
    except OSError as exc:
        return ("corrupt", None, str(exc))
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    if not raw:
        return ("corrupt", None, "empty file")
    if len(raw) > max_bytes:
        return ("oversize", None, "file exceeds maximum size")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        return ("corrupt", None, f"invalid JSON: {exc}")
    if not isinstance(doc, dict):
        return ("corrupt", None, "JSON root is not an object")
    return ("ok", doc, "")


def _require_int(val: Any, field: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{field}: expected int, got {type(val).__name__}")
    return int(val)


def _parse_meta_fields(
    src_meta: dict[str, Any],
) -> tuple[dict[str, dict[str, float]] | None, dict[str, Any] | None, list[MeshDeviceSpec]]:
    seeds: dict[str, dict[str, float]] | None = None
    raw_seeds = src_meta.get("proxy_health_seeds")
    if raw_seeds is not None:
        if not isinstance(raw_seeds, dict):
            raise ValueError(f"proxy_health_seeds: expected dict, got {type(raw_seeds).__name__}")
        seeds = {
            str(k): {
                str(mk): float(mv)
                for mk, mv in v.items()
                if mk in ("rtt_ms", "ema_rssi", "success_rate")
                and isinstance(mv, (int, float))
                and not isinstance(mv, bool)
                and math.isfinite(mv)
            }
            for k, v in raw_seeds.items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        }
    stats: dict[str, Any] | None = None
    raw_stats = src_meta.get("runtime_stats")
    if raw_stats is not None:
        if not isinstance(raw_stats, dict):
            raise ValueError(f"runtime_stats: expected dict, got {type(raw_stats).__name__}")
        stats = dict(raw_stats)
    parsed_devices: list[MeshDeviceSpec] = []
    raw_devices = src_meta.get("devices")
    if raw_devices is not None:
        if not isinstance(raw_devices, list):
            raise ValueError(f"devices: expected list, got {type(raw_devices).__name__}")
        for idx_dev, item in enumerate(raw_devices):
            if not isinstance(item, dict):
                raise ValueError(f"devices[{idx_dev}]: expected dict, got {type(item).__name__}")
            raw_did = item.get("did")
            if not isinstance(raw_did, str) or not raw_did.strip():
                raise ValueError(f"devices[{idx_dev}].did: expected non-empty str")
            did = raw_did
            pri_address = (
                _require_int(item["pri_address"], f"devices[{idx_dev}].pri_address")
                if "pri_address" in item and item["pri_address"] is not None
                else 0
            )
            ele_num = (
                _require_int(item["ele_num"], f"devices[{idx_dev}].ele_num")
                if "ele_num" in item and item["ele_num"] is not None
                else 1
            )
            pdid = (
                _require_int(item["pdid"], f"devices[{idx_dev}].pdid")
                if "pdid" in item and item["pdid"] is not None
                else 0
            )
            rules: dict[tuple[int, int], MeshRule] = {}
            formats: dict[tuple[int, int], str] = {}
            raw_rules = item.get("learned_rules")
            if raw_rules is not None:
                if not isinstance(raw_rules, list):
                    raise ValueError(
                        f"devices[{idx_dev}].learned_rules: expected list, got {type(raw_rules).__name__}"
                    )
                for idx_r, raw_r in enumerate(raw_rules):
                    if not isinstance(raw_r, dict):
                        raise ValueError(
                            f"devices[{idx_dev}].learned_rules[{idx_r}]: expected dict, got {type(raw_r).__name__}"
                        )
                    siid = _require_int(raw_r.get("siid"), f"devices[{idx_dev}].learned_rules[{idx_r}].siid")
                    piid = _require_int(raw_r.get("piid"), f"devices[{idx_dev}].learned_rules[{idx_r}].piid")
                    fmt = str(raw_r.get("fmt") or "bool")
                    idx = (
                        _require_int(raw_r["index"], f"devices[{idx_dev}].learned_rules[{idx_r}].index")
                        if "index" in raw_r and raw_r["index"] is not None
                        else 0
                    )
                    notify = str(raw_r.get("notify") or "C5")
                    if siid > 0 and piid > 0:
                        rules[(siid, piid)] = MeshRule(siid=siid, piid=piid, fmt=fmt, index=idx, notify=notify)
                        formats[(siid, piid)] = fmt
            raw_mp = item.get("mains_powered")
            parsed_devices.append(
                MeshDeviceSpec(
                    did=did,
                    mac=str(item.get("mac") or ""),
                    pri_address=pri_address,
                    ele_num=max(1, min(16, ele_num)),
                    pdid=pdid,
                    model=str(item.get("model") or ""),
                    category=str(item.get("category") or "switch"),
                    proto=str(item.get("proto") or "auto"),
                    learned_proto=str(item.get("learned_proto") or ""),
                    learned_rules=rules,
                    formats=formats,
                    mains_powered=raw_mp if isinstance(raw_mp, bool) else None,
                )
            )
    return seeds, stats, parsed_devices


def _validate_seq_doc(doc: dict[str, Any]) -> tuple[bool, str]:
    raw_seq = doc.get("seq")
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq < 1 or raw_seq > 0xFFFFFF:
        return (False, "missing or invalid seq")
    is_v2 = doc.get("schema") == 2
    raw_iv = doc.get("iv_index")
    if is_v2 or "iv_index" in doc:
        if isinstance(raw_iv, bool) or not isinstance(raw_iv, int) or raw_iv < 0:
            return (False, "missing or invalid iv_index")
    raw_unicast = doc.get("unicast_address")
    if is_v2 or "unicast_address" in doc:
        if isinstance(raw_unicast, bool) or not isinstance(raw_unicast, int) or not (1 <= raw_unicast <= 0x7FFF):
            return (False, "missing or invalid unicast_address")
    if "iv_update_in_progress" in doc and not isinstance(doc["iv_update_in_progress"], bool):
        return (False, "invalid iv_update_in_progress")
    return (True, "")


class MeshStateStore:
    """Thread-safe persistent Mesh state with split critical SEQ/IV journal and coalesced metadata."""
    __slots__ = (
        "_addr_cache",
        "_io_lock",
        "_last_meta_raw",
        "_last_seq_raw",
        "_legacy_migrated",
        "_loaded",
        "_lock",
        "_meta_corrupted",
        "_meta_debounce_s",
        "_meta_dirty",
        "_meta_gen",
        "_meta_save_handle",
        "_meta_save_task",
        "_meta_unavailable_reason",
        "_meta_unfsynced",
        "_missing_seq_rotate_pending",
        "_persisted_iv",
        "_persisted_meta_gen",
        "_pending_bg_fsync",
        "_pending_bg_save",
        "_persisted_seq",
        "_persisted_seq_gen",
        "_persisted_unicast",
        "_reserved_seq",
        "_rev",
        "_save_debounce_s",
        "_save_handle",
        "_save_task",
        "_seq_corrupted",
        "_seq_dirty",
        "_seq_gen",
        "_seq_paused",
        "_skip_next_startup_stride",
        "_seq_unavailable_reason",
        "_seq_unfsynced",
        "_seq_write_error",
        "_target_reserved_seq",
        "_tid",
        "app_key",
        "devices",
        "iv_index",
        "iv_update_in_progress",
        "meta_path",
        "net_key",
        "path",
        "proxy_health_seeds",
        "runtime_stats",
        "seq",
        "unicast_address",
    )
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        net_key: bytes = b"",
        app_key: bytes = b"",
        iv_index: int = 0,
        unicast_address: int = CONTROLLER_RPL_DEFAULT,
        seq: int = 1,
        devices: dict[str, MeshDeviceSpec] | None = None,
        auto_load: bool = True,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.meta_path = (
            self.path.with_name(f"{self.path.stem}.meta{self.path.suffix}")
            if self.path is not None
            else None
        )
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self.net_key = bytes(net_key)
        self.app_key = bytes(app_key)
        self.iv_index = max(0, int(iv_index)) & 0xFFFFFFFF
        self.iv_update_in_progress = False
        self.unicast_address = int(unicast_address) & 0x7FFF or CONTROLLER_RPL_DEFAULT
        self.seq = max(1, int(seq) & 0xFFFFFF)
        self.devices: dict[str, MeshDeviceSpec] = dict(devices or {})
        self.proxy_health_seeds: dict[str, dict[str, float]] = {}
        self.runtime_stats: dict[str, Any] = {}
        self._addr_cache: dict[int, tuple[MeshDeviceSpec, int]] = {}
        self._tid = 1
        self._rev = 0
        self._loaded = False
        self._seq_corrupted = False
        self._meta_corrupted = False
        self._meta_unavailable_reason = ""
        self._seq_paused = False
        self._seq_unavailable_reason = ""
        self._seq_write_error = ""
        self._legacy_migrated = False
        self._missing_seq_rotate_pending = False
        self._skip_next_startup_stride = False
        self._persisted_seq = self.seq
        self._reserved_seq = self.seq if self.path is None else 0
        self._target_reserved_seq = self.seq
        self._persisted_iv = self.iv_index
        self._persisted_unicast = self.unicast_address
        self._seq_gen = 0
        self._persisted_seq_gen = 0
        self._meta_gen = 1 if self.devices else 0
        self._persisted_meta_gen = 0
        self._seq_dirty = False
        self._meta_dirty = bool(self.devices)
        self._last_seq_raw: bytes | None = None
        self._last_meta_raw: bytes | None = None
        self._seq_unfsynced = False
        self._meta_unfsynced = False
        self._save_debounce_s = 10.0
        self._meta_debounce_s = _META_DEBOUNCE_S
        self._save_handle: asyncio.TimerHandle | None = None
        self._save_task: asyncio.Task[None] | None = None
        self._pending_bg_save = False
        self._pending_bg_fsync = False
        self._meta_save_handle: asyncio.TimerHandle | None = None
        self._meta_save_task: asyncio.Task[None] | None = None
        if auto_load and self.path is not None and (
            os.path.lexists(self.path) or (self.meta_path is not None and os.path.lexists(self.meta_path))
        ):
            self.load()

    @property
    def seq_corrupted(self) -> bool:
        """Return True when an existing critical SEQ file failed integrity validation."""
        return self._seq_corrupted
    @property
    def meta_corrupted(self) -> bool:
        """Return True when an existing metadata/rules file failed size or JSON validation."""
        return self._meta_corrupted
    @property
    def meta_unavailable_reason(self) -> str:
        """Explicit reason when metadata persistence is paused due to unreadable state."""
        return self._meta_unavailable_reason
    def _has_reserved_seq_locked(self, count: int = 1) -> bool:
        if self.path is None:
            return True
        if self._seq_corrupted or not self._loaded:
            return False
        if self.iv_index != self._persisted_iv or self.unicast_address != self._persisted_unicast:
            return False
        n = max(1, int(count))
        val = self.seq & 0xFFFFFF or 1
        return (val + n) <= self._reserved_seq
    def has_reserved_seq(self, count: int = 1) -> bool:
        """Return True if *count* SEQ values are already backed by a persisted reservation."""
        with self._lock:
            return self._has_reserved_seq_locked(count)
    @property
    def seq_unavailable_reason(self) -> str:
        """Explicit reason when critical SEQ allocation is paused or unavailable."""
        with self._lock:
            if self._seq_corrupted:
                return self._seq_unavailable_reason or f"corrupted mesh SEQ state file: {self.path}"
            if self.path is not None and not self._loaded and os.path.lexists(self.path):
                return f"unloaded existing mesh SEQ state file: {self.path}"
            if (self._seq_write_error or self._seq_paused) and not self._has_reserved_seq_locked(1):
                return self._seq_write_error or "mesh SEQ segment exhausted; waiting for durable persistence"
            return ""
    @property
    def seq_available(self) -> bool:
        """Return True when SEQ allocation is safe to proceed."""
        with self._lock:
            if self.path is None:
                return True
            if self._seq_corrupted:
                return False
            if not self._loaded and os.path.lexists(self.path):
                return False
            if (self._seq_write_error or self._seq_paused) and not self._has_reserved_seq_locked(1):
                return False
            return True
    @property
    def _dirty(self) -> bool:
        return self._seq_dirty or self._meta_dirty

    @_dirty.setter
    def _dirty(self, value: bool) -> None:
        flag = bool(value)
        self._seq_dirty = flag
        self._meta_dirty = flag
    @property
    def _unfsynced(self) -> bool:
        return self._seq_unfsynced

    @_unfsynced.setter
    def _unfsynced(self, value: bool) -> None:
        self._seq_unfsynced = bool(value)
    @property
    def _last_raw(self) -> bytes | None:
        return self._last_seq_raw

    @_last_raw.setter
    def _last_raw(self, value: bytes | None) -> None:
        self._last_seq_raw = value
    @property
    def keys_ready(self) -> bool:
        return len(self.net_key) == 16 and len(self.app_key) == 16
    @property
    def tx_iv_index(self) -> int:
        if self.iv_update_in_progress and self.iv_index > 0:
            return self.iv_index - 1
        return self.iv_index
    def _used_unicast_locked(self, extra_used: set[int] | None = None) -> set[int]:
        used = set(extra_used or ())
        for dev in self.devices.values():
            if 1 <= dev.pri_address <= 0x7FFF:
                span = max(1, min(16, dev.ele_num))
                used.update(range(dev.pri_address, min(0x8000, dev.pri_address + span)))
        return used
    def ensure_rpl_isolation(
        self,
        *,
        extra_used: set[int] | None = None,
        persist: bool = True,
        force_rotate: bool = False,
    ) -> int:
        """Rotate controller address away from ``0x0001`` or colliding addresses onto ``0x7E88``."""
        with self._lock:
            if self._seq_corrupted or (self.path is not None and not self._loaded and os.path.lexists(self.path)):
                return self.unicast_address
            used = self._used_unicast_locked(extra_used)
            cur = self.unicast_address
            missing_rotate = self._missing_seq_rotate_pending and any(
                1 <= d.pri_address <= 0x7FFF for d in self.devices.values()
            )
            if missing_rotate:
                # SEQ file vanished on a known network: nodes' RPL may hold a high SEQ for ``cur``.
                self._missing_seq_rotate_pending = False
                force_rotate = True
            if not force_rotate and cur != 1 and cur not in used and 1 <= cur <= 0x7FFF:
                return cur
            avoid = used | {cur, 1}
            if CONTROLLER_RPL_DEFAULT not in avoid:
                chosen = CONTROLLER_RPL_DEFAULT
            else:
                chosen = 0
                for _ in range(32):
                    cand = 0x7E00 + secrets.randbelow(0xEF)
                    if cand not in avoid:
                        chosen = cand
                        break
                if chosen == 0:
                    for cand in range(0x7E00, 0x7EFF):
                        if cand not in avoid:
                            chosen = cand
                            break
                if chosen == 0:
                    chosen = 0x7EFE
            self.unicast_address = chosen
            self.seq = 1
            self._reserved_seq = 1 if self.path is None else 0
            self._target_reserved_seq = 1
            self._seq_gen += 1
            self._seq_dirty = True
            if missing_rotate:
                self._skip_next_startup_stride = True
            need_save = bool(persist)
        if missing_rotate:
            _LOG.warning(
                "Mesh SEQ state file %s missing with known devices; rotated controller unicast 0x%04X -> 0x%04X",
                self.path,
                cur,
                chosen,
            )
        if need_save:
            self.save_seq(fsync=True)
        return chosen
    def apply_startup_stride(self, stride: int = STARTUP_SEQ_STRIDE, *, persist: bool = True) -> int:
        """Advance SEQ by ``+stride`` at startup so unclean restarts never trigger node RPL drops."""
        with self._lock:
            if self._seq_corrupted or (self.path is not None and not self._loaded and os.path.lexists(self.path)):
                return self.seq
            if not self.keys_ready:
                return self.seq
            if self._skip_next_startup_stride:
                # Fresh source address has no RPL history; start SEQ at 1.
                self._skip_next_startup_stride = False
                if self.seq <= 1:
                    return self.seq
            step = max(1, int(stride))
            bumped = min(0xFFFFFF, self.seq + step)
            self.seq = bumped
            self._target_reserved_seq = max(self._target_reserved_seq, bumped)
            self._seq_gen += 1
            self._seq_dirty = True
            need_save = bool(persist)
        if need_save:
            self.save_seq(fsync=True)
        return bumped
    def recover_corrupted_state(
        self,
        *,
        seq: int | None = None,
        iv_index: int | None = None,
        unicast_address: int | None = None,
        persist: bool = True,
    ) -> None:
        """Trusted recovery path after a corrupted SEQ file has been inspected or repaired."""
        with self._lock:
            if unicast_address is not None:
                self.unicast_address = max(1, min(0x7FFF, int(unicast_address)))
            if iv_index is not None:
                self.iv_index = max(0, int(iv_index)) & 0xFFFFFFFF
            if seq is not None:
                self.seq = max(1, min(0xFFFFFF, int(seq)))
            self._seq_corrupted = False
            self._seq_paused = False
            self._seq_unavailable_reason = ""
            self._seq_write_error = ""
            self._loaded = True
            self._reserved_seq = 0 if self.path is not None else self.seq
            self._target_reserved_seq = min(0xFFFFFF, self.seq + SEQ_BLOCK_RESERVE)
            self._last_seq_raw = None
            self._seq_gen += 1
            self._seq_dirty = True
        if persist and self.path is not None:
            self.save_seq(fsync=True)
    def reserve_seq(self, count: int = 1, *, fsync: bool = True) -> int:
        """Reliably persist a SEQ reservation block before issuing any sequence numbers in it."""
        n = max(1, int(count))
        with self._lock:
            if self._seq_corrupted:
                raise MeshSeqUnavailableError(
                    self._seq_unavailable_reason or f"corrupted mesh SEQ state file: {self.path}"
                )
            if self.path is not None and not self._loaded and os.path.lexists(self.path):
                raise MeshSeqUnavailableError(f"unloaded existing mesh SEQ state file: {self.path}")
            val = self.seq & 0xFFFFFF or 1
            if val + n > 0xFFFFFF:
                raise MeshSeqUnavailableError("SIG Mesh SEQ exhausted on current IV Index; trigger IV Update")
            if self.path is None:
                return 0xFFFFFF
            if self._has_reserved_seq_locked(n):
                return self._reserved_seq
            ctx_changed = self.iv_index != self._persisted_iv or self.unicast_address != self._persisted_unicast
            target = min(0xFFFFFF, val + n + SEQ_BLOCK_RESERVE)
            self._target_reserved_seq = target if ctx_changed else max(self._target_reserved_seq, target)
            self._seq_dirty = True
        try:
            self.save_seq(fsync=fsync)
        except OSError as exc:
            raise MeshSeqUnavailableError(
                self.seq_unavailable_reason or f"mesh SEQ persist failed: {exc}"
            ) from exc
        with self._lock:
            if not self._has_reserved_seq_locked(n):
                raise MeshSeqUnavailableError(
                    self.seq_unavailable_reason or "mesh SEQ reservation did not advance durable bound"
                )
            return self._reserved_seq
    async def ensure_seq_reserved(self, count: int = 1, *, fsync: bool = True) -> int:
        """Ensure *count* SEQ values are durably reserved off the asyncio event loop."""
        if self.has_reserved_seq(count):
            return self._reserved_seq if self.path is not None else 0xFFFFFF
        prev = self._save_task
        if prev is not None and not prev.done():
            try:
                await asyncio.shield(prev)
            except Exception:
                pass
        if self.has_reserved_seq(count):
            return self._reserved_seq
        return await asyncio.to_thread(self.reserve_seq, count, fsync=fsync)
    def next_seq(self, count: int = 1) -> int:
        """Allocate *count* contiguous 24-bit SEQ numbers only within durably persisted bounds."""
        n = max(1, int(count))
        with self._lock:
            if self._seq_corrupted:
                raise MeshSeqUnavailableError(
                    self._seq_unavailable_reason or f"corrupted mesh SEQ state file: {self.path}"
                )
            if self.path is not None and not self._loaded and os.path.lexists(self.path):
                raise MeshSeqUnavailableError(f"unloaded existing mesh SEQ state file: {self.path}")
            val = self.seq & 0xFFFFFF or 1
            if val + n > 0xFFFFFF:
                raise MeshSeqUnavailableError("SIG Mesh SEQ exhausted on current IV Index; trigger IV Update")
            if self.path is None:
                self.seq = val + n
                self._seq_gen += 1
                return val

            need_reserve = not self._has_reserved_seq_locked(n)
            loop = _running_loop() if need_reserve else None

            if need_reserve and loop is not None:
                ctx_changed = self.iv_index != self._persisted_iv or self.unicast_address != self._persisted_unicast
                target = min(0xFFFFFF, val + n + SEQ_BLOCK_RESERVE)
                self._target_reserved_seq = target if ctx_changed else max(self._target_reserved_seq, target)
                self._seq_dirty = True
                self._seq_paused = True
                err_msg = (
                    self._seq_write_error
                    or "mesh SEQ segment exhausted; waiting for durable persistence"
                )
            else:
                err_msg = ""

        if err_msg:
            self._schedule_urgent_save()
            raise MeshSeqUnavailableError(err_msg)

        if need_reserve:
            # No running event loop: persist durable reservation synchronously before issuing SEQ.
            self.reserve_seq(n, fsync=True)

        schedule_mode = ""
        with self._lock:
            if self._seq_corrupted:
                raise MeshSeqUnavailableError(
                    self._seq_unavailable_reason or f"corrupted mesh SEQ state file: {self.path}"
                )
            val = self.seq & 0xFFFFFF or 1
            if val + n > 0xFFFFFF:
                raise MeshSeqUnavailableError("SIG Mesh SEQ exhausted on current IV Index; trigger IV Update")
            if not self._has_reserved_seq_locked(n):
                raise MeshSeqUnavailableError(
                    self._seq_write_error or "mesh SEQ segment exhausted; waiting for durable persistence"
                )
            self.seq = val + n
            self._seq_gen += 1
            if self._reserved_seq - self.seq <= SEQ_REFILL_WATERMARK and self._reserved_seq < 0xFFFFFF:
                refill = min(0xFFFFFF, self.seq + SEQ_BLOCK_RESERVE)
                if refill > self._target_reserved_seq:
                    self._target_reserved_seq = refill
                self._seq_dirty = True
                schedule_mode = "urgent"
            elif self.seq > self._persisted_seq and (self.seq - self._persisted_seq) >= SEQ_PERSIST_STEP:
                self._seq_dirty = True
                schedule_mode = "debounced"
        if schedule_mode == "urgent":
            self._schedule_urgent_save()
        elif schedule_mode == "debounced":
            self._schedule_debounced_save()
        return val
    def next_tid(self) -> int:
        with self._lock:
            val = self._tid & 0xFF
            self._tid = (val + 1) & 0xFF or 1
            return val
    def update_iv_index(self, iv_index: int, *, iv_update: bool = False, persist: bool = True) -> None:
        need_urgent = False
        with self._lock:
            new_iv = int(iv_index) & 0xFFFFFFFF
            if new_iv < self.iv_index or (self.iv_index > 0 and new_iv > self.iv_index + 42):
                return
            changed = False
            if new_iv > self.iv_index:
                self.iv_index = new_iv
                self.iv_update_in_progress = iv_update
                if not iv_update:
                    self.seq = 1
                    self._target_reserved_seq = 1
                changed = True
            elif self.iv_update_in_progress and not iv_update:
                self.iv_update_in_progress = False
                self.seq = 1
                self._target_reserved_seq = 1
                changed = True
            if changed:
                self._seq_gen += 1
                self._seq_dirty = True
                need_urgent = bool(persist)
        if need_urgent:
            self._schedule_urgent_save()
    def update_proxy_health_seeds(
        self,
        seeds: dict[str, dict[str, float]],
        *,
        schedule: bool = True,
    ) -> bool:
        """Store volatile proxy RTT/RSSI/success seeds in the metadata journal only."""
        cleaned = {
            str(k): {
                str(mk): float(mv)
                for mk, mv in v.items()
                if mk in ("rtt_ms", "ema_rssi", "success_rate")
                and isinstance(mv, (int, float))
                and not isinstance(mv, bool)
                and math.isfinite(mv)
            }
            for k, v in seeds.items()
            if isinstance(k, str) and k.strip() and isinstance(v, dict)
        }
        from .pool import proxy_seeds_within_epsilon

        with self._lock:
            if not cleaned and not self.proxy_health_seeds:
                return False
            if self.proxy_health_seeds and proxy_seeds_within_epsilon(
                cleaned,
                self.proxy_health_seeds,
                rtt_abs_tol_ms=15.0,
                rtt_rel_tol=0.25,
                rssi_tol_db=4.0,
                sr_tol=0.05,
            ):
                return False
            self.proxy_health_seeds = cleaned
            self._meta_gen += 1
            self._meta_dirty = True
        if schedule:
            self._schedule_meta_debounced_save()
        return True
    def update_runtime_stats(self, stats: dict[str, Any], *, schedule: bool = True) -> bool:
        """Store volatile runtime stats in the metadata journal only (never triggers SEQ fsync)."""
        cleaned = dict(stats)
        with self._lock:
            if cleaned == self.runtime_stats:
                return False
            self.runtime_stats = cleaned
            self._meta_gen += 1
            self._meta_dirty = True
        if schedule:
            self._schedule_meta_debounced_save()
        return True
    def record_learned_rule(self, did: str, rule: MeshRule, *, learned_proto: str = "") -> None:
        changed = False
        with self._lock:
            dev = self.devices.get(did)
            if dev is None:
                return
            if rule.notify.upper() == "824E" and (rule.siid, rule.piid) == (2, 2) and rule.fmt == "uint8":
                rng = (getattr(dev, "prop_ranges", None) or {}).get((2, 2))
                is_raw16 = (
                    rng[1] >= 65535.0
                    if rng is not None and rng[1] > rng[0]
                    else dev.formats.get((2, 2)) == "uint16"
                )
                if is_raw16:
                    rule = MeshRule(
                        siid=rule.siid,
                        piid=rule.piid,
                        fmt="uint16",
                        index=rule.index,
                        notify=rule.notify,
                    )
            changed = dev.learned_rules.get((rule.siid, rule.piid)) != rule
            dev.learned_rules[(rule.siid, rule.piid)] = rule
            dev.formats[(rule.siid, rule.piid)] = rule.fmt
            if learned_proto and dev.learned_proto != learned_proto:
                dev.learned_proto = learned_proto
                changed = True
            if changed:
                self._meta_gen += 1
                self._meta_dirty = True
        if changed:
            self._schedule_meta_debounced_save()
    def register_device(self, spec: MeshDeviceSpec) -> None:
        with self._lock:
            if spec.mac:
                with contextlib.suppress(ValueError):
                    spec.mac = normalize_mac(spec.mac)
            normalize_single_light_sig_rules(spec)
            prev = self.devices.get(spec.did)
            self.devices[spec.did] = spec
            self._addr_cache.clear()
            self._rev += 1
            if prev != spec:
                self._meta_gen += 1
                self._meta_dirty = True
    def device_by_address(self, addr: int) -> tuple[MeshDeviceSpec, int] | None:
        with self._lock:
            cached = self._addr_cache.get(addr)
            if cached is not None:
                dev, elem_idx = cached
                if self.devices.get(dev.did) is dev and dev.pri_address > 0:
                    span = max(1, min(16, dev.ele_num))
                    if dev.pri_address <= addr < dev.pri_address + span and (addr - dev.pri_address) == elem_idx:
                        return cached
                self._addr_cache.pop(addr, None)
            for dev in self.devices.values():
                if dev.pri_address > 0:
                    span = max(1, min(16, dev.ele_num))
                    if dev.pri_address <= addr < dev.pri_address + span:
                        res = (dev, addr - dev.pri_address)
                        if len(self._addr_cache) >= 4096:
                            self._addr_cache.clear()
                        self._addr_cache[addr] = res
                        return res
            return None
    def _build_seq_snapshot_locked(self) -> tuple[dict[str, Any], int, int, int, int]:
        """Build critical SEQ/IV JSON payload without mutating confirmed persisted watermarks."""
        snap_gen = self._seq_gen
        snap_iv = self.iv_index
        snap_unicast = self.unicast_address
        # When IV index or source unicast changed relative to confirmed persisted state,
        # don't let stale old-context _reserved_seq inflate seq on the new context.
        if snap_iv != self._persisted_iv or snap_unicast != self._persisted_unicast:
            snap_seq = max(self.seq, self._target_reserved_seq)
        else:
            snap_seq = max(self.seq, self._reserved_seq, self._target_reserved_seq)
        payload = {
            "schema": 2,
            "iv_index": snap_iv,
            "iv_update_in_progress": self.iv_update_in_progress,
            "unicast_address": snap_unicast,
            "seq": snap_seq,
        }
        return payload, snap_gen, snap_seq, snap_iv, snap_unicast
    def _build_meta_snapshot_locked(self) -> tuple[dict[str, Any], int]:
        """Build volatile metadata/rules/proxy-seeds payload without mutating dirty flags."""
        snap_gen = self._meta_gen
        payload: dict[str, Any] = {
            "devices": [
                {
                    "did": d.did,
                    "mac": d.mac,
                    "pri_address": d.pri_address,
                    "ele_num": d.ele_num,
                    "pdid": d.pdid,
                    "model": d.model,
                    "category": d.category,
                    "proto": d.proto,
                    "learned_proto": d.learned_proto,
                    **({"mains_powered": d.mains_powered} if isinstance(d.mains_powered, bool) else {}),
                    "learned_rules": [
                        {
                            "siid": r.siid,
                            "piid": r.piid,
                            "fmt": r.fmt,
                            "index": r.index,
                            "notify": r.notify,
                        }
                        for r in d.learned_rules.values()
                    ],
                }
                for d in self.devices.values()
            ],
            "proxy_health_seeds": {str(k): dict(v) for k, v in self.proxy_health_seeds.items()},
        }
        if self.runtime_stats:
            payload["runtime_stats"] = dict(self.runtime_stats)
        return payload, snap_gen
    def _has_pending_seq_write_locked(self, *, fsync: bool) -> bool:
        if self.path is None or self._seq_corrupted:
            return False
        if not self._loaded and os.path.lexists(self.path):
            return False
        if not os.path.lexists(self.path):
            return True
        if self._legacy_migrated:
            return True
        if self._seq_dirty:
            return True
        if self.seq > self._persisted_seq or self.seq > self._reserved_seq:
            return True
        if self._target_reserved_seq > self._persisted_seq:
            return True
        if self.iv_index != self._persisted_iv or self.unicast_address != self._persisted_unicast:
            return True
        return bool(fsync and self._seq_unfsynced)
    def save_seq(self, *, fsync: bool = True) -> None:
        """Atomically persist critical SEQ/IV/unicast state; watermarks update only after write succeeds."""
        if self.path is None:
            return
        with self._io_lock:
            with self._lock:
                if self._seq_corrupted or (not self._loaded and os.path.lexists(self.path)):
                    _LOG.warning("Refusing to overwrite unloaded or corrupted mesh state file: %s", self.path)
                    return
                if self._last_seq_raw is not None and not self._has_pending_seq_write_locked(fsync=fsync):
                    return
                payload, snap_gen, snap_seq, snap_iv, snap_unicast = self._build_seq_snapshot_locked()
            raw = _serialize_payload(payload)
            if not (raw == self._last_seq_raw and not (fsync and self._seq_unfsynced)):
                try:
                    _atomic_write_bytes(self.path, raw, mode=0o600, fsync=fsync)
                except OSError as exc:
                    with self._lock:
                        self._seq_paused = True
                        self._seq_write_error = f"mesh SEQ persist failed: {exc}"
                        self._seq_dirty = True
                    raise
                self._last_seq_raw = raw
                self._seq_unfsynced = not fsync
            with self._lock:
                self._loaded = True
                ctx_changed = snap_iv != self._persisted_iv or snap_unicast != self._persisted_unicast
                self._persisted_seq = snap_seq
                self._reserved_seq = snap_seq if ctx_changed else max(self._reserved_seq, snap_seq)
                self._target_reserved_seq = snap_seq if ctx_changed else max(self._target_reserved_seq, snap_seq)
                self._persisted_iv = snap_iv
                self._persisted_unicast = snap_unicast
                self._persisted_seq_gen = max(self._persisted_seq_gen, snap_gen)
                self._seq_paused = False
                self._seq_write_error = ""
                self._legacy_migrated = False
                if (
                    self._seq_gen == snap_gen
                    and self.seq <= self._persisted_seq
                    and self.iv_index == self._persisted_iv
                    and self.unicast_address == self._persisted_unicast
                ):
                    self._seq_dirty = False
    def save_meta(self, *, fsync: bool = False) -> None:
        """Atomically persist volatile device rules, proxy seeds, and stats without fsync wear."""
        if self.meta_path is None:
            return
        with self._io_lock:
            with self._lock:
                if self._seq_corrupted or self._meta_corrupted:
                    _LOG.warning(
                        "Refusing to overwrite protected mesh metadata file %s (%s)",
                        self.meta_path,
                        self._meta_unavailable_reason or "corrupted state",
                    )
                    return
                if not self._loaded and (
                    (self.path is not None and os.path.lexists(self.path))
                    or os.path.lexists(self.meta_path)
                ):
                    _LOG.warning("Refusing to overwrite unloaded mesh metadata file: %s", self.meta_path)
                    return
                payload, snap_gen = self._build_meta_snapshot_locked()
            raw = _serialize_payload(payload)
            if len(raw) > _MAX_META_BYTES:
                raw = (
                    json.dumps(payload, separators=(",", ":"), ensure_ascii=False, sort_keys=True)
                    + "\n"
                ).encode("utf-8")
            if len(raw) > _MAX_META_BYTES:
                _LOG.error(
                    "Refusing to write oversize mesh metadata (%d > %d bytes): %s",
                    len(raw),
                    _MAX_META_BYTES,
                    self.meta_path,
                )
                with self._lock:
                    self._meta_dirty = True
                return
            if not (raw == self._last_meta_raw and not (fsync and self._meta_unfsynced)):
                _atomic_write_bytes(self.meta_path, raw, mode=0o600, fsync=fsync)
                self._last_meta_raw = raw
                self._meta_unfsynced = not fsync
            with self._lock:
                self._persisted_meta_gen = max(self._persisted_meta_gen, snap_gen)
                if self._meta_gen == snap_gen:
                    self._meta_dirty = False
    def save(self, *, fsync: bool = True) -> None:
        """Persist dirty critical SEQ state and/or dirty volatile metadata."""
        if self.path is None:
            return
        with self._lock:
            if self._seq_corrupted or (not self._loaded and os.path.lexists(self.path)):
                _LOG.warning("Refusing to overwrite unloaded or corrupted mesh state file: %s", self.path)
                return
            need_seq = self._has_pending_seq_write_locked(fsync=fsync)
            need_meta = self._meta_dirty and self.meta_path is not None and not self._meta_corrupted
        if need_seq or (not need_meta and self._last_seq_raw is None):
            self.save_seq(fsync=fsync)
        if need_meta:
            self.save_meta(fsync=False)

    def _schedule_debounced_save(self) -> None:
        if self.path is None:
            return
        sync_needed = False
        with self._lock:
            self._seq_dirty = True
            loop = _running_loop()
            if loop is None:
                sync_needed = True
            elif self._save_handle is None or self._save_handle.cancelled():
                self._save_handle = loop.call_later(self._save_debounce_s, self._on_save_timer)
        if sync_needed:
            self.save_seq(fsync=False)
    def _schedule_urgent_save(self) -> None:
        if self.path is None:
            return
        sync_needed = False
        with self._lock:
            self._seq_dirty = True
            if self._save_handle is not None:
                self._save_handle.cancel()
                self._save_handle = None
            loop = _running_loop()
            if loop is None:
                sync_needed = True
            else:
                self._start_bg_save(loop, fsync=True)
        if sync_needed:
            self.save_seq(fsync=True)
    def _schedule_meta_debounced_save(self) -> None:
        if self.meta_path is None:
            return
        sync_needed = False
        with self._lock:
            self._meta_dirty = True
            loop = _running_loop()
            if loop is None:
                sync_needed = True
            elif self._meta_save_handle is None or self._meta_save_handle.cancelled():
                self._meta_save_handle = loop.call_later(self._meta_debounce_s, self._on_meta_save_timer)
        if sync_needed:
            self.save_meta(fsync=False)
    def _on_save_timer(self) -> None:
        self._save_handle = None
        if self.path is None:
            return
        with self._lock:
            if not self._has_pending_seq_write_locked(fsync=False):
                return
        loop = _running_loop()
        if loop is None:
            self.save_seq(fsync=False)
            return
        self._start_bg_save(loop, fsync=False)
    def _on_meta_save_timer(self) -> None:
        self._meta_save_handle = None
        if not self._meta_dirty or self.meta_path is None:
            return
        loop = _running_loop()
        if loop is None:
            self.save_meta(fsync=False)
            return
        self._start_bg_meta_save(loop)
    def _start_bg_save(self, loop: asyncio.AbstractEventLoop, *, fsync: bool) -> None:
        with self._lock:
            if self._seq_corrupted:
                return
            prev = self._save_task
            if prev is not None and not prev.done():
                self._pending_bg_save = True
                if fsync:
                    self._pending_bg_fsync = True
                return
            self._pending_bg_save = False
            self._pending_bg_fsync = False

        async def _run() -> None:
            try:
                await asyncio.to_thread(self.save_seq, fsync=fsync)
            except OSError as exc:
                _LOG.warning("mesh SEQ persist deferred after I/O error: %s", exc)

        task = loop.create_task(_run(), name="mesh-state-save")
        with self._lock:
            self._save_task = task

        def _done(t: asyncio.Task[None]) -> None:
            restart_fsync: bool | None = None
            with self._lock:
                if self._save_task is t:
                    self._save_task = None
                if self._pending_bg_save and not self._seq_corrupted:
                    self._pending_bg_save = False
                    restart_fsync = self._pending_bg_fsync
                    self._pending_bg_fsync = False
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()
            if restart_fsync is not None:
                self._start_bg_save(loop, fsync=restart_fsync)

        task.add_done_callback(_done)
    def _start_bg_meta_save(self, loop: asyncio.AbstractEventLoop) -> None:
        prev = self._meta_save_task

        async def _run() -> None:
            if prev is not None and not prev.done():
                try:
                    await asyncio.shield(prev)
                except Exception:
                    pass
            try:
                await asyncio.to_thread(self.save_meta, fsync=False)
            except OSError as exc:
                _LOG.debug("mesh metadata persist deferred after I/O error: %s", exc)

        task = loop.create_task(_run(), name="mesh-meta-save")
        self._meta_save_task = task

        def _done(t: asyncio.Task[None]) -> None:
            if self._meta_save_task is t:
                self._meta_save_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)
    async def flush(self, *, fsync: bool = True) -> None:
        """Cancel pending debounced saves and flush critical SEQ + volatile metadata off the event loop."""
        handle = self._save_handle
        self._save_handle = None
        if handle is not None:
            handle.cancel()
        mhandle = self._meta_save_handle
        self._meta_save_handle = None
        if mhandle is not None:
            mhandle.cancel()
        prev = self._save_task
        if prev is not None and not prev.done():
            try:
                await asyncio.shield(prev)
            except Exception:
                pass
        mprev = self._meta_save_task
        if mprev is not None and not mprev.done():
            try:
                await asyncio.shield(mprev)
            except Exception:
                pass
        need_lexists_check = False
        with self._lock:
            if self._seq_corrupted:
                return
            if self.path is not None and not self._loaded:
                need_lexists_check = True
            else:
                need_seq = self._has_pending_seq_write_locked(fsync=fsync)
                need_meta = bool(
                    self.meta_path is not None and self._meta_dirty and not self._meta_corrupted
                )
        if need_lexists_check:
            if self.path is not None and await asyncio.to_thread(os.path.lexists, self.path):
                return
            with self._lock:
                if self._seq_corrupted:
                    return
                need_seq = self._has_pending_seq_write_locked(fsync=fsync)
                need_meta = bool(
                    self.meta_path is not None and self._meta_dirty and not self._meta_corrupted
                )
        if need_seq:
            await asyncio.to_thread(self.save_seq, fsync=fsync)
        if need_meta:
            await asyncio.to_thread(self.save_meta, fsync=False)
    def _load_meta_fields_locked(self, src_meta: dict[str, Any]) -> None:
        seeds, stats, parsed_devices = _parse_meta_fields(src_meta)
        if seeds is not None:
            self.proxy_health_seeds = seeds
        if stats is not None:
            self.runtime_stats = stats
        for spec in parsed_devices:
            existing = self.devices.get(spec.did)
            if existing is not None:
                existing.learned_rules.update(spec.learned_rules)
                existing.formats.update(spec.formats)
                if not existing.learned_proto and spec.learned_proto:
                    existing.learned_proto = spec.learned_proto
                if existing.mains_powered is None and spec.mains_powered is not None:
                    existing.mains_powered = spec.mains_powered
                normalize_single_light_sig_rules(existing)
            else:
                normalize_single_light_sig_rules(spec)
                self.devices[spec.did] = spec
    def _quarantine_corrupt_seq_file(self) -> Path | None:
        """Rename a corrupted SEQ file to ``<name>.corrupt-<ns>``; return the new path, or None on failure."""
        if self.path is None:
            return None
        target = self.path.with_name(f"{self.path.name}.corrupt-{time.time_ns()}")
        try:
            os.replace(self.path, target)
        except OSError as exc:
            _LOG.error("Could not move corrupted mesh SEQ state file %s aside: %s", self.path, exc)
            return None
        return target
    def load(self) -> None:
        if self.path is None:
            return
        seq_status, doc, seq_err = _read_json_capped_ex(self.path, max_bytes=_MAX_STATE_BYTES)
        meta_status, meta_doc, meta_err = (
            _read_json_capped_ex(self.meta_path, max_bytes=_MAX_META_BYTES)
            if self.meta_path is not None
            else ("missing", None, "")
        )
        if seq_status == "ok" and doc is not None:
            valid, v_err = _validate_seq_doc(doc)
            if not valid:
                seq_status = "corrupt"
                seq_err = v_err
                doc = None

        if seq_status in ("corrupt", "oversize"):
            quarantined = self._quarantine_corrupt_seq_file()
            if quarantined is not None:
                _LOG.warning(
                    "Mesh SEQ state file %s is corrupted (%s); moved it to %s and recovering as a missing SEQ file",
                    self.path,
                    seq_err,
                    quarantined,
                )
                seq_status = "missing"
                doc = None

        if seq_status in ("corrupt", "oversize"):
            with self._lock:
                self._seq_corrupted = True
                self._seq_unavailable_reason = f"corrupted mesh SEQ state file ({self.path}): {seq_err}"
                self._seq_write_error = ""
                self._loaded = False
                self._persisted_seq = 0
                self._reserved_seq = 0
                self._target_reserved_seq = 0
                self._seq_dirty = False
                self._last_seq_raw = None
            _LOG.error(
                "Refusing to load corrupted mesh SEQ state file %s (%s); SEQ allocation paused",
                self.path,
                seq_err,
            )
            return

        with self._lock:
            self._seq_corrupted = False
            self._seq_paused = False
            self._seq_unavailable_reason = ""
            self._seq_write_error = ""
            self._missing_seq_rotate_pending = seq_status == "missing"
            self._skip_next_startup_stride = False
            if meta_status in ("corrupt", "oversize"):
                self._meta_corrupted = True
                self._meta_unavailable_reason = f"unreadable mesh metadata ({self.meta_path}): {meta_err}"
                self._meta_dirty = False
                self._last_meta_raw = None
                _LOG.warning(
                    "Refusing to load unreadable mesh metadata file %s (%s); preserving file on disk",
                    self.meta_path,
                    meta_err,
                )
            else:
                self._meta_corrupted = False
                self._meta_unavailable_reason = ""
            if seq_status == "missing":
                if meta_status == "ok" and meta_doc is not None:
                    try:
                        self._load_meta_fields_locked(meta_doc)
                    except (ValueError, TypeError) as exc:
                        self._meta_corrupted = True
                        self._meta_unavailable_reason = f"invalid mesh metadata ({self.meta_path}): {exc}"
                        self._meta_dirty = False
                        self._last_meta_raw = None
                        _LOG.warning(
                            "Refusing to load invalid mesh metadata file %s (%s); preserving file on disk",
                            self.meta_path,
                            exc,
                        )
                    else:
                        self._addr_cache.clear()
                        self._rev += 1
                        meta_payload, _ = self._build_meta_snapshot_locked()
                        self._last_meta_raw = _serialize_payload(meta_payload)
                        self._meta_dirty = False
                self._loaded = True
                return

            assert doc is not None
            if isinstance(doc.get("iv_index"), int) and not isinstance(doc.get("iv_index"), bool):
                self.iv_index = max(0, int(doc["iv_index"])) & 0xFFFFFFFF
            if isinstance(doc.get("iv_update_in_progress"), bool):
                self.iv_update_in_progress = bool(doc["iv_update_in_progress"])
            if (
                isinstance(doc.get("unicast_address"), int)
                and not isinstance(doc.get("unicast_address"), bool)
                and 1 <= int(doc["unicast_address"]) <= 0x7FFF
            ):
                self.unicast_address = int(doc["unicast_address"])
            if isinstance(doc.get("seq"), int) and not isinstance(doc.get("seq"), bool):
                self.seq = max(1, int(doc["seq"]) & 0xFFFFFF)

            is_v2 = doc.get("schema") == 2
            src_meta = meta_doc if (meta_status == "ok" and meta_doc is not None) else (doc if not is_v2 else {})
            if src_meta:
                try:
                    self._load_meta_fields_locked(src_meta)
                except (ValueError, TypeError) as exc:
                    if src_meta is meta_doc:
                        self._meta_corrupted = True
                        self._meta_unavailable_reason = f"invalid mesh metadata ({self.meta_path}): {exc}"
                        self._meta_dirty = False
                        self._last_meta_raw = None
                        _LOG.warning(
                            "Refusing to load invalid mesh metadata file %s (%s); preserving file on disk",
                            self.meta_path,
                            exc,
                        )
                    else:
                        _LOG.warning("Ignoring invalid legacy mesh metadata in %s (%s)", self.path, exc)

            self._addr_cache.clear()
            self._rev += 1
            self._loaded = True
            self._persisted_seq = self.seq
            self._reserved_seq = self.seq
            self._target_reserved_seq = self.seq
            self._persisted_iv = self.iv_index
            self._persisted_unicast = self.unicast_address
            self._seq_unfsynced = False
            self._meta_unfsynced = False
            if is_v2:
                self._legacy_migrated = False
                self._seq_dirty = False
                seq_payload, _, _, _, _ = self._build_seq_snapshot_locked()
                self._last_seq_raw = _serialize_payload(seq_payload)
            else:
                self._legacy_migrated = True
                self._seq_dirty = True
                self._last_seq_raw = None
            if meta_status == "ok" and meta_doc is not None:
                meta_payload, _ = self._build_meta_snapshot_locked()
                self._last_meta_raw = _serialize_payload(meta_payload)
                self._meta_dirty = False
            elif not is_v2 and bool(self.devices or self.proxy_health_seeds or self.runtime_stats):
                self._meta_dirty = True
                self._last_meta_raw = None
            else:
                self._meta_dirty = False
