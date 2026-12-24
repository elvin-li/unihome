# ruff: noqa: E402, F401, F811, F821, F822
"""HA services with responses.

* ``set_property`` / ``get_property`` / ``call_action``: through the running stack
  (core Hub -> router -> fastest transport), spec checked.
* ``send_command``: raw miio method on a transport that offers ``request`` (admins only).
* ``request_api``: one allow-listed Xiaomi cloud API path (admins only).
* ``get_token`` / ``get_bindkey``: masked unless ``reveal: true`` (revealing needs an admin).
* ``renew_devices``: re-run the cloud account sync and reload the entry (admins only).
* ``ai_command``: plain-word command through UniHome AI (admins only). Runs the safe steps of
  the plan on devices allowed for AI (or nothing with ``dry_run``); risky steps wait for a
  confirm in the panel. Returns the plan.

A service called by HA itself (automation, script; no user in the context) counts as trusted.
Secrets are never logged.
"""
from __future__ import annotations

from ._split_loader import load_split_part as _load_split_part


from collections.abc import Mapping
import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from . import migration as _migration
from ._util import now_local, run_blocking
from .core import stack_adapter as sa
from .entity import effective_platform
from .const import (
    CLOUD_API_ALLOW,
    SERVICE_AI_COMMAND,
    DOMAIN,
    SERVICE_CALL_ACTION,
    SERVICE_GATEWAY_CONTROL,
    SERVICE_GET_BINDKEY,
    SERVICE_GET_PROPERTY,
    SERVICE_GET_TOKEN,
    SERVICE_INTELLIGENT_SPEAKER,
    SERVICE_MIGRATE_RESTORE,
    SERVICE_MIGRATE_TAKEOVER,
    SERVICE_OPTIMIZE_MEMORY,
    SERVICE_REFRESH_SPEC,
    SERVICE_RENEW_DEVICES,
    SERVICE_REQUEST_API,
    SERVICE_SEND_COMMAND,
    SERVICE_SET_PROPERTY,
    SERVICE_XIAOAI_SPEAK,
    SERVICES,
)
from .core.redact import mask_middle
_load_split_part('_services_part_1', globals())
_load_split_part('_services_part_2', globals())


