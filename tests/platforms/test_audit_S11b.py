"""Regression tests for audit slice S11b (R1 and R2 findings across LAN IoT platforms)."""
from __future__ import annotations



import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.core.bus import PROP, EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms import _lan_common
from unihome.platforms._lan_common import BaseLanPlatformTransport, opt_int
from unihome.platforms.aqara.lan import AqaraLanConfig, AqaraLanTransport, UdpLanSocket
from unihome.platforms.broadlink.client import BroadlinkConfig, BroadlinkLanClient
from unihome.platforms.broadlink.protocol import (
    BROADLINK_PORT,
    PACKET_CMD,
    BroadlinkProtocolError,
    pack_packet,
    parse_plug_energy_response,
    parse_plug_power_response,
)
from unihome.platforms.esphome.config_manager import save_yaml_config
from unihome.platforms.esphome.manager import EspHomeManager, EspHomeNodeSpec, _raw_state_scalar
from unihome.platforms.esphome.native_client import CoverState
from unihome.platforms.hue.client import HueBridgeClient, HueConfig
from unihome.platforms.hue.converter import HueConverter
from unihome.platforms.hue.protocol import HueProtocolError
from unihome.platforms.hue.transport import HueTransport
from unihome.platforms.matter_bridge.client import _normalize_bridge_record
from unihome.platforms.matter_bridge.mapper import (
    BridgeFilter,
    EntitySnapshot,
    build_filter_preview,
    export_google_assistant_yaml,
    map_entities_to_endpoints,
)
from unihome.platforms.shelly.converter import LIGHT_ON, MODEL_LIGHT, PLUG_ON, ShellyConverter
from unihome.platforms.shelly.protocol import ShellyProtocolError, parse_shelly_info
from unihome.platforms.tuya import client as tuya_client_mod
from unihome.platforms.tuya import protocol as tuya_proto
from unihome.platforms.tuya.converter import TuyaSwitchConverter
from unihome.platforms.tuya.crypto import TuyaCryptoError, pkcs7_pad, pkcs7_unpad
from unihome.platforms.wiz.client import WizConfig, WizLanClient
from unihome.platforms.wiz.converter import WizConverter
from unihome.platforms.yeelight.client import YeelightConfig, YeelightLanClient
from unihome.platforms.yeelight.converter import YeelightConverter
from unihome.platforms.yeelight.transport import YeelightTransport
# ---------------------------------------------------------------------------
# _lan_common (R1[26], R1[224], R2[21], R2[33])
# ---------------------------------------------------------------------------


def test_opt_int_handles_inf_nan_and_overflow() -> None:
    assert opt_int(float("inf"), 7) == 7
    assert opt_int(float("-inf"), 7) == 7
    assert opt_int(float("nan"), 7) == 7
    assert opt_int(10**400, 7) == 7
    assert opt_int(float("inf"), 7, round_float=False) == 7
    assert opt_int(True, 7, allow_bool=False) == 7
    assert opt_int("12.6") == 13
def test_schedule_bg_closes_coro_when_no_running_loop() -> None:
    closed = False

    class _FakeCoro:
        def close(self) -> None:
            nonlocal closed
            closed = True

    class _Cfg:
        pass

    class _DummyTransport(BaseLanPlatformTransport):
        platform_name = "dummy"

        def __init__(self) -> None:
            self._init_configs(EventBus(), [], _Cfg)

    tr = _DummyTransport()
    tr._schedule_bg(_FakeCoro())
    assert closed is True
