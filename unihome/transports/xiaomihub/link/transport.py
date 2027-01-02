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
import itertools
import logging
import math
import time
from collections.abc import Iterable
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.transports._common import (
    is_loopback_host,
    is_strict_int,
    mark_connected,
    mark_error,
    normalize_excluded,
    parse_devices_bus_payload,
)
from unihome.transports.base import (
    DEVICE_OFFLINE_CODES,
    AmbiguousTransportError,
    NotSupported,
    Transport,
    TransportError,
)

from .. import protocol as P
from ..config import XhubConfig
from ..transport import XiaomiHubTransport
from . import codec as C
from .client import Endpoint, LinkAuthError, LinkClient, LinkError, LinkRemoteError, unix_socket_present
from .config import LinkConfig

_LOG = logging.getLogger(__name__)
_MAX_DEVICES = 4096
_CONFIRMED_ONLINE_TTL_S = 1800.0
_INT64_MIN = -(1 << 63)
_INT64_MAX = 1 << 63
_NONETYPE = type(None)
_BLE_HELPERS: tuple[Any, Any, Any, Any, Any] | None = None


def _ble_helpers() -> tuple[Any, Any, Any, Any, Any]:
    global _BLE_HELPERS
    if _BLE_HELPERS is None:
        from unihome.ble.adapter import BLE_VIRTUAL_ORIGIN
        from unihome.ble.catalog import decode_convs, resolve_ble_convs
        from unihome.ble.objects import decode_object, event_args

        _BLE_HELPERS = (decode_convs, resolve_ble_convs, decode_object, event_args, BLE_VIRTUAL_ORIGIN)
    return _BLE_HELPERS


