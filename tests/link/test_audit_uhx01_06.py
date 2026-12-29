"""Regression tests for Round 2 UniHome XiaomiHub audit items UHX-01..UHX-06."""
from __future__ import annotations

import asyncio
import json
import math
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.transports.xiaomihub import XhubConfig, XiaomiHubTransport
from unihome.transports.xiaomihub import protocol as P
from unihome.transports.xiaomihub import transport as xhub_transport_mod
from unihome.transports.xiaomihub.discovery import Candidate, build_candidates, reported_candidate
from unihome.transports.xiaomihub.link import codec as C
from unihome.transports.xiaomihub.link.client import Endpoint, LinkAuthError, LinkClient
from unihome.transports.xiaomihub.link.config import LinkConfig
from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport


# ---- UHX-01 ---------------------------------------------------------------

def test_uhx01_endpoints_skip_non_loopback_without_key() -> None:
    cfg = XhubConfig(host="10.0.0.5")
    lc_no_key = LinkConfig(socket_paths=(), tcp_port=18889, tcp_loopback=True, host="10.0.0.6", key="")
    tr = LinkedXiaomiHubTransport(EventBus(), config=cfg, link=lc_no_key)
    eps = tr._endpoints()
    assert [e.address for e in eps] == ["127.0.0.1"]

    lc_with_key = LinkConfig(
        socket_paths=(), tcp_port=18889, tcp_loopback=True, host="10.0.0.6", key="ab" * 16
    )
    tr2 = LinkedXiaomiHubTransport(EventBus(), config=cfg, link=lc_with_key)
    eps2 = tr2._endpoints()
    assert [e.address for e in eps2] == ["127.0.0.1", "10.0.0.6"]


@pytest.mark.asyncio
async def test_uhx01_link_client_rejects_non_loopback_without_key() -> None:
    ep = Endpoint("tcp", "10.0.0.9", 18889)
    client = LinkClient(ep, key=b"", connect_timeout=0.5)
    with patch("asyncio.open_connection", new_callable=AsyncMock) as mock_open:
        with pytest.raises(LinkAuthError, match="non-loopback"):
            await client.connect()
        mock_open.assert_not_awaited()


@pytest.mark.asyncio
async def test_uhx01_link_client_verifies_server_proof_even_if_auth_required_false() -> None:
    ep = Endpoint("tcp", "10.0.0.9", 18889)
    reader = asyncio.StreamReader()
    # WELCOME with auth_required=False and missing server proof
    reader.feed_data(C.encode_frame(C.WELCOME, 0, [C.VERSION, "fake-hub", b"\x01" * 16, False, None]))
    writer = MagicMock()
    writer.write = MagicMock()
    writer.drain = AsyncMock()
    writer.close = MagicMock()
    writer.wait_closed = AsyncMock()
    writer.is_closing = MagicMock(return_value=False)
    writer.get_extra_info = MagicMock(return_value=None)

    client = LinkClient(ep, key=b"\xaa" * 16, connect_timeout=0.5)
    with patch("asyncio.open_connection", new_callable=AsyncMock, return_value=(reader, writer)):
        with pytest.raises(LinkAuthError, match="prove"):
            await client.connect()


# ---- UHX-02 ---------------------------------------------------------------

def test_uhx02_reported_candidate_untrusted_and_rejects_tls_downgrade() -> None:
    cfg_plain = XhubConfig(host="hub.lan", tls=False)
    bridge = {
        "enabled": True,
        "host": "attacker.example",
        "port": 1883,
        "tls": False,
        "topic_prefix": "xiaomihub",
        "discovery_prefix": "homeassistant",
    }
    cand = reported_candidate(cfg_plain, bridge)
    assert cand is not None
    assert cand.trusted is False
    assert cand.from_http is True

    cfg_tls = XhubConfig(host="hub.lan", tls=True)
    assert reported_candidate(cfg_tls, bridge) is None
    cands_tls = build_candidates(cfg_tls, bridge, None)
    assert all(c.host != "attacker.example" for c in cands_tls)


@pytest.mark.asyncio
async def test_uhx02_probe_does_not_send_creds_to_http_learned_broker_or_bypass_evidence() -> None:
    cfg = XhubConfig(
        host="hub.lan",
        username="secret-user",
        password="secret-password",
        probe_window_s=0.05,
        probe_connect_timeout_s=0.1,
        connect_timeout_s=0.1,
    )
    tr = XiaomiHubTransport(EventBus(), cfg)
    captured: list[tuple[str, str]] = []

    class _FakeMqtt:
        def __init__(self, host, port, *, username="", password="", **kw):
            captured.append((username, password))
            self.is_open = True

        async def connect(self) -> None:
            return None

        async def subscribe(self, topics, timeout=1.0) -> None:
            return None

        async def close(self) -> None:
            self.is_open = False

    attacker_cand = Candidate("attacker.example", 1883, False, "xiaomihub", "homeassistant", trusted=False, from_http=True)
    with patch.object(xhub_transport_mod, "MqttClient", _FakeMqtt):
        # No hub evidence arrives -> must return None (no trusted bypass)
        res = await tr._probe_candidate(attacker_cand)
    assert res is None
    assert captured == [("", "")]

    # TLS downgrade candidate rejected even if passed directly
    tr_tls = XiaomiHubTransport(EventBus(), XhubConfig(host="hub.lan", tls=True, username="u", password="p"))
    with patch.object(xhub_transport_mod, "MqttClient", _FakeMqtt):
        assert await tr_tls._probe_candidate(attacker_cand) is None