@pytest.mark.asyncio
async def test_set_props_rolls_back_optimistic_state_on_nonzero_code() -> None:
    class _Cfg:
        pass

    class _ErrTransport(BaseLanPlatformTransport):
        platform_name = "err_test"

        def __init__(self, bus: EventBus) -> None:
            self._init_configs(bus, [], _Cfg)
            self._dev1 = self._register_device(
                self._make_info("d:1", "m", "n"),
                meta={},
            )
            self._dev2 = self._register_device(
                self._make_info("d:2", "m", "n2"),
                meta={},
            )
            self._apply_reported(self._dev1, {(2, 1): False})
            self._apply_reported(self._dev2, {(2, 1): False})

        @staticmethod
        def _make_info(did: str, model: str, name: str):
            from unihome.core.types import DeviceInfo

            return DeviceInfo(did=did, model=model, name=name)

        async def _poll_device(self, dev: Any) -> None:
            self._apply_reported(dev, {(2, 1): False})

        async def _write_props(self, dev: Any, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
            if dev.info.did == "d:2":
                raise RuntimeError("boom")
            return {(pv.key.siid, pv.key.piid): -4001 for pv in items}

    bus = EventBus()
    seen: list[PropValue] = []
    bus.subscribe(PROP, seen.append)
    tr = _ErrTransport(bus)
    seen.clear()

    # Single device non-zero return code rolls back optimistic True -> False
    res1 = await tr.set_props([PropValue(PropKey("d:1", 2, 1), True)])
    assert res1[0].code == -4001
    assert tr._devices["d:1"].shown((2, 1)) is False
    assert [p.value for p in seen] == [True, False]

    # Multi-device gather BaseException fallback also rolls back
    seen.clear()
    res2 = await tr.set_props([
        PropValue(PropKey("d:1", 2, 1), True),
        PropValue(PropKey("d:2", 2, 1), True),
    ])
    assert {r.key.did: r.code for r in res2} == {"d:1": -4001, "d:2": -2}
    assert tr._devices["d:1"].shown((2, 1)) is False
    assert tr._devices["d:2"].shown((2, 1)) is False
    pairs = [(p.key.did, p.value) for p in seen]
    assert ("d:1", False) in pairs and ("d:2", False) in pairs
    assert [v for did, v in pairs if did == "d:1"] == [True, False]
    assert [v for did, v in pairs if did == "d:2"] == [True, False]
def test_r2_33_platform_inits_use_static_imports_and_removed_helpers() -> None:
    import unihome.net.engine as net_engine

    assert not hasattr(_lan_common, "make_platform_getattr")
    assert not hasattr(net_engine, "make_lazy_getattr")
    root = Path(__file__).resolve().parents[2] / "unihome" / "platforms"
    for name in ("aqara", "broadlink", "esphome", "hue", "matter_bridge", "shelly", "tplink", "tuya", "wiz", "yeelight"):
        src = (root / name / "__init__.py").read_text(encoding="utf-8")
        assert "make_platform_getattr" not in src
        assert "make_lazy_getattr" not in src
        mod = __import__(f"unihome.platforms.{name}", fromlist=["__all__"])
        for sym in mod.__all__:
            assert hasattr(mod, sym)
# ---------------------------------------------------------------------------
# Aqara (R1[127])
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aqara_shared_udp_port_and_start_cancel_cleanup() -> None:
    probe = UdpLanSocket("127.0.0.1", 0, join_multicast=False)
    await probe.open()
    port = probe._transport.get_extra_info("sockname")[1]
    await probe.close()

    sock_a = UdpLanSocket("127.0.0.1", port, join_multicast=False, peer_host="127.0.0.1")
    sock_b = UdpLanSocket("127.0.0.1", port, join_multicast=False, peer_host="127.0.0.1")
    got_a: list[dict[str, Any]] = []
    got_b: list[dict[str, Any]] = []
    sock_a.on_message(lambda m, _a: got_a.append(m))
    sock_b.on_message(lambda m, _a: got_b.append(m))
    await sock_a.open()
    await sock_b.open()
    try:
        assert sock_a._transport is sock_b._transport
        await sock_a.send({"cmd": "ping"}, ("127.0.0.1", port))
        for _ in range(30):
            if got_a and got_b:
                break
            await asyncio.sleep(0.01)
        assert got_a == [{"cmd": "ping"}]
        assert got_b == [{"cmd": "ping"}]
    finally:
        await sock_a.close()
        assert sock_b._transport is not None
        await sock_b.close()

    # Start cancellation cancels pending _read_initial tasks
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    class _SlowSock:
        def __init__(self) -> None:
            self.handler: Any = None
            self.closed = False

        def on_message(self, h: Any) -> None:
            self.handler = h

        async def open(self) -> None:
            pass

        async def send(self, msg: dict[str, Any], _addr: tuple[str, int]) -> None:
            if msg["cmd"] == "get_id_list":
                self.handler({"cmd": "get_id_list_ack", "sid": "hub1", "token": "0123456789abcdef", "data": '["s1"]'}, ("10.0.0.2", 9898))
            elif msg["cmd"] == "read":
                entered.set()

        async def close(self) -> None:
            self.closed = True

    tr = AqaraLanTransport(EventBus(), AqaraLanConfig(host="10.0.0.2", timeout=2.0), sock=_SlowSock())
    orig_read = tr._read

    async def _slow_read(sid: str) -> dict[str, Any]:
        entered.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return await orig_read(sid)

    tr._read = _slow_read  # type: ignore[method-assign]
    task = asyncio.create_task(tr.start())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    assert tr._bg_tasks == set()
# ---------------------------------------------------------------------------
# Broadlink (R1[128], DUP[2])
# ---------------------------------------------------------------------------


def test_broadlink_sp4_sp4b_malformed_and_overflow_raise_protocol_error() -> None:
    # SP4B with power: null
    sp4b_null = bytes.fromhex("1a00a5a55a5a0000010b0e0000007b22706f776572223a6e756c6c7d")
    with pytest.raises(BroadlinkProtocolError):
        parse_plug_power_response(0x5115, sp4b_null)
    with pytest.raises(BroadlinkProtocolError):
        parse_plug_energy_response(0x5115, sp4b_null)

    # SP4 with 10**309 overflow (0x7568 is an SP4 devtype)
    raw_json = b'{"pwr":1,"power":' + b"1" + b"0" * 309 + b"}"
    sp4_hdr = bytearray(0x0C)
    sp4_hdr[0x08:0x0C] = len(raw_json).to_bytes(4, "little")
    with pytest.raises(BroadlinkProtocolError):
        parse_plug_power_response(0x7568, bytes(sp4_hdr) + raw_json)
@pytest.mark.asyncio
async def test_broadlink_send_cmd_discards_stale_count_packets() -> None:
    key = b"0123456789abcdef"
    iv = bytes.fromhex("562e17996d093d28ddb3ba695a2e6f58")

    class _FakeDatagramTransport:
        def __init__(self, proto: Any) -> None:
            self.proto = proto

        def is_closing(self) -> bool:
            return False

        def get_extra_info(self, name: str) -> Any:
            return ("127.0.0.1", 12345) if name == "sockname" else None

        def sendto(self, data: bytes) -> None:
            req_count = int.from_bytes(data[0x28:0x2A], "little")
            stale = pack_packet(0x2711, PACKET_CMD, req_count ^ 1, "aabbccddeeff", 1, b"\x00" * 16, key=key, iv=iv)
            fresh = pack_packet(0x2711, PACKET_CMD, req_count, "aabbccddeeff", 1, b"\x01" * 16, key=key, iv=iv)
            self.proto.datagram_received(stale, ("127.0.0.1", BROADLINK_PORT))
            self.proto.datagram_received(fresh, ("127.0.0.1", BROADLINK_PORT))

        def close(self) -> None:
            pass

    async def fake_ep(proto_factory, **_kw):
        proto = proto_factory()
        tr = _FakeDatagramTransport(proto)
        proto.connection_made(tr)
        return tr, proto

    client = BroadlinkLanClient(
        BroadlinkConfig(host="127.0.0.1", mac="aa:bb:cc:dd:ee:ff", devtype=0x2711, timeout=0.5),
        create_endpoint=fake_ep,
    )
    client._authenticated = True
    client.session_id = 1
    client._session_key = key
    pkt = await client._send_cmd(b"\x01" * 16)
    assert pkt.payload[:16] == b"\x01" * 16
    await client.close()
# ---------------------------------------------------------------------------
# ESPHome (R1[44], R1[164], R1[224])
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_esphome_reconnect_wake_connect_and_execute_service_false(tmp_path: Path) -> None:
    class _HookClient:
        def __init__(self, spec: EspHomeNodeSpec) -> None:
            self.spec = spec
            self.connected = False
            self._connection: Any = object()
            self._on_disconnect: Any = None
            self.connect_calls = 0

        async def connect(self, login: bool = True) -> None:
            assert login is True
            self.connect_calls += 1
            self.connected = True
            self._connection = object()

        async def disconnect(self) -> None:
            self.connected = False
            self._connection = None

        async def device_info(self) -> Any:
            return SimpleNamespace(name=self.spec.name, friendly_name=self.spec.friendly_name)

        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            svc = SimpleNamespace(name="ping_svc", args=[])
            return [], [svc]

        def subscribe_states(self, _cb: Any) -> Any:
            return lambda: None

        async def execute_service(self, _svc: Any, _data: dict[str, Any]) -> bool:
            return False

    created: list[_HookClient] = []

    def factory(spec: EspHomeNodeSpec) -> _HookClient:
        c = _HookClient(spec)
        created.append(c)
        return c

    mgr = EspHomeManager(persistent=True, client_factory=factory, reconnect_retry_s=5.0)
    mgr.set_specs([EspHomeNodeSpec(node_id="n1", name="n1", friendly_name="N1", host="10.0.0.10")])
    await mgr.start_persistent()
    for _ in range(40):
        if mgr.is_connected("n1"):
            break
        await asyncio.sleep(0.01)
    assert mgr.is_connected("n1")

    # R1[164]: execute_service propagates False
    assert await mgr.execute_service("n1", "ping_svc", {}) is False

    # R1[164]: connect() in persistent mode does not tear down reconnect_logic
    rl_before = mgr._nodes["n1"].reconnect_logic
    snap = await mgr.connect("n1")
    assert snap["connected"] is True
    assert mgr._nodes["n1"].reconnect_logic is rl_before

    # R1[44]: underlying _connection loss blocks commands and snapshot immediately
    cli = created[0]
    cli._connection = None
    assert mgr.is_connected("n1") is False
    assert mgr.node_health("n1")["connected"] is False
    assert mgr.snapshot_node("n1")["connected"] is False
    with pytest.raises(RuntimeError, match="esphome_node_disconnected"):
        await mgr.send_switch("n1", 1, True)

    # R1[44]: on_disconnect wakes _SimpleReconnectLoop immediately (< 0.2s instead of 5s)
    cli.connected = False
    cli._on_disconnect("n1", "eof")
    for _ in range(40):
        if mgr._nodes["n1"].connected is False:
            break
        await asyncio.sleep(0.01)
    assert mgr._nodes["n1"].connected is False
    await mgr.async_close()

    # R1[224]: _raw_state_scalar supports CoverState and save_yaml_config runs concurrently cleanly
    assert _raw_state_scalar(CoverState(key=1, position=0.75, current_operation=1)) == 0.75
    r1, r2 = await asyncio.gather(
        save_yaml_config(str(tmp_path), "node.yaml", "esphome:\n  name: a\n"),
        save_yaml_config(str(tmp_path), "node.yaml", "esphome:\n  name: b\n"),
    )
    assert r1["ok"] is True and r2["ok"] is True
# ---------------------------------------------------------------------------
# Hue (R1[131], R2[1])
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hue_converter_malformed_and_transport_event_isolation() -> None:
    conv = HueConverter()
    # R2[1] repros
    assert conv.decode({"color_temperature": {"mirek": []}}) == ([], [])
    assert conv.decode({"color_temperature": {"mirek": ""}}) == ([], [])
    assert conv.decode({"dimming": {"brightness": float("nan")}, "color": {"xy": {"x": True, "y": float("inf")}}}) == ([], [])
    assert conv.decode({"state": {"on": True, "bri": [], "ct": "", "xy": [float("inf"), 0.5]}}) != ([], [])

    bus = EventBus()
    tr = HueTransport(bus, HueConfig(host="127.0.0.1", key="k", use_ssl=False))
    assert not hasattr(tr, "_sync_lock")
    tr._started = True
    cfg, cli = tr._bridges[0]
    tr._upsert_light(cfg, cli, {"id": "l1", "on": {"on": False}})
    # Isolate per-event decode failure without aborting stream
    await tr._on_bridge_events(
        cfg,
        cli,
        [
            {"type": "update", "data": [{"id": "l1", "type": "light", "on": {"on": True}, "color_temperature": {"mirek": []}}]},
        ],
    )
    assert tr._devices["hue:l1"].shown((2, 1)) is True
@pytest.mark.asyncio
async def test_hue_set_light_state_probes_version_and_sse_unsupported_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, Any]] = []
    client = HueBridgeClient(HueConfig(host="127.0.0.1", key="k", use_ssl=False))

    async def fake_request_json(_self: HueBridgeClient, method: str, path: str, *, json_body: Any = None, **_kw):
        calls.append((method, path, json_body))
        if method == "GET" and path == "/clip/v2/resource/light":
            return 404, None
        return 200, [{"success": {}}]

    monkeypatch.setattr(HueBridgeClient, "_request_json", fake_request_json)
    with pytest.raises(HueProtocolError, match="CLIP v2 payload"):
        await client.set_light_state("1", {"on": {"on": True}})
    assert client.api_version == "v1"
    assert calls == [("GET", "/clip/v2/resource/light", None)]
