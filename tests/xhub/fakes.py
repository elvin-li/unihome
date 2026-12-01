"""Loopback fakes: an MQTT 3.1.1 broker, an xiaomihub emulator and its HTTP panel.

Topic and payload shapes replicate what xiaomihub's lib/ha_mqtt.py emits and
accepts (written from reading it, not imported from it).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from typing import Any
from collections.abc import Callable

from aiohttp import web

from unihome.transports.xiaomihub.mqtt import (
    enc_str, enc_varlen, read_packet, topic_matches,
)


def nid_of(did: str) -> str:
    return "xh_" + hashlib.sha1(did.encode()).hexdigest()[:10]


class FakeBroker:
    def __init__(self, *, user: str = "", password: str = "") -> None:
        self.user, self.password = user, password
        self.retained: dict[str, bytes] = {}
        self.published: list[tuple[str, bytes, bool]] = []
        self.hooks: list[Callable[[str, bytes], None]] = []
        self.sessions: list[_Sess] = []
        self.client_ids: list[str] = []
        self.port = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self, port: int = 0) -> FakeBroker:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        for s in list(self.sessions):
            s.w.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    async def drop_clients(self) -> None:
        for s in list(self.sessions):
            s.w.close()

    def inject(self, topic: str, payload: bytes | str | dict, retain: bool = False) -> None:
        if isinstance(payload, dict):
            payload = json.dumps(payload, separators=(",", ":")).encode()
        elif isinstance(payload, str):
            payload = payload.encode()
        if retain:
            if payload:
                self.retained[topic] = payload
            else:
                self.retained.pop(topic, None)
        for s in list(self.sessions):
            s.deliver(topic, payload, False)

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        sess = _Sess(r, w)
        try:
            ptype, _, body = await read_packet(r)
            assert ptype == 1
            flags = body[7]
            pos = 10
            cid_len = struct.unpack_from(">H", body, pos)[0]
            self.client_ids.append(body[pos + 2:pos + 2 + cid_len].decode())
            pos += 2 + cid_len
            user = pw = ""
            if flags & 0x80:
                ul = struct.unpack_from(">H", body, pos)[0]
                user = body[pos + 2:pos + 2 + ul].decode()
                pos += 2 + ul
            if flags & 0x40:
                pl = struct.unpack_from(">H", body, pos)[0]
                pw = body[pos + 2:pos + 2 + pl].decode()
            if self.user and (user, pw) != (self.user, self.password):
                w.write(b"\x20\x02\x00\x04")
                await w.drain()
                w.close()
                return
            w.write(b"\x20\x02\x00\x00")
            self.sessions.append(sess)
            while True:
                ptype, pflags, body = await read_packet(r)
                if ptype == 8:  # SUBSCRIBE
                    pid = body[:2]
                    pos, codes = 2, b""
                    new = []
                    while pos < len(body):
                        n = struct.unpack_from(">H", body, pos)[0]
                        new.append(body[pos + 2:pos + 2 + n].decode())
                        pos += 3 + n
                        codes += b"\x00"
                    sess.subs.extend(new)
                    w.write(b"\x90" + enc_varlen(2 + len(codes)) + pid + codes)
                    for t, p in list(self.retained.items()):
                        if any(topic_matches(f, t) for f in new):
                            sess.deliver(t, p, True)
                elif ptype == 3:  # PUBLISH
                    n = struct.unpack_from(">H", body)[0]
                    topic = body[2:2 + n].decode()
                    payload = body[2 + n:]
                    retain = bool(pflags & 1)
                    self.published.append((topic, payload, retain))
                    if retain:
                        if payload:
                            self.retained[topic] = payload
                        else:
                            self.retained.pop(topic, None)
                    for s in list(self.sessions):
                        s.deliver(topic, payload, False)
                    for h in self.hooks:
                        h(topic, payload)
                elif ptype == 12:
                    w.write(b"\xd0\x00")
                elif ptype == 14:
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if sess in self.sessions:
                self.sessions.remove(sess)
            w.close()


class _Sess:
    def __init__(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.r, self.w, self.subs = r, w, []

    def deliver(self, topic: str, payload: bytes, retain: bool) -> None:
        if any(topic_matches(f, topic) for f in self.subs):
            body = enc_str(topic) + payload
            self.w.write(bytes([0x31 if retain else 0x30]) + enc_varlen(len(body)) + body)


class FakeHub:
    """Behaves like xiaomihub's HaMqttBridge as seen from the broker."""

    def __init__(self, broker: FakeBroker, prefix: str = "xiaomihub", disc: str = "homeassistant",
                 *, echo: bool = True) -> None:
        self.b, self.prefix, self.disc, self.echo = broker, prefix, disc, echo
        self.node_to_did: dict[str, str] = {}
        self.commands: list[dict[str, Any]] = []
        broker.hooks.append(self._on_publish)

    def availability(self, online: bool = True) -> None:
        self.b.inject(f"{self.prefix}/bridge/availability", "online" if online else "offline", retain=True)

    def _discover(self, did: str, pdid: int, key: str, comp: str, meta: dict | None = None,
                  cmd: bool = False) -> None:
        nid = nid_of(did)
        doc: dict[str, Any] = {
            "name": key.replace("_", " ").title(), "unique_id": f"{nid}_{key}",
            "state_topic": f"{self.prefix}/{nid}/state",
            "value_template": f"{{{{ value_json.{key} }}}}",
            "availability_topic": f"{self.prefix}/bridge/availability",
            "device": {"identifiers": [nid], "manufacturer": "Xiaomi",
                       "model": f"MIoT BLE/Mesh (PDID {pdid})" if pdid else "MIoT Subdevice",
                       "name": f"Xiaomi {pdid or nid[-4:]} ({nid[-4:]})", "via_device": "xiaomihub_bridge"},
        }
        if cmd:
            doc["command_topic"] = f"{self.prefix}/mesh/{nid}/set"
        doc.update(meta or {})
        self.b.inject(f"{self.disc}/{comp}/{nid}/{key}/config", doc, retain=True)

    def add_mesh_switch(self, did: str, pdid: int = 4101) -> str:
        nid = nid_of(did)
        self.node_to_did[nid] = did
        self._discover(did, pdid, "switch", "switch", {"payload_on": "ON", "payload_off": "OFF"}, cmd=True)
        self._discover(did, pdid, "s2_p1", "sensor")
        self._discover(did, pdid, "rssi", "sensor", {"device_class": "signal_strength"})
        return nid

    def add_ble_sensor(self, did: str, pdid: int = 2038) -> str:
        nid = nid_of(did)
        self.node_to_did[nid] = did
        self._discover(did, pdid, "temperature", "sensor",
                       {"device_class": "temperature", "unit_of_measurement": "°C"})
        self._discover(did, pdid, "rssi", "sensor", {"device_class": "signal_strength"})
        return nid

    def state(self, did: str, doc: dict) -> None:
        self.b.inject(f"{self.prefix}/{nid_of(did)}/state", doc)

    # --- command sink, mirrors _handle_incoming_publish / dispatch_mesh_command
    def _on_publish(self, topic: str, payload: bytes) -> None:
        pre = f"{self.prefix}/mesh/"
        if not (topic.startswith(pre) and topic.endswith("/set")):
            return
        node = topic[len(pre):-len("/set")]
        text = payload.decode().strip()
        if text in ("ON", "OFF", "on", "off", "true", "false", "1", "0"):
            obj: dict = {"node_id": node, "siid": 2, "piid": 1, "value": text.lower() in ("on", "true", "1")}
        else:
            obj = json.loads(text)
            obj.setdefault("node_id", node)
        did = str(obj.get("did") or "") or self.node_to_did.get(obj.get("node_id", ""), "")
        if not did:
            return
        self.commands.append(obj)
        if self.echo and obj.get("method", "set_properties") == "set_properties":
            doc = {"rssi": -50, f"s{obj['siid']}_p{obj['piid']}": obj["value"]}
            if (obj["siid"], obj["piid"]) == (2, 1):
                doc["switch"] = "ON" if obj["value"] else "OFF"
            self.state(did, doc)


