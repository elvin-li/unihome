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

from .ai.entity_base import (
    _UniHomeAiEntityMixin,
    build_context_note,
    conversation_id_for,
    make_setup_entry,
    record_assistant,
)

MAX_TEXT = 500


class UniHomeConversationAgent(_UniHomeAiEntityMixin, conversation.ConversationEntity):
    _attr_name = "UniHome AI"
    _unique_suffix = "_ai_agent"
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    @property
    def supported_languages(self) -> Any:
        return MATCH_ALL

    async def async_process(self, user_input: conversation.ConversationInput) -> conversation.ConversationResult:
        if getattr(self, "hass", None) is not None:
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
                note = build_context_note(getattr(self, "hass", None), user_input)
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
        return conversation.ConversationResult(
            response=response,
            conversation_id=conversation_id,
            continue_conversation=cont,
        )


async_setup_entry = make_setup_entry(UniHomeConversationAgent)