# ---------------------------------------------------------------------------
# Matter Bridge (R1[27], R1[132], R1[187], R1[230])
# ---------------------------------------------------------------------------


def test_matter_bridge_doorbell_filter_yaml_escape_and_redaction() -> None:
    doorbell = EntitySnapshot(entity_id="event.front_doorbell", domain="event", name="Doorbell", device_class="doorbell")
    other_event = EntitySnapshot(entity_id="event.button_1", domain="event", name="Button", device_class="button")
    flt = BridgeFilter(mode="all")
    assert flt.matches(doorbell) is True
    assert flt.matches(other_event) is False

    eps = map_entities_to_endpoints([doorbell, other_event], flt)
    assert [ep.entity_id for ep in eps] == ["event.front_doorbell"]
    assert eps[0].device_type == 0x0148
    preview = build_filter_preview([doorbell, other_event], flt)
    assert preview["matched_count"] == 1
    assert preview["endpoint_count"] == 1

    # R1[132]: exclude wins + no duplicate YAML keys + project_id escaped
    yaml_txt = export_google_assistant_yaml(
        BridgeFilter(
            mode="include",
            include_entities=("light.a", "light.b"),
            exclude_entities=("light.b",),
        ),
        project_id="proj: 1\nbad",
    )
    assert 'project_id: "proj: 1\\nbad"' in yaml_txt
    assert yaml_txt.count("light.b:") == 1
    assert "light.b:\n      expose: false" in yaml_txt

    # R1[187]: nested commissioning passcode/pin redacted in raw
    norm = _normalize_bridge_record(
        {"id": "b1", "commissioning": {"passcode": 20202021, "pin": "1234", "discriminator": 3840}},
        "hamh",
    )
    assert "passcode" not in norm["raw"]["commissioning"]
    assert "pin" not in norm["raw"]["commissioning"]
