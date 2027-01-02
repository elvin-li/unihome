"""Config flow: choose cloud or local; cloud shows the QR code next. Options flow covers SmartCore bridges and Gemini; all other settings live in the panel."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback

from ._bootstrap import ensure_core_importable
from .const import CONF_MODE, DOMAIN, MODE_CLOUD, MODE_LOCAL, PANEL_URL_PATH
from .core.login_flow import CloudLoginSteps
from .core.reauth import ReauthSteps
from .ecosystems.aqara import AQARA_SERVICES as _AQARA_SERVICES

ensure_core_importable()

_LOG = logging.getLogger(__name__)
_CLEANUP_TASKS: set[asyncio.Task[Any]] = set()


def _on_cleanup_task_done(task: asyncio.Task[Any]) -> None:
    _CLEANUP_TASKS.discard(task)
    if not task.cancelled():
        exc = task.exception()
        if exc is not None:
            _LOG.debug("config flow cleanup task failed: %s", type(exc).__name__)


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


_SMARTCORE_GEMINI_PROTOCOLS: tuple[str, ...] = ("auto", "gemini", "openai")


def _port_validator() -> Any:
    """Return a 1..65535 port validator compatible with both HA voluptuous and offline stubs."""
    if hasattr(vol, "All") and hasattr(vol, "Coerce") and hasattr(vol, "Range"):
        return vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))
    return int


def _parse_port(raw: Any, default: int) -> int | None:
    """Parse a TCP/UDP port in 1..65535, returning None if invalid."""
    val = default if raw is None else raw
    if isinstance(val, bool):
        return None
    try:
        port = int(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return port if 1 <= port <= 65535 else None


class UniHomeOptionsFlow(OptionsFlow):
    """Settings live in the panel; supports closing unchanged OR jumping to SmartCore setup steps."""

    def _cur_entry(self) -> Any:
        try:
            return self.config_entry
        except (AttributeError, ValueError):
            return getattr(self, "_entry", None)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> Any:
        entry = self._cur_entry()
        if user_input is not None:
            section = str(user_input.get("section") or "close")
            if section == "smartcore_hap":
                return await self.async_step_smartcore_hap()
            if section == "smartcore_matter":
                return await self.async_step_smartcore_matter()
            if section == "smartcore_gemini":
                return await self.async_step_smartcore_gemini()
            return self.async_create_entry(title="", data=dict(getattr(entry, "options", None) or {}))

        from homeassistant.helpers.selector import (
            SelectSelector,
            SelectSelectorConfig,
            SelectSelectorMode,
        )

        schema = vol.Schema({
            vol.Optional("section", default="close"): SelectSelector(
                SelectSelectorConfig(
                    options=["close", "smartcore_hap", "smartcore_matter", "smartcore_gemini"],
                    mode=SelectSelectorMode.LIST,
                    translation_key="smartcore_section",
                )
            )
        })
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            description_placeholders={"panel": f"/{PANEL_URL_PATH}"},
        )

    async def _async_smartcore_bridge_step(
        self,
        *,
        step_id: str,
        section: str,
        port_key: str,
        default_port_num: int,
        name_key: str,
        user_input: dict[str, Any] | None,
        extra_bool_key: str | None = None,
    ) -> Any:
        entry = self._cur_entry()
        opts = dict(getattr(entry, "options", None) or {})
        sc = dict(opts.get("smartcore") or {})
        sub = dict(sc.get(section) or {})
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("back_to_menu"):
                return await self.async_step_init()
            port = _parse_port(user_input.get(port_key), default_port_num)
            label = str(user_input.get(name_key) if name_key in user_input else "UniHome SmartCore Bridge").strip()
            if port is None:
                errors[port_key] = "invalid_port"
            elif not label or len(label) > 64:
                errors[name_key] = "invalid_name"
            else:
                sub["enabled"] = bool(user_input.get("enabled", False))
                sub[port_key] = port
                sub[name_key] = label
                if extra_bool_key is not None:
                    sub[extra_bool_key] = bool(user_input.get(extra_bool_key, True))
                sc[section] = sub
                opts["smartcore"] = sc
                return self.async_create_entry(title="", data=opts)
        cur_port = _parse_port(sub.get(port_key), default_port_num) or default_port_num
        fields: dict[Any, Any] = {
            vol.Optional("enabled", default=bool(sub.get("enabled", False))): bool,
            vol.Optional(name_key, default=str(sub.get(name_key) or "UniHome SmartCore Bridge")): str,
            vol.Optional(port_key, default=cur_port): _port_validator(),
        }
        if extra_bool_key is not None:
            fields[vol.Optional(extra_bool_key, default=bool(sub.get(extra_bool_key, True)))] = bool
        fields[vol.Optional("back_to_menu", default=False)] = bool
        return self.async_show_form(step_id=step_id, data_schema=vol.Schema(fields), errors=errors)

    async def async_step_smartcore_hap(self, user_input: dict[str, Any] | None = None) -> Any:
        return await self._async_smartcore_bridge_step(
            step_id="smartcore_hap",
            section="hap",
            port_key="port",
            default_port_num=21064,
            name_key="bridge_name",
            user_input=user_input,
        )

    async def async_step_smartcore_matter(self, user_input: dict[str, Any] | None = None) -> Any:
        return await self._async_smartcore_bridge_step(
            step_id="smartcore_matter",
            section="matter",
            port_key="listen_port",
            default_port_num=5540,
            name_key="node_label",
            user_input=user_input,
            extra_bool_key="strip_global_ipv6",
        )

    async def async_step_smartcore_gemini(self, user_input: dict[str, Any] | None = None) -> Any:
        from homeassistant.helpers.selector import (
            SelectSelector,
            SelectSelectorConfig,
            SelectSelectorMode,
        )

        entry = self._cur_entry()
        opts = dict(getattr(entry, "options", None) or {})
        sc = dict(opts.get("smartcore") or {})
        gem = dict(sc.get("gemini") or {})
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("back_to_menu"):
                return await self.async_step_init()
            proto_raw = user_input.get("protocol")
            protocol = "auto" if proto_raw is None else str(proto_raw).strip().lower()
            burl = str(user_input.get("base_url") if "base_url" in user_input else "https://generativelanguage.googleapis.com").strip()
            mdl = str(user_input.get("model") if "model" in user_input else "gemini-2.5-flash").strip()
            if protocol not in _SMARTCORE_GEMINI_PROTOCOLS:
                errors["protocol"] = "invalid_protocol"
            elif not burl or not (burl.startswith("http://") or burl.startswith("https://")):
                errors["base_url"] = "invalid_url"
            elif not mdl:
                errors["model"] = "invalid_model"
            else:
                gem["enabled"] = bool(user_input.get("enabled", False))
                gem["protocol"] = protocol
                gem["base_url"] = burl
                gem["model"] = mdl
                gem["local_fast_intent"] = bool(user_input.get("local_fast_intent", True))
                sc["gemini"] = gem
                opts["smartcore"] = sc
                return self.async_create_entry(title="", data=opts)
        cur_proto = str(gem.get("protocol") or "auto").strip().lower()
        if cur_proto not in _SMARTCORE_GEMINI_PROTOCOLS:
            cur_proto = "auto"
        schema = vol.Schema({
            vol.Optional("enabled", default=bool(gem.get("enabled", False))): bool,
            vol.Optional("protocol", default=cur_proto): SelectSelector(
                SelectSelectorConfig(
                    options=list(_SMARTCORE_GEMINI_PROTOCOLS),
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key="protocol",
                )
            ),
            vol.Optional("base_url", default=str(gem.get("base_url") or "https://generativelanguage.googleapis.com")): str,
            vol.Optional("model", default=str(gem.get("model") or "gemini-2.5-flash")): str,
            vol.Optional("local_fast_intent", default=bool(gem.get("local_fast_intent", True))): bool,
            vol.Optional("back_to_menu", default=False): bool,
        })
        return self.async_show_form(step_id="smartcore_gemini", data_schema=schema, errors=errors)


class UniHomeConfigFlow(CloudLoginSteps, ReauthSteps, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    def async_get_options_flow(config_entry: Any) -> UniHomeOptionsFlow:
        flow = UniHomeOptionsFlow()
        # Real HA provides OptionsFlow.config_entry as a read-only property once
        # attached to hass; offline stubs expose a plain class attribute.
        if not isinstance(getattr(type(flow), "config_entry", None), property):
            flow.config_entry = config_entry
        return flow

    def __init__(self) -> None:
        self._central: list[dict[str, Any]] = []
        self._aqara: list[dict[str, Any]] = []
        self._enable_esphome: bool = True

    @callback
    def async_remove(self) -> None:
        """Clean up active login or reauth flows if the config flow is closed early."""
        acc, self._login_account = self._login_account, None
        self._login_flow = None
        self._login_qr = None
        self._xh_accounts = None
        self._discovered_homes = None
        reauth_fid = getattr(self, "_reauth_login", None)
        r_acc = None
        if reauth_fid:
            self._reauth_login = None
            _entry, r_acc = self._reauth_account()

        close_needed = acc is not None and callable(getattr(acc, "async_close", None))
        cancel_needed = bool(
            reauth_fid and r_acc is not None and callable(getattr(r_acc, "async_login_cancel", None))
        )
        if not close_needed and not cancel_needed:
            return

        async def _cleanup() -> None:
            if close_needed and acc is not None:
                with contextlib.suppress(Exception):
                    await acc.async_close()
            if cancel_needed and r_acc is not None:
                with contextlib.suppress(Exception):
                    await r_acc.async_login_cancel(reauth_fid)

        hass = getattr(self, "hass", None)
        spawn = getattr(hass, "async_create_task", None) if hass is not None else None
        coro = _cleanup()
        try:
            if callable(spawn):
                spawn(coro)
            else:
                task = asyncio.get_running_loop().create_task(coro)
                _CLEANUP_TASKS.add(task)
                task.add_done_callback(_on_cleanup_task_done)
        except Exception:
            coro.close()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> Any:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if not ensure_core_importable():
            return self.async_abort(reason="core_missing")
        if user_input is not None:
            mode = user_input.get(CONF_MODE)
            if mode not in (MODE_CLOUD, MODE_LOCAL):
                return self.async_show_form(
                    step_id="user",
                    data_schema=_mode_schema(),
                    errors={"base": "invalid_mode"},
                    description_placeholders={"panel": f"/{PANEL_URL_PATH}"},
                )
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
            entries = self._async_current_entries()
            return self.async_abort(reason="already_configured" if entries else "no_host")
        central = _central_from_discovery(discovery_info)
        if central is None:
            return self.async_abort(reason="no_host")
        from unihome.core.values import safe_int

        for entry in self._async_current_entries():
            hosts = list(entry.options.get("central_hosts") or [])
            already = any(
                isinstance(h, dict)
                and h.get("host") == central["host"]
                and (safe_int(h.get("port"), 8883) or 8883) == central["port"]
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
