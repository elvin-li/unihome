"""UniHome: the whole local-first MIoT stack running inside Home Assistant."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeAlias

from homeassistant.config_entries import ConfigEntry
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
    DOMAIN,
    MODE_CLOUD,
    MODE_LOCAL,
    PLATFORMS,
    merged_options,
)
from ._util import (
    accepts_kw as _accepts_kw,
    stack_options as _stack_options,
    update_entry_options,
)
from .core import stack_adapter as sa

if TYPE_CHECKING:
    from .runtime import UniHomeRuntime

UniHomeConfigEntry: TypeAlias = ConfigEntry["UniHomeRuntime"]

ensure_core_importable()


def _fallback_config_schema(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg


if cv is None or not hasattr(cv, "config_entry_only_config_schema"):
    class _FallbackCV:
        @staticmethod
        def config_entry_only_config_schema(_domain: str) -> Any:
            return _fallback_config_schema

    cv = _FallbackCV()  # type: ignore[assignment]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOG = logging.getLogger(__name__)

# hass.data[DOMAIN] keys tests (or other hosts) may set to inject collaborators
INJECT_STACK_FACTORY = "stack_factory"     # build_stack replacement
INJECT_STACK_PARTS = "stack_parts"         # unihome.stack.StackParts
INJECT_SPEC_LOADER = "spec_loader"         # unihome.core.spec.SpecLoader
INJECT_ACCOUNT = "account_factory"         # (hass, entry) -> CloudAccountManager
INJECT_PROBE = "probe"                     # TCP probe for xiaomihub detection


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    hass.data.setdefault(DOMAIN, {})
    if not ensure_core_importable() and INJECT_STACK_FACTORY not in hass.data[DOMAIN]:
        _LOG.error(
            "UniHome bundled core (_lib/unihome) is missing; install unihome.zip via HACS or GitHub Releases and restart Home Assistant"
        )
        return True
    from .services import async_register_services
    from .ws import async_register_commands

    async_register_commands(hass)
    async_register_services(hass)
    return True


def _account(hass: HomeAssistant, entry: ConfigEntry) -> Any:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .core.cloud import CloudAccountManager, make_qr_fetcher

    return CloudAccountManager(
        hass,
        entry_id=entry.entry_id,
        fetch_qr=make_qr_fetcher(async_get_clientsession(hass)),
        manual_bindkeys=lambda: entry.options.get("ble_bindkeys") or entry.options.get("bindkeys") or {},
        client_id=str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or ""),
    )


def ensure_client_id(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Persistent install id in the entry options (made once, never regenerated).

    It is the central hub MQTT client id and the input of the central cert CN.
    Written before the options listener is registered, so it never triggers a reload.
    """
    cid = str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or "")
    if not cid:
        from unihome.transports.cloud.account import new_client_id

        cid = new_client_id()
        update_entry_options(hass, entry, **{CONF_CENTRAL_CLIENT_ID: cid})
    return cid


def _poke_central(stack: Any) -> None:
    """After a cert renewal: central transports move to the new cert now."""
    for t in getattr(stack, "transports", None) or ():
        poke = getattr(t, "notify_cert_changed", None)
        if callable(poke):
            poke()


async def _spec_loader(hass: HomeAssistant, options: Mapping[str, Any] | None = None) -> Any:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    cache_dir = hass.config.path(".storage", "unihome_spec")
    patch_file = hass.config.path("unihome_spec_patches.json")
    # Spec patch files are read while the loader is built off the event loop.
    if options is None:
        return await hass.async_add_executor_job(sa.default_spec_loader, session, cache_dir, patch_file)
    return await hass.async_add_executor_job(
        lambda: sa.default_spec_loader(session, cache_dir, patch_file, options=options)
    )


