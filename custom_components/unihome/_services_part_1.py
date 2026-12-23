# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import services as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
    if isinstance(v, bool):
        raise HomeAssistantError(f"{key} must be an integer")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise HomeAssistantError(f"{key} must be an integer") from None
    if not 0 < n < upper:
        raise HomeAssistantError(f"{key} out of range")
    return n
def _device(rt: Any, data: dict) -> str:
    did = str(data.get("did") or "")
    if rt.hub.device(did) is None:
        raise _ha_error(f"unknown UniHome device {did!r}", translation_key="unknown_device")
    return did
def _jsonable(v: Any) -> Any:
    if isinstance(v, (str, int, float, bool)) or v is None:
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
    if pv is not None and pv.code == 0:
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
    if not rt.reload_scheduled:
        from . import async_locked_reload

        rt.reload_scheduled = True
        hass.async_create_task(async_locked_reload(hass, rt.entry.entry_id))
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
        info = rt.hub.device(gateway)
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
    elif isinstance(raw_seconds, bool):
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
        raise HomeAssistantError(str(e)) from e
    if res.get("ran"):
        _LOG.info("gateway %s: %s sent", action, "ok" if all(r["ok"] for r in res["results"]) else "with errors")
    return _jsonable(res)
