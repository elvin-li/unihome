"""Helpers shared by the UniHome panel WebSocket commands (runtime lookup, errors, secrets)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import logging
import math
import sys
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant
import voluptuous as vol

from .._util import update_entry_options
from ..const import CONF_MODE, DOMAIN, MODE_CLOUD
from ..core.redact import resolve_masked_secret, scrub

_resolve_masked_secret = resolve_masked_secret

# Shared logger name matching the websocket package prefix.
_LOG = logging.getLogger(__package__ or "custom_components.unihome.ws")
MAX_DID = 64

CURATE_COMMON_SCHEMA: dict[Any, Any] = {
    vol.Optional("target", default="homekit"): vol.In(("homekit", "google_assistant", "matter_bridge")),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("light_group_policy", default="prefer_individual"): vol.In(("prefer_individual", "prefer_group", "keep_both")),
    vol.Optional("include_safety_sensors", default=False): bool,
    vol.Optional("include_climate_sensors", default=False): bool,
    vol.Optional("include_security_domains", default=False): bool,
    vol.Optional("include_cameras", default=False): bool,
    vol.Optional("include_media_players", default=False): bool,
    vol.Optional("include_appliance_switches", default=False): bool,
    vol.Optional("critical_power_guard", default=True): bool,
    vol.Optional("bilingual_aliases", default=True): bool,
    vol.Optional("name_prefix_policy", default=""): str,
    vol.Optional("reset_changed_types", default=False): bool,
}


def finite_positive_number(v: Any) -> float:
    """Voluptuous validator rejecting bool and NaN/Inf, requiring > 0."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise vol.Invalid("expected finite number")
    f = float(v)
    if not math.isfinite(f) or f <= 0:
        raise vol.Invalid("expected positive finite number")
    return f


ECOSYSTEM_ACTION_SCHEMA: dict[Any, Any] = {
    vol.Required("protocol"): vol.In((
        "thread",
        "zigbee",
        "aqara",
        "matter",
        "homekit",
        "ble",
        "lan_iot",
        "matter_bridge",
        "lan_brands",
        "esphome",
        "video",
    )),
    vol.Required("action"): vol.In((
        "toggle",
        "save",
        "probe",
        "detect",
        "preview",
        "create",
        "update",
        "delete",
        "control",
        "export",
        "google_sync",
        "status",
        "quick_setup",
        "scan",
        "connect_ready",
        "import_ha",
        "hc_oauth_start",
        "hc_oauth_submit",
        "hc_import_profile",
        "hue_pair",
        "g2h_enable",
        "g2h_restore",
        "g2h_ir_led",
        "save_source",
        "delete_source",
        "probe_source",
        "refresh_still",
        "xm_qr_start",
        "xm_qr_poll",
        "xm_pwd_login",
        "xm_verify_2fa",
        "xm_logout",
        "pair_lock",
        "hibernate",
        "archive_save",
        "archive_device_save",
        "archive_sync",
        "archive_list",
        "archive_delete",
        "ble_self_heal",
        "panasonic_cloud_login",
        "panasonic_cloud_sync",
        "panasonic_cloud_logout",
        "panasonic_cloud_status",
    )),
    vol.Optional("brand", default=""): str,
    vol.Optional("enabled"): vol.Any(bool, str, None),
    vol.Optional("config", default=dict): dict,
    vol.Optional("bridge_id", default=""): str,
    vol.Optional("bridge_action", default=""): str,
    vol.Optional("target", default="hamh"): str,
    vol.Optional("preset", default="google_safe"): str,
    vol.Optional("areas"): vol.Any(None, [str]),
}

