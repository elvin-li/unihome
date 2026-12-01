"""UniHome: the whole local-first MIoT stack running inside Home Assistant."""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from . import stack_adapter as sa
from .const import CONF_MODE, DOMAIN, MODE_LOCAL, PLATFORMS, merged_options
from .runtime import UniHomeRuntime

_LOG = logging.getLogger(__name__)

SECRETS_STORE_KEY = f"{DOMAIN}.secrets"
SECRETS_STORE_VERSION = 1


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    from .websocket import async_register_commands

    hass.data.setdefault(DOMAIN, {})
    async_register_commands(hass)
    return True


def _providers(hass: HomeAssistant, options: dict[str, Any]) -> sa.Providers:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from homeassistant.helpers.storage import Store

    store = Store(hass, SECRETS_STORE_VERSION, SECRETS_STORE_KEY, private=True)

    async def load() -> dict[str, Any]:
        return (await store.async_load()) or {}

    async def save(data: dict[str, Any]) -> None:
        await store.async_save(data)

    return sa.Providers(
        session=async_get_clientsession(hass),
        cache_dir=hass.config.path(".storage", "unihome_spec"),
        load_secrets=load,
        save_secrets=save,
        central_hosts=list(options.get("central_hosts") or []),
        log=logging.getLogger("unihome"),
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = hass.data.setdefault(DOMAIN, {})
    try:
        factory = data.get("stack_factory") or sa.default_stack_factory()
        bus = sa.new_bus()
    except (sa.StackUnavailable, ImportError) as e:
        raise ConfigEntryNotReady(f"UniHome core not installed: {e}") from e

    options = merged_options(dict(entry.options))
    options[CONF_MODE] = entry.data.get(CONF_MODE, MODE_LOCAL)
    logging.getLogger("unihome").setLevel(str(options["log_level"]).upper())
    try:
        stack = await sa.build(factory, options, bus, _providers(hass, options))
    except sa.StackUnavailable as e:
        raise ConfigEntryNotReady(str(e)) from e

    rt = UniHomeRuntime(hass, entry, stack, bus)
    rt.start()
    entry.runtime_data = rt
    try:
        await sa.maybe_await(stack.start())
    except Exception as e:
        await rt.async_stop()
        raise ConfigEntryNotReady(f"UniHome stack failed to start: {type(e).__name__}") from e

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await rt.async_add_all()

    from .panel import async_register_panel

    await async_register_panel(hass)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    rt: UniHomeRuntime | None = getattr(entry, "runtime_data", None)
    if rt is not None:
        await rt.async_stop()
    if ok:
        from .panel import async_unregister_panel

        async_unregister_panel(hass)
    return ok
