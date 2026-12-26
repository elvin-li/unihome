"""Regression tests for post-v1.2.6 swarm bug fixes and native hot-path architecture wiring."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from unihome.core.hub import Hub, PropKey, PropValue
from unihome.core.native import get_native_core
from unihome.platforms.haier import uss as haier_uss
from unihome.platforms.matter_bridge import commissioning as matter_comm
from unihome.platforms.zhonghong import protocol as zh_proto


def _make_hub() -> Hub:
    bus = SimpleNamespace(
        subscribe=lambda *a, **k: (lambda: None),
        publish=lambda *a, **k: None,
    )
    return Hub(bus, SimpleNamespace())


def test_hub_native_prop_store_scalar_reads_state_sync_and_clock_rebase() -> None:
    hub = _make_hub()
    assert hub._native_prop_store is not None
    k_bool = PropKey("dev_rebase", 2, 1)
    k_none = PropKey("dev_rebase", 2, 2)
    k_complex = PropKey("dev_rebase", 2, 3)

    # Seed with wall-clock epoch timestamp (>= 1e9), then update with local monotonic ts (< 1e8).
    hub._state[k_bool] = PropValue(key=k_bool, value=False, code=0, ts=1_798_279_200.0)
    assert hub.cached_value("dev_rebase", 2, 1) is False
    assert hub._store(PropValue(key=k_bool, value=True, code=0, ts=125.0)) is True
    assert hub.cached_value("dev_rebase", 2, 1) is True
    assert hub._native_prop_store.lookup_scalar("dev_rebase", 2, 1) == (True, True)
    # Out-of-order monotonic ts is still rejected as stale.
    assert hub._store(PropValue(key=k_bool, value=False, code=0, ts=120.0)) is False
    assert hub.cached_value("dev_rebase", 2, 1) is True

    # Null scalar vs complex dict fallback in cached_value() and state().
    assert hub._store(PropValue(key=k_none, value=None, code=0, ts=126.0)) is True
    assert hub._native_prop_store.lookup_scalar("dev_rebase", 2, 2) == (True, None)
    assert hub.state("dev_rebase") == {(2, 1): True, (2, 2): None}

    assert hub._store(PropValue(key=k_complex, value={"fan": "high"}, code=0, ts=127.0)) is True
    assert hub._native_prop_store.lookup_scalar("dev_rebase", 2, 3)[0] is False
    assert hub.cached_value("dev_rebase", 2, 3) == {"fan": "high"}
    assert hub.state("dev_rebase") == {(2, 1): True, (2, 2): None, (2, 3): {"fan": "high"}}

    del hub._state[k_complex]
    assert hub.state("dev_rebase") == {(2, 1): True, (2, 2): None}
    hub._state.clear()
    assert len(hub._native_prop_store) == 0


def test_native_prop_dirty_coalescer_forget_device_and_inline_overflow() -> None:
    nc = get_native_core()
    coal = nc.NativePropDirtyCoalescer()
    for idx in range(16):
        assert coal.mark_dirty("transient_did", 2, idx) == (True, 1)
        assert coal.forget_device("transient_did") is True
    assert coal.pending_devices() == 0
    assert coal.drain() == []

    for piid in range(1, 15):
        coal.mark_dirty("multi_prop", 3, piid)
        coal.mark_dirty("multi_prop", 3, piid)
    assert coal.drain() == [("multi_prop", [(3, p) for p in range(1, 15)])]


def test_native_haier_drain_zhonghong_reader_and_matter_passcode() -> None:
    f1 = haier_uss.encode_uss(0x0021, 7, b"abc", session=11)
    f2 = haier_uss.encode_uss(0x0022, 8, b"xyz", session=11)
    buf = bytearray(f1 + f2 + f1[:4])
    m1 = haier_uss._drain_uss_frames(buf, stop_type=0x0021)
    assert len(m1) == 1 and m1[0].info_type == 0x0021 and m1[0].payload == b"abc"
    m2 = haier_uss._drain_uss_frames(buf)
    assert len(m2) == 1 and m2[0].info_type == 0x0022 and len(buf) == 4

    zr = zh_proto.FrameReader(1)
    assert zr.gateway == 1 and zr.pending == 0
    raw_zf = zh_proto.build(1, zh_proto.FN_POWER, 1, 1, b"\x01\x02")
    assert zr.feed(b"\x12\x34" + raw_zf[:3]) == []
    assert zr.heartbeats == 1 and zr.pending == 3
    done = zr.feed(raw_zf[3:])
    assert len(done) == 1 and done[0].function == zh_proto.FN_POWER and zr.pending == 0
    zr.gateway = None
    assert zr.gateway is None

    assert matter_comm.validate_passcode(20202021) == 20202021
    assert matter_comm.is_weak_passcode(20202021) is True
    assert matter_comm.is_weak_passcode(58392047) is False
    for weak in (11111111, 12345678, 87654321):
        with pytest.raises(ValueError):
            matter_comm.validate_passcode(weak)