async def async_setup_entry(hass: HomeAssistant, entry: UniHomeConfigEntry) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    try:
        factory = data.get(INJECT_STACK_FACTORY) or sa.default_stack_factory()
        bus = sa.new_bus()
    except (sa.StackUnavailable, ImportError) as e:
        raise ConfigEntryNotReady(f"UniHome core not installed: {e}") from e

    ensure_client_id(hass, entry)
    if any(
        isinstance(v, Mapping) and isinstance(v.get("devices"), list) and len(v["devices"]) > 1
        for v in entry.options.values()
    ):
        from .ecosystems.lan_brands import sanitize_stored_lan_brands

        sanitize_stored_lan_brands(hass, entry)
    options = merged_options(dict(entry.options))
    options[CONF_MODE] = entry.data.get(CONF_MODE, MODE_LOCAL)
    _apply_log_level(options["log_level"])

    account = (data.get(INJECT_ACCOUNT) or _account)(hass, entry)
    rt: UniHomeRuntime | None = None
    platforms_forwarded = False
    try:
        if not getattr(account, "client_id", True):
            account.client_id = str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or "")
        allow_import = options[CONF_MODE] != MODE_LOCAL and options.get("auto_import_xh", True) is not False
        transports_opt = options.get("transports") or {}
        cloud_enabled = not all(
            isinstance(transports_opt.get(k), Mapping) and transports_opt[k].get("enabled") is False
            for k in ("cloud_http", "cloud_mqtt")
        )
        load_kw: dict[str, Any] = {}
        if _accepts_kw(account.async_load, "auto_import"):
            load_kw["auto_import"] = allow_import
        if _accepts_kw(account.async_load, "allow_session"):
            load_kw["allow_session"] = cloud_enabled
        await account.async_load(**load_kw)
        if options[CONF_MODE] == MODE_LOCAL and getattr(account, "api", None) is not None:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MODE: MODE_CLOUD})
            options[CONF_MODE] = MODE_CLOUD
        # If auto-import brought the central hub's client_id (matching the imported cert CN), keep it
        acc_cid = str(getattr(account, "client_id", "") or "")
        if acc_cid and acc_cid != str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or ""):
            update_entry_options(hass, entry, **{CONF_CENTRAL_CLIENT_ID: acc_cid})
            options[CONF_CENTRAL_CLIENT_ID] = acc_cid
        from . import runtime as rt_mod

        async def _load_spec_loader() -> Any:
            return data.get(INJECT_SPEC_LOADER) or await _spec_loader(hass, options)

        async def _preload_haier() -> None:
            haier_opt = options.get("haier")
            if isinstance(haier_opt, Mapping) and haier_opt.get("enabled") is not False and haier_opt.get("devices"):
                from .ecosystems.haier_cloud import haier_manager

                with contextlib.suppress(Exception):
                    await haier_manager(hass, entry).async_preload_profiles()

        async def _preload_event_loop_caches() -> None:
            def _warm() -> None:
                with contextlib.suppress(Exception):
                    from unihome.transports.gateway_root.converters import catalog as xg3_catalog

                    xg3_catalog.load()
                with contextlib.suppress(Exception):
                    from unihome.ble import catalog as ble_catalog

                    ble_catalog._ble_eid_table()
                with contextlib.suppress(Exception):
                    from unihome.core.customizes.store import load_customizes

                    load_customizes()

            exec_job = getattr(hass, "async_add_executor_job", None)
            if callable(exec_job):
                await exec_job(_warm)
            else:
                await asyncio.to_thread(_warm)

        spec_loader, _, _ = await asyncio.gather(
            _load_spec_loader(),
            _preload_haier(),
            _preload_event_loop_caches(),
        )
        try:
            config_dir = getattr(getattr(hass, "config", None), "config_dir", None)
            providers = sa.make_providers(account=account, options=options, spec_loader=spec_loader,
                                          config_dir=config_dir,
                                          probe=data.get(INJECT_PROBE), hass=hass, entry=entry)
            parts = data.get(INJECT_STACK_PARTS)
            ha_components = getattr(getattr(hass, "config", None), "components", ()) or ()
            if "bluetooth" in ha_components:
                import dataclasses
                from unihome.ble import HaBluetoothSource
                from unihome.stack import StackParts

                def _ha_ble_src(adapter: Any) -> Any:
                    return HaBluetoothSource(adapter, hass)

                if parts is None:
                    parts = StackParts(ble_source_factory=_ha_ble_src)
                elif getattr(parts, "ble_source_factory", None) is None and dataclasses.is_dataclass(parts):
                    parts = dataclasses.replace(parts, ble_source_factory=_ha_ble_src)
            stack = await sa.build(factory, options, bus, providers, parts,
                                   config_dir=config_dir)
        except sa.StackUnavailable as e:
            raise ConfigEntryNotReady(str(e)) from e
        except ValueError as e:       # StackOptionsError: stored options are malformed
            raise ConfigEntryNotReady(f"UniHome settings are invalid: {e}") from e

        rt = rt_mod.UniHomeRuntime(hass, entry, stack, bus, account=account)
        rt.applied_mode = options[CONF_MODE]
        rt.start()
        entry.runtime_data = rt
        try:
            await sa.maybe_await(stack.start())
        except Exception as e:
            raise ConfigEntryNotReady(f"UniHome stack failed to start: {type(e).__name__}") from e

        from .migration.legacy import async_migrate_unique_ids, async_prune_ghost_registry_entries

        try:
            await async_migrate_unique_ids(hass, entry)
        except Exception:
            _LOG.exception("unique id migration failed; entities keep their existing ids")
        if not (isinstance(getattr(entry, "data", None), Mapping) and entry.data.get("_ghost_cleanup_done")):
            try:
                await async_prune_ghost_registry_entries(hass, entry)
                if isinstance(getattr(entry, "data", None), Mapping) and callable(
                    getattr(getattr(hass, "config_entries", None), "async_update_entry", None)
                ):
                    hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, "_ghost_cleanup_done": True},
                    )
            except Exception:
                _LOG.debug("ghost registry cleanup skipped", exc_info=True)
        rt.load_filters()
        if callable(getattr(account, "start_cert_renewal", None)):
            account.cert_listeners.append(lambda: _poke_central(stack))
            account.start_cert_renewal()

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        platforms_forwarded = True
        await rt.async_add_all(background_threshold=64)
        rt.apply_pins()
        rt.start_polling()
        ai_opt = options.get("ai")
        if isinstance(ai_opt, Mapping) and ai_opt.get("enabled"):
            from .ai.control import attach as attach_ai

            attach_ai(hass, rt)
            await _ensure_ai_agent(hass, entry, rt)

        from .bridges import xiaoai as xiaoai_bridge

        await xiaoai_bridge.async_attach(hass, rt, lazy_when_disabled=True)

        from .panel import async_register_panel

        await async_register_panel(hass)
        rt.schedule_post_setup_trim(delay_s=5.0)
        entry.async_on_unload(entry.add_update_listener(_async_options_updated))
        return True
    except BaseException:
        if rt is not None:
            try:
                from .bridges import xiaoai as xiaoai_bridge

                await xiaoai_bridge.async_detach(hass, rt)
            except Exception:
                _LOG.debug("xiaoai cleanup after setup failure failed", exc_info=True)
            ai = _attached_ai(rt)
            if ai is not None:
                with contextlib.suppress(Exception):
                    await ai.async_stop()
            if platforms_forwarded:
                from .const import AI_PLATFORM, AI_STT_PLATFORM, AI_TASK_PLATFORM, AI_TTS_PLATFORM

                extra_ai = [
                    plat
                    for flag, plat in (
                        ("agent_loaded", AI_PLATFORM),
                        ("stt_loaded", AI_STT_PLATFORM),
                        ("tts_loaded", AI_TTS_PLATFORM),
                        ("task_loaded", AI_TASK_PLATFORM),
                    )
                    if ai is not None and getattr(ai, flag, False)
                ]
                platforms = (*PLATFORMS, *extra_ai) if extra_ai else PLATFORMS
                with contextlib.suppress(Exception):
                    await hass.config_entries.async_unload_platforms(entry, platforms)
            try:
                await rt.async_stop()
            except Exception:
                _LOG.debug("runtime cleanup after setup failure failed", exc_info=True)
            if getattr(entry, "runtime_data", None) is rt:
                entry.runtime_data = None
        else:
            close = getattr(account, "async_close", None)
            if callable(close):
                try:
                    await close()
                except Exception:
                    _LOG.debug("account cleanup after setup failure failed", exc_info=True)
        raise


