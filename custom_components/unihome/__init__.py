"""UniHome: the whole local-first MIoT stack running inside Home Assistant."""
from __future__ import annotations

import inspect
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from ._bootstrap import ensure_core_importable

ensure_core_importable()

from . import stack_adapter as sa  # noqa: E402
from .const import CONF_CENTRAL_CLIENT_ID, CONF_MODE, DOMAIN, LIVE_KEYS, MODE_LOCAL, PLATFORMS, merged_options  # noqa: E402
from .runtime import UniHomeRuntime  # noqa: E402

_LOG = logging.getLogger(__name__)

# hass.data[DOMAIN] keys tests (or other hosts) may set to inject collaborators
INJECT_STACK_FACTORY = "stack_factory"     # build_stack replacement
INJECT_STACK_PARTS = "stack_parts"         # unihome.stack.StackParts
INJECT_SPEC_LOADER = "spec_loader"         # unihome.core.spec.SpecLoader
INJECT_ACCOUNT = "account_factory"         # (hass, entry) -> CloudAccountManager
INJECT_PROBE = "probe"                     # TCP probe for xiaomihub detection


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    from .services import async_register_services
    from .websocket import async_register_commands

    hass.data.setdefault(DOMAIN, {})
    async_register_commands(hass)
    async_register_services(hass)
    return True


def _account(hass: HomeAssistant, entry: ConfigEntry) -> Any:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from .cloud import CloudAccountManager, make_qr_fetcher

    return CloudAccountManager(
        hass,
        fetch_qr=make_qr_fetcher(async_get_clientsession(hass)),
        manual_bindkeys=lambda: merged_options(dict(entry.options)).get("ble_bindkeys") or {},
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
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CENTRAL_CLIENT_ID: cid})
    return cid


def _poke_central(stack: Any) -> None:
    """After a cert renewal: central transports move to the new cert now."""
    for t in getattr(stack, "transports", None) or ():
        poke = getattr(t, "notify_cert_changed", None)
        if callable(poke):
            poke()


async def _spec_loader(hass: HomeAssistant) -> Any:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    # the spec patch files are read while the loader is built: off the event loop
    return await hass.async_add_executor_job(
        sa.default_spec_loader, session, hass.config.path(".storage", "unihome_spec"),
        hass.config.path("unihome_spec_patches.json"))


def _accepts_kw(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    try:
        factory = data.get(INJECT_STACK_FACTORY) or sa.default_stack_factory()
        bus = sa.new_bus()
    except (sa.StackUnavailable, ImportError) as e:
        raise ConfigEntryNotReady(f"UniHome core not installed: {e}") from e

    ensure_client_id(hass, entry)
    options = merged_options(dict(entry.options))
    options[CONF_MODE] = entry.data.get(CONF_MODE, MODE_LOCAL)
    logging.getLogger("unihome").setLevel(str(options["log_level"]).upper())

    account = (data.get(INJECT_ACCOUNT) or _account)(hass, entry)
    if not getattr(account, "client_id", True):
        account.client_id = str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or "")
    allow_import = options[CONF_MODE] != MODE_LOCAL
    if _accepts_kw(account.async_load, "auto_import"):
        await account.async_load(auto_import=allow_import)
    else:
        await account.async_load()
    # If auto-import brought the central hub's client_id (matching the imported cert CN), keep it
    acc_cid = str(getattr(account, "client_id", "") or "")
    if acc_cid and acc_cid != str(entry.options.get(CONF_CENTRAL_CLIENT_ID) or ""):
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_CENTRAL_CLIENT_ID: acc_cid})
        options[CONF_CENTRAL_CLIENT_ID] = acc_cid
    spec_loader = data.get(INJECT_SPEC_LOADER) or await _spec_loader(hass)
    try:
        providers = sa.make_providers(account=account, options=options, spec_loader=spec_loader,
                                      config_dir=getattr(getattr(hass, "config", None), "config_dir", None),
                                      probe=data.get(INJECT_PROBE), hass=hass)
        stack = await sa.build(factory, options, bus, providers, data.get(INJECT_STACK_PARTS))
    except sa.StackUnavailable as e:
        raise ConfigEntryNotReady(str(e)) from e
    except ValueError as e:       # StackOptionsError: stored options are malformed
        raise ConfigEntryNotReady(f"UniHome settings are invalid: {e}") from e

    rt = UniHomeRuntime(hass, entry, stack, bus, account=account)
    rt.start()
    entry.runtime_data = rt
    try:
        await sa.maybe_await(stack.start())
    except Exception as e:
        await rt.async_stop()
        raise ConfigEntryNotReady(f"UniHome stack failed to start: {type(e).__name__}") from e

    from .migrate import async_migrate_unique_ids

    try:
        await async_migrate_unique_ids(hass, entry)
    except Exception:
        _LOG.exception("unique id migration failed; entities keep their old ids")
    rt.load_filters()
    if callable(getattr(account, "start_cert_renewal", None)):
        account.cert_listeners.append(lambda: _poke_central(stack))
        account.start_cert_renewal()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await rt.async_add_all()
    rt.apply_pins()
    rt.start_polling()

    from .panel import async_register_panel

    await async_register_panel(hass)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


def _stack_options(options: Any) -> dict[str, Any]:
    return {k: v for k, v in merged_options(dict(options or {})).items() if k not in LIVE_KEYS}


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is not None and _stack_options(entry.options) == _stack_options(rt.applied_options):
        old, rt.applied_options = rt.applied_options, dict(entry.options)
        rt.apply_pins()          # live changes (pins, import filters, display): no stack rebuild
        await rt.async_apply_filters()
        await rt.async_apply_display(old)
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is not None:
        await rt.async_stop()
        entry.runtime_data = None
    if ok:
        from .panel import async_unregister_panel

        async_unregister_panel(hass)
    return ok