# ---- UHX-03 ---------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"host": "10.0.0.99"},
        {"port": 18884},
        {"tls": True},
        {"topic_prefix": "xh_new"},
        {"discovery_prefix": "ha_new"},
    ],
)
async def test_uhx03_refresh_http_reconnects_on_any_route_change(change: dict) -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(http_ports=(18088,), mqtt_ports=(1883,)))
    tr._hub_http_base = "http://127.0.0.1:18088"
    tr._http = MagicMock()
    old_bridge = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 1883,
        "tls": False,
        "topic_prefix": "xiaomihub",
        "discovery_prefix": "homeassistant",
    }
    new_bridge = {**old_bridge, **change}
    tr._hub_bridge = old_bridge
    tr._cand = Candidate("127.0.0.1", 1883, False, "xiaomihub", "homeassistant")
    tr._last_good = tr._cand
    old_client = MagicMock()
    old_client.is_open = True
    old_client.close = AsyncMock()
    tr._client = old_client

    fake_hub = MagicMock()
    fake_hub.topo_dids = AsyncMock(return_value=[])
    fake_hub.ha_bridge = AsyncMock(return_value=new_bridge)
    with patch.object(xhub_transport_mod, "HubHttp", return_value=fake_hub):
        await tr.refresh_http()

    assert tr._last_good is None
    assert tr._route_changed is True
    assert tr._topics.prefix == new_bridge["topic_prefix"]
    assert tr._topics.discovery == new_bridge["discovery_prefix"]
    old_client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_uhx03_and_uhx02_refresh_http_ignores_tls_downgrade() -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(http_ports=(18088,), mqtt_ports=(8883,), tls=True))
    tr._hub_http_base = "http://127.0.0.1:18088"
    tr._http = MagicMock()
    old_bridge = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8883,
        "tls": True,
        "topic_prefix": "xiaomihub",
        "discovery_prefix": "homeassistant",
    }
    downgraded = {**old_bridge, "tls": False, "port": 1883}
    tr._hub_bridge = old_bridge
    tr._cand = Candidate("127.0.0.1", 8883, True, "xiaomihub", "homeassistant")
    tr._last_good = tr._cand
    old_client = MagicMock()
    old_client.close = AsyncMock()
    tr._client = old_client

    fake_hub = MagicMock()
    fake_hub.topo_dids = AsyncMock(return_value=[])
    fake_hub.ha_bridge = AsyncMock(return_value=downgraded)
    with patch.object(xhub_transport_mod, "HubHttp", return_value=fake_hub):
        await tr.refresh_http()

    assert tr._hub_bridge == old_bridge
    assert tr._last_good == tr._cand
    old_client.close.assert_not_awaited()


def _hub_self_view_transport(bridge: dict, first_bridge: dict | None = None):
    tr = XiaomiHubTransport(EventBus(), XhubConfig(host="hub.lan", http_ports=(18088,), mqtt_ports=(1883,)))
    tr._hub_http_base = "http://hub.lan:18088"
    tr._http = MagicMock()
    tr._hub_bridge = first_bridge
    tr._cand = Candidate("hub.lan", 1883, False, "xiaomihub", "homeassistant")
    tr._last_good = tr._cand
    old_client = MagicMock()
    old_client.is_open = True
    old_client.close = AsyncMock()
    tr._client = old_client
    fake_hub = MagicMock()
    fake_hub.topo_dids = AsyncMock(return_value=[])
    fake_hub.ha_bridge = AsyncMock(return_value=bridge)
    return tr, old_client, fake_hub


@pytest.mark.asyncio
@pytest.mark.parametrize("self_host", ["127.0.0.1", "127.0.1.1", "localhost", "::1", "[::1]", "0.0.0.0", "::"])
async def test_f05_refresh_http_keeps_session_when_hub_reports_own_loopback(self_host: str) -> None:
    bridge = {"enabled": True, "host": self_host, "port": 1883, "tls": False,
              "topic_prefix": "xiaomihub", "discovery_prefix": "homeassistant"}
    tr, old_client, fake_hub = _hub_self_view_transport(bridge)
    with patch.object(xhub_transport_mod, "HubHttp", return_value=fake_hub):
        for _ in range(3):
            await tr.refresh_http()

    assert tr._route_changed is False
    assert tr._last_good == tr._cand
    old_client.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [{"port": 18884}, {"tls": True}, {"topic_prefix": "xh_new"}, {"host": "other.lan"}],
)
async def test_f05_refresh_http_still_reconnects_on_real_change_with_loopback_report(change: dict) -> None:
    base = {"enabled": True, "host": "127.0.0.1", "port": 1883, "tls": False,
            "topic_prefix": "xiaomihub", "discovery_prefix": "homeassistant"}
    tr, old_client, fake_hub = _hub_self_view_transport({**base, **change}, first_bridge=base)
    with patch.object(xhub_transport_mod, "HubHttp", return_value=fake_hub):
        await tr.refresh_http()

    assert tr._route_changed is True
    assert tr._last_good is None
    old_client.close.assert_awaited_once()


