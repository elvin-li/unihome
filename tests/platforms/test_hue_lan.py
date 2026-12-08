"""Tests for Philips Hue local LAN protocol, CLIP v2/v1 client, SSE push, converter & transport."""
from __future__ import annotations

import asyncio
import json
import struct
from typing import Any
from unittest.mock import MagicMock

from aiohttp import web
import pytest

from unihome.core.bus import DEVICES, PROP, EventBus
from unihome.core.types import PropKey, PropValue
from unihome.platforms import DiscoveryContext, PlatformRegistry, build_platform_transports
from unihome.platforms import hue as hue_pkg
from unihome.platforms.hue import (
    DEFAULT_PORT,
    DID_PREFIX,
    SERVICE_TYPE,
    HueBridgeClient,
    HueConfig,
    HueConverter,
    HueMdnsDiscovery,
    HuePlatform,
    HueTransport,
    async_discover_hue,
    async_pair_hue_bridge,
    entry_platform_options,
    kelvin_to_mirek,
    mirek_to_kelvin,
    parse_mdns_hue_packet,
    probe_hue_lan,
    rgb_to_xy,
    xy_to_rgb,
)


def _encode_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_fake_hue_mdns_response(
    *,
    instance: str = "Philips Hue - 123456._hue._tcp.local.",
    host_name: str = "philips-hue.local.",
    ip: str = "192.168.1.50",
    port: int = 443,
    bridge_id: str = "001788fffe123456",
    model_id: str = "BSB002",
) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0x8400, 0, 4, 0, 0)
    ptr_rdata = _encode_name(instance)
    ptr = _encode_name(SERVICE_TYPE) + struct.pack("!HHIH", 12, 1, 120, len(ptr_rdata)) + ptr_rdata
    srv_rdata = struct.pack("!HHH", 0, 0, port) + _encode_name(host_name)
    srv = _encode_name(instance) + struct.pack("!HHIH", 33, 1, 120, len(srv_rdata)) + srv_rdata
    txt_items = [f"bridgeid={bridge_id}".encode(), f"modelid={model_id}".encode()]
    txt_rdata = b"".join(bytes([len(t)]) + t for t in txt_items)
    txt = _encode_name(instance) + struct.pack("!HHIH", 16, 1, 120, len(txt_rdata)) + txt_rdata
    a_rdata = bytes(int(octet) for octet in ip.split("."))
    a_rec = _encode_name(host_name) + struct.pack("!HHIH", 1, 1, 120, 4) + a_rdata
    return header + ptr + srv + txt + a_rec


