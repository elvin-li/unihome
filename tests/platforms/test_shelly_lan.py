"""Tests for Shelly Gen1/Gen2/Gen3 LAN protocol, mDNS discovery, aiohttp client, converter, and transport."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import socket
import struct
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms import DiscoveryContext, PlatformRegistry
from unihome.platforms._lan_common import CODE_NO_DATA
from unihome.platforms.shelly import (
    DEFAULT_PORT,
    DID_PREFIX,
    LIGHT_SPEC_DOC,
    MODEL_LIGHT,
    MODEL_PLUG,
    PLUG_SPEC_DOC,
    SERVICE_TYPE,
    ShellyAuthError,
    ShellyConfig,
    ShellyConverter,
    ShellyLanClient,
    ShellyMdnsDiscovery,
    ShellyPlatform,
    ShellyProtocolError,
    ShellyTransport,
    async_discover_shelly,
    entry_platform_options,
    parse_mdns_shelly_packet,
    parse_shelly_info,
    platform,
    probe_shelly_lan,
)
from unihome.platforms.shelly.converter import (
    LIGHT_BRIGHTNESS,
    LIGHT_COLOR,
    LIGHT_CT,
    LIGHT_ON,
    PLUG_CURRENT,
    PLUG_ENERGY,
    PLUG_ON,
    PLUG_POWER,
    PLUG_VOLTAGE,
)
from unihome.platforms.shelly.protocol import (
    MDNS_ADDR,
    MDNS_PORT,
    parse_digest_challenge,
)


def _encode_name(name: str) -> bytes:
    parts = [p.encode("utf-8") for p in name.strip(".").split(".") if p]
    return b"".join(bytes([len(p)]) + p for p in parts) + b"\x00"


def _build_mdns_shelly_response(
    *,
    inst: str = "shellyplus1pm-a8032ab684f0._shelly._tcp.local.",
    target_host: str = "shellyplus1pm-a8032ab684f0.local.",
    ip: str = "192.168.1.42",
    port: int = 80,
    txt_items: list[str] | None = None,
) -> bytes:
    txts = txt_items or [
        "gen=2",
        "app=Plus1PM",
        "ver=1.3.3",
        "id=shellyplus1pm-a8032ab684f0",
        "mac=A8032AB684F0",
    ]
    txt_rdata = b"".join(bytes([len(item.encode("utf-8"))]) + item.encode("utf-8") for item in txts)
    srv_rdata = struct.pack("!HHH", 0, 0, port) + _encode_name(target_host)
    ptr_rdata = _encode_name(inst)
    a_rdata = socket.inet_aton(ip)

    def _rr(name: str, rtype: int, rdata: bytes) -> bytes:
        return _encode_name(name) + struct.pack("!HHIH", rtype, 1, 120, len(rdata)) + rdata

    header = struct.pack("!HHHHHH", 0, 0x8400, 0, 4, 0, 0)
    return (
        header
        + _rr(SERVICE_TYPE, 12, ptr_rdata)
        + _rr(inst, 33, srv_rdata)
        + _rr(inst, 16, txt_rdata)
        + _rr(target_host, 1, a_rdata)
    )


def _verify_sha256_digest(
    auth_header: str,
    *,
    method: str,
    uri: str,
    username: str,
    password: str,
    realm: str,
    nonce: str,
) -> bool:
    if not auth_header.startswith("Digest "):
        return False
    params = parse_digest_challenge(auth_header)
    if params.get("username") != username or params.get("realm") != realm or params.get("nonce") != nonce:
        return False
    if params.get("uri") != uri:
        return False
    ha1 = hashlib.sha256(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.sha256(f"{method.upper()}:{uri}".encode()).hexdigest()
    qop = params.get("qop", "")
    nc = params.get("nc", "")
    cnonce = params.get("cnonce", "")
    expected = hashlib.sha256(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
    return params.get("response") == expected


def test_parse_mdns_shelly_packet_and_info() -> None:
    pkt = _build_mdns_shelly_response()
    recs = parse_mdns_shelly_packet(pkt)
    assert len(recs) == 1
    rec = recs[0]
    assert rec.host == "192.168.1.42"
    assert rec.port == 80
    assert rec.gen == 2
    assert rec.app == "Plus1PM"
    assert rec.device_id == "shellyplus1pm-a8032ab684f0"
    assert rec.mac == "a8:03:2a:b6:84:f0"
    assert rec.fw_id == "1.3.3"
    assert rec.kind == "plug"

    # Query packets (QR=0) and truncated packets are ignored
    assert parse_mdns_shelly_packet(struct.pack("!HHHHHH", 0, 0x0000, 0, 0, 0, 0)) == []
    assert parse_mdns_shelly_packet(b"\x00\x01") == []

    # Falls back to sender_ip when no A record is present
    light_pkt = _build_mdns_shelly_response(
        inst="shellydimmerg3-112233445566._shelly._tcp.local.",
        target_host="shellydimmerg3.local.",
        ip="0.0.0.0",
        port=8080,
        txt_items=["gen=3", "app=DimmerG3", "auth=true"],
    )
    # Strip the trailing A RR (last 16 + len("shellydimmerg3.local.")+2 bytes -> rebuild without A)
    no_a_header = struct.pack("!HHHHHH", 0, 0x8400, 0, 3, 0, 0)
    a_marker = _encode_name("shellydimmerg3.local.") + struct.pack("!HHIH", 1, 1, 120, 4)
    idx = light_pkt.index(a_marker)
    no_a_pkt = no_a_header + light_pkt[12:idx]
    light_recs = parse_mdns_shelly_packet(no_a_pkt, sender_ip="10.0.0.88")
    assert len(light_recs) == 1
    assert light_recs[0].host == "10.0.0.88"
    assert light_recs[0].port == 8080
    assert light_recs[0].gen == 3
    assert light_recs[0].kind == "light"
    assert light_recs[0].auth_en is True

    # parse_shelly_info distinguishes Gen2/Gen3 from Gen1
    g2 = parse_shelly_info(
        {
            "id": "shellyplusplugs-aabbccddeeff",
            "mac": "AABBCCDDEEFF",
            "model": "SNPL-00112EU",
            "gen": 2,
            "fw_id": "20240425/1.3.1",
            "app": "PlusPlugS",
            "auth_en": True,
            "name": "Office Plug",
        }
    )
    assert g2["gen"] == 2
    assert g2["is_gen2"] is True
    assert g2["auth_en"] is True
    assert g2["kind"] == "plug"
    assert g2["mac"] == "aa:bb:cc:dd:ee:ff"

    g3 = parse_shelly_info(
        {"id": "shellydimmerg3-112233445566", "mac": "112233445566", "gen": 3, "app": "DimmerG3"}
    )
    assert g3["gen"] == 3
    assert g3["is_gen2"] is True
    assert g3["kind"] == "light"

    g1 = parse_shelly_info(
        {"type": "SHPLG-S", "mac": "C45BBE123456", "auth": False, "fw": "v1.14.0"}
    )
    assert g1["gen"] == 1
    assert g1["is_gen2"] is False
    assert g1["device_id"] == "shplg-s-c45bbe123456"
    assert g1["kind"] == "plug"

    with pytest.raises(ShellyProtocolError):
        parse_shelly_info({})


@pytest.mark.asyncio
async def test_async_discover_shelly_mdns_browse() -> None:
    sent: list[tuple[bytes, tuple[str, int]]] = []

    class _FakeTransport:
        def sendto(self, data: bytes, addr: tuple[str, int]) -> None:
            sent.append((data, addr))

        def close(self) -> None:
            pass

    async def _fake_endpoint(proto_factory: Any, **_kw: Any) -> tuple[_FakeTransport, Any]:
        proto = proto_factory()
        proto.datagram_received(_build_mdns_shelly_response(), ("192.168.1.42", 5353))
        return _FakeTransport(), proto

    found = await async_discover_shelly(timeout=0.05, create_datagram_endpoint=_fake_endpoint)
    assert any(addr == (MDNS_ADDR, MDNS_PORT) for _, addr in sent)
    assert len(found) == 1
    assert found[0].device_id == "shellyplus1pm-a8032ab684f0"

    hubs = await ShellyMdnsDiscovery().discover(DiscoveryContext(timeout=0.05))
    assert isinstance(hubs, list)


@pytest.mark.asyncio
async def test_gen2_rpc_server_with_sha256_digest_auth_and_probe() -> None:
    realm = "shellyplus1pm-a8032ab684f0"
    nonce = "65c12345abcdef"
    password = "secret-shelly-pass"
    state: dict[str, Any] = {
        "switch_on": True,
        "apower": 145.6,
        "voltage": 231.4,
        "current": 0.63,
        "energy_wh": 2500.0,
        "light_on": False,
        "brightness": 40,
        "rgb": [10, 20, 30],
        "temp": 3000,
        "auth_challenges": 0,
    }

    def _require_digest(request: web.Request) -> web.Response | None:
        auth = request.headers.get("Authorization", "")
        if _verify_sha256_digest(
            auth,
            method=request.method,
            uri=request.rel_url.path_qs,
            username="admin",
            password=password,
            realm=realm,
            nonce=nonce,
        ):
            return None
        state["auth_challenges"] += 1
        return web.Response(
            status=401,
            headers={
                "WWW-Authenticate": (
                    f'Digest qop="auth", realm="{realm}", nonce="{nonce}", algorithm=SHA-256'
                )
            },
        )

    async def handle_device_info(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": "Desk Plug",
                "id": realm,
                "mac": "A8032AB684F0",
                "model": "SNSW-001P16EU",
                "gen": 2,
                "fw_id": "20240425/1.3.1",
                "app": "Plus1PM",
                "auth_en": True,
            }
        )

    async def handle_get_status(request: web.Request) -> web.Response:
        if (denied := _require_digest(request)) is not None:
            return denied
        return web.json_response(
            {
                "switch:0": {
                    "id": 0,
                    "output": state["switch_on"],
                    "apower": state["apower"],
                    "voltage": state["voltage"],
                    "current": state["current"],
                    "aenergy": {"total": state["energy_wh"]},
                }
            }
        )

    async def handle_switch_set(request: web.Request) -> web.Response:
        if (denied := _require_digest(request)) is not None:
            return denied
        body = await request.json()
        was_on = state["switch_on"]
        state["switch_on"] = bool(body["on"])
        return web.json_response({"was_on": was_on})

    async def handle_light_set(request: web.Request) -> web.Response:
        if (denied := _require_digest(request)) is not None:
            return denied
        body = await request.json()
        if "on" in body:
            state["light_on"] = bool(body["on"])
        if "brightness" in body:
            state["brightness"] = int(body["brightness"])
        if "rgb" in body:
            state["rgb"] = list(body["rgb"])
        if "temp" in body:
            state["temp"] = int(body["temp"])
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_get("/rpc/Shelly.GetDeviceInfo", handle_device_info)
    app.router.add_get("/rpc/Shelly.GetStatus", handle_get_status)
    app.router.add_post("/rpc/Switch.Set", handle_switch_set)
    app.router.add_post("/rpc/Light.Set", handle_light_set)

    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        port = int(server.port or 80)

        # Probe without password fails with auth_required=True
        bad_probe = await probe_shelly_lan("127.0.0.1", port=port, password="")
        assert bad_probe["reachable"] is False
        assert bad_probe["auth_required"] is True
        assert bad_probe["gen"] == 2

        # Probe with password solves SHA-256 Digest challenge
        ok_probe = await probe_shelly_lan("127.0.0.1", port=port, password=password)
        assert ok_probe["reachable"] is True
        assert ok_probe["gen"] == 2
        assert ok_probe["device_id"] == realm
        assert ok_probe["kind"] == "plug"
        assert state["auth_challenges"] >= 1

        # Wrong password raises ShellyAuthError
        bad_client = ShellyLanClient(ShellyConfig(host="127.0.0.1", port=port, password="wrong"))
        with pytest.raises(ShellyAuthError):
            await bad_client.get_status()
        await bad_client.close()

        # Client Light.Set and Switch.Set work with Digest auth
        cli = ShellyLanClient(ShellyConfig(host="127.0.0.1", port=port, password=password))
        await cli.set_switch(0, on=False)
        assert state["switch_on"] is False
        await cli.set_light(0, on=True, brightness=75, rgb=[255, 128, 0], color_temp=4200)
        assert state["light_on"] is True
        assert state["brightness"] == 75
        assert state["rgb"] == [255, 128, 0]
        assert state["temp"] == 4200
        await cli.close()

        # Full ShellyTransport lifecycle against the Gen2 Digest-protected server
        bus = EventBus()
        props_seen: list[PropValue] = []
        avail_seen: list[Any] = []
        devs_seen: list[Any] = []
        bus.subscribe(PROP, props_seen.append)
        bus.subscribe(AVAILABILITY, avail_seen.append)
        bus.subscribe(DEVICES, devs_seen.append)

        loader = SpecLoader(None)
        cfg = ShellyConfig(
            host="127.0.0.1",
            port=port,
            password=password,
            poll_interval=0.15,
            confirm_window=2.0,
        )
        tr = ShellyTransport(bus, cfg, spec_loader=loader)
        await tr.start()
        try:
            await asyncio.sleep(0.08)
            did = f"{DID_PREFIX}127.0.0.1"
            got = {(pv.key.siid, pv.key.piid): pv.value for pv in props_seen if pv.key.did == did}
            assert got[PLUG_ON] is False
            assert got[PLUG_POWER] == 145.6
            assert got[PLUG_VOLTAGE] == 231.4
            assert got[PLUG_CURRENT] == 0.63
            assert got[PLUG_ENERGY] == 2.5
            assert any(e[0] == did and e[1] is True for e in avail_seen)
            assert devs_seen and devs_seen[0][1][0].did == did

            # set_props switches back on and updates server
            res = await tr.set_props([PropValue(PropKey(did, *PLUG_ON), True)])
            assert res[0].code == 0
            assert state["switch_on"] is True

            # get_props reads cached/shown value and returns CODE_NO_DATA for unmapped prop
            gp = await tr.get_props([PropKey(did, *PLUG_ON), PropKey(did, 9, 9)])
            assert gp[0].value is True
            assert gp[1].code == CODE_NO_DATA

            # snapshot redacts password
            snap = tr.snapshot()
            assert snap["devices"][0]["has_password"] is True
            assert "password" not in snap["devices"][0]
        finally:
            await tr.stop()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_gen1_rest_server_basic_auth_plug_and_light() -> None:
    password = "gen1-secret"
    expected_basic = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode("ascii")
    mode_state: dict[str, Any] = {
        "is_light": False,
        "relay_on": False,
        "power": 54.2,
        "total_wm": 12000,  # 0.2 kWh
        "light_on": False,
        "brightness": 50,
        "red": 0,
        "green": 0,
        "blue": 255,
        "temp": 2700,
    }

    def _check_basic(request: web.Request) -> web.Response | None:
        if request.headers.get("Authorization") == expected_basic:
            return None
        return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="Shelly"'})

    async def handle_shelly(request: web.Request) -> web.Response:
        if mode_state["is_light"]:
            return web.json_response(
                {"type": "SHBLB-1", "mac": "C45BBE112233", "auth": True, "fw": "v1.14.0", "mode": "color"}
            )
        return web.json_response(
            {"type": "SHPLG-S", "mac": "C45BBE112233", "auth": True, "fw": "v1.14.0", "num_outputs": 1}
        )

    async def handle_status(request: web.Request) -> web.Response:
        if (denied := _check_basic(request)) is not None:
            return denied
        if mode_state["is_light"]:
            return web.json_response(
                {
                    "lights": [
                        {
                            "ison": mode_state["light_on"],
                            "brightness": mode_state["brightness"],
                            "red": mode_state["red"],
                            "green": mode_state["green"],
                            "blue": mode_state["blue"],
                            "temp": mode_state["temp"],
                        }
                    ]
                }
            )
        return web.json_response(
            {
                "relays": [{"ison": mode_state["relay_on"]}],
                "meters": [{"power": mode_state["power"], "total": mode_state["total_wm"]}],
            }
        )

    async def handle_relay(request: web.Request) -> web.Response:
        if (denied := _check_basic(request)) is not None:
            return denied
        turn = request.query.get("turn", "")
        mode_state["relay_on"] = turn == "on"
        return web.json_response({"ison": mode_state["relay_on"]})

    async def handle_light(request: web.Request) -> web.Response:
        if (denied := _check_basic(request)) is not None:
            return denied
        q = request.query
        if "turn" in q:
            mode_state["light_on"] = q["turn"] == "on"
        if "brightness" in q:
            mode_state["brightness"] = int(q["brightness"])
        if "red" in q:
            mode_state["red"] = int(q["red"])
        if "green" in q:
            mode_state["green"] = int(q["green"])
        if "blue" in q:
            mode_state["blue"] = int(q["blue"])
        if "temp" in q:
            mode_state["temp"] = int(q["temp"])
        return web.json_response({"ison": mode_state["light_on"], "brightness": mode_state["brightness"]})

    app = web.Application()
    app.router.add_get("/shelly", handle_shelly)
    app.router.add_get("/status", handle_status)
    app.router.add_get("/relay/0", handle_relay)
    app.router.add_get("/light/0", handle_light)

    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        port = int(server.port or 80)

        # 1. Gen1 Plug probe + relay toggle
        probe_plug = await probe_shelly_lan("127.0.0.1", port=port, password=password)
        assert probe_plug["reachable"] is True
        assert probe_plug["gen"] == 1
        assert probe_plug["model"] == "SHPLG-S"
        assert probe_plug["kind"] == "plug"

        cli = ShellyLanClient(ShellyConfig(host="127.0.0.1", port=port, password=password))
        await cli.set_switch(0, on=True)
        assert mode_state["relay_on"] is True
        st = await cli.get_status()
        assert st["relays"][0]["ison"] is True
        await cli.set_switch(0, on=False)
        assert mode_state["relay_on"] is False
        await cli.close()

        # 2. Gen1 Light transport write & poll
        mode_state["is_light"] = True
        bus = EventBus()
        props_seen: list[PropValue] = []
        bus.subscribe(PROP, props_seen.append)
        tr = ShellyTransport(
            bus,
            ShellyConfig(
                host="127.0.0.1",
                port=port,
                password=password,
                device_id="shblb-1-c45bbe112233",
                poll_interval=0.2,
            ),
        )
        await tr.start()
        try:
            await asyncio.sleep(0.08)
            did = f"{DID_PREFIX}shblb-1-c45bbe112233"
            got = {(pv.key.siid, pv.key.piid): pv.value for pv in props_seen if pv.key.did == did}
            assert got[LIGHT_ON] is False
            assert got[LIGHT_BRIGHTNESS] == 50
            assert got[LIGHT_CT] == 2700
            assert got[LIGHT_COLOR] == 0x0000FF

            res = await tr.set_props(
                [
                    PropValue(PropKey(did, *LIGHT_ON), True),
                    PropValue(PropKey(did, *LIGHT_BRIGHTNESS), 85),
                    PropValue(PropKey(did, *LIGHT_COLOR), 0xFF8010),
                    PropValue(PropKey(did, *LIGHT_CT), 4500),
                ]
            )
            assert all(r.code == 0 for r in res)
            assert mode_state["light_on"] is True
            assert mode_state["brightness"] == 85
            assert (mode_state["red"], mode_state["green"], mode_state["blue"]) == (0xFF, 0x80, 0x10)
            assert mode_state["temp"] == 4500
        finally:
            await tr.stop()
    finally:
        await server.close()


def test_converter_specs_and_platform_options() -> None:
    conv = ShellyConverter()
    assert parse_spec(PLUG_SPEC_DOC).type == PLUG_SPEC_DOC["type"]
    assert parse_spec(LIGHT_SPEC_DOC).type == LIGHT_SPEC_DOC["type"]

    plug_dev = DeviceInfo(did="shelly:p1", model=MODEL_PLUG, extra={"kind": "plug"})
    pvs, evs = conv.decode(
        {
            "switch:0": {
                "output": True,
                "apower": 12.3,
                "voltage": 230.0,
                "current": 0.053,
                "aenergy": {"total": 1500.0},
            }
        },
        device=plug_dev,
    )
    assert evs == []
    pmap = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
    assert pmap[PLUG_ON] is True
    assert pmap[PLUG_POWER] == 12.3
    assert pmap[PLUG_VOLTAGE] == 230.0
    assert pmap[PLUG_CURRENT] == 0.053
    assert pmap[PLUG_ENERGY] == 1.5

    light_dev = DeviceInfo(did="shelly:l1", model=MODEL_LIGHT, extra={"kind": "light"})
    lpvs, _ = conv.decode(
        {"light:0": {"output": True, "brightness": 64, "rgb": [255, 100, 50], "ct": 3500}},
        device=light_dev,
    )
    lmap = {(pv.key.siid, pv.key.piid): pv.value for pv in lpvs}
    assert lmap[LIGHT_ON] is True
    assert lmap[LIGHT_BRIGHTNESS] == 64
    assert lmap[LIGHT_CT] == 3500
    assert lmap[LIGHT_COLOR] == 0xFF6432

    assert conv.encode_set("shelly:p1", [PropValue(PropKey("shelly:p1", *PLUG_ON), False)], device=plug_dev) == [
        ("switch", 0, {"on": False})
    ]
    assert conv.encode_set(
        "shelly:l1",
        [PropValue(PropKey("shelly:l1", *LIGHT_ON), True), PropValue(PropKey("shelly:l1", *LIGHT_BRIGHTNESS), 90)],
        device=light_dev,
    ) == [("light", 0, {"on": True, "brightness": 90})]

    # entry_platform_options via normalize_lan_platform_options
    assert entry_platform_options({}) is None
    assert entry_platform_options({"shelly": {"enabled": False, "host": "10.0.0.5"}}) is None
    assert entry_platform_options({"shelly": {"enabled": True}}) is None

    single = entry_platform_options(
        {"shelly": {"host": "10.0.0.5", "password": "pw", "gen": 2, "name": "Plug"}}
    )
    assert single == {
        "enabled": True,
        "transports": {
            "lan": [{"host": "10.0.0.5", "port": DEFAULT_PORT, "password": "pw", "gen": 2, "name": "Plug"}]
        },
    }

    multi = entry_platform_options(
        {
            "shelly": {
                "enabled": True,
                "devices": [
                    {"host": "10.0.0.6", "port": 8080},
                    {"host": "10.0.0.7", "enabled": False},
                    {"host": ""},
                ],
            }
        }
    )
    assert multi == {
        "enabled": True,
        "transports": {"lan": [{"host": "10.0.0.6", "port": 8080}]},
    }

    # Platform registration & lazy attribute
    assert isinstance(platform, ShellyPlatform)
    assert platform.name == "shelly"
    reg = PlatformRegistry()
    reg.register(platform)
    assert "shelly" in reg
    assert reg.converter_for(MODEL_PLUG) is not None
    assert reg.converter_for(MODEL_LIGHT) is not None

    bus = EventBus()
    built = platform.transport_spec("lan").factory(
        bus, {"host": "10.0.0.8", "port": 80}, {"spec_loader": SpecLoader(None)}
    )
    assert isinstance(built, ShellyTransport)