ESPHOME_ACTION_SCHEMA: dict[Any, Any] = {
    vol.Required("action"): vol.In((
        "connect",
        "disconnect",
        "switch",
        "save_config",
        "refresh",
        "ota_update",
        "upgrade_core",
        "scan_nodes",
        "add_node",
        "remove_node",
        "yaml_list",
        "yaml_read",
        "yaml_save",
        "yaml_validate",
        "yaml_delete",
        "scan_proxies",
        "add_proxy",
        "enable_proxy",
        "update_proxy",
        "remove_proxy",
        "test_proxy",
        "mesh_sync_keys",
        "ble_discover_join",
        "ble_discover",
        "ble_self_heal",
        "mesh_rotate_addr",
        "mesh_reconnect_gatt",
        "probe_router_ble",
        "save_router_ble",
        "remove_router_ble",
        "restore_router_ble",
    )),
    vol.Optional("node_id", default=""): str,
    vol.Optional("entity", default="A1.开关"): str,
    vol.Optional("state"): bool,
    vol.Optional("enabled"): bool,
    vol.Optional("control_enabled"): bool,
    vol.Optional("mode"): str,
    vol.Optional("lan_port"): vol.Any(int, None),
    vol.Optional("yaml_dir", default=""): str,
    vol.Optional("idle_ttl_s"): finite_positive_number,
    vol.Optional("persistent"): bool,
    vol.Optional("host", default=""): str,
    vol.Optional("port"): vol.Any(int, None),
    vol.Optional("user", default=""): str,
    vol.Optional("key_path", default=""): str,
    vol.Optional("room", default=""): str,
    vol.Optional("name", default=""): str,
    vol.Optional("friendly_name", default=""): str,
    vol.Optional("noise_psk", default=""): str,
    vol.Optional("password", default=""): str,
    vol.Optional("mac", default=""): str,
    vol.Optional("did", default=""): str,
    vol.Optional("proxy_id", default=""): str,
    vol.Optional("config", default=dict): dict,
    vol.Optional("filename", default=""): str,
    vol.Optional("content", default=""): str,
    vol.Optional("template", default=""): str,
    vol.Optional("create_only", default=False): bool,
}

SMARTCORE_HAP_ACTION_SCHEMA: dict[Any, Any] = {
    vol.Required("action"): vol.In((
        "scan",
        "takeover",
        "rollback",
        "start",
        "stop",
        "create_bridge",
        "remove_bridge",
        "set_room_bridges",
        "sync_room_bridges",
        "plan_shards",
        "qr",
    )),
    vol.Optional("entry_id", default=""): str,
    vol.Optional("source", default="homeassistant_homekit"): vol.In((
        "homeassistant_homekit",
        "homebridge",
    )),
    vol.Optional("homebridge_dir", default=""): str,
    vol.Optional("bridge_name", default="UniHome SmartCore Bridge"): str,
    vol.Optional("port"): vol.Any(int, None),
    vol.Optional("pincode", default=""): str,
    vol.Optional("bridge_id", default=""): str,
    vol.Optional("room", default=""): str,
    vol.Optional("as_sub_bridge", default=False): bool,
    vol.Optional("enabled"): bool,
    vol.Optional("pause_primary"): vol.Any(bool, None),
}

SMARTCORE_MATTER_ACTION_SCHEMA: dict[Any, Any] = {
    vol.Required("action"): vol.In((
        "scan_hamh",
        "import_hamh",
        "check_port",
        "start",
        "stop",
        "open_commissioning",
        "revoke_commissioning",
        "remove_fabric",
        "update_filter",
        "qr",
    )),
    vol.Optional("bridge_id", default=""): str,
    vol.Optional("storage_path", default=""): str,
    vol.Optional("port"): vol.Any(int, None),
    vol.Optional("http_port", default=8482): int,
    vol.Optional("timeout_secs", default=300): int,
    vol.Optional("passcode"): vol.Any(int, None),
    vol.Optional("discriminator"): vol.Any(int, None),
    vol.Optional("fabric_index"): vol.Any(int, None),
    vol.Optional("strip_global_ipv6"): vol.Any(bool, None),
    vol.Optional("node_label", default=""): str,
    vol.Optional("filter", default=dict): dict,
}

