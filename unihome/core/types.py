"""Shared data types. Owned by the integrator; lanes import, never edit."""
from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from typing import Any


class TransportKind(str, enum.Enum):
    XIAOMIHUB = "xiaomihub"        # our local hub, direct MQTT
    GATEWAY_ROOT = "gateway_root"  # rooted gateway/router hub (XG3 style)
    CENTRAL_MIPS = "central_mips"  # Xiaomi central hub local TLS MQTT
    MIIO_LAN = "miio_lan"          # miio UDP 54321
    CLOUD_MQTT = "cloud_mqtt"      # cloud push
    CLOUD_HTTP = "cloud_http"      # cloud request/response fallback
    BLE = "ble"                    # passive BLE / Mesh advertisements (read + events)


DEFAULT_PRIORITY: dict[TransportKind, int] = {
    TransportKind.XIAOMIHUB: 10,
    TransportKind.GATEWAY_ROOT: 20,
    TransportKind.CENTRAL_MIPS: 30,
    TransportKind.MIIO_LAN: 40,
    TransportKind.CLOUD_MQTT: 60,
    TransportKind.CLOUD_HTTP: 80,
    TransportKind.BLE: 50,
}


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


@dataclass(slots=True)
class TransportHealth:
    kind: TransportKind
    connected: bool = False
    rtt_ms_ewma: float | None = None
    errors: int = 0
    last_error: str = ""
    last_ok: float | None = None
    state: str = "idle"            # idle | searching | connecting | connected | waiting_login | error | disabled
