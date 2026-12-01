"""Reauth steps of the config flow: the saved cloud session was rejected, scan a new QR code.

# PARITY(xh): P0-1 -- xh reauths through its OAuth web page; we reuse the panel's QR login.

The running entry is not reloaded. The account swaps in the new session, which every cloud
transport reads through :class:`.cloud.LiveCloudApi`; local transports never notice.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from .const import merged_options

_LOG = logging.getLogger(__name__)


class ReauthSteps:
    """Mixin for :class:`.config_flow.UniHomeConfigFlow`."""

    _reauth_login: str | None = None
    _reauth_qr: dict[str, str] | None = None

    def _reauth_entry(self) -> Any:
        get = getattr(self, "_get_reauth_entry", None)
        if callable(get):
            try:
                return get()
            except Exception:
                pass
        entry_id = (getattr(self, "context", None) or {}).get("entry_id")
        return self.hass.config_entries.async_get_entry(entry_id) if entry_id else None

    def _reauth_account(self) -> Any:
        entry = self._reauth_entry()
        rt = getattr(entry, "runtime_data", None) if entry is not None else None
        return entry, getattr(rt, "account", None)

    async def async_step_reauth(self, entry_data: Any = None) -> Any:
        return await self.async_step_reauth_confirm()

    async def _reauth_new_qr(self, entry: Any, account: Any) -> dict[str, str] | None:
        region = (account.data or {}).get("region") or merged_options(dict(entry.options))["cloud_region"]
        try:
            res = await account.async_login_start(region, "qr")
        except Exception as e:
            _LOG.warning("reauth QR could not start: %s", type(e).__name__)
            return None
        self._reauth_login = res["flow_id"]
        self._reauth_qr = {"qr": res.get("qr_image_url") or "", "url": res.get("url") or ""}
        return self._reauth_qr

    def _reauth_form(self, errors: dict[str, str] | None = None) -> Any:
        qr = self._reauth_qr or {"qr": "", "url": ""}
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({}),
                                    errors=errors or {}, description_placeholders=dict(qr))

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> Any:
        entry, account = self._reauth_account()
        if entry is None or account is None:
            return self.async_abort(reason="reauth_not_loaded")
        if user_input is None or self._reauth_login is None:
            if await self._reauth_new_qr(entry, account) is None:
                return self.async_abort(reason="cannot_connect")
            return self._reauth_form()
        try:
            res = await account.async_login_poll(self._reauth_login)
        except Exception as e:
            _LOG.warning("reauth poll failed: %s", type(e).__name__)
            res = {"state": "error"}
        state = res.get("state")
        if state == "pending":
            return self._reauth_form({"base": "scan_pending"})
        if state != "done":
            self._reauth_login = None
            if await self._reauth_new_qr(entry, account) is None:
                return self.async_abort(reason="cannot_connect")
            return self._reauth_form({"base": "qr_expired" if state == "expired" else "login_failed"})
        self._reauth_login = None
        return self.async_abort(reason="reauth_successful")
