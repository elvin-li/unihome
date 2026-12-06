"""Stand-in for homeassistant.components.ai_task (HA 2026.9+)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntFlag
from typing import Any

from homeassistant.components._base import Entity


class AITaskEntityFeature(IntFlag):
    GENERATE_DATA = 1
    SUPPORT_ATTACHMENTS = 2
    GENERATE_IMAGE = 4
    EVALUATE = 8


@dataclass(slots=True)
class GenDataTask:
    name: str
    instructions: str
    structure: Any = None
    attachments: list[Any] | None = None
    llm_api: Any = None

    def __str__(self) -> str:
        return f"<GenDataTask {self.name}: {id(self)}>"


@dataclass(slots=True)
class GenDataTaskResult:
    conversation_id: str
    data: Any

    def as_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "data": self.data,
        }


@dataclass(slots=True)
class GenImageTask:
    name: str
    instructions: str
    attachments: list[Any] | None = None

    def __str__(self) -> str:
        return f"<GenImageTask {self.name}: {id(self)}>"


@dataclass(slots=True)
class GenImageTaskResult:
    image_data: bytes
    conversation_id: str
    mime_type: str
    width: int | None = None
    height: int | None = None
    model: str | None = None
    revised_prompt: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "image_data": self.image_data,
            "conversation_id": self.conversation_id,
            "mime_type": self.mime_type,
            "width": self.width,
            "height": self.height,
            "model": self.model,
            "revised_prompt": self.revised_prompt,
        }


class AITaskEntity(Entity):
    _attr_supported_features: AITaskEntityFeature = AITaskEntityFeature(0)

    @property
    def supported_features(self) -> AITaskEntityFeature:
        return self._attr_supported_features
