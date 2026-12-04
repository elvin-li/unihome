"""R9 links 4: every path with errors says what the last one was, and logs it once per window."""
from __future__ import annotations

import logging

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import PropKey, TransportKind
from unihome.net import pathlog
from unihome.net.engine import record_connected, record_error
from unihome.transports.base import TransportHealth
from unihome.transports.cloud import CloudHttpTransport, CloudMqttTransport
from unihome.transports.cloud.api import CloudError

from ..ha.conftest import harness, hass, light_info, spec_loader  # noqa: F401
from .fakes import ScriptedApi

KEY = PropKey("d1", 2, 1)


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    pathlog.reset()
    monkeypatch.setattr(pathlog, "_clock", c)
    yield c
    pathlog.reset()


def path_logs(caplog):
    return [r for r in caplog.records if r.name == "unihome.path"]


# ---------------------------------------------------------------- the error type

def test_record_error_keeps_the_exception_type(clock):
    h = TransportHealth(kind=TransportKind.CLOUD_MQTT)
    record_error(h, OSError("connection refused"))
    assert (h.errors, h.last_error_type, h.last_error) == (1, "OSError", "connection refused")
    record_connected(h)
    assert h.last_error == "" and h.last_error_type == "OSError"      # the type outlives recovery


@pytest.mark.parametrize("text,etype", [
    ("OSError", "OSError"),
    ("link lost: ConnectionResetError", "ConnectionResetError"),
    ("proxy/getDevList timeout", "TimeoutError"),
    ("miio: timed out", "TimeoutError"),
    ("broker rejected credentials", "error"),
])
def test_error_type_from_text(clock, text, etype):
    h = TransportHealth(kind=TransportKind.CENTRAL_MIPS)
    record_error(h, text)
    assert h.last_error_type == etype


def test_explicit_type_wins(clock):
    h = TransportHealth(kind=TransportKind.MIIO_LAN)
    record_error(h, "miio 1: no reply", err_type="TimeoutError")
    assert h.last_error_type == "TimeoutError"


async def test_cloud_http_keeps_its_last_error_after_a_good_call(clock):
    bus = EventBus()
    api = ScriptedApi({"/prop/get": {"code": -9999, "message": "boom"}})
    t = CloudHttpTransport(bus, api, list_on_start=False)
    with pytest.raises(CloudError):
        await t.get_props([KEY])
    api.replies["/prop/get"] = {"code": 0, "result": []}
    await t.get_props([KEY])
    assert t.health.state == "connected"
    assert t.health.errors == 1
    assert t.health.last_error_type == "CloudError" and "boom" in t.health.last_error


def test_cloud_mqtt_disconnect_records_oserror_as_its_type(clock):
    from unihome.transports.cloud.oauth import OAuthClient

    t = CloudMqttTransport(EventBus(), object.__new__(OAuthClient),
                           endpoints=_Endpoints(), client_uuid="x")
    t._stopped = False                                  # as after start()
    t._on_disconnect(OSError("network is unreachable"))
    assert (t.health.errors, t.health.last_error_type) == (1, "OSError")
    assert t.health.last_error == "network is unreachable"
    assert t.health.state == "connecting"


class _Endpoints:
    mqtt_host, mqtt_port, mqtt_tls = "127.0.0.1", 1, False


# ---------------------------------------------------------------- one debug line per window

def test_first_error_per_window_is_logged_at_debug_only(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="unihome.path")   # the runtime may raise "unihome"
    h = TransportHealth(kind=TransportKind.CLOUD_MQTT)
    record_error(h, OSError("connection refused"))
    logs = path_logs(caplog)
    assert len(logs) == 1 and logs[0].levelno == logging.DEBUG       # never in the HA log
    assert "cloud_mqtt" in logs[0].getMessage() and "OSError" in logs[0].getMessage()
    assert "connection refused" in logs[0].getMessage()
    for _ in range(20):
        clock.t += 25
        record_error(h, OSError("connection refused"))
    assert len(path_logs(caplog)) == 1                      # inside the 10 minutes: silent
    clock.t += 600
    record_error(h, OSError("again"))
    assert len(path_logs(caplog)) == 2


def test_each_path_has_its_own_window(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="unihome.path")   # the runtime may raise "unihome"
    for kind in (TransportKind.CLOUD_HTTP, TransportKind.MIIO_LAN, TransportKind.CENTRAL_MIPS):
        record_error(TransportHealth(kind=kind), "x timeout")
    names = " ".join(r.getMessage() for r in path_logs(caplog))
    assert "cloud_http" in names and "miio_lan" in names and "central_mips" in names


def test_the_reason_is_short_and_has_no_secrets(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="unihome.path")   # the runtime may raise "unihome"
    h = TransportHealth(kind=TransportKind.CLOUD_HTTP)
    secret_hex = "0123456789abcdef0123456789abcdef"
    msg = (f"https://api.example.invalid/app/v2/x?serviceToken=SECRETTOKEN123&sign={secret_hex} "
           f"failed token=SECRETTOKEN456 password: hunter2 Bearer abcdefghijklmnop {'z' * 400}")
    record_error(h, RuntimeError(msg))
    text = path_logs(caplog)[0].getMessage()
    for secret in ("SECRETTOKEN123", "SECRETTOKEN456", secret_hex, "hunter2", "abcdefghijklmnop"):
        assert secret not in text
    assert len(text) < 260


async def test_a_slow_cloud_call_is_logged_once_with_what_it_was(clock, caplog):
    caplog.set_level(logging.DEBUG, logger="unihome.path")   # the runtime may raise "unihome"
    now = {"t": 0.0}

    class SlowApi(ScriptedApi):
        async def _call(self, path, payload):
            now["t"] += 6.3
            return await super()._call(path, payload)

    t = CloudHttpTransport(EventBus(), SlowApi(), list_on_start=False, clock=lambda: now["t"])
    await t.get_props([KEY])
    await t.get_props([KEY])
    logs = path_logs(caplog)
    assert len(logs) == 1
    assert "read of 1 props took 6.3 s" in logs[0].getMessage()


# ---------------------------------------------------------------- the panel rows

async def test_status_rows_carry_the_last_error_type(hass, harness, clock):  # noqa: F811
    harness.add(TransportKind.XIAOMIHUB, [light_info()], push=True)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    t = harness.transports[TransportKind.XIAOMIHUB]
    t.health.errors, t.health.last_error, t.health.last_error_type = 79, "boom", "CloudError"
    rows = {r["kind"]: r for r in rt.transport_rows()}
    assert rows["xiaomihub"]["last_error_type"] == "CloudError" and rows["xiaomihub"]["errors"] == 79
    snap = {r["kind"]: r for r in rt.stack.snapshot()["transports"]}
    assert snap["xiaomihub"]["last_error_type"] == "CloudError"


def test_the_panel_shows_the_error_type_next_to_the_count():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    js = (root / "custom_components" / "unihome" / "frontend" / "unihome-panel.js").read_text(encoding="utf-8")
    assert "x.last_error_type" in js