class _FakeHueBridgeServer:
    """In-process ``aiohttp.web`` fake Philips Hue Bridge (CLIP v2, v1 fallback, pairing, SSE)."""

    def __init__(self, *, v2_enabled: bool = True) -> None:
        self.v2_enabled = v2_enabled
        self.link_pressed = False
        self.valid_key = "test-app-key-123"
        self.clientkey = "00112233445566778899AABBCCDDEEFF"
        self.bridge_id = "001788fffe123456"
        self.mac = "00:17:88:12:34:56"
        self.puts_v2: list[tuple[str, dict[str, Any]]] = []
        self.puts_v1: list[tuple[str, dict[str, Any]]] = []
        self.sse_queues: list[asyncio.Queue[str | None]] = []
        self.lights_v2: dict[str, dict[str, Any]] = {
            "light-uuid-1": {
                "id": "light-uuid-1",
                "id_v1": "/lights/1",
                "type": "light",
                "metadata": {"name": "Desk Lamp", "archetype": "desk_lamp"},
                "product_data": {"model_id": "LCT024"},
                "on": {"on": True},
                "dimming": {"brightness": 80.0},
                "color_temperature": {"mirek": 250, "mirek_valid": True},
                "color": {"xy": {"x": 0.3127, "y": 0.329}},
            },
            "light-uuid-2": {
                "id": "light-uuid-2",
                "id_v1": "/lights/2",
                "type": "light",
                "metadata": {"name": "Bedside", "archetype": "table_shade"},
                "product_data": {"model_id": "LWB010"},
                "on": {"on": False},
                "dimming": {"brightness": 35.0},
            },
        }
        self.lights_v1: dict[str, dict[str, Any]] = {
            "1": {
                "name": "Legacy Bulb",
                "modelid": "LCT007",
                "type": "Extended color light",
                "state": {"on": True, "bri": 127, "ct": 333, "xy": [0.64, 0.33], "reachable": True},
            }
        }
        self._runner: web.AppRunner | None = None
        self.port: int = 0

    async def start(self) -> int:
        app = web.Application()
        app.router.add_get("/api/config", self._handle_config)
        app.router.add_post("/api", self._handle_pair)
        app.router.add_get("/clip/v2/resource/light", self._handle_v2_lights)
        app.router.add_get("/clip/v2/resource/light/{lid}", self._handle_v2_light_one)
        app.router.add_put("/clip/v2/resource/light/{lid}", self._handle_v2_light_put)
        app.router.add_get("/eventstream/clip/v2", self._handle_sse)
        app.router.add_get("/api/{key}/lights", self._handle_v1_lights)
        app.router.add_get("/api/{key}/lights/{lid}", self._handle_v1_light_one)
        app.router.add_put("/api/{key}/lights/{lid}/state", self._handle_v1_light_put)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        self.port = int(site._server.sockets[0].getsockname()[1])
        return self.port

    async def stop(self) -> None:
        for q in self.sse_queues:
            q.put_nowait(None)
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def push_sse(self, events: list[dict[str, Any]]) -> None:
        line = f"data: {json.dumps(events)}\n\n"
        for q in self.sse_queues:
            q.put_nowait(line)

    def _auth_v2(self, request: web.Request) -> bool:
        return request.headers.get("hue-application-key") == self.valid_key

    async def _handle_config(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": "Philips hue",
                "bridgeid": self.bridge_id,
                "modelid": "BSB002" if self.v2_enabled else "BSB001",
                "mac": self.mac,
                "swversion": "1964012010",
                "apiversion": "1.64.0",
            }
        )

    async def _handle_pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        assert body.get("devicetype")
        if not self.link_pressed:
            return web.json_response(
                [{"error": {"type": 101, "address": "", "description": "link button not pressed"}}]
            )
        return web.json_response(
            [{"success": {"username": self.valid_key, "clientkey": self.clientkey}}]
        )

    async def _handle_v2_lights(self, request: web.Request) -> web.Response:
        if not self.v2_enabled:
            return web.Response(status=404, text="not found")
        if not self._auth_v2(request):
            return web.Response(status=403, text="forbidden")
        return web.json_response({"errors": [], "data": list(self.lights_v2.values())})

    async def _handle_v2_light_one(self, request: web.Request) -> web.Response:
        if not self.v2_enabled:
            return web.Response(status=404, text="not found")
        if not self._auth_v2(request):
            return web.Response(status=403, text="forbidden")
        lid = request.match_info["lid"]
        item = self.lights_v2.get(lid)
        if item is None:
            return web.Response(status=404, text="unknown light")
        return web.json_response({"errors": [], "data": [item]})

    async def _handle_v2_light_put(self, request: web.Request) -> web.Response:
        if not self.v2_enabled:
            return web.Response(status=404, text="not found")
        if not self._auth_v2(request):
            return web.Response(status=403, text="forbidden")
        lid = request.match_info["lid"]
        item = self.lights_v2.get(lid)
        if item is None:
            return web.Response(status=404, text="unknown light")
        body = await request.json()
        self.puts_v2.append((lid, body))
        for k in ("on", "dimming", "color_temperature", "color"):
            if k in body:
                item[k] = body[k]
        return web.json_response({"errors": [], "data": [{"rid": lid, "rtype": "light"}]})

    async def _handle_sse(self, request: web.Request) -> web.StreamResponse:
        if not self.v2_enabled:
            return web.Response(status=404, text="not found")
        if not self._auth_v2(request):
            return web.Response(status=403, text="forbidden")
        assert "text/event-stream" in request.headers.get("Accept", "")
        resp = web.StreamResponse(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
        )
        await resp.prepare(request)
        q: asyncio.Queue[str | None] = asyncio.Queue()
        self.sse_queues.append(q)
        await resp.write(b": hi\n\n")
        try:
            while True:
                msg = await q.get()
                if msg is None:
                    break
                await resp.write(msg.encode("utf-8"))
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        finally:
            if q in self.sse_queues:
                self.sse_queues.remove(q)
        return resp

    async def _handle_v1_lights(self, request: web.Request) -> web.Response:
        if request.match_info["key"] != self.valid_key:
            return web.json_response([{"error": {"type": 1, "description": "unauthorized user"}}])
        return web.json_response(self.lights_v1)

    async def _handle_v1_light_one(self, request: web.Request) -> web.Response:
        if request.match_info["key"] != self.valid_key:
            return web.json_response([{"error": {"type": 1, "description": "unauthorized user"}}])
        lid = request.match_info["lid"]
        return web.json_response(self.lights_v1[lid])

    async def _handle_v1_light_put(self, request: web.Request) -> web.Response:
        if request.match_info["key"] != self.valid_key:
            return web.json_response([{"error": {"type": 1, "description": "unauthorized user"}}])
        lid = request.match_info["lid"]
        body = await request.json()
        self.puts_v1.append((lid, body))
        self.lights_v1[lid]["state"].update(body)
        return web.json_response([{"success": {f"/lights/{lid}/state/{k}": v for k, v in body.items()}}])


