"""Pure unit tests for CertRenewer and xiaomihub MQTT/transport cleanup."""
from __future__ import annotations

import asyncio

import pytest

from unihome.core.bus import EventBus
from unihome.transports.central_mips.renew import CertRenewer
from unihome.transports.xiaomihub import protocol as xhub_proto
from unihome.transports.xiaomihub.config import XhubConfig
from unihome.transports.xiaomihub.discovery import Candidate
from unihome.transports.xiaomihub.mqtt import MqttClient as XhubMqttClient
from unihome.transports.xiaomihub.transport import XiaomiHubTransport, _Node, _PendingWrite


@pytest.mark.asyncio
async def test_cert_renewer_stop_consumes_done_task_exception() -> None:
    async def _issue(_reason: str) -> bool:
        return True

    renewer = CertRenewer(current=lambda: None, issue=_issue)

    async def _boom() -> None:
        raise RuntimeError("renewer crashed")

    t = asyncio.create_task(_boom())
    await asyncio.sleep(0)
    assert t.done()
    renewer._task = t

    await renewer.stop()
    assert renewer._task is None


@pytest.mark.asyncio
async def test_cert_renewer_stop_propagates_outer_cancellation() -> None:
    async def _issue(_reason: str) -> bool:
        return True

    renewer = CertRenewer(current=lambda: None, issue=_issue)
    entered_cancel = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn() -> None:
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            entered_cancel.set()
            await release.wait()

    t = asyncio.create_task(_stubborn())
    await asyncio.sleep(0)
    renewer._task = t

    stop_task = asyncio.create_task(renewer.stop())
    await entered_cancel.wait()
    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task

    release.set()
    await asyncio.gather(t, return_exceptions=True)


@pytest.mark.asyncio
async def test_cert_renewer_wait_retrieves_sleeper_exception() -> None:
    loop = asyncio.get_running_loop()
    unhandled: list[dict] = []
    orig_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: unhandled.append(ctx))
    try:
        async def _bad_sleep(_delay: float) -> None:
            raise RuntimeError("sleep boom")

        async def _issue(_reason: str) -> bool:
            return True

        renewer = CertRenewer(current=lambda: None, issue=_issue, sleep=_bad_sleep)
        await renewer._wait(1.0)
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(orig_handler)

    assert not unhandled


@pytest.mark.asyncio
async def test_xhub_mqtt_close_sets_closed_event_when_session_close_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = XhubMqttClient("127.0.0.1", 1883, client_id="xhub-test")

    async def _bad_close() -> None:
        raise RuntimeError("close boom")

    monkeypatch.setattr(client._s, "close", _bad_close)

    with pytest.raises(RuntimeError, match="close boom"):
        await client.close()

    assert client.closed.is_set()
    assert not client.is_open


@pytest.mark.asyncio
async def test_xhub_transport_stop_finishes_cleanup_when_closes_raise() -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(enabled=True, http_ports=()))
    tr._state = "connected"
    tr._first_sweep.set()
    closed: list[str] = []

    class _BadClient:
        is_open = True

        async def close(self) -> None:
            closed.append("client")
            raise RuntimeError("client close boom")

    class _BadHttp:
        async def close(self) -> None:
            closed.append("http")
            raise RuntimeError("http close boom")

    tr._client = _BadClient()  # type: ignore[assignment]
    tr._http = _BadHttp()  # type: ignore[assignment]

    await tr.stop()

    assert closed == ["client", "http"]
    assert tr._state == "stopped"
    assert not tr._first_sweep.is_set()
    assert tr._client is None
    assert tr._http is None


@pytest.mark.asyncio
async def test_xhub_discovery_removal_clears_inflight_and_per_node_state() -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(enabled=True, http_ports=()))
    nid = "xh_deadbeef"
    did = "12345678"
    node = _Node(nid=nid, did=did, keys={"power"}, mesh=True)
    node.last[(2, 1)] = (True, 1.0)
    tr._nodes[nid] = node
    tr._prop_lru[(nid, 2, 1)] = None
    tr._pushed_event_dids.add(did)
    tr._last_op_rtt_ms[did] = 12.5
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    tr._inflight[(nid, 2, 1)] = [_PendingWrite(fut=fut, expected_value=False, sent_at=1.0)]

    tr._on_discovery(
        f"homeassistant/switch/{nid}/power/config",
        b"",
        parsed=("switch", nid, "power"),
    )

    assert nid not in tr._nodes
    assert (nid, 2, 1) not in tr._prop_lru
    assert (nid, 2, 1) not in tr._inflight
    assert fut.cancelled()
    assert did not in tr._pushed_event_dids
    assert did not in tr._last_op_rtt_ms


@pytest.mark.asyncio
async def test_xhub_find_and_connect_closes_all_losers_even_when_one_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tr = XiaomiHubTransport(EventBus(), XhubConfig(enabled=True, http_ports=()))
    c0 = Candidate(host="127.0.0.1", port=1883, tls=False, topic_prefix="xhub", discovery_prefix="homeassistant")
    c1 = Candidate(host="127.0.0.1", port=1884, tls=False, topic_prefix="xhub", discovery_prefix="homeassistant")
    c2 = Candidate(host="127.0.0.1", port=1885, tls=False, topic_prefix="xhub", discovery_prefix="homeassistant")
    topics = xhub_proto.Topics("xhub", "homeassistant")
    closed: list[int] = []

    class _FakeClient:
        def __init__(self, port: int, *, fail_close: bool = False) -> None:
            self.port = port
            self.fail_close = fail_close
            self.is_open = True

        async def close(self) -> None:
            closed.append(self.port)
            self.is_open = False
            if self.fail_close:
                raise RuntimeError("loser close failed")

    clients = {
        1883: _FakeClient(1883),
        1884: _FakeClient(1884, fail_close=True),
        1885: _FakeClient(1885),
    }

    async def _fake_probe_http():
        return None

    async def _fake_probe_cand(cand: Candidate, *, defer_auth_state: bool = False):
        if cand.port == 1883:
            await asyncio.sleep(0.01)
        return clients[cand.port], topics, [], lambda: None

    monkeypatch.setattr(tr, "_probe_hub_http", _fake_probe_http)
    monkeypatch.setattr(
        "unihome.transports.xiaomihub.transport.build_candidates",
        lambda _cfg, _bridge, _m: [c0, c1, c2],
    )
    monkeypatch.setattr(tr, "_probe_candidate", _fake_probe_cand)

    winner = await tr._find_and_connect()

    assert winner is clients[1883]
    assert set(closed) == {1884, 1885}