def _apply_log_level(level: Any) -> None:
    lvl = str(level or "warning").strip().upper()
    for name in ("unihome", "custom_components.unihome"):
        logging.getLogger(name).setLevel(lvl)


def _attached_ai(rt: Any) -> Any:
    """Return already-attached AiManager without triggering lazy ``rt.ai`` creation."""
    if isinstance(getattr(type(rt), "attached_ai", None), property):
        return rt.attached_ai
    if isinstance(getattr(type(rt), "ai", None), property):
        ai = getattr(rt, "_ai", None)
        return None if type(ai) is object else ai
    return getattr(rt, "ai", None)


def _canonical_stack_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """Compare stack options with canonical Aqara transport config to ignore Zeroconf metadata churn."""
    from .ecosystems.aqara import platform_options

    opts = _stack_options(options)
    opts["aqara_hubs"] = platform_options({
        "aqara": options.get("aqara"),
        "aqara_hubs": options.get("aqara_hubs"),
        "platforms": options.get("platforms"),
    }).get("aqara")
    return opts


async def _ensure_ai_agent(hass: HomeAssistant, entry: UniHomeConfigEntry, rt: Any) -> None:
    """Forward active AI platforms on demand without adding entities while AI is off."""
    ai = _attached_ai(rt)
    if ai is None or not ai.enabled:
        return
    from .const import AI_PLATFORM, AI_STT_PLATFORM, AI_TASK_PLATFORM, AI_TTS_PLATFORM

    todo: list[str] = []
    if not ai.agent_loaded:
        ai.agent_loaded = True
        todo.append(AI_PLATFORM)
    if ai.stt_cfg.enabled and not ai.stt_loaded:
        ai.stt_loaded = True
        todo.append(AI_STT_PLATFORM)
    if ai.tts_cfg.enabled and not ai.tts_loaded:
        ai.tts_loaded = True
        todo.append(AI_TTS_PLATFORM)
    if ai.task_cfg.enabled and not ai.task_loaded:
        ai.task_loaded = True
        todo.append(AI_TASK_PLATFORM)
    if todo:
        await hass.config_entries.async_forward_entry_setups(entry, todo)


