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

import inspect
import logging
from collections.abc import Mapping
from typing import Any

from ._util import accepts_kw

from unihome.voice.mina import (
    ACCOUNT_BASE,
    API_BASE,
    PROFILE_BASE,
    AccountSession,
    MinaClient,
    MinaDevice,
    PassTokenExchange,
)
from unihome.voice.xiaoai_bridge import (
    BridgeSettings,
    BridgeSettingsError,
    XiaoAiBridge,
    parse_settings,
)

from .const import DOMAIN

_LOG = logging.getLogger(__name__)

STORE_KEY = "unihome.xiaoai_bridge"
STORE_VERSION = 1
_MANAGERS = "xiaoai_managers"
ANSWER_NOT_READY = "UniHome AI 还没有准备好。"


class XiaoAiSettingsError(BridgeSettingsError):
    pass


def _cookie_pass_token(api: Any) -> tuple[str, str] | None:
    """(userId, passToken) left in the legacy login's own HTTP session after a QR/password
    login, if any. Read only; nothing is copied anywhere else."""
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

    async def source() -> AccountSession | None:
        acc = getattr(rt, "account", None)
        if acc is None:
            return None
        tok: Mapping[str, Any] | None = None
        store = getattr(acc, "token_store", None)
        if store is not None:
            try:
                tok = await store.load()
            except Exception:
                tok = None
        tok = tok if isinstance(tok, Mapping) else {}
        uid = str(tok.get("user_id") or "")
        pt = tok.get("pass_token")
        if isinstance(pt, str) and pt and uid:
            return AccountSession(user_id=uid, pass_token=pt)
        found = _cookie_pass_token(getattr(acc, "api", None))
        if found is not None:
            cuid, cpt = found
            if cuid or uid:
                return AccountSession(user_id=cuid or uid, pass_token=cpt)
        return None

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
                    if accepts_kw(create_session, "cookie_jar"):
                        created = create_session(self._hass, cookie_jar=aiohttp.DummyCookieJar())
                    else:
                        created = create_session(self._hass)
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
            close = getattr(self._session, "close", None)
            if callable(close):
                res = close()
                if inspect.isawaitable(res):
                    await res


class XiaoAiManager:
    def __init__(self, hass: Any, rt: Any, *, store: Any = None, session: Any = None,
                 endpoints: Mapping[str, str] | None = None, **bridge_kw: Any) -> None:
        self.hass = hass
        self.rt = rt
        if store is None:
            from homeassistant.helpers.storage import Store

            try:
                store = Store(hass, STORE_VERSION, STORE_KEY, private=True)
            except TypeError:
                store = Store(hass, STORE_VERSION, STORE_KEY)
        self._store = store
        if session is not None:
            self._own_session = False
            self._session = session
        else:
            self._own_session = True
            self._session = _LazyMinaSession(hass)
        ep = dict(endpoints or {})
        tokens = PassTokenExchange(self._session, account_session_source(rt),
                                   account_base=ep.get("account_base", ACCOUNT_BASE))
        self.client = MinaClient(self._session, tokens, api_base=ep.get("api_base", API_BASE),
                                 profile_base=ep.get("profile_base", PROFILE_BASE))
        self.bridge = XiaoAiBridge(self.client, ask=self._ask, speak=self._speak, **bridge_kw)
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
        self._loaded = True
        try:
            raw = await self._store.async_load()
        except Exception:
            raw = None
        self.bridge.configure(parse_settings(raw, strict=False))

    async def async_stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self.bridge.async_stop()
        finally:
            if self._own_session and self._session is not None and not getattr(self._session, "closed", False):
                close = getattr(self._session, "close", None)
                if callable(close):
                    res = close()
                    if inspect.isawaitable(res):
                        await res

    async def _save(self, s: BridgeSettings) -> None:
        await self._store.async_save(s.to_store())
        self.bridge.configure(s)

    async def async_set(self, changes: Mapping[str, Any]) -> BridgeSettings:
        """Change bridge-wide settings (``enabled``, ``triggers``, ``interval_s``,
        ``stop_xiaoai``). Speakers are changed with :meth:`async_set_speaker`."""
        await self.async_load()
        allowed = {"enabled", "triggers", "interval_s", "stop_xiaoai"}
        extra = set(changes) - allowed
        if extra:
            raise XiaoAiSettingsError(f"unknown setting {sorted(extra)[0]}")
        s = parse_settings({**self.settings.to_store(), **dict(changes)}, strict=True)
        await self._save(s)
        return s

    async def async_set_speaker(self, did: str, enabled: bool) -> BridgeSettings:
        await self.async_load()
        cur = [d for d in self.settings.speakers if d != did]
        if enabled:
            known = {d.miot_did for d in await self.bridge.speakers()}
            if did not in known:
                raise XiaoAiSettingsError("this speaker is not in the cloud account")
            cur.append(did)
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

    # -------------------------------------------------------- bridge callbacks
    async def _ask(self, text: str, did: str) -> str:
        ai = getattr(self.rt, "ai", None)
        if ai is None:
            return ANSWER_NOT_READY
        out = await ai.command(text, lang="zh", source="xiaoai")
        return str((out or {}).get("answer") or "")

    async def _speak(self, did: str, dev: MinaDevice, text: str) -> None:
        """MIoT play-text on the speaker through the hub; Mina text-to-speech if that fails."""
        hub = getattr(self.rt, "hub", None)
        if hub is not None and did in (getattr(hub, "devices", None) or {}):
            try:
                from .services import speaker_call

                await hub.ensure_spec(did)
                siid, aiid, params = speaker_call(hub.spec_for(did), text, "play", False)
                res = await self.rt.async_action(did, siid, aiid, tuple(params))
                if isinstance(res, dict):
                    rc = res.get("code", 0)
                    if isinstance(rc, bool) or rc != 0:
                        raise RuntimeError(f"play-text rejected: {rc}")
                return
            except Exception as e:
                _LOG.debug("xiaoai: play-text failed (%s), using Mina tts", type(e).__name__)
        if not await self.client.tts(dev, text):
            raise RuntimeError("speaker refused the text")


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
        if managers.get(key) is mgr:
            managers.pop(key, None)
        mgr.bridge.configure(BridgeSettings())          # loop ends at once
        if not mgr._closed:
            hass.async_create_task(mgr.async_stop())

    entry = getattr(rt, "entry", None)
    if entry is not None and callable(getattr(entry, "async_on_unload", None)):
        entry.async_on_unload(_unload)
    return mgr


async def async_attach(hass: Any, rt: Any) -> XiaoAiManager:
    """Setup hook: load the stored settings; the loop starts only if a speaker is opted in."""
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
    managers.pop(key, None)
    mgr.bridge.configure(BridgeSettings())
    await mgr.async_stop()


__all__ = ["STORE_KEY", "XiaoAiManager", "XiaoAiSettingsError", "account_session_source",
           "async_attach", "async_detach", "get_manager"]
