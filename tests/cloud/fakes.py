"""Loopback fakes: a Xiaomi-cloud-shaped aiohttp app and a tiny MQTT broker.

All credentials here are obviously fake test values.
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import json
import struct
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from unihome.net.mqtt import skip_props
from unihome.transports.cloud import rc4
from unihome.transports.cloud.mqtt_client import (
    CONNACK, CONNECT, DISCONNECT, PINGREQ, PINGRESP, PUBACK, PUBLISH, SUBACK, SUBSCRIBE,
    UNSUBACK, UNSUBSCRIBE, decode_publish, encode_publish, packet, read_packet, topic_matches,
)
from unihome.transports.cloud.regions import CloudEndpoints

FAKE_SSECURITY = base64.b64encode(b"fake-ssecurity-16").decode()
FAKE_SERVICE_TOKEN = "fake-service-token"
FAKE_USER = "fake-user@example.invalid"
FAKE_PASSWORD = "fake-password"
FAKE_CLIENT_ID = "1000000000000000001"
FAKE_REDIRECT = "http://127.0.0.1/cb"


def _xm(obj: dict) -> web.Response:
    return web.Response(text="&&&START&&&" + json.dumps(obj), content_type="text/plain")


class FakeCloud:
    def __init__(self) -> None:
        self.props: dict[tuple[str, int, int], Any] = {
            ("1001", 2, 1): True, ("1001", 2, 2): 50, ("blt.3.abc", 2, 1): 21.5,
        }
        self.devices = [
            {"did": "1001", "model": "yeelink.light.fake", "name": "Lamp", "token": "00112233445566778899aabbccddeeff",
             "localip": "10.0.0.5", "mac": "AA:BB:CC:DD:EE:01", "isOnline": True, "spec_type": "urn:miot-spec-v2:device:light:0000A001:fake:1"},
            {"did": "blt.3.abc", "model": "miaomiaoce.sensor_ht.fake", "name": "Thermo", "isOnline": False, "parent_id": ""},
            {"did": "1002", "model": "lumi.gateway.fake", "name": "Hub", "token": "ffeeddccbbaa99887766554433221100", "isOnline": True},
        ]
        self.homes = {"homelist": [{"id": "h1", "name": "Home", "uid": "424242",
                                    "roomlist": [{"id": "r1", "name": "Living", "dids": ["1001", "blt.3.abc"]}],
                                    "dids": ["1002"]}]}
        self.bindkeys = {"blt.3.abc": "00000000000000000000000000000fff"}
        self.scenes: list[dict] = []
        self.ran_scenes: list[dict] = []
        self.access_token = "fake-access-1"
        self.refresh_token = "fake-refresh-1"
        self.expires_in = 3600
        self.reject_bearer_once = False
        self.token_calls: list[dict] = []
        self.api_calls: list[str] = []
        self.legacy_reject_once = False
        self.need_2fa = False
        self.qr_scanned = asyncio.Event()
        self.page_size = 2
        ca_key = ec.generate_private_key(ec.SECP256R1())
        self.ca_key = ca_key
        self.ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake test CA")])
        self.signed_cns: list[str] = []
        self.server: TestServer | None = None

    # ---------- app ----------
    def app(self) -> web.Application:
        a = web.Application()
        r = a.router
        r.add_get("/pass/serviceLogin", self.service_login)
        r.add_post("/pass/serviceLoginAuth2", self.login_auth2)
        r.add_get("/sts", self.sts)
        r.add_get("/longPolling/loginUrl", self.qr_url)
        r.add_get("/lp", self.qr_lp)
        r.add_get("/app/v2/ha/oauth/get_token", self.get_token)
        r.add_post("/app/{path:.*}", self.oauth_api)
        r.add_post("/legacy/app/{path:.*}", self.legacy_api)
        return a

    async def start(self) -> FakeCloud:
        self.server = TestServer(self.app(), host="127.0.0.1")
        await self.server.start_server()
        return self

    async def close(self) -> None:
        if self.server:
            await self.server.close()

    @property
    def base(self) -> str:
        assert self.server
        return str(self.server.make_url("")).rstrip("/")

    def endpoints(self, region: str = "cn") -> CloudEndpoints:
        return CloudEndpoints.for_region(region).with_overrides(
            account_base=self.base, oauth_api_base=self.base + "/app",
            legacy_api_base=self.base + "/legacy/app", mqtt_host="127.0.0.1", mqtt_tls=False)

    # ---------- account login ----------
    async def service_login(self, req: web.Request) -> web.Response:
        return _xm({"_sign": "fake-sign", "code": 70016})

    async def login_auth2(self, req: web.Request) -> web.Response:
        f = await req.post()
        if self.need_2fa:
            return _xm({"code": 0, "notificationUrl": "/fake/verify"})
        import hashlib
        if f.get("user") != FAKE_USER or f.get("hash") != hashlib.md5(FAKE_PASSWORD.encode()).hexdigest().upper() \
                or f.get("_sign") != "fake-sign":
            return _xm({"code": 70016, "desc": "bad"})
        return _xm({"code": 0, "userId": 424242, "cUserId": "fake-c", "ssecurity": FAKE_SSECURITY,
                    "location": self.base + "/sts?fake=1"})

    async def sts(self, req: web.Request) -> web.Response:
        resp = web.Response(text="ok")
        resp.set_cookie("serviceToken", FAKE_SERVICE_TOKEN)
        return resp

    async def qr_url(self, req: web.Request) -> web.Response:
        assert req.query.get("sid") == "xiaomiio"
        return _xm({"code": 0, "qr": self.base + "/qr.png", "loginUrl": "https://example.invalid/qr",
                    "lp": self.base + "/lp"})

    async def qr_lp(self, req: web.Request) -> web.Response:
        try:
            await asyncio.wait_for(self.qr_scanned.wait(), 0.3)
        except TimeoutError:
            return _xm({"code": 1})  # "not scanned yet"
        return _xm({"code": 0, "userId": 424242, "ssecurity": FAKE_SSECURITY,
                    "location": self.base + "/sts?qr=1"})

    # ---------- oauth ----------
    async def get_token(self, req: web.Request) -> web.Response:
        data = json.loads(req.query["data"])
        self.token_calls.append(data)
        if str(data.get("client_id")) != FAKE_CLIENT_ID:
            return web.json_response({"code": -1})
        if "code" in data:
            if data["code"] != "fake-code":
                return web.json_response({"code": 96013, "message": "bad code"})
        elif data.get("refresh_token") != self.refresh_token:
            return web.json_response({"code": 96014})
        n = len(self.token_calls)
        self.access_token = f"fake-access-{n + 1}"
        self.refresh_token = f"fake-refresh-{n + 1}"
        return web.json_response({"code": 0, "result": {
            "access_token": self.access_token, "refresh_token": self.refresh_token,
            "expires_in": self.expires_in}})

    async def oauth_api(self, req: web.Request) -> web.Response:
        if req.headers.get("Authorization") != f"Bearer{self.access_token}" or self.reject_bearer_once:
            self.reject_bearer_once = False
            return web.Response(status=401)
        assert req.headers.get("X-Client-AppId") == FAKE_CLIENT_ID
        path = "/" + req.match_info["path"]
        self.api_calls.append(path)
        payload = await req.json()
        if path == "/v2/home/device_list_page":
            start = payload.get("start_did")
            devs = self.devices
            if payload.get("dids"):
                wanted = set(payload["dids"])
                devs = [d for d in devs if d["did"] in wanted]
            i = 0 if not start else next(n for n, d in enumerate(devs) if d["did"] == start)
            page = devs[i:i + self.page_size]
            more = i + self.page_size < len(devs)
            return web.json_response({"code": 0, "result": {
                "list": [{k: v for k, v in d.items() if k != "token"} | {"token": d.get("token", "")}
                         for d in page],
                "has_more": more, "next_start_did": devs[i + self.page_size]["did"] if more else ""}})
        if path == "/v2/ha/oauth/get_central_crt":
            return web.json_response({"code": 0, "result": {"cert": self._sign(payload["csr"])}})
        return web.json_response(self._miot(path.removeprefix("/v2"), payload))

    def _sign(self, csr_b64: str) -> str:
        csr = x509.load_pem_x509_csr(base64.b64decode(csr_b64))
        assert csr.is_signature_valid
        cn = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        self.signed_cns.append(cn)
        now = datetime.datetime.now(datetime.UTC)
        cert = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(self.ca_name)
                .public_key(csr.public_key()).serial_number(1)
                .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
                .sign(self.ca_key, hashes.SHA256()))
        return cert.public_bytes(serialization.Encoding.PEM).decode()

    def _miot(self, path: str, payload: dict) -> dict:
        if path == "/miotspec/prop/get":
            res = []
            for p in payload["params"]:
                k = (p["did"], p["siid"], p["piid"])
                if k in self.props:
                    res.append({**p, "value": self.props[k], "code": 0})
                elif p["did"] == "1003":
                    continue  # omitted from the reply
                else:
                    res.append({**p, "code": -704030013})
            return {"code": 0, "result": res}
        if path == "/miotspec/prop/set":
            res = []
            for p in payload["params"]:
                k = (p["did"], p["siid"], p["piid"])
                if k in self.props:
                    self.props[k] = p["value"]
                    res.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0})
                else:
                    res.append({"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": -704030013})
            return {"code": 0, "result": res}
        if path == "/miotspec/action":
            p = payload["params"]
            if p["did"] == "bad":
                return {"code": -8, "message": "fake failure"}
            return {"code": 0, "result": {"did": p["did"], "code": 0, "out": list(p["in"])}}
        if path == "/home/device_list":
            return {"code": 0, "result": {"list": self.devices}}
        if path in ("/homeroom/gethome", "/v2/homeroom/gethome"):
            return {"code": 0, "result": self.homes}
        if path in ("/device/blt_get_beaconkey", "/v2/device/blt_get_beaconkey"):
            key = self.bindkeys.get(payload["did"])
            return {"code": 0, "result": {"beaconkey": key} if key else {}}
        if path in ("/appgateway/miot/appsceneservice/AppSceneService/GetSceneList", "/scene/list"):
            hid = payload.get("home_id")
            rows = [s for s in self.scenes if not hid or str(s.get("home_id") or "") in ("", str(hid))]
            return {"code": 0, "result": {"scene_info_list": rows}}
        if path == "/appgateway/miot/appsceneservice/AppSceneService/RunScene":
            self.ran_scenes.append(dict(payload))
            return {"code": 0, "result": {"ok": True}}
        return {"code": -1, "message": "unknown path " + path}

    # ---------- legacy (RC4) ----------
    async def legacy_api(self, req: web.Request) -> web.Response:
        if req.cookies.get("serviceToken") != FAKE_SERVICE_TOKEN or self.legacy_reject_once:
            self.legacy_reject_once = False
            return web.Response(status=401)
        path = "/" + req.match_info["path"]
        self.api_calls.append(path)
        form = dict(await req.post())
        nonce, sec, sig = form.pop("_nonce"), form.pop("ssecurity"), form.pop("signature")
        assert sec == FAKE_SSECURITY
        sn = rc4.sign_nonce(sec, nonce)
        assert rc4.signature("POST", path, sn, form) == sig, "bad outer signature"
        clear = {k: rc4.decrypt(sn, v).decode() for k, v in form.items()}
        h = clear.pop("rc4_hash__")
        assert rc4.signature("POST", path, sn, clear) == h, "bad inner signature"
        body = self._miot(path, json.loads(clear["data"]))
        return web.Response(text=rc4.encrypt(sn, json.dumps(body)))


# ======================================================================== MQTT
class FakeBroker:
    def __init__(self, *, username: str | None = None, password: str | None = None) -> None:
        self.username, self.password = username, password
        self.server: asyncio.base_events.Server | None = None
        self.port = 0
        self.clients: list[dict] = []
        self.connects: list[dict] = []
        self.received: list[tuple[str, bytes, int, bool]] = []
        self.ignore_ping = False
        self.drop_puback_once = False
        self.pings = 0

    async def start(self) -> FakeBroker:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def close(self) -> None:
        self.drop_all()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def drop_all(self) -> None:
        for c in list(self.clients):
            c["w"].transport.abort()
        self.clients.clear()

    async def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        for c in list(self.clients):
            for f, _q in c["subs"].items():
                if topic_matches(f, topic):
                    c["pid"] += 1
                    c["w"].write(encode_publish(
                        topic, payload, qos, False, c["pid"] if qos else None, version=c.get("level", 4),
                    ))
                    await c["w"].drain()
                    break

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        c = {"w": w, "subs": {}, "pid": 0, "acks": [], "level": 4}
        try:
            ptype, _, body = await read_packet(r)
            assert ptype == CONNECT
            info = self._parse_connect(body)
            level = info["level"]
            assert level in (4, 5)
            c["level"] = level
            self.connects.append(info)
            if self.username is not None and (info.get("username") != self.username
                                              or info.get("password") != self.password):
                w.write(packet(CONNACK, 0, b"\x00\x86\x00" if level == 5 else b"\x00\x04"))
                await w.drain()
                w.close()
                return
            w.write(packet(CONNACK, 0, b"\x00\x00\x00" if level == 5 else b"\x00\x00"))
            self.clients.append(c)
            while True:
                ptype, flags, body = await read_packet(r)
                if ptype == SUBSCRIBE:
                    pid = body[:2]
                    pos = skip_props(body, 2) if level == 5 else 2
                    codes = []
                    while pos < len(body):
                        (tl,) = struct.unpack_from("!H", body, pos)
                        t = body[pos + 2:pos + 2 + tl].decode()
                        q = body[pos + 2 + tl] & 0x03
                        pos += 3 + tl
                        c["subs"][t] = q
                        codes.append(q)
                    w.write(packet(SUBACK, 0, pid + (b"\x00" if level == 5 else b"") + bytes(codes)))
                elif ptype == UNSUBSCRIBE:
                    pos = skip_props(body, 2) if level == 5 else 2
                    n_topics = 0
                    while pos < len(body):
                        (tl,) = struct.unpack_from("!H", body, pos)
                        c["subs"].pop(body[pos + 2:pos + 2 + tl].decode(), None)
                        pos += 2 + tl
                        n_topics += 1
                    w.write(packet(UNSUBACK, 0, body[:2] + (b"\x00" + b"\x00" * n_topics if level == 5 else b"")))
                elif ptype == PUBLISH:
                    topic, payload, qos, retain, dup, pid = decode_publish(flags, body, version=level)
                    self.received.append((topic, payload, qos, dup))
                    if qos == 1:
                        if self.drop_puback_once:
                            self.drop_puback_once = False
                            w.transport.abort()
                            return
                        w.write(packet(PUBACK, 0, struct.pack("!H", pid)))
                    await self.publish(topic, payload, 0)
                elif ptype == PUBACK:
                    c["acks"].append(struct.unpack("!H", body[:2])[0])
                elif ptype == PINGREQ:
                    self.pings += 1
                    if not self.ignore_ping:
                        w.write(packet(PINGRESP, 0, b""))
                elif ptype == DISCONNECT:
                    return
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if c in self.clients:
                self.clients.remove(c)
            w.close()

    @staticmethod
    def _parse_connect(body: bytes) -> dict:
        (pl,) = struct.unpack_from("!H", body, 0)
        pos = 2 + pl
        level, flags = body[pos], body[pos + 1]
        (ka,) = struct.unpack_from("!H", body, pos + 2)
        pos += 4
        if level == 5:
            pos = skip_props(body, pos)

        def s() -> str:
            nonlocal pos
            (n,) = struct.unpack_from("!H", body, pos)
            v = body[pos + 2:pos + 2 + n].decode()
            pos += 2 + n
            return v
        info = {"level": level, "keepalive": ka, "client_id": s(), "clean": bool(flags & 2)}
        if flags & 0x80:
            info["username"] = s()
        if flags & 0x40:
            info["password"] = s()
        return info