SMARTCORE_GEMINI_ACTION_SCHEMA: dict[Any, Any] = {
    vol.Required("action"): vol.In((
        "status",
        "save",
        "sync_graph",
        "test_fast_intent",
        "command",
        "undo",
    )),
    vol.Optional("config", default=dict): dict,
    vol.Optional("text", default=""): str,
    vol.Optional("lang", default="zh"): str,
    vol.Optional("dry_run", default=False): bool,
    vol.Optional("undo_token", default=""): str,
}


def _finite_num(v: Any) -> float:
    """Voluptuous validator rejecting bool and NaN/Inf."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise vol.Invalid("expected finite number")
    f = float(v)
    if not math.isfinite(f):
        raise vol.Invalid("expected finite number")
    return f


def _opt_finite_num(v: Any) -> float | None:
    """Voluptuous validator allowing None or a finite int/float (rejecting bool/NaN/Inf)."""
    if v is None:
        return None
    return _finite_num(v)


def _is_valid_port(port: Any, *, allow_zero: bool = False) -> bool:
    """Return True if *port* is an integer TCP/UDP port within range."""
    lo = 0 if allow_zero else 1
    return not isinstance(port, bool) and isinstance(port, int) and lo <= port <= 65535


def _runtime(hass: HomeAssistant, *, attr: str | None = None) -> Any:
    """Return the first loaded UniHome runtime (optionally requiring *attr* to be set)."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        rt = getattr(entry, "runtime_data", None)
        if rt is not None and (attr is None or getattr(rt, attr, None) is not None):
            return rt
    return None


def _need_rt(hass: HomeAssistant, connection: Any, msg: dict, *, attr: str | None = None) -> Any:
    """Return the active runtime or send ``not_loaded`` to the WebSocket client."""
    rt = _runtime(hass, attr=attr)
    if rt is None:
        connection.send_error(msg["id"], "not_loaded", "UniHome is not loaded")
    return rt


def _need_ident(
    connection: Any,
    msg: dict,
    key: str,
    *,
    max_len: int = MAX_DID,
) -> str | None:
    """Validate a required non-empty string identifier field in *msg*."""
    val = msg.get(key)
    if not isinstance(val, str) or not 0 < len(val) <= max_len:
        connection.send_error(msg["id"], "invalid_format", f"{key} is required")
        return None
    return val


def _need_cloud_rt(hass: HomeAssistant, connection: Any, msg: dict) -> Any:
    """Return the active runtime with an available cloud account manager, or send an error."""
    rt = _need_rt(hass, connection, msg)
    if rt is None:
        return None
    if rt.account is None:
        connection.send_error(msg["id"], "not_supported", "cloud login is not available")
        return None
    return rt


def _need_cloud_flow(hass: HomeAssistant, connection: Any, msg: dict) -> tuple[Any, str] | None:
    """Validate runtime, cloud account availability, and ``flow_id`` for cloud login flows."""
    rt = _need_cloud_rt(hass, connection, msg)
    if rt is None:
        return None
    flow_id = _need_ident(connection, msg, "flow_id", max_len=128)
    if flow_id is None:
        return None
    return rt, flow_id


