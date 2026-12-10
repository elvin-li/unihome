"""Inline Mi Home QR login inside the Home Assistant config flow.

When the user selects cloud mode during setup, the flow shows the Mi Home QR code directly
(choose "cloud", scan with the Mi Home app, Submit). The session and account snapshot are
saved into the same private HA stores read by :class:`CloudAccountManager` at entry setup, so
devices, rooms, tokens and bindkeys are available on first start without opening the panel.
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any

import voluptuous as vol

from .._bootstrap import ensure_core_importable

ensure_core_importable()

from ..const import CLOUD_REGIONS, CONF_CENTRAL_CLIENT_ID, CONF_MODE, DOMAIN, MODE_CLOUD  # noqa: E402

_LOG = logging.getLogger(__name__)

STEP_QR = "cloud_qr"
STEP_XH_PICK = "cloud_xh_pick"
STEP_HOMES = "cloud_homes"
FIELD_REGION = "region"
FIELD_SKIP = "skip_login"
FIELD_XH_ACCOUNT = "xh_account"
FIELD_HOMES = "homes"
FIELD_DEFER = "defer_entities"
XH_OPT_QR = "__qr__"
XH_OPT_SKIP = "__skip__"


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


def _is_zh(hass: Any) -> bool:
    lang = str(getattr(getattr(hass, "config", None), "language", "") or "").lower()
    return lang.startswith("zh")


def _xh_pick_schema(accounts: list[Any], *, is_zh: bool, xh_active: bool) -> vol.Schema:
    from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

    from .cloud import mask_user

    options: list[dict[str, str]] = []
    for item in accounts:
        uid = str(getattr(item, "user_id", "") or "")
        reg = str(getattr(item, "region", "cn") or "cn")
        nick = str(getattr(item, "nick_name", "") or "").strip()
        masked = mask_user(uid)
        head = f"{nick} ({masked}, {reg})" if nick else f"{masked} ({reg})"
        if getattr(item, "active", False):
            tag = "当前已启用 xiaomi_home" if is_zh else "active in xiaomi_home"
            label = f"{head} · {tag}"
        else:
            label = head
        options.append({"value": f"{uid}:{reg}", "label": label})
    if xh_active:
        qr_label = (
            "扫码登录其他米家账号 / 使用独立会话（若需与 xiaomi_home 长期共存且隔离 refresh_token 刷新，推荐此项）"
            if is_zh
            else "Scan QR code for another Mi account / isolated session (recommended alongside active xiaomi_home)"
        )
    else:
        qr_label = (
            "扫码登录其他米家账号（不使用上面导入的账号）"
            if is_zh
            else "Scan QR code for another Mi account"
        )
    skip_label = "稍后在 UniHome 面板里登录" if is_zh else "Sign in later from the UniHome panel"
    options.append({"value": XH_OPT_QR, "label": qr_label})
    options.append({"value": XH_OPT_SKIP, "label": skip_label})
    default_val = XH_OPT_QR if xh_active and len(accounts) == 1 else options[0]["value"]
    return vol.Schema({
        vol.Required(FIELD_XH_ACCOUNT, default=default_val): SelectSelector(
            SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
        ),
    })


def _homes_schema(home_counts: dict[str, int], *, total_devices: int, is_zh: bool) -> vol.Schema:
    from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

    names = list(home_counts)
    options = [
        {
            "value": name,
            "label": f"{name} ({count}{' 台设备' if is_zh else ' devices'})",
        }
        for name, count in home_counts.items()
    ]
    default_selected = names[:1] if (len(names) > 1 and total_devices > 200) else names
    return vol.Schema({
        vol.Optional(FIELD_HOMES, default=default_selected): SelectSelector(
            SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST, multiple=True)
        ),
        vol.Optional(FIELD_DEFER, default=False): bool,
    })


def _home_device_counts(account: Any) -> tuple[dict[str, int], int]:
    devices = list((getattr(account, "data", None) or {}).get("devices") or ())
    counts: dict[str, int] = {}
    for row in devices:
        if not isinstance(row, dict):
            continue
        home = str(row.get("home") or "").strip()
        if home:
            counts[home] = counts.get(home, 0) + 1
    return counts, len(devices)


class CloudLoginSteps:
    """Mixin for :class:`.config_flow.UniHomeConfigFlow`: the ``cloud_qr`` step."""

    _login_account: Any = None
    _login_flow: str | None = None
    _login_region: str = "cn"
    _login_qr: dict[str, str] | None = None
    _login_client_id: str = ""
    _xh_accounts: list[Any] | None = None
    _xh_active: bool = False
    _xh_pick_done: bool = False
    _discovered_homes: dict[str, int] | None = None
    _total_cloud_devices: int = 0

    def _cloud_entry(
        self,
        logged_in: bool,
        extra_options: dict[str, Any] | None = None,
    ) -> Any:
        options: dict[str, Any] = {CONF_CENTRAL_CLIENT_ID: self._login_client_id}
        if self._login_region != "cn":
            options["cloud_region"] = self._login_region
        central = getattr(self, "_central", None)
        if central:
            options["central_hosts"] = central
        if not getattr(self, "_enable_esphome", True):
            options["esphome"] = {"enabled": False}
        if not logged_in:
            options["auto_import_xh"] = False
        if extra_options:
            options.update(extra_options)
        return self.async_create_entry(title="UniHome", data={CONF_MODE: MODE_CLOUD}, options=options)

    async def _login_new_qr(self) -> bool:
        acc = self._login_account
        if self._login_flow:
            old_fid, self._login_flow = self._login_flow, None
            cancel = getattr(acc, "async_login_cancel", None)
            if callable(cancel):
                with contextlib.suppress(Exception):
                    await cancel(old_fid)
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
        self._login_qr = None
        self._xh_accounts = None
        self._discovered_homes = None
        close = getattr(acc, "async_close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                await close()

    async def _after_cloud_login_ready(self) -> Any:
        home_counts, total_devices = _home_device_counts(self._login_account)
        if len(home_counts) >= 2 or total_devices > 80:
            self._discovered_homes = home_counts
            self._total_cloud_devices = total_devices
            return await self.async_step_cloud_homes()
        await self._login_finish()
        return self._cloud_entry(True)

    async def async_step_cloud_xh_pick(self, user_input: dict[str, Any] | None = None) -> Any:
        accounts = list(self._xh_accounts or ())
        if not accounts:
            self._xh_pick_done = True
            return await self.async_step_cloud_qr(None)
        if user_input is None:
            return self.async_show_form(
                step_id=STEP_XH_PICK,
                data_schema=_xh_pick_schema(accounts, is_zh=_is_zh(self.hass), xh_active=self._xh_active),
                description_placeholders={"count": str(len(accounts))},
            )
        choice = str(user_input.get(FIELD_XH_ACCOUNT) or "").strip()
        self._xh_pick_done = True
        self._xh_accounts = None
        if choice == XH_OPT_SKIP:
            await self._login_finish()
            return self._cloud_entry(False)
        if choice == XH_OPT_QR:
            return await self.async_step_cloud_qr(None)
        uid, _, reg = choice.partition(":")
        imp = getattr(self._login_account, "async_import_xiaomi_home", None)
        if callable(imp) and uid and reg:
            try:
                imported_ok = await imp(user_id=uid, region=reg)
            except Exception as exc:
                _LOG.warning("xiaomi_home selected import failed: %s", type(exc).__name__)
                imported_ok = False
            if imported_ok:
                self._login_region = str((getattr(self._login_account, "data", None) or {}).get("region") or reg)
                cid = str(getattr(self._login_account, "client_id", "") or "")
                if cid:
                    self._login_client_id = cid
                return await self._after_cloud_login_ready()
        if not await self._login_new_qr():
            return self._login_form({"base": "cannot_connect"})
        return self._login_form({"base": "login_failed"})

    async def async_step_cloud_homes(self, user_input: dict[str, Any] | None = None) -> Any:
        home_counts = dict(self._discovered_homes or {})
        total_devices = int(self._total_cloud_devices or 0)
        if user_input is None:
            summary = ", ".join(f"{name} ({cnt})" for name, cnt in home_counts.items()) or str(total_devices)
            return self.async_show_form(
                step_id=STEP_HOMES,
                data_schema=_homes_schema(home_counts, total_devices=total_devices, is_zh=_is_zh(self.hass)),
                description_placeholders={"count": str(total_devices), "homes": summary},
            )
        raw_homes = user_input.get(FIELD_HOMES)
        selected_homes = [str(h) for h in raw_homes if str(h) in home_counts] if isinstance(raw_homes, list) else []
        defer = bool(user_input.get(FIELD_DEFER))
        filters: dict[str, Any] = {}
        if selected_homes and len(selected_homes) < len(home_counts):
            filters["homes"] = selected_homes
        if defer or (home_counts and not selected_homes):
            filters["devices"] = {"mode": "include", "items": []}
        extra_opts = {"filters": filters} if filters else None
        await self._login_finish()
        return self._cloud_entry(True, extra_opts)

    async def async_step_cloud_qr(self, user_input: dict[str, Any] | None = None) -> Any:
        if self._login_account is None:
            try:
                ensure_core_importable()
                from unihome.transports.cloud.account import new_client_id

                self._login_client_id = new_client_id()
                self._login_account = _flow_account(self.hass, self._login_client_id)
            except ImportError as exc:
                _LOG.error("UniHome core library is missing: %s", exc)
                await self._login_finish()
                return self.async_abort(reason="core_missing")
        if user_input is None and self._login_flow is None and not self._xh_pick_done:
            imp = getattr(self._login_account, "async_import_xiaomi_home", None)
            if callable(imp):
                xh_accounts: list[Any] = []
                xh_active = False
                with contextlib.suppress(Exception):
                    from ..migration.import_xh import async_discover_all_from_ha
                    from .cloud import _active_xiaomi_home_entries

                    xh_accounts = await async_discover_all_from_ha(self.hass)
                    xh_active = bool(_active_xiaomi_home_entries(self.hass))
                if len(xh_accounts) >= 2 or (len(xh_accounts) == 1 and xh_active):
                    self._xh_accounts = xh_accounts
                    self._xh_active = xh_active
                    return await self.async_step_cloud_xh_pick()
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
                    return await self._after_cloud_login_ready()
        region = (user_input or {}).get(FIELD_REGION) or self._login_region
        if region not in CLOUD_REGIONS:
            region = "cn"
        if user_input is not None and user_input.get(FIELD_SKIP):
            self._login_region = region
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
        return await self._after_cloud_login_ready()
