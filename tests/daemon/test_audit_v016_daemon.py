"""Regression tests for UniHome v0.1.6 audit Batch 2 rows #2, #6, #8."""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import re
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

from unihome.cli import main as cli
from unihome.core.bus import EventBus
from unihome.core.types import PropKey, PropValue
from unihome.daemon.config import HttpConfig
from unihome.daemon.demo import LAMP, SENSOR, DemoHub
from unihome.daemon.http_api import HttpApi
from unihome.daemon.metrics import Metrics

from .conftest import until

ROOT = Path(__file__).resolve().parents[2]
BASE = "unihome/t"


def _ensure_ha_stubs() -> None:
    stubs = str(ROOT / "tests" / "ha" / "stubs")
    if stubs not in sys.path:
        sys.path.insert(0, stubs)


# ------------------------------------------------------------------ Row #2: HA 2026.9+ AlarmControlPanelState


def test_alarm_control_panel_uses_native_state_enum() -> None:
    """UniHomeAlarm returns AlarmControlPanelState directly from alarm_state."""
    _ensure_ha_stubs()
    from custom_components.unihome import alarm_control_panel as mod

    desc = SimpleNamespace(
        key="alarm_3",
        name="Alarm",
        platform="alarm_control_panel",
        options={"arm_states": {0: "disarmed", 1: "armed_home", 2: "armed_away"}},
        props={"mode": SimpleNamespace(siid=3, piid=1)},
    )
    mode_val = [2]
    rt = SimpleNamespace(
        device_info=lambda _info: {"identifiers": {("unihome", "3003")}},
        value=lambda _did, _s, _p: mode_val[0],
    )
    info = SimpleNamespace(did="3003", model="fake.gw.v1", name="Gateway")
    panel = mod.UniHomeAlarm(rt, info, desc)
    assert panel.alarm_state == mod.AlarmControlPanelState.ARMED_AWAY
    assert panel.alarm_state.value == "armed_away"

    mode_val[0] = 999
    assert panel.alarm_state is None


# ------------------------------------------------------------------ Row #6: MQTT reconnect & requeue


async def test_mqtt_reconnect_and_ha_birth_force_refresh_existing_devices(daemon, broker) -> None:
    """Reconnect & HA birth must refresh ALL known devices, not only newly added ones."""
    topic = f"{BASE}/demo_sensor/temperature/state"
    await until(lambda: broker.retained.get(topic) == b"21.5")

    # Broker loses retained state while value changes without a device bus push
    broker.retained.clear()
    daemon.hub.props[PropKey(SENSOR, 2, 1)] = 29.0
    broker.drop_all()
    await until(lambda: broker.retained.get(topic) == b"29", timeout=6)

    # HA restart birth must also refresh current state for existing devices
    broker.retained.pop(topic, None)
    daemon.hub.props[PropKey(SENSOR, 2, 1)] = 31.5
    broker.inject("homeassistant/status", "online")
    await until(lambda: broker.retained.get(topic) == b"31.5", timeout=4)


async def test_failed_batch_requeues_without_overwriting_newer_pending(daemon, broker) -> None:
    """Failed _flush_states batch restores unsent topics and preserves newer queued payloads."""
    sensor_topic = f"{BASE}/demo_sensor/temperature/state"
    bright_topic = f"{BASE}/demo_lamp/light/brightness"
    await until(lambda: sensor_topic in broker.retained and bright_topic in broker.retained)

    br = daemon.bridge
    gate = asyncio.Event()
    real = br.mqtt.publish_many

    entered = asyncio.Event()

    async def slow_fail(items, **kw):
        entered.set()
        await gate.wait()
        return False

    br.mqtt.publish_many = slow_fail
    daemon.hub.push(PropKey(SENSOR, 2, 1), 55.0)
    daemon.hub.push(PropKey(LAMP, 2, 2), 77)
    await asyncio.wait_for(entered.wait(), 10)       # the batch is now in flight

    # While batch is in-flight (and about to fail), a newer value arrives for sensor_topic
    daemon.hub.push(PropKey(SENSOR, 2, 1), 66.0)
    gate.set()
    await until(lambda: br._pending.get(sensor_topic) == "66" and br._pending.get(bright_topic) == "77")

    assert br._pending.get(sensor_topic) == "66"
    assert br._pending.get(bright_topic) == "77"

    # Reconnect after restoring publish_many flushes the requeued pending items
    br.mqtt.publish_many = real
    await br.on_connect()
    await until(lambda: broker.retained.get(bright_topic) == b"77", timeout=4)


# ------------------------------------------------------------------ Row #6: WRITE_ACCEPTED (code == 1)