def _activate_cloud_after_login(
    hass: HomeAssistant,
    rt: Any,
    *,
    region: str | None = None,
    extra_options: Mapping[str, Any] | None = None,
) -> None:
    """Push cloud status, promote entry to cloud mode with auto fallback, and reload."""
    rt.panel_push("cloud", rt.cloud_payload())
    rt.reload_scheduled = True

    entry = rt.entry
    cur_data = dict(getattr(entry, "data", None) or {})
    new_data = {**cur_data, CONF_MODE: MODE_CLOUD}

    cur_opts = dict(getattr(entry, "options", None) or {})
    new_opts = dict(cur_opts)
    eff_region = region or (getattr(rt.account, "data", None) or {}).get("region") or rt.pending_region
    if eff_region:
        new_opts["cloud_region"] = eff_region
    if extra_options:
        new_opts.update(extra_options)
    transports = cur_opts.get("transports")
    if isinstance(transports, Mapping):
        new_transports = dict(transports)
        changed_t = False
        for k in ("cloud_http", "cloud_mqtt"):
            t_cfg = new_transports.get(k)
            if isinstance(t_cfg, Mapping) and t_cfg.get("enabled") is False:
                new_transports[k] = {**t_cfg, "enabled": None}
                changed_t = True
        if changed_t:
            new_opts["transports"] = new_transports

    from .. import _canonical_stack_options, async_locked_reload

    applied_opts = getattr(rt, "applied_options", None) or {}
    applied_mode = getattr(rt, "applied_mode", cur_data.get(CONF_MODE))
    data_changed = new_data != cur_data
    opts_changed = new_opts != cur_opts
    will_reload = (
        (data_changed or opts_changed)
        and (
            new_data.get(CONF_MODE) != applied_mode
            or _canonical_stack_options(new_opts) != _canonical_stack_options(applied_opts)
        )
    )
    if data_changed or opts_changed:
        upd_kw: dict[str, Any] = {}
        if data_changed:
            upd_kw["data"] = new_data
        if opts_changed:
            upd_kw["options"] = new_opts
        hass.config_entries.async_update_entry(entry, **upd_kw)
    if not will_reload:
        async def _reload() -> None:
            try:
                await async_locked_reload(hass, entry.entry_id)
            except Exception as err:
                _LOG.debug("cloud login reload failed: %s", scrub(str(err))[:200])

        hass.async_create_task(_reload())


def _rt_option(rt: Any, key: str, default: Any = None) -> Any:
    opt_fn = getattr(rt, "option", None)
    if callable(opt_fn):
        val = opt_fn(key)
        return default if val is None else val
    opts = getattr(rt, "options", None)
    return opts.get(key, default) if isinstance(opts, Mapping) else default


def _save_gateway_entry(hass: HomeAssistant, rt: Any, saved_host: str, row: dict[str, Any]) -> None:
    prev_rows = [
        g
        for g in _rt_option(rt, "gateways") or []
        if isinstance(g, Mapping)
    ]
    prev_match = next((g for g in prev_rows if g.get("host") == saved_host), None)
    gws = [g for g in prev_rows if g.get("host") != saved_host]
    entry_row = dict(row)
    if prev_match is not None and "auto_recover_mqtt" not in entry_row and "auto_recover_mqtt" in prev_match:
        entry_row["auto_recover_mqtt"] = bool(prev_match.get("auto_recover_mqtt"))
    if not entry_row.get("did") or not entry_row.get("mac"):
        devs = getattr(getattr(rt, "hub", None), "devices", None) or {}
        known = next((d for d in devs.values() if getattr(d, "ip", None) == saved_host), None)
        if known is not None:
            if not entry_row.get("did") and getattr(known, "did", None):
                entry_row["did"] = str(known.did)
            if not entry_row.get("mac") and getattr(known, "mac", None):
                entry_row["mac"] = str(known.mac)
    gws.append(entry_row)
    update_entry_options(hass, rt.entry, gateways=gws)


def _resolve_rt(
    fn: Callable[..., Any],
    hass: HomeAssistant,
    connection: Any,
    msg: dict,
    *,
    attr: str | None = None,
) -> Any:
    mod = sys.modules.get(fn.__module__)
    need_rt = getattr(mod, "_need_rt", _need_rt) if mod is not None else _need_rt
    if attr is None:
        return need_rt(hass, connection, msg)
    return need_rt(hass, connection, msg, attr=attr)


