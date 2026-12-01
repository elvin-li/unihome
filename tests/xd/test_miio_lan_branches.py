"""miio_lan branch coverage for paths touched in R5 (legacy reads/writes) and their neighbours:
bad config, frames from strangers, malformed replies, stop with requests in flight."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue
from unihome.transports.base import NotSupported, TransportError
from unihome.transports.miio_lan import MiioError, MiioLanTransport
from unihome.transports.miio_lan import transport as tr

from tests.miio.fake_device import FAKE_TOKEN, FakeDevice

DID = "70001"


def info(dev, did=DID, **extra) -> DeviceInfo:
    return DeviceInfo(did=did, model="fake.miot.v1", token=FAKE_TOKEN, ip="127.0.0.1",
                      extra={"miio_port": dev.port, **extra})


async def make(*infos, **kw):
    kw.setdefault("timeout", 0.1)
    kw.setdefault("retry_delay", 0.01)
    t = MiioLanTransport(EventBus(), infos, bind_host="127.0.0.1", **kw)
    await t.start()
    return t


class Scripted(FakeDevice):
    """``reply`` overrides the answer for a method: a dict (sent as is) or a callable."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.reply: dict = {}

    def handle(self, method, params):
        r = self.reply.get(method)
        if r is not None:
            return r(params) if callable(r) else r
        return super().handle(method, params)


@pytest.fixture
async def dev():
    d = await Scripted.create()
    d.props = {(2, 1): 1}
    yield d
    d.close()


def test_helpers():
    assert tr._norm_ip(None) is None and tr._norm_ip("nope") is None and tr._norm_ip(" 127.0.0.1 ") == "127.0.0.1"
    i = DeviceInfo(did="x", model="m", extra={"miio_legacy_map": {(2, 1): "power", "3.4": "mode"}})
    assert tr._legacy_map(i) == {(2, 1): "power", (3, 4): "mode"}
    tr._Proto(None).error_received(OSError("x"))          # only logs


async def test_config_edges(dev, caplog):
    t = MiioLanTransport(EventBus(), [], bind_host="127.0.0.1", subscribe=True, client_id="not-a-number")
    assert isinstance(t.subscriber, int) and t.supports_push and not t.has_push("x")
    assert t.add_device(info(dev)) is True                  # before start: queued
    assert t.local_addr is None
    with pytest.raises(TransportError):
        t._send(b"x", ("127.0.0.1", 1))
    t2 = await make()
    try:
        assert t2.local_addr[0] == "127.0.0.1"
        assert t2.add_device(DeviceInfo(did="a", model="m", ip="bad", token=FAKE_TOKEN)) is False
        assert t2.add_device(DeviceInfo(did="b", model="m", ip="127.0.0.1", token="zz")) is False
        assert "invalid token" in caplog.text
        assert not t2.can_reach("a")
        with pytest.raises(NotSupported):
            await t2.request("a", "miIO.info")
        with pytest.raises(NotSupported):
            await t2.get_props([PropKey("a", 2, 1)])
    finally:
        await t2.stop()


async def test_strangers_bad_frames_and_odd_ids(dev):
    t = await make(info(dev))
    try:
        assert (await t.get_props([PropKey(DID, 2, 1)]))[0].value == 1
        d = t._devs[DID]
        t._on_datagram(b"\x00" * 40, ("127.0.0.1", 9))      # unknown sender
        t._on_datagram(b"\x21\x31" + b"\x00" * 60, d.addr)  # bad frame
        for mid in ("1", True, None):
            t._on_datagram(d.codec.pack(1, 1, json.dumps({"id": mid, "result": []}).encode()), d.addr)
        assert not t._pending
    finally:
        await t.stop()


async def test_error_shapes_and_action_results(dev):
    t = await make(info(dev))
    try:
        dev.reply["miIO.x"] = {"error": "plain text"}
        with pytest.raises(MiioError) as e:
            await t.request(DID, "miIO.x")
        assert e.value.code == -1
        dev.reply["action"] = {"result": [5]}
        assert await t.call_action(ActionCall(DID, 2, 1, ())) == {"code": 0, "out": [5]}
        dev.reply["action"] = {"result": "ok"}
        assert await t.call_action(ActionCall(DID, 2, 1, ())) == {"code": 0, "out": []}
        dev.reply["get_properties"] = {"result": ["junk", {"siid": 2}]}
        res = await t.get_props([PropKey(DID, 2, 1)])
        assert res[0].code == tr.CODE_MISSING
    finally:
        await t.stop()


async def test_stop_fails_requests_in_flight(dev):
    dev.silent = True
    t = await make(info(dev), timeout=2.0, max_timeout=2.0)
    task = asyncio.ensure_future(t.get_props([PropKey(DID, 2, 1)]))
    await asyncio.sleep(0.05)
    await t.stop()
    with pytest.raises(TransportError):
        await task


async def test_legacy_short_answer_and_unmapped(dev):
    dev.legacy = True
    dev.legacy_props = {"a": 1}
    dev.reply["get_prop"] = {"result": [1]}                 # one value for two names
    t = await make(info(dev, miio_legacy=True, miio_legacy_map={"2.1": "a", "2.2": "b"}))
    try:
        res = await t.get_props([PropKey(DID, 2, 1), PropKey(DID, 2, 2), PropKey(DID, 9, 9)])
        assert [r.code for r in res] == [0, tr.CODE_MISSING, tr.CODE_UNMAPPED]
        dev.reply["get_prop"] = {"result": "weird"}
        res = await t.get_props([PropKey(DID, 2, 1)])
        assert res[0].code == tr.CODE_MISSING
    finally:
        await t.stop()


async def test_many_keys_legacy_detected_on_first_chunk(dev):
    dev.legacy = True
    names = {f"2.{p}": f"n{p}" for p in range(1, 21)}
    dev.legacy_props = {f"n{p}": p for p in range(1, 21)}
    t = await make(info(dev, miio_legacy_map=names), max_inflight=2)
    try:
        res = await t.get_props([PropKey(DID, 2, p) for p in range(1, 21)])
        assert [r.value for r in res] == list(range(1, 21))
    finally:
        await t.stop()


async def test_parallel_chunks_method_error_raises(dev):
    dev.props = {(2, p): p for p in range(1, 41)}
    t = await make(info(dev), max_inflight=3)
    try:
        await t.get_props([PropKey(DID, 2, 1)])             # kind learned (not legacy)
        dev.reply["get_properties"] = {"error": {"code": -5000, "message": "x"}}
        with pytest.raises(MiioError):
            await t.get_props([PropKey(DID, 2, p) for p in range(1, 41)])
    finally:
        await t.stop()


async def test_remove_device_cancels_keepalive(dev):
    t = await make(info(dev), subscribe=True)
    try:
        d = t._devs[DID]
        assert d.ka_task is not None
        t.remove_device(DID)
        assert DID not in t._devs and d.ka_task is None
        t.remove_device("unknown")
    finally:
        await t.stop()


def test_logger_name():
    assert logging.getLogger(tr.__name__).name.endswith("transport")
