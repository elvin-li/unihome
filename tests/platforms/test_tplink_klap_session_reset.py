"""KLAP session is dropped when the device reports a session/auth error_code inside HTTP 200."""
from __future__ import annotations

import json
from typing import Any

import pytest

from unihome.platforms.tplink.client import TpLinkConfig, TpLinkLanClient
from unihome.platforms.tplink.protocol import TpLinkProtocolError


class _FakeKlap:
    session_id = "SID"

    def __init__(self) -> None:
        self.reply: dict[str, Any] = {}

    def decrypt(self, raw: bytes, *, seq: int) -> bytes:
        return json.dumps(self.reply).encode("utf-8")


class _FakeClient(TpLinkLanClient):
    """Replaces the HTTP round-trip; counts handshakes and requests."""

    __slots__ = ("handshakes", "replies", "requests")

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        super().__init__(
            TpLinkConfig(host="127.0.0.1", port=80, username="u", password="p", protocol="klap")
        )
        self.replies = replies
        self.handshakes = 0
        self.requests: list[dict[str, Any]] = []

    def _get_session(self) -> Any:
        return object()

    async def _send_klap_once(self, session: Any, payload: Any) -> tuple[int, bytes, int, Any]:
        klap = self._klap_session
        if klap is None:
            self.handshakes += 1
            klap = _FakeKlap()
            self._klap_session = klap  # type: ignore[assignment]
        klap.reply = self.replies.pop(0)  # type: ignore[attr-defined]
        self.requests.append(dict(payload))
        return 200, b"\0" * 32, 1, klap


@pytest.mark.parametrize("code", [9999, -1012, -1501, -40401])
async def test_session_error_code_clears_klap_session_and_rehandshakes(code: int) -> None:
    client = _FakeClient(
        [{"error_code": 0, "result": {}}, {"error_code": code}, {"error_code": 0, "result": {}}]
    )

    await client._send_klap({"method": "get_device_info"})
    assert client.handshakes == 1
    with pytest.raises(TpLinkProtocolError):
        await client._send_klap({"method": "set_device_info", "params": {"device_on": True}})
    # Session dropped, and the non-idempotent command was not resent in the same call.
    assert client._klap_session is None
    assert len(client.requests) == 2

    await client._send_klap({"method": "get_device_info"})
    assert client.handshakes == 2


async def test_non_session_error_code_keeps_klap_session() -> None:
    client = _FakeClient([{"error_code": -1001}, {"error_code": 0, "result": {}}])

    with pytest.raises(TpLinkProtocolError):
        await client._send_klap({"method": "bogus"})
    assert client._klap_session is not None
    await client._send_klap({"method": "get_device_info"})
    assert client.handshakes == 1
