"""XIAOMIHUB transport with the binary link as preferred channel and MQTT as fallback.

Channel choice is automatic and needs no configuration:

1. a Unix socket on the same host (``LinkConfig.socket_paths``);
2. one TCP stream to the hub (loopback, the ``host`` hint, then the host the
   MQTT fallback found the hub on);
3. the existing MQTT client (:class:`XiaomiHubTransport`) while no link is up.

The link keeps retrying in the background. When it comes up the MQTT session
is closed (make before break); when it drops MQTT starts again at once. Only the
active channel reaches the shared bus, and availability is debounced across a
switch so devices do not flap offline while the channel changes.

Client only, like the MQTT path: nothing is advertised and nothing is claimed.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Iterable
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.transports._common import (
    is_strict_int,
    mark_connected,
    mark_error,
    normalize_excluded,
    parse_devices_bus_payload,
)
from unihome.transports.base import AmbiguousTransportError, NotSupported, Transport, TransportError

from .. import protocol as P
from ..config import XhubConfig
from ..transport import XiaomiHubTransport
from . import codec as C
from .client import Endpoint, LinkAuthError, LinkClient, LinkError, LinkRemoteError, unix_socket_present
from .config import LinkConfig

_LOG = logging.getLogger(__name__)
_MAX_DEVICES = 4096
_INT64_MIN = -(1 << 63)
_INT64_MAX = 1 << 63
_NONETYPE = type(None)


class LinkedXiaomiHubTransport(Transport):
    kind = TransportKind.XIAOMIHUB

    def __init__(self, bus: EventBus, config: XhubConfig | None = None,
                 link: LinkConfig | None = None) -> None:
        super().__init__(bus)
        self.cfg = config or XhubConfig()
        self.link_cfg = link or LinkConfig()
        self._ibus = EventBus()          # private bus of the MQTT fallback
        self._ibus.subscribe(busmod.PROP, self._fb_prop)
        self._ibus.subscribe(busmod.EVENT, self._fb_event)
        self._ibus.subscribe(busmod.AVAILABILITY, self._fb_avail)
        self._ibus.subscribe(busmod.DEVICES, self._fb_devices)
        self._fallback: XiaomiHubTransport | None = None
        self._fb_lock = asyncio.Lock()
        self._fb_task: asyncio.Task | None = None
        self._client: LinkClient | None = None
        self._link_ready = asyncio.Event()
        self._active: str | None = None      # "link" | "mqtt" | None
        self._devs: dict[str, DeviceInfo] = {}
        self._did_by_ref: dict[int, str] = {}
        self._ref_by_did: dict[str, int] = {}
        self._did_by_nid: dict[str, str] = {}
        self._known_dids: set[str] = set()
        self._excluded: set[str] = set()
        self._excluded_nids: set[str] = set()
        self._cache: dict[tuple[str, int, int], tuple[Any, float]] = {}
        self._bridge_online: bool | None = None
        self._online: dict[str, bool] = {}   # availability as last published on the outer bus
        self._grace: asyncio.TimerHandle | None = None
        self._buffering_pushes = False
        self._early_pushes: list[tuple[int, Any, float]] = []
        self._tasks: list[asyncio.Task] = []
        self._unsub: Any = None
        self._stopping = False
        self._state = "stopped"
        self._last_error = ""
        self._switches = 0
        self._last_op_rtt_ms: dict[str, float] = {}

    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        rtt = self._last_op_rtt_ms.pop(did, None)
        if rtt is not None:
            return rtt
        if self._fallback is not None:
            return self._fallback.pop_op_rtt_ms(did)
        return None

    # ---- lifecycle ----------------------------------------------------
    @property
    def supports_push(self) -> bool:
        return True

    async def start(self) -> None:
        if self._tasks or not self.cfg.enabled:
            return
        self._stopping = False
        self._state = "searching"
        self.health.state = "searching"
        self._unsub = self.bus.subscribe(busmod.DEVICES, self._on_outer_devices)
        try:
            if self.link_cfg.enabled:
                self._tasks.append(asyncio.create_task(self._link_loop(), name="xhub-link"))
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self.link_cfg.first_wait_s):
                        await self._link_ready.wait()
            if not self._link_ready.is_set():
                # MQTT first sweep is bounded by the fallback; a link that comes up meanwhile wins
                self._spawn_fallback()
                waiter = asyncio.ensure_future(self._link_ready.wait())
                try:
                    await asyncio.wait({self._fb_task, waiter}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    waiter.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await waiter
        except asyncio.CancelledError:
            await self.stop()
            raise

    async def stop(self) -> None:
        await finish_cleanup(self._stop())

    async def _stop(self) -> None:
        self._stopping = True
        if self._unsub:
            self._unsub()
            self._unsub = None
        await cancel_tasks((*self._tasks, self._fb_task), exclude_current=False)
        self._tasks, self._fb_task = [], None
        if self._grace:
            self._grace.cancel()
            self._grace = None
        client, self._client = self._client, None
        if client:
            await client.close()
        self._link_ready.clear()
        self._buffering_pushes = False
        self._early_pushes.clear()
        await self._stop_fallback()
        self._online.clear()
        self._known_dids.clear()
        self._did_by_nid.clear()
        self._active = None
        self._last_op_rtt_ms.clear()
        self.health.connected = False
        self.health.state = "idle"
        self._state = "stopped"

    @property
    def channel(self) -> str | None:
        """``link-unix`` / ``link-tcp`` / ``mqtt`` / None: the channel a request sent now uses.

        The router keys its latency and failure windows by it (``TransportRouter.stats_name``),
        so link and MQTT learn apart. A link that dropped but is not yet noticed by the session
        loop already reports MQTT (or None), since requests go to the fallback then."""
        link = self._link()
        if link is not None:
            return f"link-{link.endpoint.kind}"
        if self._fb_connected() is not None:
            return "mqtt"
        return None

    def status(self) -> dict[str, Any]:
        """Secret-free summary for the HA panel's link card."""
        fb = self._fallback
        fb_status = fb.status() if fb is not None else None
        is_link = self._active == "link"
        client = self._client
        return {
            "state": self._state,
            "channel": self.channel,
            "link": {
                "endpoint": client.endpoint.label if client and self._link_ready.is_set() else None,
                "server": client.server_name if client else None,
                "authenticated": bool(client and client.authenticated),
                "switches": self._switches,
            },
            "mqtt": fb_status,
            "bridge_online": self._bridge_online if is_link else (
                fb_status.get("bridge_online") if fb_status is not None else None
            ),
            "nodes": len(self._devs) if is_link else (
                fb_status.get("nodes", 0) if fb_status is not None else 0
            ),
            "error": self._last_error,
        }

    # ---- link session loop ---------------------------------------------
    def _endpoints(self) -> list[Endpoint]:
        lc = self.link_cfg
        out = [Endpoint("unix", p) for p in lc.socket_paths if unix_socket_present(p)]
        hosts: list[str] = []
        if lc.tcp_port:
            if lc.tcp_loopback:
                hosts.append("127.0.0.1")
            if lc.host or self.cfg.host:
                hosts.append(lc.host or self.cfg.host)
            if lc.follow_mqtt_host and self._fallback is not None:
                broker = (self._fallback.status().get("broker") or "").rpartition(":")[0]
                if broker:
                    hosts.append(broker)
        seen: set[str] = set()
        for h in hosts:
            if h not in seen:
                seen.add(h)
                out.append(Endpoint("tcp", h, lc.tcp_port))
        return out

    async def _connect_link(self) -> LinkClient | None:
        lc = self.link_cfg
        for ep in self._endpoints():
            client = LinkClient(ep, key=lc.key_bytes, connect_timeout=lc.connect_timeout_s,
                                keepalive=lc.keepalive_s, on_push=self._on_push,
                                on_ping=self._record_rtt)
            try:
                await client.connect()
            except LinkAuthError as exc:
                mark_error(self, f"link auth: {exc}")
                continue
            except LinkError:
                continue
            self._early_pushes.clear()
            self._buffering_pushes = True
            try:
                snap = await client.request(C.SUB, None, lc.request_timeout_s)
                # A malformed snapshot fails the attempt cleanly without aborting the retry loop.
                self._apply_snapshot(snap)
            except LinkError as exc:
                self._buffering_pushes = False
                self._early_pushes.clear()
                mark_error(self, f"link subscribe: {type(exc).__name__}")
                await client.close()
                continue
            except BaseException:            # cancelled: nothing else holds this client
                self._buffering_pushes = False
                self._early_pushes.clear()
                await finish_cleanup(client.close())
                raise
            self._client = client
            return client
        return None

    async def _link_loop(self) -> None:
        lc = self.link_cfg
        backoff = Backoff(lc.reconnect_min_s, lc.reconnect_max_s, jitter="spread")
        stable_s = stable_after(lc.reconnect_max_s)
        while not self._stopping:
            client = await self._connect_link()
            if client is None:
                if not self._stopping and self._fallback is None:
                    self._spawn_fallback()
                await asyncio.sleep(backoff.next())
                continue
            connected_at = time.monotonic()
            self._activate_link()
            await self._stop_fallback()
            await client.closed.wait()
            reason = client.close_reason
            self._client = None
            if self._stopping:
                return
            if reason is not None:
                detail = str(reason) if isinstance(reason, LinkError) and str(reason) else type(reason).__name__
                mark_error(self, f"link lost: {detail}")
            self._link_lost()
            await asyncio.sleep(after_session(backoff, time.monotonic() - connected_at, stable_s=stable_s,
                                              settle_s=lc.reconnect_min_s))

    def _activate_link(self) -> None:
        if self._active != "link":
            self._switches += 1
        self._active = "link"
        self._link_ready.set()
        self._state = "connected"
        mark_connected(self, state="connected")
        if self._grace:
            self._grace.cancel()
            self._grace = None
        self._emit_devices()
        for did, info in self._devs.items():
            if not self._is_excluded(did):
                self._publish_avail(did, self._link_online(info))
        for (did, siid, piid), (val, ts) in list(self._cache.items()):
            if not self._is_excluded(did):
                self.bus.publish(busmod.PROP, PropValue(PropKey(did, siid, piid), val, 0, ts, self.kind))
        self._retire_missing()
        self._buffering_pushes = False
        if self._early_pushes:
            early, self._early_pushes = self._early_pushes, []
            for ftype, body, ts in early:
                self._dispatch_push(ftype, body, ts)

    def _retire_missing(self) -> None:
        """Devices that vanished go offline; ``xh_<hash>`` aliases of known DIDs are just dropped."""
        for did in [d for d in self._online if d not in self._devs]:
            was_on = self._online.pop(did)
            if did not in self._did_by_nid and was_on:
                self._publish_avail(did, False)

    def _link_lost(self) -> None:
        self._link_ready.clear()
        self._active = "mqtt"
        self._switches += 1
        self._state = "searching"
        self.health.connected = False
        self.health.state = "searching"
        self._spawn_fallback()
        loop = asyncio.get_running_loop()
        if self._grace:
            self._grace.cancel()
        self._grace = loop.call_later(self.link_cfg.failover_grace_s, self._grace_expired)

    def _grace_expired(self) -> None:
        self._grace = None
        if self._stopping or self._active == "link":
            return
        fb = self._fallback
        for did, online in list(self._online.items()):
            if online and not (fb is not None and fb.health.connected and fb.can_reach(did)):
                self._publish_avail(did, False)

    # ---- fallback management ------------------------------------------
    def _spawn_fallback(self) -> None:
        if self._fb_task is None or self._fb_task.done():
            self._fb_task = asyncio.create_task(self._ensure_fallback(), name="xhub-fallback")

    async def _ensure_fallback(self) -> None:
        async with self._fb_lock:
            if self._fallback is not None or self._stopping or self._link_ready.is_set():
                return
            fb = XiaomiHubTransport(self._ibus, self.cfg)
            if self._excluded:
                fb.set_excluded(self._excluded)
            self._fallback = fb
            if self._active is None:
                self._active = "mqtt"
            dids_seed = list(self._devs) + list(self._known_dids)
            if dids_seed:  # teach the fallback the real DIDs the link or Hub already knows
                fb.register_dids(dids_seed)
            await fb.start()
            if self._stopping or self._link_ready.is_set() or self._fallback is not fb:
                await fb.stop()
                return
            if self._active == "mqtt" and fb.health.connected:
                self._state = "connected"
                self.health.connected, self.health.state = True, "connected"

    async def _stop_fallback(self) -> None:
        if self._fb_task is not None and self._fb_task is not asyncio.current_task():
            self._fb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._fb_task
            self._fb_task = None
        async with self._fb_lock:
            fb, self._fallback = self._fallback, None
            if fb is not None:
                await fb.stop()

    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks and push decoding, including fallback."""
        self._excluded = normalize_excluded(excluded)
        self._excluded_nids = {P.nid_for_did(d) for d in self._excluded}
        if self._fallback is not None:
            self._fallback.set_excluded(self._excluded)

    def _is_excluded(self, did: str) -> bool:
        if not self._excluded:
            return False
        return did in self._excluded or P.nid_for_did(did) in self._excluded_nids

    # fallback private bus -> outer bus, only while MQTT is the active channel
    def _fb_prop(self, pv: PropValue) -> None:
        if self._active == "mqtt" and not self._is_excluded(pv.key.did):
            self.bus.publish(busmod.PROP, pv)

    def _fb_event(self, ev: Event) -> None:
        if self._active == "mqtt" and not self._is_excluded(ev.did):
            self.bus.publish(busmod.EVENT, ev)

    def _fb_avail(self, payload: Any) -> None:
        if self._active != "mqtt":
            return
        try:
            did, online, _src = payload
        except (TypeError, ValueError):
            return
        if self._is_excluded(did):
            return
        if online:
            self._state = "connected"
            self.health.connected, self.health.state = True, "connected"
            self._publish_avail(did, True)
        elif self._grace is None:
            self._publish_avail(did, False)

    def _fb_devices(self, payload: Any) -> None:
        if self._active == "mqtt" and payload and payload[0] == self.kind:
            self.bus.publish(busmod.DEVICES, busmod.DevicesEvent(self.kind, payload[1], origin=self))

    def _on_outer_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        source, infos = parsed
        if source != self.kind:
            for d in infos:
                did = getattr(d, "did", None)
                if did and len(self._known_dids) < _MAX_DEVICES:
                    self._known_dids.add(str(did))
            self._ibus.publish(busmod.DEVICES, payload)

    def _publish_avail(self, did: str, online: bool) -> None:
        if self._online.get(did) is online:
            return
        self._online[did] = online
        self.bus.publish(busmod.AVAILABILITY, busmod.AvailEvent(did, online, self.kind, origin=self))

    # ---- link inbound -------------------------------------------------
    def _link_online(self, info: DeviceInfo) -> bool:
        return self._bridge_online is not False and info.online is not False

    def _set_devices(self, recs: Any) -> None:
        if not isinstance(recs, list):
            return
        devs: dict[str, DeviceInfo] = {}
        by_ref: dict[int, str] = {}
        for rec in recs[:_MAX_DEVICES]:
            if not (isinstance(rec, list) and len(rec) >= 6 and isinstance(rec[0], int)
                    and isinstance(rec[1], str) and rec[1]):
                continue
            ref, did, model, name, proto, online = rec[:6]
            extra = rec[6] if len(rec) > 6 and isinstance(rec[6], dict) else {}
            raw_urn = extra.get("urn")
            info = DeviceInfo(did=did[:64], model=str(model or "xiaomi.unknown")[:128], name=str(name or "")[:128],
                              urn=str(raw_urn)[:128] if isinstance(raw_urn, str) and raw_urn else "",
                              protocol=str(proto or "")[:16],
                              online=online if isinstance(online, bool) else None, extra=dict(extra))
            nid = P.nid_for_did(info.did)
            info.extra.setdefault("node_id", nid)
            info.extra["channel"] = "link"
            devs[info.did] = info
            by_ref[ref] = info.did
        self._devs = devs
        self._did_by_ref = by_ref
        self._ref_by_did = {d: r for r, d in by_ref.items()}
        self._did_by_nid = {str(i.extra["node_id"]): d for d, i in devs.items()}
        if self._cache:
            for k in [k for k in self._cache if k[0] not in devs]:
                del self._cache[k]

    def _cache_set(self, did: str, siid: int, piid: int, val: Any, now: float) -> None:
        self._cache[(did, siid, piid)] = (val, now)
        if len(self._cache) > 65536:
            for old_k, _ in sorted(self._cache.items(), key=lambda kv: kv[1][1])[:32768]:
                self._cache.pop(old_k, None)

    def _apply_snapshot(self, snap: Any) -> None:
        if not isinstance(snap, dict):
            raise LinkError("bad snapshot")
        b = snap.get("bridge_online")
        self._bridge_online = b if isinstance(b, bool) else None
        self._set_devices(snap.get("devices") or [])
        props = snap.get("props")
        if props is not None and not isinstance(props, (list, tuple)):
            raise LinkError("bad snapshot")
        now = time.monotonic()
        for rec in props or ():
            if isinstance(rec, (list, tuple)) and len(rec) >= 4:
                did = self._did_by_ref.get(rec[0]) if isinstance(rec[0], int) else None
                if did and isinstance(rec[1], int) and isinstance(rec[2], int):
                    self._cache_set(did, rec[1], rec[2], rec[3], now)

    def _on_push(self, ftype: int, body: Any) -> None:
        if self._active != "link":
            if self._buffering_pushes:
                if len(self._early_pushes) < 1024:
                    self._early_pushes.append((ftype, body, time.monotonic()))
                return
            if ftype == C.DEVICES:
                self._set_devices(body)
            return
        self._dispatch_push(ftype, body, time.monotonic())

    def _dispatch_push(self, ftype: int, body: Any, now: float) -> None:
        if ftype == C.PROPS and isinstance(body, list):
            for rec in body:
                if not (isinstance(rec, list) and len(rec) >= 4 and isinstance(rec[1], int)
                        and isinstance(rec[2], int)):
                    continue
                did = self._did(rec[0])
                if did is None or self._is_excluded(did):
                    continue
                self._cache_set(did, rec[1], rec[2], rec[3], now)
                self.bus.publish(busmod.PROP, PropValue(PropKey(did, rec[1], rec[2]), rec[3], 0, now, self.kind))
            self.health.last_ok = now
        elif ftype == C.EVENT and isinstance(body, list) and len(body) >= 3:
            did = self._did(body[0])
            if (
                did is not None
                and not self._is_excluded(did)
                and isinstance(body[1], int)
                and isinstance(body[2], int)
            ):
                args = P.clean_event_args(body[3] if len(body) > 3 else None)
                self.bus.publish(busmod.EVENT, Event(did, body[1], body[2], args, now, self.kind))
        elif ftype == C.AVAIL and isinstance(body, list):
            for rec in body:
                if isinstance(rec, list) and len(rec) >= 2 and isinstance(rec[1], bool):
                    did = self._did(rec[0])
                    dev = self._devs.get(did) if did is not None else None
                    if dev is not None:
                        dev.online = rec[1]
                        if not self._is_excluded(did):  # type: ignore[arg-type]
                            self._publish_avail(did, self._link_online(dev))  # type: ignore[arg-type]
        elif ftype == C.BRIDGE and isinstance(body, list) and body and isinstance(body[0], bool):
            self._bridge_online = body[0]
            self._state = "connected" if body[0] else "hub_offline"
            for did, info in self._devs.items():
                if not self._is_excluded(did):
                    self._publish_avail(did, self._link_online(info))
        elif ftype == C.DEVICES:
            self._set_devices(body)
            self._emit_devices()
            for did, info in self._devs.items():
                if not self._is_excluded(did):
                    self._publish_avail(did, self._link_online(info))
            self._retire_missing()

    def _did(self, ref: Any) -> str | None:
        if is_strict_int(ref):
            return self._did_by_ref.get(ref)
        if isinstance(ref, str) and ref in self._devs:
            return ref
        return None

    def _emit_devices(self) -> None:
        self.bus.publish(busmod.DEVICES, busmod.DevicesEvent(self.kind, list(self._devs.values()), origin=self))

    # ---- Transport API ------------------------------------------------
    def _link(self) -> LinkClient | None:
        c = self._client
        return c if self._active == "link" and c is not None and c.is_open else None

    def _fb_connected(self) -> XiaomiHubTransport | None:
        fb = self._fallback
        return fb if fb is not None and fb.health.connected else None

    def _resolve(self, did: str) -> str | None:
        if did in self._devs:
            return did
        found = self._did_by_nid.get(did)
        if found is not None:
            return found
        nid = P.node_id_for_did(did)
        if nid in self._devs:
            return nid
        return self._did_by_nid.get(nid)

    def _wire_did(self, did: str) -> Any:
        ref = self._ref_by_did.get(did)
        return ref if ref is not None else did

    def _note_rtt(self, t0: float) -> None:
        if self.health.rtt_ms_ewma is None:
            self._record_rtt((time.perf_counter() - t0) * 1000)

    async def list_devices(self) -> list[DeviceInfo]:
        if self._link() is not None:
            return list(self._devs.values())
        fb = self._fb_connected()
        return await fb.list_devices() if fb else []

    def can_reach(self, did: str) -> bool:
        if self._is_excluded(did):
            return False
        if self._link() is not None:
            real = self._resolve(did)
            if real is None or self._is_excluded(real):
                return False
            dev = self._devs[real]
            return self._link_online(dev) or (
                self._bridge_online is not False and real.startswith("blt.")
            )
        fb = self._fb_connected()
        return bool(fb and fb.can_reach(did))

    async def ping(self, did: str | None = None) -> float:
        client = self._link()
        if client is None:
            raise NotSupported("ping needs the link channel")
        try:
            ms = await client.ping(self.link_cfg.request_timeout_s)
        except LinkError as exc:
            raise TransportError(str(exc)) from exc
        self._record_rtt(ms, clock=None)
        return ms

    def _fallback_or_raise(self, exc: Exception | None = None) -> XiaomiHubTransport:
        fb = self._fb_connected()
        if fb is None:
            raise TransportError("xiaomihub not connected" if exc is None else f"xiaomihub link: {exc}") from exc
        return fb

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        client = self._link()
        if client is None:
            return await self._fallback_or_raise().get_props(keys)
        reals = [self._resolve(k.did) for k in keys]
        if any(r is None for r in reals):
            raise NotSupported("xiaomihub cannot reach device")
        t0 = time.perf_counter()
        try:
            res = await client.request(C.GET, [[self._wire_did(r), k.siid, k.piid] for k, r in zip(keys, reals, strict=True)],
                                       self.link_cfg.request_timeout_s)
        except LinkRemoteError as exc:
            raise TransportError(str(exc)) from exc
        except LinkError as exc:
            return await self._fallback_or_raise(exc).get_props(keys)
        self._note_rtt(t0)
        elapsed_ms = max(0.0, (time.perf_counter() - t0) * 1000.0)
        for k in keys:
            self._last_op_rtt_ms[k.did] = elapsed_ms
        out = []
        now = time.monotonic()
        for i, k in enumerate(keys):
            rec = res[i] if isinstance(res, list) and i < len(res) else None
            if isinstance(rec, list) and len(rec) >= 2 and isinstance(rec[1], int):
                out.append(PropValue(k, rec[0], rec[1], now, self.kind))
            else:
                out.append(PropValue(k, None, P.ERR_NO_VALUE, source=self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        vals = list(values)
        client = self._link()
        if client is None:
            return await self._fallback_or_raise().set_props(vals)
        reals = [self._resolve(v.key.did) for v in vals]
        if any(r is None for r in reals):
            raise NotSupported("xiaomihub cannot reach writable device")
        if reals and all(r is not None and self._devs[r].extra.get("writable") is False for r in reals):
            raise NotSupported("xiaomihub: read-only device")
        out: list[PropValue | None] = [None] * len(vals)
        grouped: dict[Any, list[tuple[int, list[Any]]]] = {}
        for i, (v, r) in enumerate(zip(vals, reals, strict=True)):
            val = v.value
            tv = type(val)
            if not (
                tv is bool
                or tv is float
                or tv is str
                or tv is _NONETYPE
                or (tv is int and _INT64_MIN <= val < _INT64_MAX)
            ):
                try:
                    C.encode_value(val)
                except C.CodecError:
                    out[i] = PropValue(v.key, val, P.ERR_INVALID, source=self.kind)
                    continue
            target = self._wire_did(r)
            grouped.setdefault(target, []).append((i, [target, v.key.siid, v.key.piid, val]))
        req: list[list[Any]] = []
        idx: list[int] = []
        for items in grouped.values():
            for orig_i, rec in items:
                idx.append(orig_i)
                req.append(rec)
        if req:
            t0 = time.perf_counter()
            try:
                codes = await client.request(C.SET, req, self.link_cfg.request_timeout_s)
            except LinkRemoteError as exc:
                raise TransportError(str(exc)) from exc
            except LinkError as exc:
                return await self._fallback_or_raise(exc).set_props(vals)
            self._note_rtt(t0)
            elapsed_ms = max(0.0, (time.perf_counter() - t0) * 1000.0)
            for i in idx:
                self._last_op_rtt_ms[vals[i].key.did] = elapsed_ms
            for j, i in enumerate(idx):
                code = (
                    codes[j]
                    if isinstance(codes, list) and j < len(codes) and is_strict_int(codes[j])
                    else P.ERR_TIMEOUT
                )
                out[i] = PropValue(vals[i].key, vals[i].value, code, source=self.kind)
            sent_codes = [out[i].code for i in idx if out[i] is not None]
            if sent_codes and all(c in (-4003, -4004) for c in sent_codes):
                raise NotSupported("xiaomihub: device not writable")
            if sent_codes and all(c < 0 for c in sent_codes):
                raise TransportError(f"xiaomihub: write failed ({sent_codes[0]})")
        return [o for o in out if o is not None]

    async def call_action(self, call: ActionCall) -> dict:
        client = self._link()
        if client is None:
            return await self._fallback_or_raise().call_action(call)
        real = self._resolve(call.did)
        if real is None:
            raise NotSupported("xiaomihub cannot reach writable device")
        if self._devs[real].extra.get("writable") is False:
            raise NotSupported(f"xiaomihub: device {real} is read-only")
        t0 = time.perf_counter()
        try:
            res = await client.request(C.ACTION, [self._wire_did(real), call.siid, call.aiid, list(call.params)[:16]],
                                       self.link_cfg.request_timeout_s)
        except LinkRemoteError as exc:
            msg = str(exc).lower()
            if exc.code in (-4003, -4004) or any(
                tok in msg for tok in ("read-only", "unknown device", "inactive")
            ):
                raise NotSupported(str(exc)) from exc
            raise TransportError(str(exc)) from exc
        except C.CodecError as exc:
            raise TransportError(f"invalid action: {exc}") from exc
        except LinkError as exc:
            msg = str(exc).lower()
            if "link closed" in msg or "timeout" in msg:
                raise AmbiguousTransportError(f"xiaomihub link: {exc}") from exc
            return await self._fallback_or_raise(exc).call_action(call)
        self._note_rtt(t0)
        self._last_op_rtt_ms[call.did] = max(0.0, (time.perf_counter() - t0) * 1000.0)
        if not isinstance(res, dict):
            raise TransportError("bad action result")
        code = res.get("code")
        if code in (-4003, -4004):
            raise NotSupported(f"xiaomihub: action not writable ({code})")
        if is_strict_int(code) and code < 0:
            raise TransportError(f"xiaomihub: action failed ({code})")
        return {"code": code if is_strict_int(code) else -1, "out": res.get("out") if isinstance(
            res.get("out"), list) else []}
