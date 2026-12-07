"""Loopback-only fake ZhongHong gateway that answers with hand-written frames.

Binds 127.0.0.1 on a free port. Nothing here was captured from a real device: frames are
built from the documented layout (see docs/zhonghong.md).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from unihome.platforms.zhonghong import protocol as P


@dataclass
class FakeUnit:
    outdoor: int
    indoor: int
    on: int = 0
    target: int = 24
    mode: int = 0x01
    fan: int = 0x04
    room: int = 27
    error: int = 0
    swing: int = 0
    online: int = 1
    fault_code: str = ""

    def record(self) -> bytes:
        return bytes((self.outdoor, self.indoor, self.on, self.target, self.mode, self.fan,
                      self.room, self.error, self.swing, 0))

    def fault_record(self) -> bytes:
        raw = self.fault_code.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
        return bytes((self.outdoor, self.indoor)) + raw


def status_frame(gw: int, control: int, units: list[FakeUnit]) -> bytes:
    return P.build(gw, P.FN_STATUS, control, len(units), b"".join(u.record() for u in units))


def bus_frame(gw: int, units: list[FakeUnit]) -> bytes:
    return P.build(gw, P.FN_STATUS, P.ST_BUS, len(units),
                   b"".join(bytes((u.outdoor, u.indoor, u.online)) for u in units))


def fault_frame(gw: int, units: list[FakeUnit]) -> bytes:
    return P.build(gw, P.FN_STATUS, P.ST_FAULT, len(units), b"".join(u.fault_record() for u in units))


class FakeGateway:
    def __init__(self, units: list[FakeUnit], gw: int = 1) -> None:
        self.gw = gw
        self.units = {(u.outdoor, u.indoor): u for u in units}
        self.received: list[bytes] = []
        self.connections = 0
        self.live = 0
        self.max_live = 0
        self.echo = True             # echo control frames
        self.push_on_write = True    # push a status frame after a write
        self.apply_writes = True     # unit really changes on a write
        self.answer_queries = True   # answer status queries (False = silent gateway)
        self.answer_bus = True
        self._server: asyncio.base_events.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self.port = 0

    async def start(self) -> FakeGateway:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        await self.drop()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def drop(self) -> None:
        for w in list(self._writers):
            w.close()
        self._writers.clear()
        await asyncio.sleep(0)

    async def push(self, data: bytes) -> None:
        for w in list(self._writers):
            w.write(data)
            await w.drain()

    async def push_unit(self, addr: tuple[int, int], **changes: int) -> None:
        u = self.units[addr]
        for k, v in changes.items():
            setattr(u, k, v)
        await self.push(status_frame(self.gw, P.ST_ONE, [u]))

    def requests(self, function: int, control: int | None = None) -> list[bytes]:
        return [r for r in self.received
                if r[1] == function and (control is None or r[2] == control)]

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        self._writers.append(writer)
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 7:          # every request we accept is 7 bytes
                    req, buf = bytes(buf[:7]), buf[7:]
                    self.received.append(req)
                    await self._handle(req, writer)
        except (ConnectionError, OSError):
            pass
        finally:
            self.live -= 1
            if writer in self._writers:
                self._writers.remove(writer)
            writer.close()

    async def _handle(self, req: bytes, writer: asyncio.StreamWriter) -> None:
        gw, fn, ctl = req[0], req[1], req[2]
        units = list(self.units.values())
        if fn == P.FN_STATUS:
            if ctl == P.ST_BUS and self.answer_bus and self.answer_queries:
                writer.write(bus_frame(gw, units))
            elif ctl == P.ST_FAULT and self.answer_queries:
                writer.write(fault_frame(gw, [u for u in units if u.error]))
            elif ctl == P.ST_ALL and self.answer_queries:
                writer.write(status_frame(gw, P.ST_ALL, units))
            elif ctl == P.ST_ONE and self.answer_queries:
                u = self.units.get((req[4], req[5]))
                if u is not None:
                    writer.write(status_frame(gw, P.ST_ONE, [u]))
        elif fn in P.CONTROL_FUNCTIONS:
            if self.echo:
                writer.write(req)
            u = self.units.get((req[4], req[5]))
            if u is not None and self.apply_writes:
                attr = {P.FN_POWER: "on", P.FN_TARGET: "target", P.FN_MODE: "mode",
                        P.FN_FAN: "fan", P.FN_SWING: "swing"}[fn]
                setattr(u, attr, ctl)
            if u is not None and self.push_on_write:
                writer.write(status_frame(gw, P.ST_ONE, [u]))
        await writer.drain()


class _FakeUdpServerProto(asyncio.DatagramProtocol):
    def __init__(self, owner: FakeUdpGateway) -> None:
        self._owner = owner

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._owner._on_datagram(data, addr)


class FakeUdpGateway:
    """Loopback UDP gateway modelling a Keil-EWEB B17 (default gateway address 0)."""

    def __init__(
        self,
        units: list[FakeUnit],
        gw: int = 0,
        uid: bytes = bytes.fromhex("0102030405060708090a0b0c0d0e0f10"),
        strict_gw: bool = False,
    ) -> None:
        self.gw = gw
        self.uid = uid
        self.strict_gw = strict_gw
        self.units = {(u.outdoor, u.indoor): u for u in units}
        self.received: list[bytes] = []
        self.received_at: list[float] = []
        self.last_peer: tuple[str, int] | None = None
        self.echo = True
        self.apply_writes = True
        self.answer_queries = True
        self.answer_bus = True
        self.answer_uid = True
        self._transport: asyncio.DatagramTransport | None = None
        self.port = 0

    async def start(self, port: int = 0) -> FakeUdpGateway:
        loop = asyncio.get_running_loop()
        tr, _ = await loop.create_datagram_endpoint(
            lambda: _FakeUdpServerProto(self), local_addr=("127.0.0.1", port)
        )
        self._transport = tr
        self.port = tr.get_extra_info("sockname")[1]
        return self

    async def stop(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        await asyncio.sleep(0)

    def push_unit(self, addr: tuple[int, int], **changes: int) -> None:
        u = self.units[addr]
        for k, v in changes.items():
            setattr(u, k, v)
        if self._transport is not None and self.last_peer is not None:
            self._transport.sendto(status_frame(self.gw, P.ST_ONE, [u]), self.last_peer)

    def requests(self, function: int, control: int | None = None) -> list[bytes]:
        return [
            r for r in self.received
            if len(r) >= 3 and r[1] == function and (control is None or r[2] == control)
        ]

    def _on_datagram(self, req: bytes, addr: tuple[str, int]) -> None:
        self.last_peer = addr
        self.received.append(req)
        self.received_at.append(asyncio.get_running_loop().time())
        tr = self._transport
        if tr is None or len(req) != 7 or P.checksum(req[:6]) != req[6]:
            return
        gw, fn, ctl = req[0], req[1], req[2]
        if fn == P.FN_GW_HELLO and gw == 0xFF:
            if self.answer_uid and self.answer_queries:
                tr.sendto(self.uid, addr)
            return
        if self.strict_gw and gw != self.gw:
            return
        units = list(self.units.values())
        if fn == P.FN_STATUS:
            if ctl == P.ST_BUS and self.answer_bus and self.answer_queries:
                tr.sendto(bus_frame(self.gw, units), addr)
            elif ctl == P.ST_FAULT and self.answer_queries:
                tr.sendto(fault_frame(self.gw, [u for u in units if u.error]), addr)
            elif ctl == P.ST_ALL and self.answer_queries:
                tr.sendto(status_frame(self.gw, P.ST_ALL, units), addr)
            elif ctl == P.ST_ONE and self.answer_queries:
                u = self.units.get((req[4], req[5]))
                if u is not None:
                    tr.sendto(status_frame(self.gw, P.ST_ONE, [u]), addr)
        elif fn in P.CONTROL_FUNCTIONS:
            if self.echo:
                tr.sendto(P.command(self.gw, fn, ctl, req[4], req[5]), addr)
            u = self.units.get((req[4], req[5]))
            if u is not None and self.apply_writes:
                attr = {
                    P.FN_POWER: "on",
                    P.FN_TARGET: "target",
                    P.FN_MODE: "mode",
                    P.FN_FAN: "fan",
                    P.FN_SWING: "swing",
                }[fn]
                setattr(u, attr, ctl)
