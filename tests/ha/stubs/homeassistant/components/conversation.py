"""Stand-in for homeassistant.components.conversation (entity + input/result types)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components._base import Entity, IntFlag


class ConversationEntityFeature(IntFlag):
    CONTROL = 1


@dataclass
class ConversationInput:
    text: str
    context: Any = None
    conversation_id: str | None = None
    device_id: str | None = None
    language: str = "en"
    agent_id: str | None = None


@dataclass
class ConversationResult:
    response: Any
    conversation_id: str | None = None
    continue_conversation: bool = False


class ConversationEntity(Entity):
    @property
    def supported_languages(self) -> Any:
        raise NotImplementedError

    async def _async_handle_message(
        self, user_input: ConversationInput, chat_log: Any
    ) -> ConversationResult:
        raise NotImplementedError

    async def async_process(self, user_input: ConversationInput) -> ConversationResult:
        return await self._async_handle_message(user_input, None)
