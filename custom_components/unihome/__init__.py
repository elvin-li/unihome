"""UniHome: the whole local-first MIoT stack running inside Home Assistant."""
from __future__ import annotations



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


def _fallback_config_schema(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg


if cv is None or not hasattr(cv, "config_entry_only_config_schema"):
    class _FallbackCV:
        @staticmethod
        def config_entry_only_config_schema(_domain: str) -> Any:
            return _fallback_config_schema

    cv = _FallbackCV()  # type: ignore[assignment]
def _yaml_int_validator(lo: int, hi: int) -> Any:
    def _validate(value: Any) -> int:
        if isinstance(value, bool):
            raise vol.Invalid("expected an integer, got boolean")
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf")) or not value.is_integer()):
            raise vol.Invalid("expected an integer")
        try:
            num = int(value)
        except (TypeError, ValueError) as err:
            raise vol.Invalid(f"expected an integer: {err}") from err
        if num < lo or num > hi:
            raise vol.Invalid(f"value must be between {lo} and {hi}")
        return num

    return _validate
_YAML_BOOL = cv.boolean if cv is not None and hasattr(cv, "boolean") else bool
_AI_YAML_SCHEMA = vol.Schema(
    {
        vol.Optional(key): _yaml_int_validator(lo, hi)
        for key, (lo, hi) in YAML_AI_INT_BOUNDS.items()
    }
    | {
        vol.Optional("catalog_sensors_first"): _YAML_BOOL,
    },
    extra=vol.PREVENT_EXTRA,
)
_FEATURES_YAML_SCHEMA = vol.Schema(
    {
        vol.Optional("primary_labels"): _YAML_BOOL,
        vol.Optional("fridge_card"): _YAML_BOOL,
        vol.Optional("ai_direct_label"): _YAML_BOOL,
        vol.Optional("feature_settings_as_config"): _YAML_BOOL,
    },
    extra=vol.PREVENT_EXTRA,
)
_DOMAIN_YAML_SCHEMA = vol.Schema(
    {
        vol.Optional("ai"): _AI_YAML_SCHEMA,
        vol.Optional("features"): _FEATURES_YAML_SCHEMA,
    },
    extra=vol.PREVENT_EXTRA,
)
CONFIG_SCHEMA = vol.Schema(
    {vol.Optional(DOMAIN): vol.Any(None, _DOMAIN_YAML_SCHEMA)},
    extra=vol.ALLOW_EXTRA,
)
_LOG = logging.getLogger(__name__)
_PRELOAD_LOCK = threading.Lock()
# hass.data[DOMAIN] keys tests (or other hosts) may set to inject collaborators
INJECT_STACK_FACTORY = "stack_factory"     # build_stack replacement
INJECT_STACK_PARTS = "stack_parts"         # unihome.stack.StackParts
INJECT_SPEC_LOADER = "spec_loader"         # unihome.core.spec.SpecLoader
INJECT_ACCOUNT = "account_factory"         # (hass, entry) -> CloudAccountManager
INJECT_PROBE = "probe"                     # TCP probe for xiaomihub detection
async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    raw_yaml = config.get(DOMAIN) if isinstance(config, Mapping) else None
    data[DATA_YAML_OPTIONS] = normalize_yaml_options(raw_yaml)
    if not ensure_core_importable() and INJECT_STACK_FACTORY not in data:
        _LOG.error(
            "UniHome bundled core (_lib/unihome) is missing; install unihome.zip via HACS or GitHub Releases and restart Home Assistant"
        )
        return True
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
    miio_file = hass.config.path("unihome_miio2miot.json")
    # Spec patch & miio2miot overlay files are read while the loader is built off the event loop.
    kw: dict[str, Any] = {}
    if options is not None and _accepts_kw(sa.default_spec_loader, "options"):
        kw["options"] = options
    if _accepts_kw(sa.default_spec_loader, "miio2miot_file"):
        kw["miio2miot_file"] = miio_file
    return await run_blocking(hass, sa.default_spec_loader, session, cache_dir, patch_file, **kw)
def _preload_entry_imports(
    *,
    need_lan_brands: bool,
    need_haier: bool,
    need_ai: bool,
    need_ha_ble: bool,
    need_macos_ble: bool,
    need_cid: bool,
) -> None:
    """Import entry modules on an executor thread to avoid event-loop I/O."""
    if need_cid:
        with contextlib.suppress(ImportError):
            from unihome.transports.cloud.account import new_client_id as _
    if need_lan_brands:
        with contextlib.suppress(ImportError):
            from .ecosystems import lan_brands as _
    if need_haier:
        with contextlib.suppress(ImportError):
            from .ecosystems import haier_cloud as _
    if need_ai:
        with contextlib.suppress(ImportError):
            from .ai import control as _
    if need_ha_ble:
        with contextlib.suppress(ImportError):
            from unihome.ble import HaBluetoothSource as _
    if need_macos_ble:
        with contextlib.suppress(ImportError):
            from unihome.ble import sources as _
    if need_ha_ble or need_macos_ble:
        with contextlib.suppress(ImportError):
            from unihome.stack import StackParts as _  # noqa: F401
    for mod_loader in (
        lambda: __import__(f"{__package__}.core.cloud", fromlist=("CloudAccountManager",)),
        lambda: __import__(f"{__package__}.ecosystems.aqara", fromlist=("platform_options",)),
        lambda: __import__(f"{__package__}.runtime", fromlist=("UniHomeRuntime",)),
        lambda: __import__(f"{__package__}.migration.legacy", fromlist=("async_migrate_unique_ids",)),
        lambda: __import__(f"{__package__}.spatial.manager", fromlist=("SpatialRadarManager",)),
        lambda: __import__(f"{__package__}.bridges.xiaoai", fromlist=("async_attach",)),
        lambda: __import__(f"{__package__}.panel", fromlist=("async_register_panel",)),
        lambda: __import__("unihome.core.customizes.store", fromlist=("set_user_customizes",)),
        lambda: __import__("unihome.core.entities", fromlist=("build_entities",)),
        lambda: __import__("unihome.ble.catalog", fromlist=("ble_entities",)),
        lambda: __import__("unihome.transports.gateway_root.converters.zigbee", fromlist=("entities_for",)),
        lambda: __import__("unihome.transports.gateway_root.converters.mgl03", fromlist=("mgl03_entities",)),
    ):
        with contextlib.suppress(ImportError):
            mod_loader()
async def async_setup_entry(hass: HomeAssistant, entry: UniHomeConfigEntry) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    has_injected_factory = INJECT_STACK_FACTORY in data and data.get(INJECT_STACK_FACTORY) is not None
    raw_opts = entry.options if isinstance(getattr(entry, "options", None), Mapping) else {}
    ha_components = getattr(getattr(hass, "config", None), "components", ()) or ()
    raw_haier = raw_opts.get("haier")
    raw_ai = raw_opts.get("ai")
    yaml_opts = data.get(DATA_YAML_OPTIONS)
    yaml_ai = yaml_opts.get("ai") if isinstance(yaml_opts, Mapping) else None
    raw_ble_opt = raw_opts.get("ble")
    want_local_radio = (
        bool(raw_opts.get("ble_local_radio"))
        if "ble_local_radio" in raw_opts
        else bool(isinstance(raw_ble_opt, Mapping) and raw_ble_opt.get("local_radio"))
    )
    need_lan_brands = any(
        isinstance(v, Mapping) and isinstance(v.get("devices"), list) and v["devices"]
        for v in raw_opts.values()
    )
    preload_kw = {
        "need_lan_brands": need_lan_brands,
        "need_haier": bool(isinstance(raw_haier, Mapping) and raw_haier.get("enabled") is not False and raw_haier.get("devices")),
        "need_ai": bool((isinstance(raw_ai, Mapping) and raw_ai.get("enabled")) or (isinstance(yaml_ai, Mapping) and yaml_ai.get("enabled"))),
        "need_ha_ble": "bluetooth" in ha_components,
        "need_macos_ble": "bluetooth" not in ha_components and sys.platform == "darwin" and want_local_radio,
        "need_cid": not bool(raw_opts.get(CONF_CENTRAL_CLIENT_ID)),
    }

    def _init_stack_and_bus() -> tuple[Any, Any]:
        fac = None if has_injected_factory else sa.default_stack_factory()
        b = sa.new_bus()
        _preload_entry_imports(**preload_kw)
        return fac, b

    try:
        loaded_factory, bus = await run_blocking(hass, _init_stack_and_bus)
        factory = data.get(INJECT_STACK_FACTORY) or loaded_factory
    except sa.StackUnavailable as e:
        raise ConfigEntryNotReady(f"UniHome core not installed: {e}") from e
    except ImportError as e:
        mod_name = getattr(e, "name", None) or ""
        if mod_name and not str(mod_name).startswith("unihome"):
            raise ConfigEntryNotReady(f"Missing runtime dependency ({mod_name}): {e}") from e
        raise ConfigEntryNotReady(f"UniHome core import failed: {e}") from e

    ensure_client_id(hass, entry)
    if any(
        isinstance(v, Mapping) and isinstance(v.get("devices"), list) and v["devices"]
        for v in entry.options.values()
    ):
        from .ecosystems.lan_brands import sanitize_stored_lan_brands

        sanitize_stored_lan_brands(hass, entry)
    options = merged_options(merge_yaml_options(entry.options, data.get(DATA_YAML_OPTIONS)))
    options[CONF_MODE] = entry.data.get(CONF_MODE, MODE_LOCAL)
    _apply_log_level(options["log_level"], preserve_more_verbose=True)

    account = (data.get(INJECT_ACCOUNT) or _account)(hass, entry)
    rt: UniHomeRuntime | None = None
    stack: Any = None
    platforms_attempted = False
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
            inflight = data.get("_preload_task")
            if isinstance(inflight, asyncio.Task) and not inflight.done():
                await asyncio.shield(inflight)
                return

            def _warm() -> None:
                with _PRELOAD_LOCK:
                    with contextlib.suppress(Exception):
                        from .runtime import integration_version

                        integration_version()
                    with contextlib.suppress(Exception):
                        from unihome.core.spec_store import get_spec_store

                        store = get_spec_store()
                        if store.available:
                            store.stats()
                    with contextlib.suppress(Exception):
                        from unihome.transports.gateway_root.converters import catalog as xg3_catalog

                        if not xg3_catalog._use_rodata():
                            xg3_catalog.load()
                            from unihome.ble import catalog as ble_catalog

                            ble_catalog._ble_eid_table()
                    with contextlib.suppress(Exception):
                        from unihome.core.customizes.store import _use_rodata, load_customizes

                        if not _use_rodata():
                            load_customizes()
                    with contextlib.suppress(Exception):
                        from unihome.core.customizes import miio2miot

                        if not miio2miot._use_rodata():
                            miio2miot.for_model("_preload_")
                    with contextlib.suppress(Exception):
                        from unihome.core.customizes.product_names import (
                            _use_rodata_product_names,
                            load_product_names,
                        )

                        if not _use_rodata_product_names():
                            load_product_names()

            task = asyncio.create_task(run_blocking(hass, _warm))
            data["_preload_task"] = task
            try:
                await task
            finally:
                if data.get("_preload_task") is task:
                    data.pop("_preload_task", None)

        await asyncio.gather(
            _preload_haier(),
            _preload_event_loop_caches(),
            _preload_assist_pipeline(hass),
        )
        spec_loader = await _load_spec_loader()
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
            elif sys.platform == "darwin":
                raw_ble_opt = options.get("ble")
                want_local_radio = (
                    bool(options.get("ble_local_radio"))
                    if "ble_local_radio" in options
                    else bool(isinstance(raw_ble_opt, Mapping) and raw_ble_opt.get("local_radio"))
                )
                if want_local_radio:
                    from unihome.ble.sources import NativeMacosBleSource, has_native_macos_ble

                    if has_native_macos_ble():
                        import dataclasses
                        from unihome.stack import StackParts

                        def _native_macos_ble_src(adapter: Any) -> Any:
                            return NativeMacosBleSource(adapter)

                        if parts is None:
                            parts = StackParts(ble_source_factory=_native_macos_ble_src)
                        elif (
                            getattr(parts, "ble_source_factory", None) is None
                            and dataclasses.is_dataclass(parts)
                        ):
                            parts = dataclasses.replace(parts, ble_source_factory=_native_macos_ble_src)
            stack = await sa.build(factory, options, bus, providers, parts,
                                   config_dir=config_dir)
        except sa.StackUnavailable as e:
            raise ConfigEntryNotReady(str(e)) from e
        except ValueError as e:       # StackOptionsError: stored options are malformed
            raise ConfigEntryNotReady(f"UniHome settings are invalid: {e}") from e

        rt = rt_mod.UniHomeRuntime(hass, entry, stack, bus, account=account)
        rt.applied_mode = options[CONF_MODE]
        if _has_smartcore_enabled(options):
            with contextlib.suppress(Exception):
                _ = rt.smartcore.switchboard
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

        from .spatial.manager import SpatialRadarManager

        spatial_mgr = SpatialRadarManager(hass, str(getattr(entry, "entry_id", "unihome") or "unihome"), rt)
        hass.data.setdefault(DOMAIN, {})["spatial_manager"] = spatial_mgr
        rt.spatial = spatial_mgr
        await spatial_mgr.async_start()

        platforms_attempted = True
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        await rt.async_add_all(background_threshold=64)
        rt.apply_pins()
        rt.start_polling()
        if _has_smartcore_enabled(options):
            rt.smartcore.start_enabled()
        ai_opt = options.get("ai")
        if isinstance(ai_opt, Mapping) and ai_opt.get("enabled"):
            from .ai.control import attach as attach_ai

            attach_ai(hass, rt)
            await _ensure_ai_agent(hass, entry, rt)
        if _smartcore_gemini_enabled(options):
            await _ensure_smartcore_gemini_agent(hass, entry, rt)

        from .bridges import xiaoai as xiaoai_bridge

        await xiaoai_bridge.async_attach(hass, rt, lazy_when_disabled=True)

        from .panel import async_register_panel

        await async_register_panel(hass)
        rt.schedule_post_setup_trim(delay_s=5.0)
        ha_bus = getattr(hass, "bus", None)
        listen_once = getattr(ha_bus, "async_listen_once", None)
        if callable(listen_once):
            async def _async_on_ha_stop(_event: Any = None) -> None:
                if getattr(entry, "runtime_data", None) is rt:
                    await _async_stop_runtime(hass, rt)

            entry.async_on_unload(listen_once(EVENT_HOMEASSISTANT_STOP, _async_on_ha_stop))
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
            if platforms_attempted:
                platforms = _platforms_for_unload(rt, ai)
                with contextlib.suppress(Exception):
                    await hass.config_entries.async_unload_platforms(entry, platforms)
            sp_mgr = getattr(rt, "spatial", None)
            if sp_mgr is not None:
                with contextlib.suppress(Exception):
                    await sp_mgr.async_stop()
                dom = hass.data.get(DOMAIN)
                if isinstance(dom, dict) and dom.get("spatial_manager") is sp_mgr:
                    dom.pop("spatial_manager", None)
            try:
                await rt.async_stop()
            except Exception:
                _LOG.debug("runtime cleanup after setup failure failed", exc_info=True)
            if getattr(entry, "runtime_data", None) is rt:
                entry.runtime_data = None
        else:
            if stack is not None:
                was_started = getattr(stack, "started", None)
                stop_stack = getattr(stack, "stop", None)
                if callable(stop_stack):
                    try:
                        await sa.maybe_await(stop_stack())
                    except Exception:
                        _LOG.debug("stack cleanup after setup failure failed", exc_info=True)
                if was_started is False:
                    for name in ("ble_source", "router", "hub"):
                        obj = getattr(stack, name, None)
                        stop_fn = getattr(obj, "stop", None)
                        if callable(stop_fn):
                            try:
                                await sa.maybe_await(stop_fn())
                            except Exception:
                                _LOG.debug("%s cleanup after setup failure failed", name, exc_info=True)
                close_stack = getattr(stack, "async_close", None) or getattr(stack, "close", None)
                if callable(close_stack):
                    try:
                        await sa.maybe_await(close_stack())
                    except Exception:
                        _LOG.debug("stack close after setup failure failed", exc_info=True)
            close = getattr(account, "async_close", None)
            if callable(close):
                try:
                    await close()
                except Exception:
                    _LOG.debug("account cleanup after setup failure failed", exc_info=True)
        raise
def _apply_log_level(level: Any, *, preserve_more_verbose: bool = False) -> None:
    lvl_name = str(level or "warning").strip().upper()
    target = getattr(logging, lvl_name, logging.WARNING)
    if not isinstance(target, int):
        target = logging.WARNING
    for name in ("unihome", "custom_components.unihome"):
        lg = logging.getLogger(name)
        if preserve_more_verbose and lg.level != logging.NOTSET and lg.level < target:
            continue
        lg.setLevel(target)
def _attached_ai(rt: Any) -> Any:
    """Return already-attached AiManager without triggering lazy ``rt.ai`` creation."""
    if isinstance(getattr(type(rt), "attached_ai", None), property):
        return rt.attached_ai
    if isinstance(getattr(type(rt), "ai", None), property):
        ai = getattr(rt, "_ai", None)
        return None if type(ai) is object else ai
    return getattr(rt, "ai", None)


def _platforms_for_unload(rt: Any, ai: Any) -> tuple[str, ...]:
    from .const import AI_PLATFORM, AI_STT_PLATFORM, AI_TASK_PLATFORM, AI_TTS_PLATFORM

    extra_ai: list[str] = []
    for flag, plat in (
        ("agent_loaded", AI_PLATFORM),
        ("stt_loaded", AI_STT_PLATFORM),
        ("tts_loaded", AI_TTS_PLATFORM),
        ("task_loaded", AI_TASK_PLATFORM),
    ):
        if ai is not None and getattr(ai, flag, False) and plat not in extra_ai:
            extra_ai.append(plat)
    if rt is not None and getattr(rt, "_smartcore_agent_loaded", False) and AI_PLATFORM not in extra_ai:
        extra_ai.append(AI_PLATFORM)
    if rt is not None:
        for plat in getattr(rt, "_ai_platforms_attempted", ()) or ():
            if plat not in extra_ai:
                extra_ai.append(plat)
    return (*PLATFORMS, *extra_ai) if extra_ai else PLATFORMS


def _canonical_stack_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """Compare stack options with canonical Aqara transport config to ignore Zeroconf metadata churn."""
    from .ecosystems.aqara import platform_options

    opts = _stack_options(options)
    if isinstance(opts.get("gateways"), list):
        opts["gateways"] = [
            {k: v for k, v in g.items() if k != "auto_recover_mqtt"}
            if isinstance(g, Mapping) else g
            for g in opts["gateways"]
        ]
    opts["aqara_hubs"] = platform_options({
        "aqara": options.get("aqara"),
        "aqara_hubs": options.get("aqara_hubs"),
        "platforms": options.get("platforms"),
    }).get("aqara")
    return opts
def _has_smartcore_enabled(options: Mapping[str, Any] | None) -> bool:
    sc_opt = options.get("smartcore") if isinstance(options, Mapping) else None
    return isinstance(sc_opt, Mapping) and any(
        isinstance(sc_opt.get(k), Mapping) and sc_opt[k].get("enabled")
        for k in ("hap", "matter", "gemini")
    )
def _smartcore_gemini_enabled(options: Mapping[str, Any] | None) -> bool:
    sc = options.get("smartcore") if isinstance(options, Mapping) else None
    gem = sc.get("gemini") if isinstance(sc, Mapping) else None
    return bool(isinstance(gem, Mapping) and gem.get("enabled"))
def _has_ha_component(hass: Any, *names: str) -> bool:
    comps = getattr(getattr(hass, "config", None), "components", None)
    if not comps:
        return True
    return any(n in comps for n in names)
async def _preload_assist_pipeline(hass: HomeAssistant) -> None:
    """Import ``assist_pipeline`` off the event loop when Assist is explicitly loaded."""
    comps = getattr(getattr(hass, "config", None), "components", None)
    if not comps or "assist_pipeline" not in comps:
        return
    try:
        from homeassistant.helpers.importlib import async_import_module

        await async_import_module(hass, "homeassistant.components.assist_pipeline")
        await async_import_module(hass, "homeassistant.components.assist_pipeline.pipeline")
    except Exception:
        _LOG.debug("assist_pipeline preload skipped", exc_info=True)
async def _ensure_smartcore_gemini_agent(hass: HomeAssistant, entry: UniHomeConfigEntry, rt: Any) -> None:
    """Forward ``conversation`` or add the Gemini entity when SmartCore Gemini Home is enabled."""
    if not _has_ha_component(hass, "conversation"):
        return
    from .const import AI_PLATFORM
    from .conversation import add_missing_conversation_agents

    if getattr(rt, "_smartcore_agent_loaded", False):
        return
    if add_missing_conversation_agents(hass, entry, add_gemini=True):
        rt._smartcore_agent_loaded = True
        return
    ai = _attached_ai(rt)
    if ai is not None and getattr(ai, "agent_loaded", False):
        rt._smartcore_agent_loaded = True
        return
    attempted = getattr(rt, "_ai_platforms_attempted", None)
    if not isinstance(attempted, set):
        attempted = set()
        rt._ai_platforms_attempted = attempted
    attempted.add(AI_PLATFORM)
    await hass.config_entries.async_forward_entry_setups(entry, [AI_PLATFORM])
    rt._smartcore_agent_loaded = True
async def _ensure_ai_agent(hass: HomeAssistant, entry: UniHomeConfigEntry, rt: Any) -> None:
    """Forward active AI platforms on demand without adding entities while AI is off."""
    ai = _attached_ai(rt)
    if ai is None or not ai.enabled:
        return
    has_conv = _has_ha_component(hass, "conversation")
    has_assist = _has_ha_component(hass, "assist_pipeline", "conversation")
    has_ai_task = _has_ha_component(hass, "ai_task")
    if not (has_conv or has_assist or has_ai_task):
        return
    from .const import AI_PLATFORM, AI_STT_PLATFORM, AI_TASK_PLATFORM, AI_TTS_PLATFORM
    from .conversation import add_missing_conversation_agents

    todo: list[str] = []
    mark_flags: list[str] = []
    if has_conv and not ai.agent_loaded:
        if add_missing_conversation_agents(hass, entry, add_ai=True) or getattr(
            rt, "_smartcore_agent_loaded", False
        ):
            ai.agent_loaded = True
        else:
            mark_flags.append("agent_loaded")
            todo.append(AI_PLATFORM)
    if has_assist and ai.stt_cfg.enabled and not ai.stt_loaded:
        mark_flags.append("stt_loaded")
        todo.append(AI_STT_PLATFORM)
    if has_assist and ai.tts_cfg.enabled and not ai.tts_loaded:
        mark_flags.append("tts_loaded")
        todo.append(AI_TTS_PLATFORM)
    if has_ai_task and ai.task_cfg.enabled and not ai.task_loaded:
        mark_flags.append("task_loaded")
        todo.append(AI_TASK_PLATFORM)
    if todo:
        attempted = getattr(rt, "_ai_platforms_attempted", None)
        if not isinstance(attempted, set):
            attempted = set()
            rt._ai_platforms_attempted = attempted
        attempted.update(todo)
        await hass.config_entries.async_forward_entry_setups(entry, todo)
        for flag in mark_flags:
            setattr(ai, flag, True)
def _reload_lock_for(hass: HomeAssistant, _entry_id: str = "") -> asyncio.Lock:
    dom = hass.data.setdefault(DOMAIN, {})
    lock = dom.get("_reload_lock")
    if not isinstance(lock, asyncio.Lock):
        lock = dom["_reload_lock"] = asyncio.Lock()
    return lock
@contextlib.asynccontextmanager
async def _acquire_reload_lock(hass: HomeAssistant, entry_id: str = "") -> AsyncIterator[None]:
    """Serialize reload/unload/live-options; reentrant within the same task."""
    dom = hass.data.setdefault(DOMAIN, {})
    lock = _reload_lock_for(hass, entry_id)
    holders = dom.setdefault("_reload_lock_holders", {})
    key = id(lock)
    me = asyncio.current_task()
    if me is not None and holders.get(key) is me:
        yield
        return
    async with lock:
        if me is not None:
            holders[key] = me
        try:
            yield
        finally:
            if me is not None and holders.get(key) is me:
                holders.pop(key, None)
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
    try:
        async with _acquire_reload_lock(hass, entry_id):
            get_entry = getattr(hass.config_entries, "async_get_entry", None)
            if callable(get_entry) and get_entry(entry_id) is None:
                return
            await hass.config_entries.async_reload(entry_id)
    finally:
        dom = hass.data.get(DOMAIN) if isinstance(getattr(hass, "data", None), dict) else None
        rt = dom.get(entry_id) if isinstance(dom, dict) else None
        if rt is not None and getattr(rt, "reload_scheduled", False):
            rt.reload_scheduled = False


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
    if (
        cur_opts.get("ai") != prev_opts.get("ai")
        or cur_opts.get("ai_rules") != prev_opts.get("ai_rules")
        or cur_opts.get("ai_memory") != prev_opts.get("ai_memory")
        or cur_opts.get("ai_tasks") != prev_opts.get("ai_tasks")
    ):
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
        any_sc_on = _has_smartcore_enabled(cur_opts)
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
    rt0 = getattr(entry, "runtime_data", None)
    ai0 = _attached_ai(rt0) if rt0 is not None else None
    platforms = _platforms_for_unload(rt0, ai0)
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
