"""Adapter between the integration and the UniHome stack (``unihome.*``).

The whole stack (bus, transports, router, core Hub, BLE adapter) is built by
:func:`unihome.stack.build_stack` and runs in HA's event loop. Every ``unihome`` name the
integration touches is imported here, lazily, so a missing package gives
``ConfigEntryNotReady`` instead of an import error at HA start.
"""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Mapping
from typing import Any

_LOG = logging.getLogger(__name__)


class StackUnavailable(Exception):
    """``unihome`` package or its stack builder cannot be imported / built."""


def default_stack_factory() -> Callable[..., Any]:
    try:
        from unihome.stack import build_stack
    except ImportError as e:
        raise StackUnavailable(f"unihome.stack not importable: {e}") from e
    return build_stack


def new_bus() -> Any:
    from unihome.core.bus import EventBus

    return EventBus()


def bus_topics() -> tuple[str, str, str, str]:
    from unihome.core import bus as t

    return t.PROP, t.EVENT, t.AVAILABILITY, t.DEVICES


def prop_key(did: str, siid: int, piid: int) -> Any:
    from unihome.core.types import PropKey

    return PropKey(did, siid, piid)


async def maybe_await(v: Any) -> Any:
    if inspect.isawaitable(v):
        return await v
    return v


# ------------------------------------------------------------------ options

def to_stack_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """HA config-entry options (see const.DEFAULT_OPTIONS) -> ``build_stack`` options."""
    from unihome.stack import DEFAULT_XIAOMIHUB_HOST, DEFAULT_XIAOMIHUB_PORT

    from .aqara import platform_options
    from .settings import router_overrides

    transports: dict[str, Any] = {}
    for kind, body in (options.get("transports") or {}).items():
        enabled = body.get("enabled") if isinstance(body, Mapping) else None
        transports[kind] = {"enabled": enabled if isinstance(enabled, bool) else None}
    # P1-4: miio LAN push subscription, subscriber id = the persistent install id
    lan = transports.setdefault("miio_lan", {"enabled": None})
    lan["options"] = {"subscribe": bool(options.get("lan_subscribe", True))}
    if options.get("central_client_id"):
        lan["options"]["client_id"] = str(options["central_client_id"])
    xh = options.get("xiaomihub") or {}
    gateways = [dict(g) for g in options.get("gateways") or () if isinstance(g, Mapping) and g.get("host")]
    return {
        "transports": transports,
        "xiaomihub": {"host": str(xh.get("host") or DEFAULT_XIAOMIHUB_HOST),
                      "port": int(xh.get("mqtt_port") or DEFAULT_XIAOMIHUB_PORT)},
        "gateways": gateways,
        "ble": {"enabled": True, "local_radio": bool(options.get("ble_local_radio"))},
        "router": router_overrides(dict(options)),
        "platforms": platform_options(options),
    }


class DiscoveredCentralHubs:
    """:class:`unihome.stack.ZeroconfBrowser` backed by HA's own zeroconf discovery.

    HA browses ``_miot-central._tcp`` (manifest ``zeroconf``) and hands each hit to the config
    flow, which stores it in ``central_hosts``. We only read that list: nothing is browsed,
    registered or advertised from here."""

    def __init__(self, hosts: list[Mapping[str, Any]]) -> None:
        self._hosts = [dict(h) for h in hosts if h.get("host")]

    async def browse(self, service_type: str, timeout: float = 3.0) -> list[Any]:
        from unihome.stack import CENTRAL_SERVICE, ServiceRecord

        if service_type != CENTRAL_SERVICE:
            return []
        return [ServiceRecord(name=str(h.get("name") or h["host"]), host=str(h["host"]),
                              port=int(h.get("port") or 8883)) for h in self._hosts]


