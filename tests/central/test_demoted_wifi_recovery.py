"""UH-01 / UH-02: a demoted top-level Wi-Fi device must recover on any live push."""

import json
from types import SimpleNamespace

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.central_mips import CentralMipsConfig, CentralMipsTransport
from unihome.transports.central_mips import protocol as P

DID = "2001"


class _FakeSession:
    def __init__(self) -> None:
        self.prop_diff_calls: list[dict] = []

    def set_prop_diff(self, mode: str, **kw) -> None:
        self.prop_diff_calls.append({"mode": mode, **kw})

    def invalidate_prop(self, did: str, siid: int, piid: int) -> None:
        pass


def _transport() -> tuple[CentralMipsTransport, list, list, _FakeSession]:
    bus = EventBus()
    tr = CentralMipsTransport(bus, CentralMipsConfig(client_id="cid1"))
    tr.state = "connected"
    sess = _FakeSession()
    tr._mqtt = SimpleNamespace(connected=True, _s=sess)  # type: ignore[assignment]
    tr._devices = {
        DID: DeviceInfo(did=DID, model="m.wifi.plug", name="Plug", online=True, protocol="wifi",
                        extra={"specV2Access": True, "pushAvailable": True}),
    }
    props: list = []
    avail: list = []
    bus.subscribe(B.PROP, props.append)
    bus.subscribe(B.AVAILABILITY, avail.append)
    return tr, props, avail, sess


def _push(tr: CentralMipsTransport, value) -> None:
    body = json.dumps({"did": DID, "siid": 2, "piid": 1, "value": value})
    tr._on_message(f"cid1/appMsg/notify/iot/{DID}/property/2.1", P.pack_frame(0, body, sender=None))


def test_same_value_push_after_demote_restores_online_without_duplicate_prop() -> None:
    tr, props, avail, _ = _transport()
    _push(tr, True)
    assert len(props) == 1 and tr.is_device_confirmed_online(DID)
    # Read timeout on an unconfirmed Wi-Fi device demotes it offline.
    tr._confirmed_online_dids.clear()
    tr._demote_unreachable_dids([DID])
    assert tr._devices[DID].online is False
    assert tuple(avail[-1]) == (DID, False, TransportKind.CENTRAL_MIPS)
    # The hub pushes the same value again: the device is alive.
    _push(tr, True)
    assert len(props) == 1  # dedup still suppresses the repeat PROP
    assert tr._devices[DID].online is True
    assert tr.is_device_confirmed_online(DID)
    assert tuple(avail[-1]) == (DID, True, TransportKind.CENTRAL_MIPS)
    assert DID not in tr._demoted_wifi_dids
    assert tr.can_reach(DID)


def test_recovery_restores_spec_v2_access_and_can_reach() -> None:
    tr, props, _, _ = _transport()
    tr._demote_unreachable_dids([DID], unsupported=True)
    assert tr._devices[DID].extra["specV2Access"] is False
    assert not tr.can_reach(DID)
    _push(tr, 5)
    assert len(props) == 1
    assert tr._devices[DID].extra["specV2Access"] is True
    assert tr.can_reach(DID)
    assert DID not in tr._demoted_wifi_unavail_spec


def test_recovery_does_not_grant_spec_v2_the_hub_never_reported() -> None:
    tr, _, _, _ = _transport()
    tr._devices[DID].extra["specV2Access"] = False
    tr._demote_unreachable_dids([DID], unsupported=True)
    tr._mark_confirmed_online(DID)
    assert tr._devices[DID].extra["specV2Access"] is False
    assert not tr.can_reach(DID)


def test_native_dedup_skips_demoted_wifi_device_until_heard() -> None:
    tr, _, _, sess = _transport()
    tr._sync_native_prop_diff()
    assert DID in sess.prop_diff_calls[-1]["eligible_dids"]
    tr._demote_unreachable_dids([DID])
    # native layer must let repeats through so Python can record liveness
    assert DID not in sess.prop_diff_calls[-1]["eligible_dids"]
    _push(tr, 1)
    assert tr._devices[DID].online is True
    assert DID in sess.prop_diff_calls[-1]["eligible_dids"]


async def test_bulk_recovery_in_one_tick_syncs_native_prop_diff_once() -> None:
    import asyncio

    tr, _, _, sess = _transport()
    dids = [f"30{i:02d}" for i in range(50)]
    for did in dids:
        tr._devices[did] = DeviceInfo(did=did, model="m.wifi.plug", name=did, online=True, protocol="wifi",
                                      extra={"specV2Access": True, "pushAvailable": True})
    tr._demote_unreachable_dids(dids)
    calls: list[int] = []
    orig = tr._sync_native_prop_diff

    def _counting() -> None:
        calls.append(1)
        orig()

    tr._sync_native_prop_diff = _counting  # type: ignore[method-assign]
    for did in dids:
        tr._mark_confirmed_online(did)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(calls) == 1
    eligible = sess.prop_diff_calls[-1]["eligible_dids"]
    assert all(did in eligible for did in dids)
    assert all(tr._devices[did].online is True for did in dids)
