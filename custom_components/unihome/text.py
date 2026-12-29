"""Text platform: writable string properties and customized text actions (play-text, execute-text-directive)."""
from __future__ import annotations

from typing import Any

from homeassistant.components.text import TextEntity
from homeassistant.exceptions import ServiceValidationError

from unihome.core.values import safe_int
from unihome.transports.gateway_root.converters import semantics as _sem

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity

MAX_LEN = 255


class UniHomeText(UniHomeEntity, TextEntity):
    __slots__ = ("_last_action_text",)

    @property
    def native_value(self) -> str | None:
        if "text" in (getattr(self.desc, "actions", None) or {}):
            return self._last_action_text
        v = self.pv()
        if v is None:
            return None
        if conv := self.desc_opts.get("time_period"):
            if isinstance(v, str) and _sem.time_period_raw(conv, v) is not None:
                return v
            return _sem.time_period_text(conv, v)
        s = str(v)
        return s[:MAX_LEN] if len(s) > MAX_LEN else s

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._last_action_text: str | None = "" if "text" in (getattr(desc, "actions", None) or {}) else None
        self._attr_native_min = 0
        max_len = safe_int(self.desc_opts.get("max_length"), MAX_LEN) or MAX_LEN
        self._attr_native_max = max(1, min(MAX_LEN, max_len))
        if self.desc_opts.get("time_period"):
            self._attr_pattern = _sem.TIME_PERIOD_PATTERN

    def _speaker_action_mode(self) -> str | None:
        ref = (getattr(self.desc, "actions", None) or {}).get("text")
        if ref is None:
            return None
        hub = getattr(self.rt, "hub", None)
        spec = hub.spec_for(self.did) if hub is not None and callable(getattr(hub, "spec_for", None)) else None
        svc = spec.service(ref.siid) if spec is not None and callable(getattr(spec, "service", None)) else None
        if svc is None or getattr(svc, "name", "") != "intelligent-speaker":
            return None
        act = (getattr(svc, "actions", None) or {}).get(ref.aiid)
        aname = str(getattr(act, "name", "") or self.desc_opts.get("action_name") or "")
        if aname == "play-text":
            return "play"
        if aname == "execute-text-directive":
            return "execute"
        return None

    def _build_action_params(self, text: str) -> list[Any]:
        ref = (getattr(self.desc, "actions", None) or {}).get("text")
        hub = getattr(self.rt, "hub", None)
        spec = hub.spec_for(self.did) if hub is not None and callable(getattr(hub, "spec_for", None)) else None
        svc = spec.service(ref.siid) if (ref is not None and spec is not None and callable(getattr(spec, "service", None))) else None
        act = (getattr(svc, "actions", None) or {}).get(ref.aiid) if (ref is not None and svc is not None) else None
        in_piids = list(getattr(act, "in_", None) or self.desc_opts.get("action_inputs") or ())
        params: list[Any] = [text]
        for piid in in_piids[1:]:
            p = (getattr(svc, "properties", None) or {}).get(piid) if svc is not None else None
            if p is not None and getattr(p, "is_bool", False):
                params.append(False)
            elif p is not None and getattr(p, "is_numeric", False):
                params.append(0)
            else:
                params.append("")
        return params

    async def async_set_value(self, value: str) -> None:
        if conv := self.desc_opts.get("time_period"):
            raw = _sem.time_period_raw(conv, value)
            if raw is None:
                raise ServiceValidationError(f"{value!r} is not a HH:MM-HH:MM time period")
            await self.async_set_roles({"value": raw})
            return
        clipped = str(value)[: self._attr_native_max]
        if "text" in (getattr(self.desc, "actions", None) or {}):
            clean = clipped.strip()
            if not clean:
                return
            mode = self._speaker_action_mode()
            if mode is not None:
                from .services import async_run_speaker_text

                hass = getattr(self, "hass", None) or getattr(self.rt, "hass", None)
                silent = bool((self.desc_opts.get("upstream") or {}).get("silent_execution", False))
                await async_run_speaker_text(hass, self.rt, self.did, clean, mode=mode, silent=silent)
            else:
                await self.async_run_action("text", self._build_action_params(clean))
            self._last_action_text = clean
            if getattr(self, "hass", None) is not None and callable(getattr(self, "async_write_ha_state", None)):
                self.async_write_ha_state()
            return
        await self.async_set_roles({"value": clipped})


async_setup_entry = make_platform_setup("text", UniHomeText, esphome=True)
