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
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, AvailEvent, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.net.engine import finish_cleanup, record_connected, spawn_bg_task
from unihome.platforms._lan_common import (
    CODE_NO_DATA,
    CODE_TIMEOUT as CODE_NO_ECHO,
    register_platform_spec,
)
from unihome.transports.base import NotSupported, Transport, TransportError

from . import converter as C
from . import protocol as P
from .client import ZhongHongClient, ZhongHongConfig, ZhongHongUdpClient


@dataclass(slots=True)
class _Unit:
    info: DeviceInfo
    values: dict[tuple[int, int], Any] = field(default_factory=dict)       # last reported
    pending: dict[tuple[int, int], tuple[Any, float]] = field(default_factory=dict)
    online: bool | None = None
    raw_status: bytes | None = None
    error_code: int = 0
    fault_text: str | None = None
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
                 readback_delays: tuple[float, ...] = (0.7, 2.2),
                 clock: Callable[[], float] = time.monotonic,
                 open_connection: Callable[..., Any] | None = None) -> None:
        super().__init__(bus)
        self.cfg = cfg
        self.health.instance_id = f"zhonghong:{cfg.host}:{cfg.port}"
        self._clock = clock
        self._spec_loader = spec_loader
        self._confirm_window = confirm_window
        self._offline_grace = offline_grace
        self._readback_delays = readback_delays
        self._units: dict[tuple[int, int], _Unit] = {}
        self._by_did: dict[str, tuple[int, int]] = {}
        self._configured_addrs: set[tuple[int, int]] = set()
        self._started = False
        self._offline_timer: asyncio.TimerHandle | None = None
        self._last_all_payload: bytes | None = None
        self._pending_addrs: set[tuple[int, int]] = set()
        self._bus_known = False
        self._bus_addrs: set[tuple[int, int]] = set()
        self._bus_query_cooldown: float = 0.0
        self._st_all_since_bus_query: int = 0
        self._pending_discovery: dict[tuple[int, int], bytes] = {}
        self._rejected_bus_addrs: set[tuple[int, int]] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        # One debounced readback for all recently written units (addr -> write seq).
        self._readback_addrs: dict[tuple[int, int], int] = {}
        self._readback_seq = 0
        self._readback_task: asyncio.Task[None] | None = None
        self._readback_querying = False
        self._readback_t0 = 0.0
        self._fault_query_cooldown: float = 0.0
        self._last_op_rtt_ms: dict[str, float] = {}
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
            self._configured_addrs.add((out, ind))
            self._unit(out, ind, name=name, room=room, announce=False)

    # -------------------------------------------------------------- contract

    def pop_op_rtt_ms(self, did: str) -> float | None:
        """Return and clear the latest wire RTT (ms) measured for *did*."""
        return self._last_op_rtt_ms.pop(did, None)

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
        tasks = list(self._bg_tasks)
        self._bg_tasks.clear()
        rb_tasks = [self._readback_task] if self._readback_task is not None else []
        self._readback_task = None
        self._readback_addrs.clear()
        self._cancel_offline()
        self._pending_addrs.clear()
        self._pending_discovery.clear()
        self._rejected_bus_addrs.clear()
        self._bus_addrs.clear()
        self._bus_known = False
        self._bus_query_cooldown = 0.0
        self._st_all_since_bus_query = 0
        self._last_all_payload = None
        self._last_op_rtt_ms.clear()
        for u in self._units.values():
            if u.timer is not None:
                u.timer.cancel()
                u.timer = None
            u.pending.clear()
            u.raw_status = None
        self.health.state = "disabled"
        self.health.connected = False
        for task in (*tasks, *rb_tasks):
            task.cancel()

        async def _teardown() -> None:
            try:
                if tasks or rb_tasks:
                    await asyncio.gather(*tasks, *rb_tasks, return_exceptions=True)
            finally:
                with contextlib.suppress(Exception):
                    await self.client.stop()

        await finish_cleanup(_teardown())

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
                        if self.health.rtt_ms_ewma is not None:
                            self._last_op_rtt_ms[k.did] = float(self.health.rtt_ms_ewma)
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
            unit.raw_status = None
            self._last_all_payload = None
            self._pending_addrs.add(self._by_did[pv.key.did])
            if before != shown:
                self._publish(unit, prop, shown)
            out, ind = self._by_did[pv.key.did]
            try:
                rtt = await self.client.send_command(fn, raw, out, ind)
            except BaseException as exc:
                unit.pending.pop(prop, None)
                if not unit.pending:
                    self._pending_addrs.discard((out, ind))
                if prop in unit.values and unit.shown(prop) != shown:
                    self._publish(unit, prop, unit.shown(prop))
                if not isinstance(exc, (TimeoutError, ConnectionError, OSError)):
                    raise
                self._record_error(exc)
                results.append(PropValue(pv.key, pv.value, code=CODE_NO_ECHO, source=self.kind))
                continue
            self._record_rtt(rtt, alpha=0.3, clock=self._clock)
            self._last_op_rtt_ms[pv.key.did] = float(rtt)
            self._arm(unit)
            self._schedule_readback((out, ind))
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

    def _cancel_readback(self, addr: tuple[int, int]) -> None:
        self._readback_addrs.pop(addr, None)
        task = self._readback_task
        if not self._readback_addrs and task is not None:
            self._readback_task = None
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()

    def _schedule_readback(self, addr: tuple[int, int]) -> None:
        """Debounce post-write readback: writes close together share one ``query_all``."""
        if not self._started or not self._readback_delays:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._readback_seq += 1
        self._readback_addrs[addr] = self._readback_seq
        task = self._readback_task
        if task is not None and not task.done():
            if self._readback_querying or loop.time() - self._readback_t0 >= self._readback_delays[-1]:
                return                    # the running readback picks this unit up
            task.cancel()                 # still waiting: restart the quiet window
        else:
            self._readback_t0 = loop.time()
        self._readback_querying = False
        task = loop.create_task(self._run_readback())
        task.add_done_callback(lambda tk: None if tk.cancelled() else tk.exception())
        self._readback_task = task

    def _readback_live(self) -> list[tuple[int, int]]:
        for addr in list(self._readback_addrs):
            unit = self._units.get(addr)
            if unit is None or not unit.pending:
                self._readback_addrs.pop(addr, None)
        return list(self._readback_addrs)

    def _readback_ok(self) -> bool:
        return self._started and self.client.connected and bool(self._readback_live())

    async def _run_readback(self) -> None:
        current = asyncio.current_task()
        try:
            while True:
                seq0 = self._readback_seq
                elapsed = 0.0
                for delay in self._readback_delays:
                    wait = max(0.0, delay - elapsed)
                    if wait > 0:
                        await asyncio.sleep(wait)
                        elapsed = delay
                    self._readback_querying = True
                    if not self._readback_ok():
                        return
                    addrs = self._readback_live()
                    if len(addrs) == 1:
                        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
                            await self.client.query_unit(*addrs[0])
                        gap = min(0.18, max(0.02, delay * 0.25))
                        await asyncio.sleep(gap)
                        if not self._readback_ok():
                            return
                    with contextlib.suppress(TimeoutError, ConnectionError, OSError):
                        await self.client.query_all()
                # units written after this pass began get a full pass of their own
                for addr, seq in list(self._readback_addrs.items()):
                    if seq <= seq0:
                        self._readback_addrs.pop(addr, None)
                if not self._readback_ok():
                    return
        finally:
            if self._readback_task is current:
                self._readback_task = None
                self._readback_querying = False
                self._readback_addrs.clear()

    def _schedule_query(
        self,
        cooldown_attr: str,
        cooldown_s: float,
        coro_fn: Callable[[], Awaitable[None]],
    ) -> bool:
        if not self._started or not self.client.connected:
            return False
        now = self._clock()
        if now < getattr(self, cooldown_attr):
            return False
        task = spawn_bg_task(self._bg_tasks, self._run_query(coro_fn))
        if task is None:
            return False
        setattr(self, cooldown_attr, now + cooldown_s)
        return True

    @staticmethod
    async def _run_query(coro_fn: Callable[[], Awaitable[None]]) -> None:
        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await coro_fn()

    def _set_unit_online(self, unit: _Unit, online: bool, *, clear_raw: bool = True) -> None:
        if unit.online is not online:
            unit.online = online
            if clear_raw:
                unit.raw_status = None
            self.bus.publish(
                AVAILABILITY, AvailEvent(unit.info.did, online, self.kind, origin=self)
            )

    def _on_frame(self, frame: P.Frame) -> None:
        self.health.last_ok = self._clock()
        if frame.function != P.FN_STATUS:
            return
        if (
            frame.control == P.ST_ALL
            and not self._pending_addrs
            and not self._pending_discovery
            and frame.payload == self._last_all_payload
            and self._last_all_payload is not None
        ):
            return

        new: list[DeviceInfo] = []
        p = frame.payload

        if frame.control == P.ST_BUS:
            if len(p) % 3 != 0:
                return
            for i in range(0, len(p), 3):
                if p[i + 2] not in (0x00, P.ONLINE_OK, P.ONLINE_OFF):
                    return
            self._st_all_since_bus_query = 0
            self._bus_query_cooldown = 0.0
            bus_changed = False
            was_bus_known = self._bus_known
            seen_addrs: set[tuple[int, int]] = set()
            bus_addrs: set[tuple[int, int]] = set()
            online_addrs: set[tuple[int, int]] = set()
            for i in range(0, len(p), 3):
                addr = (p[i], p[i + 1])
                online_byte = p[i + 2]
                seen_addrs.add(addr)
                if online_byte in (P.ONLINE_OK, P.ONLINE_OFF):
                    bus_addrs.add(addr)
                if online_byte == P.ONLINE_OK:
                    online_addrs.add(addr)
                unit = self._units.get(addr)
                if unit is None:
                    cached_rec = self._pending_discovery.pop(addr, None)
                    if online_byte == P.ONLINE_OK:
                        bus_changed = True
                        unit = self._unit(*addr, announce=False)
                        new.append(unit.info)
                        if cached_rec is not None:
                            self._apply_raw_record(unit, cached_rec)
                            if not unit.pending and unit.online is True:
                                unit.raw_status = cached_rec
                if unit is not None and online_byte in (P.ONLINE_OFF, P.ONLINE_OK):
                    want_online = online_byte == P.ONLINE_OK
                    if unit.online is not want_online:
                        bus_changed = True
                    self._set_unit_online(unit, want_online)
            if seen_addrs:
                self._bus_known = True
                if bus_addrs != self._bus_addrs:
                    self._rejected_bus_addrs.clear()
                self._bus_addrs = set(bus_addrs)
                for pend_addr in list(self._pending_discovery):
                    if pend_addr not in online_addrs:
                        self._pending_discovery.pop(pend_addr, None)
                        if pend_addr not in bus_addrs and len(self._rejected_bus_addrs) < 256:
                            self._rejected_bus_addrs.add(pend_addr)
                for addr, unit in list(self._units.items()):
                    if addr in seen_addrs:
                        continue
                    if not was_bus_known and addr not in self._configured_addrs:
                        bus_changed = True
                        if unit.timer is not None:
                            unit.timer.cancel()
                            unit.timer = None
                        self._cancel_readback(addr)
                        self._pending_addrs.discard(addr)
                        self._units.pop(addr, None)
                        self._by_did.pop(unit.info.did, None)
                        if len(self._rejected_bus_addrs) < 256:
                            self._rejected_bus_addrs.add(addr)
                        if unit.online is True:
                            self.bus.publish(
                                AVAILABILITY, AvailEvent(unit.info.did, False, self.kind, origin=self)
                            )
                    elif unit.online is not False:
                        bus_changed = True
                        self._set_unit_online(unit, False)
            if bus_changed:
                self._last_all_payload = None
            if new:
                self._announce(new)
            return

        if frame.control == P.ST_FAULT:
            self._last_all_payload = None
            for fault in frame.faults():
                unit = self._units.get(fault.addr)
                if unit is None:
                    continue
                new_txt = fault.code or None
                if unit.fault_text != new_txt:
                    unit.fault_text = new_txt
                    if new_txt:
                        unit.info.extra["fault_code"] = new_txt
                    else:
                        unit.info.extra.pop("fault_code", None)
            return

        if frame.control not in (P.ST_ONE, P.ST_SOME, P.ST_ALL):
            return

        need_fault_query = False
        need_bus_query = False
        for i in range(0, len(p) - 9, 10):
            addr = (p[i], p[i + 1])
            unit = self._units.get(addr)
            if (
                unit is not None
                and unit.online is True
                and not unit.pending
                and unit.raw_status is not None
                and p.startswith(unit.raw_status, i)
            ):
                continue
            raw_on = p[i + 2]
            if unit is None:
                room_raw = p[i + 6]
                room_s = room_raw - 256 if room_raw >= 0x80 else room_raw
                valid_fields = (
                    raw_on in (0x00, 0x01, 0x03)
                    and P.TEMP_MIN <= p[i + 3] <= P.TEMP_MAX
                    and p[i + 4] in P.MODES
                    and p[i + 5] in P._FANS
                    and -40 <= room_s <= 100
                )
                if not valid_fields:
                    continue
                if not self._bus_known and frame.control in (P.ST_ONE, P.ST_SOME) and addr not in self._configured_addrs:
                    if addr in self._pending_discovery or len(self._pending_discovery) < 16:
                        self._pending_discovery[addr] = p[i : i + 9]
                    need_bus_query = True
                    continue
                if self._bus_known and addr not in self._bus_addrs:
                    if addr not in self._rejected_bus_addrs:
                        if addr in self._pending_discovery or len(self._pending_discovery) < 16:
                            self._pending_discovery[addr] = p[i : i + 9]
                        need_bus_query = True
                    continue
            elif raw_on == P.ONLINE_OFF or raw_on > 0x03:
                self._set_unit_online(unit, False)
                continue
            if unit is None:
                self._pending_discovery.pop(addr, None)
                unit = self._unit(*addr)
            err_byte = p[i + 7]
            prev_err = unit.error_code
            unit.error_code = err_byte
            self._apply_raw_record(unit, p, i)
            if not unit.pending:
                self._pending_addrs.discard(addr)
                if unit.online is True:
                    unit.raw_status = p[i : i + 9]
            if err_byte == 0:
                if unit.fault_text is not None:
                    unit.fault_text = None
                    unit.info.extra.pop("fault_code", None)
            elif prev_err != err_byte and unit.fault_text is None:
                need_fault_query = True

        if need_bus_query:
            if frame.control == P.ST_ALL:
                self._st_all_since_bus_query += 1
                if self._st_all_since_bus_query >= 2:
                    self._bus_query_cooldown = 0.0
            bus_cooldown = min(2.0, max(0.05, self.cfg.probe_timeout))
            if self._schedule_query("_bus_query_cooldown", bus_cooldown, self.client.query_bus):
                self._st_all_since_bus_query = 0
        if need_fault_query:
            self._schedule_query("_fault_query_cooldown", 5.0, self.client.query_faults)
        self._last_all_payload = (
            p if frame.control == P.ST_ALL and not self._pending_addrs and not self._pending_discovery else None
        )

    def _apply_raw_record(self, unit: _Unit, buf: bytes, offset: int = 0) -> None:
        self._set_unit_online(unit, True, clear_raw=False)
        raw_on = buf[offset + 2]
        on_val = False if raw_on == P.ONLINE_OFF or raw_on > 0x03 else (raw_on != 0)
        tgt = buf[offset + 3]
        mode_b = buf[offset + 4]
        fan_b = buf[offset + 5]
        room_raw = buf[offset + 6]
        room_s = room_raw - 256 if room_raw >= 0x80 else room_raw
        props = (
            (C.ON, on_val),
            (C.MODE, mode_b if mode_b in C._MODE_TEXT else None),
            (C.TARGET, tgt if tgt else None),
            (C.FAULT, buf[offset + 7]),
            (C.FAN, fan_b if fan_b in C._FAN_TEXT else None),
            (C.SWING, buf[offset + 8]),
            (C.ROOM, float(room_s) if -40 <= room_s <= 100 else None),
        )
        now = self._clock()
        for prop, v in props:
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
        if not unit.pending:
            addr = self._by_did.get(unit.info.did)
            if addr is not None:
                self._cancel_readback(addr)
            if unit.timer is not None:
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
        unit.raw_status = None
        self._last_all_payload = None
        if not unit.pending:
            addr = self._by_did.get(unit.info.did)
            if addr is not None:
                self._pending_addrs.discard(addr)
                self._cancel_readback(addr)
        self._arm(unit)

    def _publish(self, unit: _Unit, prop: tuple[int, int], value: Any) -> None:
        self.bus.publish(PROP, PropValue(PropKey(unit.info.did, prop[0], prop[1]), value,
                                         source=self.kind))

    # -------------------------------------------------------------- connection state

    def _on_state(self, connected: bool, error: str) -> None:
        if connected:
            self._bus_query_cooldown = 0.0
            self._st_all_since_bus_query = 0
            record_connected(self.health, clock=self._clock)
            self._cancel_offline()
            return
        if not self._started:
            return
        self._last_all_payload = None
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
        self._last_all_payload = None
        self._last_op_rtt_ms.clear()
        for u in self._units.values():
            if u.online:
                self._set_unit_online(u, False)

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
        out = {
            "host": self.cfg.host,
            "port": self.cfg.port,
            "transport": self.cfg.transport,
            "gateway": self.cfg.gateway_addr,
            "units": len(self._units),
            **self.client.stats(),
        }
        faults = {
            f"{addr[0]}-{addr[1]}": u.fault_text
            for addr, u in self._units.items()
            if u.fault_text
        }
        if faults:
            out["unit_faults"] = faults
        return out


def register_spec(loader: Any) -> None:
    """Make the bundled indoor-unit spec available to the hub (idempotent, no I/O)."""
    register_platform_spec(loader, C.URN, C.SPEC_DOC, C.MODEL)
