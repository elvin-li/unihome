# ruff: noqa: E402, F401, F811, F821, F822
"""Adapter between the integration and the UniHome stack (``unihome.*``).

The whole stack (bus, transports, router, core Hub, BLE adapter) is built by
:func:`unihome.stack.build_stack` and runs in HA's event loop. Every ``unihome`` name the
integration touches is imported here, lazily, so a missing package gives
``ConfigEntryNotReady`` instead of an import error at HA start.
"""
from __future__ import annotations

from .._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import importlib
import logging
import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from .._util import maybe_await, run_blocking
_load_split_part('_stack_adapter_part_1', globals())
_load_split_part('_stack_adapter_part_2', globals())


def default_spec_loader(
    session: Any,
    cache_dir: str | None,
    patch_file: str | None = None,
    *,
    options: Mapping[str, Any] | None = None,
    miio2miot_file: str | None = None,
) -> Any:
    from unihome.core.spec import HttpSpecFetcher, SpecLoader

    _preload_sync_resources(options)
    loader = SpecLoader(HttpSpecFetcher(session) if session is not None else None, cache_dir)
    # Apply shipped MIoT spec patches together with any user-provided patch & miio2miot files.
    loader.patch_paths = (patch_file,) if patch_file else ()
    if miio2miot_file is None and patch_file:
        cand = Path(patch_file).with_name("unihome_miio2miot.json")
        miio2miot_file = str(cand)
    loader.miio2miot_paths = (miio2miot_file,) if miio2miot_file else ()
    reload_spec_patches(loader)
    return loader


def _patches_equal(cur: Any, new: Any) -> bool:
    if cur is None:
        return False
    if cur is new:
        return True
    return (
        getattr(cur, "patches", None) == getattr(new, "patches", None)
        and getattr(cur, "_rodata_shipped", None) == getattr(new, "_rodata_shipped", None)
        and getattr(cur, "errors", None) == getattr(new, "errors", None)
    )


def _apply_patches_preserving_unreloadable(loader: Any, patches: Any) -> None:
    if _patches_equal(getattr(loader, "patches", None), patches):
        return
    specs_map = getattr(loader, "_specs", None)
    preserved: dict[str, Any] = {}
    if (
        isinstance(specs_map, dict)
        and specs_map
        and getattr(loader, "_fetcher", None) is None
        and getattr(loader, "_dir", None) is None
    ):
        # Offline/memory-only loaders (no fetcher or disk cache) cannot re-load specs added via add()/prime().
        preserved = dict(specs_map)
    loader.set_patches(patches)
    if preserved and isinstance(getattr(loader, "_specs", None), dict):
        for urn, spec in preserved.items():
            loader._specs.setdefault(urn, spec)


def _reload_miio2miot_for_loader(loader: Any) -> None:
    m2m_paths = tuple(getattr(loader, "miio2miot_paths", ()) or ())
    if not m2m_paths:
        p_paths = tuple(getattr(loader, "patch_paths", ()) or ())
        if p_paths:
            m2m_paths = tuple(str(Path(p).with_name("unihome_miio2miot.json")) for p in p_paths if p)
    if m2m_paths:
        from unihome.core.customizes.miio2miot import load_overlay_file

        load_overlay_file(*m2m_paths)


def reload_spec_patches(loader: Any) -> int | None:
    """Read the patch & miio2miot files again (setup and "refresh spec"); number of patched urns."""
    _reload_miio2miot_for_loader(loader)
    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    from unihome.core.customizes.spec_patch import load_patches

    patches = load_patches(*loader.patch_paths, lazy_shipped=True)
    _apply_patches_preserving_unreloadable(loader, patches)
    return len(patches)


async def async_reload_spec_patches(loader: Any) -> int | None:
    """:func:`reload_spec_patches` with the file reads off the event loop."""
    await asyncio.to_thread(_reload_miio2miot_for_loader, loader)
    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    patch_paths = tuple(loader.patch_paths or ())
    from unihome.core.customizes.spec_patch import load_patches

    patches = await asyncio.to_thread(load_patches, *patch_paths, lazy_shipped=True)
    _apply_patches_preserving_unreloadable(loader, patches)
    return len(patches)


