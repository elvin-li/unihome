"""A tiny loopback MQTT broker for the shared client tests (127.0.0.1 only)."""
from __future__ import annotations

import asyncio
import struct

from unihome.net import mqtt as m


class Broker:
    def __init__(self) -> None:
        self.server: asyncio.base_events.Server | None = None
        self.port = 0
        self.connects: list[bytes] = []
        self.published: list[m.Publish] = []
        self.subs: list[list[tuple[str, int]]] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.pings = 0
        self.answer_ping = True
        self.drop_puback_once = False
        self.refuse_rc = 0

    async def start(self) -> Broker:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def close(self) -> None:
        for w in self.writers:
            w.close()
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    def kick(self) -> None:
        for w in self.writers:
            w.close()
        self.writers.clear()

    async def push(self, topic: str, payload: bytes, qos: int = 0, pid: int = 1) -> None:
        for w in self.writers:
            w.write(m.build_publish(topic, payload, qos, pid))
            await w.drain()

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.writers.append(w)
        try:
            while True:
                hdr, body = await m.read_packet(r)
                kind = hdr & 0xF0
                if kind == m.CONNECT:
                    self.connects.append(body)
                    w.write(m.packet(m.CONNACK, bytes((0, self.refuse_rc))))
                    if self.refuse_rc:
                        await w.drain()
                        w.close()
                        return
                elif kind == m.PUBLISH:
                    msg = m.parse_publish(hdr, body)
                    self.published.append(msg)
                    if msg.qos == 1:
                        if self.drop_puback_once:
                            self.drop_puback_once = False
                            w.close()
                            return
                        w.write(m.build_ack(m.PUBACK, msg.packet_id))
                    elif msg.qos == 2:
                        w.write(m.build_ack(m.PUBREC, msg.packet_id))
                elif kind == m.PUBREL:
                    w.write(m.build_ack(m.PUBCOMP, struct.unpack(">H", body[:2])[0]))
                elif kind == m.SUBSCRIBE:
                    pid = body[:2]
                    i, filters = 2, []
                    while i < len(body):
                        n = struct.unpack_from(">H", body, i)[0]
                        filters.append((body[i + 2:i + 2 + n].decode(), body[i + 2 + n]))
                        i += 3 + n
                    self.subs.append(filters)
                    w.write(m.packet(m.SUBACK, pid + bytes(q for _, q in filters)))
                elif kind == m.UNSUBSCRIBE:
                    w.write(m.packet(m.UNSUBACK, body[:2]))
                elif kind == m.PINGREQ:
                    self.pings += 1
                    if self.answer_ping:
                        w.write(bytes((m.PINGRESP, 0)))
                elif kind in (m.PUBACK, m.PUBCOMP):
                    pass
                elif kind == m.PUBREC:
                    w.write(m.build_ack(m.PUBREL, struct.unpack(">H", body[:2])[0]))
                elif kind == m.DISCONNECT:
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, m.MqttError):
            pass
        finally:
            if w in self.writers:
                self.writers.remove(w)
            w.close()
