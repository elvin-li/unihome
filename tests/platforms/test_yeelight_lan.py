"""Tests for Yeelight Wi-Fi local LAN SSDP discovery, TCP JSON-RPC client, converter, and transport."""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

import unihome.platforms.yeelight as yeelight_pkg
from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform
from unihome.core.entities import build_entities
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms import DiscoveryContext, PlatformRegistry, build_platform_transports
from unihome.platforms.yeelight import (
    BRIGHTNESS,
    COLOR,
    COLOR_TEMP,
    DEFAULT_PORT,
    DID_PREFIX,
    MODEL,
    ON,
    SPEC_DOC,
    SSDP_ADDR,
    SSDP_PORT,
    URN,
    YeelightConfig,
    YeelightConverter,
    YeelightLanClient,
    YeelightPlatform,
    YeelightProtocolError,
    YeelightTransport,
    async_discover_yeelight,
    entry_platform_options,
    parse_ssdp_response,
    probe_yeelight_lan,
)
from unihome.router import TransportRouter


def test_parse_ssdp_response_and_filtering() -> None:
    raw = (
        b"HTTP/1.1 200 OK\r\n"
        b"Cache-Control: max-age=3600\r\n"
        b"Location: yeelight://192.168.1.239:55443\r\n"
        b"Server: POSIX UPnP/1.0 YGLC/1\r\n"
        b"id: 0x000000000015243f\r\n"
        b"model: color\r\n"
        b"fw_ver: 58\r\n"
        b"support: get_prop set_power set_bright set_ct_abx set_rgb\r\n"
        b"power: on\r\n"
        b"bright: 75\r\n"
        b"color_mode: 2\r\n"
        b"ct: 4000\r\n"
        b"rgb: 16711680\r\n"
        b"mac: aa:bb:cc:dd:ee:ff\r\n"
        b"name: Desk Lamp\r\n\r\n"
    )
    info = parse_ssdp_response(raw, sender_ip="192.168.1.239")
    assert info is not None
    assert info.host == "192.168.1.239"
    assert info.port == 55443
    assert info.device_id == "0x000000000015243f"
    assert info.model == "color"
    assert info.fw_ver == "58"
    assert info.power == "on"
    assert info.bright == 75
    assert info.color_mode == 2
    assert info.ct == 4000
    assert info.rgb == 16711680
    assert info.mac == "AABBCCDDEEFF"
    assert info.name == "Desk Lamp"
    assert "set_ct_abx" in info.support

    # Ignores M-SEARCH echoes and non-Yeelight UPnP replies.
    assert parse_ssdp_response(b"M-SEARCH * HTTP/1.1\r\nST: wifi_bulb\r\n\r\n") is None
    assert (
        parse_ssdp_response(
            b"HTTP/1.1 200 OK\r\nLocation: http://192.168.1.1:80/desc.xml\r\nST: upnp:rootdevice\r\n\r\n"
        )
        is None
    )

    # Falls back to sender_ip when ST=wifi_bulb lacks Location.
    fallback = parse_ssdp_response(b"NOTIFY * HTTP/1.1\r\nNT: wifi_bulb\r\nid: bulb-1\r\n\r\n", sender_ip="10.0.0.88")
    assert fallback is not None
    assert fallback.host == "10.0.0.88"
    assert fallback.port == DEFAULT_PORT


@pytest.mark.asyncio
async def test_async_discover_yeelight_ssdp_multicast_and_targets() -> None:
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class _FakeUdpTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent.append((data, addr))

        def close(self) -> None:
            pass

    async def _fake_endpoint(proto_factory: Any, **_kw: Any) -> tuple[_FakeUdpTransport, Any]:
        proto = proto_factory()
        reply = (
            b"HTTP/1.1 200 OK\r\n"
            b"Location: yeelight://192.168.1.50:55443\r\n"
            b"id: 0x0000000007e3b001\r\n"
            b"model: ceiling\r\n"
            b"fw_ver: 42\r\n"
            b"power: on\r\n"
            b"bright: 90\r\n"
            b"ct: 4500\r\n"
            b"name: Ceiling\r\n\r\n"
        )
        proto.datagram_received(reply, ("192.168.1.50", SSDP_PORT))
        proto.datagram_received(reply, ("192.168.1.50", SSDP_PORT))
        return _FakeUdpTransport(), proto

    found = await async_discover_yeelight(
        hosts=("192.168.1.50",),
        timeout=0.05,
        create_datagram_endpoint=_fake_endpoint,
    )
    assert any(addr == (SSDP_ADDR, SSDP_PORT) and b"ST: wifi_bulb" in data for data, addr in sent)
    assert any(addr == ("192.168.1.50", SSDP_PORT) for _data, addr in sent)
    assert len(found) == 1
    assert found[0].device_id == "0x0000000007e3b001"
    assert found[0].model == "ceiling"

    plat = YeelightPlatform()
    hubs = await plat.discover(
        DiscoveryContext(
            allow_active=True,
            timeout=0.05,
            hosts=({"host": "192.168.1.50"},),
            extra={"create_datagram_endpoint": _fake_endpoint},
        )
    )
    assert len(hubs) == 1
    assert hubs[0].did == f"{DID_PREFIX}0x0000000007e3b001"
    assert hubs[0].port == DEFAULT_PORT
    assert await plat.discover(DiscoveryContext(allow_active=False)) == []


