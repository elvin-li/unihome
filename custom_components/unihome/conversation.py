"""Conversation agent "UniHome AI" (Assist): plain-word commands for the allowed devices.

It plans with the configured AI service, runs the safe steps, and answers in the user's
language with what really ran. Risky steps are never run from here: the answer asks the user
to confirm them in the UniHome panel.
"""
from __future__ import annotations

from typing import Any

from homeassistant.components import conversation
from homeassistant.const import MATCH_ALL
from homeassistant.helpers import intent

from ._util import accepts_kw, now_local
from .ai.entity_base import (
    _UniHomeAiEntityMixin,
    conversation_id_for,
    make_setup_entry,
    record_assistant,
)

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


class UniHomeConversationAgent(_UniHomeAiEntityMixin, conversation.ConversationEntity):
    _attr_name = "UniHome AI"
    _unique_suffix = "_ai_agent"
    _attr_supported_features = (
        conversation.ConversationEntityFeature.CONTROL
        if hasattr(conversation, "ConversationEntityFeature")
        else 1
    )

    @property
    def supported_languages(self) -> Any:
        return MATCH_ALL

    async def async_process(self, user_input: Any) -> Any:
        if hasattr(conversation.ConversationEntity, "_async_handle_message") and getattr(self, "hass", None) is not None:
            return await super().async_process(user_input)
        return await self._async_handle_message(user_input, None)

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: Any,
    ) -> conversation.ConversationResult:
        lang = str(getattr(user_input, "language", None) or "en")
        text = str(getattr(user_input, "text", "") or "")[:MAX_TEXT]
        conversation_id = getattr(user_input, "conversation_id", None)
        cid_for_log = conversation_id or conversation_id_for(chat_log) or None
        ai = self._ai()
        zh = lang.lower().startswith("zh")
        cont = False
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
                    conversation_id=cid_for_log if isinstance(cid_for_log, str) else None,
                    context_note=note,
                )
                answer = out.get("answer") or ""
                if not out.get("error"):
                    cont = bool(out.get("pending_confirm")) or answer.rstrip().endswith(("?", "\uff1f"))
            except Exception as e:     # never let Assist see a traceback
                answer = (f"AI 出错了({type(e).__name__})。" if zh
                          else f"AI failed ({type(e).__name__}).")
        record_assistant(
            chat_log,
            getattr(self, "entity_id", None) or self._attr_unique_id,
            answer,
        )
        response = intent.IntentResponse(language=lang)
        response.async_set_speech(answer)
        if accepts_kw(conversation.ConversationResult, "continue_conversation"):
            return conversation.ConversationResult(
                response=response,
                conversation_id=conversation_id,
                continue_conversation=cont,
            )
        res = conversation.ConversationResult(
            response=response, conversation_id=conversation_id)
        res.continue_conversation = cont
        return res


async_setup_entry = make_setup_entry(UniHomeConversationAgent)
