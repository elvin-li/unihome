"""XiaoAI speakers talk to UniHome AI: poll chosen speakers' conversation records, answer the
utterances that start with a trigger word, speak the answer on that speaker.

Poll workflow: the speaker hears and transcribes ("小爱同学, 管家 把客厅灯关了"); the cloud keeps
the transcript; the bridge reads it, stops XiaoAI's own reply, asks UniHome AI, and speaks the answer.

Safety limits (all pinned by tests):

* Off by default. Nothing runs, and no task or timer exists, unless the bridge is enabled AND at
  least one speaker is opted in. Turning the last speaker off ends the loop.
* At most :data:`MAX_SPEAKERS` speakers. One request per opted-in speaker per round; a round is
  at least ``interval_s`` (clamped to :data:`MIN_INTERVAL_S`..:data:`MAX_INTERVAL_S`) and at least
  :data:`PER_SPEAKER_S` per speaker, so the rate is bounded whatever the settings say.
* A failing speaker backs off exponentially (to :data:`MAX_BACKOFF_S`); a rejected session
  stops all polling for :data:`AUTH_BACKOFF_S`; no usable session means no network at all
  (a local re-check every :data:`NO_SESSION_RETRY_S`).
* Records already in the cloud when a speaker is first polled are never answered.
* One answer per speaker at a time; triggers heard while it answers are dropped. Every AI call
  and every speaker call has a timeout.
* No utterance or answer text is kept in the status, and nothing is logged above debug.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unihome.net.engine import finish_cleanup
from unihome.voice.mina import MAX_TEXT, MinaAuthError, MinaDevice, MinaError, Record

_LOG = logging.getLogger(__name__)

DEFAULT_TRIGGERS: tuple[str, ...] = ("管家",)
DEFAULT_INTERVAL_S = 2.0
MIN_INTERVAL_S = 1.0
MAX_INTERVAL_S = 60.0
PER_SPEAKER_S = 0.5
MAX_SPEAKERS = 8
MAX_TRIGGERS = 5
MAX_TRIGGER_LEN = 8
MAX_BACKOFF_S = 300.0
AUTH_BACKOFF_S = 600.0
NO_SESSION_RETRY_S = 600.0
DEVICE_LIST_TTL_S = 3600.0
DEVICE_LIST_MIN_GAP_S = 600.0
ASK_TIMEOUT_S = 60.0
SPEAK_TIMEOUT_S = 15.0
QUIET_PAUSES_S: tuple[float, ...] = (1.0, 2.5)   # extra pauses while the AI thinks
RECORDS_PER_POLL = 2
_PUNCT = " \t\r\n,，.。!！?？、:：;；~～"

ANSWER_EMPTY = "我在，请说要做什么。"
ANSWER_FAILED = "抱歉，UniHome AI 暂时没有回应。"


class BridgeSettingsError(ValueError):
    """A settings value is out of range; the message says which."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class BridgeSettings:
    enabled: bool = False
    triggers: tuple[str, ...] = DEFAULT_TRIGGERS
    interval_s: float = DEFAULT_INTERVAL_S
    speakers: tuple[str, ...] = ()          # MIoT dids, opted in
    stop_xiaoai: bool = True

    def to_store(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "triggers": list(self.triggers),
                "interval_s": self.interval_s, "speakers": list(self.speakers),
                "stop_xiaoai": self.stop_xiaoai}

    @property
    def active(self) -> bool:
        return self.enabled and bool(self.speakers)


def _did(v: Any) -> str:
    if not isinstance(v, str) or not 0 < len(v.strip()) <= 64:
        raise BridgeSettingsError("speaker ids must be 1..64 characters")
    return v.strip()


