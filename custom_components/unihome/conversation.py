"""Conversation agent "UniHome AI" (Assist): plain-word commands for the allowed devices.

It plans with the configured AI service, runs the safe steps, and answers in the user's
language with what really ran. Risky steps are never run from here: the answer asks the user
to confirm them in the UniHome panel.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components import conversation
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent

from ._util import now_local
from .const import DOMAIN

MAX_TEXT = 500


def _build_context_note(hass: Any, user_input: Any) -> str:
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


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
    async_add_entities([UniHomeConversationAgent(entry)])


class UniHomeConversationAgent(conversation.ConversationEntity):
    _attr_has_entity_name = False
    _attr_name = "UniHome AI"
    _attr_should_poll = False

    def __init__(self, entry: Any) -> None:
        self._entry = entry
        self._attr_unique_id = f"{getattr(entry, 'entry_id', DOMAIN)}_ai_agent"

    @property
    def supported_languages(self) -> Any:
        return MATCH_ALL

    async def async_process(self, user_input: Any) -> Any:
        lang = str(getattr(user_input, "language", None) or "en")
        text = str(getattr(user_input, "text", "") or "")[:MAX_TEXT]
        conversation_id = getattr(user_input, "conversation_id", None)
        rt = getattr(self._entry, "runtime_data", None)
        ai = getattr(rt, "ai", None) if rt is not None else None
        zh = lang.lower().startswith("zh")
        if ai is None:
            answer = "UniHome 尚未就绪。" if zh else "UniHome is not ready."
        elif not text.strip():
            answer = "请说出要做什么。" if zh else "Please say what to do."
        else:
            try:
                note = _build_context_note(getattr(self, "hass", None), user_input)
                out = await ai.command(
                    text,
                    lang=lang,
                    source="conversation",
                    conversation_id=conversation_id if isinstance(conversation_id, str) else None,
                    context_note=note,
                )
                answer = out.get("answer") or ""
            except Exception as e:     # never let Assist see a traceback
                answer = (f"AI 出错了({type(e).__name__})。" if zh
                          else f"AI failed ({type(e).__name__}).")
        response = intent.IntentResponse(language=lang)
        response.async_set_speech(answer)
        return conversation.ConversationResult(
            response=response, conversation_id=conversation_id)
