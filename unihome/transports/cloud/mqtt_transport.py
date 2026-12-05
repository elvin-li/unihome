"""CLOUD_MQTT transport: Xiaomi cloud push (property changes, events, online state).

Push only. Control requests raise :class:`NotSupported`, so the router moves on
to CLOUD_HTTP. Authentication uses the OAuth access token as MQTT password; a
rejected CONNACK forces a token refresh before the next reconnect.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import ssl as _ssl
from collections.abc import Callable, Iterable
from typing import Any

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.engine import cancel_tasks, finish_cleanup, record_connected
from unihome.net.jsonwire import loads
from unihome.transports._common import normalize_excluded, parse_devices_bus_payload
from unihome.transports.base import NotSupported, Transport, TransportError
from unihome.transports.cloud.api import AuthError
from unihome.transports.cloud.mqtt_client import MqttClient
from unihome.transports.cloud.oauth import OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)

_NON_CLOUD_DID_PREFIXES = ("xh_", "gwroot:", "aqara:", "esphome:", "haier:", "miwifi.")
_INVALID_MQTT_DID_CHARS = frozenset("/+#")
_SPLIT_DID_RE = re.compile(r"\.s\d+$")
_RC_SESSION_TAKEN_OVER = 0x8E


def _is_cloud_watchable_did(did: str) -> bool:
    """Return True if ``did`` is a real Xiaomi cloud DID safe for MQTT topic filters."""
    if not isinstance(did, str) or not did:
        return False
    if any(ch.isspace() for ch in did) or any(ch in _INVALID_MQTT_DID_CHARS for ch in did):
        return False
    if _SPLIT_DID_RE.search(did):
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
        on_auth_error: Callable[[BaseException], Any] | None = None,
        client_factory: Callable[..., MqttClient] = MqttClient,
        **client_kw: Any,
    ) -> None:
        super().__init__(bus)
        self.oauth = oauth
        self.endpoints = endpoints or oauth.endpoints
        self.device_source = device_source
        self._on_auth_error = on_auth_error
        self._initial_dids: tuple[str, ...] = tuple(
            dict.fromkeys(did for d in initial_dids if d and _is_cloud_watchable_did(did := str(d)))
        )
        raw_dev_id = str(getattr(oauth, "device_id", "") or "").removeprefix("ha.")
        self.client_uuid = client_uuid or raw_dev_id or secrets.token_hex(16)
        self._force_refresh = False
        self._stopped = True
        self._last_token: str | None = None
        self._watched: set[str] = set()
        self._pending_watch: set[str] = set()
        self._known_dids: set[str] = set(self._initial_dids)
        self._excluded: set[str] = set()
        self._unsub_devices: Callable[[], None] | None = None
        self._watch_tasks: set[asyncio.Task[Any]] = set()
        self._need_default_ssl = ssl_context is None and self.endpoints.mqtt_tls
        chunk = client_kw.pop("subscribe_chunk", 16)
        version = client_kw.pop("version", 5)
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
            version=version,
            **client_kw,
        )

    @property
    def supports_push(self) -> bool:
        return True

    # ---- auth ----
    async def _credentials(self) -> tuple[str | None, str | None]:
        force, self._force_refresh = self._force_refresh, False
        if not self._stopped and not self.health.connected:
            self.health.state = "connecting"      # a new connect attempt is starting
        try:
            if force and isinstance(self.oauth, OAuthClient) and self._last_token is not None:
                token = await self.oauth.access_token(force_refresh=True, failed_token=self._last_token)
            else:
                token = await self.oauth.access_token(force_refresh=force)
        except AuthError as e:
            self._record_error(e, count=False)
            if callable(self._on_auth_error):
                try:
                    self._on_auth_error(e)
                except Exception:
                    _LOG.debug("cloud mqtt auth error callback failed", exc_info=True)
            raise ConnectionError("cloud token unavailable") from e
        except TransportError as e:
            self._force_refresh = self._force_refresh or force
            self._record_error(e, count=False)
            raise ConnectionError("cloud token unavailable") from e
        self._last_token = token
        return self.oauth.client_id, token

    def _on_auth_failed(self) -> None:
        self._record_error("broker rejected credentials")
        self._force_refresh = True

    def _on_connect(self) -> None:
        record_connected(self.health, state="connected")

    def _on_disconnect(self, err: BaseException | None) -> None:
        self.health.connected = False
        # The client reconnects on its own with a bounded backoff. Until stop() the path is
        # trying, not idle.
        self.health.state = "idle" if self._stopped else "connecting"
        if err is not None:
            if getattr(err, "code", None) == _RC_SESSION_TAKEN_OVER:
                self.client_uuid = secrets.token_hex(16)
                self.client.client_id = f"ha.{self.client_uuid}"
                _LOG.warning(
                    "cloud mqtt session taken over (rc=0x8e); rotated client_id for next reconnect"
                )
            self._record_error(err)       # type and message: the panel and the log show why

    def _on_bus_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        _src, infos = parsed
        dids: list[str] = []
        seen: set[str] = set()
        for d in infos:
            did = getattr(d, "did", None)
            if not did or not isinstance(did, str) or not _is_cloud_watchable_did(did):
                continue
            self._known_dids.add(did)
            if (
                did in seen
                or did in self._excluded
                or did in self._watched
                or did in self._pending_watch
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
        self._stopped = False
        try:
            await self._start()
        except BaseException:
            # a failed or cancelled start stops the client it may have started (its connect, rx and
            # ping tasks and the socket), even when nobody calls stop() afterwards (R11 events1)
            await finish_cleanup(self.stop())
            raise

    async def _start(self) -> None:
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
        self._stopped = True
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        tasks = list(self._watch_tasks)
        self._watch_tasks.clear()
        await cancel_tasks(tasks, exclude_current=False)
        self._pending_watch.clear()
        await self.client.stop()
        self.health.connected = False
        self.health.state = "idle"

    async def set_excluded(self, excluded: Iterable[str]) -> None:
        """Unsubscribe excluded DIDs and re-watch any newly included DIDs."""
        self._excluded = normalize_excluded(excluded)
        to_unwatch = [d for d in self._watched if d in self._excluded]
        if to_unwatch:
            self._pending_watch.difference_update(to_unwatch)
            self._watched.difference_update(to_unwatch)
            topics_to_unsub = [t for d in to_unwatch for t in device_topics(d)]
            await self._unsubscribe_topics(topics_to_unsub)
        add_back = [
            d for d in sorted(self._known_dids)
            if d not in self._excluded and d not in self._watched and d not in self._pending_watch
        ]
        if add_back:
            await self.watch(add_back)

    async def _unsubscribe_topics(self, topic_list: list[str]) -> None:
        for t in topic_list:
            try:
                await self.client.unsubscribe(t)
            except Exception as exc:
                _LOG.debug("cloud mqtt: unsubscribe failed (%s)", type(exc).__name__)

    async def watch(self, dids: Iterable[str]) -> None:
        raw_dids = [did for did in dids if _is_cloud_watchable_did(did)]
        self._known_dids.update(raw_dids)
        did_list = [did for did in raw_dids if did not in self._excluded]
        if not did_list:
            return
        new_subs: dict[str, int] = {}
        add_sub = getattr(self.client, "add_subscription", None)
        try:
            for did in did_list:
                if did in self._watched:
                    continue
                self._pending_watch.discard(did)
                if callable(add_sub):
                    self._watched.add(did)
                    for t in device_topics(did):
                        new_subs[t] = 1
                        add_sub(t, qos=1)
                else:
                    for t in device_topics(did):
                        await self.client.subscribe(t, qos=1)
                    self._watched.add(did)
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
            await self._unsubscribe_topics(device_topics(did))

    @property
    def watched(self) -> frozenset[str]:
        return frozenset(self._watched)

    # ---- push decode ----
    @staticmethod
    def _parse_int(v: Any) -> int:
        if isinstance(v, bool) or v is None:
            raise TypeError("invalid int")
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError("non-integer float")
            return int(v)
        if isinstance(v, str):
            return int(v.strip())
        raise TypeError("invalid int")

    def _on_message(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        parts = topic.split("/")
        if len(parts) < 3 or parts[0] != "device":
            return
        did = parts[1]
        if did in self._excluded:
            return
        try:
            msg = loads(payload) if payload else {}
        except ValueError:
            _LOG.debug("cloud mqtt: undecodable payload on %s", topic)
            return
        if not isinstance(msg, dict):
            return
        params = msg.get("params", msg)
        try:
            if parts[2] == "up" and len(parts) >= 4 and parts[3] == "properties_changed":
                siid = self._parse_int(parts[4]) if len(parts) >= 5 else None
                piid = self._parse_int(parts[5]) if len(parts) >= 6 else None
                self._prop(did, siid, piid, params)
            elif parts[2] == "up" and len(parts) >= 4 and parts[3] == "event_occured":
                siid = self._parse_int(parts[4]) if len(parts) >= 5 else None
                eiid = self._parse_int(parts[5]) if len(parts) >= 6 else None
                self._event(did, siid, eiid, params)
            elif parts[2] == "state":
                self._state(did, msg)
        except (TypeError, ValueError, KeyError, OverflowError):   # OverflowError: ids of Infinity
            _LOG.debug("cloud mqtt: bad message on %s", topic)

    def _prop(self, did: str, siid: int | None, piid: int | None, params: Any) -> None:
        items = params if isinstance(params, list) else [params]
        for item in items:
            if not isinstance(item, dict) or "value" not in item:
                continue
            try:
                raw_did = item.get("did")
                if raw_did is None or raw_did == "":
                    item_did = did
                elif isinstance(raw_did, (bool, list, dict)):
                    continue
                else:
                    item_did = str(raw_did)
                if item_did in self._excluded:
                    continue
                raw_siid = item.get("siid")
                raw_piid = item.get("piid")
                item_siid = self._parse_int(siid if raw_siid is None else raw_siid)
                item_piid = self._parse_int(piid if raw_piid is None else raw_piid)
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            self.bus.publish(topics.PROP, PropValue(
                PropKey(item_did, item_siid, item_piid),
                item["value"], source=self.kind))

    def _event(self, did: str, siid: int | None, eiid: int | None, params: Any) -> None:
        items = params if isinstance(params, list) else [params]
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                raw_did = item.get("did")
                if raw_did is None or raw_did == "":
                    ev_did = did
                elif isinstance(raw_did, (bool, list, dict)):
                    continue
                else:
                    ev_did = str(raw_did)
                if ev_did in self._excluded:
                    continue
                raw_siid = item.get("siid")
                raw_eiid = item.get("eiid")
                ev_siid = self._parse_int(siid if raw_siid is None else raw_siid)
                ev_eiid = self._parse_int(eiid if raw_eiid is None else raw_eiid)
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            args = item.get("arguments", item.get("args", []))
            self.bus.publish(topics.EVENT, Event(
                did=ev_did, siid=ev_siid, eiid=ev_eiid,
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
