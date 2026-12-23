# ruff: noqa: E402, F401, F811, F821, F822
"""Hub: device registry, state cache and spec-checked control on top of a router.

``router`` is duck typed: any object with

* ``async get_props(keys: Iterable[PropKey]) -> list[PropValue]``
* ``async set_props(values: Iterable[PropValue]) -> list[PropValue]``
* ``async call_action(call: ActionCall) -> dict``

(``unihome.router.TransportRouter`` in production, fakes in tests).
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part

from collections import OrderedDict

import asyncio
import contextlib
import dataclasses
import logging
import math
import re
import sys
import time
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, MutableMapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.device_classify import is_sleepy_device_info
from unihome.core.device_state import (
    DeviceAvailability,
    DeviceCapabilities,
    DeviceControlAuthority,
    DeviceIdentity,
)
from unihome.core.scale_s400 import (
    S400_EVENT_EIID,
    S400_EVENT_SIID,
    S400_VIRTUAL_SIID,
    decode_s400_packed,
    extract_s400_event_raw,
    is_s400_model,
)
from unihome.core.spec import _PLACEHOLDER_SPEC_PREFIXES, INT_FORMATS, DeviceSpec, SpecError, SpecLoader
from unihome.core.types import (
    CLIENT_FILLED_ORIGIN,
    SUPERSEDED_WRITE_ORIGIN,
    DEFAULT_PRIORITY,
    ActionCall,
    DeviceInfo,
    Event,
    PropKey,
    PropValue,
    TransportKind,
    is_write_ok,
)
from unihome.core.values import (
    SpecValueError,
    check_readable,
    check_writable,
    coerce_action_params,
    coerce_value,
    decode_value,
)
from unihome.transports.base import DEVICE_OFFLINE_CODES, DeviceOffline, TransportError

if TYPE_CHECKING:
    from unihome.core.entities import EntityDesc, Overrides

_LOG = logging.getLogger(__name__)

_UNRANKED = 1000
_LAN_VERIFY_TIMEOUT_S = 5.0
_LAN_VERIFY_REPROBE_DELAY_S = 0.25
_MAINS_ACTUATOR_SERVICES = frozenset({
    "switch", "light", "outlet", "curtain", "fan", "air-conditioner",
    "thermostat", "heater", "humidifier", "dehumidifier", "air-purifier",
    "airer", "vacuum", "water-heater", "kettle", "cooker", "washer",
    "dishwasher", "oven", "microwave", "motor-controller", "valve",
})


def _is_battery_only_spec(spec: DeviceSpec | None) -> bool:
    """Return True when *spec* exposes a battery service/prop and no mains actuator service."""
    if spec is None:
        return False
    services = getattr(spec, "services", None)
    svc_names = (
        {str(getattr(svc, "name", "") or "").lower() for svc in services.values()}
        if isinstance(services, Mapping)
        else set()
    )
    if svc_names & _MAINS_ACTUATOR_SERVICES:
        return False
    if "battery" in svc_names:
        return True
    iter_props = getattr(spec, "iter_props", None)
    if callable(iter_props):
        for p in iter_props():
            urn_name = str(getattr(getattr(p, "urn", None), "name", "") or "").lower()
            p_name = str(getattr(p, "name", "") or "").lower()
            if urn_name == "battery-level" or p_name == "battery-level":
                return True
    return False

# Virtual siid=90 MiBeacon readings (xiaomihub / BLE_LOCAL) -> candidate MIoT spec prop names.
_VIRTUAL_SENSOR_SIID = 90
_VIRTUAL_PROP_NAMES: dict[int, tuple[str, ...]] = {
    1: ("temperature",),
    2: ("relative-humidity", "humidity"),
    3: ("battery-level", "battery"),
    4: ("illumination", "illuminance"),
    5: ("contact-state", "door-state", "window-state"),
    6: ("occupancy-status", "motion-state", "presence-status"),
    7: ("no-one-duration", "no-motion-duration"),
    8: ("submersion-state", "water-leak"),
    9: ("smoke-status", "smoke-concentration", "status"),
    20: ("near-occupancy", "customized-property-1", "customized-property-2"),
    21: ("no-one-duration",),
    22: ("has-someone-duration",),
    23: ("occupancy-status",),
    24: ("customized-property-1", "customized-property-2"),
    25: ("moisture", "soil-moisture"),
    26: ("conductivity", "soil-conductivity"),
    27: ("hcho-density", "formaldehyde"),
    28: ("co2-density",),
    29: ("atmospheric-pressure",),
    30: ("pm2.5-density",),
    31: ("pm10-density",),
    32: ("voltage",),
    33: ("low-battery", "battery-low"),
    34: ("gas-concentration", "gas-sensor-state"),
    35: ("filter-left-level", "brush-left-level"),
    36: ("detection-distance", "target-distance"),
}

# BleAdapter direct virtual readings (siid 2..5) -> semantic index in _VIRTUAL_PROP_NAMES.
# Keys 10 (action) and 11 (rssi) are reserved by XiaomiHub's SENSOR_SIID=90 table,
# so BLE-only virtual props use 20..24 to avoid RSSI/action collisions.
_BLE_BUTTON_VIRTUAL_SIID = 6
_BLE_BUTTON_VIRTUAL_EIID = 1
_BLE_BUTTON_EVENT_NAMES: dict[str, tuple[str, ...]] = {
    "single": ("click", "press", "single-click"),
    "double": ("double-click", "double_click"),
    "long": ("long-press", "long_press"),
    "hold": ("long-press", "long_press", "hold"),
}


_BLE_TO_VIRTUAL_PIID: dict[tuple[int, int], int] = {
    (2, 1): 1,   # temperature
    (2, 2): 2,   # humidity
    (2, 3): 4,   # illuminance
    (3, 1): 3,   # battery
    (4, 1): 5,   # contact
    (4, 2): 6,   # motion
    (4, 3): 8,   # moisture_leak
    (4, 4): 9,   # smoke
    (4, 12): 20, # occupancy_close_range
    (5, 1): 7,   # no_motion
    (5, 5): 23,  # occupancy_zones_mask
    (5, 10): 21, # no_one_minutes
    (5, 11): 22, # has_someone_minutes
    (5, 12): 24, # occupancy_close_range_mask
    (2, 4): 25,  # soil_moisture
    (2, 5): 26,  # conductivity
    (2, 6): 27,  # formaldehyde
    (2, 8): 28,  # co2
    (2, 9): 29,  # pressure
    (2, 10): 30, # pm25
    (2, 11): 31, # pm10
    (3, 2): 32,  # voltage
    (3, 3): 33,  # battery_low
    (4, 5): 34,  # gas
    (5, 2): 35,  # consumable
    (5, 6): 36,  # occupancy_distance_m
}


_BLE_VIRTUAL_ORIGIN = "ble_virtual"
_UNSET = object()


def _is_ble_source(source: Any) -> bool:
    if source is TransportKind.BLE:
        return True
    if type(source) is str:
        return source == "ble"
    return source == "ble" or getattr(source, "value", None) == "ble" or str(source) == "ble"


def _is_ble_virtual_pv(pv: PropValue) -> bool:
    if pv.origin == _BLE_VIRTUAL_ORIGIN:
        return True
    src = pv.source
    return src is not None and (
        src is TransportKind.BLE or (type(src) is not TransportKind and _is_ble_source(src))
    )


_PLACEHOLDER_MODEL_PREFIXES = _PLACEHOLDER_SPEC_PREFIXES
_PLACEHOLDER_NAME_RE = re.compile(
    r"^(?:"
    r"(?:xiaomi[\s_.-]+)?(?:ble|mesh)[\s_.-]*(?:\d+|device)"
    r"|xiaomi\s+\d+\s*\([^)]+\)"
    r"|miot\s+ble/mesh\b.*"
    r"|xh_[0-9a-f]{8,}"
    r")$",
    re.IGNORECASE,
)


def is_placeholder_model(val: str | None) -> bool:
    if not val:
        return True
    s = val.strip()
    if not s:
        return True
    low = s.lower()
    return low == "xiaomi.unknown" or low.startswith(_PLACEHOLDER_MODEL_PREFIXES)


def is_placeholder_name(val: str | None, *, did: str = "", model: str = "") -> bool:
    if not val:
        return True
    s = val.strip()
    if not s:
        return True
    if did and s == did:
        return True
    if model and s == model and is_placeholder_model(model):
        return True
    return bool(_PLACEHOLDER_NAME_RE.match(s))


class Router(Protocol):
    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]: ...
    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]: ...
    async def call_action(self, call: ActionCall) -> dict: ...


def _decode_pv_with_spec(spec: DeviceSpec, key: PropKey, pv: PropValue, val: Any) -> tuple[PropValue, Any]:
    svc = spec.services.get(key.siid)
    p = svc.properties.get(key.piid) if svc is not None else None
    if p is None:
        return pv, val
    if p.transform:
        decoded = decode_value(p, val)
    else:
        fmt = p.format
        tv = type(val)
        if (
            (tv is bool and fmt == "bool")
            or (tv is int and fmt in INT_FORMATS and -9007199254740992 < val < 9007199254740992)
            or (tv is float and fmt == "float" and math.isfinite(val))
            or (tv is str and fmt == "string")
        ):
            decoded = val
        else:
            decoded = decode_value(p, val)
    if decoded is not val and (type(decoded) is not type(val) or decoded != val):
        # Copy so the shared bus payload is never mutated across subscribers.
        if type(pv) is PropValue:
            pv = PropValue(key=key, value=decoded, code=0, ts=pv.ts, source=pv.source, origin=pv.origin)
        else:
            pv = dataclasses.replace(pv, value=decoded)
        val = decoded
    return pv, val


_EMPTY_FROZENSET: frozenset[TransportKind] = frozenset()


@dataclass(slots=True)
class DeviceRecord:
    info: DeviceInfo
    sources: set[TransportKind] = field(default_factory=set)
    field_rank: dict[str, int] = field(default_factory=dict)
    availability: dict[Any, bool] = field(default_factory=dict)
    last_seen: float = field(default_factory=time.monotonic)
    identity: DeviceIdentity = field(init=False)
    capabilities: DeviceCapabilities = field(default_factory=DeviceCapabilities)
    availability_state: DeviceAvailability = field(init=False)
    control: DeviceControlAuthority = field(init=False)
    _sources_frozen: frozenset[TransportKind] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.identity = DeviceIdentity(
            did=self.info.did,
            name=self.info.name or "",
            model=self.info.model or "",
            urn=self.info.urn or "",
            mac=self.info.mac or "",
        )
        self.availability_state = DeviceAvailability(
            by_source=self.availability,
            online=self.info.online,
            last_seen=self.last_seen,
        )
        self.control = DeviceControlAuthority(transport_rank=self.field_rank)


def _rank(source: TransportKind | None) -> int:
    return DEFAULT_PRIORITY.get(source, _UNRANKED) if source is not None else _UNRANKED


def _unpack_prop_key(key: object) -> tuple[str, int, int] | None:
    if isinstance(key, PropKey):
        return (key.did, key.siid, key.piid)
    if isinstance(key, tuple) and len(key) == 3:
        return (str(key[0]), int(key[1]), int(key[2]))
    return None


class _HubStateView(MutableMapping[PropKey, PropValue]):
    """Zero-overhead MutableMapping adapter exposing ``Hub._did_values`` as ``Hub._state``."""

    __slots__ = ("_did_values",)

    def __init__(self, did_values: dict[str, dict[tuple[int, int], PropValue]]) -> None:
        self._did_values = did_values

    def __getitem__(self, key: PropKey | tuple[str, int, int]) -> PropValue:
        parts = _unpack_prop_key(key)
        if parts is None:
            raise KeyError(key)
        did, siid, piid = parts
        dmap = self._did_values.get(did)
        if dmap is None:
            raise KeyError(key)
        return dmap[(siid, piid)]

    def __setitem__(self, key: PropKey | tuple[str, int, int], value: PropValue) -> None:
        parts = _unpack_prop_key(key)
        if parts is None:
            raise TypeError(f"expected PropKey or (did, siid, piid) tuple, got {type(key).__name__}")
        did, siid, piid = parts
        dmap = self._did_values.get(did)
        if dmap is None:
            self._did_values[did] = {(siid, piid): value}
        else:
            dmap[(siid, piid)] = value

    def __delitem__(self, key: PropKey | tuple[str, int, int]) -> None:
        parts = _unpack_prop_key(key)
        if parts is None:
            raise KeyError(key)
        did, siid, piid = parts
        dmap = self._did_values.get(did)
        if dmap is None:
            raise KeyError(key)
        del dmap[(siid, piid)]
        if not dmap:
            self._did_values.pop(did, None)

    def __iter__(self) -> Iterator[PropKey]:
        for did, dmap in list(self._did_values.items()):
            for siid, piid in list(dmap):
                yield PropKey(did, siid, piid)

    def __len__(self) -> int:
        return sum(len(dmap) for dmap in self._did_values.values())

    def __contains__(self, key: object) -> bool:
        parts = _unpack_prop_key(key)
        if parts is None:
            return False
        did, siid, piid = parts
        dmap = self._did_values.get(did)
        return dmap is not None and (siid, piid) in dmap


def _offline_vote_is_authoritative(orig: Any, did: str) -> bool:
    """Return False when *orig* is disconnected or explicitly declines offline authority for *did*."""
    if orig is None:
        return True
    auth_fn = getattr(orig, "is_device_offline_authoritative", None)
    if callable(auth_fn):
        return bool(auth_fn(did))
    health = getattr(orig, "health", None)
    if health is not None and getattr(health, "connected", True) is False:
        return False
    return True


_load_split_part('_hub_hub_1_1', globals())
_load_split_part('_hub_hub_2_2', globals())
_load_split_part('_hub_hub_3_3', globals())
class Hub(_HubSplitMixin1, _HubSplitMixin2, _HubSplitMixin3):
    """Merges discovery from all transports and fronts control calls."""
    def __init__(
        self,
        bus: EventBus,
        router: Router,
        *,
        spec_loader: SpecLoader | None = None,
        overrides: Overrides | None = None,
        validate: bool = True,
    ) -> None:
        self.bus = bus
        self.router = router
        self.specs = spec_loader
        self.overrides = overrides
        self.validate = validate
        self._devices: dict[str, DeviceRecord] = {}
        self._devices_view: Mapping[str, DeviceInfo] | None = None
        self._children_idx: dict[str, list[DeviceInfo]] | None = None
        self._did_values: dict[str, dict[tuple[int, int], PropValue]] = {}
        self._write_ts: dict[PropKey, float] = {}
        self._write_seq: int = 0
        self._last_write_seq: dict[PropKey, int] = {}
        self._last_device_ts: dict[PropKey, float] = {}
        self._unconfirmed_writes: dict[PropKey, tuple[float, Any]] = {}
        self._unconfirmed_by_did: dict[str, set[PropKey]] = {}
        self._unconfirmed_indexed_len: int = 0
        self._last_unconfirmed_sweep_ts: float = -999.0
        self._write_fail_count: dict[str, int] = {}
        self._recovery_dirty: dict[str, float] = {}
        self._spec_tasks: dict[str, asyncio.Future] = {}
        self._dev_specs: dict[str, DeviceSpec] = {}
        self._virtual_index: OrderedDict[int, tuple[DeviceSpec, dict[int, tuple[int, int, Any]]]] = OrderedDict()
        self._bridging: set[PropKey] = set()
        self._bridging_events: set[tuple[str, int, int]] = set()
        self.spec_errors: dict[str, str] = {}      # did -> why its spec could not be resolved
        self.refresh_filter: Callable[[str, list[PropKey]], list[PropKey]] | None = None
        self._device_listeners: tuple[Callable[[DeviceInfo, bool], None], ...] = ()
        self._spec_listeners: tuple[Callable[[str, DeviceSpec], None], ...] = ()
        self._unsubs: list[Callable[[], None]] = []
        self._avail_origins: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()
        self._all_origins: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()
        self._origin_tokens: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
        self._known_origin_tokens: set[int] = set()
        self._next_origin_token: int = 0
        self._lan_verify_tasks: dict[str, asyncio.Task[None]] = {}
        self._lan_verify_last_ts: OrderedDict[str, float] = OrderedDict()


class HubError(Exception):
    """Control call completed but the device reported failure."""


__all__ = ["DeviceRecord", "Hub", "HubError", "Router", "is_placeholder_model", "is_placeholder_name"]
