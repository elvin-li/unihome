"""Regression tests for Round 8 deep audit fixes (offline, non-socket)."""

from __future__ import annotations

import asyncio
import gc
from types import SimpleNamespace
from typing import Any

import pytest


def _install_loop_exc_capture(loop: asyncio.AbstractEventLoop) -> list[dict[str, Any]]:
    captured: list[dict[str, Any]] = []
    prev = loop.get_exception_handler()

    def _handler(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        captured.append(context)
        if prev is not None:
            prev(_loop, context)

    loop.set_exception_handler(_handler)
    return captured


def test_homeconnect_active_options_skips_non_finite_values() -> None:
    from unihome.core.types import DeviceInfo, PropKey, PropValue
    from unihome.platforms.homeconnect.converter import (
        START_IN_RELATIVE,
        HomeConnectConverter,
        _fast_enum_lower,
    )

    conv = HomeConnectConverter()
    conv._state = {
        "d1": {
            "selected_program_uid": None,
            "op_state": None,
            "remaining_secs": None,
            "options": {
                558: float("nan"),
                559: True,
            },
        }
    }
    opts = conv._active_options("d1")
    assert opts == [{"uid": 559, "value": True}]

    conv._state["d1"]["options"][558] = float("inf")
    assert conv._active_options("d1") == [{"uid": 559, "value": True}]

    conv._state["d1"]["options"][558] = 60.0
    assert conv._active_options("d1") == [
        {"uid": 558, "value": 60},
        {"uid": 559, "value": True},
    ]

    assert _fast_enum_lower({1: "ready"}, float("nan")) == "nan"
    assert _fast_enum_lower({1: "ready"}, float("inf")) == "inf"

    dev = DeviceInfo(did="d1", model="bosch.dishwasher.hc", name="DW", urn="urn:test")
    encoded = conv.encode_set(
        "d1",
        [
            PropValue(PropKey("d1", *START_IN_RELATIVE), float("inf")),
            PropValue(PropKey("d1", *START_IN_RELATIVE), True),
        ],
        device=dev,
    )
    assert encoded == [("value", 558, 0), ("value", 558, 0)]


def test_csg_extract_json_object_handles_malformed_braces() -> None:
    from unihome.platforms.sgcc.csg_client import _extract_json_object

    assert _extract_json_object(b"<html><style>body{color:red;}</style></html>") == {}
    assert _extract_json_object(b'callback({"sta":"00","ok":true})') == {"sta": "00", "ok": True}


@pytest.mark.asyncio
async def test_go2rtc_fallback_ws_retrieves_failed_rx_task() -> None:
    from custom_components.unihome.video import go2rtc as go2rtc_mod

    loop = asyncio.get_running_loop()
    captured = _install_loop_exc_capture(loop)

    async def _failed_rx() -> None:
        raise RuntimeError("old rx boom")

    prev_rx = loop.create_task(_failed_rx())
    await asyncio.sleep(0)
    assert prev_rx.done() and not prev_rx.cancelled()

    class _FakeWs:
        closed = False

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            raise StopAsyncIteration

        async def close(self) -> None:
            self.closed = True

    async def _ws_connect(_url: str, **_kwargs: Any) -> _FakeWs:
        return _FakeWs()

    cli = go2rtc_mod._FallbackGo2RtcWsClient(
        SimpleNamespace(ws_connect=_ws_connect),
        "ws-local",
        source="cam1",
    )
    cli._rx_task = prev_rx

    ws = await cli._ensure_connected()
    assert ws is cli._ws
    await asyncio.sleep(0)
    if cli._rx_task is not None:
        await cli._rx_task

    del prev_rx
    gc.collect()
    await asyncio.sleep(0)
    assert not captured
