"""Regression tests for Issue #70 enablement/polling, Haier Digital Model + uSS v2, XiaoAI resilience, and OAuth redaction."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
from aiohttp import web

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from custom_components.unihome import diagnostics as diag_mod  # noqa: E402
from custom_components.unihome.bridges import xiaoai as xiaoai_glue  # noqa: E402
from custom_components.unihome.core.redact import REDACTED, scrub  # noqa: E402
from tests.ha.conftest import (  # noqa: E402, F401
    DOMAIN,
    MemStore,
    harness,
    hass,
    light_info,
    spec_loader,
)
from tests.xiaoai1.conftest import FAKE_PASS, fake_mina, http  # noqa: E402, F401
from unihome.core.bus import PROP, EventBus  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef  # noqa: E402
from unihome.core.types import ActionCall, PropKey, PropValue, TransportKind  # noqa: E402
from unihome.platforms.haier import HaierPlatform  # noqa: E402
from unihome.platforms.haier.cloud import (  # noqa: E402
    HaierCloudClient,
    HaierCloudWsSession,
    HaierCredentials,
)
from unihome.platforms.haier.profiles import (  # noqa: E402
    LHPA200_PROFILE,
    profile_from_digital_model,
)
from unihome.platforms.haier.transport import (  # noqa: E402
    HaierLanConfig,
    HaierLanTransport,
)
from unihome.transports.base import TransportError  # noqa: E402
from unihome.voice.mina import MinaDevice, Record  # noqa: E402

FAKE_KEY = "00112233445566778899aabbccddeeff"
NEW_KEY = "ffeeddccbbaa99887766554433221100"
FAKE_ATOK = "haier-fake-access-token-001"
FAKE_RTOK = "haier-fake-refresh-token-002"
FAKE_SECRET = "oauth-fake-client-secret-003"


async def _wait_until(pred, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() >= deadline:
            raise TimeoutError("condition not met before timeout")
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# 1. Issue #70 Part 2 & 3: Registry override, active refresh keys & listener
# ---------------------------------------------------------------------------


async def test_issue70_entity_enablement_overrides_and_triggers_refresh(
    hass, harness, spec_loader
) -> None:
    from homeassistant.helpers import entity_registry as er

    bus_listeners: dict[str, list] = {}

    def _async_listen(event_type: str, cb):
        bus_listeners.setdefault(event_type, []).append(cb)
        return lambda: bus_listeners[event_type].remove(cb)

    hass.bus = SimpleNamespace(async_listen=_async_listen)
    harness.add(
        TransportKind.XIAOMIHUB,
        [light_info(did="7001", model="fake.light.v1")],
        state={("7001", 2, 1): True, ("7001", 2, 2): 80, ("7001", 2, 3): 4000},
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    ent_reg = er.async_get(hass)

    assert "entity_registry_updated" in bus_listeners

    # Replace one description with a disabled-by-default entity and register it in HA.
    disabled_desc = EntityDesc(
        platform=Platform.SWITCH,
        key="switch_3_1",
        name="Power Memory",
        siid=3,
        props={"value": PropRef(3, 1)},
        disabled=True,
    )
    active_desc = EntityDesc(
        platform=Platform.LIGHT,
        key="light_2",
        name="Main Light",
        siid=2,
        props={"on": PropRef(2, 1)},
        primary=True,
        disabled=False,
    )
    rt.manager.descs["7001"] = [active_desc, disabled_desc]
    rt.manager._row_tpl_cache.pop("7001", None)

    reg_eid = "switch.7001_switch_3_1"
    ent_reg.async_get_or_create(
        "switch",
        DOMAIN,
        "7001_switch_3_1",
        config_entry=entry,
        suggested_object_id="7001_switch_3_1",
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    # While disabled in registry, resolved_entity_state, entity_rows, and _active_refresh_keys keep it disabled.
    assert rt.manager.resolved_entity_state("7001", disabled_desc, "switch", ent_reg) == (
        reg_eid,
        True,
    )
    rows_before = {r["key"]: r for r in rt.manager.entity_rows("7001", _ent_reg=ent_reg)}
    assert rows_before["switch_3_1"]["disabled"] is True
    assert rows_before["switch_3_1"]["entity_id"] == reg_eid

    all_keys = [PropKey("7001", 2, 1), PropKey("7001", 3, 1)]
    assert rt._active_refresh_keys("7001", all_keys) == [PropKey("7001", 2, 1)]

    # Simulate user enabling the entity in HA registry (disabled_by -> None).
    ent_reg.async_update_entity(reg_eid, disabled_by=None)
    assert rt.manager.resolved_entity_state("7001", disabled_desc, "switch", ent_reg) == (
        reg_eid,
        False,
    )
    rows_after = {r["key"]: r for r in rt.manager.entity_rows("7001", _ent_reg=ent_reg)}
    assert rows_after["switch_3_1"]["disabled"] is False
    assert rows_after["switch_3_1"]["entity_id"] == reg_eid
    assert rt._active_refresh_keys("7001", all_keys) == all_keys

    # Verify entity_registry_updated triggers hub.refresh for that device.
    refreshed: list[str] = []
    orig_refresh = rt.hub.refresh

    async def _fake_refresh(did: str) -> Any:
        refreshed.append(did)
        return await orig_refresh(did)

    rt.hub.refresh = _fake_refresh
    scheduled: list[Any] = []
    orig_call_later = hass.loop.call_later

    def _fast_call_later(delay: float, fn, *args):
        handle = orig_call_later(0.01, fn, *args)
        scheduled.append((delay, handle))
        return handle

    hass.loop.call_later = _fast_call_later
    try:
        ev = SimpleNamespace(
            data={
                "action": "update",
                "entity_id": reg_eid,
                "changes": {"disabled_by": er.RegistryEntryDisabler.USER},
            }
        )
        for cb in bus_listeners["entity_registry_updated"]:
            cb(ev)
        await _wait_until(lambda: "7001" in refreshed)
        assert scheduled and scheduled[0][0] == 0.5
        assert refreshed == ["7001"]
    finally:
        hass.loop.call_later = orig_call_later


# ---------------------------------------------------------------------------
# 2. Haier Digital Model, Cloud WS Loopback, and uSS v2 Transport
# ---------------------------------------------------------------------------


def _sample_27_digital_model_attrs() -> list[dict[str, Any]]:
    attrs: list[dict[str, Any]] = [
        {"name": "getAllProperty", "desc": "All", "readable": False, "writable": True},
        {"name": "getAllAlarm", "desc": "Alarms", "readable": False, "writable": True},
        {
            "name": "onOffStatus",
            "desc": "电源开关",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]},
        },
        {
            "name": "targetTemperature",
            "desc": "目标温度",
            "readable": True,
            "writable": True,
            "valueRange": {
                "type": "STEP",
                "dataStep": {"minValue": 35, "maxValue": 75, "step": 1, "dataType": "int"},
            },
        },
        {
            "name": "currentTemperature",
            "desc": "当前水温",
            "readable": True,
            "writable": False,
            "valueRange": {
                "type": "STEP",
                "dataStep": {"minValue": 0, "maxValue": 99, "step": 1, "dataType": "int"},
            },
        },
        {
            "name": "workStatus",
            "desc": "工作状态",
            "readable": True,
            "writable": False,
            "valueRange": {
                "type": "LIST",
                "dataList": [{"data": "1", "desc": "保温"}, {"data": "2", "desc": "加热"}],
            },
        },
        {
            "name": "sterilizeMode",
            "desc": "高温抑菌",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]},
        },
        {
            "name": "tankCapacity",
            "desc": "水箱容积",
            "readable": True,
            "writable": False,
            "valueRange": {
                "type": "STEP",
                "dataStep": {"minValue": 100, "maxValue": 500, "step": 10, "dataType": "int"},
            },
        },
        {
            "name": "time",
            "desc": "设备时钟",
            "readable": True,
            "writable": True,
            "valueRange": {"type": "TIME"},
        },
        {
            "name": "stopCurrentAlarm",
            "desc": "停止当前报警",
            "readable": False,
            "writable": True,
            "valueRange": {"type": "LIST", "dataList": [{"data": "true"}]},
        },
    ]
    for idx in range(1, 18):
        attrs.append(
            {
                "name": f"customMode{idx}",
                "desc": f"扩展模式{idx}",
                "readable": True,
                "writable": idx % 2 == 0,
                "valueRange": {
                    "type": "LIST",
                    "dataList": [
                        {"data": "0", "desc": "关闭"},
                        {"data": "1", "desc": "开启"},
                        {"data": "2", "desc": "自动"},
                    ],
                },
            }
        )
    assert len(attrs) == 27
    return attrs


def test_lhpa200_profile_piids_and_digital_model_parser() -> None:
    assert len(LHPA200_PROFILE.attrs) == 32
    assert LHPA200_PROFILE.attrs[0].key == "power"
    assert LHPA200_PROFILE.attrs[30].key == "device_time"
    assert LHPA200_PROFILE.attrs[31].key == "dual_heater_lock"
    assert LHPA200_PROFILE.actions == (("stop_alarm", "停止报警", "stopCurrentAlarm"),)

    raw_attrs = _sample_27_digital_model_attrs()
    prof = profile_from_digital_model("LHPA200-CUSTOM", "Custom HPWH", raw_attrs)
    keys = {a.key for a in prof.attrs}
    cloud_keys = {a.cloud_key for a in prof.attrs}

    assert "getAllProperty" not in cloud_keys
    assert "getAllAlarm" not in cloud_keys
    assert "on_off_status" in keys
    assert "target_temperature" in keys
    assert "sterilize_mode" in keys
    assert "tank_capacity" in keys
    assert "time" in keys
    assert any(act[0] == "stop_current_alarm" and act[2] == "stopCurrentAlarm" for act in prof.actions)
    # 27 raw attrs minus 2 skipped meta-commands and 1 action = 24 attr specs.
    assert len(prof.attrs) == 24
    temp_spec = next(a for a in prof.attrs if a.cloud_key == "targetTemperature")
    assert temp_spec.platform == "number"
    assert temp_spec.unit == "°C"
    assert temp_spec.min_value == 35.0
    assert temp_spec.max_value == 75.0


async def test_haier_cloud_digital_model_ws_loopback_and_transport_routing() -> None:
    dm_attrs = [
        {"name": "onOffStatus", "value": "true"},
        {"name": "targetTemperature", "value": "52"},
        {"name": "currentTemperature", "value": "41"},
        {"name": "workStatus", "value": "2"},
        {"name": "resn1RunningStatus", "value": "true"},
        {"name": "time", "value": "07:30:00"},
    ]
    ws_received: list[dict[str, Any]] = []
    ws_ref: list[web.WebSocketResponse] = []
    ws_ready = asyncio.Event()

    async def handle_dm(request: web.Request) -> web.Response:
        body = await request.json()
        did = body["deviceInfoList"][0]["deviceId"]
        return web.json_response(
            {
                "retCode": "00000",
                "data": {"detailInfo": {did: json.dumps({"attributes": dm_attrs})}},
            }
        )

    async def handle_ws_assign(request: web.Request) -> web.Response:
        return web.json_response({"retCode": "00000", "data": {"agAddr": f"ws://127.0.0.1:{request.url.port}"}})

    async def handle_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        ws_ref.append(ws)
        ws_ready.set()
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                ws_received.append(json.loads(msg.data))
        return ws

    app = web.Application()
    app.router.add_post("/shadow/v1/devdigitalmodels", handle_dm)
    app.router.add_post("/gmsWS/wsag/assign", handle_ws_assign)
    app.router.add_get("/userag", handle_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    creds = HaierCredentials(
        access_token=FAKE_ATOK,
        refresh_token=FAKE_RTOK,
        expires_at=time.time() + 3600,
        client_id="test-client-1",
    )
    async with aiohttp.ClientSession() as http_sess:
        client = HaierCloudClient(http_sess, uws_host=f"http://127.0.0.1:{port}")
        fetched = await client.fetch_digital_model(creds, "04:e2:29:a9:4f:38")
        assert len(fetched) == len(dm_attrs)
        gw = await client.fetch_wss_gateway(creds)
        assert gw == f"ws://127.0.0.1:{port}"

        bus = EventBus()
        events: list[PropValue] = []
        bus.subscribe(PROP, lambda pv: events.append(pv))

        cfg = HaierLanConfig(
            host="192.0.2.50",
            mac="04E229A94F38",
            key="",
            model="LHPA200-1.0HU1",
        )
        transport = HaierLanTransport(
            bus,
            [cfg],
            cloud_bridge=lambda: _creds_pair(client, creds),
        )
        await transport.start()
        try:
            assert isinstance(transport._cloud_ws, HaierCloudWsSession)
            await asyncio.wait_for(ws_ready.wait(), timeout=2.0)
            await _wait_until(lambda: any(m.get("topic") == "BoundDevs" for m in ws_received))
            await _wait_until(lambda: transport.has_push("haier:04E229A94F38"))

            # Cloud DigitalModel push (base64 + gzip) updates digital-model attributes and emits PROP events.
            gz = gzip.compress(json.dumps({"attributes": [{"name": "oddHotWater", "value": "85"}]}).encode("utf-8"))
            inner = json.dumps({"dev": "04E229A94F38", "args": base64.b64encode(gz).decode("ascii")})
            down_msg = {
                "topic": "GenMsgDown",
                "content": {
                    "businType": "DigitalModel",
                    "data": base64.b64encode(inner.encode("utf-8")).decode("ascii"),
                },
            }
            await ws_ref[0].send_str(json.dumps(down_msg))
            await _wait_until(lambda: any(pv.value == 85.0 for pv in events))

            # DevOnlineNotify / DevOfflineNotify updates availability.
            off_inner = json.dumps({"devs": ["04E229A94F38"]})
            await ws_ref[0].send_str(
                json.dumps(
                    {
                        "topic": "GenMsgDown",
                        "content": {
                            "businType": "DevOfflineNotify",
                            "data": base64.b64encode(off_inner.encode("utf-8")).decode("ascii"),
                        },
                    }
                )
            )
            await _wait_until(lambda: transport._cloud_online.get("haier:04E229A94F38") is False)

            on_inner = json.dumps({"devs": ["04E229A94F38"]})
            await ws_ref[0].send_str(
                json.dumps(
                    {
                        "topic": "GenMsgDown",
                        "content": {
                            "businType": "DevOnlineNotify",
                            "data": base64.b64encode(on_inner.encode("utf-8")).decode("ascii"),
                        },
                    }
                )
            )
            await _wait_until(lambda: transport._cloud_online.get("haier:04E229A94F38") is True)

            # Digital-model writable attr (piid 15 = resn1_running) routes over Cloud WSS BatchCmdReq.
            res = await transport.set_props([(PropKey("haier:04E229A94F38", 2, 15), False)])
            assert res[0].value is False
            await _wait_until(lambda: any(m.get("topic") == "BatchCmdReq" for m in ws_received))
            cmd_msg = next(m for m in ws_received if m.get("topic") == "BatchCmdReq")
            assert cmd_msg["content"]["data"][0]["cmdArgs"] == {"resn1RunningStatus": False}

            # Action stop_alarm (aiid 1) also dispatches via BatchCmdReq.
            act_res = await transport.call_action(ActionCall("haier:04E229A94F38", 2, 1, ()))
            assert act_res == {"ok": True}
            await _wait_until(
                lambda: sum(1 for m in ws_received if m.get("topic") == "BatchCmdReq") >= 2
            )
        finally:
            await transport.stop()
            await runner.cleanup()


async def _creds_pair(client: HaierCloudClient, creds: HaierCredentials):
    return client, creds


async def test_haier_lan_first_cloud_fallback_and_session_helpers() -> None:
    # 1. Async haier_key provider must not be called synchronously in _make_lan.
    async def async_key_getter(_host: str):
        return (FAKE_KEY, 2)

    plat = HaierPlatform()
    bus = EventBus()
    tr = plat._make_lan(
        bus,
        {"host": "192.0.2.60", "mac": "AABBCCDDEEFF", "model": "LHPA200-1.0HU1"},
        SimpleNamespace(haier_key=async_key_getter, spec_loader=None),
    )
    assert isinstance(tr, HaierLanTransport)
    dev = tr._devs["haier:AABBCCDDEEFF"]
    assert dev.cfg.key == ""

    # 2. _on_session_state clears last_error & last_error_type when up=True.
    tr._started = True
    tr.health.last_error = "stale handshake timeout"
    tr.health.last_error_type = "TimeoutError"
    tr._on_session_state(dev, True, None)
    assert tr.health.connected is True
    assert tr.health.state == "connected"
    assert tr.health.last_error == ""
    assert tr.health.last_error_type == ""

    # 3. hot_update_key schedules request_reconnect when connected and key changes.
    reconnect_called = asyncio.Event()

    class _FakeUssSession:
        def __init__(self) -> None:
            self.local_key = FAKE_KEY
            self.expected_version = 1
            self.connected = True

        async def request_reconnect(self) -> None:
            reconnect_called.set()

        async def send_command(self, attr: str, value: Any, *, timeout: float = 3.0) -> dict[str, Any]:
            raise TransportError("lan write failed")

    dev.session = _FakeUssSession()
    assert tr.hot_update_key("AABBCCDDEEFF", NEW_KEY, 2) is True
    assert dev.cfg.key == NEW_KEY
    assert dev.session.local_key == NEW_KEY
    assert dev.session.expected_version == 2
    await asyncio.wait_for(reconnect_called.wait(), timeout=1.0)

    # 4. LAN-first with Cloud WSS fallback when LAN send_command fails.
    sent_cloud: list[tuple[str, dict[str, Any]]] = []

    class _FakeCloudWs:
        connected = True

        async def send_command(self, did: str, cmd_args: dict[str, Any]) -> bool:
            sent_cloud.append((did, dict(cmd_args)))
            return True

    tr._cloud_ws = _FakeCloudWs()
    out = await tr.set_props([(PropKey("haier:AABBCCDDEEFF", 2, 1), True)])
    assert out[0].value is True
    assert sent_cloud == [("AABBCCDDEEFF", {"onOffStatus": True})]


# ---------------------------------------------------------------------------
# 3. XiaoAI null-data preservation, repeated TTS dedup & OAuth redaction
# ---------------------------------------------------------------------------


async def test_xiaoai_null_invalid_preservation_and_tts_dedup(
    harness, http, fake_mina
) -> None:
    fake_mina.records["mina-1"] = []
    data = harness.hass.data.setdefault(DOMAIN, {})
    data["xiaoai_session"] = http
    data["xiaoai_endpoints"] = {
        "account_base": fake_mina.base,
        "api_base": fake_mina.base,
        "profile_base": fake_mina.base,
    }
    data["xiaoai_store"] = MemStore(harness.store_mem, xiaoai_glue.STORE_KEY)
    harness.store_mem["unihome.cloud_token"] = {
        "kind": "legacy",
        "user_id": "42",
        "ssecurity": "fake",
        "service_token": "fake",
        "pass_token": FAKE_PASS,
    }
    entry = await harness.setup()
    rt = entry.runtime_data

    now_t = [100.0]
    mgr = xiaoai_glue.XiaoAiManager(
        harness.hass,
        rt,
        store=data["xiaoai_store"],
        session=http,
        endpoints=data["xiaoai_endpoints"],
        clock=lambda: now_t[0],
    )
    dev = MinaDevice("mina-1", "LX06", "3001", "Speaker")

    # Seed one valid conversation record.
    fake_mina.add_record("mina-1", 1000, "管家开灯")
    first = await mgr.client.conversations(dev, limit=2)
    assert first == [Record(time_ms=1000, query="管家开灯", answer="")]

    # Cloud returns null / empty / invalid payload -> last valid record is preserved.
    async def _mock_req_null(*_a, **_kw):
        return {"code": 0, "data": None}

    async def _mock_req_empty(*_a, **_kw):
        return {"code": 0, "data": json.dumps({"records": []})}

    async def _mock_req_invalid(*_a, **_kw):
        return {"code": 0, "data": "{not-valid-json"}

    orig_req = mgr.client._request
    try:
        mgr.client._request = _mock_req_null
        assert await mgr.client.conversations(dev, limit=2) == first
        mgr.client._request = _mock_req_empty
        assert await mgr.client.conversations(dev, limit=2) == first
        mgr.client._request = _mock_req_invalid
        assert await mgr.client.conversations(dev, limit=2) == first
    finally:
        mgr.client._request = orig_req

    # Repeated consecutive TTS within suppression window is deduplicated, distinct/delayed allowed.
    await mgr._speak("3001", dev, "客厅灯已打开")
    assert len(fake_mina.ubus) == 1
    now_t[0] = 101.0
    await mgr._speak("3001", dev, "客厅灯已打开")
    assert len(fake_mina.ubus) == 1
    # Distinct announcement is allowed immediately.
    now_t[0] = 101.5
    await mgr._speak("3001", dev, "空调已开启")
    assert len(fake_mina.ubus) == 2
    # Repeating previous text after a distinct announcement is allowed.
    now_t[0] = 102.0
    await mgr._speak("3001", dev, "客厅灯已打开")
    assert len(fake_mina.ubus) == 3
    # Same text after suppression window expires is allowed.
    now_t[0] = 102.0 + xiaoai_glue.TTS_DEDUP_WINDOW_S + 1.0
    await mgr._speak("3001", dev, "客厅灯已打开")
    assert len(fake_mina.ubus) == 4
    await mgr.async_stop()


def test_oauth_callback_url_and_diagnostics_redaction() -> None:
    cb = (
        "oauth redirect https://example.invalid/api/webhook/wh_1"
        "?code=secret-auth-code-99&state=csrf-state-88"
        "&access_token=at-999&refresh_token=rt-888#done"
    )
    scrubbed = scrub(cb)
    for sec in ("secret-auth-code-99", "csrf-state-88", "at-999", "rt-888"):
        assert sec not in scrubbed
    assert f"code={REDACTED}" in scrubbed
    assert f"state={REDACTED}" in scrubbed
    assert f"access_token={REDACTED}" in scrubbed
    assert f"refresh_token={REDACTED}" in scrubbed

    diag_payload = {
        "auth_settings": {
            "client_secret": FAKE_SECRET,
            "oauth_token": "oauth-tok-123",
            "access_token": FAKE_ATOK,
            "refresh_token": FAKE_RTOK,
            "callback": cb,
        },
        "haier": {
            "devices": [
                {
                    "host": "192.0.2.80",
                    "local_key": FAKE_KEY,
                    "localKey": NEW_KEY,
                    "password": "haier-pw-secret",
                }
            ]
        },
    }
    redacted = diag_mod.redact(diag_payload)
    blob = json.dumps(redacted)
    for sec in (
        FAKE_SECRET,
        "oauth-tok-123",
        FAKE_ATOK,
        FAKE_RTOK,
        FAKE_KEY,
        NEW_KEY,
        "haier-pw-secret",
        "secret-auth-code-99",
        "csrf-state-88",
    ):
        assert sec not in blob
    assert redacted["auth_settings"]["client_secret"] == REDACTED
    assert redacted["auth_settings"]["oauth_token"] == REDACTED
    assert redacted["auth_settings"]["access_token"] == REDACTED
    assert redacted["auth_settings"]["refresh_token"] == REDACTED
    assert redacted["haier"]["devices"][0]["local_key"] == REDACTED
    assert redacted["haier"]["devices"][0]["localKey"] == REDACTED
    assert redacted["haier"]["devices"][0]["password"] == REDACTED
