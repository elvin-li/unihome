import asyncio
import json

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, PropKey, TransportKind
from unihome.transports.base import NotSupported
from unihome.transports.cloud import CloudHttpTransport, CloudMqttTransport, OAuthApi
from tests.cloud.fakes import FAKE_CLIENT_ID, FakeBroker
from tests.cloud.test_oauth_http import logged_in


async def test_push_to_bus(cloud):
    oauth = await logged_in(cloud)
    broker = await FakeBroker(username=FAKE_CLIENT_ID, password=cloud.access_token).start()
    bus = EventBus()
    props, events, avail = [], [], []
    bus.subscribe(topics.PROP, props.append)
    bus.subscribe(topics.EVENT, events.append)
    bus.subscribe(topics.AVAILABILITY, avail.append)
    http = CloudHttpTransport(EventBus(), OAuthApi(oauth), list_on_start=False)
    ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
    t = CloudMqttTransport(bus, oauth, endpoints=ep, device_source=http, client_uuid="abc",
                           backoff_min=0.02, backoff_max=0.05)
    assert t.supports_push and not t.can_reach("1001")
    await t.start()
    await t.client.wait_connected(2)
    for _ in range(50):
        if broker.clients and len(broker.clients[0]["subs"]) == 9:
            break
        await asyncio.sleep(0.02)
    assert t.watched == {"1001", "blt.3.abc", "1002"}
    assert broker.connects[0]["client_id"] == "ha.abc"
    assert t.health.connected

    await broker.publish("device/1001/up/properties_changed/2/1",
                         json.dumps({"params": {"did": "1001", "siid": 2, "piid": 1, "value": False}}).encode(), 1)
    await broker.publish("device/1001/up/event_occured/4/1",
                         json.dumps({"params": {"did": "1001", "siid": 4, "eiid": 1,
                                                "arguments": [{"piid": 1, "value": 3}]}}).encode())
    await broker.publish("device/1002/state/online", json.dumps({"device_id": "1002", "event": "offline"}).encode())
    await broker.publish("device/1001/up/properties_changed/2/1", b"not json")
    for _ in range(50):
        if props and events and avail:
            break
        await asyncio.sleep(0.02)
    assert props[0].key == PropKey("1001", 2, 1) and props[0].value is False
    assert props[0].source is TransportKind.CLOUD_MQTT and len(props) == 1
    assert events[0].siid == 4 and events[0].eiid == 1 and events[0].args == [{"piid": 1, "value": 3}]
    assert avail == [("1002", False, TransportKind.CLOUD_MQTT)]

    for coro in (t.get_props([]), t.set_props([]), t.call_action(ActionCall("1", 1, 1))):
        with pytest.raises(NotSupported):
            await coro
    await t.unwatch("1002")
    assert "device/1002/state/#" not in broker.clients[0]["subs"]
    await t.stop()
    assert not t.health.connected
    await http.stop()
    await broker.close()


async def test_rejected_token_forces_refresh(cloud):
    oauth = await logged_in(cloud)
    old = cloud.access_token
    # broker only accepts the *next* token, which a refresh will produce
    broker = await FakeBroker(username=FAKE_CLIENT_ID, password="fake-access-3").start()
    ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
    t = CloudMqttTransport(EventBus(), oauth, endpoints=ep, backoff_min=0.02, backoff_max=0.05)
    await t.start()
    await t.client.wait_connected(3)
    assert broker.connects[0]["password"] == old and broker.connects[-1]["password"] == "fake-access-3" == cloud.access_token
    assert t.health.errors >= 1 and t.health.connected
    await t.stop()
    await oauth.close()
    await broker.close()


async def test_cloud_mqtt_sets_real_ssl_attr_and_reports_connect_error(cloud):
    oauth = await logged_in(cloud)
    # Close an ephemeral port so connect fails immediately with OSError
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
    ep = cloud.endpoints().with_overrides(mqtt_host="127.0.0.1", mqtt_port=closed_port, mqtt_tls=True)
    t = CloudMqttTransport(EventBus(), oauth, endpoints=ep, backoff_min=0.02, backoff_max=0.05)
    assert t.client.ssl is None and t.client._ssl is None
    await t.start()
    try:
        # Must populate underlying _ssl (not just create an unused attribute)
        assert t.client.ssl is not None and t.client._ssl is t.client.ssl
        for _ in range(30):
            if t.health.errors >= 1:
                break
            await asyncio.sleep(0.05)
        assert t.health.errors >= 1
        assert t.health.last_error
        # R9 links: the client keeps retrying with backoff, so the path says so (it showed
        # "idle" here before, which read as "not trying")
        assert t.health.state == "connecting" and not t.health.connected
    finally:
        await t.stop()
        await oauth.close()


async def test_cloud_mqtt_batches_initial_dids_into_chunks(cloud):
    oauth = await logged_in(cloud)
    broker = await FakeBroker(username=FAKE_CLIENT_ID, password=cloud.access_token).start()
    ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
    dids = [str(1000 + i) for i in range(20)]  # 20 * 3 = 60 topics -> chunks of 16
    t = CloudMqttTransport(
        EventBus(), oauth, endpoints=ep, initial_dids=dids,
        backoff_min=0.02, backoff_max=0.05,
    )
    await t.start()
    try:
        await t.client.wait_connected(2)
        for _ in range(50):
            if broker.clients and len(broker.clients[0]["subs"]) == 60:
                break
            await asyncio.sleep(0.02)
        assert len(broker.clients[0]["subs"]) == 60
        assert t.health.connected and t.health.errors == 0
    finally:
        await t.stop()
        await oauth.close()
        await broker.close()


async def test_routine_connected_rotation_does_not_inflate_errors(cloud):
    oauth = await logged_in(cloud)
    t = CloudMqttTransport(EventBus(), oauth, endpoints=cloud.endpoints())
    t._stopped = False
    t.health.connected = True
    t._on_disconnect(EOFError("eof"))
    assert t.health.errors == 0
    assert t.health.last_error == "eof"
    # Disconnecting while not connected still increments error count for genuine outage
    t._on_disconnect(OSError("network down"))
    assert t.health.errors == 1
    await oauth.close()
