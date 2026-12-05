"""Default wiring of the real stack (bus + transports + router + hub).

Everything is imported lazily and any missing module or constructor mismatch is
reported as :class:`StackUnavailable` with a readable, secret-free message.
The daemon itself is also tested through injected fakes.
"""
from __future__ import annotations

import importlib
import inspect
import logging
import re
from collections.abc import Iterable, Mapping
from typing import Any

from unihome.core.bus import EventBus
from unihome.core.types import (
    DEFAULT_PRIORITY,
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportHealth,
    TransportKind,
)

from .config import SECRET_MASK, Config, _is_secret_key
from .interfaces import HubLike

_LOG = logging.getLogger(__name__)
_HEX_SECRET_RE: re.Pattern[str] | None = None

#: kind -> module exposing ``create_transport(kind, bus, options, providers=None) -> Transport``
TRANSPORT_MODULES: dict[TransportKind, str] = {
    TransportKind.XIAOMIHUB: "unihome.transports.xiaomihub",
    TransportKind.GATEWAY_ROOT: "unihome.transports.gateway_root",
    TransportKind.CENTRAL_MIPS: "unihome.transports.central_mips",
    TransportKind.MIIO_LAN: "unihome.transports.miio_lan",
    TransportKind.CLOUD_MQTT: "unihome.transports.cloud",
    TransportKind.CLOUD_HTTP: "unihome.transports.cloud",
}


class StackUnavailable(RuntimeError):
    """The real core/router/transport modules are missing or do not match the contract."""


def _load(module: str, attr: str) -> Any:
    try:
        return getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError) as exc:
        raise StackUnavailable(f"{module}.{attr} is not available ({exc})") from None


def _optional_load(module: str, attr: str) -> Any | None:
    try:
        return getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError):
        return None


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _accepts_fourth_positional(fn: Any) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    pos = 0
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            pos += 1
    return pos >= 4


def _accepts_keyword(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _collect_secrets(obj: Any, out: set[str] | None = None) -> set[str]:
    if out is None:
        out = set()
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if _is_secret_key(k) and isinstance(v, str) and len(v) >= 3:
                out.add(v)
            else:
                _collect_secrets(v, out)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_secrets(item, out)
    return out


def _safe_err(exc: BaseException, secrets: Iterable[str] = ()) -> str:
    global _HEX_SECRET_RE
    if _HEX_SECRET_RE is None:
        _HEX_SECRET_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")
    msg = str(exc).strip() or type(exc).__name__
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            msg = msg.replace(secret, SECRET_MASK)
    msg = _HEX_SECRET_RE.sub(SECRET_MASK, msg)
    return msg[:240]


def _build_router_config(router_cfg_cls: Any, priorities: dict[TransportKind, int]) -> Any:
    merged = {**DEFAULT_PRIORITY, **priorities}
    if _accepts_keyword(router_cfg_cls, "priority"):
        return router_cfg_cls(priority=merged)
    if _accepts_keyword(router_cfg_cls, "priorities"):
        return router_cfg_cls(priorities=dict(priorities))
    router_cfg = router_cfg_cls()
    if hasattr(router_cfg, "priority") and isinstance(router_cfg.priority, dict):
        router_cfg.priority = {**router_cfg.priority, **priorities}
    return router_cfg


class _HubAdapter:
    """Adapts ``unihome.core.hub.Hub`` + ``TransportRouter`` to :class:`HubLike`."""

    __slots__ = ("bus", "router", "hub", "specs", "started")

    def __init__(self, bus: EventBus, router: Any, hub: Any) -> None:
        self.bus = bus
        self.router = router
        self.hub = hub
        self.specs = getattr(hub, "specs", None)
        self.started = False

    @property
    def devices(self) -> dict[str, DeviceInfo]:
        return dict(getattr(self.hub, "devices", None) or {})

    async def start(self) -> None:
        if self.started:
            return
        self.started = True
        try:
            await _maybe_await(self.hub.start())
            if hasattr(self.router, "start"):
                await _maybe_await(self.router.start())
            merge = getattr(self.hub, "merge_devices", None)
            if callable(merge):
                for t in getattr(self.router, "transports", ()):
                    if getattr(t, "kind", None) is TransportKind.MIIO_LAN:
                        list_fn = getattr(t, "list_devices", None)
                        if callable(list_fn):
                            devs = await list_fn()
                            if devs:
                                merge(TransportKind.MIIO_LAN, devs)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        if not self.started:
            return
        self.started = False
        if hasattr(self.router, "stop"):
            await _maybe_await(self.router.stop())
        await _maybe_await(self.hub.stop())

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.hub.devices.values())

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        return await self.hub.get_props(keys)

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        vals = list(values)
        if not vals:
            return []
        by_did: dict[str, dict[tuple[int, int], Any]] = {}
        for pv in vals:
            by_did.setdefault(pv.key.did, {})[(pv.key.siid, pv.key.piid)] = pv.value
        results: dict[PropKey, PropValue] = {}
        for did, mapping in by_did.items():
            for r in await self.hub.set_props(did, mapping):
                results[r.key] = r
        return [results.get(pv.key, PropValue(key=pv.key, value=pv.value, code=-1)) for pv in vals]

    async def call_action(self, call: ActionCall) -> dict:
        return await self.hub.action(call.did, call.siid, call.aiid, call.params)

    def health(self) -> list[TransportHealth]:
        return [
            t.health
            for t in getattr(self.router, "transports", ())
            if getattr(t, "health", None) is not None
        ]

    def latency(self) -> dict[str, dict[str, Any]]:
        fn = getattr(self.router, "metrics", None)
        return dict(fn()) if callable(fn) else {}