async def test_bridge_write_accepted_code_1_does_not_fail_or_echo_prematurely(daemon, broker) -> None:
    await until(lambda: f"{BASE}/demo_lamp/light/state" in broker.retained)
    assert broker.retained[f"{BASE}/demo_lamp/light/state"] == b"OFF"

    hub = daemon.hub
    real_set = hub.set_props

    async def accepted_set(values):
        vals = list(values)
        return [PropValue(v.key, v.value, code=1) for v in vals]

    hub.set_props = accepted_set
    ok0 = daemon.metrics.counter_value("unihome_commands_total", {"result": "ok"})
    err0 = daemon.metrics.counter_value("unihome_commands_total", {"result": "error"})

    broker.inject(f"{BASE}/demo_lamp/light/set", "ON")
    await until(lambda: daemon.metrics.counter_value("unihome_commands_total", {"result": "ok"}) == ok0 + 1)
    assert daemon.metrics.counter_value("unihome_commands_total", {"result": "error"}) == err0
    await asyncio.sleep(0.05)
    # code == 1 is async accepted: retained state must NOT prematurely become ON
    assert broker.retained[f"{BASE}/demo_lamp/light/state"] == b"OFF"

    # Device push confirms actual state
    hub.push(PropKey(LAMP, 2, 1), True)
    await until(lambda: broker.retained[f"{BASE}/demo_lamp/light/state"] == b"ON")
    hub.set_props = real_set


async def test_http_api_and_cli_accept_miot_code_1(monkeypatch, capsys) -> None:
    import aiohttp

    hub = DemoHub(EventBus())
    metrics = Metrics()
    api = HttpApi(HttpConfig(port=0, token="tok"), hub, metrics)
    await api.start()
    base = f"http://127.0.0.1:{api.port}"
    monkeypatch.setenv("UNIHOME_TOKEN", "tok")

    try:
        async def set_code(code: int):
            async def _impl(values):
                return [PropValue(v.key, v.value, code=code) for v in values]

            hub.set_props = _impl

        # 1) code == 1 -> HTTP ok=True, accepted=True, metric=ok
        await set_code(1)
        async with aiohttp.ClientSession(headers={"Authorization": "Bearer tok"}) as s:
            async with s.post(f"{base}/api/props", json={"props": [{"did": LAMP, "siid": 2, "piid": 1, "value": True}]}) as r:
                body = await r.json()
                assert r.status == 200
                assert body["ok"] is True
                assert body["accepted"] is True
                assert body["props"][0]["code"] == 1
        assert metrics.counter_value("unihome_commands_total", {"result": "ok"}) == 1
        assert metrics.counter_value("unihome_commands_total", {"result": "error"}) == 0

        # CLI set with code == 1 -> EXIT_OK and prints "accepted (MIoT code 1)"
        rc = await asyncio.to_thread(cli.main, ["set", LAMP, "2", "1", "true", "--url", base])
        out = capsys.readouterr().out.strip()
        assert rc == 0
        assert out == "accepted (MIoT code 1)"

        # 2) code == 0 -> HTTP ok=True, accepted=False; CLI prints "ok"
        await set_code(0)
        async with aiohttp.ClientSession(headers={"Authorization": "Bearer tok"}) as s:
            async with s.post(f"{base}/api/props", json={"props": [{"did": LAMP, "siid": 2, "piid": 1, "value": False}]}) as r:
                body = await r.json()
                assert r.status == 200
                assert body["ok"] is True
                assert body["accepted"] is False

        rc = await asyncio.to_thread(cli.main, ["set", LAMP, "2", "1", "false", "--url", base])
        assert (rc, capsys.readouterr().out.strip()) == (0, "ok")

        # 3) code == -4003 -> HTTP ok=False, accepted=False, metric=error; CLI EXIT_API
        await set_code(-4003)
        async with aiohttp.ClientSession(headers={"Authorization": "Bearer tok"}) as s:
            async with s.post(f"{base}/api/props", json={"props": [{"did": LAMP, "siid": 2, "piid": 1, "value": True}]}) as r:
                body = await r.json()
                assert r.status == 200
                assert body["ok"] is False
                assert body["accepted"] is False
        assert metrics.counter_value("unihome_commands_total", {"result": "error"}) == 1

        rc = await asyncio.to_thread(cli.main, ["set", LAMP, "2", "1", "true", "--url", base])
        out = capsys.readouterr().out.strip()
        assert rc == 1 and "failed (MIoT code -4003)" in out
    finally:
        await api.stop()


# ------------------------------------------------------------------ Row #8: Release ZIP & Add-on version


def test_release_zip_bundles_licenses_and_notices(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("build_release_zip", ROOT / "scripts" / "build_release_zip.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    version = mod.manifest_version()
    out = mod.build(f"v{version}", tmp_path / "unihome.zip")
    expected_legal = {
        "LICENSE",
        "third_party/miot/LICENSE",
        "third_party/miot/NOTICE.md",
        "third_party/xg3/LICENSE.md",
        "third_party/xg3/NOTICE.md",
    }
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert expected_legal <= names
        for member in expected_legal:
            assert len(z.read(member)) > 0, member


def test_addon_config_version_aligned() -> None:
    cfg_text = (ROOT / "addon" / "config.yaml").read_text(encoding="utf-8")
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version:\s*"([^"]+)"', cfg_text, re.M)
    p = re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, re.M)
    assert m is not None and p is not None
    assert m.group(1) == p.group(1)
