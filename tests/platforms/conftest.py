"""Fakes for platform tests. No sockets, no network, fake credentials only."""
from __future__ import annotations

import asyncio
import json

import pytest

from unihome.core.bus import EventBus
from unihome.platforms.aqara.lan import lan_key

HUB_IP = "10.99.0.5"            # fake, never contacted
HUB_SID = "fakehub0001"
FAKE_PASSWORD = "FAKEPASSWORD0000"   # 16 chars, obviously fake
FAKE_TOKEN = "FAKETOKEN0000000"


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


class FakeLanHub:
    """In-memory LanSocket that answers like a lumi LAN hub."""

    def __init__(self, *, proto: str = "1", devices: dict | None = None,
                 password: str = FAKE_PASSWORD, silent: bool = False) -> None:
        self.proto = proto
        self.password = password
        self.devices = devices if devices is not None else {
            "158d0000aa01": ("sensor_ht", {"temperature": "2350", "humidity": "4520", "voltage": 3005}),
            "158d0000bb02": ("plug", {"status": "off", "load_power": "0.00"}),
        }
        self.silent = silent
        self.sent: list[tuple[dict, tuple[str, int]]] = []
        self.handler = None
        self.opened = False
        self.closed = False

    def on_message(self, handler) -> None:
        self.handler = handler

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    def push(self, msg: dict, ip: str = HUB_IP) -> None:
        self.handler(msg, (ip, 9898))

    async def send(self, msg, addr) -> None:
        self.sent.append((dict(msg), addr))
        if self.silent:
            return
        asyncio.get_running_loop().call_soon(self._answer, dict(msg))

    def _answer(self, msg: dict) -> None:
        cmd = msg.get("cmd")
        if cmd == "get_id_list":
            self.push({"cmd": "get_id_list_ack", "sid": HUB_SID, "token": FAKE_TOKEN,
                       "data": json.dumps(list(self.devices))})
        elif cmd == "discovery":
            self.push({"cmd": "discovery_rsp", "sid": HUB_SID, "token": FAKE_TOKEN,
                       "dev_list": [{"sid": s, "model": m} for s, (m, _) in self.devices.items()]})
        elif cmd == "read":
            sid = msg["sid"]
            model, attrs = self.devices[sid]
            if self.proto == "2":
                self.push({"cmd": "read_rsp", "sid": sid, "model": model,
                           "params": [{k: v} for k, v in attrs.items()]})
            else:
                self.push({"cmd": "read_ack", "sid": sid, "model": model, "data": json.dumps(attrs)})
        elif cmd == "write":
            sid = msg["sid"]
            model, attrs = self.devices[sid]
            if self.proto == "2":
                key = msg.get("key")
                changes = {k: v for p in msg.get("params", []) for k, v in p.items()}
            else:
                data = json.loads(msg["data"])
                key = data.pop("key", None)
                changes = data
            if key != lan_key(self.password, FAKE_TOKEN):
                body = {"error": "Invalid key"}
                if self.proto == "2":
                    self.push({"cmd": "write_rsp", "sid": sid, "model": model, "error": "Invalid key"})
                else:
                    self.push({"cmd": "write_ack", "sid": sid, "model": model, "data": json.dumps(body)})
                return
            if "channel_0" in changes:
                changes["status"] = changes.pop("channel_0")
            attrs.update(changes)
            if self.proto == "2":
                self.push({"cmd": "write_rsp", "sid": sid, "model": model,
                           "params": [{k: v} for k, v in attrs.items()]})
            else:
                self.push({"cmd": "write_ack", "sid": sid, "model": model, "data": json.dumps(attrs)})


class FakeMqttClient:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []
        self.subscribed: list[str] = []
        self.connected = False
        self._handler = None

    def on_message(self, handler) -> None:
        self._handler = handler

    async def connect(self) -> None:
        self.connected = True

    async def subscribe(self, topics) -> None:
        self.subscribed.extend(topics)

    async def publish(self, topic, payload, *, qos=0) -> None:
        self.published.append((topic, payload))

    async def disconnect(self) -> None:
        self.connected = False

    def feed(self, topic: str, obj: dict) -> None:
        self._handler(topic, json.dumps(obj).encode())