def parse_settings(raw: Mapping[str, Any] | None, *, strict: bool = True) -> BridgeSettings:
    """Stored or submitted settings -> :class:`BridgeSettings`.

    ``strict`` raises :class:`BridgeSettingsError` on a bad value (panel input); otherwise a bad
    stored value falls back to its default (a hand-edited store never breaks setup)."""
    raw = raw if isinstance(raw, Mapping) else {}
    base = BridgeSettings()

    def field_or_default(name: str, fn: Callable[[Any], Any]) -> Any:
        if name not in raw:
            return getattr(base, name)
        try:
            return fn(raw[name])
        except BridgeSettingsError:
            if strict:
                raise
            return getattr(base, name)

    def as_bool(v: Any) -> bool:
        if not isinstance(v, bool):
            raise BridgeSettingsError("expected true or false")
        return v

    def as_interval(v: Any) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v:
            raise BridgeSettingsError("interval_s must be a number")
        return float(min(max(float(v), MIN_INTERVAL_S), MAX_INTERVAL_S))

    def as_triggers(v: Any) -> tuple[str, ...]:
        if not isinstance(v, (list, tuple)) or not 0 < len(v) <= MAX_TRIGGERS:
            raise BridgeSettingsError(f"triggers: 1..{MAX_TRIGGERS} words")
        out: list[str] = []
        for t in v:
            w = t.strip(_PUNCT) if isinstance(t, str) else ""
            if not 0 < len(w) <= MAX_TRIGGER_LEN:
                raise BridgeSettingsError(f"each trigger word is 1..{MAX_TRIGGER_LEN} characters")
            if w not in out:
                out.append(w)
        return tuple(out)

    def as_speakers(v: Any) -> tuple[str, ...]:
        if not isinstance(v, (list, tuple)):
            raise BridgeSettingsError("speakers must be a list")
        out: list[str] = []
        for d in v:
            d = _did(d)
            if d not in out:
                out.append(d)
        if len(out) > MAX_SPEAKERS:
            raise BridgeSettingsError(f"at most {MAX_SPEAKERS} speakers")
        return tuple(out)

    return BridgeSettings(
        enabled=field_or_default("enabled", as_bool),
        triggers=field_or_default("triggers", as_triggers),
        interval_s=field_or_default("interval_s", as_interval),
        speakers=field_or_default("speakers", as_speakers),
        stop_xiaoai=field_or_default("stop_xiaoai", as_bool),
    )


def match_trigger(query: str, triggers: Iterable[str]) -> str | None:
    """The command after a leading trigger word ("" when only the word was said), else None."""
    q = (query or "").lstrip(_PUNCT)
    for t in sorted(triggers, key=len, reverse=True):
        if t and q.startswith(t):
            return q[len(t):].strip(_PUNCT)[:MAX_TEXT]
    return None


@dataclass(slots=True)
class _Speaker:
    did: str
    last_ms: int | None = None          # newest record time seen; None until the first poll
    fails: int = 0
    next_at: float = 0.0
    answered: int = 0
    dropped: int = 0
    last_heard_ms: int = 0
    task: asyncio.Task | None = None
    errors: dict[str, int] = field(default_factory=dict)


AskFn = Callable[[str, str], Awaitable[str]]
SpeakFn = Callable[[str, MinaDevice, str], Awaitable[None]]


