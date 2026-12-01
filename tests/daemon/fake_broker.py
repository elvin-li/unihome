"""Loopback-only MQTT 3.1.1 broker for tests (QoS 0/1, retain, wildcards, will)."""
from __future__ import annotations

import asyncio
import contextlib
import struct

from unihome.daemon import mqtt as m


class FakeBroker:
    def __init__(self, require_auth: tuple[str, str] | None = None) -> None:
        self.server: asyncio.Server | None = None
        self.port = 0
        self.retained: dict[str, bytes] = {}
        self.published: list[tuple[str, bytes, bool]] = []   # everything clients published
        self.clients: list[_Conn] = []
        self.connects: list[dict] = []
        self.require_auth = require_auth

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for c in list(self.clients):
            c.writer.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def drop_all(self) -> None:
        """Simulate a network failure (unclean close, will is published)."""
        for c in list(self.clients):
            c.writer.close()

    def inject(self, topic: str, payload: bytes | str, retain: bool = False) -> None:
        data = payload.encode() if isinstance(payload, str) else payload
        self._route(topic, data, retain)

    def messages(self, topic: str) -> list[bytes]:
        return [p for t, p, _ in self.published if t == topic]

    def _route(self, topic: str, payload: bytes, retain: bool) -> None:
        if retain:
            if payload:
                self.retained[topic] = payload
            else:
                self.retained.pop(topic, None)
        for c in list(self.clients):
            if any(m.topic_matches(f, topic) for f in c.filters):
                c.deliver(topic, payload, False)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = _Conn(self, reader, writer)
        try:
            await conn.run()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            with contextlib.suppress(ValueError):
                self.clients.remove(conn)
            if conn.will and not conn.clean_close:
                self._route(*conn.will)
            writer.close()


class _Conn:
    def __init__(self, broker: FakeBroker, reader, writer) -> None:
        self.b, self.reader, self.writer = broker, reader, writer
        self.filters: list[str] = []
        self.will: tuple[str, bytes, bool] | None = None
        self.clean_close = False
        self._pid = 0

    def send(self, data: bytes) -> None:
        self.writer.write(data)

    def deliver(self, topic: str, payload: bytes, retain: bool) -> None:
        self.send(m.packet(m.PUBLISH, int(retain), m.enc_str(topic) + payload))

    async def run(self) -> None:
        ptype, _, body = await m.read_packet(self.reader)
        assert ptype == m.CONNECT
        pos = 2 + struct.unpack_from("!H", body, 0)[0] + 1
        flags = body[pos]
        pos += 3
        def rd():
            nonlocal pos
            (n,) = struct.unpack_from("!H", body, pos)
            v = body[pos + 2:pos + 2 + n]
            pos += 2 + n
            return v
        cid = rd().decode()
        info = {"client_id": cid, "will_retain": bool(flags & 0x20)}
        if flags & 0x04:
            wt, wp = rd().decode(), rd()
            self.will = (wt, wp, bool(flags & 0x20))
        user = rd().decode() if flags & 0x80 else None
        pw = rd().decode() if flags & 0x40 else None
        info.update(user=user, has_password=pw is not None, will_topic=self.will[0] if self.will else None)
        self.b.connects.append(info)
        if self.b.require_auth and (user, pw) != self.b.require_auth:
            self.send(m.packet(m.CONNACK, 0, bytes([0, 5])))
            await self.writer.drain()
            return
        self.send(m.packet(m.CONNACK, 0, bytes([0, 0])))
        self.b.clients.append(self)
        while True:
            ptype, fl, body = await m.read_packet(self.reader)
            if ptype == m.PUBLISH:
                msg, pid = m.parse_publish(fl, body)
                self.b.published.append((msg.topic, msg.payload, msg.retain))
                if pid is not None:
                    self.send(m.packet(m.PUBACK, 0, struct.pack("!H", pid)))
                self.b._route(msg.topic, msg.payload, msg.retain)
            elif ptype == m.SUBSCRIBE:
                (pid,) = struct.unpack_from("!H", body, 0)
                pos, codes = 2, []
                while pos < len(body):
                    (n,) = struct.unpack_from("!H", body, pos)
                    f = body[pos + 2:pos + 2 + n].decode()
                    pos += 3 + n
                    self.filters.append(f)
                    codes.append(0)
                    for t, p in list(self.b.retained.items()):
                        if m.topic_matches(f, t):
                            self.deliver(t, p, True)
                self.send(m.packet(m.SUBACK, 0, struct.pack("!H", pid) + bytes(codes)))
            elif ptype == m.PINGREQ:
                self.send(m.packet(m.PINGRESP, 0, b""))
            elif ptype == m.DISCONNECT:
                self.clean_close = True
                return
            await self.writer.drain()
