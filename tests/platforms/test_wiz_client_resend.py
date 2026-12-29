"""WiZ ``_rpc`` resends idempotent requests within the same deadline (U14 P2)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from unihome.platforms.wiz import WizConfig, WizLanClient


class _LossyEndpoint:
    """Injected datagram endpoint: drops the first ``drop`` sends, answers the rest."""

    def __init__(self, *, drop: int) -> None:
        self.drop = drop
        self.sent: list[tuple[float, dict[str, Any]]] = []
        self.proto: asyncio.DatagramProtocol | None = None
        self._closed = False

    async def __call__(self, factory: Any, **kwargs: Any) -> tuple[Any, Any]:
        del kwargs
        self.proto = factory()
        return self, self.proto

    def is_closing(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True

    def sendto(self, data: bytes, addr: Any = None) -> None:
        del addr
        req = json.loads(data)
        self.sent.append((time.monotonic(), req))
        if len(self.sent) <= self.drop:
            return
        method = req["method"]
        result: dict[str, Any] = {"success": True}
        if method == "getPilot":
            result = {"mac": "a8bb50112233", "state": True, "dimming": 50}
        res = {"method": method, "id": req["id"], "env": "pro", "result": result}
        assert self.proto is not None
        loop = asyncio.get_running_loop()
        loop.call_soon(self.proto.datagram_received, json.dumps(res).encode(), ("127.0.0.1", 38899))


def _client(ep: _LossyEndpoint, timeout: float = 3.0) -> WizLanClient:
    return WizLanClient(
        WizConfig(host="127.0.0.1", port=38899, timeout=timeout),
        create_datagram_endpoint=ep,
    )


async def test_get_pilot_recovers_after_first_packet_lost() -> None:
    ep = _LossyEndpoint(drop=1)
    client = _client(ep)
    t0 = time.monotonic()
    pilot = await client.get_pilot()
    elapsed = time.monotonic() - t0
    assert pilot["dimming"] == 50
    assert len(ep.sent) == 2
    assert 0.4 <= elapsed < 0.9
    # Same request bytes (same id) are resent.
    assert ep.sent[0][1] == ep.sent[1][1]
    await client.close()


async def test_set_pilot_recovers_after_first_packet_lost() -> None:
    ep = _LossyEndpoint(drop=1)
    client = _client(ep)
    t0 = time.monotonic()
    res = await client.set_pilot(state=True, dimming=10)
    assert res["success"] is True
    assert time.monotonic() - t0 < 0.9
    assert len(ep.sent) == 2
    await client.close()


async def test_all_lost_times_out_at_original_timeout() -> None:
    ep = _LossyEndpoint(drop=99)
    client = _client(ep, timeout=1.0)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError, match="getPilot timed out"):
        await client.get_pilot()
    elapsed = time.monotonic() - t0
    assert 0.9 <= elapsed < 1.4
    # timeout=1.0: initial send at 0 s, one resend at 0.5 s; next (1.5 s) is past the deadline.
    assert len(ep.sent) == 2
    await client.close()


async def test_resend_at_most_twice_within_default_timeout() -> None:
    ep = _LossyEndpoint(drop=99)
    client = _client(ep, timeout=2.0)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        await client.get_pilot()
    assert time.monotonic() - t0 < 2.4
    assert len(ep.sent) == 3
    offsets = [round(t - ep.sent[0][0], 1) for t, _ in ep.sent]
    assert offsets == [0.0, 0.5, 1.5]
    await client.close()


async def test_non_idempotent_method_is_not_resent() -> None:
    ep = _LossyEndpoint(drop=99)
    client = _client(ep, timeout=1.0)
    with pytest.raises(TimeoutError):
        await client._rpc("reboot", {})
    assert len(ep.sent) == 1
    await client.close()