async def default_stack_factory(cfg: Config) -> tuple[EventBus, HubLike]:
    bus = EventBus()
    secrets = _collect_secrets({k.value: tc.options for k, tc in cfg.transports.items()})
    providers_cls = _optional_load("unihome.stack", "Providers")
    try:
        providers = providers_cls() if callable(providers_cls) else None
    except (TypeError, ValueError, LookupError) as exc:
        raise StackUnavailable(f"cannot build providers: {_safe_err(exc, secrets)}") from None

    transports = []
    priorities: dict[TransportKind, int] = {}
    for kind, tc in cfg.transports.items():
        if not tc.enabled:
            continue
        create = _load(TRANSPORT_MODULES[kind], "create_transport")
        options = dict(tc.options)
        try:
            if _accepts_fourth_positional(create):
                transport = create(kind, bus, options, providers)
            elif _accepts_keyword(create, "providers"):
                transport = create(kind, bus, options, providers=providers)
            else:
                transport = create(kind, bus, options)
        except (TypeError, ValueError, LookupError) as exc:
            raise StackUnavailable(
                f"cannot build transport {kind.value}: {_safe_err(exc, secrets)}"
            ) from None
        transports.append(transport)
        priorities[kind] = tc.priority
        _LOG.info("transport %s enabled (priority %d)", kind.value, tc.priority)
    if not transports:
        raise StackUnavailable("no transport is enabled; add one under 'transports:' in the config")

    router_cls = _load("unihome.router", "TransportRouter")
    router_cfg_cls = _optional_load("unihome.router", "RouterConfig") or _optional_load(
        "unihome.router.config", "RouterConfig"
    )
    hub_cls = _load("unihome.core.hub", "Hub")
    spec_loader_cls = _load("unihome.core.spec", "SpecLoader")

    try:
        router_cfg = (
            _build_router_config(router_cfg_cls, priorities) if callable(router_cfg_cls) else None
        )
        router = router_cls(transports, bus, config=router_cfg)
    except (TypeError, ValueError, LookupError) as exc:
        raise StackUnavailable(f"cannot build router: {_safe_err(exc, secrets)}") from None

    try:
        spec_loader = spec_loader_cls(None)
        if _accepts_keyword(hub_cls, "spec_loader"):
            hub = hub_cls(bus, router, spec_loader=spec_loader)
        else:
            hub = hub_cls(bus, router)
    except (TypeError, ValueError, LookupError) as exc:
        raise StackUnavailable(f"cannot build hub: {_safe_err(exc, secrets)}") from None

    if isinstance(hub, HubLike) or not (hasattr(hub, "start") and hasattr(hub, "stop")):
        return bus, hub
    return bus, _HubAdapter(bus, router, hub)