def default_spec_loader(session: Any, cache_dir: str | None, patch_file: str | None = None) -> Any:
    from unihome.core.spec import HttpSpecFetcher, SpecLoader

    loader = SpecLoader(HttpSpecFetcher(session) if session is not None else None, cache_dir)
    # PARITY(xh): P1-3 spec fixes as data: shipped patches plus the user's own file
    loader.patch_paths = (patch_file,) if patch_file else ()
    reload_spec_patches(loader)
    return loader


def reload_spec_patches(loader: Any) -> int | None:
    """Read the patch files again (setup and "refresh spec"); number of patched urns."""
    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    from unihome.core.customizes.spec_patch import load_patches

    patches = load_patches(*loader.patch_paths)
    loader.set_patches(patches)
    return len(patches)


async def async_reload_spec_patches(loader: Any) -> int | None:
    """:func:`reload_spec_patches` with the file reads off the event loop."""
    import asyncio

    if not hasattr(loader, "set_patches") or not hasattr(loader, "patch_paths"):
        return None
    from unihome.core.customizes.spec_patch import load_patches

    patches = await asyncio.to_thread(load_patches, *loader.patch_paths)
    loader.set_patches(patches)
    return len(patches)


def make_providers(*, account: Any, options: Mapping[str, Any], spec_loader: Any,
                   overrides: Any = None, probe: Any = None, config_dir: str | None = None) -> Any:
    from unihome.account_providers import ha_xiaomi_home_ca_paths

    from .aqara import lan_password
    from unihome.stack import Providers

    try:
        bindkeys = account.key_provider() if account is not None else None
    except ImportError:
        bindkeys = None
    return Providers(
        tokens=account,
        cert=account,
        bindkeys=bindkeys,
        zeroconf=DiscoveredCentralHubs(list(options.get("central_hosts") or [])),
        probe=probe,
        spec_loader=spec_loader,
        overrides=overrides,
        root_ca_paths=tuple(ha_xiaomi_home_ca_paths(config_dir)) if config_dir else (),
        aqara_lan_passwords=lan_password(options),
    )


async def build(factory: Callable[..., Any], options: Mapping[str, Any], bus: Any, providers: Any,
                parts: Any = None) -> Any:
    kw = {"parts": parts} if parts is not None else {}
    try:
        stack = await maybe_await(factory(to_stack_options(options), bus, providers, **kw))
    except (ImportError, RuntimeError) as e:
        raise StackUnavailable(str(e)) from e
    if getattr(stack, "hub", None) is None:
        raise StackUnavailable("stack has no hub")
    return stack


# ------------------------------------------------------------------ status

def kind_str(kind: Any) -> str:
    return getattr(kind, "value", None) or str(kind)


def health_rows(stack: Any) -> list[dict[str, Any]]:
    """One row per transport kind: decision (enabled/source/reason) + live health."""
    live: dict[str, dict[str, Any]] = {}
    for t in getattr(stack, "transports", None) or []:
        h = getattr(t, "health", None)
        if h is None:
            continue
        live[kind_str(getattr(t, "kind", getattr(h, "kind", "?")))] = {
            "connected": bool(getattr(h, "connected", False)),
            "rtt_ms": getattr(h, "rtt_ms_ewma", None),
            "errors": int(getattr(h, "errors", 0) or 0),
            "last_error": str(getattr(h, "last_error", "") or "")[:200],
            "state": str(getattr(h, "state", "") or ""),
            "push": bool(getattr(t, "supports_push", False)),
        }
    rows: list[dict[str, Any]] = []
    status_rows = getattr(stack, "status_rows", None)
    seen: set[str] = set()
    for row in (status_rows() if callable(status_rows) else []):
        k = row["kind"]
        seen.add(k)
        base = {"connected": False, "rtt_ms": None, "errors": 0, "last_error": "", "state": "", "push": False}
        rows.append({**row, **base, **live.get(k, {})})
    for k, h in live.items():
        if k not in seen:
            rows.append({"kind": k, "enabled": True, "source": "auto", "reason": "", "error": "", **h})
    return rows