def test_cie_xy_rgb_and_kelvin_mirek_accuracy():
    assert rgb_to_xy(0xFFFFFF) == (0.3127, 0.329)
    assert rgb_to_xy(0x000000) == (0.3127, 0.329)
    assert rgb_to_xy(0xFF0000) == (0.64, 0.33)
    assert rgb_to_xy(0x00FF00) == (0.3, 0.6)
    assert rgb_to_xy(0x0000FF) == (0.15, 0.06)

    for color in (0xFFFFFF, 0xFF0000, 0x00FF00, 0x0000FF, 0xFF8040, 0x33AAFF):
        x, y = rgb_to_xy(color)
        recovered = xy_to_rgb(x, y, bri_pct=100.0)
        for shift in (16, 8, 0):
            orig_c = (color >> shift) & 0xFF
            rec_c = (recovered >> shift) & 0xFF
            assert abs(orig_c - rec_c) <= 2, f"color={color:#08x} recovered={recovered:#08x}"

    # Chromaticity + brightness round-trip for non-full-brightness RGB
    x_dim, y_dim = rgb_to_xy(0x33AAEE)
    assert xy_to_rgb(x_dim, y_dim, bri_pct=((0xEE / 255.0 + 0.055) / 1.055) ** 2.4 * 100.0) == 0x33AAEE

    assert xy_to_rgb(0.3127, 0.329, bri_pct=0.0) == 0
    assert xy_to_rgb(0.3127, 0.0, bri_pct=100.0) == 0
    dimmed = xy_to_rgb(0.64, 0.33, bri_pct=50.0)
    assert 0 < ((dimmed >> 16) & 0xFF) < 255
    assert (dimmed & 0xFFFF) == 0

    assert kelvin_to_mirek(4000) == 250
    assert mirek_to_kelvin(250) == 4000
    assert kelvin_to_mirek(1000) == 500
    assert kelvin_to_mirek(10000) == 153
    assert kelvin_to_mirek(0) == 500


async def test_mdns_parser_and_discovery():
    pkt = _build_fake_hue_mdns_response(ip="192.168.1.77", port=443, bridge_id="001788fffeabcdef")
    parsed = parse_mdns_hue_packet(pkt)
    assert len(parsed) == 1
    rec = parsed[0]
    assert rec.host == "192.168.1.77"
    assert rec.port == DEFAULT_PORT
    assert rec.bridge_id == "001788fffeabcdef"
    assert rec.model_id == "BSB002"
    assert rec.mac == "00:17:88:ab:cd:ef"
    assert rec.use_ssl is True

    # Invalid/query packet ignored
    assert parse_mdns_hue_packet(b"\x00\x00\x00\x00") == []

    class _FakeDatagramTransport:
        def sendto(self, _data: bytes, _addr: tuple[str, int]) -> None:
            return None

        def close(self) -> None:
            return None

    async def fake_ep(proto_factory, **_kw):
        proto = proto_factory()
        proto.datagram_received(pkt, ("192.168.1.77", 5353))
        return _FakeDatagramTransport(), proto

    found = await async_discover_hue(timeout=0.05, create_datagram_endpoint=fake_ep)
    assert len(found) == 1 and found[0].bridge_id == "001788fffeabcdef"

    hubs = await HueMdnsDiscovery().discover(
        DiscoveryContext(timeout=0.05, allow_active=True, extra={"create_datagram_endpoint": fake_ep})
    )
    assert len(hubs) == 1
    assert hubs[0].platform == "hue"
    assert hubs[0].did == "hue:bridge:001788fffeabcdef"


