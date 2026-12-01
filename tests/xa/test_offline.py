"""P0-8: boot with the cloud unreachable, and a central hub whose device list times out once."""
from __future__ import annotations

import asyncio
import time

from homeassistant.helpers import issue_registry as ir

from unihome.core import bus as topics
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import TransportError
from unihome.transports.cloud import CloudError

from tests.ha.conftest import FAKE_TOKEN, LIGHT_URN, PLUG_URN
from .conftest import DOMAIN, FakeTransport, stored_account


def dev(did, kind="light", **kw) -> DeviceInfo:
    model, urn = ("fake.light.v1", LIGHT_URN) if kind == "light" else ("fake.plug.v1", PLUG_URN)
    return DeviceInfo(did=did, model=model, name=f"dev {did}", urn=urn, **kw)


class UnreachableCloud(FakeTransport):
    """Cloud path whose server never answers (DNS / route failure, not an auth problem)."""

    async def start(self) -> None:
        self.started = True
        self.health.connected = False
        self.health.last_error = "cannot connect to host"

    def can_reach(self, did: str) -> bool:
        return True

    async def get_props(self, keys):
        raise CloudError("cannot connect to host")

    async def set_props(self, values):
        raise CloudError("cannot connect to host")

    async def list_devices(self):
        raise CloudError("cannot connect to host")


class FlakyCentral(FakeTransport):
    """Central hub whose first device list times out; it recovers on its own."""

    def __init__(self, *a, retry_s: float = 0.2, **kw) -> None:
        super().__init__(*a, **kw)
        self.retry_s, self.attempts, self._task = retry_s, 0, None

    async def start(self) -> None:
        self.started = True
        await self._connect()

    async def _connect(self) -> None:
        self.attempts += 1
        if self.attempts == 1:
            self.health.connected = False
            self.health.state = "idle"
            self.health.last_error = "session setup failed: device list timed out"
            self._task = asyncio.get_running_loop().create_task(self._retry())
            return
        self.health.connected = True
        self.health.state = "connected"
        devs = [DeviceInfo(did=d.did, model=d.model, name=d.name, urn=d.urn, online=True)
                for d in self.devices.values()]
        for d in devs:      # like the real transport's device list: availability, then devices
            self.bus.publish(topics.AVAILABILITY, (d.did, True, self.kind))
        self.bus.publish(topics.DEVICES, (self.kind, devs))

    async def _retry(self) -> None:
        await asyncio.sleep(self.retry_s)
        await self._connect()

    def drop(self) -> None:
        """Link lost: devices it serves are reported offline (what the real transport does)."""
        self.health.connected = False
        for did in self.devices:
            self.bus.publish(topics.AVAILABILITY, (did, False, self.kind))

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        await super().stop()

    async def get_props(self, keys):
        if not self.health.connected:
            raise TransportError("central_mips: not connected")
        return await super().get_props(keys)

    async def set_props(self, values):
        if not self.health.connected:
            raise TransportError("central_mips: not connected")
        return await super().set_props(values)


def _account(harness, devices):
    acc = stored_account(devices)
    acc["central"] = {"cn": "fake-cn", "cert_pem": "FAKE CERT", "key_pem": "FAKE KEY", "ca_pem": "FAKE CA"}
    harness.store_mem["unihome.cloud_account"] = acc
    harness.store_mem["unihome.cloud_token"] = {"kind": "legacy", "note": "fake session"}

    class DeadApi:
        style = "legacy"

        async def _call(self, path, payload):
            raise CloudError("cannot connect to host")

    harness.account_kw = {"restore": lambda region, store: DeadApi()}


