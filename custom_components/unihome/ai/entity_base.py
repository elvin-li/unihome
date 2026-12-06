"""Shared entity mixin and chat-log helpers for UniHome AI HA platforms."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import DOMAIN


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
