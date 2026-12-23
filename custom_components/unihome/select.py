"""Select platform: writable value-list props (with MiNA ubus fallback for speaker play-loop-mode)."""
from __future__ import annotations

import time

from homeassistant.components.select import SelectEntity

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity

_OPTIMISTIC_TTL_S = 10.0


class UniHomeSelect(UniHomeEntity, SelectEntity):
    __slots__ = ("_model", "_optimistic_code", "_optimistic_ts")

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        self._model = str(getattr(info, "model", "") or "")
        self._optimistic_code = None
        self._optimistic_ts = 0.0

    @property
    def options(self) -> list[str]:
        return self._value_labels_bundle()[1]

    @property
    def current_option(self) -> str | None:
        v = self.pv()
        if v is not None:
            if self._optimistic_code is not None and (
                v == self._optimistic_code or (time.monotonic() - self._optimistic_ts) >= _OPTIMISTIC_TTL_S
            ):
                self._optimistic_code = None
            elif self._optimistic_code is not None and (time.monotonic() - self._optimistic_ts) < _OPTIMISTIC_TTL_S:
                v = self._optimistic_code
        elif self._optimistic_code is not None:
            avail_fn = getattr(self.rt, "available", None)
            is_avail = bool(avail_fn(self.did)) if callable(avail_fn) else True
            if not is_avail or (time.monotonic() - self._optimistic_ts) >= _OPTIMISTIC_TTL_S:
                self._optimistic_code = None
            else:
                v = self._optimistic_code
        return None if v is None else self._enum_label_of(v)

    def _is_speaker_loop_prop(self) -> bool:
        model = self._model.lower()
        if not model:
            dev = (getattr(getattr(self.rt, "hub", None), "devices", None) or {}).get(self.did)
            model = str(getattr(dev, "model", "") or "").lower()
        if ".wifispeaker." not in model and not model.startswith("xiaomi.wifispeaker"):
            return False
        prop = self._spec_prop("value")
        pname = str(getattr(prop, "name", "") or getattr(self.desc, "key", "") or "").lower().replace("_", "-")
        return "loop-mode" in pname

    async def async_select_option(self, option: str) -> None:
        code = self.lookup_label("value", option)
        try:
            await self.async_set_roles({"value": code})
            self._optimistic_code = code
            self._optimistic_ts = time.monotonic()
        except Exception:
            if isinstance(code, int) and not isinstance(code, bool) and self._is_speaker_loop_prop():
                from .bridges.xiaoai import async_try_mina_set_loop

                hass = getattr(self, "hass", None) or getattr(self.rt, "hass", None)
                if await async_try_mina_set_loop(hass, self.rt, self.did, code) is not None:
                    self._optimistic_code = code
                    self._optimistic_ts = time.monotonic()
                    if getattr(self, "hass", None) is not None and callable(getattr(self, "async_write_ha_state", None)):
                        self.async_write_ha_state()
                    return
            raise


async_setup_entry = make_platform_setup("select", UniHomeSelect, esphome=True)
