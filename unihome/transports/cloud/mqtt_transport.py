"""CLOUD_MQTT transport: Xiaomi cloud push (property changes, events, online state).

Push only. Control requests raise :class:`NotSupported`, so the router moves on
to CLOUD_HTTP. Authentication uses the OAuth access token as MQTT password; a
rejected CONNACK forces a token refresh before the next reconnect.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import ssl as _ssl
from collections.abc import Callable, Iterable
from typing import Any

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.jsonwire import loads
from unihome.transports.base import NotSupported, Transport, TransportError
from unihome.transports.cloud.mqtt_client import MqttClient
from unihome.transports.cloud.oauth import OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)

_NON_CLOUD_DID_PREFIXES = ("xh_", "gwroot:", "aqara:", "esphome:", "haier:")
_INVALID_MQTT_DID_CHARS = frozenset("/+#")


def _is_cloud_watchable_did(did: str) -> bool:
    """Return True if ``did`` is a real Xiaomi cloud DID safe for MQTT topic filters."""
    if not isinstance(did, str) or not did:
        return False
    if any(ch.isspace() for ch in did) or any(ch in _INVALID_MQTT_DID_CHARS for ch in did):
        return False
    return not did.lower().startswith(_NON_CLOUD_DID_PREFIXES)


def device_topics(did: str) -> list[str]:
    return [
        f"device/{did}/up/properties_changed/#",
        f"device/{did}/up/event_occured/#",
        f"device/{did}/state/#",
    ]


class CloudMqttTransport(Transport):
    kind = TransportKind.CLOUD_MQTT

    def __init__(
        self,
        bus: EventBus,
        oauth: OAuthClient,
        *,
        endpoints: CloudEndpoints | None = None,
        device_source: Transport | None = None,
        initial_dids: Iterable[str] = (),
        client_uuid: str | None = None,
        ssl_context: _ssl.SSLContext | None = None,
        keepalive: int = 60,
        client_factory: Callable[..., MqttClient] = MqttClient,
        **client_kw: Any,
    ) -> None:
        super().__init__(bus)
        self.oauth = oauth
        self.endpoints = endpoints or oauth.endpoints
        self.device_source = device_source
        self._initial_dids: tuple[str, ...] = tuple(
            dict.fromkeys(did for d in initial_dids if d and _is_cloud_watchable_did(did := str(d)))
        )
        self.client_uuid = client_uuid or secrets.token_hex(16)
        self._force_refresh = False
        self._watched: set[str] = set()
        self._pending_watch: set[str] = set()
        self._unsub_devices: Callable[[], None] | None = None
        self._watch_tasks: set[asyncio.Task[Any]] = set()
        self._need_default_ssl = ssl_context is None and self.endpoints.mqtt_tls
        chunk = client_kw.pop("subscribe_chunk", 16)
        self.client = client_factory(
            self.endpoints.mqtt_host,
            self.endpoints.mqtt_port,
            client_id=f"ha.{self.client_uuid}",
            credentials=self._credentials,
            ssl=ssl_context,
            keepalive=keepalive,
            on_message=self._on_message,
            on_connect=self._on_connect,
            on_disconnect=self._on_disconnect,
            on_auth_failed=self._on_auth_failed,
            subscribe_chunk=chunk,
            **client_kw,
        )

    @property
    def supports_push(self) -> bool:
        return True

    # ---- auth ----
    async def _credentials(self) -> tuple[str | None, str | None]:
        force, self._force_refresh = self._force_refresh, False
        try:
            token = await self.oauth.access_token(force_refresh=force)
        except TransportError as e:
            self.health.last_error = str(e)[:200]
            raise ConnectionError("cloud token unavailable") from e
        return self.oauth.client_id, token

    def _on_auth_failed(self) -> None:
        self.health.errors += 1
        self.health.last_error = "broker rejected credentials"
        self._force_refresh = True

    def _on_connect(self) -> None:
        self.health.connected = True
        self.health.state = "connected"
        self.health.last_error = ""

    def _on_disconnect(self, err: BaseException | None) -> None:
        self.health.connected = False
        self.health.state = "idle"
        if err is not None:
            self.health.errors += 1
            self.health.last_error = type(err).__name__

    def _on_bus_devices(self, payload: Any) -> None:
        try:
            _src, infos = payload
        except (TypeError, ValueError):
            return
        dids: list[str] = []
        seen: set[str] = set()
        for d in infos:
            did = getattr(d, "did", None)
            if (
                not did
                or not isinstance(did, str)
                or did in seen
                or did in self._watched
                or did in self._pending_watch
                or not _is_cloud_watchable_did(did)
            ):
                continue
            seen.add(did)
            dids.append(did)
        if not dids:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._pending_watch.update(dids)
        task = loop.create_task(self.watch(dids))
        self._watch_tasks.add(task)
        task.add_done_callback(self._watch_tasks.discard)

    # ---- lifecycle ----
    async def start(self) -> None:
        if self._need_default_ssl and getattr(self.client, "ssl", None) is None:
            self.client.ssl = await asyncio.to_thread(_ssl.create_default_context)
        if self._unsub_devices is None:
            self._unsub_devices = self.bus.subscribe(topics.DEVICES, self._on_bus_devices)
        if self._initial_dids:
            await self.watch(self._initial_dids)
        self.health.state = "connecting"
        await self.client.start()
        if self.device_source is not None:
            try:
                devs = await self.device_source.list_devices()
            except TransportError as e:
                self.health.last_error = str(e)[:200]
            else:
                await self.watch(d.did for d in devs)

    async def stop(self) -> None:
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        for t in tuple(self._watch_tasks):
            t.cancel()
        if self._watch_tasks:
            await asyncio.gather(*tuple(self._watch_tasks), return_exceptions=True)
            self._watch_tasks.clear()
        self._pending_watch.clear()
        await self.client.stop()
        self.health.connected = False
        self.health.state = "idle"

    async def watch(self, dids: Iterable[str]) -> None:
        did_list = [did for did in dids if _is_cloud_watchable_did(did)]
        if not did_list:
            return
        new_subs: dict[str, int] = {}
        add_sub = getattr(self.client, "add_subscription", None)
        try:
            for did in did_list:
                if did in self._watched:
                    continue
                self._watched.add(did)
                self._pending_watch.discard(did)
                for t in device_topics(did):
                    new_subs[t] = 1
                    if callable(add_sub):
                        add_sub(t, qos=1)
                    else:
                        await self.client.subscribe(t, qos=1)
        finally:
            self._pending_watch.difference_update(did_list)
        if new_subs and callable(add_sub) and self.client.connected:
            try:
                await self.client.subscribe_many(new_subs)
            except Exception as exc:
                _LOG.debug("cloud mqtt: batch subscribe deferred to reconnect (%s)", type(exc).__name__)

    async def unwatch(self, did: str) -> None:
        self._pending_watch.discard(did)
        if did in self._watched:
            self._watched.discard(did)
            for t in device_topics(did):
                await self.client.unsubscribe(t)

    @property
    def watched(self) -> frozenset[str]:
        return frozenset(self._watched)

    # ---- push decode ----
    def _on_message(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        parts = topic.split("/")
        if len(parts) < 3 or parts[0] != "device":
            return
        did = parts[1]
        try:
            msg = loads(payload) if payload else {}
        except ValueError:
            _LOG.debug("cloud mqtt: undecodable payload on %s", topic)
            return
        if not isinstance(msg, dict):
            return
        params = msg.get("params", msg)
        try:
            if parts[2] == "up" and len(parts) >= 6 and parts[3] == "properties_changed":
                self._prop(did, int(parts[4]), int(parts[5]), params)
            elif parts[2] == "up" and len(parts) >= 6 and parts[3] == "event_occured":
                self._event(did, int(parts[4]), int(parts[5]), params)
            elif parts[2] == "state":
                self._state(did, msg)
        except (TypeError, ValueError, KeyError, OverflowError):   # OverflowError: ids of Infinity
            _LOG.debug("cloud mqtt: bad message on %s", topic)

    def _prop(self, did: str, siid: int, piid: int, params: Any) -> None:
        if isinstance(params, list):
            params = params[0] if params else {}
        if not isinstance(params, dict) or "value" not in params:
            return
        self.bus.publish(topics.PROP, PropValue(
            PropKey(str(params.get("did", did)), int(params.get("siid", siid)),
                    int(params.get("piid", piid))),
            params["value"], source=self.kind))

    def _event(self, did: str, siid: int, eiid: int, params: Any) -> None:
        if not isinstance(params, dict):
            params = {}
        args = params.get("arguments", params.get("args", []))
        self.bus.publish(topics.EVENT, Event(
            did=str(params.get("did", did)), siid=int(params.get("siid", siid)),
            eiid=int(params.get("eiid", eiid)),
            args=[a for a in args if isinstance(a, dict)] if isinstance(args, list) else [],
            source=self.kind))

    def _state(self, did: str, msg: dict[str, Any]) -> None:
        ev = str(msg.get("event", "")).lower()
        if ev in ("online", "offline"):
            self.bus.publish(topics.AVAILABILITY, (did, ev == "online", self.kind))

    # ---- Transport contract: push only ----
    async def list_devices(self) -> list[DeviceInfo]:
        if self.device_source is not None:
            return await self.device_source.list_devices()
        return []

    def can_reach(self, did: str) -> bool:
        return False  # no request/response path; push only

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        raise NotSupported("cloud MQTT is push only")

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        raise NotSupported("cloud MQTT is push only")

    async def call_action(self, call: ActionCall) -> dict:
        raise NotSupported("cloud MQTT is push only")