def test_converter_v2_and_v1():
    conv = HueConverter()
    assert DID_PREFIX == "hue:"
    v2_payload = {
        "id": "l-1",
        "on": {"on": True},
        "dimming": {"brightness": 60.0},
        "color_temperature": {"mirek": 250, "mirek_valid": True},
        "color": {"xy": {"x": 0.64, "y": 0.33}},
    }
    pvs, events = conv.decode(v2_payload)
    assert events == []
    by_prop = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
    assert by_prop[(2, 1)] is True
    assert by_prop[(2, 2)] == 60
    assert by_prop[(2, 3)] == 4000
    assert ((by_prop[(2, 4)] >> 16) & 0xFF) > 150

    encoded_v2 = conv.encode_set(
        "hue:l-1",
        [
            PropValue(PropKey("hue:l-1", 2, 1), False),
            PropValue(PropKey("hue:l-1", 2, 2), 45),
            PropValue(PropKey("hue:l-1", 2, 3), 4000),
            PropValue(PropKey("hue:l-1", 2, 4), 0x00FF00),
        ],
    )
    assert encoded_v2 == {
        "on": {"on": False},
        "dimming": {"brightness": 45.0},
        "color_temperature": {"mirek": 250},
        "color": {"xy": {"x": 0.3, "y": 0.6}},
    }

    encoded_v1 = conv.encode_set(
        "hue:1",
        [
            PropValue(PropKey("hue:1", 2, 1), True),
            PropValue(PropKey("hue:1", 2, 2), 50),
            PropValue(PropKey("hue:1", 2, 3), 4000),
            PropValue(PropKey("hue:1", 2, 4), 0x0000FF),
        ],
        api_version="v1",
    )
    assert encoded_v1 == {"on": True, "bri": 127, "ct": 250, "xy": [0.15, 0.06]}

    with pytest.raises(ValueError, match="unsupported property"):
        conv.encode_set("hue:1", [PropValue(PropKey("hue:1", 9, 9), 1)])


async def test_fake_bridge_probe_pair_v2_and_sse_transport():
    srv = _FakeHueBridgeServer(v2_enabled=True)
    port = await srv.start()
    try:
        # 1. Probe unauthenticated and with valid/invalid key
        pr_anon = await probe_hue_lan("127.0.0.1", port=port, use_ssl=False)
        assert pr_anon["reachable"] is True
        assert pr_anon["bridge_id"] == srv.bridge_id
        assert pr_anon["key_valid"] is None

        pr_bad = await probe_hue_lan("127.0.0.1", port=port, key="wrong-key", use_ssl=None)
        assert pr_bad["reachable"] is True
        assert pr_bad["key_valid"] is False

        pr_ok = await probe_hue_lan("127.0.0.1", port=port, key=srv.valid_key, use_ssl=False)
        assert pr_ok["reachable"] is True
        assert pr_ok["key_valid"] is True
        assert pr_ok["api_version"] == "v2"

        # 2. Link-button pairing: 101 then success
        pair_wait = await async_pair_hue_bridge("127.0.0.1", port=port, use_ssl=False)
        assert pair_wait["paired"] is False
        assert pair_wait["error"] == "link_button_not_pressed"

        srv.link_pressed = True
        pair_ok = await async_pair_hue_bridge("127.0.0.1", port=port, use_ssl=None)
        assert pair_ok["paired"] is True
        assert pair_ok["key"] == srv.valid_key
        assert pair_ok["clientkey"] == srv.clientkey

        # 3. HueTransport connects, discovers bridge lights, writes via PUT, and receives SSE pushes
        bus = EventBus()
        props_seen: list[PropValue] = []
        devs_seen: list[Any] = []
        bus.subscribe(PROP, props_seen.append)
        bus.subscribe(DEVICES, devs_seen.append)

        loader = MagicMock()
        loader.cached.return_value = None
        cfg = HueConfig(host="127.0.0.1", port=port, key=srv.valid_key, use_ssl=False, poll_interval=60.0)
        tr = HueTransport(bus, cfg, spec_loader=loader)
        await tr.start()
        try:
            devices = await tr.list_devices()
            assert {d.did for d in devices} == {"hue:light-uuid-1", "hue:light-uuid-2"}
            assert tr.health.connected is True
            assert tr.can_reach("hue:light-uuid-1")
            assert loader.add.called

            got = await tr.get_props([PropKey("hue:light-uuid-1", 2, 1), PropKey("hue:light-uuid-1", 2, 2)])
            assert [g.value for g in got] == [True, 80]

            res = await tr.set_props([
                PropValue(PropKey("hue:light-uuid-1", 2, 2), 55),
                PropValue(PropKey("hue:light-uuid-1", 2, 3), 4000),
            ])
            assert all(r.code == 0 for r in res)
            assert srv.puts_v2[-1][0] == "light-uuid-1"
            assert srv.puts_v2[-1][1] == {"dimming": {"brightness": 55.0}, "color_temperature": {"mirek": 250}}

            # Wait briefly for SSE subscription to attach, then push an update event
            for _ in range(40):
                if srv.sse_queues:
                    break
                await asyncio.sleep(0.02)
            assert srv.sse_queues

            props_seen.clear()
            srv.push_sse([
                {
                    "type": "update",
                    "data": [
                        {
                            "id": "light-uuid-2",
                            "type": "light",
                            "on": {"on": True},
                            "dimming": {"brightness": 91.0},
                        }
                    ],
                }
            ])
            for _ in range(40):
                if any(pv.key == PropKey("hue:light-uuid-2", 2, 2) and pv.value == 91 for pv in props_seen):
                    break
                await asyncio.sleep(0.02)
            assert any(pv.key == PropKey("hue:light-uuid-2", 2, 1) and pv.value is True for pv in props_seen)
            assert any(pv.key == PropKey("hue:light-uuid-2", 2, 2) and pv.value == 91 for pv in props_seen)
            snap = tr.snapshot()
            assert snap["bridges"][0]["has_key"] is True
            assert "key" not in snap["bridges"][0]
        finally:
            await tr.stop()
    finally:
        await srv.stop()


