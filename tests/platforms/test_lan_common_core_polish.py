"""Pure unit tests for shared-core fixes and extracted helpers in _lan_common & device_classify."""
from __future__ import annotations

import asyncio
import struct

import pytest

from unihome.core import device_classify as dc
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, PropValue
from unihome.platforms._lan_common import (
    BaseLanPlatformTransport,
    ManagedLanDevice,
    encode_dns_name,
    extract_lan_device_opts,
    parse_mdns_response_service,
)


class _DummyLanTransport(BaseLanPlatformTransport):
    platform_name = "dummy"

    def __init__(self, bus: EventBus, *, clock=None) -> None:
        super().__init__(bus, instance_id="dummy:1", clock=clock or (lambda: 0.0))
        self.closed = False
        self.write_code = 0

    async def _poll_device(self, dev: ManagedLanDevice) -> None:
        return None

    async def _write_props(self, dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
        return {(pv.key.siid, pv.key.piid): self.write_code for pv in items}


class _FakeClient:
    def __init__(self, closed_flag: list[bool]) -> None:
        self._closed_flag = closed_flag

    async def close(self) -> None:
        self._closed_flag.append(True)


@pytest.mark.asyncio
async def test_base_lan_stop_finishes_cleanup_when_cancelled() -> None:
    tr = _DummyLanTransport(EventBus())
    closed: list[bool] = []
    dev = tr._register_device(DeviceInfo(did="dummy:1", model="dummy.light", name="D1"), meta={"client": _FakeClient(closed)})
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn_poll() -> None:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            entered.set()
            await release.wait()

    tr._started = True
    tr._poll_task = asyncio.create_task(_stubborn_poll())
    await asyncio.sleep(0)
    dev.timer = asyncio.get_running_loop().call_later(60.0, lambda: None)
    dev.readback_timer = asyncio.get_running_loop().call_later(60.0, lambda: None)

    stop_task = asyncio.create_task(tr.stop())
    await entered.wait()
    stop_task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await stop_task

    assert closed == [True]
    assert dev.timer is None
    assert dev.readback_timer is None
    assert tr.health.state == "disabled"
    assert not tr.health.connected


@pytest.mark.asyncio
async def test_base_lan_set_props_rollback_cancels_timer_and_uses_post_write_clock() -> None:
    now = [10.0]
    tr = _DummyLanTransport(EventBus(), clock=lambda: now[0])
    dev = tr._register_device(DeviceInfo(did="dummy:1", model="dummy.light", name="D1"))
    dev.values[(2, 1)] = False

    # Case 1: failed write rolls back pending and cancels stale pending timer
    dev.timer = asyncio.get_running_loop().call_later(60.0, lambda: None)
    tr.write_code = -1
    res = await tr.set_props([PropValue(PropKey("dummy:1", 2, 1), True)])
    assert res[0].code == -1
    assert not dev.pending
    assert dev.timer is None

    # Case 2: successful write records post-write clock timestamp for last_activity_at
    tr.write_code = 0

    async def _slow_write(_dev: ManagedLanDevice, items: list[PropValue]) -> dict[tuple[int, int], int | None]:
        now[0] = 25.5
        return {(pv.key.siid, pv.key.piid): 0 for pv in items}

    tr._write_props = _slow_write  # type: ignore[method-assign]
    res2 = await tr.set_props([PropValue(PropKey("dummy:1", 2, 1), True)])
    assert res2[0].code == 0
    assert dev.last_activity_at == 25.5
    await tr.stop()


def test_parse_mdns_response_service_filters_queries_and_lowercases_txt() -> None:
    svc = "_hue._tcp.local."
    inst = "PhilipsHue._hue._tcp.local."
    txt_rdata = b"\x0cBridgeId=ABC\x07Name=H1"
    srv_rdata = struct.pack("!HHH", 0, 0, 443) + encode_dns_name("hue.local.")
    body = (
        encode_dns_name(svc)
        + struct.pack("!HHIH", 12, 1, 120, len(encode_dns_name(inst)))
        + encode_dns_name(inst)
        + encode_dns_name(inst)
        + struct.pack("!HHIH", 33, 1, 120, len(srv_rdata))
        + srv_rdata
        + encode_dns_name(inst)
        + struct.pack("!HHIH", 16, 1, 120, len(txt_rdata))
        + txt_rdata
    )
    query_pkt = struct.pack("!HHHHHH", 0, 0x0000, 0, 3, 0, 0) + body
    resp_pkt = struct.pack("!HHHHHH", 0, 0x8400, 0, 3, 0, 0) + body

    assert parse_mdns_response_service(query_pkt, svc, sender_ip="192.168.1.9") is None
    assert parse_mdns_response_service(b"\x00" * 5, svc, sender_ip="192.168.1.9") is None

    parsed = parse_mdns_response_service(resp_pkt, svc, sender_ip="192.168.1.9", default_port=443)
    assert parsed is not None
    got_inst, got_port, got_txt, got_ip = parsed
    assert got_inst == inst
    assert got_port == 443
    assert got_txt == {"bridgeid": "ABC", "name": "H1"}
    assert got_ip == "192.168.1.9"


def test_extract_lan_device_opts_and_device_classify_helpers() -> None:
    from types import SimpleNamespace

    from unihome.platforms._lan_common import extract_discovery_hosts
    from unihome.platforms.broadlink import BroadlinkPlatform
    from unihome.platforms.midea import MideaPlatform
    from unihome.platforms.shelly import ShellyPlatform
    from unihome.platforms.tplink import TpLinkPlatform

    opts = extract_lan_device_opts(
        {"host": " 192.168.1.20 ", "port": "38899", "mac": " aa:bb ", "name": " Lamp "},
        "wiz",
        default_port=38899,
        timeout=3.0,
        poll_interval=4.0,
        confirm_window=6.0,
    )
    assert opts == {
        "host": "192.168.1.20",
        "port": 38899,
        "mac": "aa:bb",
        "device_id": "",
        "model": "",
        "name": "Lamp",
        "timeout": 3.0,
        "poll_interval": 4.0,
        "confirm_window": 6.0,
    }

    ctx = SimpleNamespace(hosts=[{"host": " 192.168.1.10 "}, {"host": "   "}, {}, {"host": "10.0.0.2"}])
    assert extract_discovery_hosts(ctx) == ["192.168.1.10", "10.0.0.2"]

    bus = EventBus()
    tp = TpLinkPlatform()._make_lan(bus, {"host": " 192.168.1.30 ", "protocol": "tapo", "timeout": 3.5}, None)
    assert tp.health.instance_id == "tplink:192.168.1.30:80"
    sh = ShellyPlatform()._make_lan(bus, {"host": "192.168.1.31", "gen": 2, "poll_interval": 5.0}, None)
    assert sh.health.instance_id == "shelly:192.168.1.31:80"
    bl = BroadlinkPlatform()._make_lan(bus, {"host": "192.168.1.32", "timeout": 1.5}, None)
    assert bl.health.instance_id == "broadlink:192.168.1.32:80"
    md = MideaPlatform()._make_lan(bus, {"host": "192.168.1.33", "poll_interval": 3.0, "timeout": 2.0}, None)
    assert md.health.instance_id == "midea:192.168.1.33:6444"

    assert dc.is_wifi_override_model("xiaomi.light.bar2")
    assert not dc.is_wifi_override_model("xiaomi.light.other")
    assert dc.is_lumi_presence_model("lumi.motion.ac01")
    assert not dc.is_lumi_presence_model("lumi.sensor_motion.v2")
    assert dc.is_camera_model("chuangmi.camera.029a02")
    assert dc.is_battery_p2p_model("xiaomi.cateye.v1")
    assert not dc.is_battery_p2p_model("xiaomi.light.lamp1")
