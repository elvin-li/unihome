"""Persisted Mesh state: SEQ/IV tracking, learned rules, 0x7E88 RPL isolation & +64 stride."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import stat
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from unihome.ble.mibeacon import normalize_mac
from unihome.core._io import atomic_write_json

CONTROLLER_RPL_DEFAULT = 0x7E88
STARTUP_SEQ_STRIDE = 64
SEQ_PERSIST_STEP = 32
SEQ_BLOCK_RESERVE = 256
_MAX_STATE_BYTES = 256 * 1024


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


def _read_json_capped(path: Path) -> dict[str, Any] | None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        total = 0
        limit = _MAX_STATE_BYTES + 1
        while total < limit:
            part = os.read(fd, limit - total)
            if not part:
                break
            chunks.append(part)
            total += len(part)
        raw = chunks[0] if len(chunks) == 1 else b"".join(chunks)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)
    if not raw or len(raw) > _MAX_STATE_BYTES:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


class MeshStateStore:
    """Thread-safe persistent Mesh state with ``0x7E88`` RPL isolation and ``+64`` startup stride."""

    __slots__ = (
        "_addr_cache",
        "_dirty",
        "_io_lock",
        "_last_raw",
        "_loaded",
        "_lock",
        "_persisted_iv",
        "_persisted_seq",
        "_reserved_seq",
        "_rev",
        "_save_debounce_s",
        "_save_handle",
        "_save_task",
        "_tid",
        "_unfsynced",
        "app_key",
        "devices",
        "iv_index",
        "iv_update_in_progress",
        "net_key",
        "path",
        "proxy_health_seeds",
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
        self._addr_cache: dict[int, tuple[MeshDeviceSpec, int]] = {}
        self._tid = 1
        self._rev = 0
        self._loaded = False
        self._persisted_seq = self.seq
        self._reserved_seq = self.seq
        self._persisted_iv = self.iv_index
        self._dirty = False
        self._last_raw: bytes | None = None
        self._unfsynced = False
        self._save_debounce_s = 10.0
        self._save_handle: asyncio.TimerHandle | None = None
        self._save_task: asyncio.Task[None] | None = None
        if auto_load and self.path is not None and self.path.exists():
            self.load()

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

    def ensure_rpl_isolation(self, *, extra_used: set[int] | None = None, persist: bool = True) -> int:
        """Rotate controller address away from ``0x0001`` or colliding addresses onto ``0x7E88``."""
        with self._lock:
            used = self._used_unicast_locked(extra_used)
            cur = self.unicast_address
            if cur != 1 and cur not in used and 1 <= cur <= 0x7FFF:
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
            self._dirty = True
            if persist:
                self.save()
            return chosen

    def apply_startup_stride(self, stride: int = STARTUP_SEQ_STRIDE, *, persist: bool = True) -> int:
        """Advance SEQ by ``+stride`` at startup so unclean restarts never trigger node RPL drops."""
        with self._lock:
            if not self.keys_ready:
                return self.seq
            step = max(1, int(stride))
            bumped = min(0xFFFFFF, self.seq + step)
            self.seq = bumped
            self._dirty = True
            if persist:
                self.save()
            return bumped

    def next_seq(self, count: int = 1) -> int:
        """Allocate *count* contiguous 24-bit SEQ numbers and persist periodically."""
        with self._lock:
            n = max(1, int(count))
            val = self.seq & 0xFFFFFF
            if val == 0:
                val = 1
            if val + n > 0xFFFFFF:
                raise RuntimeError("SIG Mesh SEQ exhausted on current IV Index; trigger IV Update")
            self.seq = val + n
            iv_changed = self.iv_index != self._persisted_iv
            if self.seq > self._reserved_seq or iv_changed:
                self._reserved_seq = min(0xFFFFFF, self.seq + SEQ_BLOCK_RESERVE)
                self._schedule_urgent_save()
            elif ((self.seq - self._persisted_seq) & 0xFFFFFF) >= SEQ_PERSIST_STEP:
                self._schedule_debounced_save()
            return val

    def next_tid(self) -> int:
        with self._lock:
            val = self._tid & 0xFF
            self._tid = (val + 1) & 0xFF or 1
            return val

    def update_iv_index(self, iv_index: int, *, iv_update: bool = False, persist: bool = True) -> None:
        with self._lock:
            new_iv = int(iv_index) & 0xFFFFFFFF
            if new_iv < self.iv_index or new_iv > self.iv_index + 42:
                return
            changed = False
            if new_iv > self.iv_index:
                self.iv_index = new_iv
                self.iv_update_in_progress = iv_update
                if not iv_update:
                    self.seq = 1
                changed = True
            elif self.iv_update_in_progress and not iv_update:
                self.iv_update_in_progress = False
                self.seq = 1
                changed = True
            if changed:
                if persist:
                    self._schedule_urgent_save()
                else:
                    self._dirty = True

    def record_learned_rule(self, did: str, rule: MeshRule, *, learned_proto: str = "") -> None:
        with self._lock:
            dev = self.devices.get(did)
            if dev is None:
                return
            changed = dev.learned_rules.get((rule.siid, rule.piid)) != rule
            dev.learned_rules[(rule.siid, rule.piid)] = rule
            dev.formats[(rule.siid, rule.piid)] = rule.fmt
            if learned_proto and dev.learned_proto != learned_proto:
                dev.learned_proto = learned_proto
                changed = True
            if changed:
                self._schedule_debounced_save()

    def register_device(self, spec: MeshDeviceSpec) -> None:
        with self._lock:
            if spec.mac:
                with contextlib.suppress(ValueError):
                    spec.mac = normalize_mac(spec.mac)
            normalize_single_light_sig_rules(spec)
            self.devices[spec.did] = spec
            self._addr_cache.clear()
            self._rev += 1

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

    def _build_payload_locked(self) -> dict[str, Any]:
        persisted_seq = max(self.seq, self._reserved_seq)
        payload = {
            "iv_index": self.iv_index,
            "iv_update_in_progress": self.iv_update_in_progress,
            "unicast_address": self.unicast_address,
            "seq": persisted_seq,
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
            "proxy_health_seeds": self.proxy_health_seeds,
        }
        self._persisted_seq = persisted_seq
        self._reserved_seq = max(self._reserved_seq, persisted_seq)
        self._persisted_iv = self.iv_index
        self._dirty = False
        return payload

    def save(self, *, fsync: bool = True) -> None:
        if self.path is None:
            return
        with self._lock:
            payload = self._build_payload_locked()
        raw = _serialize_payload(payload)
        with self._io_lock:
            if raw == self._last_raw and not (fsync and self._unfsynced):
                return
            atomic_write_json(
                self.path,
                payload,
                mode=0o600,
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
                fsync=fsync,
            )
            self._last_raw = raw
            self._unfsynced = not fsync

    def _schedule_debounced_save(self) -> None:
        if self.path is None:
            return
        with self._lock:
            self._dirty = True
            loop = _running_loop()
            if loop is None:
                self.save(fsync=False)
                return
            if self._save_handle is not None and not self._save_handle.cancelled():
                return
            self._save_handle = loop.call_later(self._save_debounce_s, self._on_save_timer)

    def _schedule_urgent_save(self) -> None:
        if self.path is None:
            return
        with self._lock:
            self._dirty = True
            if self._save_handle is not None:
                self._save_handle.cancel()
                self._save_handle = None
            loop = _running_loop()
            if loop is None:
                self.save(fsync=True)
                return
            self._start_bg_save(loop, fsync=True)

    def _on_save_timer(self) -> None:
        self._save_handle = None
        if not self._dirty or self.path is None:
            return
        loop = _running_loop()
        if loop is None:
            self.save(fsync=False)
            return
        self._start_bg_save(loop, fsync=False)

    def _start_bg_save(self, loop: asyncio.AbstractEventLoop, *, fsync: bool) -> None:
        prev = self._save_task

        async def _run() -> None:
            if prev is not None and not prev.done():
                with contextlib.suppress(BaseException):
                    await prev
            await asyncio.to_thread(self.save, fsync=fsync)

        task = loop.create_task(_run(), name="mesh-state-save")
        self._save_task = task

        def _done(t: asyncio.Task[None]) -> None:
            if self._save_task is t:
                self._save_task = None
            if not t.cancelled():
                with contextlib.suppress(BaseException):
                    t.exception()

        task.add_done_callback(_done)

    async def flush(self, *, fsync: bool = True) -> None:
        """Cancel pending debounced save and flush state off the event loop."""
        handle = self._save_handle
        self._save_handle = None
        if handle is not None:
            handle.cancel()
        prev = self._save_task
        if prev is not None and not prev.done():
            with contextlib.suppress(BaseException):
                await prev
        if self.path is not None and (self._dirty or (fsync and self._unfsynced)):
            await asyncio.to_thread(self.save, fsync=fsync)

    def load(self) -> None:
        if self.path is None:
            return
        doc = _read_json_capped(self.path)
        if doc is None:
            return
        with self._lock:
            if isinstance(doc.get("iv_index"), int):
                self.iv_index = max(0, int(doc["iv_index"])) & 0xFFFFFFFF
            if isinstance(doc.get("iv_update_in_progress"), bool):
                self.iv_update_in_progress = bool(doc["iv_update_in_progress"])
            if isinstance(doc.get("unicast_address"), int) and 1 <= int(doc["unicast_address"]) <= 0x7FFF:
                self.unicast_address = int(doc["unicast_address"])
            if isinstance(doc.get("seq"), int):
                self.seq = max(1, int(doc["seq"]) & 0xFFFFFF)
            raw_seeds = doc.get("proxy_health_seeds")
            if isinstance(raw_seeds, dict):
                self.proxy_health_seeds = {
                    str(k): {
                        str(mk): float(mv)
                        for mk, mv in v.items()
                        if mk in ("rtt_ms", "ema_rssi", "success_rate")
                        and isinstance(mv, (int, float))
                        and not isinstance(mv, bool)
                    }
                    for k, v in raw_seeds.items()
                    if isinstance(k, str) and k.strip() and isinstance(v, dict)
                }
            for item in doc.get("devices") or ():
                if not isinstance(item, dict) or not item.get("did"):
                    continue
                did = str(item["did"])
                rules: dict[tuple[int, int], MeshRule] = {}
                formats: dict[tuple[int, int], str] = {}
                for raw_r in item.get("learned_rules") or ():
                    if not isinstance(raw_r, dict):
                        continue
                    siid = int(raw_r.get("siid", 0))
                    piid = int(raw_r.get("piid", 0))
                    fmt = str(raw_r.get("fmt") or "bool")
                    idx = int(raw_r.get("index", 0))
                    notify = str(raw_r.get("notify") or "C5")
                    if siid > 0 and piid > 0:
                        rules[(siid, piid)] = MeshRule(siid=siid, piid=piid, fmt=fmt, index=idx, notify=notify)
                        formats[(siid, piid)] = fmt
                existing = self.devices.get(did)
                if existing is not None:
                    existing.learned_rules.update(rules)
                    existing.formats.update(formats)
                    if not existing.learned_proto and item.get("learned_proto"):
                        existing.learned_proto = str(item["learned_proto"])
                    normalize_single_light_sig_rules(existing)
                else:
                    spec = MeshDeviceSpec(
                        did=did,
                        mac=str(item.get("mac") or ""),
                        pri_address=int(item.get("pri_address") or 0),
                        ele_num=max(1, min(16, int(item.get("ele_num") or 1))),
                        pdid=int(item.get("pdid") or 0),
                        model=str(item.get("model") or ""),
                        category=str(item.get("category") or "switch"),
                        proto=str(item.get("proto") or "auto"),
                        learned_proto=str(item.get("learned_proto") or ""),
                        learned_rules=rules,
                        formats=formats,
                    )
                    normalize_single_light_sig_rules(spec)
                    self.devices[did] = spec
            self._addr_cache.clear()
            self._rev += 1
            self._loaded = True
            self._persisted_seq = self.seq
            self._reserved_seq = self.seq
            self._persisted_iv = self.iv_index
            self._dirty = False
            self._unfsynced = False
            self._last_raw = _serialize_payload(self._build_payload_locked())
