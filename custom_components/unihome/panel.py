"""Sidebar panel: the single UniHome UI (vanilla web component, no build step)."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN, PANEL_ELEMENT, PANEL_ICON, PANEL_STATIC_URL, PANEL_TITLE, PANEL_URL_PATH

_LOG = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_FILE = "unihome-panel.js"
_ASSET_FILES = (
    PANEL_FILE, "i18n.js", "mdi-icons.js",
    "ecosystems-view.js", "energy-view.js", "customizes-view.js",
)
_VERSION: str | None = None


def _version() -> str:
    global _VERSION
    if _VERSION is not None:
        return _VERSION
    try:
        base = str(json.loads((Path(__file__).parent / "manifest.json").read_text())["version"])
    except Exception:
        base = "0"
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
    if not data.get("static_registered"):
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths([
            StaticPathConfig(PANEL_STATIC_URL, str(FRONTEND_DIR), False),
            StaticPathConfig(f"{PANEL_STATIC_URL}/{ver}", str(FRONTEND_DIR), True),
        ])
        data["static_registered"] = True
    if data.get("panel_registered"):
        return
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


def async_unregister_panel(hass: HomeAssistant) -> None:
    data = hass.data.get(DOMAIN, {})
    if not data.pop("panel_registered", False):
        return
    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, PANEL_URL_PATH)
