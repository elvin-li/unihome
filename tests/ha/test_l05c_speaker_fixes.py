"""Regression tests for Xiaomi XiaoAI Speaker Play Plus (xiaomi.wifispeaker.l05c):

1. Cloud -704220008 (Invalid IID) on unimplemented props (e.g. play-loop-mode) is treated as
   NotSupported rather than TransportError, preserving per-prop error codes without poisoning
   cloud_http's circuit breaker or knocking the device offline.
2. Live local heartbeats (miio_lan HELLO / central_mips) prevent false offline lockouts on
   repeated TransportError writes, and periodic LAN HELLO replies self-heal externally cleared
   Hub availability.
3. miio_lan parks rpc_unsupported for 30m on non-legacy devices returning -32601 with rpc_ok==0
   (stop hijacking active path="miio_lan") while preserving dev.online=True.
4. central_mips skips cloud-MiBrain speaker text actions in 0ms; MiNA mibrain/ai_service supports
   execute-text-directive alongside TTS; customizes expose play_text & execute_text_directive as
   HA text entities and exclude unimplemented l05c clock / play_loop_mode phantom IIDs.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.customizes.apply import build_entities_for_model
from unihome.core.entities import Platform
from unihome.core.hub import Hub
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router import TransportRouter
from unihome.transports.base import NotSupported, Transport, TransportError
from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport
from unihome.transports.miio_lan.protocol import build_hello_reply
from unihome.transports.miio_lan.transport import MiioLanTransport
from unihome.voice.mina import MinaClient, MinaDevice

DID = "931889597"
L05C_URN = "urn:miot-spec-v2:device:speaker:0000A015:xiaomi-l05c:1"


def _l05c_spec_doc() -> dict[str, Any]:
    return {
        "type": L05C_URN,
        "description": "Speaker",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:speaker:00007802:xiaomi-l05c:1",
                "description": "Speaker",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:volume:00000001:xiaomi-l05c:1",
                        "description": "Volume",
                        "format": "uint8",
                        "access": ["read", "write", "notify"],
                        "value-range": [0, 100, 1],
                    },
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:property:mute:00000002:xiaomi-l05c:1",
                        "description": "Mute",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    },
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:play-control:00007803:xiaomi-l05c:1",
                "description": "Play Control",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:playing-state:00000001:xiaomi-l05c:1",
                        "description": "Playing State",
                        "format": "uint8",
                        "access": ["read", "notify"],
                        "value-list": [
                            {"value": 0, "description": "Pause"},
                            {"value": 1, "description": "Playing"},
                        ],
                    },
                    {
                        "iid": 3,
                        "type": "urn:miot-spec-v2:property:play-loop-mode:00000094:xiaomi-l05c:1",
                        "description": "Play Loop Mode",
                        "format": "uint8",
                        "access": ["read", "write", "notify"],
                        "value-list": [
                            {"value": 0, "description": "List Loop"},
                            {"value": 1, "description": "Single Cycle"},
                        ],
                    },
                ],
                "actions": [
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:action:play:0000280B:xiaomi-l05c:1",
                        "description": "Play",
                        "in": [],
                        "out": [],
                    },
                    {
                        "iid": 3,
                        "type": "urn:miot-spec-v2:action:pause:0000280C:xiaomi-l05c:1",
                        "description": "Pause",
                        "in": [],
                        "out": [],
                    },
                ],
            },
            {
                "iid": 5,
                "type": "urn:miot-spec-v2:service:intelligent-speaker:0000789B:xiaomi-l05c:1",
                "description": "Intelligent Speaker",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:text-content:000000FA:xiaomi-l05c:1",
                        "description": "Text Content",
                        "format": "string",
                        "access": [],
                    },
                    {
                        "iid": 2,
                        "type": "urn:miot-spec-v2:property:silent-execution:000000FB:xiaomi-l05c:1",
                        "description": "Silent Execution",
                        "format": "bool",
                        "access": [],
                    },
                    {
                        "iid": 3,
                        "type": "urn:miot-spec-v2:property:sleep-mode:00000028:xiaomi-l05c:1",
                        "description": "Sleep Mode",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    },
                ],
                "actions": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:action:wake-up:0000283F:xiaomi-l05c:1",
                        "description": "Wake Up",
                        "in": [],
                        "out": [],
                    },
                    {
                        "iid": 3,
                        "type": "urn:miot-spec-v2:action:play-text:00002841:xiaomi-l05c:1",
                        "description": "Play Text",
                        "in": [1],
                        "out": [],
                    },
                    {
                        "iid": 4,
                        "type": "urn:miot-spec-v2:action:execute-text-directive:00002842:xiaomi-l05c:1",
                        "description": "Execute Text Directive",
                        "in": [1, 2],
                        "out": [],
                    },
                ],
            },
            {
                "iid": 6,
                "type": "urn:miot-spec-v2:service:clock:00007826:xiaomi-l05c:1",
                "description": "Clock",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:xiaomi-l05c:1",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    },
                    {
                        "iid": 4,
                        "type": "urn:miot-spec-v2:property:ringtone:0000009D:xiaomi-l05c:1",
                        "description": "Ringtone",
                        "format": "uint8",
                        "access": ["read", "write", "notify"],
                        "value-range": [1, 5, 1],
                    },
                ],
            },
        ],
    }


class _DummyTransport(Transport):
    def __init__(self, kind: TransportKind, bus: EventBus) -> None:
        self.kind = kind
        super().__init__(bus)
        self.health.connected = True
        self._set_fn: Any = None
        self._act_fn: Any = None

    async def start(self) -> None:
        self.health.connected = True

    async def stop(self) -> None:
        self.health.connected = False

    async def list_devices(self) -> list[DeviceInfo]:
        return []

    def can_reach(self, did: str) -> bool:
        return did == DID

    async def get_props(self, keys):
        return [PropValue(k, 0, code=0, source=self.kind) for k in keys]

    async def set_props(self, values):
        return await self._set_fn(list(values))

    async def call_action(self, call: ActionCall) -> dict:
        return await self._act_fn(call)


async def test_l05c_cloud_invalid_iid_write_does_not_trip_breaker_or_mark_offline() -> None:
    bus = EventBus()
    t_lan = _DummyTransport(TransportKind.MIIO_LAN, bus)
    t_central = _DummyTransport(TransportKind.CENTRAL_MIPS, bus)
    t_cloud = _DummyTransport(TransportKind.CLOUD_HTTP, bus)

    async def _lan_set(_vals):
        raise NotSupported("miio: -32601")

    async def _central_set(_vals):
        raise NotSupported("central_mips: -4003")

    async def _cloud_set(vals):
        return [PropValue(v.key, v.value, code=-704220008, source=TransportKind.CLOUD_HTTP) for v in vals]

    t_lan._set_fn = _lan_set
    t_central._set_fn = _central_set
    t_cloud._set_fn = _cloud_set

    router = TransportRouter([t_lan, t_central, t_cloud], bus)

    loader = SpecLoader(None, None)
    loader.add(_l05c_spec_doc(), model="xiaomi.wifispeaker.l05c")
    hub = Hub(bus, router, spec_loader=loader)
    hub.start()
    try:
        info = DeviceInfo(did=DID, model="xiaomi.wifispeaker.l05c", name="次卧音箱", urn=L05C_URN, online=True)
        bus.publish(topics.DEVICES, topics.DevicesEvent(TransportKind.CLOUD_HTTP, [info], origin=t_cloud))
        bus.publish(topics.AVAILABILITY, topics.AvailEvent(DID, True, TransportKind.CLOUD_HTTP, origin=t_cloud))

        for _ in range(3):
            res = await hub.set_props(DID, {(3, 3): 1})
            assert len(res) == 1
            assert res[0].code == -704220008
        assert hub.device(DID).online is True
        assert DID not in hub._write_fail_count
    finally:
        hub.stop()
        await router.stop()


async def test_live_local_heartbeat_prevents_false_write_offline_and_lan_hello_self_heals() -> None:
    bus = EventBus()
    t_lan = MiioLanTransport(bus, subscribe=False)
    t_lan._udp = SimpleNamespace(sendto=lambda *_a, **_kw: None)
    t_lan.health.connected = True
    info = DeviceInfo(
        did=DID,
        model="xiaomi.wifispeaker.l05c",
        name="次卧音箱",
        urn=L05C_URN,
        ip="192.168.1.88",
        token="00112233445566778899aabbccddeeff",
        online=True,
    )
    t_lan.add_device(info)
    dev = t_lan._devs[DID]

    router = SimpleNamespace(
        set_props=AsyncMock(side_effect=TransportError("cloud_http: timeout")),
    )
    loader = SpecLoader(None, None)
    loader.add(_l05c_spec_doc(), model="xiaomi.wifispeaker.l05c")
    hub = Hub(bus, router, spec_loader=loader)
    hub.start()
    try:
        bus.publish(topics.DEVICES, topics.DevicesEvent(TransportKind.MIIO_LAN, [info], origin=t_lan))
        # Simulate live UDP HELLO reply from the speaker on LAN
        hello_pkt = build_hello_reply(int(DID), 100)
        t_lan._on_datagram(hello_pkt, ("192.168.1.88", 54321))
        assert dev.online is True
        assert hub.device(DID).online is True

        # Even after 3 consecutive TransportError writes, live LAN HELLO prevents false offline
        for _ in range(3):
            with pytest.raises(TransportError):
                await hub.set_props(DID, {(2, 1): 30})
        assert hub.device(DID).online is True

        # If Hub was forced offline externally (e.g. DeviceOffline), next periodic LAN HELLO heals it
        hub._mark_write_offline(DID)
        assert hub.device(DID).online is False
        dev.last_avail_pub -= 31.0
        t_lan._on_datagram(hello_pkt, ("192.168.1.88", 54321))
        assert hub.device(DID).online is True
    finally:
        hub.stop()


async def test_miio_lan_parks_rpc_unsupported_speaker_while_keeping_lan_online() -> None:
    bus = EventBus()
    t_lan = MiioLanTransport(bus, subscribe=False)
    t_lan._udp = SimpleNamespace(sendto=lambda *_a, **_kw: None)
    t_lan.health.connected = True
    info = DeviceInfo(
        did=DID,
        model="xiaomi.wifispeaker.l05c",
        name="次卧音箱",
        urn=L05C_URN,
        ip="192.168.1.88",
        token="00112233445566778899aabbccddeeff",
        online=True,
    )
    t_lan.add_device(info)
    dev = t_lan._devs[DID]
    dev.online = True

    from unihome.transports.miio_lan.transport import MiioError

    async def _fake_req(*_a, **_kw):
        raise MiioError(-32601, "Method not found")

    t_lan._request = _fake_req  # type: ignore[method-assign]
    assert t_lan.can_reach(DID) is True
    with pytest.raises(NotSupported):
        await t_lan.get_props([PropKey(DID, 2, 1)])
    assert dev.rpc_unsupported is True
    assert t_lan.can_reach(DID) is False
    assert dev.online is True


async def test_central_mips_skips_speaker_text_actions_for_instant_cloud_failover() -> None:
    bus = EventBus()
    central = CentralMipsTransport(
        bus,
        CentralMipsConfig(host="192.168.1.2"),
    )
    central.state = "connected"
    central.health.connected = True
    central._mqtt = SimpleNamespace(connected=True)  # type: ignore[assignment]
    central._devlist_known = True
    central._devices[DID] = DeviceInfo(
        did=DID,
        model="xiaomi.wifispeaker.l05c",
        name="次卧音箱",
        urn=L05C_URN,
        online=True,
        extra={"specV2Access": True},
    )
    with pytest.raises(NotSupported, match="cloud MiBrain"):
        await central.call_action(ActionCall(did=DID, siid=5, aiid=3, params=("你好",)))
    with pytest.raises(NotSupported, match="cloud MiBrain"):
        await central.call_action(ActionCall(did=DID, siid=5, aiid=4, params=("关灯", False)))


async def test_mina_nlp_execute_and_l05c_text_entities_and_service(hass) -> None:
    # 1. Verify MinaClient.nlp_execute ubus payload
    sent: list[tuple[str, str, dict[str, Any]]] = []
    client = MinaClient.__new__(MinaClient)

    async def _fake_ubus(dev: MinaDevice, method: str, path: str, message: dict[str, Any]) -> bool:
        sent.append((method, path, message))
        return True

    client.ubus = _fake_ubus  # type: ignore[method-assign]
    mdev = MinaDevice(device_id="mina-dev-1", hardware="L05C", miot_did=DID, name="次卧音箱")
    assert await client.nlp_execute(mdev, "打开次卧灯", silent=False) is True
    assert sent[-1] == ("ai_service", "mibrain", {"tts": 1, "nlp": 1, "nlp_text": "打开次卧灯"})
    assert await client.nlp_execute(mdev, "关闭次卧灯", silent=True) is True
    assert sent[-1] == ("ai_service", "mibrain", {"tts": 0, "nlp": 1, "nlp_text": "关闭次卧灯"})

    # 2. Verify customizes on xiaomi.wifispeaker.l05c exclude broken clock & play_loop_mode
    #    and expose BOTH play_text and execute_text_directive as Platform.TEXT entities
    spec = parse_spec(_l05c_spec_doc())
    ents = build_entities_for_model(spec, "xiaomi.wifispeaker.l05c")
    keys = {e.key for e in ents}
    assert "text_action_5_3" in keys
    assert "text_action_5_4" in keys
    assert not any(e.siid == 6 for e in ents)
    assert not any(
        r.siid == 3 and r.piid == 3
        for e in ents
        for r in e.props.values()
    )

    # 3. Verify HA UniHomeText action entities and intelligent_speaker service with MiNA + MIoT fallback
    from .conftest import Harness

    loader = SpecLoader(None, None)
    loader.add(_l05c_spec_doc(), model="xiaomi.wifispeaker.l05c")
    h = Harness(hass, loader)
    h.add(
        TransportKind.XIAOMIHUB,
        [DeviceInfo(did=DID, model="xiaomi.wifispeaker.l05c", name="次卧音箱", urn=L05C_URN, protocol="wifi")],
        state={(DID, 2, 1): 35, (DID, 3, 1): 0},
    )
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup()
    await hass.async_block_till_done()
    t_cloud = h.transports[TransportKind.XIAOMIHUB]

    # OAuth-only (no MiNA passToken): intelligent_speaker and text entities seamlessly run MIoT actions on cloud_http
    all_ents = h.entities(entry)
    play_ent = next(e for u, e in all_ents.items() if u.endswith("text_action_5_3"))
    exec_ent = next(e for u, e in all_ents.items() if u.endswith("text_action_5_4"))

    await play_ent.async_set_value("测试播报")
    assert (t_cloud.actions[-1].siid, t_cloud.actions[-1].aiid, list(t_cloud.actions[-1].params)) == (
        5,
        3,
        ["测试播报"],
    )
    assert play_ent.native_value == "测试播报"

    await exec_ent.async_set_value("打开空调")
    assert (t_cloud.actions[-1].siid, t_cloud.actions[-1].aiid, list(t_cloud.actions[-1].params)) == (
        5,
        4,
        ["打开空调", False],
    )
    assert exec_ent.native_value == "打开空调"

    # With MiNA session present: l05c prefers MiNA ubus for both play ("mina_tts") and execute ("mina_nlp")
    from custom_components.unihome.bridges import xiaoai

    rt = entry.runtime_data
    mgr = xiaoai.get_manager(hass, rt)
    mgr._loaded = True
    mgr.client.device_list = AsyncMock(return_value=[mdev])  # type: ignore[method-assign]
    mgr.client.tts = AsyncMock(return_value=True)  # type: ignore[method-assign]
    mgr.client.nlp_execute = AsyncMock(return_value=True)  # type: ignore[method-assign]

    res_play = await hass.services.async_call(
        "unihome",
        "intelligent_speaker",
        {"did": DID, "text": "晚上好", "mode": "play"},
        return_response=True,
    )
    assert res_play["method"] == "mina_tts"
    mgr.client.tts.assert_awaited_once_with(mdev, "晚上好")

    res_exec = await hass.services.async_call(
        "unihome",
        "intelligent_speaker",
        {"did": DID, "text": "把音量调到20", "mode": "execute", "silent": True},
        return_response=True,
    )
    assert res_exec["method"] == "mina_nlp"
    mgr.client.nlp_execute.assert_awaited_once_with(mdev, "把音量调到20", silent=True)
