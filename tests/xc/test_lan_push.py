"""P1-4: miio LAN push subscription on loopback (fake device, fake token)."""
from __future__ import annotations

import asyncio
import struct
import time

import pytest

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, PropKey, TransportKind
from unihome.transports.miio_lan import MiioLanTransport
from unihome.transports.miio_lan import push as PU

from .fake_push_device import FAKE_TOKEN, PushDevice


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(PU, "FAST_PING", 0.05)
    monkeypatch.setattr(PU, "KA_MIN", 0.1)
    monkeypatch.setattr(PU, "KA_MAX", 0.2)


async def until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not met")
        await asyncio.sleep(0.01)


def info(dev, did="77"):
    return DeviceInfo(did=did, model="fake.plug.v1", ip="127.0.0.1", token=FAKE_TOKEN,
                      extra={"miio_port": dev.port})


async def make(dev, **kw):
    bus = EventBus()
    t = MiioLanTransport(bus, [info(dev)], bind_host="127.0.0.1", timeout=0.3, subscribe=True,
                         client_id="12345678901234567890", **kw)
    await t.start()
    return t


def test_probe_and_status_bytes():
    p = PU.build_probe(0x0102030405060708)
    assert len(p) == 32 and p[:4] == b"\x21\x31\x00\x20" and p[4:16] == b"\xff" * 12
    assert p[16:20] == b"MDID" and p[20:28] == bytes(range(1, 9)) and p[28:] == b"\x00" * 4
    assert PU.is_probe(p) and PU.is_probe(b"\x21\x31\x00\x20" + b"\xff" * 28)
    r = PU.build_probe_reply(9, 100, PU.SubStatus(77, 1, True))
    assert r[16:20] == b"MSUB" and struct.unpack(">I", r[20:24])[0] == 77 and r[24:27] == b"PUB"
    assert r[27] == 1 and r[28] == 0xFE
    st = PU.parse_sub_status(r)
    assert st.needs_subscribe(0) and not st.needs_subscribe(77)
    assert not PU.SubStatus(1, 2, True).needs_subscribe(0)       # state 2: already subscribed
    assert not PU.SubStatus(1, 0, False).needs_subscribe(0)      # no wildcard support
    assert PU.parse_sub_status(PU.build_probe_reply(9, 1)) is None
    assert PU.sub_params(5, 10) == {"version": "2.0", "did": "5", "update_ts": 10, "sub_method": "."}


async def test_subscribes_and_pushes_without_polling():
    dev = await PushDevice.create()
    dev.props[(2, 1)] = True
    t = await make(dev)
    props, events = [], []
    t.bus.subscribe(B.PROP, props.append)
    t.bus.subscribe(B.EVENT, events.append)
    try:
        await until(lambda: t.has_push("77"))
        assert t.supports_push
        assert dev.subs[0]["did"] == "12345678901234567890" and dev.subs[0]["sub_method"] == "."
        mid = dev.uplink("properties_changed", [{"did": "77", "siid": 2, "piid": 1, "value": False}])
        dev.uplink("event_occured", {"did": "77", "siid": 5, "eiid": 1, "arguments": [{"piid": 1, "value": 3}]})
        await until(lambda: props and events)
        assert props[0].key == PropKey("77", 2, 1) and props[0].value is False
        assert props[0].source is TransportKind.MIIO_LAN
        assert (events[0].siid, events[0].eiid, events[0].args) == (5, 1, [{"piid": 1, "value": 3}])
        await until(lambda: mid in dev.acks)
        # a resend of the same id within 5 s is acked again but not delivered twice
        dev.uplink("properties_changed", [{"did": "77", "siid": 2, "piid": 1, "value": False}], msg_id=mid)
        await until(lambda: dev.acks.count(mid) == 2)
        assert len(props) == 1
        # normal control still works over the same socket
        vals = await t.get_props([PropKey("77", 2, 1)])
        assert vals[0].code == 0
    finally:
        await t.stop()
        dev.close()


async def test_lapse_falls_back_then_resubscribes():
    dev = await PushDevice.create()
    t = await make(dev)
    avail = []
    t.bus.subscribe(B.AVAILABILITY, avail.append)
    try:
        await until(lambda: t.has_push("77"))
        dev.mute_probes = True                  # device gone quiet
        await until(lambda: not t.has_push("77"))
        assert ("77", False, TransportKind.MIIO_LAN) in avail
        dev.reboot()
        dev.mute_probes = False                 # back, without our subscription
        await until(lambda: t.has_push("77"), timeout=4)
        assert len(dev.subs) == 2 and ("77", True, TransportKind.MIIO_LAN) in avail
    finally:
        await t.stop()
        dev.close()


async def test_device_without_wildcard_stays_polled():
    dev = await PushDevice.create(wildcard=False)
    t = await make(dev)
    try:
        await until(lambda: dev.probes >= 2)
        await asyncio.sleep(0.1)
        assert not t.has_push("77") and dev.subs == []
    finally:
        await t.stop()
        dev.close()


async def test_subscribe_off_by_option_sends_plain_hello():
    dev = await PushDevice.create()
    dev.props[(2, 1)] = 1
    t = MiioLanTransport(EventBus(), [info(dev)], bind_host="127.0.0.1", timeout=0.3)
    await t.start()
    try:
        await t.get_props([PropKey("77", 2, 1)])
        assert not t.supports_push and not t.has_push("77") and dev.subs == []
    finally:
        await t.stop()
        dev.close()


async def test_ha_poll_skips_only_pushed_devices(hass, harness):
    """Runtime polling: a miio device with live LAN push is not polled; one without is."""
    from tests.ha.conftest import plug_info

    harness.add(TransportKind.MIIO_LAN, [plug_info(did="1002")])
    entry = await harness.setup(options={"transports": {"miio_lan": {"enabled": True}}})
    rt = entry.runtime_data
    t = harness.transports[TransportKind.MIIO_LAN]
    refreshed = []

    async def refresh(did):
        refreshed.append(did)

    rt.hub.refresh = refresh
    t.has_push = lambda did: True
    assert await rt.async_poll_once() == 0 and refreshed == []
    t.has_push = lambda did: False
    assert await rt.async_poll_once() == 1 and refreshed == ["1002"]
    opts = t.ctx_options
    assert opts["subscribe"] is True and opts["client_id"] == entry.options["central_client_id"]


def test_subscriber_id_from_install_id():
    assert PU.subscriber_id("123456789") == 123456789 and PU.subscriber_id(42) == 42
    for bad in (None, "", "not-a-number"):
        sid = PU.subscriber_id(bad)
        assert isinstance(sid, int) and 0 <= sid < 2 ** 64
