"""Adapter between the integration and the UniHome stack (``unihome.*``).

Everything that touches a ``unihome`` name the integrator may still rename lives
here, so fixing a name at integration is a one-file change. Assumed interfaces
are written down in ``docs/contract-requests/ha.md``.

Assumed stack builder (daemon lane, ``unihome/stack.py``)::

    build_stack(options: dict, bus: EventBus, providers: Providers) -> Stack
    # may be sync or async

    class Stack:
        bus: EventBus
        hub: unihome.core.hub.Hub
        transports: list[Transport]
        router: TransportRouter | None
        async start(); async stop()          # start() sync is accepted too
        # optional, looked up with getattr; missing -> "not_supported":
        async cloud_login_start(region) -> {"url": str, "qr": str|None, "session": str}
        async cloud_login_poll(session) -> {"done": bool, "error": str|None}
        cloud_logged_in: bool
        async root_detect() -> list[dict]
        async root_plan(host, model) -> dict            # dry run, never executes
        async root_execute(host, model, confirm) -> dict
        add_central_host(host, port) -> None             # browse-only mDNS result
        metrics() -> dict
"""
from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class Providers:
    """Things only Home Assistant can supply to the stack."""

    session: Any = None                     # aiohttp.ClientSession (HA shared)
    cache_dir: str | None = None            # spec cache, under HA config dir
    load_secrets: Callable[[], Any] | None = None    # -> awaitable dict
    save_secrets: Callable[[dict], Any] | None = None  # (dict) -> awaitable
    central_hosts: list[dict[str, Any]] = field(default_factory=list)
    log: logging.Logger | None = None


class StackUnavailable(Exception):
    """``unihome`` package or its stack builder cannot be imported."""


def default_stack_factory() -> Callable[..., Any]:
    try:
        from unihome.stack import build_stack  # type: ignore[import-not-found]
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


async def build(factory: Callable[..., Any], options: dict, bus: Any, providers: Providers) -> Any:
    stack = await maybe_await(factory(options, bus, providers))
    if getattr(stack, "hub", None) is None:
        raise StackUnavailable("stack has no hub")
    return stack


def kind_str(kind: Any) -> str:
    return getattr(kind, "value", None) or str(kind)


def health_rows(stack: Any) -> list[dict[str, Any]]:
    rows = []
    for t in getattr(stack, "transports", None) or []:
        h = getattr(t, "health", None)
        if h is None:
            continue
        rows.append({
            "kind": kind_str(getattr(h, "kind", getattr(t, "kind", "?"))),
            "connected": bool(getattr(h, "connected", False)),
            "rtt_ms": getattr(h, "rtt_ms_ewma", None),
            "errors": int(getattr(h, "errors", 0) or 0),
            "last_error": str(getattr(h, "last_error", "") or "")[:200],
            "push": bool(getattr(t, "supports_push", False)),
        })
    return rows


def entity_descs(hub: Any, did: str) -> Any:
    """Coroutine -> list of core ``EntityDesc`` for one device."""
    return hub.entities(did)