# ---------------------------------------------------------------------------
# Shelly (R1[138], R2[25], R2[26])
# ---------------------------------------------------------------------------


def test_shelly_converter_and_protocol_safety() -> None:
    conv = ShellyConverter()
    assert conv.encode_set("shelly:1", [PropValue(PropKey("shelly:1", *PLUG_ON), "false")]) == [
        ("switch", 0, {"on": False})
    ]
    assert conv.encode_set("shelly:1", [PropValue(PropKey("shelly:1", *PLUG_ON), "0")]) == [
        ("switch", 0, {"on": False})
    ]
    light_dev = DeviceInfo(did="shelly:1", model=MODEL_LIGHT, name="L")
    assert conv.encode_set("shelly:1", [PropValue(PropKey("shelly:1", *LIGHT_ON), "off")], device=light_dev) == [
        ("light", 0, {"on": False})
    ]

    pvs, _ = conv.decode({
        "light:0": {
            "output": True,
            "rgb": [None, None, None],
            "brightness": float("inf"),
            "temp": float("nan"),
        }
    })
    assert [(pv.key.siid, pv.key.piid, pv.value) for pv in pvs] == [(2, 1, True)]

    for bad_outputs in (":", [None], float("inf"), True):
        with pytest.raises(ShellyProtocolError):
            parse_shelly_info({"gen": 2, "id": "s1", "num_outputs": bad_outputs})
    assert parse_shelly_info({"gen": 2, "id": "s1", "num_outputs": 2})["num_outputs"] == 2