async def test_cloud_unreachable_from_boot_local_paths_work_within_5s(hass, harness):
    t0 = time.monotonic()
    _account(harness, [
        {"did": "c1", "model": "fake.light.v1", "name": "central lamp"},
        {"did": "m1", "model": "fake.plug.v1", "name": "lan plug", "ip": "192.0.2.21", "token": FAKE_TOKEN},
        {"did": "x1", "model": "fake.light.v1", "name": "hub lamp"},
        {"did": "b1", "model": "fake.plug.v1", "name": "ble plug", "protocol": "ble"},
    ])
    state = {("c1", 2, 1): False, ("m1", 2, 1): False, ("x1", 2, 1): False}
    harness.add(TransportKind.CENTRAL_MIPS, [dev("c1", online=True)], state=state)
    harness.add(TransportKind.MIIO_LAN, [dev("m1", "plug", online=True)], state=state)
    harness.add(TransportKind.XIAOMIHUB, [dev("x1", online=True)], state=state)
    harness.add(TransportKind.CLOUD_HTTP, [])
    harness.custom[TransportKind.CLOUD_HTTP] = lambda ctx, spec: UnreachableCloud(ctx.bus, TransportKind.CLOUD_HTTP)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(mode="cloud", options={"central_hosts": [{"host": "192.0.2.40", "port": 8883}]})
    rt = entry.runtime_data
    built = {k for k in harness.built}
    assert built == {TransportKind.CENTRAL_MIPS, TransportKind.MIIO_LAN, TransportKind.XIAOMIHUB,
                     TransportKind.CLOUD_HTTP}

    # BLE: the passive adapter reports the plug's advertisement
    rt.bus.publish(topics.DEVICES, (TransportKind.BLE, [dev("b1", "plug", online=True, protocol="ble")]))
    rt.bus.publish(topics.PROP, PropValue(PropKey("b1", 2, 1), True, source=TransportKind.BLE))
    await hass.async_block_till_done()

    for did in ("c1", "m1", "x1", "b1"):
        assert rt.available(did), did
    for did, kind in (("c1", TransportKind.CENTRAL_MIPS), ("m1", TransportKind.MIIO_LAN),
                      ("x1", TransportKind.XIAOMIHUB)):
        await rt.async_set(did, {(2, 1): True})
        assert harness.transports[kind].state[(did, 2, 1)] is True
    assert rt.value("b1", 2, 1) is True
    assert time.monotonic() - t0 < 5.0
    # unreachable is not "login expired": no reauth, no issue
    assert "_reauth" not in hass.data
    assert (DOMAIN, "login_expired") not in ir.issues(hass)


async def test_central_device_list_timeout_then_recovery_without_restart(hass, harness):
    _account(harness, [{"did": "c1", "model": "fake.light.v1", "name": "lamp"},
                       {"did": "c2", "model": "fake.plug.v1", "name": "plug"}])
    harness.account_kw = {"restore": None}
    state = {("c1", 2, 1): False, ("c2", 2, 1): False}
    harness.add(TransportKind.CENTRAL_MIPS, [dev("c1"), dev("c2", "plug")], state=state)
    harness.custom[TransportKind.CENTRAL_MIPS] = lambda ctx, spec: FlakyCentral(
        ctx.bus, TransportKind.CENTRAL_MIPS, spec["devices"], state=spec["state"])
    entry = await harness.setup(options={"central_hosts": [{"host": "192.0.2.40", "port": 8883}]})
    rt = entry.runtime_data
    central = harness.transports[TransportKind.CENTRAL_MIPS]
    assert central.attempts == 1 and not central.health.connected

    await asyncio.sleep(0.4)          # it retries by itself
    await hass.async_block_till_done()
    assert central.attempts == 2
    for did in ("c1", "c2"):
        assert rt.hub.device(did).online is True
    await rt.async_set("c1", {(2, 1): True})
    assert central.state[("c1", 2, 1)] is True

    # a second fault later: devices go offline, then come back with the hub
    rt.supervisor._tick()
    central.drop()
    await hass.async_block_till_done()
    assert not rt.available("c1") and not rt.available("c2")
    rt.supervisor._tick()
    for did in ("c1", "c2"):
        rt.supervisor.reads.last_read.pop(did, None)
        rt.supervisor.reads.boot_read.pop(did, None)
    await central._connect()
    rt.supervisor._tick()
    await asyncio.sleep(0.6)
    await hass.async_block_till_done()
    assert rt.available("c1") and rt.available("c2")
    assert set(rt.supervisor.reads.last_read) == {"c1", "c2"}      # re-read after recovery
    await rt.async_set("c2", {(2, 1): True})
    assert central.state[("c2", 2, 1)] is True
    assert hass.config_entries.reloads == 0 and entry.runtime_data is rt
