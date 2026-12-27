# ruff: noqa: E402
"""HA glue for the XiaoAI bridge (core in ``unihome/voice``): 小爱 speakers talk to UniHome AI.

* Off by default; settings live in their own private store (``unihome.xiaoai_bridge``), not in
  the entry options, so changing them never rebuilds the stack.
* The XiaoAI session comes from the cloud login UniHome already has: the ``passToken`` of that
  login mints the ``micoapi`` token. There is no second login and no password prompt. A login
  without a ``passToken`` (OAuth-only) leaves the bridge in ``no_session`` and makes no requests.
* Answers come from UniHome AI (``rt.ai.command``, source ``xiaoai``), so the same allow list and
  confirm rules apply as for Assist. They are spoken with the speaker's own MIoT ``play-text``
  action through the hub; Mina text-to-speech is the fallback.
* Nothing is logged above debug; no token, utterance or answer is stored or logged.

:func:`async_attach` is the setup hook (loads the store and starts the loop only when a speaker
is opted in); :func:`get_manager` creates the manager on first use from the panel.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .. import _util
from ..const import DOMAIN

if TYPE_CHECKING:
    from unihome.voice.mina import AccountSession, MinaDevice, Record
    from unihome.voice.xiaoai_bridge import BridgeSettings

    class XiaoAiSettingsError(Exception):
        pass

_LOG = logging.getLogger(__name__)

STORE_KEY = "unihome.xiaoai_bridge"
STORE_VERSION = 1
_MANAGERS = "xiaoai_managers"
ANSWER_NOT_READY = "UniHome AI 还没有准备好。"
TTS_DEDUP_WINDOW_S = 5.0
MINA_TTS_PREFERRED_MODELS: frozenset[str] = frozenset({
    "xiaomi.wifispeaker.oh2p",
    "xiaomi.wifispeaker.oh2",
    "xiaomi.wifispeaker.l05c",
    "xiaomi.wifispeaker.l05b",
    "xiaomi.wifispeaker.lx04",
    "xiaomi.wifispeaker.lx01",
    "xiaomi.wifispeaker.l06a",
})
MINA_TTS_PREFERRED_HARDWARE: frozenset[str] = frozenset({
    "OH2P",
    "OH2",
    "L05C",
    "L05B",
    "LX04",
    "LX01",
    "L06A",
})
_SESSION_CACHE_TTL_S = 30.0
_MAX_RECORD_DEVICES = 32
_MAX_RECORDS_PER_DEV = 8
_ALLOWED_SETTINGS = frozenset({"enabled", "triggers", "interval_s", "stop_xiaoai"})


def prefers_mina_tts(model: str | None = None, hardware: str | None = None) -> bool:
    """Return True when the speaker model/hardware reliably needs MiNA ubus over MIoT text actions."""
    m = str(model or "").strip().lower()
    hw = str(hardware or "").strip().upper()
    return (bool(m) and m in MINA_TTS_PREFERRED_MODELS) or (bool(hw) and hw in MINA_TTS_PREFERRED_HARDWARE)


def _make_bridge_mina_client_cls() -> type[Any]:
    from unihome.voice.mina import MinaAuthError, MinaClient, MinaError

    class _BridgeMinaClient(MinaClient):
        """MinaClient wrapper preserving last valid conversation records on empty or invalid replies."""

        __slots__ = ("_last_records",)

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._last_records: dict[str, list[Record]] = {}

        async def conversations(self, dev: MinaDevice, *, limit: int = 2) -> list[Record]:
            try:
                recs = await super().conversations(dev, limit=limit)
            except MinaAuthError:
                raise
            except MinaError as err:
                msg = str(err)
                if any(p in msg for p in ("conversation reply", "non-JSON", "unexpected reply")):
                    cached = self._last_records.get(dev.device_id)
                    if cached:
                        return list(cached[-limit:])
                raise
            if recs:
                cap = max(limit, _MAX_RECORDS_PER_DEV)
                did = dev.device_id
                if did in self._last_records:
                    del self._last_records[did]
                elif len(self._last_records) >= _MAX_RECORD_DEVICES:
                    self._last_records.pop(next(iter(self._last_records)))
                self._last_records[did] = list(recs[-cap:])
                return recs
            cached = self._last_records.get(dev.device_id)
            if cached:
                return list(cached[-limit:])
            return list(recs) if recs is not None else []

    globals()["_BridgeMinaClient"] = _BridgeMinaClient
    return _BridgeMinaClient


def _make_settings_error_cls() -> type[Exception]:
    from unihome.voice.xiaoai_bridge import BridgeSettingsError

    class XiaoAiSettingsError(BridgeSettingsError):
        pass

    globals()["XiaoAiSettingsError"] = XiaoAiSettingsError
    return XiaoAiSettingsError


def __getattr__(name: str) -> Any:
    if name == "_BridgeMinaClient":
        return _make_bridge_mina_client_cls()
    if name == "XiaoAiSettingsError":
        return _make_settings_error_cls()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _cookie_pass_token(api: Any) -> tuple[str, str] | None:
    """(userId, passToken) stored in the cookie-based login's HTTP session, if any. Read-only."""
    auth = getattr(api, "auth", None)
    sess = getattr(auth, "_session", None)
    jar = getattr(sess, "cookie_jar", None)
    if jar is None:
        return None
    vals: dict[str, str] = {}
    try:
        for c in jar:
            if c.key in ("passToken", "userId") and c.value:
                vals[c.key] = c.value
    except Exception:
        return None
    if vals.get("passToken"):
        return vals.get("userId", ""), vals["passToken"]
    return None


