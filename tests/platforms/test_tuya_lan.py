"""Tests for Tuya Local LAN discovery, v3.1..v3.5 crypto/framing, converters, and transport."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import hmac
import os
from typing import Any

import pytest

from unihome.core.bus import DEVICES, PROP, EventBus
from unihome.core.entities import Platform as EntityPlatform, build_entities
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import PropKey, PropValue
from unihome.platforms.registry import PlatformRegistry
from unihome.platforms.tuya import (
    CLIMATE_SPEC_DOC,
    COVER_SPEC_DOC,
    MODEL_CLIMATE,
    MODEL_COVER,
    MODEL_SWITCH,
    SWITCH_SPEC_DOC,
    TuyaCoverConverter,
    TuyaDeviceConfig,
    TuyaLanClient,
    TuyaPlatform,
    TuyaTransport,
    async_discover_tuya,
    entry_platform_options,
    probe_tuya_lan,
)
from unihome.platforms.tuya.crypto import (
    UDP_KEY,
    coerce_local_key,
    derive_session_key,
    hmac_sha256,
)
from unihome.platforms.tuya.protocol import (
    CONTROL,
    CONTROL_NEW,
    DP_QUERY,
    DP_QUERY_NEW,
    HEART_BEAT,
    PREFIX_55AA,
    PREFIX_6699,
    PROTOCOL_33_HEADER,
    SESS_KEY_NEG_FINISH,
    SESS_KEY_NEG_RESP,
    SESS_KEY_NEG_START,
    STATUS,
    TuyaProtocolError,
    decode_command_frame,
    decode_udp_beacon,
    encode_command_frame,
    encode_udp_beacon,
    parse_dps_payload,
    unpack_frame,
)

TEST_LOCAL_KEY = "0123456789abcdef"  # 16-byte fake test key
TEST_DEV_ID = "bf0123456789abcdef01"


def test_udp_key_and_beacon_decode_6666_and_6667() -> None:
    assert UDP_KEY == hashlib.md5(b"yGAdlopoPVldABfn").digest()

    plain_beacon = {"ip": "192.0.2.10", "gwId": "gw-31", "productKey": "pk31", "version": "3.1", "active": 2}
    raw_6666 = encode_udp_beacon(plain_beacon, encrypted=False, prefix=0)
    assert decode_udp_beacon(raw_6666) == plain_beacon

    framed_6666 = encode_udp_beacon(plain_beacon, encrypted=False, prefix=PREFIX_55AA)
    assert decode_udp_beacon(framed_6666) == plain_beacon

    enc_beacon_33 = {"ip": "192.0.2.20", "gwId": "gw-33", "productKey": "pk33", "version": "3.3", "active": 2}
    pkt_6667_55aa = encode_udp_beacon(enc_beacon_33, encrypted=True, prefix=PREFIX_55AA)
    assert pkt_6667_55aa.startswith(b"\x00\x00\x55\xaa")
    assert b"pk33" not in pkt_6667_55aa
    assert decode_udp_beacon(pkt_6667_55aa) == enc_beacon_33

    enc_beacon_35 = {"ip": "192.0.2.35", "gwId": "gw-35", "productKey": "pk35", "version": "3.5", "active": 2}
    pkt_6667_6699 = encode_udp_beacon(
        enc_beacon_35,
        encrypted=True,
        prefix=PREFIX_6699,
        iv=b"0123456789ab",
    )
    assert pkt_6667_6699.startswith(b"\x00\x00\x66\x99")
    assert b"pk35" not in pkt_6667_6699
    assert decode_udp_beacon(pkt_6667_6699) == enc_beacon_35


async def test_async_discover_tuya_udp_6666_6667_and_bind_conflict() -> None:
    pkt_6666 = encode_udp_beacon(
        {"ip": "192.0.2.10", "gwId": "dev6666", "productKey": "pk_a", "version": "3.1", "active": 2},
        encrypted=False,
        prefix=0,
    )
    pkt_6667 = encode_udp_beacon(
        {"ip": "192.0.2.11", "gwId": "dev6667", "productKey": "pk_b", "version": "3.3", "active": 2},
        encrypted=True,
        prefix=PREFIX_55AA,
    )

    class _FakeTransport:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    async def fake_endpoint(proto_factory: Any, *, local_addr: tuple[str, int]) -> tuple[Any, Any]:
        proto = proto_factory()
        tr = _FakeTransport()
        port = local_addr[1]
        if port == 6666:
            proto.datagram_received(pkt_6666, ("192.0.2.10", 6666))
        elif port == 6667:
            proto.datagram_received(pkt_6667, ("192.0.2.11", 6667))
        return tr, proto

    found = await async_discover_tuya(timeout=0.01, create_datagram_endpoint=fake_endpoint)
    assert [(d.ip, d.gw_id, d.product_key, d.version, d.active) for d in found] == [
        ("192.0.2.10", "dev6666", "pk_a", "3.1", 2),
        ("192.0.2.11", "dev6667", "pk_b", "3.3", 2),
    ]

    async def conflict_6666(proto_factory: Any, *, local_addr: tuple[str, int]) -> tuple[Any, Any]:
        if local_addr[1] == 6666:
            raise OSError(errno.EADDRINUSE, "Address already in use")
        return await fake_endpoint(proto_factory, local_addr=local_addr)

    partial = await async_discover_tuya(timeout=0.01, create_datagram_endpoint=conflict_6666)
    assert [d.gw_id for d in partial] == ["dev6667"]

    async def all_bound(_proto_factory: Any, *, local_addr: tuple[str, int]) -> tuple[Any, Any]:
        raise OSError(errno.EADDRINUSE, f"port {local_addr[1]} already bound")

    assert await async_discover_tuya(timeout=0.01, create_datagram_endpoint=all_bound) == []


def test_protocol_framing_v31_v33_v34_v35_and_tamper_rejection() -> None:
    key = coerce_local_key(TEST_LOCAL_KEY)

    # v3.1 CONTROL uses "3.1" + md5[8:24] + base64(AES-ECB)
    pkt31 = encode_command_frame("3.1", 1, CONTROL, {"dps": {"1": True}}, local_key=key)
    raw31, _ = unpack_frame(pkt31, has_retcode=False)
    assert raw31.payload.startswith(b"3.1")
    dec31, consumed31 = decode_command_frame(pkt31, version="3.1", local_key=key, has_retcode=False)
    assert consumed31 == len(pkt31)
    assert parse_dps_payload(dec31.payload) == {"1": True}

    # v3.3 adds 15-byte "3.3\x00..." header on CONTROL, omits it on DP_QUERY, and verifies CRC32
    pkt33_ctrl = encode_command_frame("3.3", 2, CONTROL, {"dps": {"1": False}}, local_key=key)
    raw33_ctrl, _ = unpack_frame(pkt33_ctrl, has_retcode=False)
    assert raw33_ctrl.payload.startswith(PROTOCOL_33_HEADER)
    dec33_ctrl, _ = decode_command_frame(pkt33_ctrl, version="3.3", local_key=key, has_retcode=False)
    assert parse_dps_payload(dec33_ctrl.payload) == {"1": False}

    pkt33_q = encode_command_frame("3.3", 3, DP_QUERY, {"gwId": TEST_DEV_ID}, local_key=key)
    raw33_q, _ = unpack_frame(pkt33_q, has_retcode=False)
    assert not raw33_q.payload.startswith(PROTOCOL_33_HEADER)

    bad_crc = pkt33_ctrl[:-5] + bytes([pkt33_ctrl[-5] ^ 0xFF]) + pkt33_ctrl[-4:]
    with pytest.raises(TuyaProtocolError, match="CRC32"):
        decode_command_frame(bad_crc, version="3.3", local_key=key, has_retcode=False)

    # v3.4 uses derived session_key + HMAC-SHA256 trailer
    c_nonce = b"\x11" * 16
    d_nonce = b"\x22" * 16
    skey34 = derive_session_key(key, c_nonce, d_nonce, version="3.4")
    pkt34 = encode_command_frame(
        "3.4",
        4,
        CONTROL_NEW,
        {"protocol": 5, "t": 1, "data": {"dps": {"1": True}}},
        local_key=key,
        session_key=skey34,
    )
    dec34, _ = decode_command_frame(
        pkt34, version="3.4", local_key=key, session_key=skey34, has_retcode=False
    )
    assert parse_dps_payload(dec34.payload) == {"1": True}

    bad_hmac = pkt34[:20] + bytes([pkt34[20] ^ 0x01]) + pkt34[21:]
    with pytest.raises(TuyaProtocolError, match="HMAC-SHA256"):
        decode_command_frame(
            bad_hmac, version="3.4", local_key=key, session_key=skey34, has_retcode=False
        )

    # v3.5 uses 0x6699..0x9966 with 12-byte IV + AES-128-GCM (AAD = header[4:18]) + 16-byte tag
    skey35 = derive_session_key(key, c_nonce, d_nonce, version="3.5")
    pkt35 = encode_command_frame(
        "3.5",
        5,
        CONTROL_NEW,
        {"protocol": 5, "t": 1, "data": {"dps": {"2": 24}}},
        local_key=key,
        session_key=skey35,
        iv=b"abcdefghijkl",
    )
    assert pkt35.startswith(b"\x00\x00\x66\x99")
    assert pkt35.endswith(b"\x00\x00\x99\x66")
    dec35, _ = decode_command_frame(
        pkt35, version="3.5", local_key=key, session_key=skey35, has_retcode=False
    )
    assert dec35.iv == b"abcdefghijkl"
    assert parse_dps_payload(dec35.payload) == {"2": 24}

    # Mutating seqno in header[4:18] must fail GCM AAD authentication
    tampered_aad = pkt35[:8] + bytes([pkt35[8] ^ 0x01]) + pkt35[9:]
    with pytest.raises(TuyaProtocolError, match="GCM"):
        decode_command_frame(
            tampered_aad, version="3.5", local_key=key, session_key=skey35, has_retcode=False
        )


class _FakeTuyaServer:
    """In-memory async TCP 6668 server implementing Tuya v3.3, v3.4, and v3.5."""

    def __init__(
        self,
        *,
        version: str,
        local_key: str,
        initial_dps: dict[str, Any],
        bad_neg_hmac: bool = False,
    ) -> None:
        self.version = version
        self.local_key = coerce_local_key(local_key)
        self.state: dict[str, Any] = dict(initial_dps)
        self.bad_neg_hmac = bad_neg_hmac
        self.server: asyncio.AbstractServer | None = None
        self.port: int = 0
        self.received_cmds: list[int] = []
        self.negotiated_keys: list[bytes] = []
        self._writers: list[tuple[asyncio.StreamWriter, bytes | None]] = []

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        for writer, _skey in list(self._writers):
            writer.close()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def push_status(self, dps: dict[str, Any]) -> None:
        self.state.update(dps)
        for writer, skey in list(self._writers):
            pkt = encode_command_frame(
                self.version,
                0,
                STATUS,
                {"dps": dict(dps)},
                local_key=self.local_key,
                session_key=skey,
                retcode=0,
            )
            writer.write(pkt)
            await writer.drain()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        session_key: bytes | None = None
        client_nonce = b""
        device_nonce = os.urandom(16)
        entry = (writer, None)
        self._writers.append(entry)
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while buf:
                    try:
                        frame, consumed = decode_command_frame(
                            buf,
                            version=self.version,
                            local_key=self.local_key,
                            session_key=session_key,
                            has_retcode=False,
                        )
                    except Exception as exc:
                        if type(exc).__name__ == "IncompleteFrameError":
                            break
                        raise
                    del buf[:consumed]
                    self.received_cmds.append(frame.cmd)

                    if frame.cmd == SESS_KEY_NEG_START:
                        client_nonce = frame.payload[:16]
                        mac = hmac_sha256(self.local_key, client_nonce)
                        if self.bad_neg_hmac:
                            mac = bytes([mac[0] ^ 0xFF]) + mac[1:]
                        rsp = encode_command_frame(
                            self.version,
                            frame.seqno,
                            SESS_KEY_NEG_RESP,
                            device_nonce + mac,
                            local_key=self.local_key,
                            retcode=0,
                        )
                        writer.write(rsp)
                        await writer.drain()
                    elif frame.cmd == SESS_KEY_NEG_FINISH:
                        expected = hmac_sha256(self.local_key, device_nonce)
                        assert hmac.compare_digest(frame.payload[:32], expected)
                        session_key = derive_session_key(
                            self.local_key,
                            client_nonce,
                            device_nonce,
                            version=self.version,
                        )
                        self.negotiated_keys.append(session_key)
                        idx = self._writers.index(entry)
                        entry = (writer, session_key)
                        self._writers[idx] = entry
                    elif frame.cmd in (DP_QUERY, DP_QUERY_NEW):
                        rsp = encode_command_frame(
                            self.version,
                            frame.seqno,
                            frame.cmd,
                            {"dps": dict(self.state)},
                            local_key=self.local_key,
                            session_key=session_key,
                            retcode=0,
                        )
                        writer.write(rsp)
                        await writer.drain()
                    elif frame.cmd in (CONTROL, CONTROL_NEW):
                        dps = parse_dps_payload(frame.payload)
                        self.state.update(dps)
                        ack = encode_command_frame(
                            self.version,
                            frame.seqno,
                            frame.cmd,
                            b"",
                            local_key=self.local_key,
                            session_key=session_key,
                            retcode=0,
                        )
                        writer.write(ack)
                        await writer.drain()
                    elif frame.cmd == HEART_BEAT:
                        hb = encode_command_frame(
                            self.version,
                            frame.seqno,
                            HEART_BEAT,
                            b"",
                            local_key=self.local_key,
                            session_key=session_key,
                            retcode=0,
                        )
                        writer.write(hb)
                        await writer.drain()
        finally:
            with contextlib.suppress(ValueError):
                self._writers.remove(entry)
            writer.close()


@pytest.mark.parametrize("version", ["3.3", "3.4", "3.5"])
async def test_client_and_probe_roundtrip_v33_v34_v35(version: str) -> None:
    srv = _FakeTuyaServer(
        version=version,
        local_key=TEST_LOCAL_KEY,
        initial_dps={"1": True, "18": 450, "19": 990, "20": 2205},
    )
    await srv.start()
    try:
        probe = await probe_tuya_lan("127.0.0.1", TEST_DEV_ID, TEST_LOCAL_KEY, version=version, port=srv.port)
        assert probe["reachable"] is True
        assert probe["dps"] == {"1": True, "18": 450, "19": 990, "20": 2205}

        pushed: list[tuple[dict[str, Any], bool]] = []
        cfg = TuyaDeviceConfig(
            host="127.0.0.1",
            device_id=TEST_DEV_ID,
            local_key=TEST_LOCAL_KEY,
            port=srv.port,
            version=version,
            heartbeat_interval=0.0,
        )
        client = TuyaLanClient(cfg, on_dps=lambda dps, is_push: pushed.append((dict(dps), is_push)))
        await client.connect()
        try:
            dps = await client.dp_query()
            assert dps["1"] is True

            if version in ("3.4", "3.5"):
                assert SESS_KEY_NEG_START in srv.received_cmds
                assert SESS_KEY_NEG_FINISH in srv.received_cmds
                assert client.session_key is not None
                assert client.session_key == srv.negotiated_keys[-1]

            await client.set_dps({"1": False, "2": True})
            assert srv.state["1"] is False
            assert srv.state["2"] is True

            await client.heartbeat()
            assert HEART_BEAT in srv.received_cmds

            await srv.push_status({"19": 1234})
            await asyncio.sleep(0.05)
            assert any(d == {"19": 1234} and is_push for d, is_push in pushed)
        finally:
            await client.close()
    finally:
        await srv.close()


async def test_v34_rejects_invalid_server_hmac() -> None:
    srv = _FakeTuyaServer(
        version="3.4",
        local_key=TEST_LOCAL_KEY,
        initial_dps={"1": True},
        bad_neg_hmac=True,
    )
    await srv.start()
    try:
        probe = await probe_tuya_lan("127.0.0.1", TEST_DEV_ID, TEST_LOCAL_KEY, version="3.4", port=srv.port)
        assert probe["reachable"] is False
        assert "HMAC" in probe["error"]
    finally:
        await srv.close()


def test_models_entities_registry_and_entry_options() -> None:
    sw_ents = build_entities(parse_spec(SWITCH_SPEC_DOC), MODEL_SWITCH)
    sw_switches = [e for e in sw_ents if e.platform is EntityPlatform.SWITCH]
    sw_sensors = {e.device_class: e for e in sw_ents if e.platform is EntityPlatform.SENSOR}
    assert len(sw_switches) == 4
    assert {"current", "power", "voltage"} <= set(sw_sensors)

    cl_ents = build_entities(parse_spec(CLIMATE_SPEC_DOC), MODEL_CLIMATE)
    cl_primary = [e for e in cl_ents if e.platform is EntityPlatform.CLIMATE]
    assert len(cl_primary) == 1
    assert set(cl_primary[0].props) >= {
        "on",
        "mode",
        "target_temperature",
        "current_temperature",
        "fan_level",
    }

    cv_ents = build_entities(parse_spec(COVER_SPEC_DOC), MODEL_COVER)
    cv_primary = [e for e in cv_ents if e.platform is EntityPlatform.COVER]
    assert len(cv_primary) == 1
    assert cv_primary[0].options["motor_values"] == {"open": 0, "stop": 1, "close": 2}

    cover_conv = TuyaCoverConverter()
    pvs, _ = cover_conv.decode({"1": "open", "2": 80, "3": 65})
    assert {(p.key.siid, p.key.piid): p.value for p in pvs} == {
        (2, 1): 0,
        (2, 2): 80,
        (2, 3): 65,
    }
    assert cover_conv.encode_set(
        f"tuya:{TEST_DEV_ID}",
        [PropValue(PropKey(f"tuya:{TEST_DEV_ID}", 2, 1), 2), PropValue(PropKey(f"tuya:{TEST_DEV_ID}", 2, 2), 30)],
    ) == {"1": "close", "2": 30}

    reg = PlatformRegistry()
    plat = reg.register(TuyaPlatform())
    assert plat.name == "tuya"
    assert plat.title == "Tuya Local"
    assert reg.for_model(MODEL_SWITCH) is not None
    assert reg.for_model(MODEL_CLIMATE) is not None
    assert reg.for_model(MODEL_COVER) is not None

    assert entry_platform_options({}) is None
    assert entry_platform_options({"tuya": {"enabled": False, "host": "192.0.2.50", "device_id": "d1", "local_key": TEST_LOCAL_KEY}}) is None
    opts = entry_platform_options({
        "tuya": {
            "devices": [
                {"host": "192.0.2.50", "id": "d1", "key": TEST_LOCAL_KEY, "model": MODEL_CLIMATE, "version": "3.4"},
                {"host": "192.0.2.51", "id": "d2", "key": TEST_LOCAL_KEY, "enabled": False},
            ]
        }
    })
    assert opts == {
        "enabled": True,
        "transports": {
            "lan": [
                {
                    "host": "192.0.2.50",
                    "device_id": "d1",
                    "local_key": TEST_LOCAL_KEY,
                    "port": 6668,
                    "version": "3.4",
                    "model": MODEL_CLIMATE,
                }
            ]
        },
    }


async def test_tuya_transport_switch_and_climate() -> None:
    sw_srv = _FakeTuyaServer(
        version="3.3",
        local_key=TEST_LOCAL_KEY,
        initial_dps={"1": True, "2": False, "18": 1250, "19": 2750, "20": 2201},
    )
    cl_srv = _FakeTuyaServer(
        version="3.4",
        local_key=TEST_LOCAL_KEY,
        initial_dps={"1": True, "2": 24, "3": 26, "4": "cold", "5": "mid"},
    )
    await sw_srv.start()
    await cl_srv.start()
    try:
        bus = EventBus()
        specs = SpecLoader(fetcher=None)
        dev_events: list[Any] = []
        prop_events: list[PropValue] = []
        bus.subscribe(DEVICES, dev_events.append)
        bus.subscribe(PROP, prop_events.append)

        sw_cfg = TuyaDeviceConfig(
            host="127.0.0.1",
            device_id="sw001",
            local_key=TEST_LOCAL_KEY,
            port=sw_srv.port,
            version="3.3",
            model=MODEL_SWITCH,
            name="Office Plug",
            heartbeat_interval=0.0,
        )
        cl_cfg = TuyaDeviceConfig(
            host="127.0.0.1",
            device_id="ac001",
            local_key=TEST_LOCAL_KEY,
            port=cl_srv.port,
            version="3.4",
            model=MODEL_CLIMATE,
            name="Bedroom AC",
            heartbeat_interval=0.0,
        )
        tr = TuyaTransport(bus, [sw_cfg, cl_cfg], spec_loader=specs, poll_interval=30.0)
        await tr.start()
        try:
            sw_did = "tuya:sw001"
            cl_did = "tuya:ac001"
            assert len(dev_events) == 1
            assert tr.can_reach(sw_did)
            assert tr.can_reach(cl_did)

            # Switch query + telemetry scaling (1250 mA -> 1.25 A, 2750 -> 275.0 W, 2201 -> 220.1 V)
            sw_vals = await tr.get_props([
                PropKey(sw_did, 2, 1),
                PropKey(sw_did, 3, 1),
                PropKey(sw_did, 6, 1),
                PropKey(sw_did, 6, 2),
                PropKey(sw_did, 6, 3),
            ])
            assert [p.value for p in sw_vals] == [True, False, 1.25, 275.0, 220.1]
            assert tr.has_push(sw_did)

            # Switch control
            res = await tr.set_props([PropValue(PropKey(sw_did, 3, 1), True)])
            assert res[0].code == 0
            assert sw_srv.state["2"] is True

            # Switch unsolicited push
            await sw_srv.push_status({"19": 3100})
            await asyncio.sleep(0.05)
            p_power = await tr.get_props([PropKey(sw_did, 6, 2)])
            assert p_power[0].value == 310.0

            # Climate query + control over v3.4 session
            cl_vals = await tr.get_props([
                PropKey(cl_did, 2, 1),  # on
                PropKey(cl_did, 2, 2),  # mode: cold -> 1
                PropKey(cl_did, 2, 3),  # target_temperature
                PropKey(cl_did, 3, 1),  # fan_level: mid -> 2
                PropKey(cl_did, 4, 1),  # current_temperature
            ])
            assert [p.value for p in cl_vals] == [True, 1, 24.0, 2, 26.0]

            await tr.set_props([
                PropValue(PropKey(cl_did, 2, 2), 4),     # Heat -> "hot"
                PropValue(PropKey(cl_did, 2, 3), 27.0),  # target_temp -> 27
                PropValue(PropKey(cl_did, 3, 1), 3),     # High -> "high"
            ])
            assert cl_srv.state["4"] == "hot"
            assert cl_srv.state["2"] == 27
            assert cl_srv.state["5"] == "high"

            snap = tr.snapshot()
            assert TEST_LOCAL_KEY not in str(snap)
            assert all(d["has_local_key"] is True for d in snap["devices"])
        finally:
            await tr.stop()
    finally:
        await sw_srv.close()
        await cl_srv.close()
