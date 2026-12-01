"""XIAOMIHUB transport: direct MQTT client of our local xiaomihub.

Client only. It never advertises mDNS, never publishes retained data, never
claims a primary role and never calls the hub's HTTP write routes. It finds the
hub by itself (see :mod:`.discovery`); ``XhubConfig()`` is a complete config.

Semantics worth knowing:

* push: state docs become ``PropValue``/``Event`` on the bus;
* ``get_props`` answers from the push cache (the hub has no read request);
* ``set_props``/``call_action`` are fire-and-forget on the hub side, so code 0
  means "published". Set ``confirm_timeout_s`` to wait for the state push.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import ssl
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import (
    ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind,
)
from unihome.net.backoff import Backoff
from unihome.transports.base import NotSupported, Transport, TransportError

from . import protocol as P
from .config import XhubConfig
from .discovery import Candidate, build_candidates, http_bases
from .hubhttp import HubHttp
from .mqtt import AuthError, MqttClient, MqttError

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class _Node:
    nid: str
    did: str
    pdid: int = 0
    name: str = ""
    model: str = ""
    keys: set[str] = field(default_factory=set)
    mesh: bool = False
    online: bool | None = None
    last: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)


class XiaomiHubTransport(Transport):
    kind = TransportKind.XIAOMIHUB

    def __init__(self, bus: EventBus, config: XhubConfig | None = None) -> None:
        super().__init__(bus)
        self.cfg = config or XhubConfig()
        self._topics = P.Topics(self.cfg.topic_prefix, self.cfg.discovery_prefix)
        self._nodes: dict[str, _Node] = {}
        self._did_by_nid: dict[str, str] = {}
        self._info_by_did: dict[str, dict[str, Any]] = {}
        self._client: MqttClient | None = None
        self._cand: Candidate | None = None
        self._last_good: Candidate | None = None
        self._bridge_online: bool | None = None
        self._connected_at: float | None = None
        self._state = "stopped"
        self._last_error = ""
        self._hub_bridge: dict[str, Any] | None = None
        self._hub_http_base = ""
        self._http: aiohttp.ClientSession | None = None
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self._first_sweep = asyncio.Event()
        self._devices_handle: asyncio.TimerHandle | None = None
        self._inflight: dict[tuple[str, int, int], tuple[float, list[asyncio.Future]]] = {}
        self._unsub: Any = None
        self._evidence: asyncio.Event | None = None
        self._probe_buf: list[tuple[str, bytes, bool]] | None = None

    # ---- lifecycle ----------------------------------------------------
    @property
    def supports_push(self) -> bool:
        return True

    async def start(self) -> None:
        if self._tasks or not self.cfg.enabled:
            return
        self._stopping = False
        self._state = "searching"
        self._http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=4))
        self._unsub = self.bus.subscribe(busmod.DEVICES, self._on_devices)
        self._tasks = [asyncio.create_task(self._run(), name="xhub-run"),
                       asyncio.create_task(self._http_loop(), name="xhub-http")]
        try:  # first sweep is bounded; the transport keeps searching in the background
            await asyncio.wait_for(self._first_sweep.wait(), 15.0)
        except TimeoutError:
            pass

    async def stop(self) -> None:
        self._stopping = True
        if self._unsub:
            self._unsub()
            self._unsub = None
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._tasks = []
        if self._devices_handle:
            self._devices_handle.cancel()
            self._devices_handle = None
        client, self._client = self._client, None
        if client:
            await client.close()
        self._on_disconnected()
        if self._http:
            await self._http.close()
            self._http = None
        self._state = "stopped"
        self._first_sweep.clear()

    def status(self) -> dict[str, Any]:
        """Small, secret-free summary for the HA panel's "xiaomihub link" card."""
        br = self._hub_bridge or {}
        return {
            "state": self._state,
            "broker": self._cand.label if self._cand and self._connected else None,
            "hub_http": self._hub_http_base or None,
            "bridge_online": self._bridge_online,
            "hub_bridge_connected": (br.get("status") or {}).get("connected"),
            "nodes": len(self._nodes),
            "error": self._last_error,
        }

    @property
    def channel(self) -> str | None:
        """``mqtt`` while connected, else None (the router keeps stats per channel)."""
        return "mqtt" if self._connected else None

    @property
    def _connected(self) -> bool:
        return self._client is not None and self._client.is_open

    # ---- discovery / session loop ------------------------------------
    async def _run(self) -> None:
        backoff = Backoff(self.cfg.rediscover_min_s, self.cfg.rediscover_max_s, jitter="spread")
        while not self._stopping:
            try:
                client = await self._find_and_connect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                client = None
                self._note_error(f"{type(exc).__name__}")
            self._first_sweep.set()
            if client is None:
                if self._state != "auth_required":
                    self._state = "searching"
                await asyncio.sleep(backoff.next())
                continue
            backoff.reset()
            await client.closed.wait()
            reason = client.close_reason
            self._client = None
            self._on_disconnected()
            if reason is not None and not self._stopping:
                self._note_error(type(reason).__name__)
            await asyncio.sleep(1.0)

    async def _find_and_connect(self) -> MqttClient | None:
        bridge = await self._probe_hub_http()
        for cand in build_candidates(self.cfg, bridge, self._last_good):
            client = await self._try(cand)
            if client is not None:
                self._cand = self._last_good = cand
                self._topics = P.Topics(cand.topic_prefix, cand.discovery_prefix)
                self._client = client
                self._connected_at = time.monotonic()
                self._state = "connected"
                self._last_error = ""
                self.health.connected = True
                self.health.last_ok = time.monotonic()
                return client
        return None

    async def _probe_hub_http(self) -> dict[str, Any] | None:
        if not self._http:
            return None
        for base in http_bases(self.cfg):
            doc = await HubHttp(self._http, base, timeout=self.cfg.http_timeout_s).ha_bridge()
            if doc is not None:
                self._hub_http_base, self._hub_bridge = base, doc
                return doc
        return None

    async def _try(self, cand: Candidate) -> MqttClient | None:
        topics = P.Topics(cand.topic_prefix, cand.discovery_prefix)
        ctx = None
        if cand.tls:
            ctx = ssl.create_default_context(cafile=self.cfg.ca_file or None)
            if not self.cfg.tls_verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        timeout = self.cfg.probe_connect_timeout_s if cand.loopback else self.cfg.connect_timeout_s
        cid = self.cfg.client_id or f"unihome_xhub_{secrets.token_hex(4)}"
        evidence = asyncio.Event()
        buf: list[tuple[str, bytes, bool]] = []
        probing = True

        def on_msg(topic: str, payload: bytes, retain: bool) -> None:
            if probing:
                buf.append((topic, payload, retain))
                if topic == topics.availability or (
                        topics.parse_discovery_topic(topic) and P.parse_discovery(topics, topic, payload)):
                    evidence.set()
            else:
                self._on_message(topic, payload, retain)

        client = MqttClient(cand.host, cand.port, client_id=cid, username=self.cfg.username,
                            password=self.cfg.password, ssl_ctx=ctx, keepalive=self.cfg.keepalive_s,
                            connect_timeout=timeout, on_message=on_msg)
        ok = False
        try:
            await client.connect()
            await client.subscribe([topics.availability, topics.state_filter, *topics.discovery_filters],
                                   timeout=timeout)
            if not cand.trusted:
                try:
                    await asyncio.wait_for(evidence.wait(), self.cfg.probe_window_s)
                except TimeoutError:
                    return None
            ok = True
        except AuthError:
            self._state = "auth_required"
            self._note_error("broker refused credentials")
            return None
        except (MqttError, ValueError):
            return None
        finally:
            if not ok:
                await asyncio.shield(client.close())
        # accepted: replay what arrived while probing, then go live
        self._topics = topics
        self._client = client
        self._bridge_online = None
        probing = False
        for t, p, r in buf:
            self._on_message(t, p, r)
        return client

    def _on_disconnected(self) -> None:
        self.health.connected = False
        self._connected_at = None
        for node in self._nodes.values():
            self._set_online(node, False)
        for _, futs in self._inflight.values():
            for f in futs:
                if not f.done():
                    f.cancel()
        self._inflight.clear()
        if self._state == "connected":
            self._state = "searching"

    def _note_error(self, msg: str) -> None:
        self._last_error = msg
        self.health.errors += 1
        self.health.last_error = msg

    # ---- HTTP extras --------------------------------------------------
    async def _http_loop(self) -> None:
        while True:
            await self._first_sweep.wait()
            try:
                await self.refresh_http()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                _LOG.debug("xhub http refresh failed", exc_info=True)
            await asyncio.sleep(self.cfg.http_refresh_s)

    async def refresh_http(self) -> None:
        """Learn DIDs (and names/models) from the hub's read-only HTTP surface."""
        if not self._http:
            return
        if not self._hub_http_base:
            await self._probe_hub_http()
        if not self._hub_http_base:
            return
        h = HubHttp(self._http, self._hub_http_base, timeout=self.cfg.http_timeout_s)
        learned: dict[str, dict[str, Any]] = {}
        for row in await h.topo_dids():
            learned[row["did"]] = {"name": row["name"], "ip": row["ip"], "model": ""}
        if self.cfg.stok:
            for row in await h.devicelist(self.cfg.stok):
                did = str(row.get("did") or "").strip()
                if did:
                    learned[did] = {"name": str(row.get("name") or ""), "ip": str(row.get("onip") or ""),
                                    "model": str(row.get("model") or ""), "mac": str(row.get("mac") or "")}
        if learned:
            self._info_by_did.update(learned)
            self.register_dids(learned)
        bridge = await h.ha_bridge()
        if bridge:
            self._hub_bridge = bridge

    # ---- DID registry -------------------------------------------------
    def register_dids(self, dids: Iterable[str]) -> None:
        """Teach the real DIDs so pushes use them instead of ``xh_<hash>`` ids."""
        changed = False
        for did in dids:
            did = str(did).strip()
            if not did or P.NODE_ID_RE.fullmatch(did):
                continue
            nid = P.node_id_for_did(did)
            if self._did_by_nid.get(nid) == did:
                continue
            self._did_by_nid[nid] = did
            node = self._nodes.get(nid)
            if node is not None:
                node.did = did
                changed = True
        if changed:
            self._schedule_devices()

    def _on_devices(self, payload: Any) -> None:
        try:
            source, devices = payload
        except (TypeError, ValueError):
            return
        if source == self.kind:
            return
        self.register_dids(d.did for d in devices if getattr(d, "did", ""))

    def _nid_for(self, did: str) -> str:
        return did if P.NODE_ID_RE.fullmatch(did) else P.node_id_for_did(did)

    def _real_did(self, node: _Node) -> str | None:
        return None if P.NODE_ID_RE.fullmatch(node.did) else node.did

    # ---- inbound ------------------------------------------------------
    def _node(self, nid: str) -> _Node:
        node = self._nodes.get(nid)
        if node is None:
            if len(self._nodes) >= 1024:
                raise KeyError(nid)
            node = self._nodes[nid] = _Node(nid, self._did_by_nid.get(nid, nid))
            self._schedule_devices()
        return node

    def _on_message(self, topic: str, payload: bytes, retain: bool) -> None:
        t = self._topics
        if topic == t.availability:
            txt = payload.strip().lower()
            if txt in (b"online", b"offline"):
                self._bridge_online = txt == b"online"
                self._state = "connected" if self._bridge_online else "hub_offline"
                for node in self._nodes.values():
                    self._set_online(node, self._bridge_online)
            return
        nid = t.parse_state_topic(topic)
        if nid is not None:
            if not retain:
                self._on_state(nid, payload)
            return
        if t.parse_discovery_topic(topic):
            self._on_discovery(topic, payload)

    def _on_discovery(self, topic: str, payload: bytes) -> None:
        if not payload:  # HA convention: empty retained payload removes the entity
            parsed = self._topics.parse_discovery_topic(topic)
            node = self._nodes.get(parsed[1]) if parsed else None
            if node and parsed:
                node.keys.discard(parsed[2])
                if not node.keys:
                    del self._nodes[node.nid]
                self._schedule_devices()
            return
        entry = P.parse_discovery(self._topics, topic, payload)
        if entry is None:
            return
        try:
            node = self._node(entry.nid)
        except KeyError:
            return
        node.keys.add(entry.key)
        node.pdid = entry.pdid or node.pdid
        node.name = entry.name or node.name
        node.model = entry.model or node.model
        if entry.writable or P._PROP_KEY_RE.match(entry.key):
            node.mesh = True
        if node.online is None:
            self._set_online(node, self._bridge_online is not False)
        self._schedule_devices()

    def _on_state(self, nid: str, payload: bytes) -> None:
        upd = P.parse_state(payload)
        if upd is None:
            return
        try:
            node = self._node(nid)
        except KeyError:
            return
        now = time.monotonic()
        if upd.mesh:
            node.mesh = True
        self._set_online(node, self._bridge_online is not False)
        for siid, piid, val in upd.props:
            node.last[(siid, piid)] = (val, now)
            self.bus.publish(busmod.PROP, PropValue(PropKey(node.did, siid, piid), val, 0, now, self.kind))
            self._resolve_inflight(nid, siid, piid, now)
        for siid, eiid in upd.events:
            self.bus.publish(busmod.EVENT, Event(node.did, siid, eiid, [], now, self.kind))
        self.health.last_ok = now

    def _resolve_inflight(self, nid: str, siid: int, piid: int, now: float) -> None:
        item = self._inflight.pop((nid, siid, piid), None)
        if item is None:
            return
        t0, futs = item
        rtt = (now - t0) * 1000
        h = self.health
        if rtt < 5000:
            h.rtt_ms_ewma = rtt if h.rtt_ms_ewma is None else 0.7 * h.rtt_ms_ewma + 0.3 * rtt
        for f in futs:
            if not f.done():
                f.set_result(True)

    def _set_online(self, node: _Node, online: bool) -> None:
        want = bool(online) and self._connected
        if node.online is want:
            return
        node.online = want
        self.bus.publish(busmod.AVAILABILITY, (node.did, want, self.kind))

    # ---- discovery -> devices -----------------------------------------
    def _schedule_devices(self) -> None:
        if self._devices_handle is not None or self._stopping:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._devices_handle = loop.call_later(0.2, self._emit_devices)

    def _emit_devices(self) -> None:
        self._devices_handle = None
        self.bus.publish(busmod.DEVICES, (self.kind, self._device_infos()))

    def _device_infos(self) -> list[DeviceInfo]:
        out = []
        for n in self._nodes.values():
            info = self._info_by_did.get(n.did, {})
            out.append(DeviceInfo(
                did=n.did,
                model=info.get("model") or (f"xiaomi.pdid.{n.pdid}" if n.pdid else "xiaomi.unknown"),
                name=info.get("name") or n.name,
                ip=info.get("ip") or None,
                mac=info.get("mac") or None,
                protocol="mesh" if n.mesh else "ble",
                online=n.online,
                extra={"node_id": n.nid, "pdid": n.pdid, "keys": sorted(n.keys)},
            ))
        return out

    # ---- Transport API ------------------------------------------------
    async def list_devices(self) -> list[DeviceInfo]:
        if not self._connected:
            return []
        if self._connected_at is not None:
            wait = self.cfg.discovery_settle_s - (time.monotonic() - self._connected_at)
            if wait > 0:
                await asyncio.sleep(wait)
        return self._device_infos()

    def can_reach(self, did: str) -> bool:
        return self._connected and self._bridge_online is not False and self._nid_for(did) in self._nodes

    def _require_connected(self) -> MqttClient:
        if not self._connected or self._client is None:
            raise TransportError("xiaomihub not connected")
        return self._client

    def _node_for(self, did: str, *, need_mesh: bool = False) -> _Node:
        node = self._nodes.get(self._nid_for(did))
        if node is None or (need_mesh and not node.mesh):
            raise NotSupported(f"xiaomihub cannot reach {'writable ' if need_mesh else ''}device")
        return node

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        self._require_connected()
        nodes = [self._node_for(k.did) for k in keys]
        out = []
        for k, node in zip(keys, nodes):
            hit = node.last.get((k.siid, k.piid))
            if hit is None:
                out.append(PropValue(k, None, P.ERR_NO_VALUE, source=self.kind))
            else:
                out.append(PropValue(k, hit[0], 0, hit[1], self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        vals = list(values)
        client = self._require_connected()
        nodes = [self._node_for(v.key.did, need_mesh=True) for v in vals]
        out: list[PropValue] = []
        waits: list[tuple[int, asyncio.Future]] = []
        loop = asyncio.get_running_loop()
        for v, node in zip(vals, nodes):
            k = v.key
            try:
                payload = P.build_set_command(nid=node.nid, did=self._real_did(node),
                                              siid=k.siid, piid=k.piid, value=v.value)
            except (ValueError, TypeError):
                out.append(PropValue(k, v.value, P.ERR_INVALID, source=self.kind))
                continue
            fut: asyncio.Future = loop.create_future()
            ikey = (node.nid, k.siid, k.piid)
            prev = self._inflight.get(ikey)
            futs = [f for f in (prev[1] if prev else []) if not f.done()][-7:]
            futs.append(fut)
            self._inflight[ikey] = (time.monotonic(), futs)
            try:
                await client.publish(self._topics.set_topic(node.nid), payload)
            except MqttError as exc:
                raise TransportError(str(exc)) from exc
            out.append(PropValue(k, v.value, 0, source=self.kind))
            waits.append((len(out) - 1, fut))
        if self.cfg.confirm_timeout_s > 0 and waits:
            done, _ = await asyncio.wait([f for _, f in waits], timeout=self.cfg.confirm_timeout_s)
            for i, f in waits:
                if f not in done or f.cancelled():
                    out[i].code = P.ERR_TIMEOUT
        return out

    async def call_action(self, call: ActionCall) -> dict:
        client = self._require_connected()
        node = self._node_for(call.did, need_mesh=True)
        try:
            payload = P.build_action_command(nid=node.nid, did=self._real_did(node),
                                             siid=call.siid, aiid=call.aiid, params=call.params)
            await client.publish(self._topics.set_topic(node.nid), payload)
        except ValueError as exc:
            raise TransportError(f"invalid action: {exc}") from exc
        except MqttError as exc:
            raise TransportError(str(exc)) from exc
        return {"code": 0, "queued": True, "out": []}