def account_session_source(rt: Any):
    """An async callable returning the :class:`AccountSession` of the existing cloud login."""
    cached_key: Any = None
    cached_at = -999.0
    cached_val: AccountSession | None = None
    has_cache = False

    async def source() -> AccountSession | None:
        nonlocal cached_key, cached_at, cached_val, has_cache
        from unihome.voice.mina import AccountSession

        acc = getattr(rt, "account", None)
        if acc is None:
            has_cache = False
            return None
        store = getattr(acc, "token_store", None)
        api = getattr(acc, "api", None)
        acc_data = getattr(acc, "data", None)
        state_key = (
            id(acc),
            id(store),
            id(api),
            getattr(acc, "auth_failed", None),
            acc_data.get("user_id") if isinstance(acc_data, Mapping) else None,
            acc_data.get("auth_style") if isinstance(acc_data, Mapping) else None,
        )
        now = time.monotonic()
        if has_cache and state_key == cached_key and 0.0 <= (now - cached_at) < _SESSION_CACHE_TTL_S:
            return cached_val

        tok: Mapping[str, Any] | None = None
        load_ok = True
        if store is not None:
            try:
                tok = await store.load()
            except Exception:
                tok = None
                load_ok = False
        tok = tok if isinstance(tok, Mapping) else {}
        uid = str(tok.get("user_id") or "")
        pt = tok.get("pass_token")
        result: AccountSession | None = None
        if isinstance(pt, str) and pt and uid:
            result = AccountSession(user_id=uid, pass_token=pt)
        else:
            found = _cookie_pass_token(api)
            if found is not None:
                cuid, cpt = found
                if cuid or uid:
                    result = AccountSession(user_id=cuid or uid, pass_token=cpt)
        if load_ok:
            cached_key = state_key
            cached_at = now
            cached_val = result
            has_cache = True
        return result

    def _invalidate() -> None:
        nonlocal has_cache, cached_val
        has_cache = False
        cached_val = None

    source.invalidate = _invalidate  # type: ignore[attr-defined]
    return source


class _LazyMinaSession:
    """Defer creating an aiohttp.ClientSession until the XiaoAI bridge actually hits the network."""

    __slots__ = ("_hass", "_session")

    def __init__(self, hass: Any) -> None:
        self._hass = hass
        self._session: Any = None

    def _ensure(self) -> Any:
        if self._session is None:
            import aiohttp

            created = None
            try:
                from homeassistant.helpers import aiohttp_client

                create_session = getattr(aiohttp_client, "async_create_clientsession", None)
                if callable(create_session) and self._hass is not None:
                    created = create_session(self._hass, cookie_jar=aiohttp.DummyCookieJar())
            except Exception:
                created = None
            self._session = created if created is not None else aiohttp.ClientSession(
                cookie_jar=aiohttp.DummyCookieJar()
            )
        return self._session

    @property
    def closed(self) -> bool:
        return True if self._session is None else bool(getattr(self._session, "closed", False))

    def get(self, *args: Any, **kwargs: Any) -> Any:
        return self._ensure().get(*args, **kwargs)

    def request(self, *args: Any, **kwargs: Any) -> Any:
        return self._ensure().request(*args, **kwargs)

    async def close(self) -> None:
        if self._session is not None and not getattr(self._session, "closed", False):
            await _util.close_obj(self._session)