class _FakeYeelightBulbServer:
    """Local asyncio TCP JSON-RPC server emulating a Yeelight Wi-Fi bulb."""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "power": "on",
            "bright": 80,
            "ct": 4000,
            "rgb": 0xFF0000,
            "hue": 0,
            "sat": 100,
            "color_mode": 2,
            "name": "Living Bulb",
        }
        self.calls: list[tuple[str, list[Any]]] = []
        self.connection_count = 0
        self.writers: list[asyncio.StreamWriter] = []
        self.server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        for writer in list(self.writers):
            writer.close()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def push_props(self, params: dict[str, Any]) -> None:
        self.state.update(params)
        frame = json.dumps({"method": "props", "params": params}, separators=(",", ":")).encode("utf-8") + b"\r\n"
        for writer in list(self.writers):
            if not writer.is_closing():
                writer.write(frame)
                await writer.drain()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connection_count += 1
        self.writers.append(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                assert line.endswith(b"\r\n")
                req = json.loads(line.decode("utf-8"))
                cmd_id = req["id"]
                method = req["method"]
                params = list(req.get("params") or [])
                self.calls.append((method, params))

                if method == "get_prop":
                    res = [str(self.state.get(p, "")) for p in params]
                    resp = {"id": cmd_id, "result": res}
                elif method == "set_power":
                    self.state["power"] = str(params[0])
                    resp = {"id": cmd_id, "result": ["ok"]}
                elif method == "set_bright":
                    self.state["bright"] = int(params[0])
                    resp = {"id": cmd_id, "result": ["ok"]}
                elif method == "set_ct_abx":
                    self.state["ct"] = int(params[0])
                    self.state["color_mode"] = 2
                    resp = {"id": cmd_id, "result": ["ok"]}
                elif method == "set_rgb":
                    self.state["rgb"] = int(params[0])
                    self.state["color_mode"] = 1
                    resp = {"id": cmd_id, "result": ["ok"]}
                else:
                    resp = {"id": cmd_id, "error": {"code": -1, "message": f"unsupported {method}"}}

                writer.write(json.dumps(resp, separators=(",", ":")).encode("utf-8") + b"\r\n")
                await writer.drain()
        finally:
            if writer in self.writers:
                self.writers.remove(writer)
            writer.close()


@pytest.mark.asyncio
async def test_yeelight_client_rpc_persistent_push_and_probe() -> None:
    bulb = _FakeYeelightBulbServer()
    await bulb.start()
    pushed: list[dict[str, Any]] = []
    seen_targets: list[tuple[str, int]] = []

    async def _open_conn(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        seen_targets.append((host, port))
        target_port = bulb.port if port == DEFAULT_PORT else port
        return await asyncio.open_connection(host, target_port)

    try:
        probe = await probe_yeelight_lan("127.0.0.1", port=DEFAULT_PORT, open_connection=_open_conn)
        assert probe["reachable"] is True
        assert probe["port"] == DEFAULT_PORT
        assert probe["model"] == MODEL
        assert probe["name"] == "Living Bulb"
        assert probe["props"]["power"] == "on"
        assert seen_targets[-1] == ("127.0.0.1", DEFAULT_PORT)

        cfg = YeelightConfig(host="127.0.0.1", port=DEFAULT_PORT, timeout=2.0)
        client = YeelightLanClient(cfg, on_props=pushed.append, open_connection=_open_conn)
        conn_before = bulb.connection_count

        props = await client.get_prop(["power", "bright", "ct", "rgb"])
        assert props == {"power": "on", "bright": "80", "ct": "4000", "rgb": "16711680"}

        assert await client.set_power(False) == ["ok"]
        assert bulb.state["power"] == "off"
        assert await client.set_power(True) == ["ok"]
        assert bulb.state["power"] == "on"

        assert await client.set_bright(55) == ["ok"]
        assert bulb.state["bright"] == 55
        assert await client.set_ct_abx(3200) == ["ok"]
        assert bulb.state["ct"] == 3200
        assert await client.set_rgb(0x112233) == ["ok"]
        assert bulb.state["rgb"] == 0x112233

        # All RPCs reused one persistent TCP connection.
        assert bulb.connection_count == conn_before + 1

        # Unsolicited props push notification from the bulb arrives without polling.
        await bulb.push_props({"power": "off", "bright": 25, "ct": 2700, "rgb": 255})
        await asyncio.sleep(0.05)
        assert pushed == [{"power": "off", "bright": 25, "ct": 2700, "rgb": 255}]

        with pytest.raises(YeelightProtocolError, match="unsupported"):
            await client.call("unknown_method")

        await client.close()
    finally:
        await bulb.close()

    bad = await probe_yeelight_lan("127.0.0.1", port=1, timeout=0.3)
    assert bad["reachable"] is False


@pytest.mark.asyncio
async def test_yeelight_transport_push_control_and_entities() -> None:
    bulb = _FakeYeelightBulbServer()
    await bulb.start()

    async def _open_conn(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        target_port = bulb.port if port == DEFAULT_PORT else port
        return await asyncio.open_connection(host, target_port)

    try:
        bus = EventBus()
        specs = SpecLoader(fetcher=None)
        cfg = YeelightConfig(
            host="127.0.0.1",
            port=DEFAULT_PORT,
            mac="aa:bb:cc:dd:ee:ff",
            device_id="0x15243f",
            poll_interval=30.0,
        )
        tr = YeelightTransport(bus, cfg, spec_loader=specs, open_connection=_open_conn)
        hub = Hub(bus, TransportRouter([tr], bus), spec_loader=specs)
        hub.start()

        dev_events: list[Any] = []
        avail_events: list[Any] = []
        prop_events: list[PropValue] = []
        bus.subscribe(DEVICES, dev_events.append)
        bus.subscribe(AVAILABILITY, avail_events.append)
        bus.subscribe(PROP, prop_events.append)

        await tr.start()
        did = f"{DID_PREFIX}AABBCCDDEEFF"
        assert tr.can_reach(did)
        assert len(dev_events) == 1
        assert hub.device(did) is not None
        assert hub.device(did).urn == URN

        pvs = await tr.get_props(
            [
                PropKey(did, *ON),
                PropKey(did, *BRIGHTNESS),
                PropKey(did, *COLOR_TEMP),
                PropKey(did, *COLOR),
            ]
        )
        assert [p.value for p in pvs] == [True, 80, 4000, 0xFF0000]
        assert any(ev[0] == did and ev[1] is True for ev in avail_events)
        assert tr.has_push(did)

        res = await tr.set_props(
            [
                PropValue(PropKey(did, *BRIGHTNESS), 42),
                PropValue(PropKey(did, *COLOR_TEMP), 2900),
                PropValue(PropKey(did, *COLOR), 0x00FF88),
            ]
        )
        assert [r.code for r in res] == [0, 0, 0]
        assert bulb.state["bright"] == 42
        assert bulb.state["ct"] == 2900
        assert bulb.state["rgb"] == 0x00FF88

        # Confirm pending writes via push, then verify unsolicited state changes update EventBus.
        await bulb.push_props({"bright": 42, "ct": 2900, "rgb": 0x00FF88})
        await asyncio.sleep(0.05)
        await bulb.push_props({"power": "off", "bright": 15})
        await asyncio.sleep(0.05)
        assert any(pv.key == PropKey(did, *ON) and pv.value is False for pv in prop_events)
        assert any(pv.key == PropKey(did, *BRIGHTNESS) and pv.value == 15 for pv in prop_events)

        # SPEC_DOC generates a full LIGHT entity via UniHome spec engine.
        entities = build_entities(parse_spec(SPEC_DOC), MODEL, hide_non_standard=False)
        light = next(e for e in entities if e.platform is EntityPlatform.LIGHT)
        assert "on" in light.props
        assert "brightness" in light.props
        assert "color_temp" in light.props
        assert "color" in light.props
        assert light.options["brightness_range"] == (1, 100)
        assert light.options["color_temp_kelvin"] == (1700, 6500)
        assert light.options["color_mode_rgb"] is True

        snap = tr.snapshot()
        assert snap["devices"][0]["did"] == did
        assert snap["devices"][0]["connected"] is True

        await tr.stop()
    finally:
        await bulb.close()


def test_yeelight_platform_registry_converter_and_entry_options() -> None:
    plat = yeelight_pkg.platform
    assert isinstance(plat, YeelightPlatform)
    assert plat.name == "yeelight"
    assert plat.title == "Yeelight"
    assert plat.handles(MODEL)
    assert isinstance(plat.converter_for(MODEL), YeelightConverter)

    reg = PlatformRegistry()
    reg.register(plat)
    assert reg.for_model(MODEL) is not None

    assert entry_platform_options({}) is None
    assert entry_platform_options({"yeelight": {"enabled": False, "host": "192.168.1.239"}}) is None
    assert entry_platform_options({"yeelight": {"devices": []}}) is None

    opts = entry_platform_options(
        {
            "yeelight": {
                "enabled": True,
                "devices": [
                    {
                        "host": "192.168.1.239",
                        "mac": "aa:bb:cc:dd:ee:ff",
                        "device_id": "0x15243f",
                        "name": "Study Lamp",
                    },
                    {"host": "192.168.1.240", "enabled": False},
                ],
            }
        }
    )
    assert opts == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "192.168.1.239",
                    "port": 55443,
                    "mac": "aa:bb:cc:dd:ee:ff",
                    "device_id": "0x15243f",
                    "name": "Study Lamp",
                }
            ]
        },
    }

    rep = build_platform_transports(reg, {"yeelight": opts}, EventBus())
    assert not rep.errors
    assert len(rep.transports) == 1
    tr = rep.transports[0].transport
    assert isinstance(tr, YeelightTransport)
    devs = asyncio.run(tr.list_devices())
    assert [d.did for d in devs] == [f"{DID_PREFIX}AABBCCDDEEFF"]