async def _wait_reload(hass: HomeAssistant) -> None:
    dom = getattr(hass, "data", None)
    if not isinstance(dom, Mapping):
        return
    bucket = dom.get(DOMAIN)
    lock = bucket.get("_reload_lock") if isinstance(bucket, Mapping) else None
    if isinstance(lock, asyncio.Lock) and lock.locked():
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(5.0):
                async with lock:
                    pass


def make_ws_cmd(
    cmd_type: str,
    fields: Mapping[Any, Any] | None = None,
    *,
    is_async: bool | None = None,
    pass_rt: bool = False,
    attr: str | None = None,
    require_admin: bool = True,
) -> Callable[[Callable[..., Any]], Any]:
    """Declarative admin-only HA WebSocket command decorator (async or ``@callback``)."""
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.core import callback

    schema: dict[Any, Any] = {vol.Required("type"): cmd_type}
    if fields:
        schema.update(fields)

    def _decorator(fn: Callable[..., Any]) -> Any:
        use_async = inspect.iscoroutinefunction(fn) if is_async is None else is_async
        if pass_rt or attr is not None:
            if use_async:

                async def _wrapped(hass: HomeAssistant, connection: Any, msg: dict) -> None:
                    await _wait_reload(hass)
                    rt = _resolve_rt(fn, hass, connection, msg, attr=attr)
                    if rt is not None:
                        await fn(hass, connection, msg, rt)

            else:

                def _wrapped(hass: HomeAssistant, connection: Any, msg: dict) -> None:
                    rt = _resolve_rt(fn, hass, connection, msg, attr=attr)
                    if rt is not None:
                        fn(hass, connection, msg, rt)

            functools.update_wrapper(_wrapped, fn)
            _wrapped.__dict__.pop("__wrapped__", None)
        elif use_async:

            async def _wrapped(hass: HomeAssistant, connection: Any, msg: dict) -> None:
                await _wait_reload(hass)
                await fn(hass, connection, msg)

            functools.update_wrapper(_wrapped, fn)
            _wrapped.__dict__.pop("__wrapped__", None)
        else:
            _wrapped = fn
        inner = websocket_api.async_response(_wrapped) if use_async else callback(_wrapped)
        wrapped_inner = websocket_api.require_admin(inner) if require_admin else inner
        return websocket_api.websocket_command(schema)(wrapped_inner)

    return _decorator


def _fail(
    connection: Any,
    msg: dict,
    e: Exception,
    *,
    logger: logging.Logger | None = None,
    level: int = logging.WARNING,
    prefix: str = "failed",
    log_label: str | None = None,
) -> None:
    """Log *e* without secrets and send a structured WebSocket error response."""
    from ..core.wizard import WizardError

    if isinstance(e, WizardError):
        connection.send_error(msg["id"], e.code, scrub(str(e))[:200])
        return
    (logger or _LOG).log(level, "%s failed: %s", log_label or msg.get("type"), type(e).__name__)
    connection.send_error(msg["id"], "failed", f"{prefix}: {type(e).__name__}")


async def _answer(
    connection: Any,
    msg: dict,
    work: Callable[[], Awaitable[Any]],
    errors: tuple[tuple[type[BaseException], str | None], ...] = (),
    *,
    catch_all: bool = True,
    fail: Callable[[Any, dict, Exception], None] | None = None,
) -> None:
    """Send ``await work()`` as the result, or map raised exceptions to WS errors.

    ``errors`` is checked in order like ``except`` clauses; a ``None`` code uses
    the exception's own ``code``. Unmatched exceptions go to ``fail`` (defaulting to
    ``_fail``) or propagate when ``catch_all`` is false.
    """
    try:
        res = await work()
    except Exception as err:
        for etype, code in errors:
            if isinstance(err, etype):
                connection.send_error(msg["id"], code or getattr(err, "code", "failed"), scrub(str(err))[:200])
                return
        if not catch_all:
            raise
        (fail or _fail)(connection, msg, err)
        return
    connection.send_result(msg["id"], res)