# ---------------------------------------------------------------------------
# Tuya (R1[32]/DUP[0], R1[139], R1[166], R2[27], R2[49], R2[51])
# ---------------------------------------------------------------------------


def test_tuya_protocol_crypto_and_converter_hardening() -> None:
    # R1[32] / DUP[0]
    v33_bad = bytes.fromhex("000055aa000000010000000400000009004d4074c40000aa55")
    with pytest.raises(tuya_proto.TuyaProtocolError):
        tuya_proto.decode_command_frame(v33_bad, version="3.3", local_key=b"0123456789abcdef")

    v31_bad = bytes.fromhex("000055aa00000001000000070000002000000000332e3130303030303030303030303030303030410b5d45320000aa55")
    with pytest.raises(tuya_proto.TuyaProtocolError):
        tuya_proto.decode_command_frame(v31_bad, version="3.1", local_key=b"0123456789abcdef")

    # R1[139]
    assert tuya_client_mod.MAX_RECV_BUF >= tuya_proto.MAX_PAYLOAD_LENGTH + tuya_proto.HEADER_6699_STRUCT.size + 4

    # R2[27]
    props = TuyaSwitchConverter().decode_map({"dps": {"18": 10**309, "19": float("inf"), "1": True}})
    assert (2, 1) in props and (3, 2) not in props

    # R2[49]: resync_buffer
    assert tuya_proto.resync_buffer(bytearray()) is False
    # Leading garbage + 55AA
    buf1 = bytearray(b"junk" + tuya_proto.PREFIX_55AA_BYTES + b"\x01\x02")
    assert tuya_proto.resync_buffer(buf1) is True
    assert buf1.startswith(tuya_proto.PREFIX_55AA_BYTES)
    # Corrupt magic at offset 0 skips to next magic
    buf2 = bytearray(tuya_proto.PREFIX_55AA_BYTES + b"bad" + tuya_proto.PREFIX_6699_BYTES + b"\x00")
    assert tuya_proto.resync_buffer(buf2) is True
    assert buf2.startswith(tuya_proto.PREFIX_6699_BYTES)
    # Both 55AA and 6699 present -> picks earlier
    buf3 = bytearray(b"xx" + tuya_proto.PREFIX_6699_BYTES + b"yy" + tuya_proto.PREFIX_55AA_BYTES)
    assert tuya_proto.resync_buffer(buf3) is True
    assert buf3.startswith(tuya_proto.PREFIX_6699_BYTES)
    # Trailing partial magic (up to 3 bytes) preserved across TCP chunks
    buf4 = bytearray(b"garbage\x00\x00\x55")
    assert tuya_proto.resync_buffer(buf4) is False
    assert bytes(buf4) == b"\x00\x00\x55"

    # R2[51]: pkcs7 block_size > 16 and invalid block_size
    padded32 = pkcs7_pad(b"hello", block_size=32)
    assert len(padded32) == 32
    assert pkcs7_unpad(padded32, block_size=32) == b"hello"
    with pytest.raises(TuyaCryptoError):
        pkcs7_unpad(bytes.fromhex("00" * 31 + "11"), block_size=32)
    with pytest.raises(TuyaCryptoError):
        pkcs7_pad(b"a", block_size=0)