def make_providers(*, account: Any, options: Mapping[str, Any], spec_loader: Any,
                   overrides: Any = None, probe: Any = None, config_dir: str | None = None,
                   hass: Any = None, entry: Any = None, aqara_cloud_api: Any = None) -> Any:
    from unihome.account_providers import ha_xiaomi_home_ca_paths

    from ..ecosystems.aqara import lan_password
    from unihome.stack import Providers

    try:
        bindkeys = account.key_provider() if account is not None else None
    except ImportError:
        bindkeys = None

    aqara_cloud = aqara_cloud_api
    if aqara_cloud is None and account is not None:
        cand = getattr(account, "aqara_cloud_api", None)
        if callable(cand):
            aqara_cloud = cand
        else:
            cand2 = getattr(account, "aqara_cloud", None)
            if callable(cand2):
                aqara_cloud = cand2

    def _persist(key: str, value: Any) -> None:
        if hass is None or entry is None:
            return
        rt = getattr(entry, "runtime_data", None)
        cfg = getattr(hass, "config_entries", None)
        upd = getattr(cfg, "async_update_entry", None) if cfg is not None else None
        if key == "central_pins":
            pins_copy = (
                {str(k): dict(v) for k, v in value.items() if isinstance(v, Mapping)}
                if isinstance(value, Mapping)
                else {}
            )
            existing_opts = getattr(entry, "options", None) or {}
            cur_pins = existing_opts.get("central_pins")
            if (isinstance(cur_pins, Mapping) and dict(cur_pins) == pins_copy) or (cur_pins is None and not pins_copy):
                return
            if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["central_pins"] = dict(pins_copy)
            if callable(upd):
                upd(entry, options={**dict(existing_opts), "central_pins": pins_copy})
        elif key == "haier_locks":
            existing_opts = dict(getattr(entry, "options", None) or {})
            raw_cur = existing_opts.get("haier_locks")
            merged_locks = (
                {str(k): bool(v) for k, v in raw_cur.items()}
                if isinstance(raw_cur, Mapping)
                else {}
            )
            if isinstance(value, Mapping):
                for k, v in value.items():
                    merged_locks[str(k)] = bool(v)
            if (isinstance(raw_cur, Mapping) and dict(raw_cur) == merged_locks) or (not raw_cur and not merged_locks):
                return
            if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                rt.applied_options["haier_locks"] = dict(merged_locks)
            if callable(upd):
                upd(entry, options={**existing_opts, "haier_locks": merged_locks})
        elif key == "haier_models" and isinstance(value, Mapping):
            existing_opts = dict(getattr(entry, "options", None) or {})
            raw_haier = existing_opts.get("haier")
            if isinstance(raw_haier, Mapping) and isinstance(raw_haier.get("devices"), list):
                norm_models = {
                    str(k).removeprefix("haier:").replace(":", "").replace("-", "").strip().upper(): str(v).strip()
                    for k, v in value.items()
                    if v
                }
                new_devs = []
                changed_any = False
                for item in raw_haier["devices"]:
                    if not isinstance(item, Mapping):
                        continue
                    d_copy = dict(item)
                    mac_k = str(d_copy.get("mac") or "").replace(":", "").replace("-", "").strip().upper()
                    if mac_k in norm_models and d_copy.get("model") != norm_models[mac_k]:
                        d_copy["model"] = norm_models[mac_k]
                        changed_any = True
                    new_devs.append(d_copy)
                if changed_any:
                    new_haier = {**dict(raw_haier), "devices": new_devs}
                    if rt is not None and isinstance(getattr(rt, "applied_options", None), dict):
                        rt.applied_options["haier"] = dict(new_haier)
                    if callable(upd):
                        upd(entry, options={**existing_opts, "haier": new_haier})
        elif key == "haier_digital_model" and isinstance(value, Mapping):
            from ..ecosystems.haier_cloud import async_apply_live_haier_profile, haier_manager

            model = str(value.get("model") or "").strip()
            title = str(value.get("title") or model).strip()
            attrs = value.get("attrs") or ()
            spawn_fn = getattr(rt, "_spawn", None)
            if not callable(spawn_fn):
                spawn_fn = getattr(hass, "async_create_task", None)
            if model and attrs and callable(spawn_fn):
                spawn_fn(haier_manager(hass, entry).async_save_digital_model(model, title, attrs))
            if value.get("schema_changed") and rt is not None and callable(spawn_fn):
                did = str(value.get("did") or "").strip()
                spawn_fn(
                    async_apply_live_haier_profile(
                        rt,
                        model,
                        did=did,
                        fallback_loader=spec_loader,
                    )
                )

    haier_getter = None
    haier_cloud_ctx = None
    pana_cloud_ctx = None
    if hass is not None and entry is not None:
        from ..ecosystems.haier_cloud import haier_manager
        from ..ecosystems.panasonic_cloud import panasonic_manager

        mgr = haier_manager(hass, entry)
        haier_getter = mgr.async_refresh_local_key
        haier_cloud_ctx = mgr.async_cloud_context
        pana_cloud_ctx = panasonic_manager(hass, entry).async_cloud_session

    return Providers(
        tokens=account,
        cert=account,
        bindkeys=bindkeys,
        zeroconf=DiscoveredCentralHubs(list(options.get("central_hosts") or []), hass=hass, account=account, probe=probe),
        probe=probe,
        spec_loader=spec_loader,
        overrides=overrides,
        persist=_persist if (hass is not None and entry is not None) else None,
        root_ca_paths=tuple(ha_xiaomi_home_ca_paths(config_dir)) if config_dir else (),
        aqara_lan_passwords=lan_password(options),
        aqara_cloud_api=aqara_cloud,
        haier_key=haier_getter,
        haier_cloud=haier_cloud_ctx,
        panasonic_cloud=pana_cloud_ctx,
    )


