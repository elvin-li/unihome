"""CLOUD_MQTT transport: Xiaomi cloud push (property changes, events, online state).

Push only. Control requests raise :class:`NotSupported`, so the router moves on
to CLOUD_HTTP. Authentication uses the OAuth access token as MQTT password; a
rejected CONNACK forces a token refresh before the next reconnect.
"""
from __future__ import annotations



import asyncio
import contextlib
import inspect
import logging
import random
import secrets
import ssl as _ssl
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.native import get_native_core
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff
from unihome.net.engine import cancel_tasks, finish_cleanup, record_connected
from unihome.net.jsonwire import loads
from unihome.net.mqtt import MqttClient as _BaseMqttClient, can_use_native_mqtt
from unihome.transports._common import (
    coerce_int,
    is_presence_model,
    normalize_excluded,
    parse_devices_bus_payload,
    should_emit_prop,
)
from unihome.transports.base import NotSupported, Transport, TransportError
from unihome.transports.cloud.api import AuthError, is_ghost_cloud_did
from unihome.transports.cloud.mqtt_client import MqttClient
from unihome.transports.cloud.oauth import OAuthClient
from unihome.transports.cloud.regions import CloudEndpoints

_LOG = logging.getLogger(__name__)
_PROP_DIFF_CACHE_CLS = get_native_core().PropDiffCache

_NON_CLOUD_DID_PREFIXES = (
    "xh_", "gwroot:", "aqara:", "esphome:", "haier:", "miwifi.",
    "homeconnect:", "zhonghong:", "tuya:", "gree:", "daikin:", "broadlink:",
    "midea:", "shelly:", "tplink:", "wiz:", "yeelight:", "hue:",
)
_CLOUD_DEVICE_SOURCES = frozenset({"cloud_http", "cloud_mqtt"})
_ALWAYS_LOCAL_DEVICE_SOURCES = frozenset(
    {"central_mips", "xiaomihub", "gateway_root", "esphome_mesh", "ble"}
)
_RC_SESSION_TAKEN_OVER = 0x8E
_REFUSED_RETRY_S = 60.0
_MAX_UNWATCHED_DIDS = 4096
_CONFIRMED_ONLINE_TTL_S = 1800.0
# Reconnect delay once a freshly refreshed token was refused too: doubles from the
# normal backoff cap up to this cap; with +-20 % spread the cap gives 20..30 min.
_AUTH_REJECT_BACKOFF_CAP_S = 1500.0
_AUTH_REJECT_BACKOFF_SPREAD = 0.2


def _is_cloud_watchable_did(did: str) -> bool:
    """Return True if ``did`` is a real Xiaomi cloud DID safe for MQTT topic filters.

    Literal ``#`` is allowed only inside non-terminal DIDs (e.g. ``12345#1`` VRF sub-devices),
    while bare/leading/trailing ``#``, ``##``, ``/``, ``+``, whitespace, and NUL are rejected.
    """
    if not isinstance(did, str) or not did:
        return False
    if "\x00" in did or "/" in did or "+" in did or any(ch.isspace() for ch in did):
        return False
    if "#" in did and (did.startswith("#") or did.endswith("#") or "##" in did):
        return False
    if is_ghost_cloud_did(did):
        return False
    return not did.lower().startswith(_NON_CLOUD_DID_PREFIXES)


def _topic_kind(topic: str) -> str:
    if topic.endswith("/up/properties_changed/#"):
        return "properties_changed"
    if topic.endswith("/up/event_occured/#"):
        return "event_occured"
    if topic.endswith("/state/#"):
        return "state"
    return "other"


def device_topics(did: str) -> list[str]:
    topics = [
        f"device/{did}/up/properties_changed/#",
        f"device/{did}/up/event_occured/#",
    ]
    if not did.startswith(("proxy.", "blt.")):
        topics.append(f"device/{did}/state/#")
    return topics