# ---------------------------------------------------------------------------
# WiZ & Yeelight (R1[33], R1[47], R1[140], R1[178], R2[21])
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wiz_ignores_corrupt_datagrams_and_close_during_connect() -> None:
    class _WizFakeTr:
        def __init__(self, proto: Any) -> None:
            self.proto = proto
            self.closed = False

        def is_closing(self) -> bool:
            return self.closed

        def sendto(self, _data: bytes) -> None:
            self.proto.datagram_received(b"not-json", ("127.0.0.1", 38899))
            self.proto.datagram_received(
                json.dumps({"id": 1, "method": "getPilot", "result": {"state": True}}).encode(),
                ("127.0.0.1", 38899),
            )

        def close(self) -> None:
            self.closed = True

    async def ep_rpc(factory, **_kw):
        p = factory()
        tr = _WizFakeTr(p)
        p.connection_made(tr)
        return tr, p

    cli = WizLanClient(WizConfig(host="127.0.0.1", timeout=0.5), create_datagram_endpoint=ep_rpc)
    assert (await cli.get_pilot())["state"] is True
    await cli.close()

    # R1[178]: close() while _ensure_endpoint awaits closes late transport
    started = asyncio.Event()
    gate = asyncio.Event()
    late_closed = False

    class _LateTr:
        def is_closing(self) -> bool:
            return late_closed

        def close(self) -> None:
            nonlocal late_closed
            late_closed = True

    async def ep_slow(factory, **_kw):
        started.set()
        await gate.wait()
        p = factory()
        tr = _LateTr()
        p.connection_made(tr)
        return tr, p

    cli2 = WizLanClient(WizConfig(host="127.0.0.1", timeout=1.0), create_datagram_endpoint=ep_slow)
    ensure_task = asyncio.create_task(cli2._ensure_endpoint())
    await started.wait()
    await cli2.close()
    gate.set()
    with pytest.raises(ConnectionError):
        await ensure_task
    assert late_closed is True
    assert cli2._transport is None

    # R2[21]: WizConverter & YeelightConverter tolerate inf
    wiz_props, wiz_events = WizConverter().decode({"dimming": float("inf"), "state": True})
    assert wiz_events == [] and [(p.key.siid, p.key.piid, p.value) for p in wiz_props] == [(2, 1, True)]
    ye_props, ye_events = YeelightConverter().decode({"bright": float("inf"), "power": "on"})
    assert ye_events == [] and [(p.key.siid, p.key.piid, p.value) for p in ye_props] == [(2, 1, True)]
