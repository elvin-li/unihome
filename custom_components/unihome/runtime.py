"""Per-config-entry runtime: owns the stack, fans bus pushes out to entities and the panel."""
from __future__ import annotations

import asyncio
import collections
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from . import stack_adapter as sa
from .const import DOMAIN, LOG_BUFFER, PANEL_URL_PATH, PUSH_COALESCE_S, merged_options
from .entity import EntityManager

_LOG = logging.getLogger(__name__)

DeviceCb = Callable[[str, Any], None]

_HEX_SECRET = re.compile(r"\b[0-9a-fA-F]{24,}\b")
_KV_SECRET = re.compile(r"(?i)\b(token|password|bindkey|key|secret|ssecurity|cookie)(\W{1,3})(\S+)")


def scrub(text: str) -> str:
    """Remove token-like strings from a log line."""
    text = _KV_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}**REDACTED**", text)
    return _HEX_SECRET.sub("**REDACTED**", text)


class LogBuffer(logging.Handler):
    """Ring buffer of recent ``unihome`` log records for the panel (scrubbed)."""

    def __init__(self, size: int = LOG_BUFFER) -> None:
        super().__init__(logging.DEBUG)
        self.records: collections.deque[dict[str, Any]] = collections.deque(maxlen=size)
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = scrub(record.getMessage())
        except Exception:
            msg = "(unformattable log record)"
        row = {"ts": record.created, "level": record.levelname.lower(), "name": record.name, "msg": msg[:2000]}
        self.records.append(row)
        for cb in tuple(self.listeners):
            try:
                cb(row)
            except Exception:
                pass


