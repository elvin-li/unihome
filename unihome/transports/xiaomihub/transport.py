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
import contextlib
import ipaddress
import logging
import math
import secrets
import ssl
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import (
    ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind,
)
from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.transports._common import (
    is_strict_int,
    is_valid_port,
    mark_connected,
    mark_error,
    normalize_excluded,
    parse_devices_bus_payload,
)
from unihome.transports.base import NotSupported, Transport, TransportError

from . import protocol as P
from .config import MIN_HTTP_REFRESH_S, XhubConfig
from .discovery import Candidate, build_candidates, http_bases, reported_candidate
from .hubhttp import HubHttp
from .mqtt import AuthError, MqttClient, MqttError

if TYPE_CHECKING:
    import aiohttp

_LOG = logging.getLogger(__name__)
WRITE_ACCEPTED = 1
_MAX_INFLIGHT_PER_KEY = 8
_MAX_PROPS_PER_NODE = 256
_MAX_PROPS_GLOBAL = 16384
_HUB_SELF = "\x00hub"


def _is_self_host(host: str) -> bool:
    """True for loopback/unspecified hosts a hub uses to name itself."""
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def _route_key(route: tuple[bool, str, int | None, bool, str, str] | None, hub_host: str):
    """Route with the host folded to one marker when it names the hub itself."""
    if route is None:
        return None
    host = route[1].strip("[]").lower()
    if _is_self_host(host) or (hub_host and host == hub_host):
        host = _HUB_SELF
    return (route[0], host, *route[2:])


@dataclass(slots=True)
class _PendingWrite:
    fut: asyncio.Future
    expected_value: Any
    sent_at: float
    step: float | None = None
    tol: float | None = None


def _values_match(
    reported: Any,
    expected: Any,
    *,
    step: float | None = None,
    tol: float | None = None,
) -> bool:
    """Compare reported state against expected write value with strict bool vs int separation."""
    if isinstance(reported, bool) or isinstance(expected, bool):
        return type(reported) is type(expected) and reported == expected
    if isinstance(reported, (int, float)) and isinstance(expected, (int, float)):
        rep_f = float(reported)
        exp_f = float(expected)
        if not (math.isfinite(rep_f) and math.isfinite(exp_f)):
            return False
        if tol is not None:
            return abs(rep_f - exp_f) <= max(0.0, float(tol))
        if step is not None and step > 0:
            return abs(rep_f - exp_f) <= (abs(float(step)) * 0.5 + 1e-6)
        if isinstance(reported, int) and isinstance(expected, int):
            return reported == expected
        return math.isclose(rep_f, exp_f, rel_tol=1e-9, abs_tol=1e-9)
    return type(reported) is type(expected) and reported == expected


@dataclass(slots=True)
class _Node:
    nid: str
    did: str
    pdid: int = 0
    name: str = ""
    model: str = ""
    room: str = ""
    keys: set[str] = field(default_factory=set)
    mesh: bool = False
    online: bool | None = None
    last: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)