class FakeHubHttp:
    def __init__(self, *, broker_port: int, bridge_enabled: bool = True, dids: tuple[str, ...] = (),
                 stok: str = "tok123", broker_host: str = "127.0.0.1") -> None:
        self.requests: list[tuple[str, str]] = []
        self.broker_port, self.bridge_enabled, self.dids = broker_port, bridge_enabled, dids
        self.stok, self.broker_host = stok, broker_host
        self.port = 0
        self._runner: web.AppRunner | None = None

    async def start(self) -> FakeHubHttp:
        app = web.Application()

        @web.middleware
        async def rec(req, handler):
            self.requests.append((req.method, req.path))
            return await handler(req)

        app.middlewares.append(rec)
        app.router.add_get("/api/ha-bridge", self._bridge)
        app.router.add_get("/cgi-bin/luci/api/misystem/topo_graph", self._topo)
        app.router.add_get("/cgi-bin/luci/;stok={tok}/api/misystem/devicelist", self._devlist)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _bridge(self, req):
        return web.json_response({
            "enabled": self.bridge_enabled, "host": self.broker_host, "port": self.broker_port, "tls": False,
            "username": "", "has_password": False, "discovery_prefix": "homeassistant",
            "topic_prefix": "xiaomihub",
            "status": {"connected": True, "published": 3, "commands_rx": 0, "entities_discovered": 2, "error": ""},
        })

    async def _topo(self, req):
        return web.json_response({"show": 1, "code": 0, "graph": {
            "name": "hub", "ip": "127.0.0.1", "did": "", "hardware": "RD08",
            "leafs": [{"did": d, "name": f"remote {d[-3:]}", "hardware": "KS1", "ip": "", "leafs": []}
                      for d in self.dids]}})

    async def _devlist(self, req):
        if req.match_info["tok"] != self.stok:
            return web.json_response({"code": 401, "msg": "Invalid token"})
        return web.json_response({"code": 0, "list": [
            {"did": d, "name": f"dev {d[-3:]}", "model": "lumi.test", "onip": "", "mac": "aa:bb"} for d in self.dids]})
