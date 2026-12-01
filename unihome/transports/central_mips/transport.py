"""CENTRAL_MIPS transport: control through a Xiaomi central hub's LAN TLS MQTT broker."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from typing import Any

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.types import (
    ActionCall,
    DeviceInfo,
    Event,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.transports.base import NotSupported, Transport, TransportError

from . import mdns, protocol as P
from .browser import OneShotBrowser
from .certs import (
    CertProvider,
    CertSlot,
    CertsUnavailable,
    build_ssl_context,
    cert_common_name,
    peer_common_name,
    uid_from_cn,
)
from .mqtt import MqttClient, MqttError

_LOG = logging.getLogger(__name__)

CODE_TIMEOUT = -704001   # request timed out (local code, not from the hub)
CODE_NO_RESULT = -704002  # hub reply did not mention this property

_SUB_CHUNK = 32


@dataclass
class CentralMipsConfig:
    """Every field has a default; an empty dict is a working config.

    `host`/`port` pin the hub (else mDNS browse picks it each connect);
    `client_id` overrides the id that comes with the cert bundle.
    """
    enabled: bool = True
    host: str | None = None
    port: int | None = None
    client_id: str | None = None
    home_mid_hex: str | None = None
    expected_uid: str | None = None
    request_timeout: float = 5.0
    connect_timeout: float = 5.0
    keepalive: int = 30
    reconnect_min: float = 1.0
    reconnect_max: float = 60.0
    discover_timeout: float = 2.0
    rediscover_interval: float = 30.0

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "CentralMipsConfig":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names and v is not None})


class CentralMipsTransport(Transport):
    kind = TransportKind.CENTRAL_MIPS

    def __init__(
        self,
        bus: EventBus,
        config: CentralMipsConfig | dict[str, Any] | None = None,
        *,
        cert_provider: CertProvider | None = None,
        browser: mdns.Browser | None = None,
    ) -> None:
        super().__init__(bus)
        cfg = config if isinstance(config, CentralMipsConfig) else CentralMipsConfig.from_dict(config)
        self.config = cfg
        # default provider is an empty slot the cloud account sync fills later
        self.cert_provider: CertProvider = cert_provider if cert_provider is not None else CertSlot()
        self._browser: mdns.Browser = browser if browser is not None else OneShotBrowser()
        self._host, self._port = cfg.host, cfg.port
        self._home_mid = bytes.fromhex(cfg.home_mid_hex) if cfg.home_mid_hex else None
        self._expected_uid = cfg.expected_uid
        self.client_id = cfg.client_id or ""
        self.request_timeout = cfg.request_timeout
        self.connect_timeout = cfg.connect_timeout
        self.keepalive = cfg.keepalive
        self._rmin, self._rmax = cfg.reconnect_min, cfg.reconnect_max
        self._discover_timeout = cfg.discover_timeout
        self._rediscover = cfg.rediscover_interval
        self._cert_gen: int | None = None
        self._drop_task: asyncio.Task | None = None
        self.state = "idle"  # idle | waiting_certs | no_hub | connecting | connected | disabled

        self._mqtt: MqttClient | None = None
        self._supervisor: asyncio.Task | None = None
        self._lost: asyncio.Event = asyncio.Event()
        self._stopping = False
        self._req_id = random.randint(1, 1 << 20)
        self._pending: dict[int, asyncio.Future] = {}
        self._devices: dict[str, DeviceInfo] = {}
        self._subscribed: set[str] = set()
        self._devlist_known = False
        self._refresh_task: asyncio.Task | None = None
        self.endpoint: tuple[str, int] | None = None

    # ------------------------------------------------------------------ lifecycle
    @property
    def supports_push(self) -> bool:
        return True

    @property
    def connected(self) -> bool:
        # True only after session setup (subscriptions + device list) finished.
        return self.state == "connected" and self._mqtt is not None and self._mqtt.connected

    async def start(self) -> None:
        """Make one connection attempt, then keep the link up in the background."""
        self._stopping = False
        if not self.config.enabled:
            self.state = "disabled"
            return
        try:
            await self._connect_once()
        except TransportError as exc:
            _LOG.warning("central_mips first connect failed: %s", exc)
        self._supervisor = asyncio.create_task(self._supervise(), name="central-mips-supervisor")

    async def stop(self) -> None:
        self._stopping = True
        for t in (self._supervisor, self._refresh_task, self._drop_task):
            if t is not None and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass
        self._supervisor = self._refresh_task = self._drop_task = None
        await self._drop("stopped", publish=True)

    async def _supervise(self) -> None:
        delay = self._rmin
        while not self._stopping:
            if self.connected:
                await self._lost.wait()
                delay = self._rmin
                continue
            if self.state in ("waiting_certs", "no_hub"):
                wait = self._rediscover if self.state == "no_hub" else None
                waiter = getattr(self.cert_provider, "wait_changed", None)
                if waiter is not None:
                    await waiter(wait, since=self._cert_gen)
                else:
                    await asyncio.sleep(wait or self._rmax)
            else:
                await asyncio.sleep(delay * (0.8 + 0.4 * random.random()))
            try:
                await self._connect_once()
                delay = self._rmin
            except TransportError as exc:
                _LOG.info("central_mips reconnect failed: %s", exc)
                delay = min(self._rmax, delay * 2)

    async def _resolve(self) -> tuple[str, int]:
        if self._host:
            return self._host, self._port or mdns.DEFAULT_PORT
        try:
            services = await mdns.discover(self._browser, self._discover_timeout)
        except Exception as exc:  # injected browser failure
            self.state = "no_hub"
            raise TransportError(f"mDNS browse failed: {type(exc).__name__}") from exc
        hub = mdns.pick_hub(services, uid_mid=self._home_mid)
        if hub is None:
            self.state = "no_hub"
            raise TransportError("no _miot-central._tcp hub found")
        return hub.address, self._port or hub.port

    async def _connect_once(self) -> None:
        self._cert_gen = getattr(self.cert_provider, "generation", None)
        try:
            bundle = await self.cert_provider.get_certs()
        except CertsUnavailable as exc:
            self.state = "waiting_certs"
            self.health.last_error = "waiting for cloud login (central hub cert)"
            raise TransportError(str(exc)) from exc
        except Exception as exc:
            self.state = "waiting_certs"
            self._note_error(f"certs: {type(exc).__name__}")
            raise TransportError(f"cert provider failed: {type(exc).__name__}") from exc
        host, port = await self._resolve()
        self.state = "connecting"
        client_id = self.config.client_id or bundle.client_id or self.client_id or _fallback_client_id()
        self.client_id = client_id
        try:
            ctx = await asyncio.to_thread(build_ssl_context, bundle)
            own_uid = uid_from_cn(cert_common_name(bundle.cert_pem))
        except Exception as exc:
            self._note_error(f"certs: {type(exc).__name__}")
            raise TransportError(f"client certs unusable: {type(exc).__name__}") from exc
        client = MqttClient(self.client_id, keepalive=self.keepalive,
                            on_message=self._on_message, on_close=self._on_close,
                            ack_timeout=self.request_timeout)
        try:
            await client.connect(host, port, ssl_ctx=ctx, timeout=self.connect_timeout)
        except MqttError as exc:
            self.state = "idle"
            self._note_error(str(exc))
            raise TransportError(str(exc)) from exc
        want_uid = self._expected_uid or own_uid
        peer_uid = uid_from_cn(peer_common_name(client.peer_cert))
        if want_uid and peer_uid and peer_uid != want_uid:
            await client.disconnect()
            self.state = "no_hub"
            self._note_error("hub belongs to another home")
            raise TransportError("hub cert uid does not match this home")
        self._mqtt = client
        self._lost = asyncio.Event()
        self._subscribed.clear()
        self.endpoint = (host, port)
        try:
            await client.subscribe([(P.reply_topic(self.client_id), 1),
                                    (P.devlist_change_topic(self.client_id), 1)])
            await self.list_devices()
        except (MqttError, TransportError) as exc:
            await self._drop(str(exc), publish=False)
            self.state = "idle"
            raise TransportError(f"session setup failed: {exc}") from exc
        self.state = "connected"
        self.health.connected = True
        self.health.last_ok = time.monotonic()
        _LOG.info("central_mips connected to %s:%d (%d devices)", host, port, len(self._devices))

    def _on_close(self, exc: BaseException | None) -> None:
        self._note_error(f"link lost: {type(exc).__name__ if exc else 'closed'}")
        self._drop_task = asyncio.get_running_loop().create_task(self._drop("link lost", publish=True))

    async def _drop(self, reason: str, *, publish: bool) -> None:
        client, self._mqtt = self._mqtt, None
        self.health.connected = False
        if self.state == "connected":
            self.state = "idle"
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(TransportError(f"central_mips: {reason}"))
        self._pending.clear()
        self._subscribed.clear()
        if client is not None:
            await client.disconnect()
        if publish:
            offline = {}
            for did, dev in self._devices.items():
                if dev.online is not False:
                    self.bus.publish(B.AVAILABILITY, (did, False, self.kind))
                # Remember the device as offline (copy: the original was shared
                # on the bus) so the next list_devices() re-announces it online.
                offline[did] = replace(dev, online=False)
            self._devices = offline
        self._lost.set()

    def _note_error(self, msg: str) -> None:
        self.health.errors += 1
        self.health.last_error = msg

    # ------------------------------------------------------------------ requests
    async def _request(self, method: str, payload: dict[str, Any],
                       timeout: float | None = None) -> Any:
        client = self._mqtt
        if client is None or not client.connected:
            raise TransportError("central_mips not connected")
        self._req_id = self._req_id % 0x7FFFFFFF + 1
        rid = self._req_id
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        t0 = time.monotonic()
        try:
            await client.publish(P.request_topic(method), P.encode_request(rid, self.client_id, payload), qos=0)
            result = await asyncio.wait_for(fut, timeout or self.request_timeout)
        except asyncio.TimeoutError as exc:
            self._note_error(f"{method} timeout")
            raise TransportError(f"{method} timed out") from exc
        except MqttError as exc:
            self._note_error(str(exc))
            raise TransportError(str(exc)) from exc
        finally:
            self._pending.pop(rid, None)
        rtt = (time.monotonic() - t0) * 1000.0
        h = self.health
        h.rtt_ms_ewma = rtt if h.rtt_ms_ewma is None else 0.8 * h.rtt_ms_ewma + 0.2 * rtt
        h.last_ok = time.monotonic()
        return result

    def _check(self, did: str) -> None:
        if not self.connected:
            raise TransportError("central_mips not connected")
        if self._devlist_known and did not in self._devices:
            raise NotSupported(f"{did} not on this central hub")

    # ------------------------------------------------------------------ discovery
    async def list_devices(self) -> list[DeviceInfo]:
        result = await self._request(P.M_DEVLIST, {})
        devs = _parse_devlist(result)
        old = self._devices
        self._devices = {d.did: d for d in devs}
        self._devlist_known = True
        for d in devs:
            prev = old.get(d.did)
            if d.online is not None and (prev is None or prev.online != d.online):
                self.bus.publish(B.AVAILABILITY, (d.did, d.online, self.kind))
        for did in old.keys() - self._devices.keys():
            self.bus.publish(B.AVAILABILITY, (did, False, self.kind))
        self.bus.publish(B.DEVICES, (self.kind, list(devs)))
        await self._sync_subscriptions()
        return list(devs)

    async def _sync_subscriptions(self) -> None:
        client = self._mqtt
        if client is None:
            return
        new = [did for did in self._devices if did not in self._subscribed]
        for i in range(0, len(new), _SUB_CHUNK // 2):
            chunk = new[i:i + _SUB_CHUNK // 2]
            filters = []
            for did in chunk:
                filters += [(P.prop_filter(self.client_id, did), 0),
                            (P.event_filter(self.client_id, did), 0)]
            await client.subscribe(filters)
            self._subscribed.update(chunk)
        gone = [did for did in self._subscribed if did not in self._devices]
        if gone:
            filters = []
            for did in gone:
                filters += [P.prop_filter(self.client_id, did), P.event_filter(self.client_id, did)]
            await client.unsubscribe(filters)
            self._subscribed.difference_update(gone)

    def can_reach(self, did: str) -> bool:
        if not self.connected:
            return False
        dev = self._devices.get(did)
        return dev is not None and dev.online is not False

    # ------------------------------------------------------------------ control
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        for k in keys:
            self._check(k.did)

        async def one(k: PropKey) -> PropValue | BaseException:
            try:
                res = await self._request(P.M_GET, P.get_payload(k.did, k.siid, k.piid))
            except TransportError as exc:
                return exc
            code = P.result_code(res)
            value = res.get("value") if isinstance(res, dict) else None
            return PropValue(key=k, value=value, code=code, source=self.kind)

        results = await asyncio.gather(*(one(k) for k in keys))
        if keys and all(isinstance(r, BaseException) for r in results):
            raise TransportError(f"get_props failed: {results[0]}")
        out = []
        for k, r in zip(keys, results):
            out.append(r if isinstance(r, PropValue)
                       else PropValue(key=k, value=None, code=CODE_TIMEOUT, source=self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not values:
            return []
        for v in values:
            self._check(v.key.did)
        res = await self._request(P.M_SET, P.set_payload(
            [(v.key.did, v.key.siid, v.key.piid, v.value) for v in values]))
        codes: dict[tuple[str, int, int], int] = {}
        items = res.get("result") if isinstance(res, dict) else None
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    try:
                        codes[(str(it["did"]), int(it["siid"]), int(it["piid"]))] = int(it.get("code", 0))
                    except (KeyError, TypeError, ValueError):
                        continue
        whole = P.result_code(res)
        out = []
        for v in values:
            k = (v.key.did, v.key.siid, v.key.piid)
            code = codes.get(k, whole if whole else CODE_NO_RESULT)
            out.append(PropValue(key=v.key, value=v.value, code=code, source=self.kind))
        return out

    async def call_action(self, call: ActionCall) -> dict:
        self._check(call.did)
        res = await self._request(P.M_RPC, P.action_payload(call.did, call.siid, call.aiid, list(call.params)))
        body = res.get("result", res) if isinstance(res, dict) else {}
        if not isinstance(body, dict):
            body = {"result": body}
        out = dict(body)
        out.setdefault("code", P.result_code(res))
        return out

    # ------------------------------------------------------------------ push
    def _on_message(self, topic: str, payload: bytes) -> None:
        if topic == P.reply_topic(self.client_id):
            rep = P.decode_reply(payload)
            if rep is None:
                return
            fut = self._pending.get(rep[0])
            if fut is not None and not fut.done():
                fut.set_result(rep[1])
            return
        if topic == P.devlist_change_topic(self.client_id):
            self._schedule_refresh()
            return
        n = P.parse_notify(self.client_id, topic, payload)
        if n is None:
            return
        if n.kind == "property":
            if "value" not in n.body:
                return
            self.bus.publish(B.PROP, PropValue(key=PropKey(n.did, n.siid, n.iid),
                                               value=n.body["value"], source=self.kind))
        else:
            args = n.body.get("arguments", n.body.get("args", []))
            self.bus.publish(B.EVENT, Event(did=n.did, siid=n.siid, eiid=n.iid,
                                            args=args if isinstance(args, list) else [],
                                            source=self.kind))

    def _schedule_refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return

        async def run() -> None:
            await asyncio.sleep(0.2)  # coalesce bursts
            try:
                await self.list_devices()
            except (TransportError, MqttError) as exc:
                _LOG.info("central_mips device list refresh failed: %s", exc)

        self._refresh_task = asyncio.get_running_loop().create_task(run())


_FALLBACK_ID: str | None = None


def _fallback_client_id() -> str:
    """Numeric per-process id, used only when neither config nor cert supplies one."""
    global _FALLBACK_ID
    if _FALLBACK_ID is None:
        _FALLBACK_ID = str(random.SystemRandom().randint(10**11, 10**12 - 1))
    return _FALLBACK_ID


def _parse_devlist(result: Any) -> list[DeviceInfo]:
    raw = result.get("devList", result) if isinstance(result, dict) else result
    items: list[tuple[str, dict]] = []
    if isinstance(raw, dict):
        items = [(str(k), v) for k, v in raw.items() if isinstance(v, dict)]
    elif isinstance(raw, list):
        items = [(str(v.get("did", "")), v) for v in raw if isinstance(v, dict)]
    out = []
    for did, v in items:
        if not did:
            continue
        online = v.get("online")
        extra = {k: v[k] for k in ("specV2Access", "pushAvailable", "fw_version") if k in v}
        out.append(DeviceInfo(
            did=did,
            model=str(v.get("model", "")),
            name=str(v.get("name", "")),
            urn=str(v.get("urn", "")),
            parent_did=str(v["parent_did"]) if v.get("parent_did") else None,
            protocol=str(v.get("protocol", "")),
            online=bool(online) if online is not None else None,
            extra=extra,
        ))
    return out


__all__ = ["CentralMipsConfig", "CentralMipsTransport", "CODE_TIMEOUT", "CODE_NO_RESULT"]
