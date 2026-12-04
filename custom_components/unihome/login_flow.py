"""Inline Mi Home QR login inside the Home Assistant config flow.

When the user selects cloud mode during setup, the flow shows the Mi Home QR code directly
(choose "cloud", scan with the Mi Home app, Submit). The session and account snapshot are
saved into the same private HA stores read by :class:`CloudAccountManager` at entry setup, so
devices, rooms, tokens and bindkeys are available on first start without opening the panel.
"""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from ._bootstrap import ensure_core_importable

ensure_core_importable()

from .const import CLOUD_REGIONS, CONF_CENTRAL_CLIENT_ID, CONF_MODE, DOMAIN, MODE_CLOUD  # noqa: E402

_LOG = logging.getLogger(__name__)

STEP_QR = "cloud_qr"
FIELD_REGION = "region"
FIELD_SKIP = "skip_login"


def _flow_account(hass: Any, client_id: str) -> Any:
    """Account manager for the flow, before an entry exists (tests inject their own)."""
    data = (getattr(hass, "data", None) or {}).get(DOMAIN) or {}
    factory = data.get("account_factory")
    if factory is not None:
        acc = factory(hass, None)
    else:
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        from .cloud import CloudAccountManager, make_qr_fetcher

        acc = CloudAccountManager(hass, fetch_qr=make_qr_fetcher(async_get_clientsession(hass)))
    if not getattr(acc, "client_id", ""):
        acc.client_id = client_id
    return acc


def _qr_schema(region: str) -> vol.Schema:
    from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

    return vol.Schema({
        vol.Required(FIELD_REGION, default=region): SelectSelector(SelectSelectorConfig(
            options=list(CLOUD_REGIONS), mode=SelectSelectorMode.DROPDOWN, translation_key="region")),
        vol.Optional(FIELD_SKIP, default=False): bool,
    })


class CloudLoginSteps:
    """Mixin for :class:`.config_flow.UniHomeConfigFlow`: the ``cloud_qr`` step."""

    _login_account: Any = None
    _login_flow: str | None = None
    _login_region: str = "cn"
    _login_qr: dict[str, str] | None = None
    _login_client_id: str = ""

    def _cloud_entry(self, logged_in: bool) -> Any:
        options: dict[str, Any] = {CONF_CENTRAL_CLIENT_ID: self._login_client_id}
        if self._login_region != "cn":
            options["cloud_region"] = self._login_region
        central = getattr(self, "_central", None)
        if central:
            options["central_hosts"] = central
        if not getattr(self, "_enable_esphome", True):
            options["esphome"] = {"enabled": False}
        return self.async_create_entry(title="UniHome", data={CONF_MODE: MODE_CLOUD}, options=options)

    async def _login_new_qr(self) -> bool:
        acc = self._login_account
        if self._login_flow:
            old_fid, self._login_flow = self._login_flow, None
            cancel = getattr(acc, "async_login_cancel", None)
            if callable(cancel):
                try:
                    await cancel(old_fid)
                except Exception:
                    pass
        try:
            res = await acc.async_login_start(self._login_region, "qr")
        except Exception as e:
            _LOG.warning("QR login could not start: %s", type(e).__name__)
            self._login_flow, self._login_qr = None, None
            return False
        self._login_flow = res["flow_id"]
        self._login_qr = {"qr": res.get("qr_image_url") or "", "url": res.get("url") or ""}
        return True

    def _login_form(self, errors: dict[str, str] | None = None) -> Any:
        qr = self._login_qr or {"qr": "", "url": ""}
        return self.async_show_form(step_id=STEP_QR, data_schema=_qr_schema(self._login_region),
                                    errors=errors or {}, description_placeholders=dict(qr))

    async def _login_finish(self) -> None:
        acc, self._login_account = self._login_account, None
        self._login_flow = None
        close = getattr(acc, "async_close", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass

    async def async_step_cloud_qr(self, user_input: dict[str, Any] | None = None) -> Any:
        if self._login_account is None:
            try:
                ensure_core_importable()
                from unihome.transports.cloud.account import new_client_id

                self._login_client_id = new_client_id()
                self._login_account = _flow_account(self.hass, self._login_client_id)
            except ImportError as exc:
                _LOG.error("UniHome core library is missing: %s", exc)
                return self.async_abort(reason="core_missing")
        if user_input is None and self._login_flow is None:
            imp = getattr(self._login_account, "async_import_xiaomi_home", None)
            if callable(imp):
                try:
                    imported_ok = await imp()
                except Exception as exc:
                    _LOG.warning("xiaomi_home auto-import skipped: %s", type(exc).__name__)
                    imported_ok = False
                if imported_ok:
                    self._login_region = str((getattr(self._login_account, "data", None) or {}).get("region") or "cn")
                    cid = str(getattr(self._login_account, "client_id", "") or "")
                    if cid:
                        self._login_client_id = cid
                    await self._login_finish()
                    return self._cloud_entry(True)
        region = (user_input or {}).get(FIELD_REGION) or self._login_region
        if region not in CLOUD_REGIONS:
            region = "cn"
        if user_input is not None and user_input.get(FIELD_SKIP):
            self._login_region = region
            mark = getattr(self._login_account, "async_mark_logged_out", None)
            if callable(mark):
                try:
                    await mark()
                except Exception:
                    pass
            await self._login_finish()
            return self._cloud_entry(False)        # sign in later from the panel
        if user_input is None or self._login_flow is None or region != self._login_region:
            self._login_region = region
            if not await self._login_new_qr():
                return self._login_form({"base": "cannot_connect"})
            return self._login_form()
        try:
            res = await self._login_account.async_login_poll(self._login_flow)
        except Exception as e:
            _LOG.warning("QR login poll failed: %s", type(e).__name__)
            res = {"state": "error"}
        state = res.get("state")
        if state == "pending":
            return self._login_form({"base": "scan_pending"})
        if state != "done":
            self._login_flow = None
            if not await self._login_new_qr():
                return self._login_form({"base": "cannot_connect"})
            return self._login_form({"base": "qr_expired" if state == "expired" else "login_failed"})
        await self._login_finish()
        return self._cloud_entry(True)
