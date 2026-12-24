# ruff: noqa: E402, F401, F811, F821, F822
"""XIAOMIHUB transport with the binary link as preferred channel and MQTT as fallback.

Channel choice is automatic and needs no configuration:

1. a Unix socket on the same host (``LinkConfig.socket_paths``);
2. one TCP stream to the hub (loopback, the ``host`` hint, then the host the
   MQTT fallback found the hub on);
3. the existing MQTT client (:class:`XiaomiHubTransport`) while no link is up.

The link keeps retrying in the background. When it comes up the MQTT session
is closed (make before break); when it drops MQTT starts again at once. Only the
active channel reaches the shared bus, and availability is debounced across a
switch so devices do not flap offline while the channel changes.

Client only, like the MQTT path: nothing is advertised and nothing is claimed.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Iterable
from typing import Any

from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.net.backoff import Backoff, after_session, stable_after
from unihome.net.engine import cancel_tasks, finish_cleanup
from unihome.transports._common import (
    is_loopback_host,
    is_strict_int,
    mark_connected,
    mark_error,
    normalize_excluded,
    parse_devices_bus_payload,
)
from unihome.transports.base import (
    DEVICE_OFFLINE_CODES,
    AmbiguousTransportError,
    NotSupported,
    Transport,
    TransportError,
)

from .. import protocol as P
from ..config import XhubConfig
from ..transport import XiaomiHubTransport
from . import codec as C
from .client import Endpoint, LinkAuthError, LinkClient, LinkError, LinkRemoteError, unix_socket_present
from .config import LinkConfig

_LOG = logging.getLogger(__name__)
_MAX_DEVICES = 4096
_CONFIRMED_ONLINE_TTL_S = 1800.0
_INT64_MIN = -(1 << 63)
_INT64_MAX = 1 << 63
_NONETYPE = type(None)


_load_split_part('_transport_linkedxiaomihubtransport_1_1', globals())
_load_split_part('_transport_linkedxiaomihubtransport_2_2', globals())
class LinkedXiaomiHubTransport(_LinkedXiaomiHubTransportSplitMixin1, _LinkedXiaomiHubTransportSplitMixin2, Transport):
    kind = TransportKind.XIAOMIHUB
    def __init__(self, bus: EventBus, config: XhubConfig | None = None,
                 link: LinkConfig | None = None) -> None:
        super().__init__(bus)
        self.cfg = config or XhubConfig()
        self.link_cfg = link or LinkConfig()
        self._link_auto_discover = False
        self._link_config_path: Any = None
        self._ibus = EventBus()          # private bus of the MQTT fallback
        self._ibus.subscribe(busmod.PROP, self._fb_prop)
        self._ibus.subscribe(busmod.EVENT, self._fb_event)
        self._ibus.subscribe(busmod.AVAILABILITY, self._fb_avail)
        self._ibus.subscribe(busmod.DEVICES, self._fb_devices)
        self._fallback: XiaomiHubTransport | None = None
        self._fb_lock = asyncio.Lock()
        self._fb_task: asyncio.Task | None = None
        self._client: LinkClient | None = None
        self._link_ready = asyncio.Event()
        self._active: str | None = None      # "link" | "mqtt" | None
        self._devs: dict[str, DeviceInfo] = {}
        self._did_by_ref: dict[int, str] = {}
        self._ref_by_did: dict[str, int] = {}
        self._did_by_nid: dict[str, str] = {}
        self._known_dids: set[str] = set()
        self._excluded: set[str] = set()
        self._excluded_nids: set[str] = set()
        self._cache: dict[tuple[str, int, int], tuple[Any, float]] = {}
        self._virtual_cache_keys: set[tuple[str, int, int]] = set()
        self._bridge_online: bool | None = None
        self._online: dict[str, bool] = {}   # availability as last published on the outer bus
        self._grace: asyncio.TimerHandle | None = None
        self._buffering_pushes = False
        self._early_pushes: list[tuple[int, Any, float]] = []
        self._tasks: list[asyncio.Task] = []
        self._unsub: Any = None
        self._stopping = False
        self._state = "stopped"
        self._last_error = ""
        self._switches = 0
        self._last_op_rtt_ms: dict[str, float] = {}
        self._pushed_keys: dict[str, dict[tuple[int, int], float]] = {}
        self._pushed_event_dids: set[str] = set()
        self._confirmed_online_dids: dict[str, float] = {}
        self._hub_did: str = ""
        self._hub_meta: dict[str, str] = {}