class LinkedXiaomiHubTransport(Transport):
    kind = TransportKind.XIAOMIHUB
    def __init__(self, bus: EventBus, config: XhubConfig | None = None,
                 link: LinkConfig | None = None) -> None:
        super().__init__(bus)
        self.cfg = config or XhubConfig()
        self.link_cfg = link or LinkConfig()
        self._link_auto_discover = False
        self._link_config_path: Any = None
        self._ibus: EventBus | None = None   # created lazily only when MQTT fallback is enabled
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
        self._virtual_cache_keys: set[tuple[str, int, int]] = set()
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
        self._pushed_keys: dict[str, dict[tuple[int, int], float]] = {}
        self._pushed_event_dids: set[str] = set()
        self._confirmed_online_dids: dict[str, float] = {}
        self._hub_did: str = ""
        self._hub_meta: dict[str, str] = {}

    def is_device_confirmed_online(self, did: str) -> bool:
        """Return True once *did* has live push/read/write/avail confirmation within TTL."""
        if self._hub_did and (did == self._hub_did or self._resolve(did) == self._hub_did):
            return self._link() is not None and self._bridge_online is not False
        ts = self._confirmed_online_dids.get(did)
        return ts is not None and (time.monotonic() - ts) < _CONFIRMED_ONLINE_TTL_S
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return False for passive BLE ``blt.*``, proxy ``proxy.*``, disconnected links, or an offline bridge."""
        if did.startswith(("blt.", "proxy.")):
            return False
        if self._active == "mqtt" and self._fallback is not None:
            return self._fallback.is_device_offline_authoritative(did)
        return bool(self.health.connected) and self._active == "link" and self._bridge_online is not False
    def _mark_confirmed_online(self, did: str, *, emit: bool = True, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        dev = self._devs.get(did)
        was_offline = dev is not None and dev.online is False
        prev_ts = self._confirmed_online_dids.get(did)
        was_confirmed = (
            (self._link() is not None and self._bridge_online is not False)
            if self._hub_did and (did == self._hub_did or self._resolve(did) == self._hub_did)
            else (prev_ts is not None and (ts - prev_ts) < _CONFIRMED_ONLINE_TTL_S)
        )
        if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = ts
        if was_offline and dev is not None and self._bridge_online is not False:
            dev.online = True
        if was_confirmed and not was_offline:
            return False
        if emit and not self._is_excluded(did):
            if dev is not None and self._bridge_online is not False:
                self._publish_avail(did, True, force=True)
        return True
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
    def is_local_mips_push(self, did: str) -> bool:
        """True when the local link (or MQTT bridge fallback) is actively pushing for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did)
            dev = self._devs.get(real) if real is not None else None
            return dev is not None and dev.extra.get("writable") is not False
        fb = self._fb_connected()
        return bool(fb and fb.is_local_mips_push(did))
    def _is_link_ble(self, real: str, dev: DeviceInfo | None) -> bool:
        if dev is not None and dev.extra.get("local_hub") is True:
            return True
        return real.startswith("blt.") or (
            dev is not None and str(getattr(dev, "protocol", "") or "").strip().lower() in ("ble", "bt")
        )
    def is_push_only_read(self, did: str) -> bool:
        """True when reads for *did* only consult local push cache."""
        if self._link() is not None:
            real = self._resolve(did)
            if real is None:
                return did.startswith("blt.")
            return self._is_link_ble(real, self._devs.get(real))
        fb = self._fb_connected()
        if fb is not None:
            return fb.is_push_only_read(did)
        return did.startswith("blt.")
    def has_push(self, did: str) -> bool:
        """True when push updates can deliver state for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did) or did
            dev = self._devs.get(real)
            if dev is not None and dev.extra.get("local_hub") is True:
                return self._link_online(dev)
            if self._is_link_ble(real, dev):
                return bool(
                    (dev is not None and self._link_online(dev))
                    or self._pushed_keys.get(real)
                    or real in self._pushed_event_dids
                )
            return True
        fb = self._fb_connected()
        return bool(fb and fb.has_push(did))
    def has_verified_push(self, did: str) -> bool:
        """True when live online push state or events have been received for *did*."""
        if not self.can_reach(did):
            return False
        if self._link() is not None:
            real = self._resolve(did) or did
            dev = self._devs.get(real)
            if dev is not None and dev.extra.get("local_hub") is True:
                return self._link_online(dev)
            if self._is_link_ble(real, dev):
                return bool(
                    dev is not None
                    and self._link_online(dev)
                    and (bool(self._pushed_keys.get(real)) or real in self._pushed_event_dids)
                )
            return True
        fb = self._fb_connected()
        return bool(fb and fb.has_verified_push(did))
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        """True when a local link push or snapshot recently populated ``(did, siid, piid)``."""
        if not self.can_reach(did):
            return False
        real = self._resolve(did) or did
        kmap = self._pushed_keys.get(real)
        if kmap:
            ts = kmap.get((siid, piid))
            if ts is not None and (max_age_s is None or (time.monotonic() - ts) <= float(max_age_s)):
                return True
        fb = self._fb_connected()
        return bool(fb and fb.has_pushed_key(did, siid, piid, max_age_s=max_age_s))
    async def start(self) -> None:
        if (
            self._tasks
            or self._unsub is not None
            or self._fb_task is not None
            or self._fallback is not None
            or not self.cfg.enabled
        ):
            return
        self._stopping = False
        self._state = "searching"
        self.health.state = "searching"
        self._unsub = self.bus.subscribe(busmod.DEVICES, self._on_outer_devices)
        try:
            if self._link_auto_discover and self.link_cfg.enabled:
                self._link_auto_discover = False
                self.link_cfg = await self.link_cfg.async_with_local_discovery(self._link_config_path)
            if self.link_cfg.enabled:
                self._tasks.append(asyncio.create_task(self._link_loop(), name="xhub-link"))
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(self.link_cfg.first_wait_s):
                        await self._link_ready.wait()
            if not self._link_ready.is_set() and self._mqtt_fallback_enabled():
                # MQTT first sweep is bounded by the fallback; a link that comes up meanwhile wins
                fb_task = self._spawn_fallback()
                waiter = asyncio.ensure_future(self._link_ready.wait())
                try:
                    await asyncio.wait({fb_task, waiter}, return_when=asyncio.FIRST_COMPLETED)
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
        self._pushed_keys.clear()
        self._pushed_event_dids.clear()
        self._hub_did = ""
        self._hub_meta.clear()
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
        out = [
            Endpoint("unix", p)
            for p in lc.socket_paths
            if len(p.encode("utf-8")) <= 103 and unix_socket_present(p)
        ]
        hosts: list[str] = []
        if lc.tcp_port:
            if lc.tcp_loopback:
                hosts.append("127.0.0.1")
            host_hint = (lc.host or self.cfg.host).strip("[]")
            if host_hint:
                hosts.append(host_hint)
            if lc.follow_mqtt_host and self._fallback is not None:
                broker = (self._fallback.status().get("broker") or "").rpartition(":")[0].strip("[]")
                if broker:
                    hosts.append(broker)
        seen: set[str] = set()
        for h in hosts:
            if h not in seen:
                seen.add(h)
                if not lc.key_bytes and not is_loopback_host(h):
                    continue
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
                client.set_prop_diff(True)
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
                if not self._stopping and self._fallback is None and self._mqtt_fallback_enabled():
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
            if siid == 0:
                continue
            if not self._is_excluded(did):
                self._publish_link_prop(did, siid, piid, val, ts)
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
    def _mqtt_fallback_enabled(self) -> bool:
        return (not self.link_cfg.enabled) or bool(self.link_cfg.mqtt_fallback)
    def _link_lost(self) -> None:
        self._link_ready.clear()
        use_mqtt = self._mqtt_fallback_enabled()
        self._active = "mqtt" if use_mqtt else None
        self._switches += 1
        self._state = "searching"
        self.health.connected = False
        self.health.state = "searching"
        if use_mqtt:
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
    def _spawn_fallback(self) -> asyncio.Task[None]:
        task = self._fb_task
        if task is None or task.done():
            task = asyncio.create_task(self._ensure_fallback(), name="xhub-fallback")
            self._fb_task = task
        return task
    async def _ensure_fallback(self) -> None:
        if not self._mqtt_fallback_enabled():
            return
        async with self._fb_lock:
            if self._fallback is not None or self._stopping or self._link_ready.is_set():
                return
            if self._ibus is None:
                self._ibus = EventBus()
                self._ibus.subscribe(busmod.PROP, self._fb_prop)
                self._ibus.subscribe(busmod.EVENT, self._fb_event)
                self._ibus.subscribe(busmod.AVAILABILITY, self._fb_avail)
                self._ibus.subscribe(busmod.DEVICES, self._fb_devices)
            fb = XiaomiHubTransport(self._ibus, self.cfg)
            if self._excluded:
                fb.set_excluded(self._excluded)
            self._fallback = fb
            if self._active is None:
                self._active = "mqtt"
            dids_seed = list(self._devs) + list(self._known_dids)
            if dids_seed:  # teach the fallback the real DIDs the link or Hub already knows
                fb.register_dids(dids_seed)
            try:
                await fb.start()
            except BaseException:
                if self._fallback is fb:
                    self._fallback = None
                await finish_cleanup(fb.stop(), grace=3.0)
                raise
            if self._stopping or self._link_ready.is_set() or self._fallback is not fb:
                if self._fallback is fb:
                    self._fallback = None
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
        if self._pushed_keys:
            for dk in [dk for dk in self._pushed_keys if self._is_excluded(dk)]:
                del self._pushed_keys[dk]
        if self._pushed_event_dids:
            self._pushed_event_dids = {dk for dk in self._pushed_event_dids if not self._is_excluded(dk)}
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
    def _publish_avail(self, did: str, online: bool, *, force: bool = False) -> None:
        if not force and self._online.get(did) is online:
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
            if not (isinstance(rec, list) and len(rec) >= 6 and is_strict_int(rec[0])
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
        if self._hub_did and self._hub_did not in devs and len(devs) < _MAX_DEVICES:
            hm = self._hub_meta
            hnid = P.nid_for_did(self._hub_did)
            h_extra: dict[str, Any] = {
                "writable": False,
                "local_hub": True,
                "hub_role": hm.get("role") or "secondary",
                "node_id": hnid,
                "channel": "link",
            }
            if hm.get("room"):
                h_extra["room"] = hm["room"]
            devs[self._hub_did] = DeviceInfo(
                did=self._hub_did,
                model=hm.get("model") or "xiaomi.router.rd08",
                name=hm.get("name") or "",
                mac=hm.get("mac") or None,
                protocol="local_hub",
                online=self._bridge_online is not False,
                extra=h_extra,
            )
        self._devs = devs
        self._did_by_ref = by_ref
        self._ref_by_did = {d: r for r, d in by_ref.items()}
        self._did_by_nid = {str(i.extra["node_id"]): d for d, i in devs.items()}
        if self._cache:
            for k in [k for k in self._cache if k[0] not in devs]:
                del self._cache[k]
        if self._pushed_keys:
            for dk in [dk for dk in self._pushed_keys if dk not in devs]:
                del self._pushed_keys[dk]
        if self._pushed_event_dids:
            self._pushed_event_dids &= devs.keys()
        if self._confirmed_online_dids:
            self._confirmed_online_dids = {k: v for k, v in self._confirmed_online_dids.items() if k in devs}
    def _cache_set(self, did: str, siid: int, piid: int, val: Any, now: float) -> None:
        ckey = (did, siid, piid)
        self._cache.pop(ckey, None)
        self._cache[ckey] = (val, now)
        kmap = self._pushed_keys.setdefault(did, {})
        if len(kmap) >= 128 and (siid, piid) not in kmap:
            kmap.pop(next(iter(kmap)), None)
        kmap[(siid, piid)] = now
        if len(self._cache) > 65536:
            for old_k in list(itertools.islice(self._cache, 32768)):
                self._cache.pop(old_k, None)
                self._virtual_cache_keys.discard(old_k)
    def _apply_snapshot(self, snap: Any) -> None:
        if not isinstance(snap, dict):
            raise LinkError("bad snapshot")
        props = snap.get("props")
        if props is not None and not isinstance(props, (list, tuple)):
            raise LinkError("bad snapshot")
        b = snap.get("bridge_online")
        self._bridge_online = b if isinstance(b, bool) else None
        self._cache.clear()
        self._virtual_cache_keys.clear()
        self._pushed_keys.clear()
        self._pushed_event_dids.clear()
        self._confirmed_online_dids.clear()
        raw_hdid = snap.get("hub_did")
        hdid = raw_hdid.strip()[:64] if isinstance(raw_hdid, str) else ""
        if hdid and hdid not in ("0", "100000001"):
            self._hub_did = hdid
            self._hub_meta = {
                k: (str(snap.get(f"hub_{k}") or "").strip()[:128])
                for k in ("model", "mac", "name", "room", "role")
            }
        else:
            self._hub_did = ""
            self._hub_meta = {}
        self._set_devices(snap.get("devices") or [])
        now = time.monotonic()
        for rec in props or ():
            if isinstance(rec, (list, tuple)) and len(rec) >= 4:
                did = self._did_by_ref.get(rec[0]) if is_strict_int(rec[0]) else None
                if did and is_strict_int(rec[1]) and is_strict_int(rec[2]):
                    if rec[1] == 0:
                        if 0 < rec[2] <= 0xFFFF:
                            readings = self._decode_siid0(did, rec[2], rec[3])
                            if readings:
                                for r in readings:
                                    if r.kind == "prop":
                                        ps, pp = r.spec_id
                                        self._virtual_cache_keys.add((did, ps, pp))
                                        self._cache_set(did, ps, pp, r.value, now)
                        continue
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
                if not (isinstance(rec, list) and len(rec) >= 4 and is_strict_int(rec[1])
                        and is_strict_int(rec[2])):
                    continue
                did = self._did(rec[0])
                if did is None or self._is_excluded(did):
                    continue
                if rec[1] != 0:
                    self._cache_set(did, rec[1], rec[2], rec[3], now)
                self._mark_confirmed_online(did, now=now)
                self._publish_link_prop(did, rec[1], rec[2], rec[3], now)
            self.health.last_ok = now
        elif ftype == C.EVENT and isinstance(body, list) and len(body) >= 3:
            did = self._did(body[0])
            if (
                did is not None
                and not self._is_excluded(did)
                and is_strict_int(body[1])
                and is_strict_int(body[2])
            ):
                args = P.clean_event_args(body[3] if len(body) > 3 else None)
                if len(self._pushed_event_dids) < 8192:
                    self._pushed_event_dids.add(did)
                self._mark_confirmed_online(did, now=now)
                orig_base = self.health.instance_id or (self._client.endpoint.label if self._client is not None else "link")
                self.bus.publish(busmod.EVENT, Event(did, body[1], body[2], args, now, self.kind, origin=f"{orig_base}#event"))
        elif ftype == C.AVAIL and isinstance(body, list):
            for rec in body:
                if isinstance(rec, list) and len(rec) >= 2 and isinstance(rec[1], bool):
                    did = self._did(rec[0])
                    dev = self._devs.get(did) if did is not None else None
                    if dev is not None:
                        dev.online = rec[1]
                        if rec[1]:
                            newly = self._mark_confirmed_online(did, emit=False)  # type: ignore[arg-type]
                            if not self._is_excluded(did):  # type: ignore[arg-type]
                                self._publish_avail(did, self._link_online(dev), force=newly)  # type: ignore[arg-type]
                        else:
                            self._confirmed_online_dids.pop(did, None)  # type: ignore[arg-type]
                            if not self._is_excluded(did):  # type: ignore[arg-type]
                                self._publish_avail(did, False)  # type: ignore[arg-type]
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

    def _decode_siid0(self, did: str, piid: int, val: Any) -> list[Any] | None:
        raw: bytes | None = None
        if isinstance(val, (bytes, bytearray)):
            raw = bytes(val)
        elif isinstance(val, str):
            s = val.strip()
            if len(s) >= 2 and len(s) % 2 == 0:
                try:
                    raw = bytes.fromhex(s)
                except ValueError:
                    raw = None
        if not raw:
            return None
        try:
            decode_convs, resolve_ble_convs, decode_object, _, _ = _ble_helpers()

            dev = self._devs.get(did)
            model = dev.model if dev is not None else ""
            extra = dev.extra if (dev is not None and isinstance(dev.extra, dict)) else None
            raw_pdid = extra.get("pdid") if extra is not None else None
            pdid = (
                int(raw_pdid)
                if isinstance(raw_pdid, int) and not isinstance(raw_pdid, bool) and raw_pdid > 0
                else None
            )
            convs = resolve_ble_convs(model, pdid, piid) if (model or pdid) else ()
            readings = decode_convs(convs, raw) if convs else []
            if not readings:
                readings = decode_object(piid, raw, model=model)
            return readings or None
        except Exception:
            _LOG.debug("link siid=0 EID decode failed for %s eid=0x%04x", did, piid, exc_info=True)
            return None
    def _publish_link_prop(self, did: str, siid: int, piid: int, val: Any, now: float) -> None:
        if siid == 0 and 0 < piid <= 0xFFFF:
            readings = self._decode_siid0(did, piid, val)
            if readings:
                try:
                    _, _, _, event_args, BLE_VIRTUAL_ORIGIN = _ble_helpers()

                    for r in readings:
                        if r.kind == "prop":
                            ps, pp = r.spec_id
                            self._virtual_cache_keys.add((did, ps, pp))
                            self._cache_set(did, ps, pp, r.value, now)
                            self.bus.publish(
                                busmod.PROP,
                                PropValue(
                                    PropKey(did, ps, pp),
                                    r.value,
                                    0,
                                    now,
                                    self.kind,
                                    origin=BLE_VIRTUAL_ORIGIN,
                                ),
                            )
                        else:
                            es, ee = r.spec_id
                            if len(self._pushed_event_dids) < 8192:
                                self._pushed_event_dids.add(did)
                            orig_base = self.health.instance_id or (self._client.endpoint.label if self._client is not None else "link")
                            self.bus.publish(
                                busmod.EVENT,
                                Event(did, es, ee, event_args(r.value, r.key), now, self.kind, origin=f"{orig_base}#siid0"),
                            )
                    return
                except Exception:
                    _LOG.debug("link siid=0 EID decode failed for %s eid=0x%04x", did, piid, exc_info=True)
        if (did, siid, piid) in self._virtual_cache_keys:
            from unihome.ble.adapter import BLE_VIRTUAL_ORIGIN

            self.bus.publish(
                busmod.PROP,
                PropValue(PropKey(did, siid, piid), val, 0, now, self.kind, origin=BLE_VIRTUAL_ORIGIN),
            )
        else:
            self.bus.publish(busmod.PROP, PropValue(PropKey(did, siid, piid), val, 0, now, self.kind))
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
        out: list[PropValue | None] = [None] * len(keys)
        remote_idx: list[int] = []
        remote_req: list[list[Any]] = []
        for i, (k, r) in enumerate(zip(keys, reals, strict=True)):
            vck = (k.did, k.siid, k.piid)
            ck = (r if r is not None else k.did, k.siid, k.piid)
            if vck in self._virtual_cache_keys and vck in self._cache:
                val, ts = self._cache[vck]
                out[i] = PropValue(k, val, 0, ts, self.kind)
            elif r is not None and self._devs[r].extra.get("local_hub") is True:
                hit = self._cache.get(ck) if ck in self._cache else self._cache.get(vck)
                if hit is not None:
                    val, ts = hit
                    out[i] = PropValue(k, val, 0, ts, self.kind)
                else:
                    out[i] = PropValue(k, None, P.ERR_NO_VALUE, source=self.kind)
            else:
                remote_idx.append(i)
                remote_req.append([self._wire_did(r), k.siid, k.piid])
        if not remote_req:
            return [pv for pv in out if pv is not None]
        t0 = time.perf_counter()
        try:
            res = await client.request(C.GET, remote_req, self.link_cfg.request_timeout_s)
        except LinkRemoteError as exc:
            raise TransportError(str(exc)) from exc
        except LinkError as exc:
            return await self._fallback_or_raise(exc).get_props(keys)
        self._note_rtt(t0)
        elapsed_ms = max(0.0, (time.perf_counter() - t0) * 1000.0)
        for i in remote_idx:
            self._last_op_rtt_ms[keys[i].did] = elapsed_ms
        now = time.monotonic()
        for j, i in enumerate(remote_idx):
            k = keys[i]
            rec = res[j] if isinstance(res, list) and j < len(res) else None
            if isinstance(rec, list) and len(rec) >= 2 and is_strict_int(rec[1]):
                out[i] = PropValue(k, rec[0], rec[1], now, self.kind)
            else:
                out[i] = PropValue(k, None, P.ERR_NO_VALUE, source=self.kind)
        return [pv for pv in out if pv is not None]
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
            if tv is float and not math.isfinite(val):
                out[i] = PropValue(v.key, val, P.ERR_INVALID, source=self.kind)
                continue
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
            if isinstance(client, LinkClient):
                client.invalidate_prop(
                    v.key.siid,
                    v.key.piid,
                    dev_ref=target if is_strict_int(target) else None,
                    did=r,
                )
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
                if isinstance(exc.__cause__, TimeoutError) or "timeout" in str(exc).lower() or "timed out" in str(exc).lower():
                    raise TransportError(f"xiaomihub link set timeout: {exc}") from exc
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
                if code == 0:
                    self._mark_confirmed_online(vals[i].key.did)
                out[i] = PropValue(vals[i].key, vals[i].value, code, source=self.kind)
            sent_codes = [out[i].code for i in idx if out[i] is not None]
            if sent_codes and all(c in (-4003, -4004) for c in sent_codes):
                raise NotSupported("xiaomihub: device not writable")
            if sent_codes and all(c < 0 for c in sent_codes):
                all_offline_codes = all(c in DEVICE_OFFLINE_CODES for c in sent_codes)
                for did in {vals[i].key.did for i in idx}:
                    self._confirmed_online_dids.pop(did, None)
                    if all_offline_codes and not self._is_excluded(did):
                        self._publish_avail(did, False)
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
