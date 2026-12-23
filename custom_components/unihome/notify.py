"""Notify platform: MIoT actions whose inputs are text (speaker play-text, execute-text)."""
from __future__ import annotations

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature

from ._platform_helpers import make_platform_setup
from .entity import UniHomeEntity

MAX_MESSAGE = 1000


class UniHomeNotify(UniHomeEntity, NotifyEntity):
    __slots__ = ()

    def __init__(self, rt, info, desc, use_device_name=False) -> None:
        super().__init__(rt, info, desc, use_device_name)
        inputs = list(self.desc_opts.get("inputs") or [None])
        if len(inputs) > 1:
            self._attr_supported_features = NotifyEntityFeature.TITLE

    def _speaker_action_mode(self) -> str | None:
        ref = (getattr(self.desc, "actions", None) or {}).get("notify")
        if ref is None:
            return None
        hub = getattr(self.rt, "hub", None)
        spec = hub.spec_for(self.did) if hub is not None and callable(getattr(hub, "spec_for", None)) else None
        if spec is None or not callable(getattr(spec, "service", None)):
            return None
        svc = spec.service(ref.siid)
        if svc is None or getattr(svc, "name", "") != "intelligent-speaker":
            return None
        act = (getattr(svc, "actions", None) or {}).get(ref.aiid)
        aname = str(getattr(act, "name", "") or "")
        if aname == "play-text":
            return "play"
        if aname == "execute-text-directive":
            return "execute"
        return None

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        inputs = list(self.desc_opts.get("inputs") or [None])
        text = str(message)[:MAX_MESSAGE]
        params = [text]
        if len(inputs) > 1:
            params.append(str(title or "")[:MAX_MESSAGE])
        params += [""] * (len(inputs) - len(params))
        clean = text.strip()
        mode = self._speaker_action_mode() if clean else None
        if clean and mode is not None:
            from .services import async_run_speaker_text

            hass = getattr(self, "hass", None) or getattr(self.rt, "hass", None)
            silent = bool((self.desc_opts.get("upstream") or {}).get("silent_execution", False))
            await async_run_speaker_text(hass, self.rt, self.did, clean, mode=mode, silent=silent)
            return
        await self.async_run_action("notify", params)


async_setup_entry = make_platform_setup("notify", UniHomeNotify)