class CloudMqttTransport(Transport):
    kind = TransportKind.CLOUD_MQTT
    _cloud_scoped: bool = False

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
        self._want_reconnect = bool(client_kw.get("reconnect", True))
        self._auth_paused = False
        self._auth_retried_once = False
        self._last_token: str | None = None
        self._auth_forced_token: str | None = None
        self._auth_reject_streak = 0
        self._auth_saved_backoff: Any = None
        self._watched: set[str] = set()
        self._confirmed_topics: set[str] = set()
        self._pushed_dids: set[str] = set()
        self._pushed_keys: dict[str, set[tuple[int, int]]] = {}
        self._refused_topics: dict[str, set[str]] = {}
        self._refused_counts: dict[str, int] = {}
        self._refused_retry_at: dict[str, float] = {}
        self._prop_diff = _PROP_DIFF_CACHE_CLS(32768)
        self._pending_watch: set[str] = set()
        self._intent_ver: dict[str, int] = {}
        self._known_dids: set[str] = set(self._initial_dids)
        self._cloud_scoped = bool(self._initial_dids) or device_source is not None
        self._online_dids: set[str] = set()
        self._explicit_offline_dids: set[str] = set()
        self._disconnect_offline_dids: set[str] = set()
        self._confirmed_online_dids: dict[str, float] = {}
        self._unwatched_dids: set[str] = set()
        self._device_models: dict[str, str] = {}
        self._excluded: set[str] = set()
        self._unsub_devices: Callable[[], None] | None = None
        self._unsub_prop: Callable[[], None] | None = self.bus.subscribe(topics.PROP, self._on_bus_prop)
        self._watch_lock = asyncio.Lock()
        self._watch_tasks: set[asyncio.Task[Any]] = set()
        self._start_task: asyncio.Task[None] | None = None
        self._need_default_ssl = ssl_context is None and self.endpoints.mqtt_tls
        chunk = client_kw.pop("subscribe_chunk", 48)
        version = client_kw.pop("version", 5)
        ready_after_restore = client_kw.pop("ready_after_restore", True)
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
            on_ping=self._on_ping_rtt,
            subscribe_chunk=chunk,
            version=version,
            ready_after_restore=ready_after_restore,
            **client_kw,
        )

    def _on_ping_rtt(self, rtt_ms: float) -> None:
        self._record_rtt(rtt_ms)
    @property
    def supports_push(self) -> bool:
        return True
    def has_push(self, did: str) -> bool:
        return bool(self.health.connected and did in self._watched)
    def _record_refused(self, did: str, refused_list: Iterable[str]) -> None:
        topics = [t for t in refused_list if t]
        if not topics:
            return
        ref_map = getattr(self, "_refused_topics", None)
        if ref_map is None:
            ref_map = self._refused_topics = {}
        counts = getattr(self, "_refused_counts", None)
        if counts is None:
            counts = self._refused_counts = {}
        bucket = ref_map.get(did)
        if bucket is None and len(ref_map) < 4096:
            bucket = ref_map[did] = set()
        for t in topics:
            if bucket is not None and len(bucket) < 16:
                bucket.add(t)
            kind = _topic_kind(t)
            counts[kind] = counts.get(kind, 0) + 1
        _LOG.debug(
            "cloud mqtt: broker refused %s for %s",
            ", ".join(_topic_kind(t) for t in topics),
            did,
        )
    def diagnostic_stats(self) -> dict[str, Any]:
        """Return bounded in-memory MQTT subscription and push coverage counts."""
        ref_map = getattr(self, "_refused_topics", None) or {}
        counts = getattr(self, "_refused_counts", None) or {}
        core_dids = sorted(
            did for did, ts in ref_map.items() if any(not t.endswith("/state/#") for t in ts)
        )[:64]
        return {
            "connected": bool(getattr(getattr(self, "health", None), "connected", False)),
            "known_dids": len(getattr(self, "_known_dids", ())),
            "watched_dids": len(getattr(self, "_watched", ())),
            "pushed_dids": len(getattr(self, "_pushed_dids", ())),
            "pushed_keys_total": sum(
                len(v) for v in (getattr(self, "_pushed_keys", None) or {}).values()
            ),
            "refused_dids": len(ref_map),
            "refused_by_topic": dict(counts),
            "refused_core_dids": core_dids,
        }
    def has_verified_push(self, did: str) -> bool:
        """Return True only when connected, watched, and at least one live push was observed."""
        return bool(self.health.connected and did in self._watched and did in self._pushed_dids)
    def has_pushed_key(self, did: str, siid: int, piid: int) -> bool:
        """Return True when connected, watched, and *(siid, piid)* was pushed."""
        return bool(
            self.health.connected
            and did in self._watched
            and (siid, piid) in self._pushed_keys.get(did, ())
        )
    def push_dids(self) -> set[str]:
        return set(self._watched)
    def _pause_auth_reconnect(self) -> None:
        self._auth_paused = True
        if hasattr(self.client, "reconnect"):
            self.client.reconnect = False
    # ---- auth ----
    async def update_oauth(self, oauth: OAuthClient | None) -> None:
        """Hot-swap or retire the OAuth session handle in place across reauth."""
        if oauth is None:
            self.oauth = None
            self._last_token = None
            self._force_refresh = False
            self._auth_paused = False
            self._auth_retried_once = False
            self._end_auth_reject_streak()
            if not self._stopped:
                await self.stop()
            return
        if oauth is self.oauth and not self._auth_paused:
            return
        was_running = not self._stopped
        self.oauth = oauth
        self._last_token = None
        self._force_refresh = False
        self._auth_paused = False
        self._auth_retried_once = False
        self._end_auth_reject_streak()
        if hasattr(self.client, "reconnect"):
            self.client.reconnect = self._want_reconnect
        if was_running:
            self._pushed_dids.clear()
            self._pushed_keys.clear()
            self._prop_diff.clear()
            sess = getattr(self.client, "session", None)
            clear_fn: Any = getattr(sess, "clear_prop_diff", None)
            if callable(clear_fn):
                clear_fn()
            await self.client.stop()
            await self.client.start()
    async def _credentials(self) -> tuple[str | None, str | None]:
        force, self._force_refresh = self._force_refresh, False
        oauth = self.oauth
        if oauth is None:
            raise ConnectionError("cloud token unavailable")
        if not self._stopped and not self.health.connected:
            self.health.state = "connecting"      # a new connect attempt is starting
        try:
            if force and isinstance(oauth, OAuthClient) and self._last_token is not None:
                token = await oauth.access_token(force_refresh=True, failed_token=self._last_token)
            else:
                token = await oauth.access_token(force_refresh=force)
        except AuthError as e:
            self._record_error(e, count=False)
            if self.oauth is oauth:
                self._pause_auth_reconnect()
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
        if force:
            self._auth_forced_token = token
        elif self._auth_reject_streak and token != self._auth_forced_token:
            # The provider obtained a new token elsewhere (e.g. HTTP 401 refresh): try it
            # with the normal backoff instead of continuing the slow streak.
            self._end_auth_reject_streak(reset=True)
        return oauth.client_id, token
    def _end_auth_reject_streak(self, *, reset: bool = False) -> None:
        self._auth_forced_token = None
        self._auth_reject_streak = 0
        saved, self._auth_saved_backoff = self._auth_saved_backoff, None
        if saved is not None:
            self.client.backoff = saved
            if reset and callable(getattr(saved, "reset", None)):
                saved.reset()
    def _on_auth_failed(self) -> None:
        self._record_error("broker rejected credentials")
        rejected = self._last_token
        if self._auth_reject_streak or (rejected is not None and rejected == self._auth_forced_token):
            # The token refreshed for the last refusal was refused too: refreshing again
            # will not help, so stop hitting the token endpoint and retry slowly.
            self._auth_reject_streak += 1
            cur = getattr(self.client, "backoff", None)
            if self._auth_saved_backoff is None and cur is not None:
                self._auth_saved_backoff = cur
                start_s = min(float(getattr(cur, "max_s", 60.0) or 60.0), _AUTH_REJECT_BACKOFF_CAP_S)
                self.client.backoff = Backoff(
                    start_s, _AUTH_REJECT_BACKOFF_CAP_S, jitter="spread",
                    spread=_AUTH_REJECT_BACKOFF_SPREAD,
                    rng=getattr(cur, "rng", None) or random.random,
                )
            return
        self._force_refresh = True
        if not self._auth_retried_once:
            self._auth_retried_once = True
            backoff = getattr(self.client, "backoff", None)
            reset = getattr(backoff, "reset", None)
            if callable(reset):
                reset()
    def _sync_native_prop_diff(self) -> None:
        sess = getattr(self.client, "session", None)
        setter = getattr(sess, "set_prop_diff", None)
        if not callable(setter):
            return
        eligible = [
            did
            for did in self._known_dids
            if did not in self._excluded
            and (model := self._device_models.get(did))
            and not is_presence_model(model)
        ]
        mode = "off" if _LOG.isEnabledFor(logging.DEBUG) else "cloud_mqtt"
        setter(mode, eligible_dids=eligible, excluded_dids=self._excluded)
    def _apply_suback_results(
        self,
        did_list: Iterable[str],
        sent_topics: Iterable[str],
        codes: Any,
    ) -> set[str]:
        sent_list = list(sent_topics)
        refused: set[str] = set()
        if codes is None:
            self._confirmed_topics.update(sent_list)
        elif isinstance(codes, (list, tuple)):
            for idx, topic in enumerate(sent_list):
                code = codes[idx] if idx < len(codes) else None
                if isinstance(code, int) and not isinstance(code, bool) and 0 <= code < 0x80:
                    self._confirmed_topics.add(topic)
                else:
                    refused.add(topic)
        else:
            refused.update(sent_list)
        if refused:
            self._confirmed_topics.difference_update(refused)
            self._drop_client_subs(list(refused))

        ref_map = getattr(self, "_refused_topics", None)
        retry_map = getattr(self, "_refused_retry_at", None)
        now = time.monotonic()
        for did in did_list:
            if did not in self._known_dids or did in self._excluded:
                self._watched.discard(did)
                continue
            d_topics = device_topics(did)
            d_refused = [t for t in d_topics if t in refused]
            if d_refused:
                self._watched.discard(did)
                self._record_refused(did, d_refused)
                if isinstance(retry_map, dict) and (did in retry_map or len(retry_map) < 4096):
                    retry_map[did] = now + _REFUSED_RETRY_S
            elif all(t in self._confirmed_topics for t in d_topics):
                if ref_map is not None:
                    ref_map.pop(did, None)
                if isinstance(retry_map, dict):
                    retry_map.pop(did, None)
                self._watched.add(did)
            else:
                self._watched.discard(did)
        return refused
    def _clear_push_state(self, did: str, *, clear_native: bool = True) -> None:
        self._pushed_dids.discard(did)
        keys = self._pushed_keys.pop(did, None)
        inv_dev = getattr(self._prop_diff, "invalidate_device", None)
        if callable(inv_dev):
            inv_dev(did)
        elif keys:
            for siid, piid in keys:
                self._prop_diff.invalidate_key(did, siid, piid)
        sess = getattr(self.client, "session", None)
        if keys:
            inv = getattr(sess, "invalidate_prop", None)
            if callable(inv):
                for siid, piid in keys:
                    inv(did, siid, piid)
        clear_fn: Any = getattr(sess, "clear_prop_diff", None)
        if clear_native and callable(clear_fn):
            clear_fn()
    def _topics_to_release(self, did: str) -> list[str]:
        d_topics = device_topics(did)
        if did in self._watched:
            return d_topics
        subs = getattr(self.client, "_subs", None)
        sub_map = subs if isinstance(subs, dict) else ()
        return [t for t in d_topics if t in self._confirmed_topics or t in sub_map]
    def _bump_intent(self, did: str) -> int:
        ver = self._intent_ver.get(did, 0) + 1
        self._intent_ver[did] = ver
        return ver
    def _on_connect(self) -> None:
        self._auth_paused = False
        self._auth_retried_once = False
        self._end_auth_reject_streak()
        ref_map = getattr(self, "_refused_topics", None)
        if ref_map is not None:
            ref_map.clear()
        now_mono = time.monotonic()
        retry_map = getattr(self, "_refused_retry_at", None)
        if isinstance(retry_map, dict):
            for rd, ts in list(retry_map.items()):
                if ts <= now_mono:
                    retry_map.pop(rd, None)
        self._confirmed_topics.clear()
        restore_res = getattr(self.client, "last_restore_results", None)
        if isinstance(restore_res, dict):
            with contextlib.suppress(Exception):
                self.client.last_restore_results = None
            self._watched.clear()
            self._apply_suback_results(
                self._known_dids - self._excluded,
                restore_res.keys(),
                list(restore_res.values()),
            )
        else:
            subs = getattr(self.client, "_subs", None)
            if isinstance(subs, dict):
                for did in list(self._known_dids - self._excluded):
                    d_topics = device_topics(did)
                    if all(t in subs for t in d_topics):
                        self._confirmed_topics.update(d_topics)
                        self._watched.add(did)
                    else:
                        self._watched.discard(did)
        ref_dids = ref_map if isinstance(ref_map, dict) else {}
        missing_dids = [
            did
            for did in sorted(self._known_dids - self._excluded)
            if did not in self._watched
            and did not in ref_dids
            and did not in self._pending_watch
            and now_mono >= self._refused_retry_at.get(did, 0.0)
            and any(t not in self._confirmed_topics for t in device_topics(did))
        ]
        if missing_dids:
            self._schedule_watch(
                missing_dids,
                expected_versions={d: self._intent_ver.get(d, 0) for d in missing_dids},
            )
        self._sync_native_prop_diff()
        record_connected(self.health, state="connected")
    def is_device_confirmed_online(self, did: str) -> bool:
        """Return True while connected and *did* had live MQTT push/online within TTL."""
        if not self.health.connected:
            return False
        ts = self._confirmed_online_dids.get(did)
        return ts is not None and (time.monotonic() - ts) < _CONFIRMED_ONLINE_TTL_S
    def is_device_offline_authoritative(self, did: str) -> bool:
        """Return True only when connected and the broker explicitly reported *did* offline."""
        return bool(self.health.connected) and did in self._explicit_offline_dids
    def _note_live_traffic(self, did: str) -> None:
        if not did or did in self._excluded:
            return
        was_confirmed = self.is_device_confirmed_online(did)
        if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
            self._confirmed_online_dids.clear()
        self._confirmed_online_dids[did] = time.monotonic()
        is_stateless = did.startswith(("blt.", "proxy."))
        if (
            did in self._explicit_offline_dids
            or did in self._disconnect_offline_dids
            or (is_stateless and (not was_confirmed or did not in self._online_dids))
        ):
            self._explicit_offline_dids.discard(did)
            self._disconnect_offline_dids.discard(did)
            self._online_dids.add(did)
            self.bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, True, self.kind, origin=self))
    def _mark_all_offline(self) -> None:
        self._confirmed_online_dids.clear()
        if not self._online_dids:
            return
        dids = list(self._online_dids)
        self._online_dids.clear()
        self._disconnect_offline_dids.update(dids)
        for did in dids:
            self.bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, False, self.kind, origin=self))
    def _on_disconnect(self, err: BaseException | None) -> None:
        was_connected = bool(self.health.connected)
        self.health.connected = False
        self._confirmed_topics.clear()
        self._pushed_dids.clear()
        self._pushed_keys.clear()
        self._prop_diff.clear()
        self._mark_all_offline()
        sess = getattr(self.client, "session", None)
        clear_fn: Any = getattr(sess, "clear_prop_diff", None)
        if callable(clear_fn):
            clear_fn()
        # The client reconnects on its own with a bounded backoff. Until stop() the path is
        # trying, not idle (unless paused on dead refresh token awaiting reauth).
        self.health.state = "idle" if self._stopped else ("error" if self._auth_paused else "connecting")
        if err is not None:
            if getattr(err, "code", None) == _RC_SESSION_TAKEN_OVER:
                self.client_uuid = secrets.token_hex(16)
                self.client.client_id = f"ha.{self.client_uuid}"
                _LOG.warning(
                    "cloud mqtt session taken over (rc=0x8e); rotated client_id for next reconnect"
                )
            routine_rotation = was_connected and (
                isinstance(err, EOFError) or getattr(err, "code", None) == _RC_SESSION_TAKEN_OVER
            )
            self._record_error(err, count=not routine_rotation)       # type and message: the panel and the log show why
    def _on_bus_prop(self, pv: Any) -> None:
        if isinstance(pv, PropValue) and pv.code == 0 and pv.source is not self.kind:
            self._prop_diff.invalidate_key(pv.key.did, pv.key.siid, pv.key.piid)
            sess = getattr(self.client, "session", None)
            inv = getattr(sess, "invalidate_prop", None)
            if callable(inv):
                inv(pv.key.did, pv.key.siid, pv.key.piid)
    def _on_bus_devices(self, payload: Any) -> None:
        parsed = parse_devices_bus_payload(payload)
        if parsed is None:
            return
        _src, infos = parsed
        src_kind = str(getattr(_src, "value", _src) or "").strip().lower()
        is_cloud_src = src_kind in _CLOUD_DEVICE_SOURCES
        if is_cloud_src:
            self._cloud_scoped = True
        require_known = not is_cloud_src and (
            src_kind in _ALWAYS_LOCAL_DEVICE_SOURCES
            or getattr(self, "_cloud_scoped", False)
            or bool(self._known_dids)
        )
        dids: list[str] = []
        seen: set[str] = set()
        for d in infos:
            did = getattr(d, "did", None)
            if not did or not isinstance(did, str) or not _is_cloud_watchable_did(did):
                continue
            if require_known and did not in self._known_dids:
                continue
            model = getattr(d, "model", None)
            if isinstance(model, str) and model:
                self._device_models[did] = model
            if did not in self._known_dids:
                self._bump_intent(did)
            self._known_dids.add(did)
            self._unwatched_dids.discard(did)
            if time.monotonic() < self._refused_retry_at.get(did, 0.0):
                continue
            if (
                did in seen
                or did in self._excluded
                or did in self._watched
                or did in self._pending_watch
            ):
                continue
            seen.add(did)
            dids.append(did)
        if getattr(self.client, "connected", False):
            self._sync_native_prop_diff()
        if not dids:
            return
        self._schedule_watch(
            dids,
            expected_versions={d: self._intent_ver.get(d, 0) for d in dids},
        )
    def _schedule_watch(
        self,
        dids: list[str],
        *,
        expected_versions: Mapping[str, int] | None = None,
    ) -> None:
        if not dids or self._stopped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        scheduled = tuple(dids)

        def _on_watch_done(t: asyncio.Task[Any]) -> None:
            self._watch_tasks.discard(t)
            self._pending_watch.difference_update(scheduled)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    _LOG.debug("cloud mqtt: background watch failed: %s", exc)

        self._pending_watch.update(scheduled)
        task = loop.create_task(self._watch_impl(dids, expected_versions=expected_versions))
        self._watch_tasks.add(task)
        task.add_done_callback(_on_watch_done)
    # ---- lifecycle ----
    async def start(self) -> None:
        if self._start_task is not None and not self._start_task.done():
            await asyncio.shield(self._start_task)
            return
        self._stopped = False
        self._auth_paused = False
        self._auth_retried_once = False
        if hasattr(self.client, "reconnect"):
            self.client.reconnect = self._want_reconnect
        task = asyncio.create_task(self._start())
        self._start_task = task
        try:
            await task
        except BaseException:
            # Stop any started client (connect/rx/ping tasks and socket) on failed or cancelled start.
            await finish_cleanup(self.stop())
            raise
        finally:
            if self._start_task is task:
                self._start_task = None
    async def _start(self) -> None:
        if self._need_default_ssl and getattr(self.client, "ssl", None) is None:
            if isinstance(self.client, _BaseMqttClient) and can_use_native_mqtt():
                self.client._native_tls = "system"
                self.client._ssl_factory = lambda: asyncio.to_thread(_ssl.create_default_context)
            else:
                self.client.ssl = await asyncio.to_thread(_ssl.create_default_context)
        if self._unsub_devices is None:
            self._unsub_devices = self.bus.subscribe(topics.DEVICES, self._on_bus_devices)
        if self._unsub_prop is None:
            self._unsub_prop = self.bus.subscribe(topics.PROP, self._on_bus_prop)
        initial_watch = list(
            dict.fromkeys((*self._initial_dids, *(d for d in sorted(self._known_dids) if d not in self._excluded)))
        )
        if initial_watch:
            await self.watch(initial_watch)
        self.health.state = "connecting"
        await self.client.start()
        if self.device_source is not None:
            try:
                devs = await self.device_source.list_devices()
            except TransportError as e:
                self.health.last_error = str(e)[:200]
            else:
                for d in devs:
                    did = getattr(d, "did", None)
                    model = getattr(d, "model", None)
                    if isinstance(did, str) and did and isinstance(model, str) and model:
                        self._device_models[did] = model
                await self.watch(d.did for d in devs)
                self._sync_native_prop_diff()
    async def stop(self) -> None:
        self._stopped = True
        self._mark_all_offline()
        if self._unsub_devices is not None:
            self._unsub_devices()
            self._unsub_devices = None
        if self._unsub_prop is not None:
            self._unsub_prop()
            self._unsub_prop = None
        tasks = list(self._watch_tasks)
        self._watch_tasks.clear()
        if self._start_task is not None and self._start_task is not asyncio.current_task():
            tasks.append(self._start_task)
        self._start_task = None
        self._pending_watch.clear()
        self._confirmed_topics.clear()
        self._refused_retry_at.clear()
        self._unwatched_dids.clear()
        self._pushed_dids.clear()
        self._pushed_keys.clear()
        ref_map = getattr(self, "_refused_topics", None)
        if ref_map is not None:
            ref_map.clear()
        counts = getattr(self, "_refused_counts", None)
        if counts is not None:
            counts.clear()
        self._prop_diff.clear()
        sess = getattr(self.client, "session", None)
        clear_fn: Any = getattr(sess, "clear_prop_diff", None)
        if callable(clear_fn):
            clear_fn()
        self.health.connected = False
        self.health.state = "idle"

        async def _teardown() -> None:
            try:
                await cancel_tasks(tasks, exclude_current=False)
            finally:
                with contextlib.suppress(Exception):
                    await self.client.stop()

        await finish_cleanup(_teardown())
    async def set_excluded(self, excluded: Iterable[str]) -> None:
        """Unsubscribe excluded DIDs and re-watch any newly included DIDs."""
        prev_excluded = set(self._excluded)
        self._excluded = normalize_excluded(excluded)
        newly_excluded = self._excluded - prev_excluded
        ref_map = getattr(self, "_refused_topics", None)
        for d in self._excluded:
            if ref_map is not None:
                ref_map.pop(d, None)
            self._refused_retry_at.pop(d, None)
            if d in newly_excluded or d in self._pushed_dids or d in self._pushed_keys:
                self._clear_push_state(d, clear_native=False)
        for d in prev_excluded - self._excluded:
            self._refused_retry_at.pop(d, None)
        if newly_excluded:
            sess = getattr(self.client, "session", None)
            clear_fn: Any = getattr(sess, "clear_prop_diff", None)
            if callable(clear_fn):
                clear_fn()
        async with self._watch_lock:
            topics_to_unsub: list[str] = []
            for d in self._excluded:
                rel = self._topics_to_release(d)
                self._pending_watch.discard(d)
                self._watched.discard(d)
                d_topics = device_topics(d)
                self._confirmed_topics.difference_update(d_topics)
                self._drop_client_subs(d_topics)
                if rel:
                    topics_to_unsub.extend(rel)
            if topics_to_unsub:
                await self._unsubscribe_topics(list(dict.fromkeys(topics_to_unsub)))
            now_mono = time.monotonic()
            add_back = sorted(
                d for d in self._known_dids
                if d not in self._excluded
                and d not in self._watched
                and d not in self._pending_watch
                and now_mono >= self._refused_retry_at.get(d, 0.0)
            )
        if add_back:
            await self.watch(add_back)
        self._sync_native_prop_diff()
    async def _unsubscribe_topics(self, topic_list: list[str]) -> None:
        if not topic_list:
            return
        unsub_many = getattr(self.client, "unsubscribe_many", None)
        if callable(unsub_many) and inspect.iscoroutinefunction(unsub_many):
            try:
                await unsub_many(topic_list)
                return
            except Exception as exc:
                _LOG.debug("cloud mqtt: batch unsubscribe failed (%s)", type(exc).__name__)
        for t in topic_list:
            try:
                await self.client.unsubscribe(t)
            except Exception as exc:
                _LOG.debug("cloud mqtt: unsubscribe failed (%s)", type(exc).__name__)
    def _drop_client_subs(self, topic_list: list[str]) -> None:
        subs = getattr(self.client, "_subs", None)
        if isinstance(subs, dict):
            for t in topic_list:
                subs.pop(t, None)
    async def watch(self, dids: Iterable[str]) -> None:
        raw_dids = [did for did in dids if _is_cloud_watchable_did(did)]
        if raw_dids:
            self._cloud_scoped = True
        expected_versions: dict[str, int] = {}
        for did in dict.fromkeys(raw_dids):
            self._known_dids.add(did)
            self._unwatched_dids.discard(did)
            expected_versions[did] = self._bump_intent(did)
        await self._watch_impl(raw_dids, expected_versions=expected_versions)

    async def sync_cloud_devices(self, devices: Iterable[Any]) -> None:
        """Reconcile watched cloud DIDs against an authoritative non-empty cloud account snapshot."""
        ordered_new: list[str] = []
        new_set: set[str] = set()
        for item in devices:
            if isinstance(item, str):
                did: Any = item
                model: Any = None
            elif isinstance(item, Mapping):
                did = item.get("did")
                model = item.get("model")
            else:
                did = getattr(item, "did", None)
                model = getattr(item, "model", None)
            if not isinstance(did, str) or not _is_cloud_watchable_did(did):
                continue
            if isinstance(model, str) and model:
                self._device_models[did] = model
            if did not in new_set:
                new_set.add(did)
                ordered_new.append(did)
        if not new_set:
            return
        self._cloud_scoped = True
        stale_dids = sorted(self._known_dids - new_set)
        for stale_did in stale_dids:
            await self.unwatch(stale_did)
        for did in ordered_new:
            if did not in self._known_dids:
                self._bump_intent(did)
            self._known_dids.add(did)
            self._unwatched_dids.discard(did)
        if not self._stopped:
            now_mono = time.monotonic()
            to_watch = [
                did
                for did in ordered_new
                if did not in self._excluded
                and did not in self._watched
                and did not in self._pending_watch
                and now_mono >= self._refused_retry_at.get(did, 0.0)
            ]
            if to_watch:
                await self.watch(to_watch)
        self._sync_native_prop_diff()

    async def _watch_impl(
        self,
        raw_dids: list[str],
        *,
        expected_versions: Mapping[str, int] | None = None,
    ) -> None:
        def _is_stale(d: str) -> bool:
            if d not in self._known_dids or d in self._excluded:
                return True
            if expected_versions is not None and self._intent_ver.get(d, 0) != expected_versions.get(d, 0):
                return True
            return False

        try:
            async with self._watch_lock:
                did_list = [
                    did
                    for did in dict.fromkeys(raw_dids)
                    if not _is_stale(did) and did not in self._watched
                ]
                if not did_list:
                    return
                batch_dids: list[str] = []
                new_subs: dict[str, int] = {}
                add_sub = getattr(self.client, "add_subscription", None)
                if callable(add_sub):
                    for did in did_list:
                        batch_dids.append(did)
                        for t in device_topics(did):
                            add_sub(t, qos=1)
                            if t not in self._confirmed_topics:
                                new_subs[t] = 1
                    if batch_dids:
                        if self.client.connected:
                            refused: set[str] = set()
                            if new_subs:
                                try:
                                    codes = await self.client.subscribe_many(new_subs)
                                except Exception as exc:
                                    stale_topics = [
                                        t
                                        for d in batch_dids
                                        if _is_stale(d)
                                        for t in device_topics(d)
                                    ]
                                    if stale_topics:
                                        self._drop_client_subs(stale_topics)
                                    _LOG.debug(
                                        "cloud mqtt: batch subscribe deferred to reconnect (%s)",
                                        type(exc).__name__,
                                    )
                                    codes = None
                                    failed_sub = True
                                else:
                                    failed_sub = False
                                if not failed_sub:
                                    active_batch = [d for d in batch_dids if not _is_stale(d)]
                                    refused = self._apply_suback_results(
                                        active_batch, new_subs.keys(), codes
                                    )
                            else:
                                active_batch = [d for d in batch_dids if not _is_stale(d)]
                                refused = self._apply_suback_results(active_batch, (), [])
                            dropped = [d for d in batch_dids if _is_stale(d)]
                            if dropped:
                                drop_topics: list[str] = []
                                for d in dropped:
                                    self._watched.discard(d)
                                    d_topics = device_topics(d)
                                    self._confirmed_topics.difference_update(d_topics)
                                    self._drop_client_subs(d_topics)
                                    drop_topics.extend(t for t in d_topics if t not in refused)
                                if drop_topics:
                                    await self._unsubscribe_topics(list(dict.fromkeys(drop_topics)))
                        else:
                            self._watched.update(d for d in batch_dids if not _is_stale(d))
                else:
                    ref_map = getattr(self, "_refused_topics", None)
                    for did in did_list:
                        if _is_stale(did):
                            continue
                        d_refused: list[str] = []
                        d_topics = device_topics(did)
                        for t in d_topics:
                            rc = await self.client.subscribe(t, qos=1)
                            is_rc_int = isinstance(rc, int) and not isinstance(rc, bool)
                            if is_rc_int and rc >= 0x80:
                                d_refused.append(t)
                            elif rc is None or (is_rc_int and 0 <= rc < 0x80):
                                self._confirmed_topics.add(t)
                            else:
                                d_refused.append(t)
                        if d_refused:
                            self._watched.discard(did)
                            self._confirmed_topics.difference_update(d_refused)
                            self._drop_client_subs(d_refused)
                            self._record_refused(did, d_refused)
                            if did in self._refused_retry_at or len(self._refused_retry_at) < 4096:
                                self._refused_retry_at[did] = time.monotonic() + _REFUSED_RETRY_S
                        elif not _is_stale(did):
                            if ref_map is not None:
                                ref_map.pop(did, None)
                            self._refused_retry_at.pop(did, None)
                            self._watched.add(did)
                        else:
                            self._watched.discard(did)
                            self._confirmed_topics.difference_update(d_topics)
                            self._drop_client_subs(d_topics)
                            await self._unsubscribe_topics(d_topics)
        finally:
            self._pending_watch.difference_update(raw_dids)
        self._sync_native_prop_diff()
    async def unwatch(self, did: str) -> None:
        self._bump_intent(did)
        self._known_dids.discard(did)
        self._pending_watch.discard(did)
        self._refused_retry_at.pop(did, None)
        self._online_dids.discard(did)
        self._explicit_offline_dids.discard(did)
        self._disconnect_offline_dids.discard(did)
        self._confirmed_online_dids.pop(did, None)
        self._device_models.pop(did, None)
        if did not in self._unwatched_dids and len(self._unwatched_dids) >= _MAX_UNWATCHED_DIDS:
            self._unwatched_dids.discard(next(iter(self._unwatched_dids)))
        self._unwatched_dids.add(did)
        ref_map = getattr(self, "_refused_topics", None)
        if ref_map is not None:
            ref_map.pop(did, None)
        self._clear_push_state(did)
        self._sync_native_prop_diff()
        async with self._watch_lock:
            rel = self._topics_to_release(did)
            self._watched.discard(did)
            d_topics = device_topics(did)
            self._confirmed_topics.difference_update(d_topics)
            self._drop_client_subs(d_topics)
            if rel:
                await self._unsubscribe_topics(rel)
    @property
    def watched(self) -> frozenset[str]:
        return frozenset(self._watched)
    # ---- push decode ----
    @staticmethod
    def _parse_int(v: Any) -> int:
        out = coerce_int(v)
        if out is None:
            raise ValueError("invalid int")
        return out
    def _on_message(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        if not topic.startswith("device/"):
            return
        parts = topic.split("/")
        if len(parts) < 3:
            return
        kind = parts[2]
        if kind == "up":
            if len(parts) < 4 or parts[3] not in ("properties_changed", "event_occured"):
                return
        elif kind != "state":
            return
        did = parts[1]
        if did in self._excluded or did in self._unwatched_dids:
            return
        try:
            msg = loads(payload) if payload else {}
        except ValueError:
            _LOG.debug("cloud mqtt: undecodable payload on %s", topic)
            return
        if kind == "state":
            if not isinstance(msg, dict):
                return
            self._state(did, msg)
            return
        params = msg.get("params", msg) if isinstance(msg, dict) else msg
        try:
            if kind == "up" and parts[3] == "properties_changed":
                siid = self._parse_int(parts[4]) if len(parts) >= 5 else None
                piid = self._parse_int(parts[5]) if len(parts) >= 6 else None
                self._prop(did, siid, piid, params)
            elif kind == "up":
                siid = self._parse_int(parts[4]) if len(parts) >= 5 else None
                eiid = self._parse_int(parts[5]) if len(parts) >= 6 else None
                self._event(did, siid, eiid, params)
        except (TypeError, ValueError, KeyError, OverflowError):   # OverflowError: ids of Infinity
            _LOG.debug("cloud mqtt: bad message on %s", topic)
    def _resolve_item_target(
        self, did: str, siid: int | None, iid: int | None, iid_key: str, item: dict[str, Any]
    ) -> tuple[str, int, int] | None:
        raw_did = item.get("did")
        if raw_did is None or raw_did == "":
            item_did = did
        elif isinstance(raw_did, (bool, list, dict)):
            return None
        else:
            item_did = str(raw_did)
        if item_did in self._excluded or item_did in self._unwatched_dids:
            return None
        raw_siid = item.get("siid")
        raw_iid = item.get(iid_key)
        return (
            item_did,
            self._parse_int(siid if raw_siid is None else raw_siid),
            self._parse_int(iid if raw_iid is None else raw_iid),
        )
    def _record_pushed(self, did: str, siid: int, piid: int) -> None:
        self._pushed_dids.add(did)
        keys = self._pushed_keys.get(did)
        if keys is None:
            if len(self._pushed_keys) < 8192:
                self._pushed_keys[did] = {(siid, piid)}
        elif len(keys) < 256:
            keys.add((siid, piid))
    def _prop(self, did: str, siid: int | None, piid: int | None, params: Any) -> None:
        if siid is not None and piid is not None and params is not None and not isinstance(params, (dict, list)):
            if did not in self._excluded:
                self._note_live_traffic(did)
                self._record_pushed(did, siid, piid)
                if not should_emit_prop(
                    self._prop_diff,
                    did,
                    siid,
                    piid,
                    params,
                    model=self._device_models.get(did),
                    allow_none=False,
                ):
                    if _LOG.isEnabledFor(logging.DEBUG):
                        _LOG.debug("cloud mqtt prop dedup %s %d:%d=%r", did, siid, piid, params)
                    return
                if _LOG.isEnabledFor(logging.DEBUG):
                    _LOG.debug("cloud mqtt prop %s %d:%d=%r", did, siid, piid, params)
                self.bus.publish(topics.PROP, PropValue(PropKey(did, siid, piid), params, source=self.kind))
            return
        items = params if isinstance(params, list) else (params,)
        for item in items:
            if not isinstance(item, dict) or "value" not in item:
                continue
            try:
                target = self._resolve_item_target(did, siid, piid, "piid", item)
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            if target is None:
                continue
            item_did, item_siid, item_piid = target
            self._note_live_traffic(item_did)
            self._record_pushed(item_did, item_siid, item_piid)
            val = item["value"]
            if not should_emit_prop(
                self._prop_diff,
                item_did,
                item_siid,
                item_piid,
                val,
                model=self._device_models.get(item_did),
                allow_none=True,
            ):
                if _LOG.isEnabledFor(logging.DEBUG):
                    _LOG.debug("cloud mqtt prop dedup %s %d:%d=%r", item_did, item_siid, item_piid, val)
                continue
            if _LOG.isEnabledFor(logging.DEBUG):
                _LOG.debug("cloud mqtt prop %s %d:%d=%r", item_did, item_siid, item_piid, val)
            self.bus.publish(topics.PROP, PropValue(
                PropKey(item_did, item_siid, item_piid),
                val, source=self.kind))
    def _event(self, did: str, siid: int | None, eiid: int | None, params: Any) -> None:
        items = params if isinstance(params, list) else (params,)
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                target = self._resolve_item_target(did, siid, eiid, "eiid", item)
            except (TypeError, ValueError, KeyError, OverflowError):
                continue
            if target is None:
                continue
            ev_did, ev_siid, ev_eiid = target
            args = item.get("arguments", item.get("args", []))
            self._note_live_traffic(ev_did)
            self._pushed_dids.add(ev_did)
            self.bus.publish(topics.EVENT, Event(
                did=ev_did, siid=ev_siid, eiid=ev_eiid,
                args=[a for a in args if isinstance(a, dict)] if isinstance(args, list) else [],
                source=self.kind))
    def _state(self, did: str, msg: dict[str, Any]) -> None:
        ev = str(msg.get("event", "")).lower()
        if ev in ("online", "offline"):
            online = ev == "online"
            if online:
                self._explicit_offline_dids.discard(did)
                self._disconnect_offline_dids.discard(did)
                self._online_dids.add(did)
                if len(self._confirmed_online_dids) >= 8192 and did not in self._confirmed_online_dids:
                    self._confirmed_online_dids.clear()
                self._confirmed_online_dids[did] = time.monotonic()
            else:
                self._online_dids.discard(did)
                self._disconnect_offline_dids.discard(did)
                self._confirmed_online_dids.pop(did, None)
                self._explicit_offline_dids.add(did)
            self.bus.publish(topics.AVAILABILITY, topics.AvailEvent(did, online, self.kind, origin=self))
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
