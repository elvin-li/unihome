# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    import sys as _s
    _pm = _s.modules.get(__package__ or "")
    if _pm is not None:
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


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
    """Import split-backed entry modules on an executor thread to avoid event-loop I/O."""
    _prewarm_all_splits()
    if need_cid:
        with contextlib.suppress(ImportError):
            from unihome.transports.cloud.account import new_client_id as _  # noqa: F401
    if need_lan_brands:
        with contextlib.suppress(ImportError):
            from .ecosystems import lan_brands as _  # noqa: F401
    if need_haier:
        with contextlib.suppress(ImportError):
            from .ecosystems import haier_cloud as _  # noqa: F401
    if need_ai:
        with contextlib.suppress(ImportError):
            from .ai import control as _  # noqa: F401
    if need_ha_ble:
        with contextlib.suppress(ImportError):
            from unihome.ble import HaBluetoothSource as _  # noqa: F401
    if need_macos_ble:
        with contextlib.suppress(ImportError):
            from unihome.ble import sources as _  # noqa: F401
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
                if getattr(rt, "_smartcore_agent_loaded", False) and AI_PLATFORM not in extra_ai:
                    extra_ai.append(AI_PLATFORM)
                for plat in getattr(rt, "_ai_platforms_attempted", ()) or ():
                    if plat not in extra_ai:
                        extra_ai.append(plat)
                platforms = (*PLATFORMS, *extra_ai) if extra_ai else PLATFORMS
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
    """Import ``assist_pipeline`` off the event loop when Assist is available."""
    if not _has_ha_component(hass, "assist_pipeline"):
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
