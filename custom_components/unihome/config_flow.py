"""Config flow: one step (cloud login or local only). Everything else lives in the panel."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow

from .const import CONF_MODE, DOMAIN, MODE_CLOUD, MODE_LOCAL, PANEL_URL_PATH

_LOG = logging.getLogger(__name__)


def _mode_schema(default: str = MODE_CLOUD) -> vol.Schema:
    from homeassistant.helpers.selector import (
        SelectSelector,
        SelectSelectorConfig,
        SelectSelectorMode,
    )

    return vol.Schema({
        vol.Required(CONF_MODE, default=default): SelectSelector(SelectSelectorConfig(
            options=[MODE_CLOUD, MODE_LOCAL],
            mode=SelectSelectorMode.LIST,
            translation_key="mode",
        )),
    })


def _central_from_discovery(info: Any) -> dict[str, Any] | None:
    host = getattr(info, "host", None) or str(getattr(info, "ip_address", "") or "")
    port = getattr(info, "port", None) or 8883
    if not host:
        return None
    return {"host": str(host), "port": int(port)}


class UniHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._central: list[dict[str, Any]] = []

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> Any:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            mode = user_input.get(CONF_MODE)
            if mode not in (MODE_CLOUD, MODE_LOCAL):
                return self.async_show_form(step_id="user", data_schema=_mode_schema(),
                                            errors={"base": "invalid_mode"})
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            options: dict[str, Any] = {}
            if self._central:
                options["central_hosts"] = self._central
            return self.async_create_entry(title="UniHome", data={CONF_MODE: mode}, options=options)
        return self.async_show_form(
            step_id="user",
            data_schema=_mode_schema(),
            description_placeholders={"panel": f"/{PANEL_URL_PATH}"},
        )

    async def async_step_zeroconf(self, discovery_info: Any) -> Any:
        """``_miot-central._tcp`` seen by HA's zeroconf browser. Browse only: we never advertise."""
        central = _central_from_discovery(discovery_info)
        if central is None:
            return self.async_abort(reason="no_host")
        for entry in self._async_current_entries():
            hosts = list(entry.options.get("central_hosts") or [])
            if central not in hosts:
                hosts.append(central)
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, "central_hosts": hosts})
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self._central = [central]
        self.context["title_placeholders"] = {"name": "Xiaomi central hub"}
        return await self.async_step_user()
