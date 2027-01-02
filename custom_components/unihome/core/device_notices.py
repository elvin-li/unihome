"""Device added / removed notices.

After the device list changes (a cloud sync or a hub listing its devices), UniHome shows one
HA persistent notification with the names and counts, and fires one HA bus event per device
for automations:

* ``unihome_device_added``   ``{entry_id, did, name, model, sources: [kind]}``
* ``unihome_device_removed`` ``{entry_id, did, name, model}``

How a change is detected: every transport publishes its full device list on the UniHome bus
(``DEVICES``, ``(kind, [DeviceInfo])``). The devices seen so far, with the kinds that listed
them, are kept in a small HA ``Store`` so a restart or reload does not announce the whole
home again. A device is *added* when a list names it for the first time. It is *removed* when
every kind that listed it has published a new, non-empty list without it. Nothing is ever
judged removed because a path is slow to come up, because a list is empty, or from a kind
that has several instances (two rooted gateways publish under the same kind, so one list
leaving a device out says nothing). On the first run (no stored list) the first
``seed_s`` seconds are taken as the starting list and announce nothing.

Changes are collected for ``debounce_s`` after the last one (at most ``max_wait_s``), so a
sync that adds 40 devices gives one notification. A device added and removed inside one
window cancels out. Devices excluded by the import filters get no notice. No settings page:
this follows the one-interface rule (docs/lanes/UI_CONFIG.md).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import Callable
from typing import Any

from unihome.net.jsonwire import dumps_compact as _json_dumps

from .stack_adapter import kind_str

_LOG = logging.getLogger(__name__)

EVENT_ADDED = "unihome_device_added"
EVENT_REMOVED = "unihome_device_removed"
STORE_VERSION = 1
DEBOUNCE_S = 10.0
MAX_WAIT_S = 60.0
SEED_S = 120.0
NAMES_SHOWN = 10


def _known_sig(known: dict[str, dict[str, Any]]) -> str:
    raw = _json_dumps(known, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


_ECOSYSTEM_PREFIXES = (
    "zhonghong:", "haier:", "aqara:", "gree:", "midea:", "daikin:",
    "broadlink:", "tuya:", "homeconnect:", "tplink:", "shelly:",
    "yeelight:", "wiz:", "hue:",
)
_ECOSYSTEM_TRANSPORT_NAMES = frozenset({
    "ZhongHongTransport",
    "HaierLanTransport",
    "AqaraLanTransport",
    "GreeTransport",
    "MideaTransport",
    "DaikinTransport",
    "BroadlinkTransport",
    "TuyaTransport",
    "HomeConnectTransport",
    "TpLinkTransport",
    "ShellyTransport",
    "YeelightTransport",
    "WizTransport",
    "HueTransport",
})


def _is_ecosystem_transport(t: Any) -> bool:
    """True for ecosystem/plugin transports sharing ``miio_lan`` kind."""
    if t is None:
        return False
    mod = str(getattr(type(t), "__module__", "") or "")
    if mod.startswith("unihome.platforms."):
        return True
    iid = str(getattr(getattr(t, "health", None), "instance_id", "") or "")
    if iid.startswith(_ECOSYSTEM_PREFIXES):
        return True
    return type(t).__name__ in _ECOSYSTEM_TRANSPORT_NAMES


def _can_reach_safe(t: Any, did: str) -> bool:
    can_reach = getattr(t, "can_reach", None)
    if not callable(can_reach):
        return False
    try:
        return bool(can_reach(did))
    except Exception:
        return False


def _default_clock() -> float:
    return time.monotonic()


class DeviceNotices:
    __slots__ = (
        "_buffer",
        "_clock",
        "_dirty",
        "_first_change",
        "_flush_lock",
        "_flush_task",
        "_handle",
        "_load_lock",
        "_persisted_sig",
        "_seed_until",
        "_stopped",
        "_store",
        "added",
        "debounce_s",
        "entry_id",
        "hass",
        "known",
        "loaded",
        "max_wait_s",
        "notified",
        "removed",
        "reported_kinds",
        "rt",
        "seed_s",
    )

    def __init__(self, rt: Any, *, store: Any = None, debounce_s: float = DEBOUNCE_S,
                 max_wait_s: float = MAX_WAIT_S, seed_s: float = SEED_S,
                 clock: Callable[[], float] = _default_clock) -> None:
        self.rt = rt
        self.hass = rt.hass
        self.entry_id = str(getattr(rt.entry, "entry_id", "") or "")
        self._store = store
        self.debounce_s = debounce_s
        self.max_wait_s = max_wait_s
        self.seed_s = seed_s
        self._clock = clock
        self.known: dict[str, dict[str, Any]] = {}     # did -> {name, model, sources}
        self.reported_kinds: set[str] = set()
        self.loaded = False
        self._seed_until: float | None = None          # first run: silent until then
        self._buffer: list[Any] = []
        self.added: dict[str, dict[str, Any]] = {}     # pending notice
        self.removed: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._persisted_sig: str | None = None
        self._first_change: float | None = None
        self._load_lock = asyncio.Lock()
        self._flush_lock = asyncio.Lock()
        self._flush_task: asyncio.Task[None] | None = None
        self._handle: asyncio.TimerHandle | None = None
        self._stopped = False
        self.notified = 0                              # notifications shown (diagnostics)

    # ------------------------------------------------------------ lifecycle
    def _get_store(self) -> Any:
        if self._store is None:
            from homeassistant.helpers.storage import Store

            self._store = Store(
                self.hass, STORE_VERSION, f"unihome.{self.entry_id}.known_devices", private=True
            )
        return self._store

    async def async_ensure_loaded(self) -> None:
        if self.loaded or self._stopped:
            return
        await self.async_start()

    async def async_start(self) -> None:
        if self.loaded or self._stopped:
            return
        async with self._load_lock:
            if self.loaded or self._stopped:
                return
            try:
                data = await self._get_store().async_load()
            except Exception:
                _LOG.debug("known-device list could not be loaded")
                data = None
            if self._stopped:
                self._buffer.clear()
                return
            devs = data.get("devices") if isinstance(data, dict) else None
            if isinstance(devs, dict):
                for did, rec in devs.items():
                    if isinstance(did, str) and isinstance(rec, dict):
                        self.known[did] = {"name": rec.get("name"), "model": rec.get("model"),
                                           "sources": [s for s in rec.get("sources") or []
                                                       if isinstance(s, str)]}
                self._persisted_sig = _known_sig(self.known)
            else:
                self._seed_until = self._clock() + self.seed_s
                self._persisted_sig = _known_sig({})
            self.loaded = True
            # Replay events buffered during store load, then sync devices already in the hub.
            hub = getattr(self.rt, "hub", None)
            if hub is not None:
                for did, info in list(hub.devices.items()):
                    for k in hub.sources(did) or ():
                        self._listed(kind_str(k), did, info)
            buf, self._buffer = self._buffer, []
            for payload in buf:
                self.on_devices(payload)
            if self._dirty:
                self._schedule()

    async def async_stop(self) -> None:
        self._stopped = True
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        if self._flush_task is not None and not self._flush_task.done():
            with contextlib.suppress(Exception):
                await self._flush_task
        if self.loaded:
            await self._flush()

    def forget(self, did: str) -> None:
        """Purge ``did`` from tracked known-device state when explicitly dropped."""
        d = str(did or "").strip()
        if not d:
            return
        removed_known = self.known.pop(d, None) is not None
        self.added.pop(d, None)
        if removed_known:
            self._dirty = True
            if self.loaded and not self._stopped and getattr(self.hass, "loop", None) is not None:
                with contextlib.suppress(Exception):
                    self._schedule()

    # ------------------------------------------------------------ input
    def on_devices(self, payload: Any) -> None:
        """Bus ``DEVICES`` subscriber: ``(kind, [DeviceInfo])``, the kind's full list."""
        if self._stopped:
            return
        if not self.loaded:
            self._buffer.append(payload)
            return
        try:
            kind, infos = payload
            infos = list(infos)
        except (TypeError, ValueError):
            return
        k = kind_str(kind)
        listed: set[str] = set()
        for info in infos:
            did = getattr(info, "did", None)
            if isinstance(did, str) and did:
                listed.add(did)
                self._listed(k, did, info)
        origin = getattr(payload, "origin", None)
        origin_eco = _is_ecosystem_transport(origin)
        if listed:
            if k != "miio_lan" or not origin_eco:
                self.reported_kinds.add(k)
            try:
                transports = self.rt._router_transports()
            except Exception:
                transports = ()
            if not self._multi(k, transports):
                eco_transports = []
                if k == "miio_lan" and not origin_eco:
                    eco_transports = [
                        t for _, t in transports
                        if kind_str(t.kind) == k and _is_ecosystem_transport(t)
                    ]
                for did in [d for d, rec in self.known.items() if k in rec["sources"] and d not in listed]:
                    if origin_eco:
                        can_reach = getattr(origin, "can_reach", None)
                        if callable(can_reach):
                            try:
                                if not can_reach(did):
                                    continue
                            except Exception:
                                continue
                        else:
                            continue
                    elif eco_transports and any(_can_reach_safe(t, did) for t in eco_transports):
                        continue
                    rec = self.known[did]
                    rec["sources"].remove(k)
                    self._dirty = True
                    if not rec["sources"]:
                        del self.known[did]
                        if self.added.pop(did, None) is None and not self._seeding() and not self._excluded(did):
                            self.removed[did] = rec
        if self._dirty:
            self._schedule()

    def _listed(self, kind: str, did: str, info: Any) -> None:
        name = self._name(did, info)
        model = getattr(info, "model", None) or None
        rec = self.known.get(did)
        if rec is None:
            rec = self.known[did] = {"name": name, "model": model, "sources": [kind]}
            self._dirty = True
            if self.removed.pop(did, None) is None and not self._seeding() and not self._excluded(did):
                self.added[did] = rec
            return
        if kind not in rec["sources"]:
            rec["sources"].append(kind)
            self._dirty = True
        if name and name != did and rec.get("name") != name:
            rec["name"] = name
            self._dirty = True
        if model and rec.get("model") != model:
            rec["model"] = model
            self._dirty = True

    # ------------------------------------------------------------ helpers
    def _seeding(self) -> bool:
        if self._seed_until is None:
            return False
        if self._clock() < self._seed_until:
            return True
        self._seed_until = None
        return False

    def _name(self, did: str, info: Any) -> str:
        hub = getattr(self.rt, "hub", None)
        merged = hub.device(did) if hub is not None else None
        for src in (merged, info):
            n = getattr(src, "name", None)
            if isinstance(n, str) and n.strip():
                return n.strip()
        return did

    def _excluded(self, did: str) -> bool:
        try:
            return did in self.rt.excluded or bool(self.rt._judge(did))
        except Exception:
            return False

    def _multi(self, kind: str, transports: Any = None) -> bool:
        """True when several router paths share ``kind`` (their lists cannot be told apart)."""
        if transports is None:
            try:
                transports = self.rt._router_transports()
            except Exception:
                return False
        count = 0
        for _, t in transports:
            if kind_str(t.kind) == kind and (kind != "miio_lan" or not _is_ecosystem_transport(t)):
                count += 1
                if count > 1:
                    return True
        return False

    def _schedule(self) -> None:
        if self._stopped:
            return
        now = self._clock()
        if self._first_change is None:
            self._first_change = now
        delay = min(self.debounce_s, max(0.0, self._first_change + self.max_wait_s - now))
        if self._handle is not None:
            self._handle.cancel()
        self._handle = self.hass.loop.call_later(delay, self._fire_flush)

    def _fire_flush(self) -> None:
        self._handle = None
        if self._stopped:
            return
        t = self.hass.async_create_task(self._flush())
        if isinstance(t, asyncio.Task):
            self._flush_task = t

            def _clear_flush(done_t: asyncio.Task[None]) -> None:
                if self._flush_task is done_t:
                    self._flush_task = None
                if not done_t.cancelled():
                    exc = done_t.exception()
                    if exc is not None:
                        _LOG.debug("device notices flush failed: %s", type(exc).__name__)

            t.add_done_callback(_clear_flush)
        tasks = getattr(self.rt, "_tasks", None)
        if isinstance(tasks, set):
            tasks.add(t)
            t.add_done_callback(tasks.discard)

    # ------------------------------------------------------------ output
    async def _flush(self) -> None:
        async with self._flush_lock:
            self._first_change = None
            added, self.added = self.added, {}
            removed, self.removed = self.removed, {}
            if added or removed:
                self._announce(added, removed)
            if self._dirty:
                known_snap = {
                    d: {
                        "name": r.get("name"),
                        "model": r.get("model"),
                        "sources": list(r.get("sources") or ()),
                    }
                    for d, r in self.known.items()
                }
                sig = _known_sig(known_snap)
                if sig == self._persisted_sig:
                    self._dirty = False
                    return
                self._dirty = False
                try:
                    await self._get_store().async_save({"devices": known_snap})
                    self._persisted_sig = sig
                except Exception:
                    self._dirty = True
                    _LOG.debug("known-device list could not be saved")

    def _announce(self, added: dict[str, dict[str, Any]], removed: dict[str, dict[str, Any]]) -> None:
        bus = getattr(self.hass, "bus", None)
        fire = getattr(bus, "async_fire", None)
        if callable(fire):
            for did, rec in added.items():
                fire(EVENT_ADDED, {"entry_id": self.entry_id, "did": did, "name": rec.get("name"),
                                   "model": rec.get("model"), "sources": list(rec["sources"])})
            for did, rec in removed.items():
                fire(EVENT_REMOVED, {"entry_id": self.entry_id, "did": did,
                                     "name": rec.get("name"), "model": rec.get("model")})
        title, message = notice_text(added, removed, self._lang())
        try:
            from homeassistant.components import persistent_notification as pn

            pn.async_create(self.hass, message, title=title,
                            notification_id=f"unihome_devices_{self.entry_id}")
            self.notified += 1
        except Exception:
            _LOG.debug("persistent notification could not be shown")

    def _lang(self) -> str:
        try:
            return str(self.rt.language or "")
        except Exception:
            return ""


