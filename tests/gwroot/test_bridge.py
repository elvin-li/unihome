"""MqttBridge decode-to-bus and GatewayRootTransport control paths."""
from __future__ import annotations

import asyncio
import json

import pytest

from unihome.core.bus import AVAILABILITY, EVENT, PROP
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.gateway_root.mqtt_bridge import (
    GatewayRootConfig,
    GatewayRootTransport,
)


def _transport(bus, fake_mqtt, **cfg):
    cfg.setdefault("get_timeout", 0.4)
    cfg.setdefault("set_timeout", 0.2)
    config = GatewayRootConfig(**cfg)
    return GatewayRootTransport(bus, config, mqtt_client=fake_mqtt)


async def test_start_subscribes_and_seeds_devices(bus, fake_mqtt):
    dev = DeviceInfo(did="lumi.a", model="lumi.sensor_ht")
    t = _transport(bus, fake_mqtt, devices=[dev])
    seen = []
    bus.subscribe("devices", lambda p: seen.append(p))
    await t.start()
    assert fake_mqtt.connected
    assert "zigbee/send" in fake_mqtt.subscribed and "miio/report" in fake_mqtt.subscribed
    assert t.can_reach("lumi.a")
    assert seen and seen[0][0] is TransportKind.GATEWAY_ROOT