def _reload_lock_for(hass: HomeAssistant, _entry_id: str = "") -> asyncio.Lock:
    dom = hass.data.setdefault(DOMAIN, {})
    lock = dom.get("_reload_lock")
    if not isinstance(lock, asyncio.Lock):
        lock = dom["_reload_lock"] = asyncio.Lock()
    return lock


async def async_locked_reload(hass: HomeAssistant, entry_id: str) -> None:
    """Serialize config-entry reloads across options listeners and WS handlers."""
    async with _reload_lock_for(hass, entry_id):
        get_entry = getattr(hass.config_entries, "async_get_entry", None)
        if callable(get_entry) and get_entry(entry_id) is None:
            return
        await hass.config_entries.async_reload(entry_id)


def _can_apply_options_live(entry: UniHomeConfigEntry) -> bool:
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    cur_mode = entry.data.get(CONF_MODE, MODE_LOCAL)
    return bool(
        rt is not None
        and cur_mode == getattr(rt, "applied_mode", cur_mode)
        and _canonical_stack_options(entry.options) == _canonical_stack_options(rt.applied_options)
    )


async def _apply_live_options(hass: HomeAssistant, entry: UniHomeConfigEntry) -> None:
    rt: UniHomeRuntime = entry.runtime_data  # type: ignore[assignment]
    cur_opts = dict(entry.options)
    prev_opts, rt.applied_options = rt.applied_options, cur_opts
    if cur_opts.get("log_level") != prev_opts.get("log_level"):
        _apply_log_level(cur_opts.get("log_level", "warning"))
    if (prev_opts.get("ble_bindkeys") or prev_opts.get("bindkeys")) != (
        cur_opts.get("ble_bindkeys") or cur_opts.get("bindkeys")
    ):
        rt.invalidate_ble_cache()
    if cur_opts.get("pins") != prev_opts.get("pins"):
        rt.apply_pins()          # live changes (pins, import filters, display): no stack rebuild
    if cur_opts.get("filters") != prev_opts.get("filters"):
        await rt.async_apply_filters()
    if cur_opts.get("display") != prev_opts.get("display"):
        await rt.async_apply_display(prev_opts)
    if cur_opts.get("auto_enable_switch_flex_mode") and not prev_opts.get("auto_enable_switch_flex_mode"):
        rt.schedule_switch_flex_mode(force=True)
    if (
        cur_opts.get("ble_auto_discover_join", True) != prev_opts.get("ble_auto_discover_join", True)
        or cur_opts.get("ble_mesh_reset_self_heal", True) != prev_opts.get("ble_mesh_reset_self_heal", True)
        or cur_opts.get("ble_accept_unknown_plain") != prev_opts.get("ble_accept_unknown_plain")
        or cur_opts.get("ble") != prev_opts.get("ble")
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
        elif isinstance(cur_opts.get("ai"), Mapping) and cur_opts["ai"].get("enabled"):
            if getattr(rt, "ai", None) is not None:
                await _ensure_ai_agent(hass, entry, rt)


async def _async_options_updated(hass: HomeAssistant, entry: UniHomeConfigEntry) -> None:
    lock = _reload_lock_for(hass, entry.entry_id)
    if not lock.locked() and _can_apply_options_live(entry):
        await _apply_live_options(hass, entry)
        return
    async with lock:
        get_entry = getattr(hass.config_entries, "async_get_entry", None)
        if callable(get_entry) and get_entry(entry.entry_id) is None:
            return
        if _can_apply_options_live(entry):
            await _apply_live_options(hass, entry)
            return
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UniHomeConfigEntry) -> bool:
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
    platforms = (*PLATFORMS, *extra_ai) if extra_ai else PLATFORMS
    ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if not ok:
        return False
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is not None:
        from .bridges import xiaoai as xiaoai_bridge

        await xiaoai_bridge.async_detach(hass, rt)
        ai = _attached_ai(rt)
        if ai is not None:
            await ai.async_stop()
        await rt.async_stop()
        entry.runtime_data = None
    if not any(
        getattr(e, "runtime_data", None) is not None
        for e in hass.config_entries.async_entries(DOMAIN)
    ):
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(None)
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
        elif s.startswith("cloud_scenes_") or s in active_dids:
            return False
    return True


def __getattr__(name: str) -> Any:
    if name == "UniHomeRuntime":
        from .runtime import UniHomeRuntime

        return UniHomeRuntime
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