def _open_store(hass: Any) -> Any:
    data = getattr(hass, "data", None)
    if isinstance(data, Mapping):
        u_data = data.get(DOMAIN)
        if isinstance(u_data, Mapping) and u_data.get("xiaoai_store") is not None:
            return u_data["xiaoai_store"]
    from homeassistant.helpers.storage import Store

    return Store(hass, STORE_VERSION, STORE_KEY, private=True)


from .base import ManagedBridge


class XiaoAiManager(ManagedBridge):
    __slots__ = (
        "hass",
        "rt",
        "_store",
        "_own_session",
        "_session",
        "client",
        "_clock",
        "_tts_dedup_window_s",
        "_last_tts",
        "bridge",
        "_load_lock",
        "_loaded",
        "_closed",
    )

    @property
    def bridge_id(self) -> str:
        return "xiaoai"

    @property
    def is_bridge_running(self) -> bool:
        return bool(self._loaded and not self._closed)

    def __init__(self, hass: Any, rt: Any, *, store: Any = None, session: Any = None,
                 endpoints: Mapping[str, str] | None = None, **bridge_kw: Any) -> None:
        from unihome.voice.mina import ACCOUNT_BASE, API_BASE, PROFILE_BASE, PassTokenExchange
        from unihome.voice.xiaoai_bridge import XiaoAiBridge

        self.hass = hass
        self.rt = rt
        self._store = store if store is not None else _open_store(hass)
        if session is not None:
            self._own_session = False
            self._session = session
        else:
            self._own_session = True
            self._session = _LazyMinaSession(hass)
        ep = dict(endpoints or {})
        tokens = PassTokenExchange(self._session, account_session_source(rt),
                                   account_base=ep.get("account_base", ACCOUNT_BASE))
        client_cls = globals().get("_BridgeMinaClient") or _make_bridge_mina_client_cls()
        self.client = client_cls(self._session, tokens, api_base=ep.get("api_base", API_BASE),
                                 profile_base=ep.get("profile_base", PROFILE_BASE))
        self._clock = bridge_kw.get("clock") or time.monotonic
        self._tts_dedup_window_s = TTS_DEDUP_WINDOW_S
        self._last_tts: dict[str, tuple[int, int, float]] = {}
        self.bridge = XiaoAiBridge(self.client, ask=self._ask, speak=self._speak, **bridge_kw)
        self._load_lock = asyncio.Lock()
        self._loaded = False
        self._closed = False

    def __repr__(self) -> str:
        return f"XiaoAiManager({self.bridge!r})"

    @property
    def settings(self) -> BridgeSettings:
        return self.bridge.settings

    async def async_load(self) -> None:
        if self._loaded:
            return
        async with self._load_lock:
            if self._loaded:
                return
            try:
                raw = await self._store.async_load()
            except Exception:
                raw = None
            from unihome.voice.xiaoai_bridge import parse_settings

            self.bridge.configure(parse_settings(raw, strict=False))
            self._loaded = True

    async def async_stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.bridge.async_stop()
        finally:
            if self._own_session and self._session is not None and not getattr(self._session, "closed", False):
                await _util.close_obj(self._session)

    async def _save(self, s: BridgeSettings) -> None:
        if s == self.settings:
            return
        await self._store.async_save(s.to_store())
        self.bridge.configure(s)

    async def async_set(self, changes: Mapping[str, Any]) -> BridgeSettings:
        """Change bridge-wide settings (``enabled``, ``triggers``, ``interval_s``,
        ``stop_xiaoai``). Speakers are changed with :meth:`async_set_speaker`."""
        from unihome.voice.xiaoai_bridge import parse_settings

        await self.async_load()
        unknown = [k for k in changes if k not in _ALLOWED_SETTINGS]
        if unknown:
            err_cls = globals().get("XiaoAiSettingsError") or _make_settings_error_cls()
            raise err_cls(f"unknown setting {min(unknown)}")
        s = parse_settings({**self.settings.to_store(), **dict(changes)}, strict=True)
        await self._save(s)
        return s

    async def async_set_speaker(self, did: str, enabled: bool) -> BridgeSettings:
        from unihome.voice.xiaoai_bridge import DEVICE_LIST_TTL_S, parse_settings

        await self.async_load()
        in_list = did in self.settings.speakers
        if bool(enabled) == in_list:
            return self.settings
        if enabled:
            devs_cache = getattr(self.bridge, "_devices", None)
            devs_at = getattr(self.bridge, "_devices_at", None)
            clock_fn = getattr(self.bridge, "_clock", self._clock)
            cache_fresh = (
                isinstance(devs_cache, Mapping)
                and did in devs_cache
                and devs_at is not None
                and 0.0 <= (float(clock_fn()) - float(devs_at)) < DEVICE_LIST_TTL_S
            )
            if not cache_fresh:
                known = {d.miot_did for d in await self.bridge.speakers()}
                if did not in known:
                    err_cls = globals().get("XiaoAiSettingsError") or _make_settings_error_cls()
                    raise err_cls("this speaker is not in the cloud account")
            cur = [*self.settings.speakers, did]
        else:
            cur = [d for d in self.settings.speakers if d != did]
        s = parse_settings({**self.settings.to_store(), "speakers": cur}, strict=True)
        await self._save(s)
        return s

    async def async_speakers(self) -> list[dict[str, Any]]:
        await self.async_load()
        opted = set(self.settings.speakers)
        devices = getattr(getattr(self.rt, "hub", None), "devices", None) or {}
        return [{"did": d.miot_did, "name": d.name, "hardware": d.hardware,
                 "in_unihome": d.miot_did in devices, "enabled": d.miot_did in opted}
                for d in await self.bridge.speakers() if d.miot_did]

    async def async_status(self) -> dict[str, Any]:
        await self.async_load()
        st = self.bridge.status()
        try:
            st["session_ok"] = bool(await self.client.available())
        except Exception:
            st["session_ok"] = False
        return st

    # -------------------------------------------------------- direct MiNA TTS
    async def async_find_speaker(self, did: str, *, refresh: bool = True) -> MinaDevice | None:
        """Find a speaker in the MiNA account by its MIoT ``did``."""
        target = str(did or "").strip()
        if not target:
            return None
        for dev in await self.bridge.speakers():
            if dev.miot_did == target:
                return dev
        if refresh:
            devs = await self.client.device_list()
            if hasattr(self.bridge, "_devices") and hasattr(self.bridge, "_devices_at"):
                by_did = {d.miot_did: d for d in devs if getattr(d, "miot_did", "")}
                self.bridge._devices = by_did
                clock_fn = getattr(self.bridge, "_clock", self._clock)
                self.bridge._devices_at = float(clock_fn())
            for dev in devs:
                if dev.miot_did == target:
                    return dev
        return None

    async def async_speak_mina(self, did: str, text: str) -> MinaDevice:
        """Speak ``text`` directly via MiNA ``text_to_speech`` without unmuting the speaker."""
        await self.async_load()
        dev = await self.async_find_speaker(did)
        if dev is None:
            raise RuntimeError(f"speaker {did} not found in MiNA account")
        if not await self.client.tts(dev, text):
            raise RuntimeError("speaker refused MiNA text-to-speech")
        return dev

    async def async_execute_mina(self, did: str, text: str, *, silent: bool = False) -> MinaDevice:
        """Execute ``text`` as a voice command via MiNA ``mibrain/ai_service``."""
        await self.async_load()
        dev = await self.async_find_speaker(did)
        if dev is None:
            raise RuntimeError(f"speaker {did} not found in MiNA account")
        if not await self.client.nlp_execute(dev, text, silent=silent):
            raise RuntimeError("speaker refused MiNA text command")
        return dev

    async def async_set_loop_mina(self, did: str, loop_type: int) -> MinaDevice:
        await self.async_load()
        dev = await self.async_find_speaker(did)
        if dev is None:
            raise RuntimeError(f"speaker {did} not found in MiNA account")
        if not await self.client.set_loop(dev, int(loop_type)):
            raise RuntimeError("speaker refused MiNA player_set_loop")
        return dev

    # -------------------------------------------------------- bridge callbacks
    async def _ask(self, text: str, did: str) -> str:
        ai = getattr(self.rt, "ai", None)
        if ai is None:
            return ANSWER_NOT_READY
        out = await ai.command(text, lang="zh", source="xiaoai")
        return str((out or {}).get("answer") or "")

    async def _speak(self, did: str, dev: MinaDevice, text: str) -> None:
        """MIoT play-text on the speaker through the hub (or MiNA TTS first when preferred)."""
        speaker_key = did or getattr(dev, "miot_did", "") or getattr(dev, "device_id", "")
        norm_text = text.strip()
        tts_sig = hash(norm_text) if norm_text else 0
        tts_len = len(norm_text)
        now = float(self._clock())
        if norm_text and self._tts_dedup_window_s > 0:
            prev = self._last_tts.get(speaker_key)
            if (
                prev is not None
                and prev[0] == tts_sig
                and prev[1] == tts_len
                and 0.0 <= (now - prev[2]) < self._tts_dedup_window_s
            ):
                _LOG.debug("xiaoai: suppressed duplicate tts on %s", speaker_key)
                return
            if len(self._last_tts) > 32:
                for expired_k in [
                    k for k, v in self._last_tts.items() if (now - v[2]) >= self._tts_dedup_window_s
                ]:
                    self._last_tts.pop(expired_k, None)
        hub = getattr(self.rt, "hub", None)
        dev_fn = getattr(hub, "device", None) if hub is not None else None
        if callable(dev_fn) and did:
            info = dev_fn(did)
        else:
            devs = getattr(hub, "devices", None) if hub is not None else None
            info = devs.get(did) if isinstance(devs, Mapping) and did else None
        model = getattr(info, "model", "") if info is not None else ""
        if not prefers_mina_tts(model, getattr(dev, "hardware", "")) and hub is not None and did in (getattr(hub, "devices", None) or {}):
            try:
                from ..services import speaker_call

                await hub.ensure_spec(did)
                siid, aiid, params = speaker_call(hub.spec_for(did), text, "play", False)
                res = await self.rt.async_action(did, siid, aiid, tuple(params))
                if isinstance(res, dict):
                    rc = res.get("code", 0)
                    if isinstance(rc, bool) or rc != 0:
                        raise RuntimeError(f"play-text rejected: {rc}")
                if norm_text:
                    self._last_tts[speaker_key] = (tts_sig, tts_len, now)
                return
            except Exception as e:
                _LOG.debug("xiaoai: play-text failed (%s), using Mina tts", type(e).__name__)
        if not await self.client.tts(dev, text):
            raise RuntimeError("speaker refused the text")
        if norm_text:
            self._last_tts[speaker_key] = (tts_sig, tts_len, now)


