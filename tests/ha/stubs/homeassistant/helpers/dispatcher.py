"""Stub homeassistant.helpers.dispatcher for offline test runs."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

_SIGNAL_KEY = "_unihome_test_dispatcher"


def async_dispatcher_connect(
    hass: Any, signal: str, target: Callable[..., Any]
) -> Callable[[], None]:
    """Subscribe *target* to *signal* on *hass.data*."""
    store = hass.data.setdefault(_SIGNAL_KEY, {})
    listeners: list[Callable[..., Any]] = store.setdefault(signal, [])
    listeners.append(target)

    def _unsub() -> None:
        cur = store.get(signal)
        if cur and target in cur:
            cur.remove(target)

    return _unsub


def async_dispatcher_send(hass: Any, signal: str, *args: Any) -> None:
    """Dispatch *signal* with *args* synchronously to connected callbacks."""
    store = (getattr(hass, "data", None) or {}).get(_SIGNAL_KEY)
    if not store:
        return
    for target in list(store.get(signal) or ()):
        target(*args)
