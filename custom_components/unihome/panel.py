"""Sidebar panel: the single UniHome UI (vanilla web component, no build step)."""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from . import _util
from .const import DOMAIN, PANEL_ELEMENT, PANEL_ICON, PANEL_STATIC_URL, PANEL_TITLE, PANEL_URL_PATH
from .runtime import integration_version, reset_integration_version

_LOG = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).parent / "frontend"
PANEL_FILE = "unihome-panel.js"
CARD_FILE = "unihome-spatial-card.js"
_ASSET_FILES = (
    PANEL_FILE, "i18n.js", "mdi-icons.js",
    "ai-i18n.js", "ai-view.js", "customizes-view.js", "device-drawer.js", "device-topology.js",
    "device-view-actions.js", "device-view-charts.js", "device-view-controls.js", "device-view-hero.js", "device-view-i18n.js",
    "device-view-logs.js", "device-view-prefs-actions.js", "device-view-prefs.js", "device-view.js", "ecosystem-wizard.js",
    "ecosystems-view-actions-curator.js", "ecosystems-view-actions-devices.js", "ecosystems-view-actions-media.js", "ecosystems-view-bridges.js", "ecosystems-view-cameras.js",
    "ecosystems-view-curator.js", "ecosystems-view-i18n-zh.js", "ecosystems-view-i18n.js", "ecosystems-view-protocols.js", "ecosystems-view-ui.js",
    "ecosystems-view.js", "energy-view.js", "migration-i18n.js", "migration-view.js", "root-sub-views.js",
    "root-view.js", "smartcore-modal.js", "smartcore-view.js", "spatial-view-canvas.js", "spatial-view.js", "unihome-spatial-card.js", "view-utils.js", "view-webrtc.js",
    # one file per UI language other than zh and en (those two are inside i18n.js / ai-i18n.js)
    "i18n-de.js", "i18n-es.js", "i18n-fr.js", "i18n-it.js", "i18n-ja.js", "i18n-nl.js",
    "i18n-pt.js", "i18n-pt-BR.js", "i18n-ru.js", "i18n-tr.js", "i18n-zh-Hant.js",
    "ai-i18n-de.js", "ai-i18n-es.js", "ai-i18n-fr.js", "ai-i18n-it.js", "ai-i18n-ja.js", "ai-i18n-nl.js",
    "ai-i18n-pt.js", "ai-i18n-pt-BR.js", "ai-i18n-ru.js", "ai-i18n-tr.js", "ai-i18n-zh-Hant.js",
)
_VERSION: str | None = None
_STATIC_ROOT: Path | None = None
_ALLOWED_ASSET_SET = frozenset(_ASSET_FILES)
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "CDN-Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}


def _get_static_root() -> Path:
    global _STATIC_ROOT
    if _STATIC_ROOT is None or not _STATIC_ROOT.is_dir():
        root = Path(tempfile.mkdtemp(prefix="unihome_static_"))
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        _STATIC_ROOT = root
    return _STATIC_ROOT


def _sync_asset_dir(target_dir: Path) -> Path:
    """Populate target_dir exclusively with allowlisted files from _ASSET_FILES."""
    target_dir.mkdir(parents=True, exist_ok=True)
    for existing in list(target_dir.iterdir()):
        if existing.name not in _ALLOWED_ASSET_SET or not existing.is_file() or existing.is_symlink():
            if existing.is_dir() and not existing.is_symlink():
                shutil.rmtree(existing, ignore_errors=True)
            else:
                existing.unlink(missing_ok=True)
    for fname in _ASSET_FILES:
        src = FRONTEND_DIR / fname
        dst = target_dir / fname
        if src.is_file():
            raw = src.read_bytes()
            try:
                if dst.is_file() and not dst.is_symlink() and dst.read_bytes() == raw:
                    continue
            except OSError:
                pass
            # Write fresh bytes without copy2 so zip fixed 2020-01-01 mtimes never leak to HTTP Last-Modified.
            dst.write_bytes(raw)
        else:
            dst.unlink(missing_ok=True)
    return target_dir


def _prepare_static_dir(ver: str) -> Path:
    return _sync_asset_dir(_get_static_root() / f"v_{ver}")


def _ensure_static_dir(ver: str, ver_dir: Path | None, *, force_prepare: bool) -> Path:
    if not force_prepare and ver_dir is not None and ver_dir.name == f"v_{ver}" and ver_dir.is_dir():
        return ver_dir
    return _prepare_static_dir(ver)


def _resolve_live_asset(ver_dir: Path | None, filename: str) -> tuple[Path, int]:
    """Resolve an allowlisted live frontend asset and return its path and size."""
    if not filename or filename not in _ALLOWED_ASSET_SET:
        raise FileNotFoundError(filename)
    for base in (ver_dir, FRONTEND_DIR):
        if base is None:
            continue
        candidate = base / filename
        try:
            if candidate.is_file() and not candidate.is_symlink():
                return candidate, candidate.stat().st_size
        except OSError:
            continue
    raise FileNotFoundError(filename)


