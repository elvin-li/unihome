"""Loopback fake miio device (127.0.0.1 only). Token below is an obvious fake."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from unihome.transports.miio_lan.protocol import (
    Codec,
    FrameError,
    build_hello_reply,
    decode_json,
    is_hello_probe,
)

FAKE_TOKEN = "00112233445566778899aabbccddeeff"


class FakeDevice(asyncio.DatagramProtocol):
    def __init__(self, *, did: int = 0x1234ABCD, stamp: int = 1000, token: str = FAKE_TOKEN,
                 legacy: bool = False) -> None:
        self.codec = Codec(token)
        self.hdr_did = did
        self.stamp = stamp
        self.legacy = legacy
        self.props: dict[tuple[int, int], Any] = {}
        self.legacy_props: dict[str, Any] = {}
        self.hellos = 0
        self.requests: list[dict] = []
        self.drop_next = 0            # silently drop this many data requests
        self.drop_hellos = 0
        self.silent = False           # drop everything
        self.delay = 0.0
        self.hold = False             # keep replies back until release(); no clock involved
        self.held: list[tuple[bytes, Any]] = []
        self.bad_checksums = 0
        self.udp: asyncio.DatagramTransport | None = None

    @classmethod
    async def create(cls, **kw) -> FakeDevice:
        loop = asyncio.get_running_loop()
        _, proto = await loop.create_datagram_endpoint(lambda: cls(**kw),
                                                       local_addr=("127.0.0.1", 0))
        return proto

    def connection_made(self, transport) -> None:
        self.udp = transport

    @property
    def port(self) -> int:
        return self.udp.get_extra_info("sockname")[1]

    def close(self) -> None:
        if self.udp:
            self.udp.close()

    def datagram_received(self, data: bytes, addr) -> None:
        if self.silent:
            return
        if is_hello_probe(data):
            self.hellos += 1
            if self.drop_hellos:
                self.drop_hellos -= 1
                return
            self.udp.sendto(build_hello_reply(self.hdr_did, self.stamp), addr)
            return
        try:
            did, stamp, plain = self.codec.unpack(data)
        except FrameError:
            self.bad_checksums += 1
            return
        assert did == self.hdr_did
        assert stamp > self.stamp
        req = json.loads(plain)
        self.requests.append(req)
        if self.drop_next:
            self.drop_next -= 1
            return
        reply = {"id": req["id"], **self.handle(req["method"], req["params"])}
        frame = self.codec.pack(self.hdr_did, self.stamp, json.dumps(reply).encode())
        if self.hold:
            self.held.append((frame, addr))
        elif self.delay:
            asyncio.get_running_loop().call_later(self.delay, self.udp.sendto, frame, addr)
        else:
            self.udp.sendto(frame, addr)

    def release(self, n: int | None = None) -> None:
        """Send the first ``n`` (default all) held replies."""
        out, self.held = (self.held, []) if n is None else (self.held[:n], self.held[n:])
        for frame, addr in out:
            self.udp.sendto(frame, addr)

    def handle(self, method: str, params: Any) -> dict:
        if method == "get_properties" and not self.legacy:
            out = []
            for p in params:
                k = (p["siid"], p["piid"])
                if k in self.props:
                    out.append({**p, "code": 0, "value": self.props[k]})
                else:
                    out.append({**p, "code": -4003})
            return {"result": out}
        if method == "set_properties" and not self.legacy:
            out = []
            for p in params:
                k = (p["siid"], p["piid"])
                if k in self.props:
                    self.props[k] = p["value"]
                    out.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0})
                else:
                    out.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"],
                                "code": -4003})
            return {"result": out}
        if method == "action" and not self.legacy:
            return {"result": {"code": 0, "out": [sum(params["in"])]}}
        if method == "get_prop":
            return {"result": [self.legacy_props.get(n) for n in params]}
        return {"error": {"code": -32601, "message": "Method not found."}}


__all__ = ["FakeDevice", "FAKE_TOKEN", "decode_json"]
