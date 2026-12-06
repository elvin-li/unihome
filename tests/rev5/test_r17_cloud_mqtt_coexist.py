"""Regression tests for v0.1.23 cloud_mqtt client_uuid isolation and rc=0x8e self-healing."""
from __future__ import annotations

import asyncio
import hashlib
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.core.cloud import CloudAccountManager  # noqa: E402
from tests.cloud.fakes import FAKE_CLIENT_ID, FakeBroker, FakeCloud  # noqa: E402
from tests.cloud.test_oauth_http import logged_in  # noqa: E402
from unihome.core.bus import EventBus  # noqa: E402
from unihome.net.mqtt import MqttError  # noqa: E402
from unihome.transports.cloud import CloudMqttTransport, create_transport  # noqa: E402
from unihome.transports.cloud.mqtt_client import DISCONNECT, packet  # noqa: E402


class _MemStore:
    def __init__(self) -> None:
        self.data: Any = None

    async def async_load(self) -> Any:
        return self.data

    async def async_save(self, data: Any) -> None:
        self.data = data

    async def async_remove(self) -> None:
        self.data = None


class _TakeoverBroker(FakeBroker):
    """Fake MQTTv5 broker that kicks the older session with DISCONNECT rc=0x8e on duplicate client_id."""

    def __init__(self, *, username: str, password: str) -> None:
        super().__init__(username=username, password=password)
        self.kicks = 0
        self._active_by_cid: dict[str, dict[str, Any]] = {}
        broker = self

        class _HookedClients(list):
            def append(self, c: dict[str, Any]) -> None:
                super().append(c)
                cid = broker.connects[-1]["client_id"]
                old = broker._active_by_cid.get(cid)
                if old is not None and old is not c and not old["w"].is_closing():
                    broker.kicks += 1
                    old["w"].write(packet(DISCONNECT, 0, b"\x8e\x00"))
                    old["w"].close()
                broker._active_by_cid[cid] = c

        self.clients = _HookedClients()


def test_cloud_account_derives_dedicated_cloud_mqtt_uuid(tmp_path) -> None:
    acc = CloudAccountManager(
        SimpleNamespace(config=SimpleNamespace(config_dir=str(tmp_path))),
        store_factory=lambda _k: _MemStore(),
        client_id="unihome_install_42",
    )
    oauth = SimpleNamespace(
        client_id=FAKE_CLIENT_ID,
        device_id="ha.xh_same_id",
        endpoints=SimpleNamespace(mqtt_host="127.0.0.1", mqtt_port=1883, mqtt_tls=False),
    )
    acc.data = {"region": "cn", "devices": [{"did": "1001"}]}
    acc.api = SimpleNamespace(style="oauth", auth=oauth)

    session = acc.cloud()
    assert session is not None
    expected_uuid = hashlib.sha256(b"unihome-cloud-mqtt:unihome_install_42").hexdigest()[:32]
    assert session["mqtt_client_uuid"] == expected_uuid
    assert re.fullmatch(r"[0-9a-f]{32}", expected_uuid)
    assert expected_uuid != "xh_same_id" and expected_uuid != acc.client_id

    tr = create_transport("cloud_mqtt", EventBus(), options={"session": session})
    assert tr.client_uuid == expected_uuid
    assert tr.client.client_id == f"ha.{expected_uuid}"
    # Underlying OAuthClient.device_id stays untouched for Passport token refreshes.
    assert oauth.device_id == "ha.xh_same_id"


def test_cloud_mqtt_disconnect_rotates_only_on_session_taken_over() -> None:
    oauth = SimpleNamespace(
        client_id=FAKE_CLIENT_ID,
        device_id="ha.stable",
        endpoints=SimpleNamespace(mqtt_host="127.0.0.1", mqtt_port=1883, mqtt_tls=False),
    )
    tr = CloudMqttTransport(EventBus(), oauth, client_uuid="fixed_uuid_01")
    tr._stopped = False

    # Normal transient network errors preserve the configured client_id.
    tr._on_disconnect(ConnectionResetError("eof"))
    assert tr.client_uuid == "fixed_uuid_01"
    assert tr.client.client_id == "ha.fixed_uuid_01"

    # MQTT v5 rc=0x8e (Session taken over) rotates client_uuid and client.client_id before reconnect.
    tr._on_disconnect(MqttError("broker disconnect rc=0x8e", code=0x8E))
    assert tr.client_uuid != "fixed_uuid_01"
    assert re.fullmatch(r"[0-9a-f]{32}", tr.client_uuid)
    assert tr.client.client_id == f"ha.{tr.client_uuid}"
    assert "0x8e" in tr.health.last_error


async def test_cloud_mqtt_rc8e_takeover_heals_over_loopback_broker() -> None:
    cloud = await FakeCloud().start()
    oauth = await logged_in(cloud)
    broker = await _TakeoverBroker(username=FAKE_CLIENT_ID, password=cloud.access_token).start()
    try:
        ep = cloud.endpoints().with_overrides(mqtt_port=broker.port)
        shared_uuid = "colliding_client_uuid_01"
        t1 = CloudMqttTransport(
            EventBus(), oauth, endpoints=ep, initial_dids=["1001"],
            client_uuid=shared_uuid, backoff_min=0.02, backoff_max=0.05,
        )
        t2 = CloudMqttTransport(
            EventBus(), oauth, endpoints=ep, initial_dids=["2002"],
            client_uuid=shared_uuid, backoff_min=0.02, backoff_max=0.05,
        )
        await t1.start()
        try:
            await t1.client.wait_connected(2.0)
            await t2.start()
            try:
                await t2.client.wait_connected(2.0)
                # Wait for t1 to receive rc=0x8e, rotate client_id, reconnect cleanly, and clear last_error.
                for _ in range(100):
                    if (
                        broker.kicks >= 1
                        and t1.client_uuid != shared_uuid
                        and t1.health.connected
                        and t2.health.connected
                        and t1.health.last_error == ""
                    ):
                        break
                    await asyncio.sleep(0.02)

                assert broker.kicks == 1
                assert t1.client_uuid != shared_uuid
                assert t1.client.client_id == f"ha.{t1.client_uuid}"
                assert t2.client.client_id == f"ha.{shared_uuid}"
                assert t1.health.connected and t1.health.last_error == ""
                assert t2.health.connected and t2.health.last_error == ""
                # Subscriptions were re-established after rotating client_id.
                assert "device/1001/up/properties_changed/#" in broker.clients[-1]["subs"] or any(
                    "device/1001/up/properties_changed/#" in c["subs"]
                    for cid, c in broker._active_by_cid.items()
                    if cid == t1.client.client_id
                )
            finally:
                await t2.stop()
        finally:
            await t1.stop()
    finally:
        await oauth.close()
        await broker.close()
        await cloud.close()
