"""UniHome transport for one ZhongHong VRF gateway (central air conditioning).

Push first: the gateway pushes a status frame whenever an indoor unit changes, so reads
are answered from the last pushed state and units are never polled. A write is applied
optimistically (published at once), sent, and confirmed by the gateway's echo; the unit's
own status push then settles it. If the unit reports a different value while the write
is still fresh (``confirm_window`` seconds) the optimistic value is kept, and when the
window closes the last reported value wins, so a unit that ignored a write never keeps
showing it.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.engine import record_connected
from unihome.transports.base import NotSupported, Transport, TransportError

from . import converter as C
from . import protocol as P
from .client import ZhongHongClient, ZhongHongConfig, ZhongHongUdpClient

#: result code of a write the gateway never echoed
CODE_NO_ECHO = -2
#: result code of a read for a unit that has not reported yet (MIoT cache miss)
CODE_NO_DATA = -4001


@dataclass(slots=True)
class _Unit:
    info: DeviceInfo
    values: dict[tuple[int, int], Any] = field(default_factory=dict)       # last reported
    pending: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)
    online: bool | None = None
    timer: asyncio.TimerHandle | None = None

    def shown(self, prop: tuple[int, int]) -> Any:
        p = self.pending.get(prop)
        return p[0] if p is not None else self.values.get(prop)


class ZhongHongTransport(Transport):
    kind = TransportKind.MIIO_LAN

    def __init__(self, bus: EventBus, cfg: ZhongHongConfig, *,
                 units: Sequence[tuple[int, int, str] | tuple[int, int, str, str]] = (),
                 spec_loader: Any = None,
                 confirm_window: float = 8.0,
                 offline_grace: float = 30.0,
                 clock: Callable[[], float] = time.monotonic,
                 open_connection: Callable[..., Any] | None = None) -> None:
        super().__init__(bus)
        self.cfg = cfg
        self.health.instance_id = f"zhonghong:{cfg.host}:{cfg.port}"
        self._clock = clock
        self._spec_loader = spec_loader
        self._confirm_window = confirm_window
        self._offline_grace = offline_grace
        self._units: dict[tuple[int, int], _Unit] = {}
        self._by_did: dict[str, tuple[int, int]] = {}
        self._started = False
        self._offline_timer: asyncio.TimerHandle | None = None
        if cfg.transport == "udp":
            self.client: ZhongHongClient | ZhongHongUdpClient = ZhongHongUdpClient(
                cfg, on_frame=self._on_frame, on_state=self._on_state,
                on_rtt=self._on_probe_rtt, clock=clock,
                create_endpoint=open_connection,
            )
        else:
            self.client = ZhongHongClient(
                cfg, on_frame=self._on_frame, on_state=self._on_state,
                on_rtt=self._on_probe_rtt, clock=clock,
                open_connection=open_connection,
            )
        for item in units:
            out, ind, name = item[0], item[1], item[2]
            room = item[3] if len(item) > 3 else ""
            self._unit(out, ind, name=name, room=room, announce=False)

    # -------------------------------------------------------------- contract

    @property
    def supports_push(self) -> bool:
        return True

    def has_push(self, did: str) -> bool:
        return bool(self._started and self.client.connected and did in self._by_did)

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        register_spec(self._spec_loader)
        self.health.state = "connecting"
        self.health.connected = False
        if self._units:
            self._announce([u.info for u in self._units.values()])
        await self.client.start()

    async def stop(self) -> None:
        self._started = False
        await self.client.stop()
        self._cancel_offline()
        for u in self._units.values():
            if u.timer is not None:
                u.timer.cancel()
                u.timer = None
            u.pending.clear()
        self.health.state = "disabled"
        self.health.connected = False

    async def list_devices(self) -> list[DeviceInfo]:
        return [u.info for u in self._units.values()]

    def can_reach(self, did: str) -> bool:
        return self._started and did in self._by_did

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        for k in keys:
            if k.did not in self._by_did:
                raise NotSupported(f"zhonghong: unknown unit {k.did}")
        if not self.client.connected:
            raise TransportError("zhonghong gateway not connected")
        queried: set[str] = set()
        out = []
        for k in keys:
            unit = self._units[self._by_did[k.did]]
            prop = (k.siid, k.piid)
            if prop not in C.ALL_PROPS:
                out.append(PropValue(k, None, code=CODE_NO_DATA, source=self.kind))
                continue
            v = unit.shown(prop)
            if v is None and prop not in unit.values:
                if not unit.values and k.did not in queried:
                    queried.add(k.did)
                    out_addr, ind_addr = self._by_did[k.did]
                    with contextlib.suppress(OSError, ConnectionError, TimeoutError):
                        await self.client.query_unit(out_addr, ind_addr)
                out.append(PropValue(k, None, code=CODE_NO_DATA, source=self.kind))
            else:
                out.append(PropValue(k, v, source=self.kind))
        return out

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        items = list(values)
        plan: list[tuple[PropValue, _Unit, tuple[int, int], int, int]] = []
        for pv in items:
            addr = self._by_did.get(pv.key.did)
            if addr is None:
                raise NotSupported(f"zhonghong: unknown unit {pv.key.did}")
            prop = (pv.key.siid, pv.key.piid)
            try:
                fn, raw = C.encode_value(prop, pv.value)
            except ValueError as exc:
                raise TransportError(f"zhonghong: {exc}") from None
            plan.append((pv, self._units[addr], prop, fn, raw))
        if not self.client.connected:
            raise TransportError("zhonghong gateway not connected")
        results: list[PropValue] = []
        for pv, unit, prop, fn, raw in plan:
            shown = C.decoded_value(prop, raw)
            before = unit.shown(prop)
            unit.pending[prop] = (shown, self._clock() + self._confirm_window)
            if before != shown:
                self._publish(unit, prop, shown)
            out, ind = self._by_did[pv.key.did]
            try:
                rtt = await self.client.send_command(fn, raw, out, ind)
            except (TimeoutError, ConnectionError, OSError) as exc:
                unit.pending.pop(prop, None)
                if unit.shown(prop) != shown:
                    self._publish(unit, prop, unit.shown(prop))
                self._record_error(exc)
                results.append(PropValue(pv.key, pv.value, code=CODE_NO_ECHO, source=self.kind))
                continue
            self._record_rtt(rtt, alpha=0.3, clock=self._clock)
            self._arm(unit)
            results.append(PropValue(pv.key, shown, source=self.kind))
        return results

    async def call_action(self, call: ActionCall) -> dict:
        raise NotSupported(f"zhonghong: no action {call.siid}.{call.aiid}")

    async def ping(self, did: str | None = None) -> float:
        if did is not None and did not in self._by_did:
            raise NotSupported(f"zhonghong: unknown unit {did}")
        if not self.client.connected:
            raise TransportError("zhonghong gateway not connected")
        rtt = self.client.last_probe_rtt_ms
        if rtt is None:
            rtt = self.health.rtt_ms_ewma
        return float(rtt or 0.0)

    # -------------------------------------------------------------- frames

    def _on_frame(self, frame: P.Frame) -> None:
        self.health.last_ok = self._clock()
        new: list[DeviceInfo] = []
        for pres in frame.presence():
            unit = self._units.get(pres.addr)
            if unit is None and pres.online:
                unit = self._unit(*pres.addr, announce=False)
                new.append(unit.info)
            if unit is not None and pres.online == P.ONLINE_OFF and unit.online is not False:
                unit.online = False
                self.bus.publish(
                    AVAILABILITY, AvailEvent(unit.info.did, False, self.kind, origin=self)
                )
            elif unit is not None and pres.online == P.ONLINE_OK and unit.online is not True:
                unit.online = True
                self.bus.publish(
                    AVAILABILITY, AvailEvent(unit.info.did, True, self.kind, origin=self)
                )
        if new:
            self._announce(new)
        for st in frame.statuses():
            self._apply_status(st)

    def _apply_status(self, st: P.UnitStatus) -> None:
        unit = self._units.get(st.addr)
        if unit is None:
            unit = self._unit(*st.addr)
        if unit.online is not True:
            unit.online = True
            self.bus.publish(AVAILABILITY, AvailEvent(unit.info.did, True, self.kind, origin=self))
        now = self._clock()
        for prop, v in C.status_values(st).items():
            old_shown = unit.shown(prop)
            unit.values[prop] = v
            p = unit.pending.get(prop)
            if p is not None:
                if p[0] == v or now >= p[1]:
                    del unit.pending[prop]
                else:
                    continue              # the unit has not caught up with a fresh write
            if v != old_shown or old_shown is None:
                self._publish(unit, prop, v)
        if not unit.pending and unit.timer is not None:
            unit.timer.cancel()
            unit.timer = None

    def _arm(self, unit: _Unit) -> None:
        if unit.timer is not None or not unit.pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = max(0.0, min(p[1] for p in unit.pending.values()) - self._clock())
        unit.timer = loop.call_later(delay, self._expire, unit)

    def _expire(self, unit: _Unit) -> None:
        unit.timer = None
        now = self._clock()
        for prop, (shown, deadline) in list(unit.pending.items()):
            if now < deadline:
                continue
            del unit.pending[prop]
            actual = unit.values.get(prop)
            if prop in unit.values and actual != shown:
                self._publish(unit, prop, actual)
        self._arm(unit)

    def _publish(self, unit: _Unit, prop: tuple[int, int], value: Any) -> None:
        self.bus.publish(PROP, PropValue(PropKey(unit.info.did, prop[0], prop[1]), value,
                                         source=self.kind))

    # -------------------------------------------------------------- connection state

    def _on_state(self, connected: bool, error: str) -> None:
        if connected:
            record_connected(self.health, clock=self._clock)
            self._cancel_offline()
            return
        if not self._started:
            return
        self._record_error(error or "connection closed", disconnect=True)
        if self._offline_timer is None and any(u.online for u in self._units.values()):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self._mark_offline()
                return
            self._offline_timer = loop.call_later(self._offline_grace, self._mark_offline)

    def _on_probe_rtt(self, ms: float) -> None:
        self._record_rtt(ms, alpha=0.3, clock=self._clock)

    def _mark_offline(self) -> None:
        self._offline_timer = None
        if self.client.connected:
            return
        for u in self._units.values():
            if u.online:
                u.online = False
                self.bus.publish(AVAILABILITY, AvailEvent(u.info.did, False, self.kind, origin=self))

    def _cancel_offline(self) -> None:
        if self._offline_timer is not None:
            self._offline_timer.cancel()
            self._offline_timer = None

    # -------------------------------------------------------------- units

    def _unit(self, outdoor: int, indoor: int, *, name: str = "", room: str = "",
              announce: bool = True) -> _Unit:
        addr = (outdoor, indoor)
        unit = self._units.get(addr)
        if unit is None:
            info = C.device_info(self.cfg.gateway_key, outdoor, indoor, host=self.cfg.host,
                                 name=name, room=room)
            unit = self._units[addr] = _Unit(info=info)
            self._by_did[info.did] = addr
            if announce:
                self._announce([info])
        return unit

    def _announce(self, infos: list[DeviceInfo]) -> None:
        if self._started:
            register_spec(self._spec_loader)
            self.bus.publish(DEVICES, DevicesEvent(self.kind, list(infos), origin=self))

    def snapshot(self) -> dict[str, Any]:
        """Panel/diagnostics view: no secrets here (the protocol has none)."""
        return {"host": self.cfg.host, "port": self.cfg.port, "transport": self.cfg.transport,
                "gateway": self.cfg.gateway_addr, "units": len(self._units), **self.client.stats()}


def register_spec(loader: Any) -> None:
    """Make the bundled indoor-unit spec available to the hub (idempotent, no I/O)."""
    if loader is None:
        return
    cached = getattr(loader, "cached", None)
    if callable(cached) and cached(C.URN) is not None:
        return
    add = getattr(loader, "add", None)
    if callable(add):
        add(C.SPEC_DOC, model=C.MODEL)
