# ruff: noqa: E402, F401, F811, F821, F822
"""UniHome: the whole local-first MIoT stack running inside Home Assistant."""
from __future__ import annotations

from ._split_loader import (
    load_split_part as _load_split_part,
    prewarm_all_splits as _prewarm_all_splits,
)


import asyncio
import contextlib
import logging
import sys
import threading
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any, TypeAlias

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

try:
    from homeassistant.helpers import config_validation as cv
except ImportError:
    cv = None  # type: ignore[assignment]

from ._bootstrap import ensure_core_importable
from .const import (
    CONF_CENTRAL_CLIENT_ID,
    CONF_MODE,
    DATA_YAML_OPTIONS,
    DOMAIN,
    MODE_CLOUD,
    MODE_LOCAL,
    PLATFORMS,
    YAML_AI_INT_BOUNDS,
    merge_yaml_options,
    merged_options,
    normalize_yaml_options,
)
from ._util import (
    accepts_kw as _accepts_kw,
    run_blocking,
    stack_options as _stack_options,
    update_entry_options,
)
from .core import stack_adapter as sa

if TYPE_CHECKING:
    from .runtime import UniHomeRuntime

UniHomeConfigEntry: TypeAlias = ConfigEntry["UniHomeRuntime"]

_core_ok = ensure_core_importable()
if asyncio._get_running_loop() is None:
    _prewarm_all_splits()