def _entry_id(rt: Any) -> str:
    return str(getattr(getattr(rt, "entry", None), "entry_id", "") or DOMAIN)


def get_manager(hass: Any, rt: Any) -> XiaoAiManager:
    """The manager of this runtime, created on first use; stopped when the entry unloads."""
    data = hass.data.setdefault(DOMAIN, {})
    managers: dict[str, XiaoAiManager] = data.setdefault(_MANAGERS, {})
    key = _entry_id(rt)
    mgr = managers.get(key)
    if mgr is not None and mgr.rt is rt and not mgr._closed:
        return mgr
    kw: dict[str, Any] = {}
    if data.get("xiaoai_session") is not None:          # tests: loopback-only session
        kw["session"] = data["xiaoai_session"]
    if isinstance(data.get("xiaoai_endpoints"), Mapping):
        kw["endpoints"] = data["xiaoai_endpoints"]
    if data.get("xiaoai_store") is not None:
        kw["store"] = data["xiaoai_store"]
    mgr = XiaoAiManager(hass, rt, **kw)
    managers[key] = mgr

    def _unload() -> None:
        # plain callback (HA calls it synchronously); the stop itself runs as a task
        from unihome.voice.xiaoai_bridge import BridgeSettings

        if managers.get(key) is mgr:
            managers.pop(key, None)
        mgr.bridge.configure(BridgeSettings())          # loop ends at once
        if not mgr._closed:
            async def _safe_stop() -> None:
                try:
                    await mgr.async_stop()
                except Exception as err:
                    _LOG.warning("xiaoai bridge stop on unload failed: %s", err)

            hass.async_create_task(_safe_stop())

    entry = getattr(rt, "entry", None)
    if entry is not None and callable(getattr(entry, "async_on_unload", None)):
        entry.async_on_unload(_unload)
    return mgr