def _ensure_static_views_registered(hass: HomeAssistant) -> None:
    """Register no-store version manifest and live fallback static views once per hass."""
    http_obj = getattr(hass, "http", None)
    reg_fn = getattr(http_obj, "register_view", None)
    if not callable(reg_fn):
        return
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("static_views_registered"):
        return
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    class UniHomeStaticVersionView(HomeAssistantView):
        """Return current active UniHome panel asset version with no-store headers."""

        url = f"{PANEL_STATIC_URL}/version.json"
        name = "api:unihome:panel_version"
        requires_auth = False

        def _payload(self, request: Any) -> tuple[int, str]:
            app = getattr(request, "app", None)
            hass_inst = (app.get("hass") if isinstance(app, dict) else None) or hass
            bucket = getattr(hass_inst, "data", {}).get(DOMAIN, {})
            ver = str(bucket.get("panel_ver") or _VERSION or "").strip() if isinstance(bucket, dict) else ""
            if not ver:
                return 503, '{"version":""}'
            return 200, json.dumps({"version": ver})

        async def get(self, request: Any) -> web.Response:
            status, body = self._payload(request)
            return web.Response(
                status=status,
                text=body,
                content_type="application/json",
                headers=_NO_STORE_HEADERS,
            )

        async def head(self, request: Any) -> web.Response:
            status, body = self._payload(request)
            return web.Response(
                status=status,
                content_type="application/json",
                headers={**_NO_STORE_HEADERS, "Content-Length": str(len(body.encode("utf-8")))},
            )

    class UniHomeStaticLiveView(HomeAssistantView):
        """Serve allowlisted unversioned fallback panel JS with strict no-store headers."""

        url = f"{PANEL_STATIC_URL}/{{filename}}"
        name = "api:unihome:panel_live"
        requires_auth = False

        async def _resolve(self, request: Any, filename: str) -> tuple[Path, int]:
            app = getattr(request, "app", None)
            hass_inst = (app.get("hass") if isinstance(app, dict) else None) or hass
            bucket = getattr(hass_inst, "data", {}).get(DOMAIN, {})
            raw_dir = bucket.get("panel_ver_dir") if isinstance(bucket, dict) else None
            ver_dir = Path(raw_dir) if raw_dir else None
            try:
                return await _util.run_blocking(hass_inst, _resolve_live_asset, ver_dir, filename)
            except FileNotFoundError as err:
                raise web.HTTPNotFound from err

        async def get(self, request: Any, filename: str) -> web.StreamResponse:
            path, _size = await self._resolve(request, filename)
            resp = web.FileResponse(path)
            resp.headers.update(_NO_STORE_HEADERS)
            resp.content_type = "text/javascript"
            resp.charset = "utf-8"
            return resp

        async def head(self, request: Any, filename: str) -> web.Response:
            _path, size = await self._resolve(request, filename)
            return web.Response(
                status=200,
                content_type="text/javascript",
                charset="utf-8",
                headers={**_NO_STORE_HEADERS, "Content-Length": str(size)},
            )

    reg_fn(UniHomeStaticVersionView())
    reg_fn(UniHomeStaticLiveView())
    data["static_views_registered"] = True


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
    ver = _VERSION if _VERSION is not None else await _util.run_blocking(hass, _version)
    _ensure_static_views_registered(hass)
    static_paths: set[str] = data.setdefault("static_paths", set())
    ver_path = f"{PANEL_STATIC_URL}/{ver}"
    need_ver = ver_path not in static_paths
    ver_dir = data.get("panel_ver_dir") if isinstance(data.get("panel_ver_dir"), Path) else None
    ver_dir = await _util.run_blocking(hass, _ensure_static_dir, ver, ver_dir, force_prepare=need_ver)
    data["panel_ver_dir"] = ver_dir
    if need_ver:
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths([StaticPathConfig(ver_path, str(ver_dir), True)])
        static_paths.add(ver_path)
        data["static_registered"] = True
    mod_url = f"{PANEL_STATIC_URL}/{ver}/{PANEL_FILE}"
    card_url = f"{PANEL_STATIC_URL}/{ver}/{CARD_FILE}"
    for key, target_url in (("extra_js_url", mod_url), ("extra_card_js_url", card_url)):
        old_extra = data.get(key)
        if old_extra != target_url:
            from homeassistant.components import frontend

            if old_extra:
                with contextlib.suppress(KeyError):
                    frontend.remove_extra_js_url(hass, old_extra)
                data.pop(key, None)
            with contextlib.suppress(KeyError):
                frontend.add_extra_js_url(hass, target_url)
                data[key] = target_url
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
    for key in ("extra_js_url", "extra_card_js_url"):
        old_extra = data.pop(key, None)
        if old_extra:
            from homeassistant.components import frontend

            with contextlib.suppress(KeyError):
                frontend.remove_extra_js_url(hass, old_extra)
    if not data.pop("panel_registered", False):
        return
    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, PANEL_URL_PATH)
