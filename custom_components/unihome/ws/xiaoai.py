"""WebSocket commands for the XiaoAI bridge (小爱 speakers talk to UniHome AI). Admin only.

* ``unihome/xiaoai_status``: state, settings, per-speaker counts, whether the cloud login can
  be used (``session_ok``). No utterance or answer text.
* ``unihome/xiaoai_speakers``: the account's XiaoAI speakers with their opt-in switch.
* ``unihome/xiaoai_settings_set``: ``enabled``, ``triggers``, ``interval_s``, ``stop_xiaoai``.
* ``unihome/xiaoai_speaker_set``: ``did`` + ``enabled`` (per-speaker opt-in).

Errors go to the panel only; nothing is logged above debug.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .common import MAX_DID, _need_rt

_LOG = logging.getLogger(__name__)


def _mgr(hass: HomeAssistant, connection: Any, msg: dict) -> Any:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return None
    from ..bridges.xiaoai import get_manager

    return get_manager(hass, rt)


def _fail(connection: Any, msg: dict, e: Exception) -> None:
    from unihome.voice.mina import MinaAuthError, MinaError
    from unihome.voice.xiaoai_bridge import BridgeSettingsError

    if isinstance(e, BridgeSettingsError):
        connection.send_error(msg["id"], "invalid_format", str(e)[:200])
    elif isinstance(e, MinaAuthError):
        connection.send_error(msg["id"], "xiaoai_no_session",
                              "the cloud login has no session XiaoAI can use")
    elif isinstance(e, MinaError):
        connection.send_error(msg["id"], "xiaoai_cloud", str(e)[:200])
    else:
        _LOG.debug("%s failed: %s", msg.get("type"), type(e).__name__)
        connection.send_error(msg["id"], "failed", f"failed: {type(e).__name__}")


@websocket_api.websocket_command({vol.Required("type"): "unihome/xiaoai_status"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_xiaoai_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        connection.send_result(msg["id"], await mgr.async_status())
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({vol.Required("type"): "unihome/xiaoai_speakers"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_xiaoai_speakers(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    try:
        connection.send_result(msg["id"], {"speakers": await mgr.async_speakers()})
    except Exception as e:
        _fail(connection, msg, e)


_SETTINGS_KEYS = ("enabled", "triggers", "interval_s", "stop_xiaoai")


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/xiaoai_settings_set",
    vol.Optional("enabled"): bool,
    vol.Optional("triggers"): [str],
    vol.Optional("interval_s"): vol.Any(int, float),
    vol.Optional("stop_xiaoai"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_xiaoai_settings_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    changes = {k: msg[k] for k in _SETTINGS_KEYS if k in msg}
    try:
        s = await mgr.async_set(changes)
        connection.send_result(msg["id"], {"settings": s.to_store()})
    except Exception as e:
        _fail(connection, msg, e)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/xiaoai_speaker_set",
    vol.Required("did"): str,
    vol.Required("enabled"): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_xiaoai_speaker_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    did = msg.get("did")
    if not isinstance(did, str) or not 0 < len(did) <= MAX_DID:
        connection.send_error(msg["id"], "invalid_format", "did is required")
        return
    if not isinstance(msg.get("enabled"), bool):
        connection.send_error(msg["id"], "invalid_format", "enabled must be true or false")
        return
    try:
        s = await mgr.async_set_speaker(did, msg["enabled"])
        connection.send_result(msg["id"], {"settings": s.to_store()})
    except Exception as e:
        _fail(connection, msg, e)


XIAOAI_COMMANDS = (ws_xiaoai_status, ws_xiaoai_speakers, ws_xiaoai_settings_set,
                   ws_xiaoai_speaker_set)


def async_register(hass: HomeAssistant) -> None:
    for cmd in XIAOAI_COMMANDS:
        websocket_api.async_register_command(hass, cmd)


__all__ = ["XIAOAI_COMMANDS", "async_register"]