class UniHomeRuntime:
    def __init__(self, hass: HomeAssistant, entry: Any, stack: Any, bus: Any, account: Any = None,
                 wizard: Any = None) -> None:
        self.hass = hass
        self.entry = entry
        self.stack = stack
        self.bus = bus
        self.hub = stack.hub
        self.account = account
        if wizard is None:
            from .wizard import RootWizard

            wizard = RootWizard(lambda: list(self.hub.devices.values()))
        self.wizard = wizard
        self._refreshed: set[str] = set()
        self.pending_region: str | None = None    # region of a running cloud login
        self.reload_scheduled = False
        self._poll_task: asyncio.Task | None = None
        self.manager = EntityManager(self)
        self.logs = LogBuffer()
        self.excluded: set[str] = set()
        self.started = time.time()
        self._listeners: dict[str, list[DeviceCb]] = {}
        self._unsubs: list[Callable[[], None]] = []
        self._panel_subs: list[Callable[[dict[str, Any]], None]] = []
        self._dirty: set[str] = set()
        self._flush_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def options(self) -> dict[str, Any]:
        return merged_options(dict(self.entry.options))

    # -------------------------------------------------------------- wiring

    def start(self) -> None:
        prop, event, avail, _devices = sa.bus_topics()
        self._unsubs += [
            self.bus.subscribe(prop, self._on_prop),
            self.bus.subscribe(event, self._on_event),
            self.bus.subscribe(avail, self._on_avail),
            self.hub.on_device(self._on_device),
        ]
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).addHandler(self.logs)

    def start_polling(self) -> None:
        """Refresh devices that have no push transport every ``poll_interval`` s (0 = off)."""
        interval = int(self.options.get("poll_interval") or 0)
        if interval > 0 and self._poll_task is None:
            self._poll_task = self.hass.async_create_task(self._poll_loop(interval))

    async def _poll_loop(self, interval: int) -> None:
        while True:
            await asyncio.sleep(interval)
            await self.async_poll_once()

    async def async_poll_once(self) -> int:
        push = {sa.kind_str(t.kind) for t in self.stack.transports if getattr(t, "supports_push", False)}
        n = 0
        for did in list(self.hub.devices):
            srcs = {sa.kind_str(s) for s in self.hub.sources(did)}
            if not srcs or srcs & push or did in self.excluded:
                continue
            try:
                await self.hub.refresh(did)
                n += 1
            except Exception as e:
                _LOG.debug("poll of %s failed: %s", did, type(e).__name__)
        return n

    async def async_stop(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs.clear()
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).removeHandler(self.logs)
        if self._flush_handle is not None:
            self._flush_handle.cancel()
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        for t in tuple(self._tasks):
            t.cancel()
        try:
            await sa.maybe_await(self.stack.stop())
        finally:
            close = getattr(self.account, "async_close", None)
            if callable(close):
                await close()

    def _spawn(self, coro: Any) -> None:
        t = self.hass.async_create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def async_add_all(self) -> int:
        n = 0
        for did in list(self.hub.devices):
            n += await self.async_add_device(did)
        return n

    async def async_add_device(self, did: str) -> int:
        """Device registry entry (room -> area), its entities, one initial read."""
        info = self.hub.device(did)
        if info is None or did in self.excluded:
            return 0
        self.async_register_device(info)
        n = await self.manager.async_add_device(did)
        if did not in self._refreshed and self.hub.spec_for(did) is not None:
            self._refreshed.add(did)
            self._spawn(self._initial_refresh(did))
        return n

    async def _initial_refresh(self, did: str) -> None:
        try:
            await self.hub.refresh(did)
        except Exception as e:
            _LOG.debug("initial read of %s failed: %s", did, type(e).__name__)
        self._notify(did, "prop", None)

    # ------------------------------------------------------------ bus input

    @callback
    def _on_prop(self, pv: Any) -> None:
        key = getattr(pv, "key", None)
        if key is None or getattr(pv, "code", 0) != 0:
            return
        # call_soon: the core Hub may be subscribed after us; let it store first
        self.hass.loop.call_soon(self._notify, key.did, "prop", (key.siid, key.piid))

    @callback
    def _on_event(self, ev: Any) -> None:
        did = getattr(ev, "did", None)
        if did is not None:
            self._notify(did, "event", ev)

    @callback
    def _on_avail(self, payload: Any) -> None:
        try:
            did = payload[0]
        except (TypeError, IndexError):
            return
        self.hass.loop.call_soon(self._notify, did, "avail", None)

    @callback
    def _on_device(self, info: Any, is_new: bool) -> None:
        self._spawn(self.async_add_device(info.did))
        self._notify(info.did, "device", None)

    def subscribe(self, did: str, cb: DeviceCb) -> Callable[[], None]:
        self._listeners.setdefault(did, []).append(cb)

        def _unsub() -> None:
            lst = self._listeners.get(did, [])
            if cb in lst:
                lst.remove(cb)

        return _unsub

    def _notify(self, did: str, kind: str, payload: Any) -> None:
        for cb in tuple(self._listeners.get(did, ())):
            try:
                cb(kind, payload)
            except Exception:
                _LOG.exception("entity update failed for %s", did)
        if self._panel_subs:
            self._dirty.add(did)
            if self._flush_handle is None:
                self._flush_handle = self.hass.loop.call_later(PUSH_COALESCE_S, self._flush_panel)

    # ---------------------------------------------------------------- panel

    def panel_subscribe(self, cb: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._panel_subs.append(cb)
        self.logs.listeners.append(lambda row: cb({"type": "log", "log": row}))
        log_cb = self.logs.listeners[-1]

        def _unsub() -> None:
            if cb in self._panel_subs:
                self._panel_subs.remove(cb)
            if log_cb in self.logs.listeners:
                self.logs.listeners.remove(log_cb)

        return _unsub

    @callback
    def _flush_panel(self) -> None:
        self._flush_handle = None
        dids, self._dirty = self._dirty, set()
        devs = [self.device_payload(d) for d in dids if self.hub.device(d) is not None]
        if not devs:
            return
        msg = {"type": "devices", "devices": devs}
        for cb in tuple(self._panel_subs):
            try:
                cb(msg)
            except Exception:
                _LOG.debug("panel push failed")

    def device_payload(self, did: str) -> dict[str, Any]:
        info = self.hub.device(did)
        sources = sorted(sa.kind_str(s) for s in self.hub.sources(did))
        lat = {r["kind"]: r["rtt_ms"] for r in sa.health_rows(self.stack)}
        route = self.route(did)
        path = sources_by_priority(sources)
        if route.get("path"):
            path = [route["path"], *[p for p in route.get("fallbacks") or [] if p != route["path"]]]
        latency = {s: lat.get(s) for s in sources}
        if route.get("kind") and route.get("p50_ms") is not None:
            latency[route["kind"]] = route["p50_ms"]
        return {
            "did": did,
            "name": info.name or info.model or did,
            "model": info.model,
            "protocol": info.protocol,
            "parent_did": info.parent_did,
            "room": room_of(info),
            "online": info.online,
            "sources": sources,
            "path": path,
            "route": route,
            "latency_ms": latency,
            "entities": self.manager.by_device.get(did, 0),
        }

    def route(self, did: str) -> dict[str, Any]:
        fn = getattr(self.stack.router, "snapshot", None)
        if not callable(fn):
            return {}
        try:
            return dict((fn([did]) or {}).get(did) or {})
        except Exception:
            return {}

    def status(self) -> dict[str, Any]:
        st = self.stack
        logged = getattr(st, "cloud_logged_in", None)
        metrics = getattr(st, "metrics", None)
        account = self.account.summary() if self.account is not None else None
        if account is not None:
            logged = account["logged_in"]
        snap = getattr(st, "snapshot", None)
        return {
            "mode": self.entry.data.get("mode"),
            "cloud_logged_in": bool(logged() if callable(logged) else logged),
            "account": account,
            "warnings": list(getattr(st, "warnings", None) or []),
            "router": (snap() or {}).get("router") if callable(snap) else None,
            "ble": getattr(getattr(st, "ble", None), "stats", None),
            "transports": sa.health_rows(st),
            "devices": len(self.hub.devices),
            "entities": len(self.manager.known),
            "uptime_s": round(time.time() - self.started),
            "metrics": metrics() if callable(metrics) else None,
        }

    # -------------------------------------------------------------- control

    def value(self, did: str, siid: int, piid: int) -> Any:
        pv = self.hub.cached(sa.prop_key(did, siid, piid))
        return None if pv is None else pv.value

    def available(self, did: str) -> bool:
        info = self.hub.device(did)
        return info is not None and info.online is not False

    def value_list(self, did: str, siid: int, piid: int) -> list[tuple[Any, str]]:
        spec = self.hub.spec_for(did)
        p = spec.prop(siid, piid) if spec is not None else None
        if p is None:
            return []
        return [(i.value, i.description) for i in p.value_list]

    async def async_set(self, did: str, values: Mapping[tuple[int, int], Any]) -> None:
        try:
            res = await self.hub.set_props(did, dict(values))
        except Exception as e:
            raise HomeAssistantError(f"UniHome: set failed on {did}: {e}") from e
        bad = [r for r in res if getattr(r, "code", 0) != 0]
        self._notify(did, "prop", None)
        if bad or not res:
            code = bad[0].code if bad else -1
            raise HomeAssistantError(f"UniHome: device {did} rejected the write (code {code})")

    async def async_action(self, did: str, siid: int, aiid: int, params: tuple = ()) -> Any:
        try:
            return await self.hub.action(did, siid, aiid, params)
        except Exception as e:
            raise HomeAssistantError(f"UniHome: action {siid}.{aiid} failed on {did}: {e}") from e

    # ---------------------------------------------------------------- areas

    def device_info(self, info: Any) -> dict[str, Any]:
        from homeassistant.helpers.device_registry import DeviceInfo

        kw: dict[str, Any] = {
            "identifiers": {(DOMAIN, info.did)},
            "name": info.name or info.model or info.did,
            "model": info.model or None,
            "manufacturer": manufacturer(info.model),
            "configuration_url": f"homeassistant://{PANEL_URL_PATH}",
        }
        room = room_of(info)
        if room:
            kw["suggested_area"] = room
        if info.parent_did and self.hub.device(info.parent_did) is not None:
            kw["via_device"] = (DOMAIN, info.parent_did)
        return DeviceInfo(**kw)

    @callback
    def async_register_device(self, info: Any) -> Any:
        """Create / update the HA device; the cloud room becomes its area if it has none."""
        from homeassistant.helpers import area_registry as ar
        from homeassistant.helpers import device_registry as dr

        dev_reg = dr.async_get(self.hass)
        if info.parent_did and info.parent_did != info.did:
            parent = self.hub.device(info.parent_did)
            if parent is not None and dev_reg.async_get_device(identifiers={(DOMAIN, parent.did)}) is None:
                self.async_register_device(parent)
        kw = dict(self.device_info(info))
        kw.pop("suggested_area", None)
        dev = dev_reg.async_get_or_create(config_entry_id=self.entry.entry_id, **kw)
        room = room_of(info)
        if room and dev is not None and not dev.area_id:
            area = ar.async_get(self.hass).async_get_or_create(room)
            dev_reg.async_update_device(dev.id, area_id=area.id)
        return dev

    async def async_sync_area(self, info: Any) -> None:
        self.async_register_device(info)


_PRIORITY = {k: i for i, k in enumerate(
    ("xiaomihub", "gateway_root", "central_mips", "miio_lan", "cloud_mqtt", "cloud_http"))}


def sources_by_priority(sources: list[str]) -> list[str]:
    return sorted(sources, key=lambda s: _PRIORITY.get(s, 99))


def room_of(info: Any) -> str | None:
    extra = getattr(info, "extra", None) or {}
    room = extra.get("room") or extra.get("room_name")
    return str(room) if room else None


def manufacturer(model: str | None) -> str:
    vendor = (model or "").split(".", 1)[0]
    return {"lumi": "Aqara", "yeelink": "Yeelight", "zhimi": "Smartmi", "chuangmi": "Chuangmi",
            "roborock": "Roborock", "dreame": "Dreame", "dmaker": "Dmaker"}.get(vendor, "Xiaomi")
