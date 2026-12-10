"""WebSocket commands for UniHome AI control (the panel's AI page).

All admin only. Inputs are checked here as well as in the schemas. Nothing returned carries
the API key, a prompt or a model reply beyond the validated plan's short ``reply``.

* ``unihome/ai_status``: settings summary, devices with their allow switch and risk class,
  rules, pending confirms, the privacy line.
* ``unihome/ai_settings_get`` / ``unihome/ai_settings_set``: the AI part of the settings form.
* ``unihome/ai_detect``: browse loopback only for an OpenAI-compatible endpoint.
* ``unihome/ai_models``: the endpoint's ``/v1/models``.
* ``unihome/ai_allow``: per-device "允许 AI 控制" switch.
* ``unihome/ai_plan``: plan a command without running anything (preview).
* ``unihome/ai_run``: run a previewed or parked plan; needs ``confirm: true``.
* ``unihome/ai_discard``, ``unihome/ai_audit``, ``unihome/ai_undo``, ``unihome/ai_stop``.
* ``unihome/ai_rules``, ``unihome/ai_rule_compile``, ``unihome/ai_rule_approve``,
  ``unihome/ai_rule_disable``, ``unihome/ai_rule_delete``.
* ``unihome/ai_voice_get`` / ``unihome/ai_voice_set`` / ``unihome/ai_voice_test``: spoken answers
  and steward alerts on chosen speakers, with a test button.
* ``unihome/ai_pipeline_create``: one click "UniHome AI voice pipeline" in HA's Assist.
* ``unihome/ai_voice_audit`` / ``unihome/ai_voice_fix`` / ``unihome/ai_shortcut_recipes``:
  voice readiness audit with entity IDs & HA aliases, one-click alias fixes, and Shortcut recipes.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant

from .common import MAX_DID, _answer, _fail as _common_fail, _need_ident, _need_rt as _need_rt, make_ws_cmd

_LOG = logging.getLogger(__name__)
MAX_TEXT = 500
MAX_ID = MAX_DID
_AI_SCHEMA_CACHE: tuple[Any, list[dict[str, Any]]] | None = None


def _text(connection: Any, msg: dict) -> str | None:
    t = msg.get("text")
    if not isinstance(t, str) or not t.strip() or len(t) > MAX_TEXT:
        connection.send_error(
            msg["id"], "invalid_format", f"text must be 1..{MAX_TEXT} characters"
        )
        return None
    return t


def _ident(connection: Any, msg: dict, key: str) -> str | None:
    return _need_ident(connection, msg, key, max_len=MAX_ID)


def _lang(ai: Any, msg: dict) -> str:
    lang = msg.get("language")
    if isinstance(lang, str) and 0 < len(lang) <= 16:
        return lang
    return str(getattr(ai.rt, "language", "en"))


def _fail(connection: Any, msg: dict, e: Exception) -> None:
    code = getattr(e, "code", None)
    if isinstance(code, str) and code.startswith("ai_"):
        connection.send_error(msg["id"], code, str(e)[:200])
        return
    # Surface errors to the panel without emitting noisy HA log entries.
    _common_fail(connection, msg, e, logger=_LOG, level=logging.DEBUG)


def _ai_settings(ai: Any) -> dict[str, Any]:
    global _AI_SCHEMA_CACHE
    from ..core.settings import AI_FIELDS, flat_options, schema

    raw_opts = ai.rt.entry.options
    try:
        flat = flat_options(raw_opts, keys=AI_FIELDS)
    except TypeError:
        flat = flat_options(dict(raw_opts))
    if _AI_SCHEMA_CACHE is None or _AI_SCHEMA_CACHE[0] is not schema:
        try:
            all_schema = schema(copy=False)
        except TypeError:
            all_schema = schema()
        _AI_SCHEMA_CACHE = (schema, [f for f in all_schema if f["key"] in AI_FIELDS])
    return {
        "options": {k: flat[k] for k in AI_FIELDS},
        "schema": _AI_SCHEMA_CACHE[1],
        "privacy": ai.status()["privacy"],
    }


@make_ws_cmd("unihome/ai_status", pass_rt=True, attr="ai")
def ws_ai_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    ai = rt.ai
    connection.send_result(
        msg["id"],
        {
            **ai.status(),
            "devices": ai.devices(),
            "rule_list": ai.rule_rows(),
            "pending_list": ai.pending_rows(),
        },
    )


@make_ws_cmd("unihome/ai_settings_get", pass_rt=True, attr="ai")
def ws_ai_settings_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], _ai_settings(rt.ai))


@make_ws_cmd("unihome/ai_settings_set", {vol.Required("options"): dict}, pass_rt=True, attr="ai")
def ws_ai_settings_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from ..core.settings import AI_FIELDS, SettingsError, apply_flat

    ai = rt.ai
    opts = msg.get("options")
    if not isinstance(opts, dict) or any(k not in AI_FIELDS for k in opts):
        connection.send_error(msg["id"], "invalid_settings", "only AI settings here")
        return
    try:
        new = apply_flat(opts, dict(ai.rt.entry.options))
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    if new != ai.rt.entry.options:
        hass.config_entries.async_update_entry(ai.rt.entry, options=new)
    ai.apply_options()
    connection.send_result(msg["id"], _ai_settings(ai))


@make_ws_cmd("unihome/ai_detect", pass_rt=True, attr="ai")
async def ws_ai_detect(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    async def _work() -> dict[str, Any]:
        return {"found": await rt.ai.async_detect(force=True)}

    await _answer(connection, msg, _work, fail=_fail)


@make_ws_cmd("unihome/ai_models", pass_rt=True, attr="ai")
async def ws_ai_models(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    ai = rt.ai

    async def _work() -> dict[str, Any]:
        models = await ai.async_models()
        return {"models": models, "model": ai.endpoint()[1]}

    await _answer(connection, msg, _work, fail=_fail)


@make_ws_cmd("unihome/ai_allow", {
    vol.Optional("did"): str,
    vol.Optional("dids"): [str],
    vol.Required("allowed"): bool,
}, pass_rt=True, attr="ai")
def ws_ai_allow(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    ai = rt.ai
    allowed = msg.get("allowed")
    if not isinstance(allowed, bool):
        connection.send_error(msg["id"], "invalid_format", "allowed must be true or false")
        return
    raw_dids = msg.get("dids")
    if raw_dids is not None:
        if (
            not isinstance(raw_dids, list)
            or len(raw_dids) > 1000
            or any(not isinstance(d, str) or not 0 < len(d) <= MAX_ID for d in raw_dids)
        ):
            connection.send_error(
                msg["id"], "invalid_format", "dids must be a list of valid device IDs"
            )
            return
        if allowed and any(ai.hub.device(d) is None for d in raw_dids):
            connection.send_error(msg["id"], "not_found", "unknown device")
            return
        connection.send_result(msg["id"], {"allowed": ai.set_allowed_many(raw_dids, allowed)})
        return
    did = _ident(connection, msg, "did")
    if did is None:
        return
    if allowed and ai.hub.device(did) is None:
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    connection.send_result(msg["id"], {"allowed": ai.set_allowed(did, allowed)})


@make_ws_cmd("unihome/ai_plan", {
    vol.Required("text"): str,
    vol.Optional("language"): str,
}, pass_rt=True, attr="ai")
async def ws_ai_plan(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    ai = rt.ai
    text = _text(connection, msg)
    if text is None:
        return
    await _answer(
        connection,
        msg,
        lambda: ai.command(text, lang=_lang(ai, msg), source="panel", dry_run=True),
        fail=_fail,
    )


@make_ws_cmd("unihome/ai_run", {
    vol.Required("plan_id"): str,
    vol.Required("confirm"): bool,
    vol.Optional("indices"): [int],
}, pass_rt=True, attr="ai")
async def ws_ai_run(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    pid = _ident(connection, msg, "plan_id")
    if pid is None:
        return
    if msg.get("confirm") is not True:
        connection.send_error(
            msg["id"], "confirm_required", "running a plan needs confirm: true"
        )
        return
    idx = msg.get("indices")
    if idx is not None and (
        not isinstance(idx, list) or len(idx) > 20 or any(type(i) is not int for i in idx)
    ):
        connection.send_error(msg["id"], "invalid_format", "indices must be a list of numbers")
        return
    await _answer(
        connection,
        msg,
        lambda: rt.ai.service.confirm(pid, indices=idx),
        ((KeyError, "not_found"),),
        fail=_fail,
    )


@make_ws_cmd("unihome/ai_discard", {vol.Required("plan_id"): str}, pass_rt=True, attr="ai")
def ws_ai_discard(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    pid = _ident(connection, msg, "plan_id")
    if pid is not None:
        connection.send_result(msg["id"], {"discarded": rt.ai.service.discard(pid)})


@make_ws_cmd("unihome/ai_audit", {vol.Optional("limit"): int}, pass_rt=True, attr="ai")
def ws_ai_audit(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    limit = msg.get("limit", 100)
    if type(limit) is not int or not 1 <= limit <= 200:
        limit = 100
    connection.send_result(msg["id"], {"audit": rt.ai.audit_rows(limit)})


@make_ws_cmd("unihome/ai_undo", {vol.Optional("batch"): int}, pass_rt=True, attr="ai")
async def ws_ai_undo(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    batch = msg.get("batch")
    if batch is not None and type(batch) is not int:
        connection.send_error(msg["id"], "invalid_format", "batch must be a number")
        return

    async def _work() -> dict[str, Any]:
        return (await rt.ai.executor.undo(batch)).to_dict()

    await _answer(connection, msg, _work, fail=_fail)


@make_ws_cmd("unihome/ai_stop", pass_rt=True, attr="ai")
def ws_ai_stop(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    rt.ai.stop_all()
    connection.send_result(msg["id"], {"actions_enabled": False})


@make_ws_cmd("unihome/ai_rules", pass_rt=True, attr="ai")
def ws_ai_rules(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], {"rules": rt.ai.rule_rows()})


@make_ws_cmd("unihome/ai_rule_compile", {
    vol.Required("text"): str,
    vol.Optional("language"): str,
}, pass_rt=True, attr="ai")
async def ws_ai_rule_compile(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from unihome.ai.rules import RuleError

    ai = rt.ai
    text = _text(connection, msg)
    if text is None:
        return

    async def _work() -> dict[str, Any]:
        return {"rule": await ai.compile_rule(text, _lang(ai, msg))}

    await _answer(connection, msg, _work, ((RuleError, "invalid_rule"),), fail=_fail)


def _rule_cmd(name: str, fn_name: str) -> Any:
    @make_ws_cmd(f"unihome/{name}", {vol.Required("rule_id"): str}, pass_rt=True, attr="ai")
    def handler(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
        from unihome.ai.rules import RuleError

        ai = rt.ai
        rid = _ident(connection, msg, "rule_id")
        if rid is None:
            return
        try:
            res = getattr(ai, fn_name)(rid)
        except KeyError:
            connection.send_error(msg["id"], "not_found", "unknown rule")
            return
        except RuleError as e:
            connection.send_error(msg["id"], "invalid_rule", str(e)[:200])
            return
        connection.send_result(msg["id"], {"rule": res, "rules": ai.rule_rows()})

    handler.__name__ = f"ws_{name}"
    return handler


ws_ai_rule_approve = _rule_cmd("ai_rule_approve", "approve_rule")
ws_ai_rule_disable = _rule_cmd("ai_rule_disable", "disable_rule")
ws_ai_rule_delete = _rule_cmd("ai_rule_delete", "delete_rule")


@make_ws_cmd("unihome/ai_voice_get", pass_rt=True, attr="ai")
def ws_ai_voice_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], rt.ai.voice.payload())


@make_ws_cmd("unihome/ai_voice_set", {
    vol.Optional("voice"): dict,
    vol.Optional("stt"): dict,
    vol.Optional("tts"): dict,
    vol.Optional("task"): dict,
}, pass_rt=True, attr="ai")
def ws_ai_voice_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from unihome.ai.speech import SpeechError, parse_stt, parse_task, parse_tts
    from unihome.ai.voice import VoiceError, parse_voice

    ai = rt.ai
    keys = ("voice", "stt", "tts", "task")
    if not any(k in msg for k in keys):
        connection.send_error(msg["id"], "invalid_voice", "voice, stt, tts, or task is required")
        return
    cfg_map = getattr(ai, "cfg", None) or {}
    v_cfg = s_cfg = t_cfg = k_cfg = None
    updates: dict[str, Any] = {}
    try:
        if "voice" in msg:
            v_cfg = parse_voice(msg.get("voice"), strict=True)
            updates["voice"] = v_cfg.to_dict()
        if "stt" in msg:
            prev_stt = getattr(ai, "stt_cfg", None) or parse_stt(cfg_map.get("stt"))
            s_cfg = parse_stt(msg.get("stt"), strict=True, prev_key=prev_stt.api_key)
            updates["stt"] = s_cfg.to_store()
        if "tts" in msg:
            prev_tts = getattr(ai, "tts_cfg", None) or parse_tts(cfg_map.get("tts"))
            t_cfg = parse_tts(msg.get("tts"), strict=True, prev_key=prev_tts.api_key)
            updates["tts"] = t_cfg.to_store()
        if "task" in msg:
            prev_task = getattr(ai, "task_cfg", None) or parse_task(cfg_map.get("task"))
            k_cfg = parse_task(
                msg.get("task"),
                strict=True,
                prev_key=prev_task.api_key,
                prev_image_key=prev_task.image_api_key,
            )
            updates["task"] = k_cfg.to_store()
    except (VoiceError, SpeechError) as e:
        connection.send_error(msg["id"], "invalid_voice", str(e)[:200])
        return
    except Exception as e:
        _fail(connection, msg, e)
        return
    changed = ai._update_ai_options(**updates)
    if v_cfg is not None:
        voice = ai.voice
        voice._cfg_raw = dict(updates["voice"])
        voice._cfg_cache = v_cfg
    if s_cfg is not None:
        ai._stt_cfg = s_cfg
    if t_cfg is not None:
        ai._tts_cfg = t_cfg
    if k_cfg is not None:
        ai._task_cfg = k_cfg
    has_listeners = bool(
        getattr(rt.entry, "_update_listeners", None)
        or getattr(rt.entry, "update_listeners", None)
    )
    if (
        (not changed or not has_listeners)
        and any(k in msg for k in ("stt", "tts", "task"))
        and ai.enabled
        and (
            (ai.stt_cfg.enabled and not ai.stt_loaded)
            or (ai.tts_cfg.enabled and not ai.tts_loaded)
            or (ai.task_cfg.enabled and not ai.task_loaded)
        )
    ):
        from .. import _ensure_ai_agent

        ai._spawn(_ensure_ai_agent(hass, rt.entry, rt))
    connection.send_result(msg["id"], ai.voice.payload())


@make_ws_cmd("unihome/ai_voice_test", {vol.Optional("target"): str}, pass_rt=True, attr="ai")
async def ws_ai_voice_test(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    target = msg.get("target")
    if target is not None and (not isinstance(target, str) or not 0 < len(target) <= MAX_ID):
        connection.send_error(msg["id"], "invalid_format", "target must be a saved target id")
        return
    await _answer(
        connection,
        msg,
        lambda: rt.ai.voice.test(target),
        ((KeyError, "not_found"),),
        fail=_fail,
    )


@make_ws_cmd(
    "unihome/ai_pipeline_create",
    {vol.Optional("set_preferred", default=False): bool},
    pass_rt=True,
    attr="ai",
)
async def ws_ai_pipeline_create(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from ..ai.pipeline import PipelineError

    await _answer(
        connection,
        msg,
        lambda: rt.ai.pipeline.create(set_preferred=msg.get("set_preferred") is True),
        ((PipelineError, None),),
        fail=_fail,
    )


@make_ws_cmd("unihome/ai_voice_audit", pass_rt=True, attr="ai")
def ws_ai_voice_audit(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from ..ai.voice_audit import audit_voice_readiness

    connection.send_result(msg["id"], audit_voice_readiness(rt, include_entities=True))


@make_ws_cmd("unihome/ai_voice_fix", {vol.Optional("items"): list}, pass_rt=True, attr="ai")
def ws_ai_voice_fix(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from ..ai.voice_audit import apply_voice_alias_fixes, audit_voice_readiness

    items = msg.get("items")
    if items is not None and (not isinstance(items, list) or len(items) > 200):
        connection.send_error(msg["id"], "invalid_format", "items must be a list of alias fixes")
        return
    try:
        if items is None:
            pre_audit = audit_voice_readiness(rt, include_entities=True)
            res = apply_voice_alias_fixes(hass, rt, None, pre_audit=pre_audit)
            res["audit"] = (
                pre_audit
                if res["count"] == 0
                else audit_voice_readiness(rt, include_entities=True)
            )
        else:
            res = apply_voice_alias_fixes(hass, rt, items)
            res["audit"] = audit_voice_readiness(rt, include_entities=True)
    except ValueError as e:
        connection.send_error(msg["id"], "invalid_format", str(e)[:200])
        return
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)


@make_ws_cmd("unihome/ai_shortcut_recipes", {
    vol.Optional("room"): str,
    vol.Optional("speaker"): str,
}, pass_rt=True, attr="ai")
def ws_ai_shortcut_recipes(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    from ..ai.voice_audit import build_shortcut_recipes

    room = msg.get("room") or ""
    speaker = msg.get("speaker") or ""
    if (
        not isinstance(room, str)
        or len(room) > 64
        or not isinstance(speaker, str)
        or len(speaker) > 80
    ):
        connection.send_error(msg["id"], "invalid_format", "room or speaker is invalid")
        return
    connection.send_result(
        msg["id"], build_shortcut_recipes(hass, rt, room=room, speaker=speaker)
    )


AI_COMMANDS = (
    ws_ai_status, ws_ai_settings_get, ws_ai_settings_set, ws_ai_detect, ws_ai_models,
    ws_ai_allow, ws_ai_plan, ws_ai_run, ws_ai_discard, ws_ai_audit, ws_ai_undo, ws_ai_stop,
    ws_ai_rules, ws_ai_rule_compile, ws_ai_rule_approve, ws_ai_rule_disable, ws_ai_rule_delete,
    ws_ai_voice_get, ws_ai_voice_set, ws_ai_voice_test, ws_ai_pipeline_create,
    ws_ai_voice_audit, ws_ai_voice_fix, ws_ai_shortcut_recipes,
)
