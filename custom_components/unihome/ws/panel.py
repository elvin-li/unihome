"""Panel WebSocket commands: devices, status, logs, settings, path pins, filters, display."""

from __future__ import annotations

from collections.abc import Mapping
import itertools
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .._util import run_blocking as _run_blocking
from .._util import update_entry_options
from ..const import LOG_BUFFER
from ..core.settings import (
    SettingsError,
    apply_flat,
    flat_options,
    hidden_tabs_from_options,
    schema,
)
from .common import MAX_DID, _answer, _fail, make_ws_cmd


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    n = val if isinstance(val, int) and not isinstance(val, bool) else default
    return max(lo, min(n, hi))


def _valid_device(rt: Any, did: Any) -> bool:
    return isinstance(did, str) and 0 < len(did) <= MAX_DID and rt.hub.device(did) is not None


@make_ws_cmd("unihome/devices", pass_rt=True)
def ws_devices(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], rt.devices_payload())


@make_ws_cmd("unihome/status", pass_rt=True)
def ws_status(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(msg["id"], rt.status_payload())


@make_ws_cmd("unihome/logs", {vol.Optional("limit"): int}, pass_rt=True)
def ws_logs(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    limit = _clamp_int(msg.get("limit"), 200, 1, LOG_BUFFER)
    records = rt.logs.records
    n = len(records)
    connection.send_result(msg["id"], {"lines": list(itertools.islice(records, max(0, n - limit), n))})


@make_ws_cmd("unihome/subscribe", pass_rt=True)
def ws_subscribe(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    @callback
    def _push(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    prev = connection.subscriptions.pop(msg["id"], None)
    if callable(prev):
        prev()
    connection.subscriptions[msg["id"]] = rt.panel_subscribe(_push)
    connection.send_result(msg["id"])


# ------------------------------------------------------------------ settings

@make_ws_cmd("unihome/settings_get", pass_rt=True)
def ws_settings_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    connection.send_result(
        msg["id"],
        {
            "options": flat_options(dict(rt.entry.options)),
            "schema": schema(),
            "mode": rt.entry.data.get("mode"),
        },
    )


@make_ws_cmd("unihome/settings_set", {vol.Required("options"): dict}, pass_rt=True)
def ws_settings_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    cur_opts = dict(rt.entry.options)
    cur_flat = flat_options(cur_opts)
    try:
        new = apply_flat(msg.get("options"), cur_opts)
    except SettingsError as e:
        connection.send_error(msg["id"], "invalid_settings", str(e))
        return
    new_flat = flat_options(new)
    cur_aq = cur_opts.get("aqara")
    cur_ai = cur_opts.get("ai")
    secrets_changed = (
        new.get("ble_bindkeys") != (cur_opts.get("ble_bindkeys") or cur_opts.get("bindkeys") or {})
        or (new.get("aqara") or {}).get("lan_password", "")
        != (cur_aq.get("lan_password", "") if isinstance(cur_aq, dict) else "")
        or (new.get("ai") or {}).get("api_key", "")
        != (cur_ai.get("api_key", "") if isinstance(cur_ai, dict) else "")
    )
    if new_flat != cur_flat or secrets_changed:
        # The entry update listener rebuilds the stack when a stack setting changes.
        hass.config_entries.async_update_entry(rt.entry, options=new)
    connection.send_result(
        msg["id"],
        {"options": new_flat, "hidden_tabs": hidden_tabs_from_options(new)},
    )


# ------------------------------------------------------------------ path pin

@make_ws_cmd("unihome/path_set", {
    vol.Required("did"): str,
    vol.Required("path"): vol.Any(str, None),
}, pass_rt=True)
def ws_path_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Pin a device to one router path (``path``) or back to automatic choice (``null``)."""
    did, path = msg.get("did"), msg.get("path")
    if not _valid_device(rt, did):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    if path is not None and not isinstance(path, str):
        connection.send_error(msg["id"], "invalid_format", "path must be a path name or null")
        return
    if path:
        route_state_fn = getattr(rt, "_device_route_state", None)
        if callable(route_state_fn):
            paths = route_state_fn(did, rt.hub.device(did))[0]["paths"]
        else:
            state_fn = getattr(rt, "device_state_payload", None) or rt.device_payload
            paths = state_fn(did)["paths"]
        matched = next((p for p in paths if p.get("name") == path), None)
        if matched is None:
            connection.send_error(msg["id"], "invalid_path", "this path cannot reach the device")
            return
        if matched.get("routable") is False:
            connection.send_error(msg["id"], "invalid_path", "this fallback path is managed by Home Assistant")
            return
    if not rt.can_pin():
        connection.send_error(msg["id"], "not_supported", "this UniHome core cannot pin paths yet")
        return
    cur_pins = rt.option("pins") or {}
    pins = {k: v for k, v in cur_pins.items() if k != did}
    if path:
        pins[did] = path
    if pins != dict(cur_pins):
        # "pins" is a live key: the update listener applies it without rebuilding the stack
        update_entry_options(hass, rt.entry, pins=pins)
        rt.apply_pins()
    connection.send_result(msg["id"], {"did": did, "path": path or None})


# ------------------------------------------------------------------ import filters

def _filters_body(rt: Any, f: dict[str, Any]) -> dict[str, Any]:
    from ..core import filters as flt

    devs = list(rt.hub.devices.values())
    mnames_fn = getattr(rt, "model_names_map", None)
    mnames = (
        mnames_fn(d.model for d in devs if getattr(d, "model", None))
        if callable(mnames_fn)
        else None
    )
    lang_fn = getattr(rt, "_ui_lang", None)
    lang = lang_fn() if callable(lang_fn) else "zh"
    return {
        "filters": f,
        "choices": flt.choices(devs, model_names=mnames, lang=lang),
        "preview": flt.preview(devs, f),
    }


@make_ws_cmd("unihome/filters_get", pass_rt=True)
def ws_filters_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Stored filters, the values each picker offers, and how many devices pass now."""
    connection.send_result(msg["id"], _filters_body(rt, rt.filters))


@make_ws_cmd("unihome/filters_preview", {vol.Required("filters"): dict}, pass_rt=True)
def ws_filters_preview(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Matching count for a draft, before saving. Changes nothing."""
    from ..core import filters as flt

    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    connection.send_result(msg["id"], flt.preview(rt.hub.devices.values(), f))


@make_ws_cmd("unihome/filters_set", {vol.Required("filters"): dict}, pass_rt=True)
def ws_filters_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Store the filters. ``filters`` is a live key: applied without a reload or HA restart."""
    from ..core import filters as flt

    try:
        f = flt.normalize(msg.get("filters"))
    except flt.FilterError as e:
        connection.send_error(msg["id"], "invalid_filters", str(e))
        return
    update_entry_options(hass, rt.entry, filters=f)
    connection.send_result(
        msg["id"], {"filters": f, "preview": flt.preview(rt.hub.devices.values(), f)}
    )


@make_ws_cmd("unihome/spec_refresh", {vol.Optional("did"): str}, pass_rt=True)
async def ws_spec_refresh(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Re-fetch the spec of one device (``did``) or of all devices and rebuild entities."""
    did = msg.get("did")
    if did is not None and not _valid_device(rt, did):
        connection.send_error(msg["id"], "not_found", "unknown device")
        return
    await _answer(connection, msg, lambda: rt.async_refresh_spec([did] if did else None))


@make_ws_cmd("unihome/display_set", {
    vol.Required("did"): str,
    vol.Required("key"): str,
    vol.Required("options"): dict,
}, pass_rt=True)
def ws_display_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Display options of one entity (binary as text/bool, cover dead zone / reverse).
    ``display`` is a live key: applied without a reload."""
    from ..core import display as disp
    from ..core.stack_adapter import kind_str

    did, key = msg.get("did"), msg.get("key")
    key = key.removesuffix(disp.TEXT_SUFFIX) if isinstance(key, str) else key
    # In "text" mode only the text twin (key + "_text") carries the binary entity's options.
    text_key = f"{key}{disp.TEXT_SUFFIX}"
    desc = (
        next(
            (d for d in rt.manager.descs.get(did, ()) if d.key in (key, text_key)),
            None,
        )
        if isinstance(did, str)
        else None
    )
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


@make_ws_cmd("unihome/device_home_set", {
    vol.Required("did"): str,
    vol.Optional("home", default=""): vol.Any(str, None),
    vol.Optional("room"): vol.Any(str, None),
}, pass_rt=True)
def ws_device_home_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Assign or clear the panel home name for a device (``device_homes`` live key)."""
    did = msg.get("did")
    if not isinstance(did, str) or not (0 < len(did) <= MAX_DID):
        connection.send_error(msg["id"], "invalid_format", "invalid device id")
        return
    home = str(msg.get("home") or "").strip()
    if len(home) > 128:
        connection.send_error(msg["id"], "invalid_format", "home name too long")
        return
    raw_cur = rt.option("device_homes")
    cur = {
        str(k).strip(): str(v).strip()
        for k, v in (raw_cur.items() if isinstance(raw_cur, Mapping) else ())
        if str(k).strip() and str(v or "").strip()
    }
    nxt = dict(cur)
    if home:
        nxt[did] = home
    else:
        nxt.pop(did, None)
    if nxt != cur:
        update_entry_options(hass, rt.entry, device_homes=nxt)
    resolve_fn = getattr(rt, "resolve_device_home_for_did", None)
    if callable(resolve_fn):
        room_arg = msg.get("room")
        resolved = resolve_fn(did, room=str(room_arg).strip() if isinstance(room_arg, str) else None)
    else:
        resolved = home
    connection.send_result(msg["id"], {"ok": True, "did": did, "home": resolved or None})


def _device_model_counts(rt: Any) -> dict[str, dict[str, Any]]:
    """Aggregate loaded hub device counts and localized names keyed by model."""
    pname_fn = getattr(rt, "product_name", None)
    by_model: dict[str, dict[str, Any]] = {}
    for info in rt.hub.devices.values():
        model = str(getattr(info, "model", "") or "")
        if not model:
            continue
        rec = by_model.get(model)
        if rec is None:
            pname = pname_fn(model) if callable(pname_fn) else ""
            rec = by_model[model] = {
                "count": 0,
                "name": pname or str(getattr(info, "name", "") or model),
                "urn": getattr(info, "urn", None),
            }
        rec["count"] += 1
    return by_model


@make_ws_cmd("unihome/customizes_get", pass_rt=True)
async def ws_customizes_get(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Return shipped/market model catalogs, loaded models with spec links, and user rules."""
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
    loaded_models = [
        {
            "model": model,
            "name": meta["name"],
            "count": meta["count"],
            "spec_url": (
                spec_page_url(model, meta["urn"])
                or f"https://home.miot-spec.com/spec/{model}"
            ),
            "has_shipped": model in shipped_models or cz.has_model(model),
            "has_user": model in user or model in user_prefixes,
            "effective": cz.model_options(model),
        }
        for model, meta in sorted(_device_model_counts(rt).items())
    ]
    connection.send_result(msg["id"], {
        "shipped": summary,
        "market": market,
        "user": user,
        "loaded_models": loaded_models,
    })


@make_ws_cmd("unihome/customizes_search", {
    vol.Optional("query", default=""): str,
    vol.Optional("limit", default=60): int,
}, pass_rt=True)
async def ws_customizes_search(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Search across the full bundled MIoT market model catalog and shipped/user rules."""
    from unihome.core.customizes.catalog import search_market_models
    from unihome.core.customizes.store import get_user_customizes, shipped_summary

    query = str(msg.get("query") or "")
    limit = _clamp_int(msg.get("limit", 60), 60, 1, 200)
    opt_user = dict(rt.option("customizes") or {})
    loaded = {
        model: {"count": meta["count"], "name": meta["name"]}
        for model, meta in _device_model_counts(rt).items()
    }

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

    await _answer(connection, msg, lambda: _run_blocking(hass, _search))


@make_ws_cmd("unihome/customizes_set", {vol.Required("customizes"): dict}, pass_rt=True)
async def ws_customizes_set(hass: HomeAssistant, connection: Any, msg: dict, rt: Any) -> None:
    """Validate and apply per-model user customizes rules live."""
    raw = msg.get("customizes")
    if not isinstance(raw, dict) or len(raw) > 512:
        connection.send_error(
            msg["id"], "invalid_settings", "customizes must be a mapping (<= 512 entries)"
        )
        return
    clean: dict[str, dict[str, Any]] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or len(key) > 128 or not isinstance(v, dict):
            connection.send_error(
                msg["id"], "invalid_settings", f"invalid customizes rule for {k!r}"
            )
            return
        if v:
            clean[key] = dict(v)
    from unihome.core.customizes.store import get_user_customizes

    cur_customizes = rt.option("customizes") or {}
    if clean == cur_customizes and (get_user_customizes() or {}) == clean:
        rebuilt = 0
    else:
        try:
            rebuilt = await rt.async_apply_customizes(clean)
            update_entry_options(hass, rt.entry, customizes=clean)
        except Exception as e:
            _fail(connection, msg, e)
            return
    connection.send_result(msg["id"], {"ok": True, "user": clean, "rebuilt": rebuilt})
