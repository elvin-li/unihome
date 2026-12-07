"""Tests for Daikin LAN-direct protocol, UDP 30050 discovery, HTTP/1.1 client, converter, and transport."""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest

from unihome.core.bus import AVAILABILITY, DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform
from unihome.core.entities import build_entities
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms import (
    DiscoveryContext,
    PlatformRegistry,
    build_platform_transports,
)
from unihome.platforms.daikin import (
    DID_PREFIX,
    MODEL,
    SPEC_DOC,
    UDP_DISCOVERY_PAYLOAD,
    UDP_DISCOVERY_PORT,
    URN,
    DaikinConfig,
    DaikinConverter,
    DaikinLanClient,
    DaikinPlatform,
    DaikinProtocolError,
    DaikinTransport,
    async_discover_daikin,
    build_set_control_params,
    entry_platform_options,
    parse_daikin_response,
    probe_daikin_lan,
)
from unihome.platforms.daikin.converter import (
    FAN_LEVEL,
    INDOOR_HUMIDITY,
    INDOOR_TEMP,
    MODE,
    ON,
    OUTDOOR_TEMP,
    SWING,
    TARGET_HUMIDITY,
    TARGET_TEMP,
    device_info,
)
from unihome.platforms.daikin.protocol import (
    VARIANT_AIRBASE,
    VARIANT_BRP069,
    CONTROL_FIELDS,
    build_http_get_request,
    is_onecta_unsupported,
    read_http_response,
)
from unihome.router import TransportRouter


def test_parse_daikin_response_and_errors() -> None:
    parsed = parse_daikin_response(
        "ret=OK,type=aircon,reg=eu,ver=1_2_51,name=%E5%AE%A2%E5%8E%85%20AC%2C1,mac=AABBCCDDEEFF"
    )
    assert parsed["ret"] == "OK"
    assert parsed["name"] == "客厅 AC,1"
    assert parsed["mac"] == "AABBCCDDEEFF"

    with pytest.raises(DaikinProtocolError, match="ret='PARAM NG'"):
        parse_daikin_response("ret=PARAM NG")

    with pytest.raises(DaikinProtocolError, match="missing ret"):
        parse_daikin_response("pow=1,mode=3")

    with pytest.raises(DaikinProtocolError, match="empty"):
        parse_daikin_response("   ")

    assert is_onecta_unsupported({"protocol": "DGC", "ver": "2_6_3"}) is True
    assert is_onecta_unsupported({"protocol": "DGC", "ver": "2_8_0"}) is False
    assert is_onecta_unsupported({"protocol": "BRP", "ver": "1_2_51"}) is False


def test_build_set_control_params_preserves_all_siblings() -> None:
    last = {
        "pow": "1",
        "mode": "3",
        "stemp": "24.5",
        "shum": "50",
        "f_rate": "5",
        "f_dir": "1",
    }
    params = build_set_control_params(last, {"stemp": "26.0"})
    assert list(params.keys()) == list(CONTROL_FIELDS)
    assert params == {
        "pow": "1",
        "mode": "3",
        "stemp": "26.0",
        "shum": "50",
        "f_rate": "5",
        "f_dir": "1",
    }

    # Switching out of fan mode where stemp is "--" recovers numeric fallback.
    fan_state = {"pow": "1", "mode": "6", "stemp": "--", "b_stemp": "23.0", "shum": "0", "f_rate": "A", "f_dir": "0"}
    to_cool = build_set_control_params(fan_state, {"mode": "3"})
    assert to_cool["stemp"] == "23.0"
    assert to_cool["mode"] == "3"


@pytest.mark.asyncio
async def test_http_chunked_response_framing() -> None:
    reader = asyncio.StreamReader()
    body = b"ret=OK,pow=1,mode=3,stemp=24.0,shum=0,f_rate=A,f_dir=0"
    chunk = f"{len(body):x}\r\n".encode("ascii") + body + b"\r\n0\r\n\r\n"
    raw = (
        b"HTTP/1.1 200 OK\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"Content-Type: text/plain\r\n\r\n"
        + chunk
    )
    reader.feed_data(raw)
    reader.feed_eof()
    status, headers, decoded = await read_http_response(reader)
    assert status == 200
    assert headers["transfer-encoding"] == "chunked"
    assert decoded == body

    req = build_http_get_request("192.0.2.10", "/common/basic_info", headers={"X-Daikin-uuid": "u1"})
    assert b"GET /common/basic_info HTTP/1.1\r\n" in req
    assert b"X-Daikin-uuid: u1\r\n" in req


