"""Loopback fakes: test PKI (generated in-process) and a fake central hub TLS MQTT broker."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
import struct
import tempfile
import os
import shutil

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from unihome.transports.central_mips import mqtt as M
from unihome.transports.central_mips import protocol as P
from unihome.transports.central_mips.certs import CertBundle


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _pem_key(k) -> bytes:
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())


class Pki:
    """A fake home CA with one hub cert and one client cert. Values are test-only."""

    def __init__(self, hub_cn: str = "mips.1000001.aaaa.1", client_cn: str = "mips.1000001.bbbb.2") -> None:
        now = dt.datetime.now(dt.timezone.utc)
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        self.ca_cert = (x509.CertificateBuilder().subject_name(_name("Fake Test CA"))
                        .issuer_name(_name("Fake Test CA")).public_key(self.ca_key.public_key())
                        .serial_number(x509.random_serial_number())
                        .not_valid_before(now - dt.timedelta(days=1))
                        .not_valid_after(now + dt.timedelta(days=30))
                        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                        .sign(self.ca_key, hashes.SHA256()))
        self.hub_key, self.hub_cert = self.issue(hub_cn)
        self.client_key, self.client_cert = self.issue(client_cn)

    def issue(self, cn: str, ca_key=None, ca_cert=None):
        ca_key = ca_key or self.ca_key
        ca_cert = ca_cert or self.ca_cert
        now = dt.datetime.now(dt.timezone.utc)
        key = ec.generate_private_key(ec.SECP256R1())
        cert = (x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(ca_cert.subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=30))
                .sign(ca_key, hashes.SHA256()))
        return key, cert

    @property
    def ca_pem(self) -> bytes:
        return self.ca_cert.public_bytes(serialization.Encoding.PEM)

    def client_bundle(self, client_id: str = "900000001") -> CertBundle:
        return CertBundle(self.ca_pem, self.client_cert.public_bytes(serialization.Encoding.PEM),
                          _pem_key(self.client_key), client_id=client_id)

    def server_context(self, hub_key=None, hub_cert=None) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=self.ca_pem.decode())
        tmp = tempfile.mkdtemp()
        try:
            c, k = os.path.join(tmp, "c"), os.path.join(tmp, "k")
            with open(c, "wb") as f:
                f.write((hub_cert or self.hub_cert).public_bytes(serialization.Encoding.PEM))
            with open(k, "wb") as f:
                f.write(_pem_key(hub_key or self.hub_key))
            ctx.load_cert_chain(c, k)
        finally:
            shutil.rmtree(tmp)
        return ctx


class FakeHub:
    """Speaks the hub's MQTT 5 + MIPS frame protocol on 127.0.0.1 (fixture values only).

    Mirrors the real hub's routing: requests on `master/<method>`, replies on the
    frame's ret_topic, pushes on `<cid>/appMsg/...` only after the client has
    subscribed the matching `master/appMsg/notify/iot/<did>/...` filter.
    """

    def __init__(self, ssl_ctx: ssl.SSLContext, devices: dict | None = None) -> None:
        self.ssl_ctx = ssl_ctx
        self.devices = devices if devices is not None else {
            "1001": {"name": "Lamp", "model": "yeelink.light.fake", "urn": "urn:fake:light:1", "online": True,
                     "specV2Access": True, "pushAvailable": True},
            "1002": {"name": "Plug", "model": "cuco.plug.fake", "urn": "urn:fake:plug:1", "online": False,
                     "specV2Access": True, "pushAvailable": True},
        }
        self.props: dict[tuple[str, int, int], object] = {("1001", 2, 1): True, ("1001", 2, 2): 50}
        self.scenes = [{"id": "s1", "name": "Movie"}]
        self.server: asyncio.base_events.Server | None = None
        self.port = 0
        self.clients: list[asyncio.StreamWriter] = []
        self.subs: dict[asyncio.StreamWriter, list[str]] = {}
        self.cid: dict[asyncio.StreamWriter, str] = {}
        self.client_ids: list[str] = []
        self.versions: list[int] = []
        self.keepalives: list[int] = []
        self.pub_qos: list[int] = []
        self.requests: list[tuple[str, dict]] = []
        self.frames: list = []
        self.mute: set[str] = set()   # methods that never get a reply
        self.delay = 0.0
        self.connects = 0
        self._pid = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._conn, "127.0.0.1", self.port, ssl=self.ssl_ctx)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        await self.kick()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def kick(self) -> None:
        for w in list(self.clients):
            w.close()
        self.clients.clear()
        await asyncio.sleep(0.05)

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.clients.append(w)
        self.subs[w] = []
        try:
            while True:
                hdr, body = await M.read_packet(r)
                kind = hdr & 0xF0
                if kind == M.CONNECT:
                    plen = struct.unpack(">H", body[:2])[0]
                    off = 2 + plen
                    version = body[off]
                    self.versions.append(version)
                    self.keepalives.append(struct.unpack(">H", body[off + 2:off + 4])[0])
                    off += 4
                    if version == 5:
                        off = M.skip_props(body, off)
                    clen = struct.unpack(">H", body[off:off + 2])[0]
                    cid = body[off + 2:off + 2 + clen].decode()
                    self.client_ids.append(cid)
                    self.cid[w] = cid
                    self.connects += 1
                    w.write(M.packet(M.CONNACK, b"\x00\x00\x00"))
                elif kind == M.SUBSCRIBE:
                    pid = body[:2]
                    i, granted = M.skip_props(body, 2), b""
                    while i < len(body):
                        ln = struct.unpack(">H", body[i:i + 2])[0]
                        self.subs[w].append(body[i + 2:i + 2 + ln].decode())
                        granted += bytes((body[i + 2 + ln] & 0x03,))
                        i += 3 + ln
                    w.write(M.packet(M.SUBACK, pid + b"\x00" + granted))
                elif kind == M.UNSUBSCRIBE:
                    pid = body[:2]
                    i, codes = M.skip_props(body, 2), b""
                    while i < len(body):
                        ln = struct.unpack(">H", body[i:i + 2])[0]
                        f = body[i + 2:i + 2 + ln].decode()
                        if f in self.subs[w]:
                            self.subs[w].remove(f)
                        codes += b"\x00"
                        i += 2 + ln
                    w.write(M.packet(M.UNSUBACK, pid + b"\x00" + codes))
                elif kind == M.PUBLISH:
                    topic, qos, pid, payload = M.parse_publish(hdr, body, 5)
                    self.pub_qos.append(qos)
                    if qos == 1:
                        w.write(M.build_ack(M.PUBACK, pid))
                    elif qos == 2:
                        w.write(M.build_ack(M.PUBREC, pid))
                    asyncio.get_running_loop().create_task(self._handle(w, topic, payload))
                elif kind == M.PUBREL:
                    w.write(M.build_ack(M.PUBCOMP, struct.unpack(">H", body[:2])[0]))
                elif kind in (M.PUBREC, M.PUBCOMP, M.PUBACK):
                    if kind == M.PUBREC:
                        w.write(M.build_ack(M.PUBREL, struct.unpack(">H", body[:2])[0]))
                elif kind == M.PINGREQ:
                    w.write(bytes((M.PINGRESP, 0)))
                elif kind == M.DISCONNECT:
                    break
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError, OSError):
            pass
        finally:
            if w in self.clients:
                self.clients.remove(w)
            w.close()

    async def _send(self, w: asyncio.StreamWriter, topic: str, data: bytes, qos: int = 2) -> None:
        if not any(M.topic_matches(f, topic) for f in self.subs.get(w, [])):
            return
        self._pid = self._pid % 0xFFFF + 1
        try:
            w.write(M.build_publish(topic, data, qos=qos, packet_id=self._pid if qos else 0, version=5))
            await w.drain()
        except (ConnectionError, OSError):
            pass

    @staticmethod
    def frame(obj, mid: int = 0) -> bytes:
        text = obj if isinstance(obj, str) else json.dumps(obj)
        return P.pack_frame(mid, text, sender=None)

    async def push(self, topic: str, obj) -> None:
        """Raw push: `topic` as given, obj wrapped in a frame unless it is bytes."""
        data = obj if isinstance(obj, bytes) else self.frame(obj)
        for w in list(self.clients):
            await self._send(w, topic, data)

    async def notify(self, did: str, kind: str, ids: str, obj) -> None:
        """Push like the hub: only to clients that enabled this device's push."""
        for w in list(self.clients):
            if any(M.topic_matches(f, f"master/appMsg/notify/iot/{did}/{kind}/{ids}") for f in self.subs[w]):
                await self._send(w, f"{self.cid[w]}/appMsg/notify/iot/{did}/{kind}/{ids}", self.frame(obj))

    async def devlist_change(self, dids: list[str]) -> None:
        for w in list(self.clients):
            if "master/appMsg/devListChange" in self.subs[w]:
                await self._send(w, f"{self.cid[w]}/appMsg/devListChange", self.frame({"devList": dids}))

    async def _handle(self, w, topic: str, raw: bytes) -> None:
        if not topic.startswith("master/"):
            return
        method = topic[len("master/"):]
        fr = P.unpack_frame(raw)
        self.frames.append(fr)
        inner = json.loads(fr.payload)
        self.requests.append((method, inner))
        if method in self.mute:
            return
        if self.delay:
            await asyncio.sleep(self.delay)
        res = self._answer(method, inner)
        await self._send(w, fr.ret_topic, self.frame(res, fr.mid))

    def _answer(self, method: str, p: dict):
        if method == "proxy/getDevList":
            devs = self.devices
            want = (p.get("filter") or {}).get("did")
            if want is not None:
                devs = {k: v for k, v in devs.items() if k in want}
            return {"devList": {k: {f: v[f] for f in p.get("info", v) if f in v} for k, v in devs.items()}}
        if method == "proxy/get":
            k = (p["did"], p["siid"], p["piid"])
            return {"did": k[0], "siid": k[1], "piid": k[2], "value": self.props[k]} if k in self.props \
                else {"error": {"code": -704030013, "message": "no prop"}}
        if method == "proxy/rpcReq":
            rpc = p["rpc"]
            if rpc["method"] == "set_properties":
                [it] = rpc["params"]
                k = (it["did"], it["siid"], it["piid"])
                if k in self.props:
                    self.props[k] = it["value"]
                    return {"result": [{"did": it["did"], "code": 0}]}
                return {"result": [{"did": it["did"], "code": -704030013}]}
            a = rpc["params"]
            return {"result": {"code": 0, "out": [a["aiid"], *a["in"]]}}
        if method == "proxy/getMijiaActionGroupList":
            return {"result": self.scenes}
        if method == "proxy/execMijiaActionGroup":
            return {"result": {"code": 0}} if any(s["id"] == p["id"] for s in self.scenes) \
                else {"error": {"code": -1, "message": "no scene"}}
        return {"error": {"code": -1, "message": "unknown"}}
