"""Regression tests for Mijia BLE wireless switch (xiaomi.remote.mcn002) multi-path event dedup."""
from __future__ import annotations

import json
from typing import Any

import pytest

from custom_components.unihome.core.supervisor import EventGate, PathWatch
from custom_components.unihome.event import event_attributes, resolve_event_type
from unihome.ble import catalog as ble_cat
from unihome.core import bus as busmod
from unihome.core.bus import EventBus
from unihome.core.entities import build_entities
from unihome.core.hub import Hub
from unihome.core.spec import DeviceSpec, parse_spec
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootConfig, MqttBridge

MCN002_DID = "blt.3.1mb2atkks4c00"
MCN002_MODEL = "xiaomi.remote.mcn002"
MCN002_URN = "urn:miot-spec-v2:device:remote-control:0000A021:xiaomi-mcn002:1:0000D057"

MCN002_SPEC_DOC: dict[str, Any] = {
    "type": MCN002_URN,
    "description": "Remote Control",
    "services": [
        {
            "iid": 1,
            "type": "urn:miot-spec-v2:service:device-information:00007801:xiaomi-mcn002:1:0000D057",
            "description": "Device Information",
            "properties": [],
        },
        {
            "iid": 2,
            "type": "urn:miot-spec-v2:service:switch-sensor-for-ble:000078B0:xiaomi-mcn002:1:0000D057",
            "description": "Switch Sensor For BLE",
            "properties": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:property:button-type:0000011F:xiaomi-mcn002:1:0000D057",
                    "description": "Button Type",
                    "format": "uint8",
                    "access": [],
                    "value-list": [
                        {"value": 0, "description": "Left Button"},
                        {"value": 1, "description": "Right Button"},
                        {"value": 2, "description": "Left And Right Button"},
                    ],
                },
                {
                    "iid": 1020,
                    "type": "urn:miot-spec-v2:property:mode:00000008:xiaomi-mcn002:1:0000D057",
                    "description": "Mode",
                    "format": "uint8",
                    "access": ["notify", "read"],
                    "value-list": [
                        {"value": 0, "description": "Multiple Click"},
                        {"value": 1, "description": "Quick Single Click"},
                    ],
                },
            ],
            "events": [
                {
                    "iid": 1012,
                    "type": "urn:miot-spec-v2:event:click:00005007:xiaomi-mcn002:1:0000D057",
                    "description": "Press",
                    "arguments": [2],
                },
                {
                    "iid": 1013,
                    "type": "urn:miot-spec-v2:event:double-click:00005008:xiaomi-mcn002:1:0000D057",
                    "description": "Double press",
                    "arguments": [2],
                },
                {
                    "iid": 1014,
                    "type": "urn:miot-spec-v2:event:long-press:00005009:xiaomi-mcn002:1:0000D057",
                    "description": "Press and hold",
                    "arguments": [2],
                },
                {
                    "iid": 1028,
                    "type": "urn:miot-spec-v2:event:device-be-reset:0000503C:xiaomi-mcn002:1:0000D057",
                    "description": "Reset",
                    "arguments": [],
                },
            ],
        },
        {
            "iid": 3,
            "type": "urn:miot-spec-v2:service:battery:00007805:xiaomi-mcn002:1:0000D057",
            "description": "Battery",
            "properties": [
                {
                    "iid": 1003,
                    "type": "urn:miot-spec-v2:property:battery-level:00000014:xiaomi-mcn002:1:0000D057",
                    "description": "Battery Level",
                    "format": "uint8",
                    "access": ["notify", "read"],
                    "unit": "percentage",
                    "value-range": [0, 100, 1],
                },
            ],
            "events": [
                {
                    "iid": 1001,
                    "type": "urn:miot-spec-v2:event:low-battery:00005003:xiaomi-mcn002:1:0000D057",
                    "description": "Low Battery",
                    "arguments": [],
                },
            ],
        },
    ],
}


class _DummyRouter:
    async def get_props(self, keys: list[PropKey]) -> list[PropValue]:
        return [PropValue(k, None, -1) for k in keys]

    async def set_props(self, values: list[PropValue]) -> list[PropValue]:
        return list(values)

    async def call_action(self, call: Any) -> dict[str, Any]:
        return {"code": 0}


class _FakeMqttClient:
    def __init__(self) -> None:
        self._cb: Any = None

    def on_message(self, cb: Any) -> None:
        self._cb = cb

    def on_close(self, cb: Any) -> None:
        pass

    async def connect(self) -> None:
        pass

    async def subscribe(self, topics: Any) -> None:
        pass

    async def disconnect(self) -> None:
        pass

    async def publish(self, topic: str, payload: bytes) -> None:
        pass


def _mcn002_spec() -> DeviceSpec:
    return parse_spec(MCN002_SPEC_DOC)


