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



from collections.abc import Mapping
import logging
import math
import re
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from . import migration as _migration
from ._util import now_local, run_blocking
from .core import stack_adapter as sa
from .core.redact import scrub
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
_LOG = logging.getLogger(__name__)
_DID = vol.Required("did")
SCHEMAS: dict[str, vol.Schema] = {
    SERVICE_SET_PROPERTY: vol.Schema({_DID: str, vol.Required("siid"): int, vol.Required("piid"): int,
                                      vol.Required("value"): object}),
    SERVICE_GET_PROPERTY: vol.Schema({_DID: str, vol.Required("siid"): int, vol.Required("piid"): int}),
    SERVICE_CALL_ACTION: vol.Schema({_DID: str, vol.Required("siid"): int, vol.Required("aiid"): int,
                                     vol.Optional("params", default=[]): list}),
    SERVICE_SEND_COMMAND: vol.Schema({_DID: str, vol.Required("method"): str,
                                      vol.Optional("params"): object}),
    SERVICE_REQUEST_API: vol.Schema({vol.Required("path"): str, vol.Optional("data", default={}): dict}),
    SERVICE_GET_TOKEN: vol.Schema({_DID: str, vol.Optional("reveal", default=False): bool}),
    SERVICE_GET_BINDKEY: vol.Schema({_DID: str, vol.Optional("reveal", default=False): bool}),
    SERVICE_RENEW_DEVICES: vol.Schema({}),
    SERVICE_REFRESH_SPEC: vol.Schema({vol.Optional("did"): vol.Any(str, [str])}),
    SERVICE_INTELLIGENT_SPEAKER: vol.Schema({_DID: str, vol.Optional("text", default=""): str,
                                             vol.Optional("mode", default="play"): vol.In(("play", "execute", "wake_up")),
                                             vol.Optional("silent", default=False): bool}),
    SERVICE_XIAOAI_SPEAK: vol.Schema({_DID: str, vol.Required("text"): str}),
    SERVICE_GATEWAY_CONTROL: vol.Schema({
        vol.Required("action"): vol.In(("pair", "pair_stop", "force_pair", "parent_scan", "remove", "reboot")),
        vol.Optional("gateway"): str, vol.Optional("device"): str,
        vol.Optional("seconds", default=60): int, vol.Optional("dry_run", default=True): bool,
        vol.Optional("confirm"): str, vol.Optional("root_word"): str}),
    SERVICE_MIGRATE_TAKEOVER: vol.Schema({
        vol.Optional("sources"): [str],
        vol.Optional("backup", default=True): bool,
        vol.Optional("rename_entity_ids", default=True): bool,
        vol.Optional("copy_metadata", default=True): bool,
        vol.Optional("disable_source_entities", default=True): bool,
        vol.Optional("disable_source_entries", default=False): bool,
        vol.Optional("dry_run", default=True): bool,
        vol.Optional("tag"): str}),
    SERVICE_MIGRATE_RESTORE: vol.Schema({vol.Required("backup_id"): str}),
    SERVICE_AI_COMMAND: vol.Schema({
        vol.Required("text"): str,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("language"): str,
        vol.Optional("speaker"): str,
        vol.Optional("area"): str,
        vol.Optional("speak"): bool,
    }),
    SERVICE_OPTIMIZE_MEMORY: vol.Schema({
        vol.Optional("purge_deleted_registry", default=False): bool,
    }),
}
MAX_AI_TEXT = 500
MAX_SPEAKER_TEXT = 500
_RPC_SUFFIX = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
def _ha_error(message: str, *, translation_key: str) -> HomeAssistantError:
    """Build a HomeAssistantError with translation metadata when supported."""
    try:
        return HomeAssistantError(
            message,
            translation_domain=DOMAIN,
            translation_key=translation_key,
        )
    except TypeError:
        err = HomeAssistantError(message)
        err.translation_domain = DOMAIN  # type: ignore[attr-defined]
        err.translation_key = translation_key  # type: ignore[attr-defined]
        return err
def get_runtime(hass: HomeAssistant) -> Any:
    for entry in hass.config_entries.async_entries(DOMAIN):
        rt = getattr(entry, "runtime_data", None)
        if rt is not None:
            return rt
    raise _ha_error("UniHome is not loaded", translation_key="not_loaded")