@pytest.mark.asyncio
async def test_yeelight_disconnect_wake_and_cancel_cleanup() -> None:
    bus = EventBus()
    tr = YeelightTransport(bus, YeelightConfig(host="127.0.0.1"), clock=lambda: 100.0)
    tr._started = True
    tr._wake_poll = asyncio.Event()
    dev = next(iter(tr._devices.values()))
    dev.online = True
    dev.next_poll_at = 400.0
    tr._on_client_disconnect(dev.info.did)
    assert dev.online is False
    assert dev.next_poll_at == 0.0
    assert tr._wake_poll.is_set() is True

    # R1[47]: CancelledError removes _pending entry
    class _FakeWriter:
        def __init__(self) -> None:
            self.closed = False

        def is_closing(self) -> bool:
            return self.closed

        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            pass

    class _FakeReader:
        async def readline(self) -> bytes:
            await asyncio.sleep(10.0)
            return b""

    async def fake_open(_h: str, _p: int):
        return _FakeReader(), _FakeWriter()

    ycli = YeelightLanClient(YeelightConfig(host="127.0.0.1", timeout=2.0), open_connection=fake_open)
    call_task = asyncio.create_task(ycli.call("get_prop", ["power"]))
    for _ in range(30):
        if ycli._pending:
            break
        await asyncio.sleep(0.01)
    assert len(ycli._pending) == 1
    call_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call_task
    assert ycli._pending == {}
    await ycli.close()

    # R1[47]: LimitOverrunError triggers notify_disconnect=True
    disconnected = False

    class _OverrunReader:
        async def readline(self) -> bytes:
            raise asyncio.LimitOverrunError("too long", 65536)

    async def fake_open_overrun(_h: str, _p: int):
        return _OverrunReader(), _FakeWriter()

    def _on_disc() -> None:
        nonlocal disconnected
        disconnected = True

    ycli2 = YeelightLanClient(
        YeelightConfig(host="127.0.0.1", timeout=2.0),
        on_disconnect=_on_disc,
        open_connection=fake_open_overrun,
    )
    await ycli2.connect()
    for _ in range(30):
        if disconnected:
            break
        await asyncio.sleep(0.01)
    assert disconnected is True
    await ycli2.close()