async def async_attach(hass: Any, rt: Any, *, lazy_when_disabled: bool = False) -> XiaoAiManager | None:
    """Setup hook: load stored settings and start the bridge only when enabled with speakers."""
    data = getattr(hass, "data", None)
    u_data = data.get(DOMAIN) if isinstance(data, Mapping) else None
    managers = u_data.get(_MANAGERS) if isinstance(u_data, Mapping) else None
    key = _entry_id(rt)
    existing = managers.get(key) if isinstance(managers, Mapping) else None
    if existing is not None and existing.rt is rt and not existing._closed:
        await existing.async_load()
        return existing

    if lazy_when_disabled:
        store = _open_store(hass)
        try:
            raw = await store.async_load()
        except Exception:
            raw = None
        if not (isinstance(raw, Mapping) and raw.get("enabled") and raw.get("speakers")):
            return None
        from unihome.voice.xiaoai_bridge import parse_settings

        mgr = get_manager(hass, rt)
        mgr._loaded = True
        mgr.bridge.configure(parse_settings(raw, strict=False))
        return mgr

    mgr = get_manager(hass, rt)
    await mgr.async_load()
    return mgr


async def async_detach(hass: Any, rt: Any) -> None:
    """Stop and unregister any :class:`XiaoAiManager` attached to ``rt``."""
    data = (getattr(hass, "data", None) or {}).get(DOMAIN)
    managers = data.get(_MANAGERS) if isinstance(data, dict) else None
    if not isinstance(managers, dict):
        return
    key = _entry_id(rt)
    mgr = managers.get(key)
    if mgr is None or mgr.rt is not rt:
        return
    from unihome.voice.xiaoai_bridge import BridgeSettings

    managers.pop(key, None)
    mgr.bridge.configure(BridgeSettings())
    await mgr.async_stop()