class XiaomiHubTransport(Transport):
    kind = TransportKind.XIAOMIHUB
    def __init__(
        self,
        bus: EventBus,
        config: XhubConfig | None = None,
        *,
        spec_lookup: Callable[[str, int, int], Any] | None = None,
    ) -> None:
        super().__init__(bus)
        self.cfg = config or XhubConfig()
        self._spec_lookup = spec_lookup
        self._topics = P.Topics(self.cfg.topic_prefix, self.cfg.discovery_prefix)
        self._nodes: dict[str, _Node] = {}
        self._did_by_nid: dict[str, str] = {}
        self._info_by_did: dict[str, dict[str, Any]] = {}
        self._excluded: set[str] = set()
        self._excluded_nids: set[str] = set()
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
        self._inflight: dict[tuple[str, int, int], list[_PendingWrite]] = {}
        self._last_op_rtt_ms: dict[str, float] = {}
        self._pushed_event_dids: set[str] = set()
        self._ssl_ctx_cache: dict[tuple[str, bool], ssl.SSLContext] = {}
        self._prop_lru: OrderedDict[tuple[str, int, int], None] = OrderedDict()
        self._route_changed = False
        self._unsub: Any = None

    def _set_op_rtt(self, did: str, rtt_ms: float) -> None:
        if did not in self._last_op_rtt_ms and len(self._last_op_rtt_ms) >= 4096:
            self._last_op_rtt_ms.pop(next(iter(self._last_op_rtt_ms)), None)
        self._last_op_rtt_ms[did] = rtt_ms
    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)
    # ---- lifecycle ----------------------------------------------------
    @property
    def supports_push(self) -> bool:
        return True
    def is_local_mips_push(self, did: str) -> bool:
        return False
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return False for passive BLE ``blt.*``, proxy ``proxy.*``, disconnected links, or an offline bridge."""
        if did.startswith(("blt.", "proxy.")):
            return False
        return bool(self.health.connected) and self._bridge_online is not False
    def is_push_only_read(self, did: str) -> bool:
        """True when reads for *did* only consult local push cache."""
        node = self._nodes.get(P.nid_for_did(did))
        real = node.did if node is not None else did
        return real.startswith("blt.") or (node is not None and not node.mesh)
    def has_push(self, did: str) -> bool:
        """True when push updates can deliver state for *did*."""
        if not self.can_reach(did):
            return False
        node = self._nodes.get(P.nid_for_did(did))
        if node is None:
            return False
        if self.is_push_only_read(did):
            return bool(node.online is True or node.last or node.did in self._pushed_event_dids)
        return True
    def has_verified_push(self, did: str) -> bool:
        """True when live online push state or events have been received for *did*."""
        if not self.can_reach(did):
            return False
        node = self._nodes.get(P.nid_for_did(did))
        if node is None:
            return False
        if self.is_push_only_read(did):
            return bool(node.online is not False and (bool(node.last) or node.did in self._pushed_event_dids))
        return True
    def has_pushed_key(
        self,
        did: str,
        siid: int,
        piid: int,
        *,
        max_age_s: float | None = None,
    ) -> bool:
        if not self.can_reach(did):
            return False
        node = self._nodes.get(P.nid_for_did(did))
        if node is None:
            return False
        hit = node.last.get((siid, piid))
        if hit is None:
            return False
        if max_age_s is not None and (time.monotonic() - float(hit[1])) > float(max_age_s):
            return False
        return True
    async def start(self) -> None:
        if self._tasks or not self.cfg.enabled:
            return
        self._stopping = False
        self._state = "searching"
        self._unsub = self.bus.subscribe(busmod.DEVICES, self._on_devices)
        self._tasks = [asyncio.create_task(self._run(), name="xhub-run")]
        if self.cfg.http_ports:
            self._tasks.append(asyncio.create_task(self._http_loop(), name="xhub-http"))
        try:  # first sweep is bounded; the transport keeps searching in the background
            async with asyncio.timeout(15.0):
                await self._first_sweep.wait()
        except TimeoutError:
            pass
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
        tasks, self._tasks = self._tasks, []
        await cancel_tasks(tasks, exclude_current=False)
        if self._devices_handle:
            self._devices_handle.cancel()
            self._devices_handle = None
        client, self._client = self._client, None
        http, self._http = self._http, None
        try:
            if client:
                with contextlib.suppress(Exception):
                    await client.close()
        finally:
            self._on_disconnected()
            if http:
                with contextlib.suppress(Exception):
                    await http.close()
            if self._http:
                late_http, self._http = self._http, None
                with contextlib.suppress(Exception):
                    await late_http.close()
            self._state = "stopped"
            self._first_sweep.clear()
    def status(self) -> dict[str, Any]:
        """Small, secret-free summary for the HA panel's "xiaomihub link" card."""
        br = self._hub_bridge or {}
        st = br.get("status")
        return {
            "state": self._state,
            "broker": self._cand.label if self._cand and self._connected else None,
            "hub_http": self._hub_http_base or None,
            "bridge_online": self._bridge_online,
            "hub_bridge_connected": st.get("connected") if isinstance(st, Mapping) else None,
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
        stable_s = stable_after(self.cfg.rediscover_max_s)
        while not self._stopping:
            try:
                client = await self._find_and_connect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                client = None
                mark_error(self, type(exc).__name__)
            self._first_sweep.set()
            if client is None:
                if self._state != "auth_required":
                    self._state = "searching"
                await asyncio.sleep(backoff.next())
                continue
            connected_at = self._connected_at or time.monotonic()
            await client.closed.wait()
            reason = client.close_reason
            self._client = None
            self._on_disconnected()
            await client.close()
            if reason is not None and not self._stopping:
                mark_error(self, type(reason).__name__)
            if self._route_changed and not self._stopping:
                self._route_changed = False
                backoff.reset()
                continue
            await asyncio.sleep(after_session(backoff, time.monotonic() - connected_at, stable_s=stable_s,
                                              settle_s=min(1.0, self.cfg.rediscover_min_s)))
    async def _find_and_connect(self) -> MqttClient | None:
        last_good = self._last_good
        auth_failed = False
        if last_good is not None:
            try:
                res = await self._probe_candidate(last_good, defer_auth_state=True)
            except AuthError:
                auth_failed = True
                res = None
            if res is not None:
                client, topics, buf, end_probe = res
                self._activate_candidate(last_good, client, topics, buf, end_probe)
                return client

        bridge = await self._probe_hub_http()
        cands = build_candidates(self.cfg, bridge, None)
        if last_good is not None:
            cands = [c for c in cands if c != last_good]
        if not cands:
            if auth_failed:
                self._state = "auth_required"
                mark_error(self, "broker refused credentials")
            return None
        if len(cands) == 1:
            try:
                res = await self._probe_candidate(cands[0], defer_auth_state=True)
            except AuthError:
                auth_failed = True
                res = None
            if res is None:
                if auth_failed:
                    self._state = "auth_required"
                    mark_error(self, "broker refused credentials")
                return None
            client, topics, buf, end_probe = res
            self._activate_candidate(cands[0], client, topics, buf, end_probe)
            return client

        tasks: dict[
            asyncio.Task[tuple[MqttClient, P.Topics, list[tuple[str, bytes, bool]], Callable[[], None]] | None],
            int,
        ] = {
            asyncio.create_task(self._probe_candidate(c, defer_auth_state=True), name=f"xhub-probe-{i}"): i
            for i, c in enumerate(cands)
        }
        winners: dict[int, tuple[MqttClient, P.Topics, list[tuple[str, bytes, bool]], Callable[[], None]]] = {}
        done_idx: set[int] = set()
        pending: set[asyncio.Task] = set(tasks)
        grace = min(0.25, max(0.05, self.cfg.probe_connect_timeout_s))
        deadline: float | None = None
        chosen: int | None = None
        try:
            while pending:
                timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
                done, pending = await asyncio.wait(
                    pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED,
                )
                for t in done:
                    idx = tasks[t]
                    done_idx.add(idx)
                    try:
                        res = t.result()
                    except (Exception, asyncio.CancelledError) as exc:
                        if isinstance(exc, AuthError):
                            auth_failed = True
                        res = None
                    if res is not None:
                        winners[idx] = res
                if winners:
                    best = min(winners)
                    if all(j in done_idx for j in range(best)):
                        chosen = best
                        break
                    if deadline is None:
                        deadline = time.monotonic() + grace
                    elif time.monotonic() >= deadline:
                        chosen = best
                        break
            if chosen is None and winners:
                chosen = min(winners)
            if chosen is None:
                if auth_failed:
                    self._state = "auth_required"
                    mark_error(self, "broker refused credentials")
                return None
            client, topics, buf, end_probe = winners.pop(chosen)
            self._activate_candidate(cands[chosen], client, topics, buf, end_probe)
            return client
        finally:
            for t in pending:
                t.cancel()
            to_close: list[MqttClient] = [c for c, *_ in winners.values()]
            try:
                if pending:
                    leftover = await asyncio.gather(*pending, return_exceptions=True)
                    for item in leftover:
                        if isinstance(item, tuple) and len(item) >= 1 and isinstance(item[0], MqttClient):
                            to_close.append(item[0])
            finally:
                for loser_client in to_close:
                    with contextlib.suppress(Exception):
                        await finish_cleanup(loser_client.close())
    def _activate_candidate(
        self,
        cand: Candidate,
        client: MqttClient,
        topics: P.Topics,
        buf: list[tuple[str, bytes, bool]],
        end_probe: Callable[[], None] | None = None,
    ) -> None:
        self._cand = self._last_good = cand
        self._topics = topics
        self._client = client
        self._bridge_online = None
        for t, p, r in buf:
            self._on_message(t, p, r)
        if end_probe is not None:
            end_probe()
        self._connected_at = time.monotonic()
        self._state = "connected"
        mark_connected(self, state="connected", clock=lambda: self._connected_at or time.monotonic())
    def _ensure_http(self) -> aiohttp.ClientSession | None:
        if self._stopping or not self.cfg.http_ports:
            return None
        if self._http is None:
            import aiohttp

            self._http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=4))
        return self._http
    async def _probe_hub_http(self) -> dict[str, Any] | None:
        http = self._ensure_http()
        if http is None:
            return None
        for base in http_bases(self.cfg):
            doc = await HubHttp(http, base, timeout=self.cfg.http_timeout_s).ha_bridge()
            if doc is not None:
                self._hub_http_base, self._hub_bridge = base, doc
                return doc
        return None
    async def _try(self, cand: Candidate) -> MqttClient | None:
        res = await self._probe_candidate(cand)
        if res is None:
            return None
        client, topics, buf, end_probe = res
        self._activate_candidate(cand, client, topics, buf, end_probe)
        return client
    async def _probe_candidate(
        self, cand: Candidate, *, defer_auth_state: bool = False,
    ) -> tuple[MqttClient, P.Topics, list[tuple[str, bytes, bool]], Callable[[], None]] | None:
        if cand.from_http and self.cfg.tls and not cand.tls:
            return None
        topics = P.Topics(cand.topic_prefix, cand.discovery_prefix)
        ctx = None
        if cand.tls:
            ca_file = self.cfg.ca_file or ""
            tls_verify = bool(self.cfg.tls_verify)
            ssl_key = (ca_file, tls_verify)
            ctx = self._ssl_ctx_cache.get(ssl_key)
            if ctx is None:
                try:
                    ctx = await asyncio.to_thread(ssl.create_default_context, cafile=ca_file or None)
                except (OSError, ssl.SSLError):
                    return None
                if not tls_verify:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                self._ssl_ctx_cache[ssl_key] = ctx
        timeout = self.cfg.probe_connect_timeout_s if cand.loopback else self.cfg.connect_timeout_s
        cid = self.cfg.client_id or f"unihome_xhub_{secrets.token_hex(4)}"
        evidence = asyncio.Event()
        buf: list[tuple[str, bytes, bool]] = []
        probing = True

        def _end_probe() -> None:
            nonlocal probing
            probing = False

        def on_msg(topic: str, payload: bytes, retain: bool) -> None:
            if probing:
                if len(buf) < 4096:
                    buf.append((topic, payload, retain))
                if (topic == topics.availability and payload.strip().lower() == b"online") or (
                        topics.parse_discovery_topic(topic) and P.parse_discovery(topics, topic, payload)):
                    evidence.set()
            else:
                self._on_message(topic, payload, retain)

        explicit_host = (
            (cand.loopback and cand.port in self.cfg.mqtt_ports and (not self.cfg.tls or cand.tls))
            or (
                bool(self.cfg.host)
                and cand.host.strip("[]").lower() == self.cfg.host.strip("[]").lower()
                and cand.port in self.cfg.mqtt_ports
                and (not self.cfg.tls or cand.tls)
            )
        )
        allow_creds = not cand.from_http or explicit_host
        client = MqttClient(
            cand.host,
            cand.port,
            client_id=cid,
            username=self.cfg.username if allow_creds else "",
            password=self.cfg.password if allow_creds else "",
            ssl_ctx=ctx,
            keepalive=self.cfg.keepalive_s,
            connect_timeout=timeout,
            on_message=on_msg,
            on_ping=self._record_rtt,
        )
        ok = False
        try:
            await client.connect()
            await client.subscribe([topics.availability, topics.state_filter, *topics.discovery_filters],
                                   timeout=timeout)
            try:
                async with asyncio.timeout(self.cfg.probe_window_s):
                    await evidence.wait()
            except TimeoutError:
                return None
            ok = True
        except AuthError:
            if defer_auth_state:
                raise
            self._state = "auth_required"
            mark_error(self, "broker refused credentials")
            return None
        except (MqttError, ValueError):
            return None
        finally:
            if not ok:
                with contextlib.suppress(Exception):
                    await finish_cleanup(client.close())
        return client, topics, buf, _end_probe
    def _on_disconnected(self) -> None:
        self.health.connected = False
        self._connected_at = None
        for node in self._nodes.values():
            self._set_online(node, False)
        for waiters in self._inflight.values():
            for w in waiters:
                if not w.fut.done():
                    w.fut.cancel()
        self._inflight.clear()
        self._last_op_rtt_ms.clear()
        self._pushed_event_dids.clear()
        if self._state == "connected":
            self._state = "searching"
        self.health.state = self._state
    def _bridge_route(self, bridge: Mapping[str, Any] | None) -> tuple[bool, str, int | None, bool, str, str] | None:
        if not isinstance(bridge, Mapping):
            return None
        enabled = bool(bridge.get("enabled"))
        host = bridge.get("host").strip("[]") if isinstance(bridge.get("host"), str) else ""
        port = bridge.get("port") if is_valid_port(bridge.get("port")) else None
        tls = bool(bridge.get("tls"))
        tp = bridge.get("topic_prefix")
        dp = bridge.get("discovery_prefix")
        tp_s = tp if isinstance(tp, str) and tp else self.cfg.topic_prefix
        dp_s = dp if isinstance(dp, str) and dp else self.cfg.discovery_prefix
        return (enabled, host, port, tls, tp_s, dp_s)
    def _cand_route(self, cand: Candidate | None) -> tuple[bool, str, int | None, bool, str, str] | None:
        if cand is None:
            return None
        return (True, cand.host.strip("[]"), cand.port, cand.tls, cand.topic_prefix, cand.discovery_prefix)
    # ---- HTTP extras --------------------------------------------------
    async def _http_loop(self) -> None:
        while not self._stopping:
            await self._first_sweep.wait()
            if self._stopping:
                return
            try:
                await self.refresh_http()
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOG.debug("xhub http refresh failed", exc_info=True)
            delay = self.cfg.http_refresh_s
            if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < MIN_HTTP_REFRESH_S:
                delay = MIN_HTTP_REFRESH_S
            await asyncio.sleep(delay)
    async def refresh_http(self) -> None:
        """Learn DIDs (and names/models) from the hub's read-only HTTP surface."""
        http = self._ensure_http()
        if http is None:
            return
        if not self._hub_http_base:
            await self._probe_hub_http()
        if not self._hub_http_base:
            return
        h = HubHttp(http, self._hub_http_base, timeout=self.cfg.http_timeout_s)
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
            meta_changed = any(self._info_by_did.get(d) != v for d, v in learned.items())
            for d, v in learned.items():
                if d not in self._info_by_did and len(self._info_by_did) >= 4096:
                    self._info_by_did.pop(next(iter(self._info_by_did)), None)
                self._info_by_did[d] = v
            self.register_dids(learned)
            if meta_changed:
                self._schedule_devices()
        bridge = await h.ha_bridge()
        if bridge:
            old_route = self._bridge_route(self._hub_bridge)
            new_route = self._bridge_route(bridge)
            active_route = self._cand_route(self._cand)
            prior_tls = bool(
                self.cfg.tls
                or (old_route is not None and old_route[0] and old_route[3])
                or (active_route is not None and active_route[3])
            )
            if new_route is not None and new_route[0] and prior_tls and not new_route[3]:
                _LOG.warning("xhub ignoring HTTP bridge TLS downgrade to %s:%s", new_route[1], new_route[2])
            else:
                self._hub_bridge = bridge
                # The hub reports its broker from its own view (often 127.0.0.1 or
                # 0.0.0.0); treat that as the hub host we reached over HTTP.
                try:
                    hub_host = (urlsplit(self._hub_http_base).hostname or "").lower()
                except ValueError:
                    hub_host = ""
                old_key = _route_key(old_route, hub_host)
                new_key = _route_key(new_route, hub_host)
                active_key = _route_key(active_route, hub_host)
                route_changed = (
                    (old_key is not None and new_key != old_key)
                    or (active_key is not None and new_key is not None and new_key[0] and new_key != active_key)
                )
                if route_changed:
                    self._last_good = None
                    new_cand = reported_candidate(self.cfg, bridge)
                    if new_cand is not None:
                        self._topics = P.Topics(new_cand.topic_prefix, new_cand.discovery_prefix)
                    self._route_changed = True
                    old_client = self._client
                    if old_client is not None:
                        await old_client.close()
        elif not learned:
            self._hub_http_base = ""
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
    def set_excluded(self, excluded: Iterable[str]) -> None:
        """Skip excluded DIDs in reachability checks and push decoding."""
        self._excluded = normalize_excluded(excluded)
        self._excluded_nids = {P.nid_for_did(d) for d in self._excluded}
        if self._pushed_event_dids:
            self._pushed_event_dids = {
                dk for dk in self._pushed_event_dids if not self._is_excluded(dk)
            }
    def _is_excluded(self, did: str, nid: str | None = None) -> bool:
        if not self._excluded:
            return False
        return (
            did in self._excluded
            or (nid is not None and nid in self._excluded_nids)
            or P.nid_for_did(did) in self._excluded_nids
        )
    def _on_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        source, devices = parsed
        if source == self.kind:
            return
        self.register_dids(d.did for d in devices if getattr(d, "did", ""))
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
                self.health.state = self._state
                for node in self._nodes.values():
                    self._set_online(node, self._bridge_online)
            return
        nid = t.parse_state_topic(topic)
        if nid is not None:
            if not retain:
                self._on_state(nid, payload)
            return
        parsed_disc = t.parse_discovery_topic(topic)
        if parsed_disc is not None:
            self._on_discovery(topic, payload, parsed=parsed_disc)
    def _on_discovery(
        self, topic: str, payload: bytes, *, parsed: tuple[str, str, str] | None = None
    ) -> None:
        if not payload:  # HA convention: empty retained payload removes the entity
            if parsed is None:
                parsed = self._topics.parse_discovery_topic(topic)
            node = self._nodes.get(parsed[1]) if parsed else None
            if node and parsed:
                node.keys.discard(parsed[2])
                if not node.keys:
                    for siid, piid in node.last:
                        self._prop_lru.pop((node.nid, siid, piid), None)
                    for ikey in [k for k in self._inflight if k[0] == node.nid]:
                        for w in self._inflight.pop(ikey, ()):
                            if not w.fut.done():
                                w.fut.cancel()
                    self._pushed_event_dids.discard(node.did)
                    self._last_op_rtt_ms.pop(node.did, None)
                    del self._nodes[node.nid]
                self._schedule_devices()
            return
        entry = P.parse_discovery(self._topics, topic, payload, parsed=parsed)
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
        node.room = entry.suggested_area or node.room
        if entry.writable or entry.key == "event" or P._PROP_KEY_RE.fullmatch(entry.key):
            node.mesh = True
        if node.online is None:
            self._set_online(node, self._bridge_online is not False)
        self._schedule_devices()

    def _cache_state_prop(self, node: _Node, siid: int, piid: int, val: Any, now: float) -> None:
        pkey = (siid, piid)
        gkey = (node.nid, siid, piid)
        if pkey in node.last:
            del node.last[pkey]
            node.last[pkey] = (val, now)
            self._prop_lru[gkey] = None
            self._prop_lru.move_to_end(gkey)
            return
        while len(node.last) >= _MAX_PROPS_PER_NODE:
            old_pk = next(iter(node.last))
            node.last.pop(old_pk, None)
            self._prop_lru.pop((node.nid, old_pk[0], old_pk[1]), None)
        while len(self._prop_lru) >= _MAX_PROPS_GLOBAL:
            (g_nid, g_siid, g_piid), _ = self._prop_lru.popitem(last=False)
            g_node = self._nodes.get(g_nid)
            if g_node is not None:
                g_node.last.pop((g_siid, g_piid), None)
        node.last[pkey] = (val, now)
        self._prop_lru[gkey] = None
    def _on_state(self, nid: str, payload: bytes) -> None:
        if nid in self._excluded_nids:
            return
        upd = P.parse_state(payload)
        if upd is None or len(upd.props) > P.MAX_STATE_PROPS:
            return
        try:
            node = self._node(nid)
        except KeyError:
            return
        if self._is_excluded(node.did, node.nid):
            return
        now = time.monotonic()
        if upd.mesh:
            node.mesh = True
        self._set_online(node, self._bridge_online is not False)
        for siid, piid, val in upd.props:
            self._cache_state_prop(node, siid, piid, val, now)
            self.bus.publish(busmod.PROP, PropValue(PropKey(node.did, siid, piid), val, 0, now, self.kind))
            self._resolve_inflight(nid, siid, piid, val, now)
        for siid, eiid in upd.events:
            args = upd.event_args.get((siid, eiid), [])
            if len(self._pushed_event_dids) < 8192:
                self._pushed_event_dids.add(node.did)
            orig = self.health.instance_id or (self._cand.label if self._cand is not None else "mqtt")
            self.bus.publish(busmod.EVENT, Event(node.did, siid, eiid, args, now, self.kind, origin=orig))
        self.health.last_ok = now
    def _resolve_inflight(self, nid: str, siid: int, piid: int, reported: Any, now: float) -> None:
        ikey = (nid, siid, piid)
        waiters = self._inflight.get(ikey)
        if not waiters:
            return
        remaining: list[_PendingWrite] = []
        for w in waiters:
            if w.fut.done():
                continue
            if now < w.sent_at:
                remaining.append(w)
                continue
            if _values_match(reported, w.expected_value, step=w.step, tol=w.tol):
                rtt = (now - w.sent_at) * 1000.0
                if self.health.rtt_ms_ewma is None and 0 <= rtt < 5000:
                    self._record_rtt(rtt, clock=None)
                w.fut.set_result(reported)
            else:
                remaining.append(w)
        if remaining:
            self._inflight[ikey] = remaining
        else:
            self._inflight.pop(ikey, None)
    def _set_online(self, node: _Node, online: bool) -> None:
        want = bool(online) and self._connected
        if node.online is want:
            return
        node.online = want
        if not self._is_excluded(node.did, node.nid):
            self.bus.publish(busmod.AVAILABILITY, busmod.AvailEvent(node.did, want, self.kind, origin=self))
    # ---- discovery -> devices -----------------------------------------
    def _schedule_devices(self) -> None:
        if self._devices_handle is not None or self._stopping:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = min(0.2, max(0.02, self.cfg.discovery_settle_s))
        self._devices_handle = loop.call_later(delay, self._emit_devices)
    def _emit_devices(self) -> None:
        self._devices_handle = None
        self.bus.publish(busmod.DEVICES, busmod.DevicesEvent(self.kind, self._device_infos(), origin=self))
    def _device_infos(self) -> list[DeviceInfo]:
        out = []
        for n in self._nodes.values():
            info = self._info_by_did.get(n.did, {})
            disc_model = (
                n.model
                if n.model and not n.model.startswith(("MIoT BLE/Mesh", "MIoT Subdevice"))
                else ""
            )
            extra: dict[str, Any] = {"node_id": n.nid, "pdid": n.pdid, "keys": sorted(n.keys)}
            if n.room:
                extra["room"] = n.room
            out.append(DeviceInfo(
                did=n.did,
                model=info.get("model") or disc_model or (f"xiaomi.pdid.{n.pdid}" if n.pdid else "xiaomi.unknown"),
                name=info.get("name") or n.name,
                ip=info.get("ip") or None,
                mac=info.get("mac") or None,
                protocol="mesh" if n.mesh else "ble",
                online=n.online,
                extra=extra,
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
        return (
            not self._is_excluded(did)
            and self._connected
            and self._bridge_online is not False
            and P.nid_for_did(did) in self._nodes
        )
    def _require_connected(self) -> MqttClient:
        if not self._connected or self._client is None:
            raise TransportError("xiaomihub not connected")
        return self._client
    def _node_for(self, did: str, *, need_mesh: bool = False) -> _Node:
        node = self._nodes.get(P.nid_for_did(did))
        if node is None or (need_mesh and not node.mesh):
            raise NotSupported(f"xiaomihub cannot reach {'writable ' if need_mesh else ''}device")
        return node
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        self._require_connected()
        nodes = [self._node_for(k.did) for k in keys]
        out = []
        for k, node in zip(keys, nodes, strict=True):
            hit = node.last.get((k.siid, k.piid))
            if hit is None:
                out.append(PropValue(k, None, P.ERR_NO_VALUE, source=self.kind))
            else:
                out.append(PropValue(k, hit[0], 0, hit[1], self.kind))
        return out
    def _step_and_tol(self, did: str, siid: int, piid: int) -> tuple[float | None, float | None]:
        if self._spec_lookup is None:
            return None, None
        spec = self._spec_lookup(did, siid, piid)
        if spec is None:
            return None, None
        if is_strict_int(spec) or isinstance(spec, float):
            return None, float(spec)
        vr = getattr(spec, "value_range", None)
        step = getattr(vr, "step", None) if vr is not None else getattr(spec, "step", None)
        tol = getattr(spec, "tol", None)
        return step, tol
    def _remove_inflight(self, ikey: tuple[str, int, int], w: _PendingWrite) -> None:
        waiters = self._inflight.get(ikey)
        if not waiters:
            return
        kept = [item for item in waiters if item is not w and not item.fut.done()]
        if kept:
            self._inflight[ikey] = kept
        else:
            self._inflight.pop(ikey, None)
    def _cancel_waits(self, waits: list[tuple[int, tuple[str, int, int], _PendingWrite]]) -> None:
        for _, ikey, w in waits:
            self._remove_inflight(ikey, w)
            if not w.fut.done():
                w.fut.cancel()
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        vals = list(values)
        client = self._require_connected()
        nodes = [self._node_for(v.key.did, need_mesh=True) for v in vals]
        out: list[PropValue] = []
        waits: list[tuple[int, tuple[str, int, int], _PendingWrite]] = []
        loop = asyncio.get_running_loop()
        confirm = self.cfg.confirm_timeout_s > 0
        for v, node in zip(vals, nodes, strict=True):
            k = v.key
            real_did = self._real_did(node)
            try:
                payload = P.build_set_command(nid=node.nid, did=real_did,
                                              siid=k.siid, piid=k.piid, value=v.value)
            except (ValueError, TypeError):
                out.append(PropValue(k, v.value, P.ERR_INVALID, source=self.kind))
                continue
            if not confirm:
                try:
                    await client.publish(self._topics.set_topic(node.nid), payload)
                except MqttError as exc:
                    raise TransportError(str(exc)) from exc
                out.append(PropValue(k, v.value, WRITE_ACCEPTED, source=self.kind))
                continue
            ikey = (node.nid, k.siid, k.piid)
            prev = [w for w in self._inflight.get(ikey, ()) if not w.fut.done()]
            if len(prev) >= _MAX_INFLIGHT_PER_KEY:
                self._inflight[ikey] = prev
                out.append(PropValue(k, v.value, P.ERR_BUSY, source=self.kind))
                continue
            fut: asyncio.Future = loop.create_future()
            step, tol = self._step_and_tol(real_did or k.did, k.siid, k.piid)
            pw = _PendingWrite(
                fut=fut,
                expected_value=v.value,
                sent_at=time.monotonic(),
                step=step,
                tol=tol,
            )
            prev.append(pw)
            self._inflight[ikey] = prev
            try:
                await client.publish(self._topics.set_topic(node.nid), payload)
            except BaseException as exc:
                self._remove_inflight(ikey, pw)
                if not fut.done():
                    fut.cancel()
                self._cancel_waits(waits)
                if isinstance(exc, MqttError):
                    raise TransportError(str(exc)) from exc
                raise
            out.append(PropValue(k, v.value, WRITE_ACCEPTED, source=self.kind))
            waits.append((len(out) - 1, ikey, pw))
        if confirm and waits:
            try:
                done, _ = await asyncio.wait([w.fut for _, _, w in waits], timeout=self.cfg.confirm_timeout_s)
            except BaseException:
                self._cancel_waits(waits)
                raise
            for i, ikey, w in waits:
                if w.fut in done and not w.fut.cancelled():
                    out[i].code = 0
                    out[i].value = w.fut.result()
                    wire_ms = max(0.0, (time.monotonic() - w.sent_at) * 1000.0)
                    link_ms = getattr(self.health, "rtt_ms_ewma", None)
                    self._set_op_rtt(
                        vals[i].key.did,
                        min(wire_ms, float(link_ms)) if link_ms is not None else wire_ms,
                    )
                else:
                    out[i].code = P.ERR_TIMEOUT
                    self._remove_inflight(ikey, w)
                    if not w.fut.done():
                        w.fut.cancel()
        return out
    async def call_action(self, call: ActionCall) -> dict:
        client = self._require_connected()
        node = self._node_for(call.did, need_mesh=True)
        t0 = time.monotonic()
        try:
            payload = P.build_action_command(nid=node.nid, did=self._real_did(node),
                                             siid=call.siid, aiid=call.aiid, params=call.params)
            await client.publish(self._topics.set_topic(node.nid), payload)
        except ValueError as exc:
            raise TransportError(f"invalid action: {exc}") from exc
        except MqttError as exc:
            raise TransportError(str(exc)) from exc
        wire_ms = max(0.0, (time.monotonic() - t0) * 1000.0)
        link_ms = getattr(self.health, "rtt_ms_ewma", None)
        self._set_op_rtt(call.did, float(link_ms) if link_ms is not None else wire_ms)
        return {"code": 0, "queued": True, "out": []}
