"""Reference xiaomihub link server (test side). Spec: docs/link-protocol.md.

It is what the real xiaomihub side will implement later. It keeps an in-memory
device model: SET updates the value, answers with the per-prop code and pushes
PROPS to every subscriber. Tests drive pushes through ``inject_*``.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import socket
from typing import Any

from unihome.transports.xiaomihub.link import codec as C
from unihome.transports.xiaomihub.link.client import NONCE_LEN, client_proof, server_proof

ERR_NOT_FOUND = -4004
ERR_READONLY = -4003


class RefDevice:
    def __init__(self, did: str, model: str, name: str = "", protocol: str = "mesh",
                 writable: bool = True) -> None:
        self.did, self.model, self.name, self.protocol, self.writable = did, model, name, protocol, writable
        self.online = True
        self.props: dict[tuple[int, int], Any] = {}


class RefLinkServer:
    def __init__(self, *, key: str = "", require_auth_on_unix: bool = False, name: str = "ref-xiaomihub",
                 set_delay: float = 0.0) -> None:
        self.key = key.encode()
        self.require_auth_on_unix = require_auth_on_unix
        self.name = name
        self.set_delay = set_delay
        self.devices: dict[str, RefDevice] = {}
        self.bridge_online = True
        self.requests: list[tuple[int, Any]] = []
        self.sessions: list[_Sess] = []
        self.accepts = 0
        self.unix_path = ""
        self.port = 0
        self._servers: list[asyncio.AbstractServer] = []

    # ---- model --------------------------------------------------------
    def add(self, did: str, model: str = "xiaomi.test.v1", **kw: Any) -> RefDevice:
        d = self.devices[did] = RefDevice(did, model, **kw)
        return d

    def _refs(self) -> dict[str, int]:
        return {did: i for i, did in enumerate(self.devices)}

    def _dev_recs(self) -> list[list[Any]]:
        return [[i, d.did, d.model, d.name, d.protocol, d.online, {"writable": d.writable}]
                for i, d in enumerate(self.devices.values())]

    # ---- lifecycle -------------------------------------------------------
    async def start_unix(self, path: str) -> "RefLinkServer":
        os.makedirs(os.path.dirname(path), exist_ok=True)
        srv = await asyncio.start_unix_server(lambda r, w: self._conn(r, w, unix=True), path)
        self._servers.append(srv)
        self.unix_path = path
        return self

    async def start_tcp(self, port: int = 0) -> "RefLinkServer":
        srv = await asyncio.start_server(lambda r, w: self._conn(r, w, unix=False), "127.0.0.1", port)
        self._servers.append(srv)
        self.port = srv.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        await self.drop_clients()
        for s in self._servers:
            s.close()
            await s.wait_closed()
        self._servers.clear()
        if self.unix_path:
            try:
                os.unlink(self.unix_path)
            except OSError:
                pass

    async def drop_clients(self) -> None:
        for s in list(self.sessions):
            s.w.close()
        await asyncio.sleep(0)

    # ---- pushes ---------------------------------------------------------
    def _broadcast(self, ftype: int, body: Any) -> None:
        frame = C.encode_frame(ftype, 0, body)
        for s in list(self.sessions):
            if s.subscribed:
                s.w.write(frame)

    def inject_props(self, did: str, values: dict[tuple[int, int], Any]) -> None:
        d = self.devices[did]
        d.props.update(values)
        ref = self._refs()[did]
        self._broadcast(C.PROPS, [[ref, s, p, v] for (s, p), v in values.items()])

    def inject_event(self, did: str, siid: int, eiid: int, args: list | None = None) -> None:
        self._broadcast(C.EVENT, [self._refs()[did], siid, eiid, args or []])

    def inject_avail(self, did: str, online: bool) -> None:
        self.devices[did].online = online
        self._broadcast(C.AVAIL, [[self._refs()[did], online]])

    def inject_bridge(self, online: bool) -> None:
        self.bridge_online = online
        self._broadcast(C.BRIDGE, [online])

    def inject_devices(self) -> None:
        self._broadcast(C.DEVICES, self._dev_recs())

    # ---- connection -----------------------------------------------------
    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter, *, unix: bool) -> None:
        self.accepts += 1
        sock = w.get_extra_info("socket")
        if sock is not None and not unix:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sess = _Sess(w)
        try:
            if not await self._handshake(r, w, unix):
                return
            self.sessions.append(sess)
            while True:
                ftype, seq, body = await C.read_frame(r)
                self.requests.append((ftype, body))
                if ftype == C.BYE:
                    return
                await self._handle(sess, ftype, seq, body)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, C.CodecError):
            pass
        finally:
            if sess in self.sessions:
                self.sessions.remove(sess)
            w.close()

    async def _handshake(self, r, w, unix: bool) -> bool:
        ftype, _, body = await C.read_frame(r)
        if ftype != C.HELLO or not isinstance(body, list) or len(body) < 3 or body[0] != C.VERSION:
            w.write(C.encode_frame(C.ERROR, 0, [C.E_VERSION, "need HELLO v1"]))
            await w.drain()
            return False
        cnonce = body[2]
        if not isinstance(cnonce, bytes) or len(cnonce) != NONCE_LEN:
            w.write(C.encode_frame(C.ERROR, 0, [C.E_PROTOCOL, "bad nonce"]))
            return False
        snonce = secrets.token_bytes(NONCE_LEN)
        need = bool(self.key) and (not unix or self.require_auth_on_unix)
        sproof = server_proof(self.key, cnonce, snonce) if self.key else None
        w.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, self.name, snonce, need, sproof]))
        await w.drain()
        ftype, _, body = await C.read_frame(r)
        proof = body[0] if ftype == C.AUTH and isinstance(body, list) and body else None
        ok = True
        if need:
            ok = isinstance(proof, bytes) and hmac.compare_digest(proof, client_proof(self.key, cnonce, snonce))
        if ftype != C.AUTH or not ok:
            w.write(C.encode_frame(C.ERROR, 0, [C.E_AUTH, "auth failed"]))
            await w.drain()
            return False
        w.write(C.encode_frame(C.READY, 0, [0]))
        await w.drain()
        return True

    def _dev(self, ref: Any) -> RefDevice | None:
        if isinstance(ref, int) and not isinstance(ref, bool):
            devs = list(self.devices.values())
            return devs[ref] if 0 <= ref < len(devs) else None
        return self.devices.get(ref) if isinstance(ref, str) else None

    async def _handle(self, sess: "_Sess", ftype: int, seq: int, body: Any) -> None:
        w = sess.w
        if ftype == C.PING:
            w.write(C.encode_frame(C.PONG, seq))
        elif ftype == C.PONG:
            pass
        elif ftype == C.SUB:
            sess.subscribed = True
            refs = self._refs()
            props = [[refs[d.did], s, p, v] for d in self.devices.values() for (s, p), v in d.props.items()]
            w.write(C.encode_frame(C.RESULT, seq, {"bridge_online": self.bridge_online,
                                                   "devices": self._dev_recs(), "props": props}))
        elif ftype == C.GET and isinstance(body, list):
            out = []
            for rec in body:
                d = self._dev(rec[0]) if isinstance(rec, list) and len(rec) >= 3 else None
                if d is None:
                    out.append([None, ERR_NOT_FOUND])
                elif (rec[1], rec[2]) in d.props:
                    out.append([d.props[(rec[1], rec[2])], 0])
                else:
                    out.append([None, -4001])
            w.write(C.encode_frame(C.RESULT, seq, out))
        elif ftype == C.SET and isinstance(body, list):
            if self.set_delay:
                await asyncio.sleep(self.set_delay)
            codes, pushes = [], {}
            for rec in body:
                d = self._dev(rec[0]) if isinstance(rec, list) and len(rec) >= 4 else None
                if d is None:
                    codes.append(ERR_NOT_FOUND)
                elif not d.writable:
                    codes.append(ERR_READONLY)
                else:
                    d.props[(rec[1], rec[2])] = rec[3]
                    pushes.setdefault(d.did, {})[(rec[1], rec[2])] = rec[3]
                    codes.append(0)
            w.write(C.encode_frame(C.RESULT, seq, codes))
            for did, vals in pushes.items():
                self.inject_props(did, vals)
        elif ftype == C.ACTION and isinstance(body, list) and len(body) >= 4:
            d = self._dev(body[0])
            if d is None:
                w.write(C.encode_frame(C.ERROR, seq, [C.E_BAD_REQUEST, "unknown device"]))
            else:
                w.write(C.encode_frame(C.RESULT, seq, {"code": 0, "out": list(body[3])}))
        else:
            w.write(C.encode_frame(C.ERROR, seq, [C.E_UNKNOWN_TYPE, f"type {ftype}"]))
        await w.drain()


class _Sess:
    def __init__(self, w: asyncio.StreamWriter) -> None:
        self.w = w
        self.subscribed = False
