"""Tests for WiZ Smart Lighting native UDP 38899 protocol, client, converter, transport, and platform."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform
from unihome.core.entities import build_entities
from unihome.core.spec import parse_spec
from unihome.core.types import ActionCall, PropKey, PropValue
from unihome.platforms import (
    DiscoveryContext,
    PlatformRegistry,
    build_platform_transports,
)
from unihome.platforms.wiz import (
    DEFAULT_PORT,
    DID_PREFIX,
    MODEL,
    SPEC_DOC,
    URN,
    WizConfig,
    WizConverter,
    WizLanClient,
    WizPlatform,
    WizProtocolError,
    WizTransport,
    async_discover_wiz,
    entry_platform_options,
    platform,
    probe_wiz_lan,
)
from unihome.platforms.wiz.converter import (
    BRIGHTNESS,
    COLOR,
    COLOR_TEMP,
    MODE,
    ON,
    device_info,
    make_did,
)
from unihome.platforms.wiz.protocol import (
    GET_PILOT_PAYLOAD,
    GET_SYSTEM_CONFIG_PAYLOAD,
    parse_response,
)


class _FakeWizBulbServer(asyncio.DatagramProtocol):
    """Local asyncio UDP fake WiZ bulb responder."""

    def __init__(self, *, mac: str = "a8bb50112233", module_name: str = "ESP01_SHRGB_03") -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.mac = mac
        self.module_name = module_name
        self.fw_version = "1.29.0"
        self.home_id = 123456
        self.room_id = 654321
        self.pilot: dict[str, Any] = {
            "mac": mac,
            "rssi": -57,
            "src": "",
            "state": True,
            "sceneId": 0,
            "temp": 3200,
            "dimming": 75,
            "r": 0,
            "g": 0,
            "b": 0,
        }
        self.received: list[tuple[dict[str, Any], tuple[str, int]]] = []
        self.fail_next_set: bool = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.transport is None:
            return
        try:
            req = json.loads(data.decode("utf-8"))
        except Exception:
            return
        self.received.append((req, addr))
        method = req.get("method")
        req_id = req.get("id")

        if method == "getSystemConfig":
            res: dict[str, Any] = {
                "method": "getSystemConfig",
                "env": "pro",
                "result": {
                    "mac": self.mac,
                    "homeId": self.home_id,
                    "roomId": self.room_id,
                    "moduleName": self.module_name,
                    "fwVersion": self.fw_version,
                    "groupId": 0,
                    "drvConf": [20, 2],
                },
            }
        elif method == "getPilot":
            res = {
                "method": "getPilot",
                "env": "pro",
                "result": dict(self.pilot),
            }
        elif method == "setPilot":
            if self.fail_next_set:
                self.fail_next_set = False
                res = {
                    "method": "setPilot",
                    "env": "pro",
                    "error": {"code": -32602, "message": "Invalid params"},
                }
            else:
                params = req.get("params") or {}
                for key in ("state", "dimming", "temp", "r", "g", "b", "sceneId"):
                    if key in params:
                        self.pilot[key] = params[key]
                if "temp" in params and not any(k in params for k in ("r", "g", "b")):
                    self.pilot["r"] = 0
                    self.pilot["g"] = 0
                    self.pilot["b"] = 0
                    self.pilot["sceneId"] = 0
                elif any(k in params for k in ("r", "g", "b")) and "sceneId" not in params:
                    self.pilot["sceneId"] = 0
                res = {
                    "method": "setPilot",
                    "env": "pro",
                    "result": {"success": True},
                }
        else:
            res = {
                "method": method,
                "env": "pro",
                "error": {"code": -32601, "message": "Method not found"},
            }

        if req_id is not None:
            res["id"] = req_id
        self.transport.sendto(json.dumps(res, separators=(",", ":")).encode("utf-8"), addr)


async def _start_fake_bulb(**kwargs: Any) -> tuple[asyncio.DatagramTransport, _FakeWizBulbServer, int]:
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        lambda: _FakeWizBulbServer(**kwargs),
        local_addr=("127.0.0.1", 0),
    )
    port = int(transport.get_extra_info("sockname")[1])
    return transport, proto, port


def test_parse_response_errors() -> None:
    with pytest.raises(WizProtocolError, match="empty"):
        parse_response(b"  ")
    with pytest.raises(WizProtocolError, match="invalid WiZ JSON"):
        parse_response(b"{bad")
    with pytest.raises(WizProtocolError, match="WiZ error -32602"):
        parse_response(b'{"method":"setPilot","error":{"code":-32602,"message":"Invalid params"}}')
    with pytest.raises(WizProtocolError, match="unexpected WiZ method"):
        parse_response(b'{"method":"getPilot","result":{}}', expected_method="setPilot")


@pytest.mark.asyncio
async def test_wiz_udp_discovery_loopback_and_broadcast_targets() -> None:
    transport, server, port = await _start_fake_bulb(mac="a8bb50cafe01", module_name="ESP01_SHRGB_03")
    try:
        found = await async_discover_wiz(hosts=("127.0.0.1",), port=port, timeout=0.1)
    finally:
        transport.close()

    assert len(found) == 1
    info = found[0]
    assert info.host == "127.0.0.1"
    assert info.port == port
    assert info.mac == "a8bb50cafe01"
    assert info.module_name == "ESP01_SHRGB_03"
    assert info.model == "ESP01_SHRGB_03"
    assert info.fw_version == "1.29.0"
    assert info.home_id == 123456
    assert info.room_id == 654321
    assert info.rssi == -57
    assert info.pilot["dimming"] == 75
    assert info.system_config["moduleName"] == "ESP01_SHRGB_03"

    methods_sent = [req["method"] for req, _ in server.received]
    assert "getSystemConfig" in methods_sent
    assert "getPilot" in methods_sent

    # Verify broadcast + explicit hosts dispatch using injected create_datagram_endpoint
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class _MockUdpTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent.append((data, addr))

        def close(self) -> None:
            pass

    async def _fake_endpoint(proto_factory: Any, **_kw: Any) -> tuple[_MockUdpTransport, Any]:
        proto = proto_factory()
        proto.datagram_received(
            json.dumps({
                "method": "getSystemConfig",
                "result": {"mac": "a8bb50000002", "moduleName": "ESP06_SHTW1_01", "fwVersion": "1.30.0"},
            }).encode("utf-8"),
            ("192.168.1.44", DEFAULT_PORT),
        )
        proto.datagram_received(
            json.dumps({
                "method": "getPilot",
                "result": {"mac": "a8bb50000002", "rssi": -49, "state": False, "dimming": 50},
            }).encode("utf-8"),
            ("192.168.1.44", DEFAULT_PORT),
        )
        return _MockUdpTransport(), proto

    mock_found = await async_discover_wiz(
        hosts=("192.168.1.44",),
        timeout=0.05,
        create_datagram_endpoint=_fake_endpoint,
    )
    assert len(mock_found) == 1
    assert mock_found[0].mac == "a8bb50000002"
    assert mock_found[0].model == "ESP06_SHTW1_01"
    assert mock_found[0].pilot["state"] is False
    assert (GET_SYSTEM_CONFIG_PAYLOAD, ("192.168.1.44", DEFAULT_PORT)) in sent
    assert (GET_PILOT_PAYLOAD, ("192.168.1.44", DEFAULT_PORT)) in sent
    assert any(addr == ("255.255.255.255", DEFAULT_PORT) and data == GET_SYSTEM_CONFIG_PAYLOAD for data, addr in sent)
    assert any(addr == ("255.255.255.255", DEFAULT_PORT) and data == GET_PILOT_PAYLOAD for data, addr in sent)

    # WizUdpDiscovery through WizPlatform
    ctx = DiscoveryContext(
        timeout=0.05,
        allow_active=True,
        hosts=[{"host": "192.168.1.44"}],
        extra={"create_datagram_endpoint": _fake_endpoint},
    )
    hubs = await platform.discover(ctx)
    assert len(hubs) == 1
    assert hubs[0].platform == "wiz"
    assert hubs[0].did == "wiz:a8bb50000002"
    assert hubs[0].model == MODEL
    assert hubs[0].transports == ("lan",)


@pytest.mark.asyncio
async def test_wiz_client_and_probe() -> None:
    transport, server, port = await _start_fake_bulb()
    client = WizLanClient(WizConfig(host="127.0.0.1", port=port, timeout=1.0))
    try:
        sys_cfg = await client.get_system_config()
        assert sys_cfg["moduleName"] == "ESP01_SHRGB_03"
        assert client.mac == "a8bb50112233"
        assert client.model == "ESP01_SHRGB_03"

        pilot = await client.get_pilot()
        assert pilot["state"] is True
        assert pilot["dimming"] == 75
        assert pilot["temp"] == 3200

        res = await client.set_pilot(state=True, dimming=42, r=10, g=20, b=30)
        assert res["success"] is True
        updated = await client.get_pilot()
        assert updated["dimming"] == 42
        assert (updated["r"], updated["g"], updated["b"]) == (10, 20, 30)

        with pytest.raises(ValueError, match="at least one parameter"):
            await client.set_pilot()

        server.fail_next_set = True
        with pytest.raises(WizProtocolError, match="WiZ error -32602"):
            await client.set_pilot(dimming=999)

        probe_ok = await probe_wiz_lan("127.0.0.1", port=port, timeout=1.0)
        assert probe_ok["ok"] is True
        assert probe_ok["reachable"] is True
        assert probe_ok["mac"] == "a8bb50112233"
        assert probe_ok["model"] == "ESP01_SHRGB_03"
        assert probe_ok["fw_version"] == "1.29.0"
        assert probe_ok["rtt_ms"] is not None
    finally:
        await client.close()
        transport.close()

    probe_empty = await probe_wiz_lan("")
    assert probe_empty["ok"] is False
    assert probe_empty["error"] == "missing host"

    probe_closed = await probe_wiz_lan("127.0.0.1", port=port, timeout=0.1)
    assert probe_closed["ok"] is False
    assert probe_closed["reachable"] is False


def test_wiz_converter_and_spec_doc() -> None:
    assert DID_PREFIX == "wiz:"
    spec = parse_spec(SPEC_DOC)
    assert spec.urn.raw == URN
    entities = build_entities(spec)
    light_ents = [e for e in entities if e.platform == EntityPlatform.LIGHT]
    assert len(light_ents) == 1
    ent = light_ents[0]
    assert set(ent.props) >= {"on", "brightness", "color_temp", "color", "mode"}
    assert ent.options["color_temp_kelvin"] == (2200.0, 6500.0)
    assert ent.options["color_mode_rgb"] is True
    assert "Ocean" in ent.options["effects"]

    conv = WizConverter()
    dev = device_info(make_did("AA:BB:CC:DD:EE:FF"), host="10.0.0.10", mac="aabbccddeeff", name="Desk Lamp")
    assert dev.did == "wiz:aabbccddeeff"
    assert dev.mac == "aa:bb:cc:dd:ee:ff"

    # CT mode with zero r/g/b should not emit spurious COLOR=0
    pvs_ct, events_ct = conv.decode(
        {"state": True, "dimming": 60, "temp": 4000, "r": 0, "g": 0, "b": 0, "sceneId": 0},
        device=dev,
    )
    assert events_ct == []
    mapped_ct = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs_ct}
    assert mapped_ct == {ON: True, BRIGHTNESS: 60, COLOR_TEMP: 4000, MODE: 0}

    # RGB + scene mode
    pvs_rgb, _ = conv.decode(
        {"state": True, "dimming": 90, "r": 0x12, "g": 0x34, "b": 0x56, "sceneId": 14},
        device=dev,
    )
    mapped_rgb = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs_rgb}
    assert mapped_rgb[COLOR] == 0x123456
    assert mapped_rgb[MODE] == 14

    encoded = conv.encode_set(
        dev.did,
        [
            PropValue(PropKey(dev.did, *ON), True),
            PropValue(PropKey(dev.did, *BRIGHTNESS), 5),  # clamped to WiZ min 10
            PropValue(PropKey(dev.did, *COLOR_TEMP), 7000),  # clamped to 6500
            PropValue(PropKey(dev.did, *COLOR), 0xFF8040),
            PropValue(PropKey(dev.did, *MODE), "Ocean"),
        ],
        device=dev,
    )
    assert encoded == {
        "state": True,
        "dimming": 10,
        "temp": 6500,
        "r": 0xFF,
        "g": 0x80,
        "b": 0x40,
        "sceneId": 1,
    }
    assert conv.encode_set(dev.did, [PropValue(PropKey(dev.did, *COLOR), "#010203")]) == {
        "r": 1,
        "g": 2,
        "b": 3,
    }
    assert conv.encode_get(dev.did, []) == {"method": "getPilot", "params": {}}
    with pytest.raises(ValueError, match="no actions"):
        conv.encode_action(ActionCall(dev.did, 2, 1))


@pytest.mark.asyncio
async def test_wiz_transport_lifecycle_and_optimistic_pending() -> None:
    transport_sock, server, port = await _start_fake_bulb(mac="a8bb50aabbcc")
    bus = EventBus()
    devices_seen: list[Any] = []
    avail_seen: list[Any] = []
    props_seen: list[PropValue] = []
    bus.subscribe(DEVICES, devices_seen.append)
    bus.subscribe(AVAILABILITY, avail_seen.append)
    bus.subscribe(PROP, props_seen.append)

    loader = MagicMock()
    loader.cached.return_value = None
    cfg = WizConfig(
        host="127.0.0.1",
        port=port,
        mac="a8bb50aabbcc",
        name="Living Bulb",
        timeout=1.0,
        poll_interval=20.0,
        confirm_window=2.0,
    )
    tr = WizTransport(bus, cfg, spec_loader=loader)
    loader.add.assert_called_once()
    did = "wiz:a8bb50aabbcc"

    await tr.start()
    try:
        for _ in range(40):
            if tr.has_push(did):
                break
            await asyncio.sleep(0.02)
        assert tr.can_reach(did) is True
        assert tr.has_push(did) is True
        assert any(ev[0] == did and ev[1] is True for ev in avail_seen)
        assert devices_seen and devices_seen[0][1][0].did == did

        got = await tr.get_props([PropKey(did, *ON), PropKey(did, *BRIGHTNESS), PropKey(did, *COLOR_TEMP)])
        assert [pv.value for pv in got] == [True, 75, 3200]

        res = await tr.set_props([
            PropValue(PropKey(did, *BRIGHTNESS), 55),
            PropValue(PropKey(did, *COLOR), 0x112233),
        ])
        assert all(pv.code == 0 for pv in res)
        assert server.pilot["dimming"] == 55
        assert (server.pilot["r"], server.pilot["g"], server.pilot["b"]) == (0x11, 0x22, 0x33)

        res_scene = await tr.set_props([PropValue(PropKey(did, *MODE), 6)])
        assert all(pv.code == 0 for pv in res_scene)
        assert server.pilot["sceneId"] == 6

        rtt = await tr.ping(did)
        assert rtt >= 0.0
        snap = tr.snapshot()
        assert snap["devices"][0]["module_name"] == "ESP01_SHRGB_03"
        assert snap["devices"][0]["online"] is True
    finally:
        await tr.stop()
        transport_sock.close()


def test_wiz_platform_registry_and_entry_options() -> None:
    assert isinstance(platform, WizPlatform)
    reg = PlatformRegistry()
    reg.register(platform)
    assert reg.for_model(MODEL)[0].name == "wiz"
    assert reg.converter_for(MODEL) is not None

    assert entry_platform_options({}) is None
    assert entry_platform_options({"wiz": {"enabled": False, "host": "10.0.0.5"}}) is None
    assert entry_platform_options({"wiz": {"enabled": True, "devices": [{"name": "missing host"}]}}) is None

    opts = {
        "wiz": {
            "enabled": True,
            "devices": [
                {"host": "10.0.0.5", "mac": "a8bb50112233", "name": "Bedside"},
                {"host": "10.0.0.6", "enabled": False},
            ],
        }
    }
    norm = entry_platform_options(opts)
    assert norm == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "10.0.0.5",
                    "port": DEFAULT_PORT,
                    "mac": "a8bb50112233",
                    "name": "Bedside",
                }
            ]
        },
    }

    bus = EventBus()
    report = build_platform_transports(reg, {"wiz": norm}, bus)
    assert not report.errors
    assert len(report.transports) == 1
    assert isinstance(report.transports[0].transport, WizTransport)
