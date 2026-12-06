"""Regression tests for R30 Lane 2: miio_lan/miio2miot, central_mips, Aqara, Haier, and XiaoAI/Mina."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.ecosystems import aqara as aqara_glue  # noqa: E402
from custom_components.unihome.bridges import xiaoai as xiaoai_glue  # noqa: E402
from tests.central.dnsbuild import FakeBrowser, profile, response  # noqa: E402
from tests.central.fakes import FakeHub, Pki  # noqa: E402
from tests.miio.fake_device import FAKE_TOKEN, FakeDevice  # noqa: E402
from tests.platforms.conftest import FAKE_PASSWORD, HUB_IP, HUB_SID, FakeLanHub  # noqa: E402
from unihome.core.bus import AVAILABILITY, EVENT, PROP, EventBus  # noqa: E402
from unihome.core.customizes import miio2miot as mm  # noqa: E402
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.platforms.aqara import AqaraLanConfig, AqaraLanTransport, AqaraPlatform  # noqa: E402
from unihome.platforms.aqara.discovery import LanWhoisDiscovery  # noqa: E402
from unihome.platforms.base import DiscoveryContext  # noqa: E402
from unihome.platforms.haier import HaierLanClient, HaierLanConfig, HaierLanTransport  # noqa: E402
from unihome.platforms.haier.protocol import (  # noqa: E402
    MSG_HELLO,
    MSG_HELLO_ACK,
    MSG_SET_REQ,
    MSG_SET_RSP,
    MSG_STATUS_REQ,
    MSG_STATUS_RSP,
    decode_json_payload,
    pack_frame,
    unpack_frame,
)
from unihome.transports.base import NotSupported, TransportError  # noqa: E402
from unihome.transports.central_mips import (  # noqa: E402
    CentralMipsTransport,
    CentralSshBridge,
    StaticCertProvider,
    protocol as CP,
)
from unihome.transports.central_mips.transport import CODE_NO_RESULT, _set_code  # noqa: E402
from unihome.transports.miio_lan import AdaptivePoller, MiioLanTransport  # noqa: E402
from unihome.transports.miio_lan import push as PU  # noqa: E402
from unihome.voice.mina import MinaClient, MinaDevice  # noqa: E402
from unihome.voice.xiaoai_bridge import BridgeSettings, XiaoAiBridge  # noqa: E402


# ------------------------------------------------------------------ 1. miio2miot + miio_lan


def test_miio2miot_real_models_templates_and_actions() -> None:
    yeelight = mm.for_model("yeelink.light.color1")
    assert yeelight is not None
    assert yeelight.rules[(2, 1)].encode(True) == ("set_power", ["on", "smooth", 500])
    assert yeelight.rules[(2, 1)].encode(False) == ("set_power", ["off", "smooth", 500])
    assert yeelight.rules[(2, 4)].encode(4000) == ("set_ct_abx", [4000, "smooth", 500])

    ceil = mm.for_model("yeelink.light.ceiling1")
    assert ceil is not None
    assert ceil.rules[(2, 3)].encode(2) == ("set_ps", ["nightlight", "on"])
    assert ceil.rules[(2, 3)].encode(1) == ("set_ps", ["nightlight", "off"])

    plug_v1 = mm.for_model("chuangmi.plug.v1")
    assert plug_v1 is not None
    assert plug_v1.rules[(2, 1)].encode(True) == ("set_on", [])
    assert plug_v1.rules[(2, 1)].encode(False) == ("set_off", [])
    assert plug_v1.rules[(3, 1)].encode(True) == ("set_usb_on", [])
    assert plug_v1.rules[(3, 1)].encode(False) == ("set_usb_off", [])

    moon = mm.for_model("philips.light.moonlight")
    assert moon is not None
    assert moon.rules[(2, 5)].encode(1) == ("go_night", [])
    assert moon.rules[(2, 5)].encode(2) == ("apply_fixed_scene", [5])

    fan = mm.for_model("zhimi.fan.za3")
    assert fan is not None
    assert fan.rules[(4, 1)].encode(True) == ("set_buzzer", [1])
    assert fan.rules[(5, 1)].encode(False) == ("set_led_b", [0])

    cam = mm.for_model("chuangmi.camera.ipc019")
    assert cam is not None and (3, 1) in cam.actions
    assert cam.actions[(3, 1)].encode() == ("sd_format", [])

    bhf = mm.for_model("yeelink.bhf_light.v5")
    assert bhf is not None and (3, 1) in bhf.actions
    assert bhf.actions[(3, 1)].encode() == ("bh_mode", ["bh_off", 0])

    dw = mm.for_model("viomi.dishwasher.v01")
    assert dw is not None
    assert dw.actions[(2, 1)].encode() == ("set_wash_action", 1)
    assert dw.actions[(2, 2)].encode() == ("set_wash_action", 0)

    vac = mm.for_model("viomi.vacuum.v7")
    assert vac is not None
    assert vac.actions[(2, 1)].encode() == ("set_mode_withroom", [0, 1, 0])
    assert vac.actions[(3, 1)].encode() == ("set_charge", [1])


async def test_miio_lan_legacy_9999_missing_result_and_actions_over_udp() -> None:
    class _LegacySwitchPlug(FakeDevice):
        def __init__(self, **kw: Any) -> None:
            super().__init__(**kw)
            self.mode_code = -9999
            self.return_null_result = False
            self.legacy_props = {"on": True, "usb_on": False, "temperature": 31}

        def handle(self, method: str, params: Any) -> dict[str, Any]:
            if method in ("get_properties", "set_properties", "action"):
                if self.return_null_result:
                    return {"id": 1}
                return {"error": {"code": self.mode_code, "message": "not supported"}}
            if method == "set_on":
                self.legacy_props["on"] = True
                return {"result": ["ok"]}
            if method == "set_off":
                self.legacy_props["on"] = False
                return {"result": [0]}
            if method == "set_usb_on":
                self.legacy_props["usb_on"] = True
                return {"result": {"code": 0}}
            if method == "sd_format":
                return {"result": ["ok"]}
            return super().handle(method, params)

    plug_dev = await _LegacySwitchPlug.create(did=11001, legacy=True)
    cam_dev = await _LegacySwitchPlug.create(did=11002, legacy=True)
    plain_dev = await _LegacySwitchPlug.create(did=11003, legacy=True)

    bus = EventBus()
    plug_info = DeviceInfo(
        did="11001", model="chuangmi.plug.v1", ip="127.0.0.1", token=FAKE_TOKEN,
        extra={"miio_port": plug_dev.port},
    )
    cam_info = DeviceInfo(
        did="11002", model="chuangmi.camera.ipc019", ip="127.0.0.1", token=FAKE_TOKEN,
        extra={"miio_port": cam_dev.port},
    )
    plain_info = DeviceInfo(
        did="11003", model="unknown.no.map", ip="127.0.0.1", token=FAKE_TOKEN,
        extra={"miio_port": plain_dev.port},
    )
    t = MiioLanTransport(bus, [plug_info, cam_info, plain_info], bind_host="127.0.0.1", timeout=0.2, retry_delay=0.01)
    await t.start()
    try:
        # 1) -9999 on get_properties falls back to get_prop
        vals = await t.get_props([PropKey("11001", 2, 1), PropKey("11001", 2, 101)])
        assert [v.value for v in vals] == [True, 31]

        # 2) Method-switching writes for chuangmi.plug.v1 work over UDP
        res = await t.set_props([PropValue(PropKey("11001", 2, 1), False), PropValue(PropKey("11001", 3, 1), True)])
        assert [r.code for r in res] == [0, 0]
        assert plug_dev.legacy_props["on"] is False and plug_dev.legacy_props["usb_on"] is True

        # 3) Missing "result" on first get_properties falls back to legacy get_prop
        t._devs["11001"].legacy = None
        plug_dev.return_null_result = True
        vals2 = await t.get_props([PropKey("11001", 2, 1)])
        assert vals2[0].value is False and t._devs["11001"].legacy is True

        # 4) Non-roborock legacy call_action falls back on -9999
        act = await t.call_action(ActionCall("11002", 3, 1))
        assert act["code"] == 0
        assert cam_dev.requests[-1]["method"] == "sd_format"

        # 5) -9999 without legacy_map raises NotSupported (via _MiioNotSupported)
        with pytest.raises(NotSupported):
            await t.get_props([PropKey("11003", 2, 1)])
        with pytest.raises(NotSupported):
            await t.set_props([PropValue(PropKey("11003", 2, 1), True)])
        with pytest.raises(NotSupported):
            await t.call_action(ActionCall("11003", 2, 1))
    finally:
        await t.stop()
        plug_dev.close()
        cam_dev.close()
        plain_dev.close()


async def test_miio_push_coercion_and_poller_unwatch_safety() -> None:
    # parse_uplink rejects bool ids, accepts dict params / single-element event list, keeps non-zero code
    props, events = PU.parse_uplink(
        "77",
        {
            "method": "properties_changed",
            "params": {"siid": 2, "piid": 1, "value": None, "code": -4004},
        },
        TransportKind.MIIO_LAN,
    )
    assert len(props) == 1 and props[0].code == -4004
    bad_p, bad_e = PU.parse_uplink(
        "77",
        {"method": "properties_changed", "params": [{"siid": True, "piid": 1, "value": 1}]},
        TransportKind.MIIO_LAN,
    )
    assert bad_p == [] and bad_e == []
    _, evs = PU.parse_uplink(
        "77",
        {"method": "event_occurred", "params": [{"siid": 4, "eiid": 1, "arguments": [9]}]},
        TransportKind.MIIO_LAN,
    )
    assert len(evs) == 1 and evs[0].siid == 4 and evs[0].args == [9]

    # AdaptivePoller unwatch clears _last and discards in-flight poll_once result
    bus = EventBus()
    published: list[PropValue] = []
    bus.subscribe(PROP, published.append)
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowT:
        kind = TransportKind.MIIO_LAN

        def __init__(self) -> None:
            self.bus = bus

        async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
            started.set()
            await release.wait()
            return [PropValue(k, 42, 0, source=self.kind) for k in keys]

    poller = AdaptivePoller(_SlowT(), min_interval=0.1, max_interval=1.0, factor=2.0)
    poller._keys["d1"] = [PropKey("d1", 2, 1)]
    poller._interval["d1"] = 0.1
    task = asyncio.create_task(poller.poll_once("d1"))
    await started.wait()
    poller.unwatch("d1")
    release.set()
    assert await task is False
    assert published == [] and "d1" not in poller._interval and not poller._last


# ------------------------------------------------------------------ 2. central_mips


def test_central_mips_protocol_event_spelling_and_codes() -> None:
    for topic in (
        "cid/appMsg/notify/iot/9/event_occured/4.1",
        "cid/appMsg/notify/iot/9/event_occurred/4.1",
        "cid/appMsg/notify/iot/9/event",
    ):
        raw = CP.pack_frame(1, json.dumps({"did": "9", "siid": 4, "eiid": 1, "arguments": [7]}))
        n = CP.parse_notify("cid", topic, raw)
        assert n is not None and n.kind == "event" and n.siid == 4 and n.iid == 1

    # Wrapped JSON-RPC properties_changed batch
    batch_raw = CP.pack_frame(
        2,
        json.dumps({"method": "properties_changed", "params": [{"siid": 2, "piid": 1, "value": 10}, {"siid": 2, "piid": 2, "value": 20}]}),
    )
    items = CP.parse_notifies("cid", "cid/appMsg/notify/iot/9/properties_changed", batch_raw)
    assert [(x.siid, x.iid, x.body["value"]) for x in items] == [(2, 1, 10), (2, 2, 20)]

    # result_code unwraps error/result even when top-level code is 0
    assert CP.result_code({"code": 0, "error": {"code": -4003}}) == -4003
    assert CP.result_code({"result": {"code": -704030013}}) == -704030013
    assert CP.result_code({"code": 0, "result": [{"did": "9", "code": -4004}]}) == -4004

    # _set_code handles hub1 omitted-did items, top-level code=0, and rejects bools
    assert _set_code({"code": 0}, "9") == 0
    assert _set_code({"result": {"code": 1}}, "9") == 0
    assert _set_code({"result": [{"code": -4003}]}, "9") == -4003
    assert _set_code({"result": [{"did": "8", "code": 0}, {"did": "9", "code": -4004}]}, "9") == -4004
    assert _set_code({"result": [{"did": "9", "code": True}]}, "9") == CODE_NO_RESULT


async def test_central_mips_per_item_codes_flags_and_ssh_timeout_fallback(tmp_path: Path) -> None:
    pki = Pki()

    class _Hub1Fake(FakeHub):
        def _answer(self, method: str, p: dict[str, Any]) -> Any:
            if method == "proxy/getDevList":
                return {
                    "result": {
                        "devList": {
                            "1001": {
                                "name": "Lamp",
                                "model": "yeelink.light.fake",
                                "urn": "urn:fake:light:1",
                                "online": 1,
                                "specV2Access": 1,
                                "pushAvailable": 1,
                            },
                            "1002": {
                                "name": "LegacyPlug",
                                "model": "cuco.plug.fake",
                                "urn": "urn:fake:plug:1",
                                "online": 1,
                                "specV2Access": 0,
                                "pushAvailable": 0,
                            },
                        }
                    }
                }
            if method == "proxy/get":
                if p["piid"] == 2:
                    return {"code": 0, "result": [{"did": "1001", "siid": 2, "piid": 2, "code": -4003}]}
                return {"result": {"did": "1001", "siid": 2, "piid": 1, "value": True, "code": 0}}
            return super()._answer(method, p)

    hub = _Hub1Fake(pki.server_context())
    await hub.start()
    stopped_bridges: list[bool] = []

    class _TimeoutBridge:
        def __init__(self, _cfg: Any) -> None:
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self) -> tuple[str, int]:
            raise TimeoutError("ssh tunnel handshake timed out")

        async def stop(self) -> None:
            stopped_bridges.append(True)

    browser = FakeBrowser([response("hub1", "hub1.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    bus = EventBus()
    props_seen: list[PropValue] = []
    events_seen: list[Any] = []
    bus.subscribe(PROP, props_seen.append)
    bus.subscribe(EVENT, events_seen.append)

    tr = CentralMipsTransport(
        bus,
        {
            "request_timeout": 0.5,
            "connect_timeout": 2.0,
            "reconnect_min": 0.05,
            "reconnect_max": 0.2,
            "keepalive": 0,
            "ssh": {"enabled": True, "host": "10.0.0.2"},
        },
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_TimeoutBridge,
    )
    try:
        await tr.start()
        assert tr.connected and stopped_bridges == [True]
        assert tr.can_reach("1001") is True
        assert tr.can_reach("1002") is False
        assert "1002" not in tr._subscribed

        vals = await tr.get_props([PropKey("1001", 2, 1), PropKey("1001", 2, 2)])
        assert [(v.value, v.code) for v in vals] == [(True, 0), (None, -4003)]

        # Error notification with non-zero code does NOT overwrite value with None, code=0
        await hub.push(
            f"{tr.client_id}/appMsg/notify/iot/1001/property/2.1",
            {"did": "1001", "siid": 2, "piid": 1, "value": None, "code": -4004},
        )
        # event_occurred spelling is accepted
        await hub.push(
            f"{tr.client_id}/appMsg/notify/iot/1001/event_occurred/4.1",
            {"did": "1001", "siid": 4, "eiid": 1, "arguments": [1]},
        )
        for _ in range(30):
            if events_seen:
                break
            await asyncio.sleep(0.02)
        assert len(events_seen) == 1 and events_seen[0].eiid == 1
        assert props_seen == []
    finally:
        await tr.stop()
        await hub.stop()


async def test_ssh_bridge_askpass_cleanup_on_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    created_paths: list[str] = []
    from unihome.transports.central_mips import ssh_bridge as sb

    orig_make = sb._make_askpass

    def tracking_make(pw: str, holder: list[str] | None = None) -> tuple[str, dict[str, str]]:
        path, env = orig_make(pw, holder)
        created_paths.append(path)
        return path, env

    monkeypatch.setattr(sb, "_make_askpass", tracking_make)

    async def slow_probe(_cfg: Any) -> Any:
        await asyncio.sleep(5)

    bridge = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "password": "secret", "remote_port": 1883},
        probe_fn=slow_probe,
        spawn_fn=lambda *_a: asyncio.sleep(5),
        wait_fn=lambda *_a: asyncio.sleep(5),
    )
    task = asyncio.create_task(bridge.start())
    while not created_paths:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for p in created_paths:
        assert not os.path.exists(p)
        assert not os.path.exists(p + ".pw")


# ------------------------------------------------------------------ 3. Aqara, Haier, XiaoAI/Mina


async def test_aqara_lan_stale_cache_bad_password_and_zeroconf_bytes() -> None:
    aq = AqaraPlatform()
    hub = FakeLanHub(proto="1")
    # Override write_ack to omit attribute echo (only {"cmd": "write_ack", "sid": ...})
    orig_send = hub.send

    async def send_no_echo(msg: dict[str, Any], addr: tuple[str, int]) -> None:
        if msg.get("cmd") == "write":
            hub.sent.append((dict(msg), addr))
            hub.push({"cmd": "write_ack", "sid": msg["sid"], "data": "{}"})
            return
        await orig_send(msg, addr)

    hub.send = send_no_echo  # type: ignore[method-assign]
    plug = "lumi.158d0000bb02"
    cfg = AqaraLanConfig(host=HUB_IP, password=FAKE_PASSWORD, proto="1", timeout=0.3)
    tr = AqaraLanTransport(EventBus(), cfg, converter=aq.converters()["lumi_lan"], sock=hub)
    await tr.start()
    try:
        res = await tr.set_props([PropValue(PropKey(plug, 2, 1), True)])
        assert res[0].code == 0 and res[0].value is True

        tr.config.password = "short"
        with pytest.raises(NotSupported):
            await tr.set_props([PropValue(PropKey(plug, 2, 1), False)])
    finally:
        await tr.stop()

    # Zeroconf bytes properties decoded cleanly and invalid Haier port guarded
    row = aqara_glue.hub_from_zeroconf(
        "_aqara._tcp.local.", "Hub", "192.0.2.50", 9898,
        {"model": b"lumi.gateway.aqhm01", "did": b"lumi.1"},
    )
    assert row is not None and row["model"] == "lumi.gateway.aqhm01" and row["did"] == "lumi.1"
    opts = aqara_glue.platform_options({"haier": {"devices": [{"host": "10.0.0.9", "port": True}]}})
    assert opts["haier"]["transports"]["lan"][0]["port"] == 56800

    # LanWhoisDiscovery guards bool/invalid ports
    sock = FakeLanHub()

    async def whois_send(msg: dict[str, Any], addr: tuple[str, int]) -> None:
        await FakeLanHub.send(sock, msg, addr)
        if msg["cmd"] == "whois":
            sock.push({"cmd": "iam", "ip": "10.0.0.77", "port": True, "sid": HUB_SID, "model": "gateway"}, ip="10.0.0.77")

    sock.send = whois_send  # type: ignore[method-assign]
    disc = LanWhoisDiscovery(aq.catalog())
    found = await disc.discover(DiscoveryContext(allow_active=True, timeout=0.01, extra={"aqara_lan_socket": lambda: sock}))
    assert found and found[0].port == 9898


async def test_haier_lan_coalesced_frames_stop_guard_and_rejected_set() -> None:
    reject_set = {"flag": False}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        buf = bytearray()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                buf.extend(data)
                frame, consumed = unpack_frame(bytes(buf))
                del buf[:consumed]
                if frame.msg_type == MSG_HELLO:
                    # Coalesce a stale seq frame + real hello_ack into one TCP write
                    stale = pack_frame(frame.seq + 100, MSG_HELLO_ACK, {"model": "WRONG"})
                    rsp = pack_frame(frame.seq, MSG_HELLO_ACK, {"model": "LHPA200-1.0HU1", "mac": "aa"})
                    writer.write(stale + rsp)
                elif frame.msg_type == MSG_STATUS_REQ:
                    writer.write(pack_frame(frame.seq, MSG_STATUS_RSP, {"attrs": {"power": True, "current_temp": 41.0}}))
                elif frame.msg_type == MSG_SET_REQ:
                    body = decode_json_payload(frame)
                    if reject_set["flag"]:
                        writer.write(pack_frame(frame.seq, MSG_SET_RSP, {"ok": False, "code": -5}))
                    else:
                        writer.write(pack_frame(frame.seq, MSG_SET_RSP, {"ok": True, "attrs": body.get("attrs", {})}))
                await writer.drain()
        finally:
            writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        # Coalesced frames & stale seq handling
        client = HaierLanClient(HaierLanConfig(host="127.0.0.1", port=port, timeout=1.0))
        hello = await client.connect()
        assert hello["model"] == "LHPA200-1.0HU1"
        await client.close()

        bus = EventBus()
        avail: list[Any] = []
        bus.subscribe(AVAILABILITY, avail.append)
        tr = HaierLanTransport(bus, [HaierLanConfig(host="127.0.0.1", port=port, mac="aa", timeout=1.0)])
        did = "haier:aa"
        with pytest.raises(TransportError, match="not started"):
            await tr.get_props([PropKey(did, 1, 1)])
        await tr.start()
        reject_set["flag"] = True
        with pytest.raises(TransportError, match="rejected"):
            await tr.set_props([PropValue(PropKey(did, 1, 1), False)])
        assert avail[-1][1] is False
        await tr.stop()
        with pytest.raises(TransportError, match="not started"):
            await tr.set_props([PropValue(PropKey(did, 1, 1), True)])
    finally:
        srv.close()
        await srv.wait_closed()


async def test_mina_ubus_error_shapes_and_xiaoai_session_and_fallback() -> None:
    # 1) MinaClient.ubus catches stringified errors, nested info errors, and bool codes
    class _FakeTokens:
        async def available(self) -> bool:
            return True

        async def token(self, *, refresh: bool = False) -> Any:
            return SimpleNamespace(user_id="1", service_token="st")

    replies: list[dict[str, Any]] = [
        {"code": 0, "data": '{"code": -1, "message": "failed"}'},
        {"code": 0, "data": {"code": 0, "info": '{"code": 101}'}},
        {"code": 0, "data": {"code": False}},
        {"code": 0, "data": {"code": 0, "info": '{"code": 0}'}},
    ]

    mc = MinaClient(session=None, tokens=_FakeTokens())  # type: ignore[arg-type]

    async def fake_req(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return replies.pop(0)

    mc._request = fake_req  # type: ignore[method-assign]
    dev = MinaDevice("mina-1", "LX06", "3001", "Speaker")
    assert await mc.tts(dev, "a") is False
    assert await mc.tts(dev, "b") is False
    assert await mc.tts(dev, "c") is False
    assert await mc.tts(dev, "d") is True

    # 2) XiaoAiManager._speak falls back to Mina TTS when rt.async_action returns non-zero code dict
    #    and async_stop still closes owned session if bridge.async_stop raises
    closed_sessions: list[bool] = []

    class _OwnedSession:
        closed = False

        async def close(self) -> None:
            self.closed = True
            closed_sessions.append(True)

    tts_calls: list[str] = []

    class _Rt:
        entry = SimpleNamespace(entry_id="e1", async_on_unload=lambda _cb: None)
        hub = SimpleNamespace(
            devices={"3001": object()},
            ensure_spec=lambda _d: asyncio.sleep(0),
            spec_for=lambda _d: None,
        )
        ai = None

        async def async_action(self, *_a: Any) -> dict[str, Any]:
            return {"code": -4004}

    sess = _OwnedSession()
    mgr = xiaoai_glue.XiaoAiManager(SimpleNamespace(), _Rt(), store=SimpleNamespace(), session=sess)
    mgr._own_session = True

    async def fake_tts(_dev: Any, text: str) -> bool:
        tts_calls.append(text)
        return True

    mgr.client.tts = fake_tts  # type: ignore[method-assign]

    # Stub speaker_call import inside _speak
    import custom_components.unihome.services as svc_mod
    orig_sc = getattr(svc_mod, "speaker_call", None)
    svc_mod.speaker_call = lambda _spec, text, _mode, _b: (5, 1, [text])  # type: ignore[assignment]
    try:
        await mgr._speak("3001", dev, "hello")
        assert tts_calls == ["hello"]
    finally:
        if orig_sc is not None:
            svc_mod.speaker_call = orig_sc  # type: ignore[assignment]

    async def boom_stop() -> None:
        raise RuntimeError("bridge stop error")

    mgr.bridge.async_stop = boom_stop  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="bridge stop error"):
        await mgr.async_stop()
    assert closed_sessions == [True]

    # 3) XiaoAiBridge._answer awaits cancelled quiet task in finally
    bridge = XiaoAiBridge(SimpleNamespace(), ask=lambda *_a: asyncio.sleep(5, result="ok"))
    bridge.configure(BridgeSettings(enabled=False))
    sp_state = bridge._speakers.setdefault("3001", SimpleNamespace(did="3001", answered=0, errors={}))  # type: ignore[arg-type]
    task = asyncio.create_task(bridge._answer(sp_state, dev, "test"))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
