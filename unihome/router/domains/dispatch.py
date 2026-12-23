# ruff: noqa: E402, F401, F811, F821, F822
"""Read/write/action execution, in-flight coalescing, hedged reads, and write ordering guard."""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any, TypeVar

from unihome.core.types import (
    CLIENT_FILLED_ORIGIN,
    SUPERSEDED_WRITE_ORIGIN,
    ActionCall,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.transports.base import (
    DEVICE_OFFLINE_CODES,
    AmbiguousTransportError,
    DeviceOffline,
    NotSupported,
    Transport,
    TransportError,
)

from ..breaker import BreakerState
from ..config import is_cloud
from ..router import (
    NoRoute,
    ROUTER_ERROR,
    _ACTION_UNSUPPORTED_CODES,
    _ACTIVE_MESH_KW_CACHE,
    _AMBIGUOUS_ACTION_CODES,
    _AttemptTimeout,
    _CLOUD_UNSUPPORTED_CODES,
    _INF,
    _LOG,
    _NO_CAP_HOLD,
    _OP_OF,
    _UNSUPPORTED_CODES,
    _WriteBatch,
    _WriteGuard,
    _action_error_code,
    _align,
    _clone_pv,
    _is_ambiguous,
    _is_timeout,
    _same_val,
)
from ._base import _UNSET

T = TypeVar("T")


_load_split_part('_dispatch_routerdispatchmixin_1_1', globals())
_load_split_part('_dispatch_routerdispatchmixin_2_2', globals())
_load_split_part('_dispatch_routerdispatchmixin_3_3', globals())
class RouterDispatchMixin(_RouterDispatchMixinSplitMixin1, _RouterDispatchMixinSplitMixin2, _RouterDispatchMixinSplitMixin3):
    """Transport attempt execution, read hedging, leading-edge write coalescing, and write guards."""
