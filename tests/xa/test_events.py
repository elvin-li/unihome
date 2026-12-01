"""P0-3 (replayed events dropped) and P1-7 (event naming and receive time)."""
from __future__ import annotations

import time

from unihome.core import bus as topics
from unihome.core.types import DeviceInfo, Event, TransportKind

from .specs import BUTTON

BUTTON_URN = BUTTON["type"]


def button_info(**kw) -> DeviceInfo:
    base = dict(did="3001", model="xa.button.v1", name="Hall Button", urn=BUTTON_URN, protocol="zigbee")
    base.update(kw)
    return DeviceInfo(**base)


async def _setup(harness, kind=TransportKind.XIAOMIHUB, options=None, **extra):
    harness.spec_loader.add(BUTTON, model="xa.button.v1")
    harness.add(kind, [button_info()])
    for k, devs in extra.items():
        harness.add(TransportKind(k), devs)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(options=options)
    await harness.hass.async_block_till_done()
    rt = entry.runtime_data
    ents = [e for e in harness.entities(entry).values() if type(e).__name__ == "UniHomeEvent"]
    assert len(ents) == 3
    fired: list = []
    for ent in ents:
        def capture(etype, attrs=None, _orig=ent._trigger_event, _ent=ent):
            fired.append((etype, attrs, _ent))
            _orig(etype, attrs)

        ent._trigger_event = capture
    return rt, harness.transports[kind], ents, fired


def push(t, eiid: int, ts: float, args=None) -> Event:
    e = Event("3001", 2, eiid, list(args or []), ts, t.kind)
    t.bus.publish(topics.EVENT, e)
    return e


async def test_replay_after_reconnect_is_dropped(hass, harness):
    rt, t, ev, fired = await _setup(harness)
    sup = rt.supervisor
    sup._tick()
    sent = [push(t, 1, time.monotonic()) for _ in range(10)]
    assert len(fired) == 10

    t.health.connected = False
    sup._tick()
    t.health.connected = True
    sup._tick()
    # the gateway replays its buffer: the same 10 and 10 more it never delivered, all stamped
    # before the link came back
    for e in sent:
        t.bus.publish(topics.EVENT, Event(e.did, e.siid, e.eiid, list(e.args), e.ts, e.source))
    old = sent[-1].ts
    for i in range(10):
        push(t, 2, old - i * 0.001)
    assert len(fired) == 10
    assert sup.events.dropped["duplicate"] + sup.events.dropped["replay"] == 20

    push(t, 3, time.monotonic())               # a fresh press still fires
    assert len(fired) == 11 and fired[-1][0] == "long-press"


async def test_same_source_timestamp_is_one_event(hass, harness):
    rt, t, ev, fired = await _setup(harness)
    push(t, 1, time.monotonic(), [{"piid": 1, "value": 1, "timestamp": 1700000000}])
    push(t, 1, time.monotonic(), [{"piid": 1, "value": 1, "timestamp": 1700000000}])
    push(t, 1, time.monotonic(), [{"piid": 1, "value": 1, "timestamp": 1700000001}])
    assert len(fired) == 2


async def test_same_event_over_two_paths_fires_once(hass, harness):
    rt, t, ev, fired = await _setup(harness, options={"gateways": [{"host": "192.0.2.9"}]},
                                    gateway_root=[button_info()])
    central = harness.transports[TransportKind.GATEWAY_ROOT]
    push(t, 1, time.monotonic())
    push(central, 1, time.monotonic())
    assert len(fired) == 1
    push(t, 1, time.monotonic())                # a second real press over the same path
    assert len(fired) == 2


# ---------------------------------------------------------------- P1-7

async def test_virtual_event_carries_source_name_and_receive_time(hass, harness):
    from datetime import UTC, datetime, timedelta

    from .specs import CENTRAL

    harness.spec_loader.add(CENTRAL, model="xa.gateway.central")
    gw = DeviceInfo(did="5001", model="xa.gateway.central", name="Central Hub", urn=CENTRAL["type"])
    harness.add(TransportKind.XIAOMIHUB, [gw])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    ev = next(e for e in harness.entities(entry).values() if type(e).__name__ == "UniHomeEvent")
    t = harness.transports[TransportKind.XIAOMIHUB]
    future = 4102444800            # 2100-01-01: a hub clock that is way off
    before = datetime.now(UTC)
    t.bus.publish(topics.EVENT, Event("5001", 2, 1, [
        {"piid": 2, "value": "scene-77"}, {"piid": 1, "value": "Good night"},
        {"piid": 3, "value": 1, "timestamp": future}], source=TransportKind.CENTRAL_MIPS))
    etype, attrs = ev.last_event
    assert attrs["source_name"] == "Good night"        # the name argument, not the first string
    assert attrs["source"] == "central_mips"
    got = datetime.fromisoformat(attrs["received_at"])
    assert before - timedelta(seconds=1) <= got <= datetime.now(UTC) + timedelta(seconds=1)


def test_source_name_without_spec_and_by_key():
    from custom_components.unihome.event import source_name

    assert source_name(Event("1", 2, 1, [{"piid": 1, "value": " Leave home "}])) == "Leave home"
    assert source_name(Event("1", 2, 1, [{"scene_name": "Movie"}, {"piid": 1, "value": "x"}])) == "Movie"
    assert source_name(Event("1", 2, 1, [{"piid": 1, "value": 3}])) is None
