"""Remote platform: miio IR blasters (learn, store, delete and send IR codes).

Sends commands over local miio LAN first (``miIO.ir_play`` / ``miIO.ir_learn`` / ``miIO.ir_read``),
falling back automatically to the Xiaomi cloud RPC endpoint (``/home/rpc/<did>``) when no local
miio path can reach the hub or a local call fails.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from typing import Any

from homeassistant.components.remote import RemoteEntity, RemoteEntityFeature
from homeassistant.exceptions import HomeAssistantError

from ._platform_helpers import make_platform_setup
from .const import DOMAIN
from .entity import UniHomeEntity

_LOG = logging.getLogger(__name__)

IR_STORE_KEY = "unihome.ir_codes"
IR_STORE_VERSION = 1
DEFAULT_IR_FREQ = 38400
LEARN_POLL_S = 0.5
_DEFAULT_DEVICE = "default"
_MAX_CODE_LEN = 4096


class IrCodeStore:
    """Persistent mapping ``did -> device -> command -> {"code": str, "freq": int}``."""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._data: dict[str, dict[str, dict[str, dict[str, Any]]]] = {}
        self._loaded = False
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        async with self._lock:
            if self._loaded:
                return
            raw = await self._store.async_load()
            if isinstance(raw, dict):
                self._data = raw
            self._loaded = True

    def devices_for(self, did: str) -> dict[str, dict[str, dict[str, Any]]]:
        return self._data.get(did) or {}

    def get(self, did: str, device: str, command: str) -> dict[str, Any] | None:
        return (self._data.get(did) or {}).get(device, {}).get(command)

    async def async_put(
        self,
        did: str,
        device: str,
        command: str,
        code: str,
        freq: int = DEFAULT_IR_FREQ,
        *,
        save: bool = True,
        delay_save: bool = False,
    ) -> bool:
        await self.async_load()
        raw_freq = int(freq)
        entry = {
            "code": str(code)[:_MAX_CODE_LEN],
            "freq": raw_freq if raw_freq > 0 else DEFAULT_IR_FREQ,
        }
        async with self._lock:
            dev_map = self._data.setdefault(did, {}).setdefault(device, {})
            if dev_map.get(command) == entry:
                return False
            dev_map[command] = entry
            if save:
                await self._persist(delay=delay_save)
            return True

    async def _persist(self, *, delay: bool = False) -> None:
        if delay:
            delay_fn = getattr(self._store, "async_delay_save", None)
            if callable(delay_fn):
                delay_fn(lambda: self._data, 1.0)
                return
        await self._store.async_save(self._data)

    async def async_flush(self, *, delay: bool = True) -> None:
        async with self._lock:
            await self._persist(delay=delay)

    async def async_delete(self, did: str, device: str, commands: Iterable[str]) -> int:
        await self.async_load()
        removed = 0
        async with self._lock:
            dev_map = (self._data.get(did) or {}).get(device)
            if not dev_map:
                return 0
            for cmd in commands:
                if cmd in dev_map:
                    del dev_map[cmd]
                    removed += 1
            if not dev_map and did in self._data and device in self._data[did]:
                del self._data[did][device]
            if removed:
                await self._store.async_save(self._data)
        return removed


def _get_ir_store(hass: Any) -> IrCodeStore:
    data = hass.data.setdefault(DOMAIN, {})
    store = data.get("ir_store")
    if isinstance(store, IrCodeStore):
        return store
    if store is None:
        from homeassistant.helpers.storage import Store

        store = Store(hass, IR_STORE_VERSION, IR_STORE_KEY, private=True)
    wrapped = IrCodeStore(store)
    data["ir_store"] = wrapped
    return wrapped


def _extract_learned_code(res: Any) -> tuple[str, int] | None:
    """Parse ``miIO.ir_read`` result shapes into ``(code, freq)`` or None if still waiting."""
    if isinstance(res, dict):
        code = res.get("code")
        if isinstance(code, str) and code.strip():
            raw_freq = res.get("freq", DEFAULT_IR_FREQ)
            try:
                freq = int(raw_freq)
            except (TypeError, ValueError):
                freq = DEFAULT_IR_FREQ
            return code.strip(), freq if freq > 0 else DEFAULT_IR_FREQ
        inner = res.get("result")
        if inner is not None and inner is not res:
            return _extract_learned_code(inner)
    if isinstance(res, list) and res:
        first = res[0]
        if isinstance(first, str) and first.strip():
            return first.strip(), DEFAULT_IR_FREQ
        if isinstance(first, dict):
            return _extract_learned_code(first)
    return None


class UniHomeRemote(UniHomeEntity, RemoteEntity):
    """Home Assistant ``remote`` entity backed by a miio IR hub (LAN first, cloud fallback)."""

    __slots__ = ("_poll_interval", "_store")
    _attr_supported_features = RemoteEntityFeature.LEARN_COMMAND | RemoteEntityFeature.DELETE_COMMAND
    _unrecorded_attributes = frozenset({"stored_devices", "stored_commands"})

    def __init__(self, rt: Any, info: Any, desc: Any, use_device_name: bool = False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._store: IrCodeStore = _get_ir_store(rt.hass)
        self._poll_interval = LEARN_POLL_S

    @property
    def is_on(self) -> bool:
        return self.available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        devs = self._store.devices_for(self.did)
        return {
            "stored_devices": sorted(devs),
            "stored_commands": sum(len(cmds) for cmds in devs.values()),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._store.async_load()

    async def _miio_rpc(self, method: str, params: Any) -> tuple[str, Any]:
        """Call raw miio RPC over LAN first; fall back to Xiaomi cloud ``/home/rpc/<did>``."""
        last_err: Exception | None = None
        for t in getattr(self.rt.stack, "transports", None) or ():
            req = getattr(t, "request", None)
            if callable(req) and t.can_reach(self.did):
                try:
                    return "miio_lan", await req(self.did, method, params)
                except Exception as exc:
                    last_err = exc
                    _LOG.debug("IR %s via LAN failed for %s (%s); trying cloud",
                               method, self.did, type(exc).__name__)

        acc = getattr(self.rt, "account", None)
        session = acc.cloud() if acc is not None and callable(getattr(acc, "cloud", None)) else None
        api = (session or {}).get("api")
        call_fn = getattr(api, "request", None) or getattr(api, "_call", None)
        if callable(call_fn):
            try:
                body = {"method": method, "params": params}
                res = await call_fn(f"/home/rpc/{self.did}", body)
                if isinstance(res, dict) and res.get("code", 0) not in (0, None):
                    raise HomeAssistantError(f"cloud IR RPC error {res.get('code')}")
                return "cloud", res.get("result", res) if isinstance(res, dict) else res
            except HomeAssistantError:
                raise
            except Exception as exc:
                last_err = exc

        if last_err is not None:
            raise HomeAssistantError(f"UniHome IR {method} failed: {type(last_err).__name__}") from last_err
        raise HomeAssistantError(f"no local miio or cloud path available for IR device {self.did}")

    async def async_turn_on(self, **kwargs: Any) -> None:
        return None

    async def async_turn_off(self, **kwargs: Any) -> None:
        return None

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        await self._store.async_load()
        cmds = [command] if isinstance(command, str) else list(command or ())
        if not cmds:
            raise HomeAssistantError("at least one IR command is required")
        device = str(kwargs.get("device") or _DEFAULT_DEVICE).strip() or _DEFAULT_DEVICE
        num_repeats = max(1, int(kwargs.get("num_repeats") or 1))
        delay_secs = max(0.0, float(kwargs.get("delay_secs") or 0.0))

        resolved: list[tuple[str, int]] = []
        for cmd in cmds:
            s = str(cmd or "").strip()
            if s.startswith("raw:"):
                raw_code = s[4:].strip()
                if not raw_code:
                    raise HomeAssistantError("empty raw IR code")
                resolved.append((raw_code, DEFAULT_IR_FREQ))
            else:
                rec = self._store.get(self.did, device, s)
                if rec is None:
                    raise HomeAssistantError(f"unknown IR command {s!r} for device {device!r}")
                resolved.append((str(rec["code"]), int(rec.get("freq") or DEFAULT_IR_FREQ)))

        for rep in range(num_repeats):
            for idx, (code, freq) in enumerate(resolved):
                await self._miio_rpc("miIO.ir_play", {"freq": freq, "code": code})
                if delay_secs > 0 and (idx + 1 < len(resolved) or rep + 1 < num_repeats):
                    await asyncio.sleep(delay_secs)

    async def async_learn_command(self, **kwargs: Any) -> None:
        await self._store.async_load()
        device = str(kwargs.get("device") or _DEFAULT_DEVICE).strip() or _DEFAULT_DEVICE
        raw_cmd = kwargs.get("command")
        cmds = [raw_cmd] if isinstance(raw_cmd, str) else list(raw_cmd or ())
        if not cmds or not str(cmds[0]).strip():
            raise HomeAssistantError("command name is required to learn an IR code")
        timeout = max(0.1, float(kwargs.get("timeout") or 20.0))

        dirty = False
        try:
            for cmd in cmds:
                name = str(cmd).strip()
                key = str(int(time.time() * 1000) % 900_000_000 + 100_000_000)
                await self._miio_rpc("miIO.ir_learn", {"key": key})
                deadline = time.monotonic() + timeout
                learned: tuple[str, int] | None = None
                while time.monotonic() < deadline:
                    try:
                        _via, res = await self._miio_rpc("miIO.ir_read", {"key": key})
                    except HomeAssistantError:
                        res = None
                    learned = _extract_learned_code(res)
                    if learned is not None:
                        break
                    await asyncio.sleep(min(self._poll_interval, max(0.0, deadline - time.monotonic())))
                if learned is None:
                    raise HomeAssistantError(f"IR learn timed out for {device}/{name}")
                code, freq = learned
                if await self._store.async_put(self.did, device, name, code, freq, save=False):
                    dirty = True
        finally:
            if dirty:
                await self._store.async_flush(delay=len(cmds) > 1)
                self.async_write_ha_state()

    async def async_delete_command(self, command: Iterable[str], **kwargs: Any) -> None:
        cmds = [command] if isinstance(command, str) else list(command or ())
        device = str(kwargs.get("device") or _DEFAULT_DEVICE).strip() or _DEFAULT_DEVICE
        removed = await self._store.async_delete(self.did, device, [str(c).strip() for c in cmds if str(c).strip()])
        if removed > 0:
            self.async_write_ha_state()


async_setup_entry = make_platform_setup("remote", UniHomeRemote)