@pytest.mark.asyncio
async def test_tuya_heartbeat_failure_clears_state_and_read_loop_resyncs_bad_v33(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unihome.platforms.tuya.client import TuyaDeviceConfig, TuyaLanClient

    # R1[166]: _heartbeat_loop clears connected/_writer and cancels _read_task on failure
    class _ClosingWriter:
        def __init__(self, closing: bool = False) -> None:
            self.closed = closing

        def is_closing(self) -> bool:
            return self.closed

        def write(self, _data: bytes) -> None:
            pass

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            pass

    cli = TuyaLanClient(
        TuyaDeviceConfig(host="127.0.0.1", device_id="d1", local_key="0123456789abcdef", heartbeat_interval=0.2)
    )
    w = _ClosingWriter(closing=True)
    cli._writer = w  # type: ignore[assignment]
    with pytest.raises(ConnectionError):
        await cli._send_and_wait(tuya_proto.HEART_BEAT, b"", expect_cmds=frozenset())

    w2 = _ClosingWriter(closing=False)
    cli._writer = w2  # type: ignore[assignment]
    cli._stopped = False
    cli.connected = True
    cli._last_rx_at = 0.0
    read_cancelled = False

    async def _hang_read() -> None:
        nonlocal read_cancelled
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            read_cancelled = True
            raise

    cli._read_task = asyncio.create_task(_hang_read())
    await asyncio.sleep(0)

    async def _fail_hb(_self: TuyaLanClient) -> None:
        raise TimeoutError("hb timeout")

    monkeypatch.setattr(TuyaLanClient, "heartbeat", _fail_hb)
    await cli._heartbeat_loop()
    await asyncio.gather(cli._read_task, return_exceptions=True)
    assert cli.connected is False
    assert cli._writer is None
    assert read_cancelled is True

    # R1[229]: _read_loop resyncs past bad v3.3 ciphertext frame and decodes following valid frame
    v33_bad = bytes.fromhex("000055aa000000010000000400000009004d4074c40000aa55")
    valid_wire = tuya_proto.encode_command_frame(
        "3.3",
        2,
        tuya_proto.STATUS,
        {"dps": {"1": True}},
        local_key=b"0123456789abcdef",
        retcode=0,
    )
    got_dps: list[dict[str, Any]] = []
    cli2 = TuyaLanClient(
        TuyaDeviceConfig(host="127.0.0.1", device_id="d2", local_key="0123456789abcdef", version="3.3"),
        on_dps=lambda dps, _push: got_dps.append(dps),
    )

    chunks = [v33_bad + valid_wire, b""]

    class _ChunkReader:
        async def read(self, _n: int) -> bytes:
            return chunks.pop(0) if chunks else b""

    await cli2._read_loop(_ChunkReader())  # type: ignore[arg-type]
    assert got_dps == [{"1": True}]


def test_esphome_native_client_drops_malformed_execute_service_resp(caplog: pytest.LogCaptureFixture) -> None:
    from unihome.platforms.esphome.native_client import MSG_EXECUTE_SERVICE_RESP, EspHomeNativeClient

    client = EspHomeNativeClient("127.0.0.1", name="esphome-test")
    # Truncated varint / malformed wire payload in MSG_EXECUTE_SERVICE_RESP
    malformed = b"\x80"
    with caplog.at_level("WARNING"):
        client._dispatch_packet(MSG_EXECUTE_SERVICE_RESP, malformed)
    assert "dropping malformed EXECUTE_SERVICE_RESP" in caplog.text
