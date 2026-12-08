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

from .common import _answer, _fail as _common_fail, _need_ident, _need_rt, make_ws_cmd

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
        connection.send_error(
            msg["id"],
            "xiaoai_no_session",
            "the cloud login has no session XiaoAI can use",
        )
    elif isinstance(e, MinaError):
        connection.send_error(msg["id"], "xiaoai_cloud", str(e)[:200])
    else:
        _common_fail(connection, msg, e, logger=_LOG, level=logging.DEBUG)


@make_ws_cmd("unihome/xiaoai_status")
async def ws_xiaoai_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is not None:
        await _answer(connection, msg, mgr.async_status, fail=_fail)


@make_ws_cmd("unihome/xiaoai_speakers")
async def ws_xiaoai_speakers(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is not None:
        await _answer(
            connection,
            msg,
            lambda: _speakers_payload(mgr),
            fail=_fail,
        )


async def _speakers_payload(mgr: Any) -> dict[str, Any]:
    return {"speakers": await mgr.async_speakers()}


_SETTINGS_KEYS = ("enabled", "triggers", "interval_s", "stop_xiaoai")


@make_ws_cmd("unihome/xiaoai_settings_set", {
    vol.Optional("enabled"): bool,
    vol.Optional("triggers"): [str],
    vol.Optional("interval_s"): vol.Any(int, float),
    vol.Optional("stop_xiaoai"): bool,
})
async def ws_xiaoai_settings_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    changes = {k: msg[k] for k in _SETTINGS_KEYS if k in msg}

    async def _work() -> dict[str, Any]:
        return {"settings": (await mgr.async_set(changes)).to_store()}

    await _answer(connection, msg, _work, fail=_fail)


@make_ws_cmd("unihome/xiaoai_speaker_set", {
    vol.Required("did"): str,
    vol.Required("enabled"): bool,
})
async def ws_xiaoai_speaker_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    mgr = _mgr(hass, connection, msg)
    if mgr is None:
        return
    did = _need_ident(connection, msg, "did")
    if did is None:
        return
    if not isinstance(msg.get("enabled"), bool):
        connection.send_error(msg["id"], "invalid_format", "enabled must be true or false")
        return

    async def _work() -> dict[str, Any]:
        return {"settings": (await mgr.async_set_speaker(did, msg["enabled"])).to_store()}

    await _answer(connection, msg, _work, fail=_fail)


XIAOAI_COMMANDS = (ws_xiaoai_status, ws_xiaoai_speakers, ws_xiaoai_settings_set,
                   ws_xiaoai_speaker_set)


def async_register(hass: HomeAssistant) -> None:
    for cmd in XIAOAI_COMMANDS:
        websocket_api.async_register_command(hass, cmd)


__all__ = ["XIAOAI_COMMANDS", "async_register"]