async def _migrate_restore(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    try:
        res = await _migration.async_restore_backup(hass, str(call.data["backup_id"]))
    except (FileNotFoundError, _migration.MigrationError) as e:
        raise HomeAssistantError(str(e)) from e
    return _jsonable(res)


def _resolve_speaker_target(
    hass: HomeAssistant,
    rt: Any,
    ai: Any,
    speaker: str,
    area: str,
) -> Any:
    """Resolve an explicit ``speaker`` or auto-resolve a room speaker from ``area``."""
    from unihome.ai.voice import KIND_MEDIA_PLAYER, KIND_XIAOAI, VoiceTarget

    if speaker:
        if speaker.startswith("media_player."):
            return VoiceTarget(KIND_MEDIA_PLAYER, speaker)
        cands = ai.voice.candidates()
        for p in cands.get("media_players") or ():
            if speaker.casefold() in (str(p.get("id") or "").casefold(), str(p.get("name") or "").casefold()):
                return VoiceTarget(KIND_MEDIA_PLAYER, str(p["id"]), str(p.get("name") or ""))
        for x in cands.get("xiaoai") or ():
            if speaker.casefold() in (str(x.get("did") or "").casefold(), str(x.get("name") or "").casefold()):
                return VoiceTarget(KIND_XIAOAI, str(x["did"]), str(x.get("name") or ""))
        return VoiceTarget(KIND_XIAOAI, speaker)

    if not area:
        return None

    area_low = area.casefold()
    area_ids: set[str] = set()
    ent_reg = dev_reg = None
    try:
        from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

        area_reg = ar.async_get(hass)
        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
        for a in (getattr(area_reg, "areas", None) or {}).values():
            aid = str(getattr(a, "id", "") or "")
            aname = str(getattr(a, "name", "") or "")
            if aid == area or aname.casefold() == area_low:
                area_ids.add(aid)
    except Exception:
        ent_reg = dev_reg = None

    def _matches_area(eid: str | None, did: str | None, name: str) -> bool:
        if ent_reg is not None and eid:
            ent = ent_reg.async_get(eid)
            if ent is not None:
                if getattr(ent, "area_id", None) in area_ids:
                    return True
                dev_id = getattr(ent, "device_id", None)
                if dev_reg is not None and dev_id:
                    dev = dev_reg.async_get(dev_id)
                    if dev is not None and getattr(dev, "area_id", None) in area_ids:
                        return True
        if dev_reg is not None and did:
            from .runtime import get_device_by_did

            ha_dev = get_device_by_did(dev_reg, did, getattr(getattr(rt, "entry", None), "entry_id", None))
            if ha_dev is not None and getattr(ha_dev, "area_id", None) in area_ids:
                return True
        return bool(name and area_low in name.casefold())

    for tg in ai.voice.cfg.targets:
        eid = tg.id if tg.kind == KIND_MEDIA_PLAYER else None
        did = tg.id if tg.kind == KIND_XIAOAI else None
        if _matches_area(eid, did, tg.name):
            return tg

    cands = ai.voice.candidates()
    for p in cands.get("media_players") or ():
        pid = str(p.get("id") or "")
        pname = str(p.get("name") or "")
        if pid and _matches_area(pid, None, pname):
            return VoiceTarget(KIND_MEDIA_PLAYER, pid, pname)
    for x in cands.get("xiaoai") or ():
        xdid = str(x.get("did") or "")
        xname = str(x.get("name") or "")
        if xdid and _matches_area(None, xdid, xname):
            return VoiceTarget(KIND_XIAOAI, xdid, xname)
    return None


def _sanitize_area(raw: Any) -> str:
    """Strip control characters/newlines and bound length before prompt injection."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    return re.sub(r"\s+", " ", cleaned)[:64]


def _known_voice_target_ids(ai: Any) -> set[str]:
    known: set[str] = set()
    voice = getattr(ai, "voice", None)
    if voice is None:
        return known
    for tg in getattr(getattr(voice, "cfg", None), "targets", ()) or ():
        tid = str(getattr(tg, "id", "") or "").strip()
        if tid:
            known.add(tid)
    cands_fn = getattr(voice, "candidates", None)
    if callable(cands_fn):
        try:
            cands = cands_fn()
        except Exception:
            cands = None
        if isinstance(cands, Mapping):
            for p in cands.get("media_players") or ():
                if isinstance(p, Mapping):
                    pid = str(p.get("id") or "").strip()
                    if pid:
                        known.add(pid)
            for x in cands.get("xiaoai") or ():
                if isinstance(x, Mapping):
                    xdid = str(x.get("did") or "").strip()
                    if xdid:
                        known.add(xdid)
    return known


async def _authorize_non_admin_ai_call(
    hass: HomeAssistant,
    rt: Any,
    call: ServiceCall,
    ai: Any,
    user: Any,
    *,
    target: Any,
    explicit_speaker: bool,
    dry_run: bool,
) -> Any:
    """Enforce HA entity permissions for non-admin ``ai_command`` devices and speakers."""
    user_id = getattr(call.context, "user_id", None)
    enforce_perms = hasattr(user, "permissions") or type(user).__module__ != "homeassistant.core"
    if not enforce_perms:
        if explicit_speaker and target is not None and target.id not in _known_voice_target_ids(ai):
            raise Unauthorized(context=call.context, user_id=user_id, permission="control")
        return target

    perms = getattr(user, "permissions", None)
    check_entity = getattr(perms, "check_entity", None)
    if not callable(check_entity):
        raise Unauthorized(context=call.context, user_id=user_id, permission="control")

    raw_allowed = getattr(ai, "_allowed", None)
    if raw_allowed is None:
        raw_allowed = (getattr(ai, "cfg", None) or {}).get("allowed")
    dev_mode = "read" if dry_run else "control"
    for did in raw_allowed or ():
        await _authorize_device_call(hass, rt, call, str(did), mode=dev_mode)

    if target is None:
        return None

    from unihome.ai.voice import KIND_MEDIA_PLAYER

    if getattr(target, "kind", None) == KIND_MEDIA_PLAYER:
        if not bool(check_entity(target.id, "control")):
            if explicit_speaker:
                raise Unauthorized(
                    context=call.context,
                    user_id=user_id,
                    entity_id=target.id,
                    permission="control",
                )
            return None
        return target

    try:
        await _authorize_device_call(hass, rt, call, str(target.id), mode="control")
    except Unauthorized:
        if explicit_speaker:
            raise
        return None
    return target


async def _authorize_ai_command(hass: HomeAssistant, call: ServiceCall) -> tuple[Any, Any, Any]:
    """Allow admins, or non-admin household Shortcuts only when ``allow_non_admin_service`` is on."""
    user_id = getattr(call.context, "user_id", None)
    user = None
    if user_id is not None:
        user = await hass.auth.async_get_user(user_id)
        if user is None:
            raise Unauthorized(context=call.context, user_id=user_id)
    try:
        rt = get_runtime(hass)
    except HomeAssistantError:
        if user is not None and not user.is_admin:
            raise Unauthorized(context=call.context, user_id=user_id) from None
        raise
    ai = getattr(rt, "ai", None)
    if user is not None and not user.is_admin:
        allow_non_admin = bool(getattr(ai, "cfg", {}).get("allow_non_admin_service", False)) if ai is not None else False
        if not allow_non_admin:
            ai_opt = (getattr(getattr(rt, "entry", None), "options", None) or {}).get("ai")
            if isinstance(ai_opt, dict):
                allow_non_admin = bool(ai_opt.get("allow_non_admin_service", False))
        if not allow_non_admin:
            raise Unauthorized(context=call.context, user_id=user_id)
    return rt, ai, user


async def _ai_command(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    from .ai.voice import speak_override

    rt, ai, user = await _authorize_ai_command(hass, call)
    if ai is None:
        raise HomeAssistantError("UniHome AI is not available")
    text = call.data.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_AI_TEXT:
        raise HomeAssistantError(f"text must be 1..{MAX_AI_TEXT} characters")
    lang = call.data.get("language") or getattr(rt, "language", "en")
    area = _sanitize_area(call.data.get("area"))
    speaker_raw = str(call.data.get("speaker") or "").strip()
    speak_opt = call.data.get("speak")
    dry_run = call.data.get("dry_run", False) is True
    context_note = ""
    if area:
        context_note = f"Time: {now_local().strftime('%Y-%m-%d %H:%M (%a)')}; Area: {area}"
    target = (
        _resolve_speaker_target(hass, rt, ai, speaker_raw, area)
        if speak_opt is not False and (speaker_raw or area)
        else None
    )
    if user is not None and not user.is_admin:
        target = await _authorize_non_admin_ai_call(
            hass,
            rt,
            call,
            ai,
            user,
            target=target,
            explicit_speaker=bool(speaker_raw),
            dry_run=dry_run,
        )
    eff_speak: bool | None = speak_opt if isinstance(speak_opt, bool) else (True if speaker_raw else None)
    with speak_override(eff_speak, target):
        res = await ai.command(
            text,
            lang=str(lang)[:16],
            source="service",
            dry_run=dry_run,
            context_note=context_note,
        )
    return _jsonable(res)


async def _optimize_memory(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    rt = get_runtime(hass)

    def _load_opt() -> Any:
        from .ecosystems.system_optimizer import async_apply_ha_optimization

        return async_apply_ha_optimization

    apply_opt = await run_blocking(hass, _load_opt)
    res = await apply_opt(
        hass,
        rt,
        {
            "trim_memory": True,
            "purge_deleted_registry": bool(call.data.get("purge_deleted_registry", False)),
        },
    )
    return _jsonable(res)


HANDLERS = {
    SERVICE_SET_PROPERTY: (_set_property, SupportsResponse.OPTIONAL),
    SERVICE_GET_PROPERTY: (_get_property, SupportsResponse.ONLY),
    SERVICE_CALL_ACTION: (_call_action, SupportsResponse.OPTIONAL),
    SERVICE_SEND_COMMAND: (_send_command, SupportsResponse.OPTIONAL),
    SERVICE_REQUEST_API: (_request_api, SupportsResponse.OPTIONAL),
    SERVICE_GET_TOKEN: (_get_token, SupportsResponse.ONLY),
    SERVICE_GET_BINDKEY: (_get_bindkey, SupportsResponse.ONLY),
    SERVICE_RENEW_DEVICES: (_renew_devices, SupportsResponse.OPTIONAL),
    SERVICE_REFRESH_SPEC: (_refresh_spec, SupportsResponse.OPTIONAL),
    SERVICE_INTELLIGENT_SPEAKER: (_intelligent_speaker, SupportsResponse.OPTIONAL),
    SERVICE_XIAOAI_SPEAK: (_xiaoai_speak, SupportsResponse.OPTIONAL),
    SERVICE_GATEWAY_CONTROL: (_gateway_control, SupportsResponse.OPTIONAL),
    SERVICE_MIGRATE_TAKEOVER: (_migrate_takeover, SupportsResponse.OPTIONAL),
    SERVICE_MIGRATE_RESTORE: (_migrate_restore, SupportsResponse.OPTIONAL),
    SERVICE_AI_COMMAND: (_ai_command, SupportsResponse.OPTIONAL),
    SERVICE_OPTIMIZE_MEMORY: (_optimize_memory, SupportsResponse.OPTIONAL),
}


def async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_SET_PROPERTY):
        return
    for name in SERVICES:
        func, supports = HANDLERS[name]

        async def _handler(call: ServiceCall, _f=func, _name=name) -> Any:
            res = await _f(hass, call)
            return res if getattr(call, "return_response", False) else None

        hass.services.async_register(DOMAIN, name, _handler, schema=SCHEMAS[name],
                                     supports_response=supports)


def async_unregister_services(hass: HomeAssistant) -> None:
    for name in SERVICES:
        hass.services.async_remove(DOMAIN, name)