def test_gateway_root_intra_gateway_ble_and_miio_dual_report_dedup() -> None:
    """One press reported via _async.ble_event (x3 frmCnt burst) + miio/report + central/report fires once."""
    now = [1000.0]
    bus = EventBus()
    hub = Hub(bus, _DummyRouter(), validate=False)
    hub.start()
    dev = DeviceInfo(did=MCN002_DID, model=MCN002_MODEL, urn=MCN002_URN, protocol="ble", online=True)
    spec = _mcn002_spec()
    hub.merge_devices(TransportKind.GATEWAY_ROOT, [dev])
    hub.set_spec(MCN002_DID, spec)

    watch = PathWatch(lambda: now[0])
    gate = EventGate(watch, lambda: now[0])
    core_descs = build_entities(spec, MCN002_MODEL)
    click_desc = next(d for d in core_descs if d.key == "event_2_1012")
    action_desc = next(d for d in ble_cat.ble_entities(MCN002_MODEL) if d.key == "action")

    fired_clicks: list[tuple[str, dict[str, Any]]] = []
    fired_actions: list[str] = []

    def _on_bus_ev(ev: Event) -> None:
        if not gate.admit(ev):
            return
        ct = resolve_event_type(click_desc, ev)
        if ct is not None:
            fired_clicks.append((ct, event_attributes(ev, spec)))
        at = resolve_event_type(action_desc, ev)
        if at is not None:
            fired_actions.append(at)

    bus.subscribe(busmod.EVENT, _on_bus_ev)

    bridge = MqttBridge(
        bus,
        _FakeMqttClient(),
        GatewayRootConfig(host="192.168.1.10", port=1883, devices=[dev]),
    )
    bridge.clock = lambda: now[0]

    ble_pkt = json.dumps({
        "method": "_async.ble_event",
        "params": {
            "dev": {"did": MCN002_DID, "pdid": 22888},
            "evt": [{"eid": 0x4A0C, "edata": "00"}],
            "frmCnt": 159,
            "gwts": 1735406350,
        },
    }).encode()
    miio_pkt = json.dumps({
        "method": "event_occured",
        "params": {"did": MCN002_DID, "siid": 2, "eiid": 1012, "arguments": [{"piid": 2, "value": 0}]},
    }).encode()

    # 3 repeated advertising packets with the same frmCnt=159 + miio/report + delayed central/report
    bridge._on_message("miio/report", ble_pkt)
    now[0] += 0.04
    bridge._on_message("miio/report", ble_pkt)
    now[0] += 0.05
    bridge._on_message("miio/report", miio_pkt)
    now[0] += 1.40
    bridge._on_message("miio/report", ble_pkt)
    bridge._on_message("central/report", miio_pkt)

    assert len(fired_clicks) == 1
    assert fired_clicks[0][0] == "click"
    assert fired_clicks[0][1]["button_type"] == "Left Button"
    assert fired_actions == ["button_1_single"]

    # Intentional rapid human second click 320ms later (frmCnt=160) MUST fire immediately
    now[0] += 0.32
    ble_pkt_2 = json.dumps({
        "method": "_async.ble_event",
        "params": {
            "dev": {"did": MCN002_DID, "pdid": 22888},
            "evt": [{"eid": 0x4A0C, "edata": "00"}],
            "frmCnt": 160,
            "gwts": 1735406352,
        },
    }).encode()
    bridge._on_message("miio/report", ble_pkt_2)
    bridge._on_message("miio/report", miio_pkt)

    assert len(fired_clicks) == 2
    assert fired_actions == ["button_1_single", "button_1_single"]
    hub.stop()