class _FakeUdpResponder(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None
        self.received: list[tuple[bytes, tuple[str, int]]] = []

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.received.append((data, addr))
        if data == UDP_DISCOVERY_PAYLOAD and self.transport is not None:
            reply = (
                f"ret=OK,type=aircon,reg=eu,dst=1,ver=1_2_51,name=Living%20Room,"
                f"port={UDP_DISCOVERY_PORT},mac=AABBCCDDEEFF"
            ).encode()
            self.transport.sendto(reply, addr)


@pytest.mark.asyncio
async def test_udp_30050_discovery() -> None:
    loop = asyncio.get_running_loop()
    transport, responder = await loop.create_datagram_endpoint(
        _FakeUdpResponder,
        local_addr=("127.0.0.1", 0),
    )
    udp_port = transport.get_extra_info("sockname")[1]
    try:
        found = await async_discover_daikin(hosts=("127.0.0.1",), timeout=0.15, port=udp_port)
    finally:
        transport.close()

    assert responder.received
    assert responder.received[0][0] == UDP_DISCOVERY_PAYLOAD
    assert len(found) == 1
    dev = found[0]
    assert dev.host == "127.0.0.1"
    assert dev.mac == "AABBCCDDEEFF"
    assert dev.name == "Living Room"
    assert dev.variant == VARIANT_BRP069
    assert dev.unsupported is False


def _format_kv(data: dict[str, str]) -> bytes:
    return ",".join(f"{k}={v}" for k, v in data.items()).encode("utf-8")


async def _start_fake_daikin_server(
    *,
    airbase: bool = False,
    require_uuid: str = "",
    register_key: str = "",
):
    basic = {
        "ret": "OK",
        "type": "airbase" if airbase else "aircon",
        "reg": "au" if airbase else "eu",
        "ver": "1_2_51",
        "name": "%E5%AE%A2%E5%8E%85%E7%A9%BA%E8%B0%83",
        "mac": "AA:BB:CC:DD:EE:FF" if airbase else "AABBCCDDEEFF",
    }
    control = (
        {"ret": "OK", "pow": "1", "mode": "2", "stemp": "24", "shum": "0", "f_rate": "3", "f_dir": "0"}
        if airbase
        else {"ret": "OK", "pow": "1", "mode": "3", "stemp": "24.5", "shum": "45", "f_rate": "5", "f_dir": "1"}
    )
    sensor = (
        {"ret": "OK", "htemp": "25.0", "hhum": "-", "otemp": "-"}
        if airbase
        else {"ret": "OK", "htemp": "26.0", "hhum": "52", "otemp": "31.5", "err": "0", "cmpfreq": "42"}
    )
    prefix = "/skyfi" if airbase else ""
    registered_uuids: set[str] = set()
    calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await reader.readuntil(b"\r\n\r\n")
            lines = raw.decode("iso-8859-1").splitlines()
            target = lines[0].split(" ")[1]
            headers: dict[str, str] = {}
            for line in lines[1:]:
                k, sep, v = line.partition(":")
                if sep:
                    headers[k.strip().lower()] = v.strip()

            parsed_url = urlsplit(target)
            path = parsed_url.path
            query = {k: vals[0] for k, vals in parse_qs(parsed_url.query, keep_blank_values=True).items()}
            calls.append((path, query, headers))

            def send(status: int, reason: str, body: bytes) -> None:
                resp = (
                    f"HTTP/1.1 {status} {reason}\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii") + body
                writer.write(resp)

            if path == "/common/register_terminal" and register_key:
                if query.get("key") == register_key and query.get("uuid"):
                    registered_uuids.add(query["uuid"])
                    send(200, "OK", b"ret=OK")
                else:
                    send(200, "OK", b"ret=PARAM NG")
                await writer.drain()
                return

            if require_uuid:
                got_uuid = headers.get("x-daikin-uuid", "")
                if got_uuid != require_uuid or (register_key and got_uuid not in registered_uuids):
                    send(403, "Forbidden", b"ret=NG")
                    await writer.drain()
                    return

            if airbase and not path.startswith("/skyfi/"):
                send(404, "Not Found", b"")
                await writer.drain()
                return

            if path == f"{prefix}/common/basic_info":
                send(200, "OK", _format_kv(basic))
            elif path == f"{prefix}/aircon/get_control_info":
                send(200, "OK", _format_kv(control))
            elif path == f"{prefix}/aircon/get_sensor_info":
                send(200, "OK", _format_kv(sensor))
            elif path == f"{prefix}/aircon/set_control_info":
                # Real Daikin firmware rejects requests missing any of the 6 sibling parameters.
                if not all(field in query for field in CONTROL_FIELDS):
                    send(200, "OK", b"ret=PARAM NG")
                else:
                    for field in CONTROL_FIELDS:
                        control[field] = query[field]
                    send(200, "OK", b"ret=OK,adv=")
            else:
                send(404, "Not Found", b"")
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, control, calls


@pytest.mark.asyncio
async def test_brp069_probe_client_and_sibling_preservation() -> None:
    server, port, control, calls = await _start_fake_daikin_server(airbase=False)
    try:
        probe = await probe_daikin_lan("127.0.0.1", port=port, timeout=2.0)
        assert probe["reachable"] is True
        assert probe["variant"] == VARIANT_BRP069
        assert probe["mac"] == "AABBCCDDEEFF"
        assert probe["name"] == "客厅空调"
        assert probe["model"] == MODEL
        assert probe["control_info"]["stemp"] == "24.5"
        assert probe["sensor_info"]["otemp"] == "31.5"

        client = DaikinLanClient(DaikinConfig(host="127.0.0.1", port=port))
        await client.get_control_info()
        sent = await client.set_control_info({"stemp": "22.0"})
        assert sent == {
            "pow": "1",
            "mode": "3",
            "stemp": "22.0",
            "shum": "45",
            "f_rate": "5",
            "f_dir": "1",
        }
        assert control["stemp"] == "22.0"
        assert control["f_rate"] == "5"
        set_calls = [q for p, q, _ in calls if p == "/aircon/set_control_info"]
        assert len(set_calls) == 1
        assert set(set_calls[0]) >= set(CONTROL_FIELDS)
    finally:
        server.close()
        await server.wait_closed()

    bad = await probe_daikin_lan("127.0.0.1", port=1, timeout=0.3)
    assert bad["reachable"] is False


@pytest.mark.asyncio
async def test_airbase_skyfi_fallback_and_mode_mapping() -> None:
    server, port, control, calls = await _start_fake_daikin_server(airbase=True)
    try:
        client = DaikinLanClient(DaikinConfig(host="127.0.0.1", port=port))
        merged = await client.refresh()
        assert client.variant == VARIANT_AIRBASE
        assert any(p == "/common/basic_info" for p, _, _ in calls)
        assert any(p == "/skyfi/common/basic_info" for p, _, _ in calls)

        conv = DaikinConverter()
        info = device_info(
            "AABBCCDDEEFF",
            host="127.0.0.1",
            mac="AABBCCDDEEFF",
            variant=VARIANT_AIRBASE,
        )
        pvs, _ = conv.decode(merged, device=info)
        by_prop = {(pv.key.siid, pv.key.piid): pv.value for pv in pvs}
        # Airbase mode "2" = Cool (1), f_rate "3" = Medium (4).
        assert by_prop[ON] is True
        assert by_prop[MODE] == 1
        assert by_prop[FAN_LEVEL] == 4
        assert by_prop[TARGET_TEMP] == 24.0
        assert by_prop[INDOOR_TEMP] == 25.0

        # Decode all Airbase mode wire values: 0=fan(3), 1=heat(4), 2=cool(1), 3=auto(0), 7=dry(2).
        for wire, canonical in (("0", 3), ("1", 4), ("2", 1), ("3", 0), ("7", 2)):
            decoded_props, _ = conv.decode({"pow": "1", "mode": wire}, device=info)
            decoded_map = {(pv.key.siid, pv.key.piid): pv.value for pv in decoded_props}
            assert decoded_map[MODE] == canonical

        # Write Heat (4) and High (6) via Airbase /skyfi/aircon/set_control_info.
        updates = conv.encode_set(
            info.did,
            [
                PropValue(PropKey(info.did, *MODE), 4),
                PropValue(PropKey(info.did, *FAN_LEVEL), 6),
                PropValue(PropKey(info.did, *TARGET_TEMP), 21.0),
            ],
            device=info,
        )
        await client.set_control_info(updates)
        assert control["mode"] == "1"
        assert control["f_rate"] == "5"
        assert control["stemp"] == "21"
        assert any(p == "/skyfi/aircon/set_control_info" for p, _, _ in calls)
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_brp072c_uuid_header_and_terminal_registration() -> None:
    server, port, _control, calls = await _start_fake_daikin_server(
        airbase=False,
        require_uuid="daikin-test-uuid",
        register_key="9876",
    )
    try:
        cfg = DaikinConfig(
            host="127.0.0.1",
            port=port,
            uuid="daikin-test-uuid",
            key="9876",
            use_ssl=False,
        )
        client = DaikinLanClient(cfg)
        basic = await client.get_basic_info()
        assert basic["mac"] == "AABBCCDDEEFF"
        assert any(p == "/common/register_terminal" for p, _, _ in calls)
        assert any(h.get("x-daikin-uuid") == "daikin-test-uuid" for _, _, h in calls)

        ssl_cfg = DaikinConfig(host="192.0.2.20", port=443, uuid="u2")
        assert DaikinLanClient(ssl_cfg).use_ssl is True
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_daikin_transport_bus_hub_and_entities() -> None:
    server, port, control, _calls = await _start_fake_daikin_server(airbase=False)
    try:
        bus = EventBus()
        specs = SpecLoader(fetcher=None)
        tr = DaikinTransport(
            bus,
            [DaikinConfig(host="127.0.0.1", port=port, mac="aa:bb:cc:dd:ee:ff", poll_interval=10.0)],
            spec_loader=specs,
        )
        hub = Hub(bus, TransportRouter([tr], bus), spec_loader=specs)
        hub.start()

        dev_events: list = []
        avail_events: list = []
        prop_events: list = []
        bus.subscribe(DEVICES, dev_events.append)
        bus.subscribe(AVAILABILITY, avail_events.append)
        bus.subscribe(PROP, prop_events.append)

        await tr.start()
        did = f"{DID_PREFIX}AABBCCDDEEFF"
        assert tr.can_reach(did)
        assert len(dev_events) == 1
        assert hub.device(did) is not None
        assert hub.device(did).urn == URN

        # On-demand read polls device and populates all climate + sensor properties.
        pvs = await tr.get_props(
            [
                PropKey(did, *ON),
                PropKey(did, *MODE),
                PropKey(did, *TARGET_TEMP),
                PropKey(did, *TARGET_HUMIDITY),
                PropKey(did, *FAN_LEVEL),
                PropKey(did, *SWING),
                PropKey(did, *INDOOR_TEMP),
                PropKey(did, *INDOOR_HUMIDITY),
                PropKey(did, *OUTDOOR_TEMP),
            ]
        )
        assert [p.value for p in pvs] == [True, 1, 24.5, 45, 4, 1, 26.0, 52.0, 31.5]
        assert any(ev[0] == did and ev[1] is True for ev in avail_events)
        assert tr.has_push(did)

        # Optimistic pending + full-field write.
        res = await tr.set_props(
            [
                PropValue(PropKey(did, *MODE), 4),
                PropValue(PropKey(did, *TARGET_TEMP), 27.0),
            ]
        )
        assert [r.code for r in res] == [0, 0]
        assert control["pow"] == "1"
        assert control["mode"] == "4"
        assert control["stemp"] == "27.0"
        assert control["shum"] == "45"
        assert control["f_rate"] == "5"
        assert control["f_dir"] == "1"
        assert any(pv.key == PropKey(did, *TARGET_TEMP) and pv.value == 27.0 for pv in prop_events)

        # Verify SPEC_DOC maps cleanly to a UniHome CLIMATE entity.
        entities = build_entities(parse_spec(SPEC_DOC), MODEL, hide_non_standard=False)
        climate = next(e for e in entities if e.platform is EntityPlatform.CLIMATE)
        assert climate.options["hvac_modes"] == ["Auto", "Cool", "Dry", "Fan", "Heat"]
        assert "Quiet" in climate.options["fan_modes"]
        assert climate.options["temp_range"] == (16.0, 32.0, 0.5)
        assert "current_temperature" in climate.props
        assert "current_humidity" in climate.props
        assert "target_humidity" in climate.props
        assert "swing" in climate.props

        snap = tr.snapshot()
        assert snap["devices"][0]["did"] == did
        await tr.stop()
    finally:
        server.close()
        await server.wait_closed()


def test_daikin_platform_registry_and_entry_options() -> None:
    plat = DaikinPlatform()
    assert plat.name == "daikin"
    assert plat.title == "Daikin"
    assert plat.handles(MODEL)
    assert plat.converter_for(MODEL) is not None

    reg = PlatformRegistry()
    reg.register(plat)
    assert reg.for_model(MODEL) is not None

    assert entry_platform_options({}) is None
    assert entry_platform_options({"daikin": {"enabled": False, "host": "192.0.2.10"}}) is None
    assert entry_platform_options({"daikin": {"devices": []}}) is None

    opts = entry_platform_options(
        {
            "daikin": {
                "enabled": True,
                "devices": [
                    {"host": "192.0.2.10", "mac": "aabbccddeeff", "name": "Bedroom AC"},
                    {"host": "192.0.2.11", "enabled": False},
                ],
            }
        }
    )
    assert opts == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "192.0.2.10",
                    "port": 80,
                    "mac": "aabbccddeeff",
                    "name": "Bedroom AC",
                }
            ]
        },
    }

    rep = build_platform_transports(reg, {"daikin": opts}, EventBus())
    assert not rep.errors
    assert len(rep.transports) == 1
    tr = rep.transports[0].transport
    assert isinstance(tr, DaikinTransport)
    devs = asyncio.run(tr.list_devices())
    assert [d.did for d in devs] == [f"{DID_PREFIX}AABBCCDDEEFF"]

    # Discovery gating: inactive by default unless allow_active=True.
    assert asyncio.run(plat.discover(DiscoveryContext(allow_active=False))) == []