async def test_clip_v1_fallback_client_and_transport():
    srv = _FakeHueBridgeServer(v2_enabled=False)
    port = await srv.start()
    try:
        client = HueBridgeClient(HueConfig(host="127.0.0.1", port=port, key=srv.valid_key, use_ssl=False))
        try:
            lights = await client.get_lights()
            assert client.api_version == "v1"
            assert len(lights) == 1 and lights[0]["id"] == "1"
            await client.set_light_state("1", {"on": False, "bri": 64})
            assert srv.puts_v1 == [("1", {"on": False, "bri": 64})]
        finally:
            await client.close()

        bus = EventBus()
        tr = HueTransport(bus, HueConfig(host="127.0.0.1", port=port, key=srv.valid_key, use_ssl=False, poll_interval=60.0))
        await tr.start()
        try:
            devs = await tr.list_devices()
            assert [d.did for d in devs] == ["hue:1"]
            res = await tr.set_props([PropValue(PropKey("hue:1", 2, 1), False)])
            assert res[0].code == 0
            assert srv.puts_v1[-1] == ("1", {"on": False})
        finally:
            await tr.stop()
    finally:
        await srv.stop()


def test_platform_options_registry_and_lazy_export():
    assert entry_platform_options({}) is None
    assert entry_platform_options({"hue": {"enabled": False, "host": "10.0.0.2", "key": "k"}}) is None
    assert entry_platform_options({"hue": {"host": "10.0.0.2"}}) is None

    opts = entry_platform_options({
        "hue": {"host": "10.0.0.2", "api_key": "abc-key", "name": "Living Room Bridge"}
    })
    assert opts == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "10.0.0.2",
                    "port": 443,
                    "key": "abc-key",
                    "use_ssl": True,
                    "name": "Living Room Bridge",
                }
            ]
        },
    }

    opts_http = entry_platform_options({
        "hue": {
            "devices": [
                {"host": "10.0.0.3", "port": 80, "username": "u1"},
                {"host": "10.0.0.4"},
            ]
        }
    })
    assert opts_http is not None
    assert len(opts_http["transports"]["lan"]) == 1
    assert opts_http["transports"]["lan"][0]["use_ssl"] is False

    reg = PlatformRegistry()
    reg.register(hue_pkg.platform)
    assert isinstance(hue_pkg.platform, HuePlatform)
    rep = build_platform_transports(reg, {"hue": opts}, EventBus())
    assert len(rep.transports) == 1
    assert isinstance(rep.transports[0].transport, HueTransport)
