"""Loopback miio device that supports LAN subscription push (127.0.0.1 only, fake token)."""
from __future__ import annotations

import json

from tests.miio.fake_device import FAKE_TOKEN, FakeDevice
from unihome.transports.miio_lan import push as PU


class PushDevice(FakeDevice):
    def __init__(self, *, wildcard: bool = True, **kw) -> None:
        super().__init__(**kw)
        self.wildcard = wildcard
        self.sub_ts = 0
        self.sub_state = 0           # 0 = nobody subscribed
        self.subscriber: tuple | None = None
        self.subs: list[dict] = []
        self.acks: list[int] = []
        self.probes = 0
        self.mute_probes = False
        self._up_id = 5000

    def datagram_received(self, data: bytes, addr) -> None:
        if self.silent:
            return
        if PU.is_probe(data):
            self.probes += 1
            if self.mute_probes:
                return
            st = PU.SubStatus(self.sub_ts, self.sub_state, self.wildcard)
            self.udp.sendto(PU.build_probe_reply(self.hdr_did, self.stamp, st), addr)
            return
        try:
            _did, _stamp, plain = self.codec.unpack(data)
        except Exception:
            self.bad_checksums += 1
            return
        req = json.loads(plain)
        if "result" in req and "method" not in req:      # ack of an uplink
            self.acks.append(req["id"])
            return
        self.requests.append(req)
        if req["method"] == PU.M_SUB:
            self.subs.append(req["params"])
            self.sub_ts, self.sub_state, self.subscriber = req["params"]["update_ts"], 2, addr
            reply = {"id": req["id"], "result": {"code": 0}}
        else:
            reply = {"id": req["id"], **self.handle(req["method"], req["params"])}
        self.udp.sendto(self.codec.pack(self.hdr_did, self.stamp, json.dumps(reply).encode()), addr)

    def uplink(self, method: str, params, msg_id: int | None = None) -> int:
        assert self.subscriber is not None, "nobody subscribed"
        if msg_id is None:
            self._up_id += 1
            msg_id = self._up_id
        body = json.dumps({"id": msg_id, "method": method, "params": params}).encode()
        self.udp.sendto(self.codec.pack(self.hdr_did, self.stamp, body), self.subscriber)
        return msg_id

    def reboot(self) -> None:
        """Forget the subscription (what a power cycle does)."""
        self.sub_ts, self.sub_state, self.subscriber = 0, 0, None


__all__ = ["PushDevice", "FAKE_TOKEN"]