@pytest.mark.parametrize("use_python_fallback", [False, True])
def test_five_path_and_multi_gateway_asymmetric_args_and_2s_relay_dedup(
    monkeypatch: pytest.MonkeyPatch,
    use_python_fallback: bool,
) -> None:
    """Reproduces 5-path setup (gateway_root x2, xiaomihub, ble, central_mips, cloud_mqtt) with 0s & 2s skew."""
    import custom_components.unihome.core.supervisor as sup_mod

    if use_python_fallback:
        monkeypatch.setattr(sup_mod, "_get_native_event_gate_cls", lambda: None)

    now = [5000.0]
    watch = PathWatch(lambda: now[0])
    gate = EventGate(watch, lambda: now[0])
    spec = _mcn002_spec()
    click_desc = next(d for d in build_entities(spec, MCN002_MODEL) if d.key == "event_2_1012")
    action_desc = next(d for d in ble_cat.ble_entities(MCN002_MODEL) if d.key == "action")

    admitted: list[Event] = []

    def _deliver(ev: Event) -> None:
        if gate.admit(ev):
            admitted.append(ev)

    # 1. t=0.00s: gateway_root #1 (bedroom) via bridged _async.ble_event
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": 0}],
        ts=now[0],
        source=TransportKind.GATEWAY_ROOT,
        origin="ble_bridged:6.1:192.168.1.10:1883#ble",
    ))
    # 2. t=0.01s: gateway_root #2 (living room) hears the same BLE broadcast on miio/report
    now[0] += 0.01
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": 0}],
        ts=now[0],
        source=TransportKind.GATEWAY_ROOT,
        origin="192.168.1.11:1883",
    ))
    # 3. t=0.03s: xiaomihub Link raw BLE bridge
    now[0] += 0.02
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": 0, "action": "button_1_single", "ts": 1735406350}],
        ts=now[0],
        source=TransportKind.XIAOMIHUB,
        origin="ble_bridged:6.1",
    ))
    # 4. t=0.05s: local BleAdapter
    now[0] += 0.02
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": 0}],
        ts=now[0],
        source=TransportKind.BLE,
        origin="ble_bridged:6.1",
    ))
    # 5. t=1.85s (~2s gap as in 01:18:10 -> 01:18:12): central_mips delivers wrapped/positional args
    now[0] += 1.80
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[0],
        ts=now[0],
        source=TransportKind.CENTRAL_MIPS,
        origin="192.168.1.50:18883",
    ))
    # 6. t=2.15s: second central hub delivers list-wrapped value [{"piid": 2, "value": [0]}]
    now[0] += 0.30
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": [0]}],
        ts=now[0],
        source=TransportKind.CENTRAL_MIPS,
        origin="192.168.1.51:18883",
    ))
    # 7. t=2.30s: cloud_mqtt delivers stripped empty arguments []
    now[0] += 0.15
    _deliver(Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[],
        ts=now[0],
        source=TransportKind.CLOUD_MQTT,
    ))

    assert len(admitted) == 1
    assert gate.dropped["other_path"] == 6
    assert resolve_event_type(click_desc, admitted[0]) == "click"
    assert resolve_event_type(action_desc, admitted[0]) == "button_1_single"

    # Pressing Right Button (value=1) and Both Buttons (value=2) right away on other paths MUST NOT be suppressed
    now[0] += 0.05
    ev_right = Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[1],
        ts=now[0],
        source=TransportKind.CENTRAL_MIPS,
        origin="192.168.1.50:18883",
    )
    _deliver(ev_right)
    now[0] += 0.05
    ev_both = Event(
        did=MCN002_DID,
        siid=2,
        eiid=1012,
        args=[{"piid": 2, "value": 2}],
        ts=now[0],
        source=TransportKind.XIAOMIHUB,
    )
    _deliver(ev_both)

    assert len(admitted) == 3
    assert resolve_event_type(action_desc, ev_right) == "button_2_single"
    assert event_attributes(ev_right, spec)["button_type"] == "Right Button"
    assert resolve_event_type(action_desc, ev_both) == "button_both_single"
    assert event_attributes(ev_both, spec)["button_type"] == "Left And Right Button"


def test_mcn002_xiaomihub_link_siid0_and_c_event_dual_channel_dedup() -> None:
    """LinkedXiaomiHubTransport must tag siid=0 BLE EIDs and C.EVENT frames with distinct origins."""
    from unihome.transports.xiaomihub.link import codec as C
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    now = [5000.0]
    bus = EventBus()
    spec = _mcn002_spec()
    hub = Hub(bus, _DummyRouter(), validate=False)
    hub.start()
    hub.merge_devices(
        TransportKind.XIAOMIHUB,
        [DeviceInfo(did=MCN002_DID, model=MCN002_MODEL, urn=MCN002_URN, protocol="ble", online=True)],
    )
    hub.set_spec(MCN002_DID, spec)
    tr = LinkedXiaomiHubTransport(bus)
    tr.health.instance_id = "192.168.1.2:18888"
    tr._active = "link"
    tr._set_devices([[1, MCN002_DID, MCN002_MODEL, "主卧遥控开关", "ble", True, {"pdid": 22888, "urn": MCN002_URN}]])

    watch = PathWatch(clock=lambda: now[0])
    gate = EventGate(watch, clock=lambda: now[0])
    admitted: list[Event] = []

    def _on_bus_event(ev: Event) -> None:
        if (ev.siid, ev.eiid) == (2, 1012) and gate.admit(ev):
            admitted.append(ev)

    bus.subscribe(busmod.EVENT, _on_bus_event)

    # 1) Local BLE / MIPS _async.ble_event arrives as siid=0 EID 0x4A0C
    tr._dispatch_push(C.PROPS, [[1, 0, 0x4A0C, "00"]], now[0])
    # 2) 1.4s later, MIPS event_occured arrives as C.EVENT (2, 1012, [0]) on the same link
    now[0] += 1.40
    tr._dispatch_push(C.EVENT, [1, 2, 1012, [0]], now[0])
    # 3) Second XiaomiHub instance hears the same press 0.2s later
    tr2 = LinkedXiaomiHubTransport(bus)
    tr2.health.instance_id = "192.168.1.3:18888"
    tr2._active = "link"
    tr2._set_devices([[1, MCN002_DID, MCN002_MODEL, "主卧遥控开关", "ble", True, {"pdid": 22888, "urn": MCN002_URN}]])
    now[0] += 0.20
    tr2._dispatch_push(C.PROPS, [[1, 0, 0x4A0C, "00"]], now[0])

    assert len(admitted) == 1
    assert gate.dropped["other_path"] == 2
    hub.stop()

