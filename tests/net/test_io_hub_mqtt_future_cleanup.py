"""Regression tests for unretrieved Future exceptions in AsyncIoHub and MqttSession."""
from __future__ import annotations

import asyncio
import gc
from typing import Any

import pytest

from unihome.net import mqtt as mqtt_mod
from unihome.net.io_hub import AsyncIoHub
from unihome.net.mqtt import MqttSession


class _FakeNativeHub:
    def __init__(self, fail_method: str) -> None:
        self._fail_method = fail_method
        self.closed_calls: list[tuple[str, int]] = []

    def wakeup_fd(self) -> int:
        return 99

    def set_allow_untracked(self, _flag: bool) -> None:
        pass

    def set_tracked_macs(self, _macs: set[int]) -> None:
        pass

    def open_esphome(self, *_args: Any) -> None:
        if self._fail_method == "open_esphome":
            raise OSError("native open_esphome failed")

    def close_esphome(self, cid: int) -> None:
        self.closed_calls.append(("close_esphome", cid))

    def open_mqtt(self, *_args: Any) -> None:
        if self._fail_method == "open_mqtt":
            raise OSError("native open_mqtt failed")

    def close_mqtt(self, cid: int) -> None:
        self.closed_calls.append(("close_mqtt", cid))

    def open_tcp(self, *_args: Any) -> None:
        if self._fail_method == "open_tcp":
            raise OSError("native open_tcp failed")

    def close_tcp(self, cid: int) -> None:
        self.closed_calls.append(("close_tcp", cid))

    def open_ws(self, *_args: Any) -> None:
        if self._fail_method == "open_ws":
            raise OSError("native open_ws failed")

    def close_ws(self, cid: int) -> None:
        self.closed_calls.append(("close_ws", cid))

    def open_link(self, *_args: Any) -> None:
        if self._fail_method == "open_link":
            raise OSError("native open_link failed")

    def close_link(self, cid: int, _graceful: bool = True) -> None:
        self.closed_calls.append(("close_link", cid))


def _make_stub_hub(loop: asyncio.AbstractEventLoop, fail_method: str) -> AsyncIoHub:
    hub = AsyncIoHub.__new__(AsyncIoHub)
    hub._loop = loop
    hub._switchboard = None
    hub._owned_switchboard = None
    hub._native = _FakeNativeHub(fail_method)
    hub._wakeup_fd = 99
    hub._closed = False
    hub._next_id = 1
    hub._conns = {}
    hub._taps = {}
    hub._mqtts = {}
    hub._tcps = {}
    hub._udps = {}
    hub._wss = {}
    hub._links = {}
    hub._miios = {}
    hub._tracked_providers = {}
    hub._last_tracked_macs = None
    hub._last_allow_untracked = None
    hub._last_allow_discovery_ads = False
    return hub


@pytest.mark.parametrize(
    ("method", "table_attr"),
    [
        ("open_esphome", "_conns"),
        ("open_mqtt", "_mqtts"),
        ("open_tcp", "_tcps"),
        ("open_ws", "_wss"),
        ("open_link", "_links"),
    ],
)
async def test_io_hub_sync_native_open_failure_does_not_leak_future_exception(
    method: str, table_attr: str
) -> None:
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))
    try:
        hub = _make_stub_hub(loop, method)
        with pytest.raises(OSError, match=f"native {method} failed"):
            if method == "open_esphome":
                await hub.open_esphome(
                    "127.0.0.1",
                    6053,
                    on_frame=lambda *_: None,
                    on_ble_adv=lambda *_: None,
                    on_disconnected=lambda *_: None,
                )
            elif method == "open_mqtt":
                await hub.open_mqtt(
                    "127.0.0.1",
                    1883,
                    on_frame=lambda *_: None,
                    on_closed=lambda *_: None,
                )
            elif method == "open_tcp":
                await hub.open_tcp(
                    "127.0.0.1",
                    9000,
                    on_data=lambda *_: None,
                    on_closed=lambda *_: None,
                )
            elif method == "open_ws":
                await hub.open_ws(
                    "127.0.0.1",
                    8080,
                    on_msg=lambda *_: None,
                    on_closed=lambda *_: None,
                )
            elif method == "open_link":
                await hub.open_link(
                    is_unix=False,
                    address="127.0.0.1",
                    port=9999,
                    on_frame=lambda *_: None,
                    on_closed=lambda *_: None,
                )

        assert not getattr(hub, table_attr)
        gc.collect()
        await asyncio.sleep(0)
        assert not loop_errors, f"unexpected loop exceptions: {loop_errors}"
    finally:
        loop.set_exception_handler(prev_handler)


async def test_mqtt_teardown_consumes_early_native_conn_fut_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: loop_errors.append(ctx))

    class _EarlyCloseHub:
        def __init__(self) -> None:
            self.closed: list[int] = []

        async def open_mqtt(self, *_args: Any, on_closed: Any, **_kwargs: Any) -> tuple[int, bytes]:
            on_closed("eof")
            return 7, b""

        def send_mqtt(self, _cid: int, _data: bytes) -> None:
            raise AssertionError("send_mqtt should not be reached after early close")

        def close_mqtt(self, cid: int) -> None:
            self.closed.append(cid)

    fake_hub = _EarlyCloseHub()
    monkeypatch.setattr(mqtt_mod, "can_use_native_mqtt", lambda: True)
    monkeypatch.setattr(mqtt_mod, "get_io_hub", lambda: fake_hub)

    try:
        sess = MqttSession("cid-test", keepalive=10)
        with pytest.raises(asyncio.IncompleteReadError):
            await sess.open("127.0.0.1", 1883, timeout=1.0)
        assert fake_hub.closed == [7]
        assert sess._native_conn_fut is None
        gc.collect()
        await asyncio.sleep(0)
        assert not loop_errors, f"unexpected loop exceptions: {loop_errors}"
    finally:
        loop.set_exception_handler(prev_handler)