async def async_speak_via_mina(hass: Any, rt: Any, did: str, text: str) -> MinaDevice:
    """Speak ``text`` on speaker ``did`` via the active MiNA account session."""
    mgr = get_manager(hass, rt)
    return await mgr.async_speak_mina(did, text)


async def async_execute_via_mina(
    hass: Any, rt: Any, did: str, text: str, *, silent: bool = False
) -> MinaDevice:
    """Execute ``text`` as a voice directive on speaker ``did`` via MiNA ``mibrain/ai_service``."""
    mgr = get_manager(hass, rt)
    return await mgr.async_execute_mina(did, text, silent=silent)


async def _can_try_mina(hass: Any, rt: Any) -> bool:
    if hass is None or rt is None:
        return False
    data = getattr(hass, "data", None)
    u_data = data.get(DOMAIN) if isinstance(data, Mapping) else None
    managers = u_data.get(_MANAGERS) if isinstance(u_data, Mapping) else None
    key = _entry_id(rt)
    existing = managers.get(key) if isinstance(managers, Mapping) else None
    has_existing = existing is not None and existing.rt is rt and not existing._closed
    if not has_existing and not (isinstance(u_data, Mapping) and u_data.get("xiaoai_session") is not None):
        acc = await account_session_source(rt)()
        if acc is None:
            return False
    return True


async def async_try_mina_tts(hass: Any, rt: Any, did: str, text: str) -> MinaDevice | None:
    """Best-effort MiNA TTS helper that returns ``None`` if unavailable or unsuccessful."""
    if not await _can_try_mina(hass, rt):
        return None
    try:
        return await async_speak_via_mina(hass, rt, did, text)
    except Exception as e:
        _LOG.debug("xiaoai: MiNA tts failed on %s (%s)", did, type(e).__name__)
        return None


async def async_try_mina_execute(
    hass: Any, rt: Any, did: str, text: str, *, silent: bool = False
) -> MinaDevice | None:
    """Best-effort MiNA NLP directive helper returning ``None`` if unavailable or unsuccessful."""
    if not await _can_try_mina(hass, rt):
        return None
    try:
        return await async_execute_via_mina(hass, rt, did, text, silent=silent)
    except Exception as e:
        _LOG.debug("xiaoai: MiNA nlp_execute failed on %s (%s)", did, type(e).__name__)
        return None


async def async_try_mina_set_loop(hass: Any, rt: Any, did: str, loop_type: int) -> MinaDevice | None:
    """Best-effort MiNA playback loop setter for speakers rejecting MIoT play-loop-mode."""
    if not await _can_try_mina(hass, rt):
        return None
    try:
        return await get_manager(hass, rt).async_set_loop_mina(did, int(loop_type))
    except Exception as e:
        _LOG.debug("xiaoai: MiNA set_loop failed on %s (%s)", did, type(e).__name__)
        return None


__all__ = [
    "MINA_TTS_PREFERRED_HARDWARE",
    "MINA_TTS_PREFERRED_MODELS",
    "STORE_KEY",
    "XiaoAiManager",
    "XiaoAiSettingsError",
    "account_session_source",
    "async_attach",
    "async_detach",
    "async_execute_via_mina",
    "async_speak_via_mina",
    "async_try_mina_execute",
    "async_try_mina_set_loop",
    "async_try_mina_tts",
    "get_manager",
    "prefers_mina_tts",
]
