"""R2 sec regression (S7): never serve a non-loopback address without a token."""
from __future__ import annotations

import pytest

from unihome.core.bus import EventBus
from unihome.daemon.config import ConfigError, HttpConfig
from unihome.daemon.demo import DemoHub
from unihome.daemon.http_api import HttpApi, is_loopback
from unihome.daemon.metrics import Metrics


@pytest.mark.parametrize("host,expected", [
    ("127.0.0.1", True), ("127.1.2.3", True), ("::1", True), ("[::1]", True),
    ("localhost", True), ("0.0.0.0", False), ("::", False), ("", False),
    ("192.0.2.1", False), ("myhost.lan", False),
])
def test_is_loopback(host, expected):
    assert is_loopback(host) is expected


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.1", ""])
async def test_s7_start_refuses_non_loopback_without_token(host):
    api = HttpApi(HttpConfig(host=host, port=0, token=""), DemoHub(EventBus()), Metrics())
    with pytest.raises(ConfigError):
        await api.start()
    assert api._runner is None  # nothing was bound


async def test_s7_loopback_without_token_still_allowed():
    api = HttpApi(HttpConfig(host="127.0.0.1", port=0, token=""), DemoHub(EventBus()), Metrics())
    await api.start()
    try:
        assert api.port > 0
    finally:
        await api.stop()
