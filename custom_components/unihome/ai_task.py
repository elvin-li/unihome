"""Home Assistant AI Task entity for UniHome AI."""
from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

from homeassistant.components import ai_task
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from unihome.ai.client import extract_json, strip_thinking

from .const import DOMAIN

_LOG = logging.getLogger(__name__)
MAX_ATTACHMENTS = 4
MAX_TASK_IMAGE_BYTES = 6 * 1024 * 1024


def _read_attachments(attachments: Any) -> list[tuple[str, str]]:
    """Read up to ``MAX_ATTACHMENTS`` local image files off the event loop."""
    out: list[tuple[str, str]] = []
    for att in list(attachments or ())[:MAX_ATTACHMENTS]:
        mime = str(getattr(att, "mime_type", "") or "").lower()
        path = getattr(att, "path", None)
        if not mime.startswith("image/") or path is None:
            continue
        p = Path(path)
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if not raw or len(raw) > MAX_TASK_IMAGE_BYTES:
            continue
        out.append((mime, base64.b64encode(raw).decode("ascii")))
    return out


def _conversation_id_for(chat_log: Any) -> str:
    cid = getattr(chat_log, "conversation_id", None)
    if cid:
        return str(cid)
    sess = getattr(chat_log, "session", None)
    return str(getattr(sess, "conversation_id", "") or "")


def _record_assistant(chat_log: Any, agent_id: str, content: str) -> None:
    try:
        from homeassistant.components.conversation import chat_log as cl_mod

        fn = getattr(chat_log, "async_add_assistant_content_without_tools", None)
        cls = getattr(cl_mod, "AssistantContent", None)
        if callable(fn) and cls is not None:
            fn(cls(agent_id=agent_id, content=content))
    except Exception:
        pass


class UniHomeAiTaskEntity(ai_task.AITaskEntity):
    """AI Task entity providing structured data generation, vision input, and image creation."""

    _attr_has_entity_name = False
    _attr_name = "UniHome AI Task"
    _attr_should_poll = False

    def __init__(self, entry: Any) -> None:
        self._entry = entry
        self._attr_unique_id = f"{getattr(entry, 'entry_id', DOMAIN)}_ai_task"

    def _ai(self) -> Any:
        rt = getattr(self._entry, "runtime_data", None)
        return getattr(rt, "ai", None) if rt is not None else None

    @property
    def supported_features(self) -> ai_task.AITaskEntityFeature:
        feat = (
            ai_task.AITaskEntityFeature.GENERATE_DATA
            | ai_task.AITaskEntityFeature.SUPPORT_ATTACHMENTS
        )
        ai = self._ai()
        if ai is not None and ai.task_cfg.image_model:
            feat |= ai_task.AITaskEntityFeature.GENERATE_IMAGE
        return feat

    async def _async_generate_data(self, task: Any, chat_log: Any) -> ai_task.GenDataTaskResult:
        ai = self._ai()
        if ai is None or not ai.enabled or not ai.task_cfg.enabled:
            raise HomeAssistantError("UniHome AI Task is not enabled")
        client = ai.task_client()
        if client is None:
            raise HomeAssistantError("UniHome AI endpoint is not configured")
        attachments = getattr(task, "attachments", None)
        images: list[tuple[str, str]] = []
        if attachments:
            hass_ = getattr(self, "hass", None)
            if hass_ is not None and callable(getattr(hass_, "async_add_executor_job", None)):
                images = await hass_.async_add_executor_job(_read_attachments, attachments)
            else:
                images = _read_attachments(attachments)
        sys_prompt = (
            "Complete the user task accurately. Answer with a valid JSON object only."
            if getattr(task, "structure", None) is not None
            else "Complete the user task concisely and accurately."
        )
        instructions = str(getattr(task, "instructions", "") or "").strip()
        if not instructions:
            raise HomeAssistantError("AI Task instructions cannot be empty")
        user_content: Any
        if images:
            user_content = [{"type": "text", "text": instructions}] + [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
                for mime, b64 in images
            ]
        else:
            user_content = instructions
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ]
        resp_fmt = {"type": "json_object"} if getattr(task, "structure", None) is not None else None
        try:
            raw = await client.chat(messages, response_format=resp_fmt)
        except Exception as e:
            _LOG.debug("UniHome AI Task failed: %s", type(e).__name__)
            raise HomeAssistantError(f"AI Task failed: {type(e).__name__}") from None
        cleaned = strip_thinking(raw).strip()
        if getattr(task, "structure", None) is not None:
            try:
                data: Any = extract_json(cleaned or raw)
            except Exception as e:
                _LOG.debug("UniHome AI Task structured parse failed: %s", type(e).__name__)
                raise HomeAssistantError("AI Task did not return valid JSON") from None
        else:
            data = cleaned or raw
        _record_assistant(chat_log, getattr(self, "entity_id", self._attr_unique_id), cleaned or str(data))
        return ai_task.GenDataTaskResult(
            conversation_id=_conversation_id_for(chat_log),
            data=data,
        )

    async def _async_generate_image(self, task: Any, chat_log: Any) -> ai_task.GenImageTaskResult:
        ai = self._ai()
        if ai is None or not ai.enabled or not ai.task_cfg.enabled:
            raise HomeAssistantError("UniHome AI Task is not enabled")
        client = ai.image_client()
        if client is None:
            raise HomeAssistantError("UniHome image model is not configured")
        prompt = str(getattr(task, "instructions", "") or "").strip()
        if not prompt:
            raise HomeAssistantError("Image prompt cannot be empty")
        try:
            img_bytes, mime, revised = await client.generate_image(prompt)
        except Exception as e:
            _LOG.debug("UniHome image task failed: %s", type(e).__name__)
            raise HomeAssistantError(f"Image generation failed: {type(e).__name__}") from None
        return ai_task.GenImageTaskResult(
            image_data=img_bytes,
            conversation_id=_conversation_id_for(chat_log),
            mime_type=mime,
            model=client.model,
            revised_prompt=revised or None,
        )


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: Any) -> None:
    async_add_entities([UniHomeAiTaskEntity(entry)])