def _names(recs: dict[str, dict[str, Any]], sep: str, more: Callable[[int], str]) -> str:
    names = sorted(str(r.get("name") or d) for d, r in recs.items())
    shown = sep.join(names[:NAMES_SHOWN])
    rest = len(names) - NAMES_SHOWN
    return shown + (more(rest) if rest > 0 else "")


def notice_text(added: dict[str, dict[str, Any]], removed: dict[str, dict[str, Any]],
                lang: str) -> tuple[str, str]:
    """(title, message) of the notification; Chinese for zh*, else English."""
    lines = []
    if lang.lower().startswith("zh"):
        if added:
            lines.append(f"新增 {len(added)} 个设备:" + _names(added, "、", lambda n: f" 等(另有 {n} 个)"))
        if removed:
            lines.append(f"移除 {len(removed)} 个设备:" + _names(removed, "、", lambda n: f" 等(另有 {n} 个)"))
        return "UniHome 设备变化", "\n".join(lines)
    if added:
        n = len(added)
        lines.append(f"{n} device{'s' if n != 1 else ''} added: "
                     + _names(added, ", ", lambda k: f" and {k} more"))
    if removed:
        n = len(removed)
        lines.append(f"{n} device{'s' if n != 1 else ''} removed: "
                     + _names(removed, ", ", lambda k: f" and {k} more"))
    return "UniHome device changes", "\n".join(lines)
