# ruff: noqa: E402, F401, F811, F821, F822
"""Shared clean-room helpers for UniHome local LAN platform plugins."""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import asyncio
import contextlib
import functools
import ipaddress
import math
import socket
import ssl
import struct
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.net.engine import cancel_task, cancel_tasks, record_connected, spawn_bg_task
from unihome.transports.base import NotSupported, Transport, TransportError
_load_split_part('__lan_common_part_2', globals())
_load_split_part('__lan_common_part_3', globals())
_load_split_part('__lan_common_part_4', globals())


_load_split_part('__lan_common_baselanplatformtransport_1_1', globals())
class BaseLanPlatformTransport(_BaseLanPlatformTransportSplitMixin1, Transport):
    """Shared EventBus + optimistic-pending base for local LAN platform transports."""
    kind = TransportKind.MIIO_LAN
    platform_name = ""
    _clear_external_on_stop = False
    _close_on_offline = False
    def __init__(
        self,
        bus: EventBus,
        *,
        instance_id: str,
        spec_loader: Any = None,
        confirm_window: float = 6.0,
        poll_interval: float = 4.0,
        max_idle_poll_interval: float | None = None,
        poll_concurrency: int = 4,
        post_write_readback_delay: float = 0.8,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(bus)
        self.health.instance_id = instance_id
        self._spec_loader = spec_loader
        self._confirm_window = float(confirm_window)
        self._poll_interval = float(poll_interval)
        if max_idle_poll_interval is not None:
            self._max_idle_poll = max(self._poll_interval, float(max_idle_poll_interval))
            self._max_off_idle_poll = self._max_idle_poll
        elif self._poll_interval >= 2.0:
            self._max_idle_poll = max(self._poll_interval, min(60.0, self._poll_interval * 15.0))
            self._max_off_idle_poll = max(self._max_idle_poll, min(240.0, self._poll_interval * 60.0))
        else:
            self._max_idle_poll = self._poll_interval
            self._max_off_idle_poll = self._poll_interval
        self._poll_concurrency = max(1, int(poll_concurrency))
        self._readback_delay = max(0.05, float(post_write_readback_delay))
        self._clock = clock
        self._devices: dict[str, ManagedLanDevice] = {}
        self._started = False
        self._poll_task: asyncio.Task[Any] | None = None
        self._wake_poll: asyncio.Event | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._last_op_rtt_ms: dict[str, float] = {}
        self._external_session: Any = None
        self._owned_session: Any = None


@functools.lru_cache(maxsize=4)
def _crc16_table(polynomial: int) -> tuple[int, ...]:
    tbl: list[int] = []
    for byte in range(256):
        c = byte
        for _ in range(8):
            c = ((c >> 1) ^ polynomial) if (c & 1) else (c >> 1)
        tbl.append(c & 0xFFFF)
    return tuple(tbl)


def crc16_ansi(data: bytes | Sequence[int], polynomial: int = 0xA001, init_val: int = 0xFFFF) -> int:
    """Standard table-driven CRC-16 used by Modbus/Broadlink/AUX frames."""
    tbl = _crc16_table(polynomial)
    crc = init_val & 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ tbl[(crc ^ b) & 0xFF]
    return crc & 0xFFFF