async def build(factory: Callable[..., Any], options: Mapping[str, Any], bus: Any, providers: Any,
                parts: Any = None, *, config_dir: str | None = None) -> Any:
    kw = {"parts": parts} if parts is not None else {}
    esp_opt = options.get("esphome")
    bt_proxies: Iterable[Mapping[str, Any]] | None = None
    if isinstance(esp_opt, Mapping) and bool(esp_opt.get("enabled", True)):
        yaml_dir = str(esp_opt.get("yaml_dir") or "").strip()
        if yaml_dir:
            bt_proxies = await asyncio.to_thread(_scan_yaml_bt_proxies, yaml_dir)
        await asyncio.to_thread(importlib.import_module, "unihome.transports.esphome_mesh")
    try:
        stack = await maybe_await(
            factory(
                to_stack_options(options, config_dir=config_dir, discovered_bt_proxies=bt_proxies),
                bus,
                providers,
                **kw,
            )
        )
    except (ImportError, RuntimeError) as e:
        raise StackUnavailable(str(e)) from e
    if getattr(stack, "hub", None) is None:
        raise StackUnavailable("stack has no hub")
    return stack


# ------------------------------------------------------------------ status

def kind_str(kind: Any) -> str:
    if type(kind) is str:
        return kind
    return getattr(kind, "value", None) or str(kind)


def health_rows(stack: Any) -> list[dict[str, Any]]:
    """One row per transport kind: decision (enabled/source/reason) + aggregated live health."""
    live: dict[str, dict[str, Any]] = {}
    for t in getattr(stack, "transports", None) or []:
        h = getattr(t, "health", None)
        if h is None:
            continue
        k = kind_str(getattr(t, "kind", getattr(h, "kind", "?")))
        rtt_ms = getattr(h, "rtt_ms_ewma", None)
        if rtt_ms is None:
            pool = getattr(t, "pool", None)
            best_fn = getattr(pool, "best_proxy_rtt_ms", None)
            if callable(best_fn):
                rtt_ms = best_fn()
        item = {
            "connected": bool(getattr(h, "connected", False)),
            "rtt_ms": rtt_ms,
            "errors": int(getattr(h, "errors", 0) or 0),
            "last_error": str(getattr(h, "last_error", "") or "")[:200],
            "last_error_type": str(getattr(h, "last_error_type", "") or "")[:80],
            "state": str(getattr(h, "state", "") or ""),
            "push": bool(getattr(t, "supports_push", False)),
        }
        prev = live.get(k)
        if prev is None:
            live[k] = item
        else:
            prev["connected"] = prev["connected"] or item["connected"]
            p_rtt, i_rtt = prev["rtt_ms"], item["rtt_ms"]
            if p_rtt is None:
                prev["rtt_ms"] = i_rtt
            elif i_rtt is not None and i_rtt < p_rtt:
                prev["rtt_ms"] = i_rtt
            prev["errors"] += item["errors"]
            prev["push"] = prev["push"] or item["push"]
            if not prev["last_error"] and item["last_error"]:
                prev["last_error"] = item["last_error"]
                prev["last_error_type"] = item["last_error_type"]
            if prev["state"] != "connected" and item["state"] == "connected":
                prev["state"] = "connected"
    rows: list[dict[str, Any]] = []
    status_rows = getattr(stack, "status_rows", None)
    seen: set[str] = set()
    base = {"connected": False, "rtt_ms": None, "errors": 0, "last_error": "", "last_error_type": "",
            "state": "", "push": False}
    for row in (status_rows() if callable(status_rows) else []):
        k = row["kind"]
        seen.add(k)
        rows.append({**row, **base, **live.get(k, {})})
    for k, h in live.items():
        if k not in seen:
            rows.append({"kind": k, "enabled": True, "source": "auto", "reason": "", "error": "", **h})
    return rows
