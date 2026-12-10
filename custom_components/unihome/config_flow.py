"""Config flow: choose cloud or local; cloud shows the QR code next. Everything else lives in the panel."""
from __future__ import annotations

import contextlib
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlow

from ._bootstrap import ensure_core_importable
from .const import CONF_MODE, DOMAIN, MODE_CLOUD, MODE_LOCAL, PANEL_URL_PATH
from .core.login_flow import CloudLoginSteps
from .core.reauth import ReauthSteps
from .ecosystems.aqara import AQARA_SERVICES as _AQARA_SERVICES

ensure_core_importable()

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
        vol.Optional("enable_esphome", default=True): bool,
    })


def _is_standby_central_discovery(info: Any) -> bool:
    props = getattr(info, "properties", None) or {}
    if not isinstance(props, dict):
        return False
    raw_prof = props.get("profile") or props.get(b"profile")
    if not raw_prof:
        return False
    try:
        from unihome.transports.central_mips.mdns import decode_profile

        prof_s = raw_prof.decode("utf-8", "ignore") if isinstance(raw_prof, (bytes, bytearray)) else str(raw_prof)
        prof = decode_profile(prof_s)
        return bool(prof is not None and not prof.usable)
    except Exception:
        return False


def _zeroconf_host(info: Any) -> str:
    """Return the first non-link-local IPv6 host/address from zeroconf discovery info."""
    cands: list[Any] = [getattr(info, "host", None), getattr(info, "ip_address", None)]
    addrs = getattr(info, "ip_addresses", None)
    if addrs:
        cands.extend(addrs)
    for cand in cands:
        s = str(cand or "").strip()
        if s and not s.lstrip("[").lower().startswith("fe80:"):
            return s
    return ""


def _central_from_discovery(info: Any) -> dict[str, Any] | None:
    if _is_standby_central_discovery(info):
        return None
    host = _zeroconf_host(info)
    port = getattr(info, "port", None) or 8883
    if not host:
        return None
    return {"host": host, "port": int(port)}


def _aqara_from_discovery(info: Any) -> dict[str, Any] | None:
    stype = str(getattr(info, "type", "") or "")
    if stype not in _AQARA_SERVICES:
        return None
    from .ecosystems.aqara import hub_from_zeroconf

    host = _zeroconf_host(info)
    name = str(getattr(info, "name", "") or "").removesuffix("." + stype)
    return hub_from_zeroconf(stype, name, host, getattr(info, "port", None),
                             getattr(info, "properties", None))


class UniHomeOptionsFlow(OptionsFlow):
    """Settings live in the panel; "Configure" only points there and keeps the options as they are."""

    def __init__(self, entry: Any = None) -> None:
        self._entry = entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> Any:
        entry = self._entry or getattr(self, "config_entry", None)
        if user_input is not None:
            return self.async_create_entry(title="", data=dict(getattr(entry, "options", None) or {}))
        return self.async_show_form(step_id="init", data_schema=vol.Schema({}),
                                    description_placeholders={"panel": f"/{PANEL_URL_PATH}"})


class UniHomeConfigFlow(CloudLoginSteps, ReauthSteps, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: Any) -> UniHomeOptionsFlow:
        return UniHomeOptionsFlow(config_entry)

    def __init__(self) -> None:
        self._central: list[dict[str, Any]] = []
        self._aqara: list[dict[str, Any]] = []
        self._enable_esphome: bool = True

    async def async_remove(self) -> None:
        """Clean up active login or reauth flows if the config flow is closed early."""
        await self._login_finish()
        reauth_fid = getattr(self, "_reauth_login", None)
        if reauth_fid:
            self._reauth_login = None
            _entry, r_acc = self._reauth_account()
            cancel = getattr(r_acc, "async_login_cancel", None) if r_acc is not None else None
            if callable(cancel):
                with contextlib.suppress(Exception):
                    await cancel(reauth_fid)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> Any:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if not ensure_core_importable():
            return self.async_abort(reason="core_missing")
        if user_input is not None:
            mode = user_input.get(CONF_MODE)
            if mode not in (MODE_CLOUD, MODE_LOCAL):
                return self.async_show_form(step_id="user", data_schema=_mode_schema(),
                                            errors={"base": "invalid_mode"})
            self._enable_esphome = bool(user_input.get("enable_esphome", True))
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            if mode == MODE_CLOUD:
                return await self.async_step_cloud_qr()     # inline QR step
            options: dict[str, Any] = {
                "transports": {
                    "cloud_http": {"enabled": False},
                    "cloud_mqtt": {"enabled": False},
                }
            }
            if self._central:
                options["central_hosts"] = self._central
            if self._aqara:
                options["aqara_hubs"] = self._aqara
            if not self._enable_esphome:
                options["esphome"] = {"enabled": False}
            return self.async_create_entry(title="UniHome", data={CONF_MODE: mode}, options=options)
        return self.async_show_form(
            step_id="user",
            data_schema=_mode_schema(),
            description_placeholders={"panel": f"/{PANEL_URL_PATH}"},
        )

    async def async_step_zeroconf(self, discovery_info: Any) -> Any:
        """``_miot-central._tcp`` or an Aqara service seen by HA's zeroconf browser.
        Browse only: we never advertise or contact the host."""
        if str(getattr(discovery_info, "type", "") or "") in _AQARA_SERVICES:
            return await self._aqara_discovered(discovery_info)
        if _is_standby_central_discovery(discovery_info):
            host = _zeroconf_host(discovery_info)
            entries = self._async_current_entries()
            if host:
                for entry in entries:
                    hosts = list(entry.options.get("central_hosts") or [])
                    filtered = [
                        h for h in hosts
                        if not (isinstance(h, dict) and not h.get("manual") and str(h.get("host") or "").strip() == host)
                    ]
                    if len(filtered) != len(hosts):
                        self.hass.config_entries.async_update_entry(
                            entry, options={**entry.options, "central_hosts": filtered})
            return self.async_abort(reason="already_configured" if entries else "no_host")
        central = _central_from_discovery(discovery_info)
        if central is None:
            return self.async_abort(reason="no_host")
        for entry in self._async_current_entries():
            hosts = list(entry.options.get("central_hosts") or [])
            already = any(
                isinstance(h, dict)
                and h.get("host") == central["host"]
                and int(h.get("port") or 8883) == central["port"]
                for h in hosts
            )
            if not already:
                hosts.append(central)
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, "central_hosts": hosts})
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self._central = [central]
        self.context["title_placeholders"] = {"name": "Xiaomi central hub"}
        return await self.async_step_user()

    async def _aqara_discovered(self, discovery_info: Any) -> Any:
        hub = _aqara_from_discovery(discovery_info)
        if hub is None:
            return self.async_abort(reason="no_host")
        from .ecosystems.aqara import merge_hub

        for entry in self._async_current_entries():
            hubs = merge_hub(list(entry.options.get("aqara_hubs") or []), hub)
            if hubs is not None:            # new or changed hub: the reload adds it
                self.hass.config_entries.async_update_entry(
                    entry, options={**entry.options, "aqara_hubs": hubs})
            return self.async_abort(reason="already_configured")
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        self._aqara = [hub]
        self.context["title_placeholders"] = {"name": hub.get("name") or "Aqara hub"}
        return await self.async_step_user()
