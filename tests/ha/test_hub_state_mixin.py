"""Offline unit tests for HubPushStateMixin shared by CentralMipsTransport and LinkedXiaomiHubTransport."""
from __future__ import annotations

from unihome.core.bus import EventBus
from unihome.transports._hub_state import (
    CONFIRMED_ONLINE_TTL_S,
    HubPushStateMixin,
    _MAX_CONFIRMED_ONLINE_DIDS,
    _MAX_PUSHED_KEYS_PER_DID,
)
from unihome.transports.central_mips.transport import CentralMipsTransport
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


class _DummyHub(HubPushStateMixin):
    def __init__(self) -> None:
        self._init_hub_push_state()


def test_pushed_key_bounded_eviction_and_max_age() -> None:
    hub = _DummyHub()
    for piid in range(_MAX_PUSHED_KEYS_PER_DID + 10):
        hub._record_pushed_key("did1", 2, piid, now=100.0 + piid)

    assert len(hub._pushed_keys["did1"]) == _MAX_PUSHED_KEYS_PER_DID
    assert not hub._has_recent_pushed_key("did1", 2, 0, now=300.0)
    assert hub._has_recent_pushed_key("did1", 2, _MAX_PUSHED_KEYS_PER_DID + 9, now=300.0)
    assert hub._has_recent_pushed_key("did1", 2, _MAX_PUSHED_KEYS_PER_DID + 9, max_age_s=100.0, now=300.0)
    assert not hub._has_recent_pushed_key("did1", 2, _MAX_PUSHED_KEYS_PER_DID + 9, max_age_s=10.0, now=300.0)


def test_confirmed_online_ttl_and_cap() -> None:
    hub = _DummyHub()
    assert not hub._is_confirmed_online_cached("d1", now=1000.0)
    assert hub._touch_confirmed_online("d1", now=1000.0) is False
    assert hub._is_confirmed_online_cached("d1", now=1000.0 + CONFIRMED_ONLINE_TTL_S - 1.0)
    assert hub._touch_confirmed_online("d1", now=1000.0 + 10.0) is True
    assert not hub._is_confirmed_online_cached("d1", now=1000.0 + 10.0 + CONFIRMED_ONLINE_TTL_S)
    assert hub._touch_confirmed_online("d1", now=1000.0 + 10.0 + CONFIRMED_ONLINE_TTL_S) is False

    # Cap guard clears before inserting past _MAX_CONFIRMED_ONLINE_DIDS
    hub._confirmed_online_dids = {f"dev-{i}": 100.0 for i in range(_MAX_CONFIRMED_ONLINE_DIDS)}
    assert hub._touch_confirmed_online("overflow-dev", now=200.0) is False
    assert list(hub._confirmed_online_dids.keys()) == ["overflow-dev"]


def test_discard_prune_and_clear_hub_state() -> None:
    hub = _DummyHub()
    for did in ("a", "b", "c"):
        hub._record_pushed_key(did, 2, 1, now=10.0)
        hub._touch_confirmed_online(did, now=10.0)

    hub._discard_hub_device_state("a")
    assert "a" not in hub._pushed_keys and "a" not in hub._confirmed_online_dids

    hub._prune_hub_device_state({"b"})
    assert set(hub._pushed_keys.keys()) == {"b"}
    assert set(hub._confirmed_online_dids.keys()) == {"b"}

    hub._clear_hub_push_state()
    assert not hub._pushed_keys and not hub._confirmed_online_dids


def test_both_hub_transports_share_hub_push_state_mixin() -> None:
    assert issubclass(CentralMipsTransport, HubPushStateMixin)
    assert issubclass(LinkedXiaomiHubTransport, HubPushStateMixin)

    bus = EventBus()
    central = CentralMipsTransport(bus)
    local = LinkedXiaomiHubTransport(bus)

    central._record_pushed_key("12345", 2, 1, now=50.0)
    local._record_pushed_key("12345", 2, 1, now=50.0)
    assert central._has_recent_pushed_key("12345", 2, 1, max_age_s=5.0, now=54.0)
    assert local._has_recent_pushed_key("12345", 2, 1, max_age_s=5.0, now=54.0)

    assert central._touch_confirmed_online("12345", now=50.0) is False
    assert local._touch_confirmed_online("12345", now=50.0) is False
    assert central._is_confirmed_online_cached("12345", now=55.0)
    assert local._is_confirmed_online_cached("12345", now=55.0)