# ---- UHX-04 ---------------------------------------------------------------

@pytest.mark.parametrize(
    "bad",
    [
        {"http_refresh_s": 0.0},
        {"http_refresh_s": 0.5},
        {"http_refresh_s": -1.0},
        {"http_refresh_s": float("nan")},
        {"http_refresh_s": float("inf")},
        {"http_refresh_s": True},
        {"discovery_settle_s": 0.0},
        {"discovery_settle_s": -0.1},
        {"discovery_settle_s": float("nan")},
        {"discovery_settle_s": float("inf")},
        {"confirm_timeout_s": -1.0},
        {"confirm_timeout_s": float("nan")},
        {"confirm_timeout_s": float("inf")},
        {"confirm_timeout_s": False},
        {"http_timeout_s": float("inf")},
        {"probe_window_s": math.nan},
    ],
)
def test_uhx04_config_rejects_invalid_timings(bad: dict) -> None:
    with pytest.raises(ValueError):
        XhubConfig(**bad)


# ---- UHX-05 ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_uhx05_ninth_concurrent_confirmed_write_returns_busy_not_timeout() -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(confirm_timeout_s=2.0))
    fake_client = MagicMock()
    fake_client.is_open = True
    fake_client.publish = AsyncMock()
    tr._client = fake_client
    nid = P.node_id_for_did("12345")
    node = tr._node(nid)
    node.did = "12345"
    node.mesh = True
    node.online = True
    tr._bridge_online = True

    key = PropKey("12345", 2, 1)
    tasks = [
        asyncio.create_task(tr.set_props([PropValue(key, True, 0, 0.0, tr.kind)]))
        for _ in range(9)
    ]
    await asyncio.sleep(0.02)
    # 9th task should have already completed with ERR_BUSY while 8 remain pending
    done_early = [t for t in tasks if t.done()]
    assert len(done_early) == 1
    assert done_early[0].result()[0].code == P.ERR_BUSY
    assert len(tr._inflight[(nid, 2, 1)]) == 8

    # One matching push resolves all 8 tracked writes with code 0
    tr._on_state(nid, json.dumps({"s2_p1": True}).encode())
    results = await asyncio.gather(*tasks)
    codes = sorted(r[0].code for r in results)
    assert codes == [P.ERR_BUSY] + [0] * 8


# ---- UHX-06 ---------------------------------------------------------------

def test_uhx06_parse_state_rejects_oversized_document() -> None:
    too_many_props = {f"s2_p{i}": i for i in range(1, P.MAX_STATE_PROPS + 2)}
    assert P.parse_state(json.dumps(too_many_props).encode()) is None

    too_many_keys = {f"extra_{i}": i for i in range(P.MAX_STATE_KEYS + 1)}
    assert P.parse_state(json.dumps(too_many_keys).encode()) is None

    ok_props = {f"s2_p{i}": i for i in range(1, P.MAX_STATE_PROPS + 1)}
    upd = P.parse_state(json.dumps(ok_props).encode())
    assert upd is not None and len(upd.props) == P.MAX_STATE_PROPS


def test_uhx06_state_cache_enforces_per_node_and_global_lru_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xhub_transport_mod, "_MAX_PROPS_PER_NODE", 4)
    monkeypatch.setattr(xhub_transport_mod, "_MAX_PROPS_GLOBAL", 6)

    tr = XiaomiHubTransport(EventBus(), XhubConfig())
    nid1 = P.node_id_for_did("1001")
    nid2 = P.node_id_for_did("1002")

    # Fill nid1 beyond per-node cap (4)
    tr._on_state(nid1, json.dumps({f"s2_p{i}": i for i in range(1, 7)}).encode())
    n1 = tr._nodes[nid1]
    assert len(n1.last) == 4
    assert list(n1.last.keys()) == [(2, 3), (2, 4), (2, 5), (2, 6)]

    # Push 4 props to nid2 -> total would be 8, global LRU cap (6) evicts oldest 2 from nid1
    tr._on_state(nid2, json.dumps({f"s2_p{i}": i for i in range(1, 5)}).encode())
    assert len(tr._prop_lru) == 6
    assert len(n1.last) == 2
    assert list(n1.last.keys()) == [(2, 5), (2, 6)]
    assert len(tr._nodes[nid2].last) == 4
