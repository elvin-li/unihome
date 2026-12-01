"""P0-7: firmware version on the HA device page, newest of cloud / hub / LAN."""
from __future__ import annotations

from homeassistant.helpers import device_registry as dr

from custom_components.unihome.cloud import snapshot_to_dict
from custom_components.unihome.runtime import sw_version, version_key
from unihome.core import bus as topics
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import AccountSnapshot
from unihome.transports.cloud.api import parse_device

from tests.ha.conftest import light_info
from .conftest import DOMAIN, stored_account


def test_cloud_row_keeps_fw_version():
    d = parse_device({"did": "1001", "model": "fake.light.v1", "name": "Lamp",
                      "extra": {"fw_version": "2.1.5_0033", "isSetPincode": 0}})
    snap = AccountSnapshot(region="cn", auth_style="legacy", user_id="1", devices=[d], homes=[])
    assert snapshot_to_dict(snap)["devices"][0]["fw_version"] == "2.1.5_0033"


def test_newest_version_wins():
    assert version_key("1.4.1_0012") == (1, 4, 1, 12)
    info = DeviceInfo(did="1", model="m", extra={"cloud_fw_version": "1.4.1_0012", "fw_version": "1.10.0"})
    assert sw_version(info) == "1.10.0"
    info = DeviceInfo(did="1", model="m", extra={"cloud_fw_version": "2.0.0", "fw_version": "1.9.9"})
    assert sw_version(info) == "2.0.0"
    assert sw_version(DeviceInfo(did="1", model="m")) is None


async def test_device_registry_gets_sw_version(hass, harness):
    harness.store_mem["unihome.cloud_account"] = stored_account([
        {"did": "1001", "model": "fake.light.v1", "name": "Desk Lamp", "protocol": "wifi",
         "fw_version": "1.4.1_0012"}])
    harness.account_kw = {"restore": None}
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    dev = dr.async_get(hass).async_get_device({(DOMAIN, "1001")})
    assert dev.attrs["sw_version"] == "1.4.1_0012"

    # the central hub / LAN reports a newer one: it replaces the cloud's
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.bus.publish(topics.DEVICES, (t.kind, [light_info(extra={"fw_version": "1.4.2_0001"})]))
    await hass.async_block_till_done()
    assert dev.attrs["sw_version"] == "1.4.2_0001"
    # the hub now reports an older one: the newest known (cloud) is shown
    t.bus.publish(topics.DEVICES, (t.kind, [light_info(extra={"fw_version": "1.3.0"})]))
    await hass.async_block_till_done()
    assert dev.attrs["sw_version"] == "1.4.1_0012"