def _fallback_config_schema(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg


if cv is None or not hasattr(cv, "config_entry_only_config_schema"):
    class _FallbackCV:
        @staticmethod
        def config_entry_only_config_schema(_domain: str) -> Any:
            return _fallback_config_schema

    cv = _FallbackCV()  # type: ignore[assignment]
_load_split_part('___init___part_1', globals())
if _core_ok:
    from .services import async_register_services
    from .ws import async_register_commands
else:
    async_register_services = None  # type: ignore[assignment]
    async_register_commands = None  # type: ignore[assignment]


def _live_runtime_active(entry: UniHomeConfigEntry, rt: Any) -> bool:
    return (
        rt is not None
        and getattr(entry, "runtime_data", None) is rt
        and not bool(getattr(rt, "_stopped", False))
    )


async def async_locked_reload(hass: HomeAssistant, entry_id: str) -> None:
    """Serialize config-entry reloads across options listeners and WS handlers."""
    async with _acquire_reload_lock(hass, entry_id):
        get_entry = getattr(hass.config_entries, "async_get_entry", None)
        if callable(get_entry) and get_entry(entry_id) is None:
            return
        await hass.config_entries.async_reload(entry_id)


def _can_apply_options_live(entry: UniHomeConfigEntry) -> bool:
    from .runtime import esphome_enabled

    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    cur_mode = entry.data.get(CONF_MODE, MODE_LOCAL)
    rw_cur = entry.options.get("router_wan")
    rw_first_enable = (
        rt is not None
        and getattr(rt, "attached_router_wan", None) is None
        and isinstance(rw_cur, Mapping)
        and bool(rw_cur.get("enabled"))
    )
    esp_first_enable = (
        rt is not None
        and not esphome_enabled(rt.applied_options)
        and esphome_enabled(entry.options)
        and not getattr(getattr(rt, "_esphome_bridge", None), "_adders", None)
    )
    return bool(
        rt is not None
        and not rw_first_enable
        and not esp_first_enable
        and cur_mode == getattr(rt, "applied_mode", cur_mode)
        and _canonical_stack_options(entry.options) == _canonical_stack_options(rt.applied_options)
    )


async def _apply_live_options(hass: HomeAssistant, entry: UniHomeConfigEntry) -> None:
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if not _live_runtime_active(entry, rt):
        return
    assert rt is not None
    cur_opts = dict(entry.options)
    prev_opts, rt.applied_options = rt.applied_options, cur_opts
    if cur_opts.get("log_level") != prev_opts.get("log_level"):
        _apply_log_level(cur_opts.get("log_level", "warning"))
    if cur_opts.get("pins") != prev_opts.get("pins"):
        rt.apply_pins()          # live changes (pins, import filters, display): no stack rebuild
    if cur_opts.get("filters") != prev_opts.get("filters"):
        await rt.async_apply_filters()
        if not _live_runtime_active(entry, rt):
            return
    if cur_opts.get("display") != prev_opts.get("display"):
        await rt.async_apply_display(prev_opts)
        if not _live_runtime_active(entry, rt):
            return
    if cur_opts.get("auto_enable_switch_flex_mode") and not prev_opts.get("auto_enable_switch_flex_mode"):
        rt.schedule_switch_flex_mode(force=True)
    if (
        cur_opts.get("ble_auto_discover_join", True) != prev_opts.get("ble_auto_discover_join", True)
        or cur_opts.get("ble_mesh_reset_self_heal", True) != prev_opts.get("ble_mesh_reset_self_heal", True)
    ):
        rt.apply_ble_discovery_options()
    if cur_opts.get("ble_auto_discover_join", True) and not prev_opts.get("ble_auto_discover_join", True):
        rt.schedule_ble_mesh_discover_join()
    if cur_opts.get("auto_assign_ble_mesh_room", True) and not prev_opts.get("auto_assign_ble_mesh_room", True):
        rt.schedule_ble_mesh_room_assign()
    cur_heal = cur_opts.get("ble_mesh_reset_self_heal", True)
    if cur_heal != prev_opts.get("ble_mesh_reset_self_heal", True):
        if cur_heal:
            rt.start_ble_mesh_self_heal_watchdog()
        else:
            rt.stop_ble_mesh_self_heal_watchdog()
    if cur_opts.get("ble_ssh_proxies") != prev_opts.get("ble_ssh_proxies"):
        rt._spawn(rt.async_reload_router_ble_proxies(cur_opts.get("ble_ssh_proxies")))
    if cur_opts.get("light_groups") != prev_opts.get("light_groups"):
        lg_mgr = getattr(rt, "light_groups", None)
        if lg_mgr is not None:
            apply_lg = getattr(lg_mgr, "apply_options_if_needed", None)
            if callable(apply_lg):
                apply_lg()
            else:
                lg_mgr.apply_options()
    if cur_opts.get("video") != prev_opts.get("video"):
        video = getattr(rt, "video", None)
        if video is not None:
            apply_vid = getattr(video, "apply_options_if_needed", None)
            if callable(apply_vid):
                apply_vid()
            else:
                video.apply_options()
    if cur_opts.get("sgcc") != prev_opts.get("sgcc"):
        sgcc = getattr(rt, "sgcc", None)
        if sgcc is not None and callable(getattr(sgcc, "start", None)):
            sgcc.start()
    if cur_opts.get("ai") != prev_opts.get("ai") or cur_opts.get("ai_rules") != prev_opts.get("ai_rules"):
        ai = _attached_ai(rt)
        if ai is not None:
            ai.apply_options()
            await _ensure_ai_agent(hass, entry, rt)
            if not _live_runtime_active(entry, rt):
                return
        elif isinstance(cur_opts.get("ai"), Mapping) and cur_opts["ai"].get("enabled"):
            if getattr(rt, "ai", None) is not None:
                await _ensure_ai_agent(hass, entry, rt)
                if not _live_runtime_active(entry, rt):
                    return
    if cur_opts.get("smartcore") != prev_opts.get("smartcore"):
        sc_opt = cur_opts.get("smartcore")
        any_sc_on = isinstance(sc_opt, Mapping) and any(
            isinstance(sc_opt.get(k), Mapping) and sc_opt[k].get("enabled")
            for k in ("hap", "matter", "gemini")
        )
        sc_mgr = getattr(rt, "attached_smartcore", None)
        if sc_mgr is None and any_sc_on:
            sc_mgr = getattr(rt, "smartcore", None)
        if sc_mgr is not None:
            await sc_mgr.async_apply_options()
            if not _live_runtime_active(entry, rt):
                return
        if _smartcore_gemini_enabled(cur_opts):
            await _ensure_smartcore_gemini_agent(hass, entry, rt)
            if not _live_runtime_active(entry, rt):
                return
    if cur_opts.get("router_wan") != prev_opts.get("router_wan"):
        rw_opt = cur_opts.get("router_wan")
        rw_en = isinstance(rw_opt, Mapping) and bool(rw_opt.get("enabled"))
        rw = getattr(rt, "attached_router_wan", None)
        if rw is None and rw_en:
            await rt.async_ensure_router_wan()
            if not _live_runtime_active(entry, rt):
                return
        elif rw is not None:
            res = rw.apply_options()
            if res.get("enabled"):
                req = getattr(rw, "async_request_refresh", None)
                if callable(req):
                    await req()
                    if not _live_runtime_active(entry, rt):
                        return
    if cur_opts.get("gateways") != prev_opts.get("gateways"):
        gw_map = {
            str(g.get("host") or "").strip(): bool(g.get("auto_recover_mqtt", False))
            for g in (cur_opts.get("gateways") or ())
            if isinstance(g, Mapping) and g.get("host")
        }
        for t in getattr(getattr(rt, "stack", None), "transports", None) or ():
            setter = getattr(t, "set_auto_recover_mqtt", None)
            host = str(getattr(getattr(t, "config", None), "host", "") or "").strip()
            if callable(setter) and host in gw_map:
                setter(gw_map[host])


async def _async_options_updated(hass: HomeAssistant, entry: UniHomeConfigEntry) -> None:
    async with _acquire_reload_lock(hass, entry.entry_id):
        get_entry = getattr(hass.config_entries, "async_get_entry", None)
        if callable(get_entry) and get_entry(entry.entry_id) is None:
            return
        if _can_apply_options_live(entry):
            await _apply_live_options(hass, entry)
            return
        await hass.config_entries.async_reload(entry.entry_id)


async def _async_stop_runtime(hass: HomeAssistant, rt: Any) -> None:
    """Detach bridges, stop AI manager, and stop runtime cleanly."""
    from .bridges import xiaoai as xiaoai_bridge

    with contextlib.suppress(Exception):
        await xiaoai_bridge.async_detach(hass, rt)
    ai = _attached_ai(rt)
    if ai is not None:
        with contextlib.suppress(Exception):
            await ai.async_stop()
    sp_mgr = getattr(rt, "spatial", None)
    if sp_mgr is not None:
        with contextlib.suppress(Exception):
            await sp_mgr.async_stop()
        dom = hass.data.get(DOMAIN)
        if isinstance(dom, dict) and dom.get("spatial_manager") is sp_mgr:
            dom.pop("spatial_manager", None)
    await rt.async_stop()


async def async_unload_entry(hass: HomeAssistant, entry: UniHomeConfigEntry) -> bool:
    async with _acquire_reload_lock(hass, str(getattr(entry, "entry_id", "") or "")):
        return await _async_unload_entry_locked(hass, entry)


async def _async_unload_entry_locked(hass: HomeAssistant, entry: UniHomeConfigEntry) -> bool:
    from .const import AI_PLATFORM, AI_STT_PLATFORM, AI_TASK_PLATFORM, AI_TTS_PLATFORM

    rt0 = getattr(entry, "runtime_data", None)
    ai0 = _attached_ai(rt0) if rt0 is not None else None
    extra_ai = [
        plat
        for flag, plat in (
            ("agent_loaded", AI_PLATFORM),
            ("stt_loaded", AI_STT_PLATFORM),
            ("tts_loaded", AI_TTS_PLATFORM),
            ("task_loaded", AI_TASK_PLATFORM),
        )
        if ai0 is not None and getattr(ai0, flag, False)
    ]
    if rt0 is not None and getattr(rt0, "_smartcore_agent_loaded", False) and AI_PLATFORM not in extra_ai:
        extra_ai.append(AI_PLATFORM)
    if rt0 is not None:
        for plat in getattr(rt0, "_ai_platforms_attempted", ()) or ():
            if plat not in extra_ai:
                extra_ai.append(plat)
    platforms = (*PLATFORMS, *extra_ai) if extra_ai else PLATFORMS
    ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if not ok:
        return False
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is not None:
        await _async_stop_runtime(hass, rt)
        entry.runtime_data = None
    eid = str(getattr(entry, "entry_id", "") or "")
    if eid:
        dom = hass.data.get(DOMAIN)
        if isinstance(dom, dict):
            for bucket in (
                "_cloud_coords",
                "_haier_managers",
                "_haier_account",
                "_panasonic_managers",
                "_panasonic_account",
                "_matter_bridge",
                "_matter_bridge_managers",
                "_conv_platforms",
                "_trigger_dids",
            ):
                bmap = dom.get(bucket)
                if isinstance(bmap, dict):
                    bmap.pop(eid, None)
    if not any(
        getattr(e, "runtime_data", None) is not None
        for e in hass.config_entries.async_entries(DOMAIN)
    ):
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(None)
        dr_mod = sys.modules.get(f"{__package__}.driver_registry")
        if dr_mod is not None and callable(getattr(dr_mod, "unload_driver", None)):
            for key in tuple(dr_mod.loaded_driver_keys()):
                dr_mod.unload_driver(key)
        from .panel import async_unregister_panel

        async_unregister_panel(hass)
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: UniHomeConfigEntry, device_entry: Any
) -> bool:
    """Allow removing stale UniHome devices that are no longer active."""
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is None:
        state = getattr(entry, "state", None)
        state_val = getattr(state, "value", state)
        return str(state_val or "").lower() not in ("setup_in_progress", "setup_retry")
    active_esphome: set[str] = set()
    esp = getattr(rt, "_esphome", None)
    if esp is None and "_esphome" not in getattr(rt, "__dict__", {}):
        esp = getattr(rt, "esphome", None)
    if esp is not None:
        for nid in esp.node_ids():
            active_esphome.add(str(nid).strip().upper())
            snap = esp.snapshot_node(nid) or {}
            mac = str(snap.get("mac") or "").strip().upper()
            if mac:
                active_esphome.add(mac)
    active_dids: set[str] = set(getattr(rt.stack, "devices", None) or ())
    hub = getattr(rt, "hub", None) or getattr(rt.stack, "hub", None)
    if hub is not None:
        active_dids.update(getattr(hub, "devices", None) or ())
    for item in getattr(device_entry, "identifiers", ()) or ():
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        ns, ident = item[0], item[1]
        if ns != DOMAIN:
            continue
        s = str(ident)
        if s.startswith("esphome:"):
            if s.split(":", 1)[1].strip().upper() in active_esphome:
                return False
        elif s.startswith("video_"):
            sid = s.removeprefix("video_")
            video = getattr(rt, "video", None)
            if video is not None and sid in video.enabled_direct_sources():
                return False
        elif s.startswith("group.uh_"):
            gid = s.removeprefix("group.uh_")
            lg_mgr = getattr(rt, "light_groups", None)
            if lg_mgr is not None and gid in lg_mgr.config():
                return False
        elif s.startswith("spatial_map_"):
            mid = s.removeprefix("spatial_map_")
            sp = getattr(rt, "spatial", None)
            if sp is not None and mid in (sp.facade.engine.stream_payload().get("maps") or {}):
                return False
        elif s.startswith("cloud_scenes_") or s in active_dids:
            return False
    return True


def __getattr__(name: str) -> Any:
    if name == "UniHomeRuntime":
        from .runtime import UniHomeRuntime

        return UniHomeRuntime
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
