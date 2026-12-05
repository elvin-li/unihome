"""Panel WebSocket commands: devices, status, logs, push, settings, path pins, filters, display, customizes."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ._util import run_blocking as _run_blocking
from ._util import update_entry_options
from .const import LOG_BUFFER
from .settings import SettingsError, apply_flat, flat_options, hidden_tabs_from_options, schema
from .ws_common import _fail, _need_rt, MAX_DID


@websocket_api.websocket_command({vol.Required("type"): "unihome/devices"})
@websocket_api.require_admin
@callback
def ws_devices(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], rt.devices_payload())


@websocket_api.websocket_command({vol.Required("type"): "unihome/status"})
@websocket_api.require_admin
@callback
def ws_status(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], rt.status_payload())


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/logs",
    vol.Optional("limit"): int,
})
@websocket_api.require_admin
@callback
def ws_logs(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    limit = msg.get("limit")
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) else 200
    limit = max(1, min(limit, LOG_BUFFER))
    connection.send_result(msg["id"], {"lines": list(rt.logs.records)[-limit:]})


@websocket_api.websocket_command({vol.Required("type"): "unihome/subscribe"})
@websocket_api.require_admin
@callback
def ws_subscribe(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return

    @callback
    def _push(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    prev = connection.subscriptions.pop(msg["id"], None)
    if callable(prev):
        prev()
    connection.subscriptions[msg["id"]] = rt.panel_subscribe(_push)
    connection.send_result(msg["id"])


# ------------------------------------------------------------------ settings

@websocket_api.websocket_command({vol.Required("type"): "unihome/settings_get"})
@websocket_api.require_admin
@callback
def ws_settings_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], {"options": flat_options(dict(rt.entry.options)),
                                           "schema": schema(), "mode": rt.entry.data.get("mode")})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/settings_set",
    vol.Required("options"): dict,
})
@websocket_api.require_admin
@callback
def ws_settings_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        new = apply_flat(msg.get("options"), dict(rt.entry.options))
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    # the update listener rebuilds the stack when a stack setting changed
    hass.config_entries.async_update_entry(rt.entry, options=new)
    connection.send_result(msg["id"], {"options": flat_options(new), "hidden_tabs": hidden_tabs_from_options(new)})


# ------------------------------------------------------------------ path pin

@websocket_api.websocket_command({
    vol.Required("type"): "unihome/path_set",
    vol.Required("did"): str,
    vol.Required("path"): vol.Any(str, None),
})
@websocket_api.require_admin
@callback
def ws_path_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Pin a device to one router path (``path``) or back to automatic choice (``null``)."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did, path = msg.get("did"), msg.get("path")
    if not isinstance(did, str) or not 0 < len(did) <= MAX_DID or rt.hub.device(did) is None:
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    if path is not None and not isinstance(path, str):
        connection.send_error(msg["id"], "invalid_format", "path must be a path name or null")
        return
    if path:
        names = {p["name"] for p in rt.device_payload(did)["paths"]}
        if path not in names:
            connection.send_error(msg["id"], "invalid_path", "this path cannot reach the device")
            return
    if not rt.can_pin():
        connection.send_error(msg["id"], "not_supported", "this UniHome core cannot pin paths yet")
        return
    pins = {k: v for k, v in (rt.options.get("pins") or {}).items() if k != did}
    if path:
        pins[did] = path
    # "pins" is a live key: the update listener applies it without rebuilding the stack
    update_entry_options(hass, rt.entry, pins=pins)
    rt.apply_pins()
    connection.send_result(msg["id"], {"did": did, "path": path or None})


# ------------------------------------------------------------------ import filters (P0-5)

def _filters_body(rt: Any, f: dict[str, Any]) -> dict[str, Any]:
    from . import filters as flt

    devs = list(rt.hub.devices.values())
    mnames_fn = getattr(rt, "model_names_map", None)
    mnames = mnames_fn(d.model for d in devs if getattr(d, "model", None)) if callable(mnames_fn) else None
    lang_fn = getattr(rt, "_ui_lang", None)
    lang = lang_fn() if callable(lang_fn) else "zh"
    return {
        "filters": f,
        "choices": flt.choices(devs, model_names=mnames, lang=lang),
        "preview": flt.preview(devs, f),
    }


@websocket_api.websocket_command({vol.Required("type"): "unihome/filters_get"})
@websocket_api.require_admin
@callback
def ws_filters_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Stored filters, the values each picker offers, and how many devices pass now."""
    rt = _need_rt(hass, connection, msg)
    if rt is not None:
        connection.send_result(msg["id"], _filters_body(rt, rt.filters))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/filters_preview",
    vol.Required("filters"): dict,
})
@websocket_api.require_admin
@callback
def ws_filters_preview(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Matching count for a draft, before saving. Changes nothing."""
    from . import filters as flt

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    connection.send_result(msg["id"], flt.preview(rt.hub.devices.values(), f))


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/filters_set",
    vol.Required("filters"): dict,
})
@websocket_api.require_admin
@callback
def ws_filters_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Store the filters. ``filters`` is a live key: applied without a reload or HA restart."""
    from . import filters as flt

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    update_entry_options(hass, rt.entry, filters=f)
    connection.send_result(msg["id"], {"filters": f, "preview": flt.preview(rt.hub.devices.values(), f)})


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/spec_refresh",
    vol.Optional("did"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_spec_refresh(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """P1-12: re-fetch the spec of one device (``did``) or of all devices and rebuild entities."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did = msg.get("did")
    if did is not None and (not isinstance(did, str) or not 0 < len(did) <= MAX_DID or rt.hub.device(did) is None):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    try:
        res = await rt.async_refresh_spec([did] if did else None)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/display_set",
    vol.Required("did"): str,
    vol.Required("key"): str,
    vol.Required("options"): dict,
})
@websocket_api.require_admin
@callback
def ws_display_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """P1-11: display options of one entity (binary as text/bool, cover dead zone / reverse).
    ``display`` is a live key: applied without a reload."""
    from . import display as disp
    from .stack_adapter import kind_str

    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    did, key = msg.get("did"), msg.get("key")
    key = key.removesuffix(disp.TEXT_SUFFIX) if isinstance(key, str) else key
    # in "text" mode only the text twin (key + "_text") exists; it carries the binary's options
    desc = next((d for d in rt.manager.descs.get(did, ()) if d.key in (key, f"{key}{disp.TEXT_SUFFIX}")
                 and d.key.removesuffix(disp.TEXT_SUFFIX) == key), None) if isinstance(did, str) else None
    if desc is None:
        connection.send_error(msg["id"], "not_found", "unknown entity")
        return
    try:
        body = disp.normalize_one(kind_str(desc.platform), msg.get("options"))
    except disp.DisplayError as e:
        connection.send_error(msg["id"], "invalid_display", str(e))
        return
    uid = f"{did}_{key}"
    current = disp.stored(rt.entry.options)
    if body:
        current[uid] = body
    else:
        current.pop(uid, None)
    if len(current) > disp.MAX_ENTRIES:
        connection.send_error(msg["id"], "invalid_display", "too many display options")
        return
    update_entry_options(hass, rt.entry, display=current)
    connection.send_result(msg["id"], {"did": did, "key": key,
                                       "display": disp.effective(kind_str(desc.platform), body)})


@websocket_api.websocket_command({vol.Required("type"): "unihome/customizes_get"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_get(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Return shipped/market model catalog summary, loaded models with spec links, and user rules."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.core.customizes.catalog import market_catalog_summary
    from unihome.core.customizes.store import get_user_customizes, load_customizes, shipped_summary
    from unihome.core.spec import spec_page_url

    opt_user = dict(rt.option("customizes") or {})

    def _load() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], Any]:
        u = get_user_customizes() or opt_user
        return shipped_summary(), market_catalog_summary(), u, load_customizes(u)

    try:
        summary, market, user, cz = await _run_blocking(hass, _load)
    except Exception as e:
        _fail(connection, msg, e)
        return
    shipped_models = set(summary["models"])
    user_prefixes = {k.partition(":")[0] for k in user}
    pname_fn = getattr(rt, "product_name", None)
    by_model: dict[str, dict[str, Any]] = {}
    for _did, info in rt.hub.devices.items():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = by_model.get(model)
        if rec is None:
            pname = pname_fn(model) if callable(pname_fn) else ""
            rec = by_model[model] = {
                "model": model,
                "name": pname or str(getattr(info, "name", "") or model),
                "count": 0,
                "spec_url": spec_page_url(model, getattr(info, "urn", None)) or f"https://home.miot-spec.com/spec/{model}",
                "has_shipped": model in shipped_models or cz.has_model(model),
                "has_user": model in user or model in user_prefixes,
                "effective": cz.model_options(model),
            }
        rec["count"] += 1
    connection.send_result(msg["id"], {
        "shipped": summary,
        "market": market,
        "user": user,
        "loaded_models": sorted(by_model.values(), key=lambda x: x["model"]),
    })


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/customizes_search",
    vol.Optional("query", default=""): str,
    vol.Optional("limit", default=60): int,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_search(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Search across the full bundled MIoT market model catalog and shipped/user rules."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    from unihome.core.customizes.catalog import search_market_models
    from unihome.core.customizes.store import get_user_customizes, shipped_summary

    query = str(msg.get("query") or "")
    raw_limit = msg.get("limit", 60)
    limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 60
    limit = max(1, min(limit, 200))
    opt_user = dict(rt.option("customizes") or {})
    pname_fn = getattr(rt, "product_name", None)
    loaded: dict[str, dict[str, Any]] = {}
    for _did, info in rt.hub.devices.items():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = loaded.get(model)
        if rec is None:
            pname = pname_fn(model) if callable(pname_fn) else ""
            rec = loaded[model] = {"count": 0, "name": pname or str(getattr(info, "name", "") or model)}
        rec["count"] += 1

    def _search() -> dict[str, Any]:
        u = get_user_customizes() or opt_user
        user_models = {k.partition(":")[0] for k in u}
        sh = shipped_summary()
        return search_market_models(
            query,
            limit=limit,
            shipped_models=sh["models"],
            user_models=user_models,
            loaded=loaded,
        )

    try:
        res = await _run_blocking(hass, _search)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command({
    vol.Required("type"): "unihome/customizes_set",
    vol.Required("customizes"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_customizes_set(hass: HomeAssistant, connection: Any, msg: dict) -> None:
    """Validate and apply per-model user customizes rules live."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return
    raw = msg.get("customizes")
    if not isinstance(raw, dict) or len(raw) > 512:
        connection.send_error(msg["id"], "invalid_settings", "customizes must be a mapping (<= 512 entries)")
        return
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or len(key) > 128 or not isinstance(v, dict):
            connection.send_error(msg["id"], "invalid_settings", f"invalid customizes rule for {k!r}")
            return
        if v:
            clean[key] = dict(v)
    try:
        rebuilt = await rt.async_apply_customizes(clean)
        update_entry_options(hass, rt.entry, customizes=clean)
    except Exception as e:
        _fail(connection, msg, e)
        return
    connection.send_result(msg["id"], {"ok": True, "user": clean, "rebuilt": rebuilt})
