"""Shared entity mixin and chat-log helpers for UniHome AI HA platforms."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant

from unihome.ai.speech import SUPPORTED_LANGUAGES as _SUPPORTED_LANGUAGES

from .._util import now_local
from ..const import DOMAIN

SUPPORTED_LANGUAGES: list[str] = list(_SUPPORTED_LANGUAGES)


class _UniHomeAiEntityMixin:
    """Shared setup, identity, and runtime lookup for UniHome AI entities."""

    _attr_has_entity_name = False
    _attr_should_poll = False
    _unique_suffix: str = ""

    def __init__(self, entry: Any) -> None:
        self._entry = entry
        self._attr_unique_id = f"{getattr(entry, 'entry_id', DOMAIN)}{self._unique_suffix}"

    def _ai(self) -> Any:
        rt = getattr(self._entry, "runtime_data", None)
        return getattr(rt, "ai", None) if rt is not None else None


def make_setup_entry(entity_cls: type[Any]) -> Callable[[HomeAssistant, Any, Any], Any]:
    """Build a platform ``async_setup_entry`` callback for ``entity_cls``."""

    async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
        async_add_entities([entity_cls(entry)])

    return async_setup_entry


def conversation_id_for(chat_log: Any) -> str:
    """Extract a conversation identifier from a Home Assistant ``ChatLog`` or session."""
    cid = getattr(chat_log, "conversation_id", None)
    if cid:
        return str(cid)
    sess = getattr(chat_log, "session", None)
    return str(getattr(sess, "conversation_id", "") or "")


def record_assistant(chat_log: Any, agent_id: str, content: str) -> None:
    """Record assistant output on ``chat_log`` when HA's ``ChatLog`` API is present."""
    if chat_log is None or not content:
        return
    try:
        from homeassistant.components.conversation import chat_log as cl_mod

        fn = getattr(chat_log, "async_add_assistant_content_without_tools", None)
        cls = getattr(cl_mod, "AssistantContent", None)
        if callable(fn) and cls is not None:
            fn(cls(agent_id=agent_id, content=content))
    except Exception:
        pass


def build_context_note(hass: Any, user_input: Any) -> str:
    """Build a short local-time and satellite area/floor note for the Assist request."""
    parts = [f"Time: {now_local().strftime('%Y-%m-%d %H:%M (%a)')}"]
    dev_id = getattr(user_input, "device_id", None)
    if hass is not None and isinstance(dev_id, str) and dev_id:
        try:
            from homeassistant.helpers import area_registry as ar, device_registry as dr

            dev = dr.async_get(hass).async_get(dev_id)
            area_id = getattr(dev, "area_id", None) if dev is not None else None
            if area_id:
                area = ar.async_get(hass).async_get_area(area_id)
                area_name = getattr(area, "name", None) if area is not None else None
                if area_name:
                    parts.append(f"Area: {area_name}")
                floor_id = getattr(area, "floor_id", None) if area is not None else None
                if floor_id:
                    try:
                        from homeassistant.helpers import floor_registry as fr

                        floor = fr.async_get(hass).async_get_floor(floor_id)
                        floor_name = getattr(floor, "name", None) if floor is not None else None
                        if floor_name:
                            parts.append(f"Floor: {floor_name}")
                    except Exception:
                        pass
        except Exception:
            pass
    return "; ".join(parts)
