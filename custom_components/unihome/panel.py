"""Sidebar panel: the single UniHome UI (vanilla web component, no build step)."""
from __future__ import annotations

import contextlib
import hashlib
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN, PANEL_ELEMENT, PANEL_ICON, PANEL_STATIC_URL, PANEL_TITLE, PANEL_URL_PATH
from .runtime import integration_version, reset_integration_version

_LOG = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_FILE = "unihome-panel.js"
_ASSET_FILES = (
    PANEL_FILE, "i18n.js", "mdi-icons.js", "view-utils.js",
    "device-view.js", "ecosystems-view.js", "energy-view.js", "customizes-view.js", "migration-view.js",
    "root-view.js", "ai-view.js", "ai-i18n.js",
    # one file per UI language other than zh and en (those two are inside i18n.js / ai-i18n.js)
    "i18n-de.js", "i18n-es.js", "i18n-fr.js", "i18n-it.js", "i18n-ja.js", "i18n-nl.js",
    "i18n-pt.js", "i18n-pt-BR.js", "i18n-ru.js", "i18n-tr.js", "i18n-zh-Hant.js",
    "ai-i18n-de.js", "ai-i18n-es.js", "ai-i18n-fr.js", "ai-i18n-it.js", "ai-i18n-ja.js", "ai-i18n-nl.js",
    "ai-i18n-pt.js", "ai-i18n-pt-BR.js", "ai-i18n-ru.js", "ai-i18n-tr.js", "ai-i18n-zh-Hant.js",
)
_VERSION: str | None = None


def _version() -> str:
    global _VERSION
    if _VERSION is not None:
        return _VERSION
    base = integration_version()
    try:
        h = hashlib.sha256()
        found = False
        for fname in _ASSET_FILES:
            p = FRONTEND_DIR / fname
            if p.is_file():
                h.update(p.read_bytes())
                found = True
        _VERSION = f"{base}-{h.hexdigest()[:8]}" if found else base
    except Exception:
        _VERSION = base
    return _VERSION


async def async_register_panel(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    exec_job = getattr(hass, "async_add_executor_job", None)
    if _VERSION is not None:
        ver = _VERSION
    elif callable(exec_job):
        ver = await exec_job(_version)
    else:
        import asyncio

        ver = await asyncio.to_thread(_version)
    static_paths: set[str] = data.setdefault("static_paths", set())
    if data.get("static_registered"):
        static_paths.add(PANEL_STATIC_URL)
    ver_path = f"{PANEL_STATIC_URL}/{ver}"
    to_register = []
    if PANEL_STATIC_URL not in static_paths or ver_path not in static_paths:
        from homeassistant.components.http import StaticPathConfig

        if PANEL_STATIC_URL not in static_paths:
            to_register.append(StaticPathConfig(PANEL_STATIC_URL, str(FRONTEND_DIR), False))
        if ver_path not in static_paths:
            to_register.append(StaticPathConfig(ver_path, str(FRONTEND_DIR), True))
    if to_register:
        await hass.http.async_register_static_paths(to_register)
        static_paths.update(cfg.url_path for cfg in to_register)
        data["static_registered"] = True
    mod_url = f"{PANEL_STATIC_URL}/{ver}/{PANEL_FILE}"
    old_extra = data.get("extra_js_url")
    if old_extra != mod_url:
        from homeassistant.components import frontend

        if old_extra:
            rem_extra = getattr(frontend, "remove_extra_js_url", None)
            if callable(rem_extra):
                with contextlib.suppress(KeyError):
                    rem_extra(hass, old_extra)
        add_extra = getattr(frontend, "add_extra_js_url", None)
        if callable(add_extra):
            with contextlib.suppress(KeyError):
                add_extra(hass, mod_url)
                data["extra_js_url"] = mod_url
    if data.get("panel_registered"):
        if data.get("panel_ver") == ver:
            return
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL_URL_PATH)
    from homeassistant.components import panel_custom

    await panel_custom.async_register_panel(
        hass,
        webcomponent_name=PANEL_ELEMENT,
        frontend_url_path=PANEL_URL_PATH,
        module_url=f"{PANEL_STATIC_URL}/{ver}/{PANEL_FILE}",
        sidebar_title=PANEL_TITLE,
        sidebar_icon=PANEL_ICON,
        require_admin=True,
        config={},
    )
    data["panel_registered"] = True
    data["panel_ver"] = ver


def async_unregister_panel(hass: HomeAssistant) -> None:
    global _VERSION
    _VERSION = None
    reset_integration_version()
    data = hass.data.get(DOMAIN, {})
    data.pop("panel_ver", None)
    old_extra = data.pop("extra_js_url", None)
    if old_extra:
        from homeassistant.components import frontend

        rem_extra = getattr(frontend, "remove_extra_js_url", None)
        if callable(rem_extra):
            with contextlib.suppress(KeyError):
                rem_extra(hass, old_extra)
    if not data.pop("panel_registered", False):
        return
    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, PANEL_URL_PATH)
