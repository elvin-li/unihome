"""Shared data types. Owned by the integrator; lanes import, never edit."""
from __future__ import annotations

import enum
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from typing import Any


class TransportKind(str, enum.Enum):
    XIAOMIHUB = "xiaomihub"        # our local hub, direct MQTT
    GATEWAY_ROOT = "gateway_root"  # rooted gateway/router hub (XG3 style)
    CENTRAL_MIPS = "central_mips"  # Xiaomi central hub local TLS MQTT
    ESPHOME_MESH = "esphome_mesh"  # ESPHome BLE Mesh / proxy local path
    MIIO_LAN = "miio_lan"          # miio UDP 54321
    CLOUD_MQTT = "cloud_mqtt"      # cloud push
    CLOUD_HTTP = "cloud_http"      # cloud request/response fallback
    BLE = "ble"                    # passive BLE / Mesh advertisements (read + events)


DEFAULT_PRIORITY: dict[TransportKind, int] = {
    TransportKind.XIAOMIHUB: 10,
    TransportKind.GATEWAY_ROOT: 20,
    TransportKind.CENTRAL_MIPS: 30,
    TransportKind.ESPHOME_MESH: 35,
    TransportKind.MIIO_LAN: 40,
    TransportKind.CLOUD_MQTT: 60,
    TransportKind.CLOUD_HTTP: 80,
    TransportKind.BLE: 50,
}

# MIoT set_properties result codes indicating acceptance: 0 = done, 1 = accepted asynchronously.
MIOT_WRITE_OK = frozenset({0, 1})


def is_write_ok(code: int | None) -> bool:
    return code in MIOT_WRITE_OK


@dataclass(frozen=True, slots=True)
class PropKey:
    did: str
    siid: int
    piid: int


@dataclass(slots=True)
class PropValue:
    key: PropKey
    value: Any
    code: int = 0                  # MIoT result code, 0 = ok
    ts: float = field(default_factory=time.monotonic)
    source: TransportKind | None = None
    origin: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ActionCall:
    did: str
    siid: int
    aiid: int
    params: tuple[Any, ...] = ()


@dataclass(slots=True)
class Event:
    did: str
    siid: int
    eiid: int
    args: list[dict[str, Any]] = field(default_factory=list)
    ts: float = field(default_factory=time.monotonic)
    source: TransportKind | None = None
    origin: str | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True)
class DeviceInfo:
    did: str
    model: str
    name: str = ""
    urn: str = ""                  # MIoT spec urn, may be resolved later
    token: str | None = None       # miio token, hex; never logged
    ip: str | None = None
    mac: str | None = None
    parent_did: str | None = None  # gateway / hub for sub-devices
    protocol: str = ""             # wifi | zigbee | ble | mesh | matter | ...
    online: bool | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # keep token out of logs
        return f"DeviceInfo(did={self.did!r}, model={self.model!r}, name={self.name!r})"


#: ``TransportHealth`` fields whose change is announced to health listeners.
HEALTH_WATCHED = frozenset({"connected", "state", "last_error"})

#: ``listener(health, field)``: called after ``health.<field>`` took a different value.
HealthListener = Callable[["TransportHealth", str], None]

_UNSET = object()


class _HealthNotifier:
    """Calls the listeners added with :meth:`add_listener` when ``connected``, ``state`` or
    ``last_error`` change value. Writing the same value again calls nobody. Not a dataclass
    field, so ``asdict`` and ``repr`` do not see the listeners."""

    __slots__ = ("_listeners",)

    def __getstate__(self) -> dict[str, Any]:
        # copies and pickles carry the values, never the listeners of the original
        return {f.name: getattr(self, f.name) for f in fields(self)}  # type: ignore[arg-type]

    def __setstate__(self, state: dict[str, Any]) -> None:
        for k, v in state.items():
            object.__setattr__(self, k, v)

    def __setattr__(self, name: str, value: Any) -> None:
        if name not in HEALTH_WATCHED:
            object.__setattr__(self, name, value)
            return
        try:
            old = object.__getattribute__(self, name)
        except AttributeError:          # first assignment, from __init__
            old = _UNSET
        object.__setattr__(self, name, value)
        if old is _UNSET or old == value:
            return
        try:
            listeners = object.__getattribute__(self, "_listeners")
        except AttributeError:
            return
        for cb in listeners:
            try:
                cb(self, name)  # type: ignore[arg-type]
            except Exception:  # a listener must never break the transport that wrote the field
                logging.getLogger(__name__).debug("health listener failed", exc_info=True)

    def add_listener(self, cb: HealthListener) -> Callable[[], None]:
        """Call ``cb(health, field)`` on every change of a watched field; returns the remover."""
        try:
            cur = object.__getattribute__(self, "_listeners")
        except AttributeError:
            cur = ()
        object.__setattr__(self, "_listeners", (*cur, cb))

        def remove() -> None:
            self.remove_listener(cb)

        return remove

    def remove_listener(self, cb: HealthListener) -> None:
        try:
            cur = object.__getattribute__(self, "_listeners")
        except AttributeError:
            return
        # ``!=``, not ``is not``: a bound method is a new object on every attribute access
        object.__setattr__(self, "_listeners", tuple(c for c in cur if c != cb))


@dataclass(slots=True)
class TransportHealth(_HealthNotifier):
    kind: TransportKind
    connected: bool = False
    rtt_ms_ewma: float | None = None
    errors: int = 0
    last_error: str = ""
    last_error_type: str = ""      # class of the latest error; kept after the path recovers
    last_ok: float | None = None
    last_rtt_mono: float = 0.0
    state: str = "idle"            # idle | searching | connecting | connected | waiting_login | error | disabled