async def test_inbound_zigbee_report_updates_bus_and_cache(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    props, avail = [], []
    bus.subscribe(PROP, props.append)
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    await fake_mqtt.feed("zigbee/send", {"cmd": "report", "did": "lumi.new",
                                         "mi_spec": [{"siid": 2, "piid": 1, "value": 21}]})
    assert len(props) == 1 and props[0].value == 21
    assert t.can_reach("lumi.new")  # auto-registered from the report
    assert avail and avail[0] == ("lumi.new", True, TransportKind.GATEWAY_ROOT)
    assert bus is t.bus
    # cache now serves get_props without any request to the gateway
    before = len(fake_mqtt.published)
    res = await t.get_props([PropKey("lumi.new", 2, 1)])
    assert res[0].value == 21 and len(fake_mqtt.published) == before


async def test_inbound_ble_event_to_bus(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    props, events = [], []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)
    await t.start()
    await fake_mqtt.feed("miio/report", {
        "method": "_async.ble_event",
        "params": {"dev": {"did": "blt.3.s"},
                   "evt": [{"eid": 0x1004, "edata": "e400"},
                           {"eid": 0x0003, "edata": "01"}]},
    })
    assert any(p.value == 22.8 for p in props)
    assert events and events[0].eiid == 2


async def test_get_props_requests_and_collects(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.q", model="m")])
    await t.start()
    key = PropKey("lumi.q", 2, 1)

    async def responder():
        # wait until the read command is published, then reply with a report
        for _ in range(50):
            if any(tp == "zigbee/recv" for tp, _ in fake_mqtt.published):
                break
            await asyncio.sleep(0.005)
        await fake_mqtt.feed("zigbee/send", {"cmd": "read_rsp", "did": "lumi.q",
                                             "mi_spec": [{"siid": 2, "piid": 1, "value": 99}]})

    resp = asyncio.ensure_future(responder())
    res = await t.get_props([key])
    await resp
    assert res[0].value == 99
    sent = json.loads(fake_mqtt.published[0][1])
    assert sent["cmd"] == "read" and fake_mqtt.published[0][0] == "zigbee/recv"


async def test_get_props_timeout_returns_error_code(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.q", model="m")])
    await t.start()
    res = await t.get_props([PropKey("lumi.q", 9, 9)])
    assert res[0].value is None and res[0].code == -1


async def test_set_props_publishes_and_times_out_without_echo(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")])
    await t.start()
    res = await t.set_props([PropValue(key=PropKey("lumi.w", 2, 1), value=True)])
    assert res[0].value is True and res[0].code == -704001  # G2: no echo is not success
    sent = json.loads(fake_mqtt.published[-1][1])
    assert sent["cmd"] == "write" and sent["mi_spec"][0]["value"] is True


async def test_set_props_uses_echo_when_present(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.w", model="m", protocol="zigbee")],
                   set_timeout=0.5)
    await t.start()
    key = PropKey("lumi.w", 2, 1)

    async def echo():
        for _ in range(50):
            if any(tp == "zigbee/recv" for tp, _ in fake_mqtt.published):
                break
            await asyncio.sleep(0.005)
        await fake_mqtt.feed("zigbee/send", {"cmd": "write_rsp", "did": "lumi.w",
                                             "mi_spec": [{"siid": 2, "piid": 1, "value": False}]})

    e = asyncio.ensure_future(echo())
    res = await t.set_props([PropValue(key=key, value=True)])
    await e
    assert res[0].value is False  # the gateway's echoed value wins


async def test_ble_set_and_action_not_supported(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="blt.3.s", model="m", protocol="ble")])
    await t.start()
    with pytest.raises(NotSupported):
        await t.set_props([PropValue(key=PropKey("blt.3.s", 2, 1), value=1)])
    with pytest.raises(NotSupported):
        await t.call_action(ActionCall(did="blt.3.s", siid=2, aiid=1))


async def test_call_action_publishes(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt, devices=[DeviceInfo(did="lumi.v", model="m", protocol="zigbee")])
    await t.start()
    out = await t.call_action(ActionCall(did="lumi.v", siid=4, aiid=1, params=(3,)))
    assert out["code"] == 0
    sent = json.loads(fake_mqtt.published[-1][1])
    assert sent["cmd"] == "action" and sent["mi_spec"][0]["in"] == [3]


async def test_control_requires_connection(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    with pytest.raises(TransportError):
        await t.get_props([PropKey("x", 1, 1)])


async def test_stop_disconnects(bus, fake_mqtt):
    t = _transport(bus, fake_mqtt)
    await t.start()
    await t.stop()
    assert not fake_mqtt.connected and not t.health.connected


async def test_supports_push(bus, fake_mqtt):
    assert _transport(bus, fake_mqtt).supports_push is True


async def test_set_excluded_skips_can_reach_and_push_decoding(bus, fake_mqtt):
    props, events, avail = [], [], []
    bus.subscribe(PROP, props.append)
    bus.subscribe(EVENT, events.append)
    bus.subscribe(AVAILABILITY, avail.append)

    t = _transport(
        bus,
        fake_mqtt,
        devices=[
            DeviceInfo(did="lumi.111", model="lumi.plug.v1", online=True),
            DeviceInfo(did="lumi.222", model="lumi.sensor.v1", online=True),
        ],
    )
    await t.start()
    t.set_excluded(["lumi.111", "blt.3.skip"])
    assert not t.can_reach("lumi.111")
    assert t.can_reach("lumi.222")

    await fake_mqtt.feed("zigbee/send", b'{"cmd":"report","did":"lumi.111","mi_spec":[{"siid":2,"piid":1,"value":true}]}')
    await fake_mqtt.feed("zigbee/send", b'{"cmd":"report","did":"lumi.111","mi_spec":[{"siid":3,"eiid":1}]}')
    await fake_mqtt.feed(
        "miio/report",
        b'{"method":"_async.ble_event","params":{"dev":{"did":"blt.3.skip"},"evt":[{"eid":4100,"edata":"e400"}]}}',
    )
    await fake_mqtt.feed("zigbee/send", b'{"cmd":"report","did":"lumi.222","mi_spec":[{"siid":2,"piid":1,"value":42}]}')

    assert [p.key.did for p in props] == ["lumi.222"]
    assert events == []
    assert not any(a.did in ("lumi.111", "blt.3.skip") for a in avail)

    t.set_excluded([])
    assert t.can_reach("lumi.111")
    await fake_mqtt.feed("zigbee/send", b'{"cmd":"report","did":"lumi.111","mi_spec":[{"siid":2,"piid":1,"value":false}]}')
    assert [p.key.did for p in props] == ["lumi.222", "lumi.111"]
    await t.stop()


async def test_bridge_open_disconnects_on_subscribe_failure(bus):
    class _SubFailClient:
        def __init__(self):
            self.disconnected = False

        def on_message(self, _h):
            pass

        async def connect(self):
            pass

        async def subscribe(self, _topics):
            raise ConnectionError("sub failed")

        async def publish(self, _t, _p, *, qos=0):
            pass

        async def disconnect(self):
            self.disconnected = True

    c = _SubFailClient()
    t = _transport(bus, c)
    with pytest.raises(ConnectionError):
        await t.start()
    assert c.disconnected is True


async def test_telnet_connect_failure_closes_socket_and_ssh_timeout_waits(monkeypatch):
    import asyncio
    from unihome.transports.gateway_root.shell import SshShell, TelnetShell

    closed = []

    class _FakeReader:
        async def read(self, _n):
            return b""  # triggers ConnectionError immediately

    class _FakeWriter:
        def close(self):
            closed.append("close")

        async def wait_closed(self):
            closed.append("wait")

    async def fake_open(*_a, **_kw):
        return _FakeReader(), _FakeWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open)
    sh = TelnetShell("127.0.0.1")
    with pytest.raises(ConnectionError):
        await sh.connect()
    assert closed == ["close", "wait"]

    proc_events = []

    class _FakeProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(10)
            return b"", b""

        def terminate(self):
            proc_events.append("terminate")

        def kill(self):
            proc_events.append("kill")

        async def wait(self):
            proc_events.append("wait")
            self.returncode = -9

    async def fake_exec(*_a, **_kw):
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    ssh = SshShell("127.0.0.1")
    with pytest.raises(TimeoutError):
        await ssh.run("echo hi", timeout=0.02)
    assert "wait" in proc_events


async def test_gateway_root_uses_gateway_did_not_host_and_seeds_unparented_subdevices(bus, fake_mqtt):
    from unihome.transports.gateway_root import _resolve_gateway_seed

    gw = DeviceInfo(did="gw100", model="lumi.gateway.mgl03", ip="192.0.2.50", mac="AA:BB:CC:DD:EE:FF")
    zb_child = DeviceInfo(did="lumi.158d0001", model="lumi.sensor_ht", protocol="zigbee", parent_did="gw100")
    ble_unparented = DeviceInfo(did="blt.3.abc", model="miaomiaoce.sensor_ht.t2", protocol="ble", parent_did=None)
    wifi_other = DeviceInfo(did="999", model="zhimi.airpurifier.v7", ip="192.0.2.99", parent_did=None)

    class _Tok:
        def devices(self):
            return [gw, zb_child, ble_unparented, wifi_other]

    class _Prov:
        tokens = _Tok()

    gw_did, seeded = _resolve_gateway_seed({"host": "192.0.2.50"}, _Prov())
    assert gw_did == "gw100"
    assert {d.did for d in seeded} == {"gw100", "lumi.158d0001", "blt.3.abc"}

    t = _transport(bus, fake_mqtt, host="192.0.2.50", gateway_did="gw100")
    await t.start()
    await fake_mqtt.feed("zigbee/send", {"cmd": "report", "did": "lumi.orphan", "mi_spec": [{"siid": 2, "piid": 1, "value": 1}]})
    assert t.bridge.devices["lumi.orphan"].parent_did == "gw100"
    assert t.add_devices([zb_child], gateway_did="gw100") == 1
    assert "lumi.158d0001" in t.bridge.devices