class XiaoAiBridge:
    """The poll loop. ``client`` is a :class:`unihome.voice.mina.MinaClient` (or a fake with
    ``available``, ``device_list``, ``conversations``, ``pause``, ``tts``).

    * ``ask(text, did)`` -> answer text (UniHome AI).
    * ``speak(did, mina_device, text)`` speaks on the speaker; default is Mina text-to-speech.
    """

    def __init__(self, client: Any, *, ask: AskFn, speak: SpeakFn | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
        self.client = client
        self._ask = ask
        self._speak = speak
        self._clock = clock
        self._sleep = sleep
        self.settings = BridgeSettings()
        self._speakers: dict[str, _Speaker] = {}
        self._devices: dict[str, MinaDevice] = {}
        self._devices_at: float | None = None
        self._loop_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self.state = "off"
        self.requests = 0
        self.last_error = ""
        self._stopped = False
        self._auth_ok = False

    def __repr__(self) -> str:
        return f"XiaoAiBridge(state={self.state!r}, speakers={len(self.settings.speakers)})"

    # ------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    def configure(self, settings: BridgeSettings) -> None:
        """Apply settings: start the loop when active, end it when not. Never does I/O itself."""
        self.settings = settings
        wanted = set(settings.speakers)
        for did in list(self._speakers):
            if did not in wanted:
                sp = self._speakers.pop(did)
                if sp.task is not None:
                    sp.task.cancel()
        for did in settings.speakers:
            self._speakers.setdefault(did, _Speaker(did))
        if not settings.active or self._stopped:
            if self._loop_task is not None:
                self._loop_task.cancel()
                self._loop_task = None
            for sp in self._speakers.values():
                if sp.task is not None:
                    sp.task.cancel()
                    sp.task = None
            self.state = "off"
            return
        if not self.running:
            self._loop_task = asyncio.get_running_loop().create_task(self._run())
        self._wake.set()

    async def async_stop(self) -> None:
        self._stopped = True
        tasks = [t for t in (self._loop_task, *(s.task for s in self._speakers.values()))
                 if t is not None]
        self._loop_task = None
        for s in self._speakers.values():
            s.task = None
        self.state = "off"
        for t in tasks:
            t.cancel()
        if tasks:
            await finish_cleanup(asyncio.gather(*tasks, return_exceptions=True))

    def status(self) -> dict[str, Any]:
        """Counts and states only: no utterance or answer text."""
        return {
            "state": self.state, "running": self.running, "requests": self.requests,
            "last_error": self.last_error, "settings": self.settings.to_store(),
            "speakers": {
                did: {"known": did in self._devices, "fails": s.fails, "answered": s.answered,
                      "dropped": s.dropped, "busy": s.task is not None and not s.task.done(),
                      "last_heard_ms": s.last_heard_ms, "errors": dict(s.errors)}
                for did, s in self._speakers.items()},
        }

    async def speakers(self) -> list[MinaDevice]:
        """The account's XiaoAI speakers (one device-list call; for the panel)."""
        devs = await self.client.device_list()
        self._remember(devs)
        return devs

    # ------------------------------------------------------------ loop
    def _remember(self, devs: Iterable[MinaDevice]) -> None:
        self._devices = {d.miot_did: d for d in devs if d.miot_did}
        self._devices_at = self._clock()

    async def _nap(self, seconds: float) -> None:
        """Sleep, but wake early on a settings change."""
        self._wake.clear()
        delay = max(0.0, seconds)
        if self._sleep is asyncio.sleep:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(delay):
                    await self._wake.wait()
            return
        sleeper = asyncio.ensure_future(self._sleep(delay))
        waker = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({sleeper, waker}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for f in (sleeper, waker):
                f.cancel()
            await asyncio.gather(sleeper, waker, return_exceptions=True)

    def _round_s(self) -> float:
        n = len(self.settings.speakers)
        return max(self.settings.interval_s, PER_SPEAKER_S * n, MIN_INTERVAL_S)

    async def _run(self) -> None:
        try:
            while self.settings.active and not self._stopped:
                delay = await self._round()
                await self._nap(delay)
        except asyncio.CancelledError:
            raise
        except Exception as e:      # pragma: no cover - a bug must not kill HA's loop silently
            self.state = "error"
            self.last_error = type(e).__name__
            _LOG.debug("xiaoai bridge loop failed: %s", type(e).__name__)

    async def _round(self) -> float:
        """One round over the opted-in speakers; returns the delay before the next round."""
        try:
            if not await self.client.available():
                self.state = "no_session"
                return NO_SESSION_RETRY_S
        except Exception as e:
            self.last_error = type(e).__name__
            self.state = "no_session"
            return NO_SESSION_RETRY_S
        try:
            await self._ensure_devices()
        except MinaAuthError as e:
            return self._auth_failed(e)
        except MinaError as e:
            self.last_error = type(e).__name__
            self.state = "backoff"
            return min(MAX_BACKOFF_S, max(self._round_s() * 4, 30.0))
        self.state = "polling"
        now = self._clock()
        targets: list[tuple[_Speaker, MinaDevice]] = []
        for did in self.settings.speakers:
            sp = self._speakers.get(did)
            dev = self._devices.get(did)
            if sp is None or dev is None or now < sp.next_at:
                continue
            targets.append((sp, dev))
        if targets:
            sem = asyncio.Semaphore(4)
            auth_failed = False

            async def _poll_one(
                sp: _Speaker, dev: MinaDevice
            ) -> tuple[_Speaker, MinaDevice, list[Record] | BaseException]:
                nonlocal auth_failed
                async with sem:
                    if auth_failed or self._stopped:
                        return sp, dev, []
                    self.requests += 1
                    try:
                        recs = await self.client.conversations(dev, limit=RECORDS_PER_POLL)
                        self._auth_ok = True
                        return sp, dev, recs
                    except MinaAuthError as exc:
                        auth_failed = True
                        return sp, dev, exc
                    except Exception as exc:
                        return sp, dev, exc

            results: list[tuple[_Speaker, MinaDevice, list[Record] | BaseException]] = []
            rest_targets = targets
            if not self._auth_ok:
                first_res = await _poll_one(*targets[0])
                results.append(first_res)
                if isinstance(first_res[2], MinaAuthError):
                    return self._auth_failed(first_res[2])
                rest_targets = targets[1:]
            if rest_targets:
                results.extend(await asyncio.gather(*(_poll_one(sp, dev) for sp, dev in rest_targets)))
            auth_err: MinaAuthError | None = None
            for sp, dev, res in results:
                if isinstance(res, MinaAuthError):
                    if auth_err is None:
                        auth_err = res
                    continue
                if isinstance(res, Exception):
                    err_name = type(res).__name__
                    sp.fails += 1
                    sp.errors[err_name] = sp.errors.get(err_name, 0) + 1
                    backoff = min(MAX_BACKOFF_S, self._round_s() * (2 ** min(sp.fails, 16)))
                    sp.next_at = self._clock() + backoff
                    self.last_error = err_name
                    if not isinstance(res, MinaError):
                        _LOG.debug("xiaoai speaker poll error (%s): %s", sp.did, err_name)
                    continue
                if isinstance(res, BaseException):
                    raise res
                sp.fails = 0
                sp.next_at = 0.0
                if res or not auth_failed:
                    self._on_records(sp, dev, res)
            if auth_err is not None:
                return self._auth_failed(auth_err)
        return self._round_s()

    def _auth_failed(self, e: BaseException) -> float:
        self._auth_ok = False
        self.state = "auth_failed"
        self.last_error = type(e).__name__
        return AUTH_BACKOFF_S

    async def _ensure_devices(self) -> None:
        now = self._clock()
        missing = any(d not in self._devices for d in self.settings.speakers)
        age = None if self._devices_at is None else now - self._devices_at
        if age is None or age >= DEVICE_LIST_TTL_S or (missing and age >= DEVICE_LIST_MIN_GAP_S):
            self.requests += 1
            self._remember(await self.client.device_list())

    def _on_records(self, sp: _Speaker, dev: MinaDevice, recs: list[Record]) -> None:
        newest = max((r.time_ms for r in recs), default=0)
        if sp.last_ms is None:          # first look: everything there is history
            sp.last_ms = newest
            return
        fresh = [r for r in recs if r.time_ms > sp.last_ms]
        sp.last_ms = max(sp.last_ms, newest)
        for r in fresh:
            cmd = match_trigger(r.query, self.settings.triggers)
            if cmd is None:
                continue
            sp.last_heard_ms = r.time_ms
            if sp.task is not None and not sp.task.done():
                sp.dropped += 1
                continue
            sp.task = asyncio.get_running_loop().create_task(self._answer(sp, dev, cmd))

    # ------------------------------------------------------------ one answer
    async def _quiet(self, dev: MinaDevice) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.client.pause(dev), SPEAK_TIMEOUT_S)

    async def _keep_quiet(self, dev: MinaDevice) -> None:
        last = 0.0
        for at in QUIET_PAUSES_S:
            await self._sleep(at - last)
            last = at
            await self._quiet(dev)

    async def _answer(self, sp: _Speaker, dev: MinaDevice, cmd: str) -> None:
        quiet: asyncio.Task | None = None
        try:
            if self.settings.stop_xiaoai:
                await self._quiet(dev)
                quiet = asyncio.get_running_loop().create_task(self._keep_quiet(dev))
            if not cmd:
                answer = ANSWER_EMPTY
            else:
                try:
                    answer = str(await asyncio.wait_for(self._ask(cmd, sp.did), ASK_TIMEOUT_S)
                                 or "").strip() or ANSWER_FAILED
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    key = "ask_" + type(e).__name__
                    sp.errors[key] = sp.errors.get(key, 0) + 1
                    answer = ANSWER_FAILED
            if quiet is not None:
                quiet.cancel()
                await asyncio.gather(quiet, return_exceptions=True)
                quiet = None
                await self._quiet(dev)
            await asyncio.wait_for(self._say(sp.did, dev, answer[:MAX_TEXT]), SPEAK_TIMEOUT_S)
            sp.answered += 1
        except asyncio.CancelledError:
            raise
        except Exception as e:
            key = "speak_" + type(e).__name__
            sp.errors[key] = sp.errors.get(key, 0) + 1
            _LOG.debug("xiaoai answer failed: %s", type(e).__name__)
        finally:
            if quiet is not None:
                quiet.cancel()
                with contextlib.suppress(BaseException):
                    await asyncio.gather(quiet, return_exceptions=True)

    async def _say(self, did: str, dev: MinaDevice, text: str) -> None:
        if self._speak is not None:
            await self._speak(did, dev, text)
            return
        if not await self.client.tts(dev, text):
            raise MinaError("speaker refused the text")


__all__ = [
    "ANSWER_EMPTY",
    "ANSWER_FAILED",
    "DEFAULT_TRIGGERS",
    "MAX_SPEAKERS",
    "BridgeSettings",
    "BridgeSettingsError",
    "XiaoAiBridge",
    "match_trigger",
    "parse_settings",
]