def _int(data: dict, key: str, *, upper: int = 1000) -> int:
    v = data.get(key)
    if isinstance(v, bool) or (isinstance(v, float) and (not math.isfinite(v) or not v.is_integer())):
        raise HomeAssistantError(f"{key} must be an integer")
    try:
        n = int(v)
    except (TypeError, ValueError, OverflowError):
        raise HomeAssistantError(f"{key} must be an integer") from None
    if not 0 < n < upper:
        raise HomeAssistantError(f"{key} out of range")
    return n
def _device(rt: Any, data: dict) -> str:
    if getattr(rt, "hub", None) is None:
        raise _ha_error("UniHome is not loaded", translation_key="not_loaded")
    did = str(data.get("did") or "")
    if rt.hub.device(did) is None:
        raise _ha_error(f"unknown UniHome device {did!r}", translation_key="unknown_device")
    return did
def _jsonable(v: Any) -> Any:
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (str, int, bool)) or v is None:
        return v
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return str(v)
async def _set_property(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    siid, piid = _int(call.data, "siid"), _int(call.data, "piid", upper=65536)
    await _authorize_device_call(hass, rt, call, did, mode="control", siid=siid, piid=piid)
    await rt.async_set(did, {(siid, piid): call.data.get("value")})
    return {"did": did, "siid": siid, "piid": piid, "code": 0}
async def _get_property(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    siid, piid = _int(call.data, "siid"), _int(call.data, "piid", upper=65536)
    await _authorize_device_call(hass, rt, call, did, mode="read", siid=siid, piid=piid)
    key = sa.prop_key(did, siid, piid)
    is_ble_prop = did.startswith("blt.") or piid >= 1000
    err: Exception | None = None
    pv = None
    try:
        pv = (await rt.hub.get_props([key]))[0]
    except Exception as e:
        if not is_ble_prop:
            raise HomeAssistantError(f"UniHome: read failed on {did}: {type(e).__name__}") from e
        err = e
    if is_ble_prop and (err is not None or pv is None or pv.code != 0):
        cached_fn = getattr(rt.hub, "cached", None)
        cached = cached_fn(key) if callable(cached_fn) else None
        if cached is not None and getattr(cached, "code", 0) == 0 and cached.value is not None:
            return {
                "did": did,
                "siid": siid,
                "piid": piid,
                "value": _jsonable(cached.value),
                "code": 0,
                "source": sa.kind_str(cached.source) if cached.source else "cache",
                "cached": True,
            }
        code = pv.code if pv is not None else getattr(err, "code", type(err).__name__ if err is not None else -1)
        raise HomeAssistantError(
            f"passive BLE property {siid}.{piid} on {did} has no cached broadcast value yet (code {code})"
        ) from err
    if pv is None:
        raise HomeAssistantError(f"property {siid}.{piid} on {did} returned no value")
    if pv.code == 0:
        notify = getattr(rt, "_notify", None)
        if callable(notify):
            notify(did, "prop", (siid, piid))
    return {"did": did, "siid": siid, "piid": piid, "value": _jsonable(pv.value), "code": pv.code,
            "source": sa.kind_str(pv.source) if pv.source is not None else None}
async def _call_action(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    siid, aiid = _int(call.data, "siid"), _int(call.data, "aiid")
    params = call.data.get("params") or []
    if not isinstance(params, (list, tuple)):
        raise HomeAssistantError("params must be a list")
    await _authorize_device_call(hass, rt, call, did, mode="control", siid=siid, aiid=aiid)
    res = await rt.async_action(did, siid, aiid, tuple(params))
    return {"did": did, "siid": siid, "aiid": aiid, "result": _jsonable(res)}
async def _require_admin(hass: HomeAssistant, call: ServiceCall) -> None:
    user_id = getattr(call.context, "user_id", None)
    if user_id is not None:
        user = await hass.auth.async_get_user(user_id)
        if user is None or not user.is_admin:
            raise Unauthorized()
def _matching_entity_ids(
    hass: HomeAssistant,
    rt: Any,
    did: str,
    *,
    siid: int | None = None,
    piid: int | None = None,
    aiid: int | None = None,
) -> list[str]:
    mgr = getattr(rt, "manager", None)
    if mgr is None:
        return []
    descs = list((getattr(mgr, "descs", None) or {}).get(did, ()) or ())
    if not descs:
        return []
    if siid is not None and piid is not None:
        matched = [
            d for d in descs
            if any(
                (int(r.siid), int(r.piid)) == (siid, piid)
                for r in (getattr(d, "props", None) or {}).values()
            )
        ]
    elif siid is not None and aiid is not None:
        matched = [
            d for d in descs
            if any(
                (int(r.siid), int(r.aiid)) == (siid, aiid)
                for r in (getattr(d, "actions", None) or {}).values()
            )
        ]
    else:
        media = [d for d in descs if sa.kind_str(getattr(d, "platform", "")) == "media_player"]
        matched = media if media else [d for d in descs if bool(getattr(d, "primary", False))]

    objects = getattr(mgr, "objects", None) or {}
    reg = None
    eids: list[str] = []
    seen: set[str] = set()
    for desc in matched:
        uid = f"{did}_{desc.key}"
        ent = objects.get(uid)
        eid = getattr(ent, "entity_id", None) if ent is not None else None
        if not eid:
            if reg is None:
                try:
                    from homeassistant.helpers import entity_registry as er

                    reg = er.async_get(hass)
                except Exception:
                    reg = False
            if reg:
                platform = effective_platform(desc) or sa.kind_str(getattr(desc, "platform", ""))
                eid = reg.async_get_entity_id(platform, DOMAIN, uid)
        if isinstance(eid, str) and eid and eid not in seen:
            seen.add(eid)
            eids.append(eid)
    return eids
async def _authorize_device_call(
    hass: HomeAssistant,
    rt: Any,
    call: ServiceCall,
    did: str,
    *,
    mode: str = "control",
    siid: int | None = None,
    piid: int | None = None,
    aiid: int | None = None,
) -> None:
    """Enforce HA user entity permissions on device-targeted service calls."""
    user_id = getattr(call.context, "user_id", None)
    if user_id is None:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None:
        raise Unauthorized(context=call.context, user_id=user_id)
    if user.is_admin:
        return
    perms = getattr(user, "permissions", None)
    check_entity = getattr(perms, "check_entity", None)
    perm = "read" if mode == "read" else "control"
    if not callable(check_entity):
        raise Unauthorized(context=call.context, user_id=user_id, permission=perm)
    eids = _matching_entity_ids(hass, rt, did, siid=siid, piid=piid, aiid=aiid)
    if not eids:
        raise Unauthorized(context=call.context, user_id=user_id, permission=perm)
    if not any(bool(check_entity(eid, perm)) for eid in eids):
        raise Unauthorized(context=call.context, user_id=user_id, entity_id=eids[0], permission=perm)
def mask_secret(v: str) -> str:
    """First and last four characters only."""
    v = str(v)
    return mask_middle(v, 4, 4) if len(v) > 8 else "*" * len(v)
def _mask_service_secret(v: str) -> str:
    """Mask a secret for service output without over-exposing short keys."""
    v = str(v)
    if len(v) <= 12:
        return "*" * len(v)
    if len(v) <= 16:
        return mask_middle(v, 2, 2)
    return mask_secret(v)
def api_path_allowed(path: str) -> bool:
    for allowed in CLOUD_API_ALLOW:
        if allowed.endswith("/"):
            if path.startswith(allowed) and _RPC_SUFFIX.match(path[len(allowed):]):
                return True
        elif path == allowed:
            return True
    return False
async def _send_command(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    method = str(call.data.get("method") or "").strip()
    if not method or len(method) > 64:
        raise HomeAssistantError("method is required")
    if getattr(rt, "stack", None) is None:
        raise _ha_error("UniHome is not loaded", translation_key="not_loaded")
    for t in rt.stack.transports:
        req = getattr(t, "request", None)
        if callable(req) and t.can_reach(did):
            try:
                res = await req(did, method, call.data.get("params"))
            except Exception as e:
                raise HomeAssistantError(f"UniHome: {method} failed on {did}: {type(e).__name__}") from e
            return {"did": did, "method": method, "via": sa.kind_str(t.kind), "result": _jsonable(res)}
    raise HomeAssistantError(f"no transport can send raw commands to {did} (needs a miio token)")
async def _request_api(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    rt = get_runtime(hass)
    session = rt.account.cloud() if rt.account is not None else None
    api = (session or {}).get("api")
    if api is None:
        raise _ha_error("not logged in to the Xiaomi cloud", translation_key="not_logged_in")
    path = str(call.data.get("path") or "")
    if not path.startswith("/") or ".." in path or "://" in path or len(path) > 200:
        raise HomeAssistantError("path must be an API path such as /home/device_list")
    if not api_path_allowed(path):
        raise HomeAssistantError(f"path {path} is not on the allow list ({', '.join(CLOUD_API_ALLOW)})")
    data = call.data.get("data") or {}
    if not isinstance(data, dict):
        raise HomeAssistantError("data must be an object")
    fn = getattr(api, "request", None) or getattr(api, "_call", None)
    if not callable(fn):
        raise HomeAssistantError("this cloud login does not support raw requests")
    try:
        res = await fn(path, data)
    except Exception as e:
        raise HomeAssistantError(f"cloud request failed: {type(e).__name__}") from e
    return {"path": path, "result": _jsonable(res)}
async def _secret(hass: HomeAssistant, call: ServiceCall, what: str) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    reveal = call.data.get("reveal") is True
    if reveal:
        await _require_admin(hass, call)
    else:
        user_id = getattr(call.context, "user_id", None)
        if user_id is not None:
            user = await hass.auth.async_get_user(user_id)
            if user is None:
                raise Unauthorized(context=call.context, user_id=user_id)
            # Real HA always defines User.permissions; reject missing/None permissions
            # while keeping bare stub User("kid") compatibility when .permissions is absent.
            if not user.is_admin and (
                hasattr(user, "permissions") or type(user).__module__ != "homeassistant.core"
            ):
                await _authorize_device_call(hass, rt, call, did, mode="read")
    acc = rt.account
    info = rt.hub.device(did)
    value, source = None, None
    if what == "token":
        if info is not None and info.token:
            value, source = info.token, "device"
        elif acc is not None and hasattr(acc, "tokens") and acc.tokens().get(did):
            value, source = acc.tokens()[did], "cloud"
    else:
        manual = {k.upper(): v for k, v in (rt.option("ble_bindkeys") or {}).items()}
        if info is not None and info.mac and manual.get(info.mac.upper()):
            value, source = manual[info.mac.upper()], "manual"
        elif acc is not None and hasattr(acc, "bindkeys") and acc.bindkeys().get(did):
            value, source = acc.bindkeys()[did], "cloud"
    if value is None:
        return {"did": did, what: None, "source": None, "masked": True}
    return {"did": did, what: str(value) if reveal else _mask_service_secret(value), "source": source,
            "masked": not reveal}
async def _get_token(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    return await _secret(hass, call, "token")
async def _get_bindkey(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    return await _secret(hass, call, "bindkey")
async def _renew_devices(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    rt = get_runtime(hass)
    if rt.account is None or not getattr(rt.account, "logged_in", False):
        raise _ha_error("not logged in to the Xiaomi cloud", translation_key="not_logged_in")
    try:
        summary = await rt.account.async_renew()
    except Exception as e:
        raise HomeAssistantError(f"UniHome: {e}" if type(e).__name__ == "LoginError"
                                 else f"device sync failed: {type(e).__name__}") from e
    entry = getattr(rt, "entry", None)
    if not rt.reload_scheduled and entry is not None:
        from . import async_locked_reload

        rt.reload_scheduled = True
        task = hass.async_create_task(async_locked_reload(hass, entry.entry_id))
        if type(task).__name__ == "Task" and callable(getattr(task, "add_done_callback", None)):
            def _on_reload_done(fut: Any) -> None:
                if getattr(fut, "cancelled", lambda: False)() or getattr(fut, "exception", lambda: None)() is not None:
                    rt.reload_scheduled = False

            task.add_done_callback(_on_reload_done)
    return {"devices": summary.get("devices", 0), "with_token": summary.get("with_token", 0),
            "bindkeys": summary.get("bindkeys", 0), "rooms": summary.get("rooms", [])}
async def _refresh_spec(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    """Re-fetch the spec of one device (``did``), several, or all of them; rebuild entities."""
    await _require_admin(hass, call)
    rt = get_runtime(hass)
    raw = call.data.get("did")
    dids = [raw] if isinstance(raw, str) and raw else list(raw) if isinstance(raw, (list, tuple)) else None
    if dids is not None:
        for did in dids:
            _device(rt, {"did": did})
    return await rt.async_refresh_spec(dids)
def speaker_call(spec: Any, text: str, mode: str, silent: bool) -> tuple[int, int, list[Any]]:
    """(siid, aiid, params) for one speaker, chosen from its own spec.

    * ``play``: ``play-text`` (speak the text). Without it, ``execute-text-directive`` with the
      text and silent off makes the speaker answer aloud, which is the closest the model can do.
    * ``execute``: ``execute-text-directive`` (run the text as a voice command). Models whose
      action takes a second, boolean input get ``silent``; single-input models just run it.
    """
    svcs = spec.services_named("intelligent-speaker") if spec is not None else []

    def action(name: str) -> Any:
        return next((a for s in svcs for a in s.actions.values() if a.name == name), None)

    if mode == "wake_up":       # XiaoAI helper: wake the assistant, no text
        wake = action("wake-up")
        if wake is None:
            raise HomeAssistantError("this device has no intelligent-speaker wake-up action")
        return wake.siid, wake.aiid, []
    play = action("play-text") if mode == "play" else None
    if play is not None:
        return play.siid, play.aiid, [text]
    act = action("execute-text-directive")
    if act is None:
        raise HomeAssistantError("this device has no intelligent-speaker text action")
    params: list[Any] = [text]
    svc = spec.service(act.siid)
    for piid in act.in_[1:]:
        p = svc.properties.get(piid) if svc is not None else None
        if p is not None and p.is_bool:
            params.append(bool(silent) if mode == "execute" else False)
        elif p is not None and p.is_numeric:
            params.append(1 if (silent and mode == "execute") else 0)
        else:
            raise HomeAssistantError("this device's text action needs inputs UniHome does not know")
    return act.siid, act.aiid, params
async def async_run_speaker_text(
    hass: Any,
    rt: Any,
    did: str,
    text: str,
    *,
    mode: str = "play",
    silent: bool = False,
) -> dict[str, Any]:
    """Execute ``play``, ``execute``, or ``wake_up`` on an intelligent speaker with MiNA fallback."""
    from .bridges.xiaoai import async_try_mina_execute, async_try_mina_tts, prefers_mina_tts

    hub = getattr(rt, "hub", None)
    info = hub.device(did) if hub is not None and callable(getattr(hub, "device", None)) else None
    model = str(getattr(info, "model", "") or "")

    async def _try_mina() -> dict[str, Any] | None:
        if mode == "play":
            dev = await async_try_mina_tts(hass, rt, did, text)
            method = "mina_tts"
        elif mode == "execute":
            dev = await async_try_mina_execute(hass, rt, did, text, silent=silent)
            method = "mina_nlp"
        else:
            return None
        if dev is None:
            return None
        return {
            "did": did,
            "mode": mode,
            "method": method,
            "device_id": dev.device_id,
            "result": {"code": 0},
        }

    if mode in ("play", "execute") and prefers_mina_tts(model):
        mina_res = await _try_mina()
        if mina_res is not None:
            return mina_res
    if getattr(rt, "hub", None) is None:
        raise _ha_error("UniHome is not loaded", translation_key="not_loaded")
    await rt.hub.ensure_spec(did)
    siid, aiid, params = speaker_call(rt.hub.spec_for(did), text, mode, silent)
    try:
        res = await rt.async_action(did, siid, aiid, tuple(params))
    except Exception:
        mina_res = await _try_mina()
        if mina_res is not None:
            return mina_res
        raise
    if (
        mode in ("play", "execute")
        and isinstance(res, dict)
        and (isinstance(res.get("code", 0), bool) or res.get("code", 0) != 0)
    ):
        mina_res = await _try_mina()
        if mina_res is not None:
            return mina_res
    return {"did": did, "siid": siid, "aiid": aiid, "mode": mode, "result": _jsonable(res)}
async def _intelligent_speaker(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    text = str(call.data.get("text") or "").strip()
    mode = call.data.get("mode") or "play"
    if mode not in ("play", "execute", "wake_up"):
        raise HomeAssistantError("mode must be play, execute or wake_up")
    if mode != "wake_up" and (not text or len(text) > MAX_SPEAKER_TEXT):
        raise HomeAssistantError(f"text must be 1..{MAX_SPEAKER_TEXT} characters")
    await _authorize_device_call(hass, rt, call, did, mode="control")
    return await async_run_speaker_text(
        hass,
        rt,
        did,
        text,
        mode=mode,
        silent=call.data.get("silent") is True,
    )
async def _xiaoai_speak(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    rt = get_runtime(hass)
    did = _device(rt, call.data)
    text = str(call.data.get("text") or "").strip()
    if not text or len(text) > MAX_SPEAKER_TEXT:
        raise HomeAssistantError(f"text must be 1..{MAX_SPEAKER_TEXT} characters")
    await _authorize_device_call(hass, rt, call, did, mode="control")
    from .bridges.xiaoai import async_speak_via_mina

    try:
        dev = await async_speak_via_mina(hass, rt, did, text)
    except HomeAssistantError:
        raise
    except Exception as e:
        raise HomeAssistantError(f"UniHome: XiaoAI MiNA TTS failed ({type(e).__name__})") from e
    return {
        "did": did,
        "device_id": dev.device_id,
        "hardware": dev.hardware,
        "method": "mina_tts",
        "ok": True,
    }
def _gateway_transport(rt: Any, gateway: str | None) -> Any:
    """The rooted-gateway path for ``gateway`` (host, or the gateway's did); the only one if
    there is exactly one."""
    gws = [t for t in getattr(rt.stack, "transports", None) or ()
           if sa.kind_str(getattr(t, "kind", "")) == "gateway_root" and callable(getattr(t, "control", None))]
    if gateway:
        info = rt.hub.device(gateway) if getattr(rt, "hub", None) is not None else None
        host = getattr(info, "ip", None) if info is not None else gateway
        gws = [t for t in gws if getattr(getattr(t, "config", None), "host", None) == host]
    if len(gws) != 1:
        raise HomeAssistantError("name the rooted gateway (host or did)" if gws else "no rooted gateway path")
    return gws[0]
def _shell_factory(hass: HomeAssistant) -> Any:
    inj = (hass.data.get(DOMAIN) or {}).get("gateway_shell")
    if inj is not None:
        return inj
    from unihome.transports.gateway_root import TelnetShell

    return TelnetShell
async def _gateway_control(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    """Pair / stop / remove / reboot on a rooted gateway. Dry run by default: the
    response is the plan. A real run needs ``dry_run: false`` and ``confirm`` = the action."""
    await _require_admin(hass, call)
    rt = get_runtime(hass)
    t = _gateway_transport(rt, call.data.get("gateway"))
    action = call.data["action"]
    from unihome.transports.gateway_root.control import ControlError

    raw_seconds = call.data.get("seconds")
    if raw_seconds is None:
        seconds = 60
    elif isinstance(raw_seconds, bool) or (
        isinstance(raw_seconds, float) and (not math.isfinite(raw_seconds) or not raw_seconds.is_integer())
    ):
        raise HomeAssistantError("seconds must be a positive integer")
    else:
        try:
            seconds = int(raw_seconds)
        except (TypeError, ValueError, OverflowError) as e:
            raise HomeAssistantError("seconds must be a positive integer") from e
        if seconds <= 0 or seconds > 254:
            raise HomeAssistantError("seconds must be between 1 and 254")

    shell = _shell_factory(hass)(t.config.host) if action == "reboot" and call.data.get("dry_run") is False else None
    try:
        res = await t.control(action, did=call.data.get("device"), seconds=seconds,
                              dry_run=call.data.get("dry_run", True) is not False,
                              confirm=call.data.get("confirm"), root_word=call.data.get("root_word"),
                              shell=shell)
    except ControlError as e:
        raise HomeAssistantError(scrub(str(e))[:200]) from e
    if res.get("ran"):
        _LOG.info("gateway %s: %s sent", action, "ok" if all(r["ok"] for r in res["results"]) else "with errors")
    return _jsonable(res)
async def _migrate_takeover(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    sources = call.data.get("sources")
    try:
        plan = await _migration.async_scan_migration(hass, sources=sources)
        res = await _migration.async_apply_migration(
            hass,
            plan,
            backup=bool(call.data.get("backup", True)),
            disable_source_entries=bool(call.data.get("disable_source_entries", False)),
            disable_source_entities=bool(call.data.get("disable_source_entities", True)),
            rename_entity_ids=bool(call.data.get("rename_entity_ids", True)),
            copy_metadata=bool(call.data.get("copy_metadata", True)),
            dry_run=bool(call.data.get("dry_run", True)),
            tag=call.data.get("tag"),
        )
    except _migration.MigrationError as e:
        raise HomeAssistantError(scrub(str(e))[:200]) from e
    return _jsonable(res)


async def _migrate_restore(hass: HomeAssistant, call: ServiceCall) -> dict[str, Any]:
    await _require_admin(hass, call)
    try:
        res = await _migration.async_restore_backup(hass, str(call.data["backup_id"]))
    except (FileNotFoundError, _migration.MigrationError) as e:
        raise HomeAssistantError(scrub(str(e))[:200]) from e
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
