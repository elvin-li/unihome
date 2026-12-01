"""MQTT bridge: Home Assistant discovery, state/command topics, availability.

Topic layout (``B`` = base_topic, ``N`` = node_id, ``D`` = sanitized did, ``O`` = object_id)::

    B/N/status                       online|offline (retained, last will)
    B/N/D/availability               online|offline (retained)
    B/N/D/O/state                    main state          (retained)
    B/N/D/O/brightness|color_temp    light extras        (retained)
    B/N/D/O/set                      command in (never honoured when retained)
    B/N/D/O/brightness/set           light brightness command
    B/N/D/O/color_temp/set           light color temperature command (kelvin)
    B/N/D/O/press                    button action
    <discovery_prefix>/<component>/N_D/O/config   discovery (retained)
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import (
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.net.jsonwire import dumps_compact

from .config import Config, DeviceOverride
from .entities import (
    EntityError,
    EntitySpec,
    coerce_entity,
    decode_command,
    decode_int,
    encode_plain,
    encode_state,
)
from .interfaces import HubLike, optional
from .metrics import Metrics
from .mqtt import Message, MqttClient

_LOG = logging.getLogger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
MAX_COMMAND_BYTES = 1024
BATCH = 16


def safe_id(did: str) -> str:
    return _SAFE.sub("_", did).strip("_") or "x"


@dataclass(slots=True)
class _Route:
    did: str
    spec: EntitySpec
    role: str   # main | brightness | color_temp | press


class MqttBridge:
    def __init__(self, cfg: Config, bus: EventBus, hub: HubLike, mqtt: MqttClient | None = None,
                 metrics: Metrics | None = None) -> None:
        self.cfg, self.bus, self.hub = cfg, bus, hub
        self.mqtt: MqttClient = mqtt  # type: ignore[assignment]  # bound later via bind()
        self.metrics = metrics or Metrics()
        m = cfg.mqtt
        self._base = f"{m.base_topic}/{cfg.node_id}"
        self._prefix = m.discovery_prefix
        self.status_topic = f"{self._base}/status"
        self._tdid: dict[str, str] = {}                       # did -> topic id
        self._specs: dict[str, list[EntitySpec]] = {}         # did -> entities
        self._devices: dict[str, DeviceInfo] = {}
        self._cmd_routes: dict[str, _Route] = {}
        self._state_routes: dict[tuple[str, int, int], list[tuple[EntitySpec, str]]] = {}
        self._avail_src: dict[str, dict[TransportKind | None, bool]] = {}
        self._last: dict[str, str] = {}                       # topic -> last published payload
        self._disc: dict[str, str] = {}                       # discovery topic -> payload json
        self._unsubs: list[Any] = []
        self._sync_task: asyncio.Task | None = None
        self._sync_lock = asyncio.Lock()
        self._bg: set[asyncio.Task] = set()
        self._cmd_queues: dict[str, asyncio.Queue] = {}
        self._cmd_workers: dict[str, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(4)
        self._started = False
        # perf H4: prop pushes are queued here (last value wins) and written by one
        # flusher task, many publishes per write/drain, instead of one task per prop
        self._pending: dict[str, str] = {}
        self._flusher: asyncio.Task | None = None
        self._state_lock = asyncio.Lock()   # state publishes reach the broker in record order

    # ---- lifecycle --------------------------------------------------------
    def bind(self, mqtt: MqttClient) -> None:
        self.mqtt = mqtt

    def attach(self) -> None:
        """Wire handlers. Call before ``mqtt.start()`` so filters are subscribed on connect."""
        b = self._base
        for flt in (f"{b}/+/+/set", f"{b}/+/+/+/set", f"{b}/+/+/press"):
            self.mqtt.subscribe_handler(flt, self._on_command)
        self.mqtt.subscribe_handler(f"{self._prefix}/status", self._on_ha_status)
        self._unsubs += [
            self.bus.subscribe(busmod.PROP, self._on_prop),
            self.bus.subscribe(busmod.AVAILABILITY, self._on_avail),
            self.bus.subscribe(busmod.DEVICES, lambda _p: self.request_sync()),
        ]
        self._started = True

    async def on_connect(self) -> None:
        """Called by the MQTT client after each (re)connect."""
        await self.mqtt.publish(self.status_topic, "online", qos=1, retain=True)
        self._last.clear()
        self._disc.clear()
        await self.sync()

    async def stop(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        tasks = (self._sync_task, self._flusher, *self._bg, *self._cmd_workers.values())
        for t in tasks:
            if t and not t.done():
                t.cancel()
        for t in tasks:
            if t:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        # a clean DISCONNECT suppresses the will, so say goodbye ourselves
        await self.mqtt.publish(self.status_topic, "offline", qos=1, retain=True)

    # ---- topics -----------------------------------------------------------
    def _t(self, did: str, *parts: str) -> str:
        return "/".join((self._base, self._tdid[did], *parts))

    def _assign_tdid(self, did: str) -> bool:
        if did in self._tdid:
            return True
        cand = safe_id(did)
        if cand in self._tdid.values():
            _LOG.error("device id collision after sanitising %r; device skipped", did)
            return False
        self._tdid[did] = cand
        return True

    # ---- sync devices -----------------------------------------------------
    def request_sync(self) -> None:
        if not self._started or self._sync_task and not self._sync_task.done():
            return

        async def _later() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts of DEVICES events
            await self.sync()

        self._sync_task = asyncio.create_task(_later())

    def _entities_for(self, dev: DeviceInfo, ov: DeviceOverride | None) -> list[EntitySpec]:
        raw: Iterable[Any] = ()
        if ov and ov.entities:
            raw = ov.entities
        else:
            fn = optional(self.hub, "entities_for")
            if fn is not None:
                try:
                    raw = fn(dev) or ()
                except Exception:
                    _LOG.exception("entities_for failed for %s", dev.did)
        out: list[EntitySpec] = []
        seen: set[str] = set()
        for r in raw:
            try:
                spec = coerce_entity(r)
            except EntityError as exc:
                _LOG.warning("device %s: bad entity skipped: %s", dev.did, exc)
                continue
            if spec.object_id in seen:
                _LOG.warning("device %s: duplicate object_id %s skipped", dev.did, spec.object_id)
                continue
            seen.add(spec.object_id)
            out.append(spec)
        return out

    async def sync(self) -> None:
        async with self._sync_lock:
            try:
                devices = await self.hub.list_devices()
            except Exception:
                _LOG.exception("list_devices failed")
                return
            overrides = self.cfg.devices
            current = {d.did: d for d in devices if not (overrides.get(d.did) and overrides[d.did].ignore)}
            for did in [d for d in self._devices if d not in current]:
                await self._remove_device(did)
            fresh: list[str] = []
            for did in current:
                self._assign_tdid(did)
            for did, dev in current.items():
                if did not in self._tdid:
                    continue
                self._devices[did] = dev
                specs = self._entities_for(dev, overrides.get(did))
                new = did not in self._specs
                self._specs[did] = specs
                self._index(did, specs)
                await self._publish_device(did, dev, specs)
                if new:
                    fresh.append(did)
            if self.cfg.initial_refresh and fresh:
                task = asyncio.create_task(self._refresh(fresh))
                self._bg.add(task)
                task.add_done_callback(self._bg.discard)

    def _index(self, did: str, specs: list[EntitySpec]) -> None:
        for k in [k for k in self._state_routes if k[0] == did]:
            del self._state_routes[k]
        for t in [t for t, r in self._cmd_routes.items() if r.did == did]:
            del self._cmd_routes[t]
        for s in specs:
            roles = [("main", s.state_key(did)), ("brightness", s.bright_key(did)),
                     ("color_temp", s.ct_key(did))]
            for role, key in roles:
                if key is not None:
                    self._state_routes.setdefault((did, key.siid, key.piid), []).append((s, role))
            base = self._t(did, s.object_id)
            if s.component == "button":
                self._cmd_routes[f"{base}/press"] = _Route(did, s, "press")
            elif s.component in ("switch", "light", "number", "select"):
                self._cmd_routes[f"{base}/set"] = _Route(did, s, "main")
                if s.component == "light":
                    if s.bright_key(did):
                        self._cmd_routes[f"{base}/brightness/set"] = _Route(did, s, "brightness")
                    if s.ct_key(did):
                        self._cmd_routes[f"{base}/color_temp/set"] = _Route(did, s, "color_temp")

    async def _remove_device(self, did: str) -> None:
        for spec in self._specs.get(did, []):
            topic = self._disc_topic(did, spec)
            await self.mqtt.publish(topic, b"", retain=True)
            self._disc.pop(topic, None)
        if did in self._tdid:
            await self.mqtt.publish(self._t(did, "availability"), b"", retain=True)
        for k in [k for k in self._state_routes if k[0] == did]:
            del self._state_routes[k]
        for t in [t for t, r in self._cmd_routes.items() if r.did == did]:
            del self._cmd_routes[t]
        prefix = f"{self._base}/{self._tdid[did]}/" if did in self._tdid else None
        for t in [t for t in self._last if prefix and t.startswith(prefix)]:
            del self._last[t]
        self._devices.pop(did, None)
        self._specs.pop(did, None)
        self._avail_src.pop(did, None)
        self._tdid.pop(did, None)

    # ---- discovery --------------------------------------------------------
    def _disc_topic(self, did: str, spec: EntitySpec) -> str:
        return f"{self._prefix}/{spec.component}/{self.cfg.node_id}_{self._tdid[did]}/{spec.object_id}/config"

    def discovery_payload(self, dev: DeviceInfo, spec: EntitySpec) -> dict[str, Any]:
        did = dev.did
        ov = self.cfg.devices.get(did)
        dev_name = (ov.name if ov and ov.name else dev.name) or dev.model or did
        device: dict[str, Any] = {
            "identifiers": [f"unihome_{did}"],
            "name": dev_name,
            "model": dev.model,
            "manufacturer": "Xiaomi",
        }
        if ov and ov.room:
            device["suggested_area"] = ov.room
        if dev.parent_did and dev.parent_did in self._tdid:
            device["via_device"] = f"unihome_{dev.parent_did}"
        t = lambda *p: self._t(did, spec.object_id, *p)  # noqa: E731
        pl: dict[str, Any] = {
            "name": spec.name or spec.object_id.replace("_", " ").title(),
            "unique_id": f"{self.cfg.node_id}_{self._tdid[did]}_{spec.object_id}",
            "object_id": f"{self._tdid[did]}_{spec.object_id}",
            "has_entity_name": True,
            "device": device,
            "origin": {"name": "UniHome"},
            "availability": [{"topic": self.status_topic}, {"topic": self._t(did, "availability")}],
            "availability_mode": "all",
        }
        for key, val in (("device_class", spec.device_class), ("icon", spec.icon),
                         ("entity_category", spec.entity_category)):
            if val:
                pl[key] = val
        c = spec.component
        if c == "button":
            pl.update(command_topic=t("press"), payload_press="PRESS")
            return pl
        pl["state_topic"] = t("state")
        if c in ("sensor", "number") and spec.unit:
            pl["unit_of_measurement"] = spec.unit
        if c == "sensor" and spec.state_class:
            pl["state_class"] = spec.state_class
        if c in ("switch", "binary_sensor", "light"):
            pl.update(payload_on="ON", payload_off="OFF")
            if c == "switch":
                pl.update(state_on="ON", state_off="OFF")
        if c in ("switch", "light", "number", "select"):
            pl["command_topic"] = t("set")
        if c == "number":
            pl.update(mode="auto")
            for k, v in (("min", spec.min), ("max", spec.max), ("step", spec.step)):
                if v is not None:
                    pl[k] = v
        if c == "select":
            pl["options"] = list(spec.options.values())
        if c == "light":
            modes = ["onoff"]
            if spec.bright_key(did):
                modes = ["brightness"]
                pl.update(brightness_state_topic=t("brightness"), brightness_command_topic=t("brightness/set"),
                          brightness_scale=spec.bright_max)
            if spec.ct_key(did):
                modes = ["color_temp"]
                pl.update(color_temp_state_topic=t("color_temp"), color_temp_command_topic=t("color_temp/set"),
                          color_temp_kelvin=True, min_kelvin=spec.ct_min, max_kelvin=spec.ct_max)
            pl["supported_color_modes"] = modes
        return pl

    async def _publish_device(self, did: str, dev: DeviceInfo, specs: list[EntitySpec]) -> None:
        for spec in specs:
            topic = self._disc_topic(did, spec)
            body = dumps_compact(self.discovery_payload(dev, spec), sort_keys=True)
            if self._disc.get(topic) != body:
                if await self.mqtt.publish(topic, body, retain=True):
                    self._disc[topic] = body
        await self._publish_avail(did)

    # ---- availability -----------------------------------------------------
    def _is_online(self, did: str) -> bool:
        src = self._avail_src.get(did)
        if src:
            return any(src.values())
        dev = self._devices.get(did)
        return dev is None or dev.online is not False

    async def _publish_avail(self, did: str) -> None:
        await self._pub_state(self._t(did, "availability"), "online" if self._is_online(did) else "offline")

    def _on_avail(self, payload: Any) -> None:
        try:
            did, online, source = payload
        except (TypeError, ValueError):
            return
        if did not in self._tdid:
            return
        self._avail_src.setdefault(did, {})[source] = bool(online)
        self._spawn(self._publish_avail(did))

    # ---- state ------------------------------------------------------------
    def _spawn(self, coro: Any) -> None:
        t = asyncio.get_running_loop().create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def _pub_state(self, topic: str, payload: str) -> None:
        # Record the payload before awaiting, so a later push compares against
        # what is about to be retained, not against an older value. Roll back
        # on failure unless a newer payload took over meanwhile.
        # this payload is newer than a queued push for the same topic
        self._pending.pop(topic, None)
        prev = self._last.get(topic)
        if prev == payload:
            return
        self._last[topic] = payload
        ok = False
        try:
            async with self._state_lock:
                ok = bool(await self.mqtt.publish(topic, payload, retain=True))
        finally:
            if not ok and self._last.get(topic) == payload:
                if prev is None:
                    self._last.pop(topic, None)
                else:
                    self._last[topic] = prev
        if ok:
            self.metrics.inc("unihome_state_publishes_total")

    FLUSH_CHUNK = 256   # publishes per write; the flusher yields to the loop between chunks

    def _on_prop(self, pv: Any) -> None:
        """Bus handler: only encodes and queues, O(routes) work, no task per prop."""
        if not isinstance(pv, PropValue) or pv.code != 0:
            return
        routes = self._state_routes.get((pv.key.did, pv.key.siid, pv.key.piid))
        if not routes:
            return
        try:
            for spec, role in routes:
                base = self._t(pv.key.did, spec.object_id)
                if role == "main":
                    self._queue_state(f"{base}/state", encode_state(spec, pv.value))
                elif role == "brightness":
                    self._queue_state(f"{base}/brightness", encode_plain(pv.value))
                else:
                    self._queue_state(f"{base}/color_temp", encode_plain(pv.value))
        except Exception:
            _LOG.exception("encoding state for %s failed", pv.key.did)

    def _queue_state(self, topic: str, payload: str) -> None:
        if topic not in self._pending and self._last.get(topic) == payload:
            return
        self._pending[topic] = payload
        if self._flusher is None or self._flusher.done():
            self._flusher = asyncio.get_running_loop().create_task(self._flush_states())

    async def _flush_states(self) -> None:
        while self._pending:
            items = list(self._pending.items())[: self.FLUSH_CHUNK]
            prev: list[str | None] = []
            for topic, payload in items:
                del self._pending[topic]
                prev.append(self._last.get(topic))
                self._last[topic] = payload   # what is about to be retained (see _pub_state)
            ok = False
            try:
                async with self._state_lock:
                    ok = await self._publish_batch(items)
            finally:
                if not ok:
                    for (topic, payload), old in zip(items, prev):
                        if self._last.get(topic) == payload:
                            if old is None:
                                self._last.pop(topic, None)
                            else:
                                self._last[topic] = old
            if not ok:
                # disconnected: this chunk is dropped like a failed single publish; later
                # queued values stay and go out with the next push after reconnect
                return
            self.metrics.inc("unihome_state_publishes_total", by=len(items))
            await asyncio.sleep(0)

    async def _publish_batch(self, items: list[tuple[str, str]]) -> bool:
        many = getattr(self.mqtt, "publish_many", None)
        if many is not None:
            return bool(await many(items, retain=True))
        ok = True
        for topic, payload in items:
            ok = bool(await self.mqtt.publish(topic, payload, retain=True)) and ok
        return ok

    async def _refresh(self, dids: list[str]) -> None:
        async def one(did: str) -> None:
            keys: list[PropKey] = []
            for s in self._specs.get(did, []):
                keys += s.watched_keys(did)
            keys = list(dict.fromkeys(keys))
            async with self._sem:
                for i in range(0, len(keys), BATCH):
                    try:
                        res = await asyncio.wait_for(self.hub.get_props(keys[i:i + BATCH]), 15)
                    except Exception as exc:
                        _LOG.info("initial refresh of %s failed: %s", did, type(exc).__name__)
                        return
                    for pv in res:
                        self._on_prop(pv)

        await asyncio.gather(*(one(d) for d in dids), return_exceptions=True)

    # ---- commands ---------------------------------------------------------
    def _on_ha_status(self, msg: Message) -> None:
        if msg.text.strip().lower() == "online":
            _LOG.info("Home Assistant came online; republishing discovery")
            self._last.clear()
            self._disc.clear()
            self._spawn(self.sync())

    _MAX_QUEUED = 32   # per device; older commands are dropped beyond this

    def _on_command(self, msg: Message) -> None:
        """Queue a command for its device. Synchronous on purpose: the MQTT
        client calls handlers in arrival order, so enqueueing here keeps the
        order of commands per device (ON then OFF never lands as OFF, ON)."""
        if msg.retain:  # a retained command would re-fire on every reconnect
            return
        route = self._cmd_routes.get(msg.topic)
        if route is None or len(msg.payload) > MAX_COMMAND_BYTES:
            return
        q = self._cmd_queues.get(route.did)
        if q is None:
            q = self._cmd_queues[route.did] = asyncio.Queue()
        if q.qsize() >= self._MAX_QUEUED:
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
            self.metrics.inc("unihome_commands_total", {"result": "dropped"})
        q.put_nowait((msg.topic, route, msg.text))
        w = self._cmd_workers.get(route.did)
        if w is None or w.done():
            w = asyncio.get_running_loop().create_task(self._cmd_worker(route.did, q))
            self._cmd_workers[route.did] = w

    async def _cmd_worker(self, did: str, q: asyncio.Queue) -> None:
        while not q.empty():
            topic, route, text = q.get_nowait()
            await self._run_command(topic, route, text)
        if self._cmd_workers.get(did) is asyncio.current_task():
            del self._cmd_workers[did]

    async def _run_command(self, topic: str, route: _Route, text: str) -> None:
        t0 = time.monotonic()
        result = "ok"
        try:
            await self._execute(route, text)
        except asyncio.CancelledError:
            raise
        except EntityError as exc:
            result = "invalid"
            _LOG.warning("rejected command on %s: %s", topic, exc)
        except Exception as exc:
            result = "error"
            _LOG.warning("command on %s failed: %s", topic, exc or type(exc).__name__)
        self.metrics.inc("unihome_commands_total", {"result": result})
        self.metrics.observe("unihome_command_seconds", time.monotonic() - t0)

    async def _execute(self, route: _Route, text: str) -> None:
        spec, did = route.spec, route.did
        if route.role == "press":
            call = spec.action_call(did)
            assert call is not None
            await self.hub.call_action(call)
            return
        if route.role == "brightness":
            key = spec.bright_key(did)
            value: Any = decode_int(text, 0, spec.bright_max)
        elif route.role == "color_temp":
            key = spec.ct_key(did)
            value = decode_int(text, 1000, 20000)
        else:
            key = spec.command_key(did)
            value = decode_command(spec, text)
        assert key is not None
        res = await self.hub.set_props([PropValue(key, value)])
        if not res:
            raise RuntimeError("no result from hub")
        if res[0].code != 0:
            raise RuntimeError(f"set failed, MIoT code {res[0].code}")
        # echo immediately; a later push from the device overwrites it
        base = self._t(did, spec.object_id)
        if route.role == "main":
            await self._pub_state(f"{base}/state", encode_state(spec, value))
        else:
            await self._pub_state(f"{base}/{route.role}", encode_plain(value))
