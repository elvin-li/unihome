"""Reauth steps of the config flow: scan a new QR code when the saved cloud session is rejected.

Uses the same QR/OAuth login as the panel.

The running entry is not reloaded. The account swaps in the new session, which every cloud
transport reads through :class:`.cloud.LiveCloudApi`; local transports never notice.
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any

import voluptuous as vol

_LOG = logging.getLogger(__name__)


class ReauthSteps:
    """Mixin for :class:`.config_flow.UniHomeConfigFlow`."""

    _reauth_login: str | None = None
    _reauth_method: str = "qr"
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
        data = account.data or {}
        region = data.get("region") or (entry.options or {}).get("cloud_region") or "cn"
        method = "qr"
        if data.get("auth_style") == "oauth":
            methods_fn = getattr(account, "methods", None)
            avail = methods_fn(region) if callable(methods_fn) else ("qr", "oauth")
            if "oauth" in (avail or ()):
                method = "oauth"
        if self._reauth_login:
            cancel = getattr(account, "async_login_cancel", None)
            old_fid, self._reauth_login = self._reauth_login, None
            if callable(cancel):
                with contextlib.suppress(Exception):
                    await cancel(old_fid)
        try:
            res = await account.async_login_start(region, method)
        except Exception as e:
            _LOG.warning("reauth %s could not start: %s", method, type(e).__name__)
            self._reauth_qr = None
            return None
        self._reauth_method = method
        self._reauth_login = res["flow_id"]
        self._reauth_qr = {"qr": res.get("qr_image_url") or "", "url": res.get("url") or ""}
        return self._reauth_qr

    def _reauth_form(self, errors: dict[str, str] | None = None) -> Any:
        qr = self._reauth_qr or {"qr": "", "url": ""}
        schema = (
            vol.Schema({vol.Optional("code_or_url", default=""): str})
            if self._reauth_method == "oauth"
            else vol.Schema({})
        )
        return self.async_show_form(step_id="reauth_confirm", data_schema=schema,
                                    errors=errors or {}, description_placeholders=dict(qr))

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> Any:
        entry, account = self._reauth_account()
        if entry is None or account is None:
            self._reauth_login = None
            self._reauth_qr = None
            return self.async_abort(reason="reauth_not_loaded")
        if user_input is None or self._reauth_login is None:
            if await self._reauth_new_qr(entry, account) is None:
                self._reauth_login = None
                self._reauth_qr = None
                return self.async_abort(reason="cannot_connect")
            return self._reauth_form()
        try:
            code_or_url = str(user_input.get("code_or_url") or "").strip() if self._reauth_method == "oauth" else ""
            if code_or_url and callable(getattr(account, "async_oauth_submit", None)):
                res = await account.async_oauth_submit(self._reauth_login, code_or_url)
            else:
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
                self._reauth_qr = None
                return self.async_abort(reason="cannot_connect")
            return self._reauth_form({"base": "qr_expired" if state == "expired" else "login_failed"})
        self._reauth_login = None
        self._reauth_qr = None
        return self.async_abort(reason="reauth_successful")
