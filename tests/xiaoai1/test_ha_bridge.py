"""HA side of the XiaoAI bridge: off by default, settings in their own store (no entry reload),
session from the existing cloud login, websocket commands (admin only), MIoT play-text answer
with Mina fallback, unload stops everything, nothing in the HA log above debug.

The stack is the offline harness of tests/ha; the XiaoAI cloud is the loopback fake."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from tests.ha.conftest import (  # noqa: F401  (fixtures)
    DOMAIN,
    MemStore,
    harness,
    hass,
    spec_loader,
    ws,
)
from custom_components.unihome.ws import xiaoai as ws_xiaoai  # noqa: E402  (after the HA stubs)
from custom_components.unihome.bridges import xiaoai as glue  # noqa: E402
from tests.xiaoai1.conftest import FAKE_PASS, fake_mina, http  # noqa: F401
from unihome.core.types import DeviceInfo, TransportKind
from unihome.voice.mina import AccountSession
from unihome.voice.xiaoai_bridge import ANSWER_EMPTY

SPEAKER = json.loads((Path(__file__).parent.parent / "xb" / "fixtures" / "speaker.json")
                     .read_text(encoding="utf-8"))
TOKEN_KEY = "unihome.cloud_token"


class FakeAi:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def command(self, text, *, lang, source, dry_run=False):
        self.calls.append((text, lang, source))
        return {"answer": f"已完成:{text}"}


async def settle(n: int = 40):
    for _ in range(n):
        await asyncio.sleep(0)


async def _setup(harness, http, fm, *, pass_token=True):
    harness.spec_loader.add(SPEAKER, model="fake.wifispeaker.a")
    harness.add(TransportKind.XIAOMIHUB, [
        DeviceInfo(did="3001", model="fake.wifispeaker.a", name="客厅小爱", urn=SPEAKER["type"],
                   protocol="wifi")])
    harness.probe_open.add(("127.0.0.1", 1883))
    if pass_token:
        harness.store_mem[TOKEN_KEY] = {"kind": "legacy", "user_id": "42",
                                        "ssecurity": "fake", "service_token": "fake",
                                        "pass_token": FAKE_PASS}
    data = harness.hass.data.setdefault(DOMAIN, {})
    data["xiaoai_session"] = http
    data["xiaoai_endpoints"] = {"account_base": fm.base, "api_base": fm.base,
                                "profile_base": fm.base}
    data["xiaoai_store"] = MemStore(harness.store_mem, glue.STORE_KEY)
    entry = await harness.setup()
    rt = entry.runtime_data
    await rt.hub.ensure_spec("3001")
    fake = FakeAi()
    rt.ai.command = fake.command          # the real AI manager stays; only its answer is faked
    rt.fake_ai = fake
    ws_xiaoai.async_register(harness.hass)
    return entry, rt


async def test_off_by_default_no_requests_no_task(harness, http, fake_mina):
    entry, rt = await _setup(harness, http, fake_mina)
    mgr = await glue.async_attach(harness.hass, rt)
    await settle()
    assert mgr.settings.enabled is False and mgr.bridge.running is False
    assert fake_mina.requests == []
    assert glue.get_manager(harness.hass, rt) is mgr


async def test_ws_flow_opt_in_answer_with_play_text(harness, http, fake_mina, ws, caplog):
    caplog.set_level(logging.DEBUG)
    entry, rt = await _setup(harness, http, fake_mina)
    options_before = dict(entry.options)
    _c, _i, res = await ws("unihome/xiaoai_speakers")
    assert res["speakers"] == [
        {"did": "3001", "name": "客厅小爱", "hardware": "LX06", "in_unihome": True,
         "enabled": False},
        {"did": "3002", "name": "小爱音箱", "hardware": "L05C", "in_unihome": False,
         "enabled": False}]
    _c, _i, res = await ws("unihome/xiaoai_speaker_set", did="3001", enabled=True)
    assert res["settings"]["speakers"] == ["3001"]
    mgr = glue.get_manager(harness.hass, rt)
    assert mgr.bridge.running is False                   # opted in, but bridge still off
    _c, _i, res = await ws("unihome/xiaoai_settings_set", enabled=True, interval_s=3)
    assert res["settings"]["enabled"] is True and res["settings"]["interval_s"] == 3.0
    assert mgr.bridge.running is True
    assert entry.options == options_before               # own store: no entry reload
    assert harness.hass.config_entries.reloads == 0
    assert harness.store_mem[glue.STORE_KEY]["speakers"] == ["3001"]

    mgr.bridge._loop_task.cancel()                       # drive rounds by hand
    fake_mina.add_record("mina-1", 100, "管家开灯")       # history: never answered
    await mgr.bridge._round()
    fake_mina.add_record("mina-1", 200, "管家，把客厅灯关了")
    await mgr.bridge._round()
    await settle()
    assert rt.fake_ai.calls == [("把客厅灯关了", "zh", "xiaoai")]
    t = harness.transports[TransportKind.XIAOMIHUB]
    assert [(a.did, a.siid, a.aiid, tuple(a.params)) for a in t.actions] == [
        ("3001", 5, 1, ("已完成:把客厅灯关了",))]
    assert any(json.loads(u["message"]).get("action") == "pause" for u in fake_mina.ubus)
    assert not any(u["method"] == "text_to_speech" for u in fake_mina.ubus)
    # only the opted-in speaker was polled
    convs = fake_mina.mina_requests("/device_profile/v2/conversation")
    assert {c[2]["deviceId"] for c in convs} == {"mina-1"}

    _c, _i, st = await ws("unihome/xiaoai_status")
    assert st["session_ok"] is True and st["speakers"]["3001"]["answered"] == 1
    assert "客厅灯" not in json.dumps(st, ensure_ascii=False)
    # nothing above debug from our code, and no secret in any log line
    ours = [r for r in caplog.records
            if r.name.startswith(("custom_components.unihome.xiaoai", "custom_components.unihome.ws.xiaoai",
                                  "unihome.voice"))]
    assert all(r.levelno <= logging.DEBUG for r in ours)
    assert not any(FAKE_PASS in r.getMessage() for r in caplog.records)
    await mgr.async_stop()


async def test_mina_tts_fallback_when_speaker_not_in_unihome(harness, http, fake_mina):
    entry, rt = await _setup(harness, http, fake_mina)
    mgr = glue.get_manager(harness.hass, rt)
    await mgr.async_set_speaker("3002", True)
    await mgr.async_set({"enabled": True})
    mgr.bridge._loop_task.cancel()
    await mgr.bridge._round()
    fake_mina.add_record("mina-2", 10, "管家")
    await mgr.bridge._round()
    await settle()
    tts = [u for u in fake_mina.ubus if u["method"] == "text_to_speech"]
    assert [json.loads(u["message"])["text"] for u in tts] == [ANSWER_EMPTY]
    assert tts[0]["deviceId"] == "mina-2" and rt.fake_ai.calls == []
    await mgr.async_stop()


async def test_play_text_failure_falls_back_to_mina(harness, http, fake_mina):
    entry, rt = await _setup(harness, http, fake_mina)

    async def broken(*a, **k):
        raise RuntimeError("hub down")

    rt.async_action = broken
    mgr = glue.get_manager(harness.hass, rt)
    dev = (await mgr.bridge.speakers())[0]
    await mgr._speak("3001", dev, "你好")
    assert [json.loads(u["message"])["text"] for u in fake_mina.ubus] == ["你好"]
    await mgr.async_stop()


async def test_ai_missing_answers_not_ready(harness, http, fake_mina):
    entry, rt = await _setup(harness, http, fake_mina)
    rt.ai = None
    mgr = glue.get_manager(harness.hass, rt)
    assert await mgr._ask("开灯", "3001") == glue.ANSWER_NOT_READY
    await mgr.async_stop()


async def test_ws_errors_and_admin_only(harness, http, fake_mina, ws):
    entry, rt = await _setup(harness, http, fake_mina)
    for cmd, kw in (("unihome/xiaoai_status", {}), ("unihome/xiaoai_speakers", {}),
                    ("unihome/xiaoai_settings_set", {"enabled": True}),
                    ("unihome/xiaoai_speaker_set", {"did": "3001", "enabled": True})):
        _c, _i, err = await ws(cmd, admin=False, **kw)
        assert err == ("unauthorized", "")
    _c, _i, err = await ws("unihome/xiaoai_speaker_set", did="9999", enabled=True)
    assert err[0] == "invalid_format"
    _c, _i, err = await ws("unihome/xiaoai_speaker_set", did="", enabled=True)
    assert err[0] == "invalid_format"
    _c, _i, err = await ws("unihome/xiaoai_speaker_set", did="3001", enabled="yes")
    assert err[0] == "invalid_format"
    _c, _i, err = await ws("unihome/xiaoai_settings_set", triggers=["x" * 20])
    assert err[0] == "invalid_format"
    mgr = glue.get_manager(harness.hass, rt)
    with pytest.raises(glue.XiaoAiSettingsError):
        await mgr.async_set({"speakers": ["3001"]})      # speakers only via speaker_set
    assert mgr.settings.enabled is False and mgr.bridge.running is False
    # turning a speaker off needs no network
    n = len(fake_mina.requests)
    _c, _i, res = await ws("unihome/xiaoai_speaker_set", did="3001", enabled=False)
    assert res["settings"]["speakers"] == [] and len(fake_mina.requests) == n
    fake_mina.fail_next = 1
    _c, _i, err = await ws("unihome/xiaoai_speakers")
    assert err[0] == "xiaoai_cloud"


async def test_no_pass_token_no_requests(harness, http, fake_mina, ws):
    entry, rt = await _setup(harness, http, fake_mina, pass_token=False)
    _c, _i, err = await ws("unihome/xiaoai_speakers")
    assert err[0] == "xiaoai_no_session"
    _c, _i, st = await ws("unihome/xiaoai_status")
    assert st["session_ok"] is False and st["state"] == "off"
    assert fake_mina.requests == []


async def test_not_loaded(hass, ws):
    ws_xiaoai.async_register(hass)
    _c, _i, err = await ws("unihome/xiaoai_status")
    assert err[0] == "not_loaded"


def test_ws_fail_logs_debug_only(caplog):
    caplog.set_level(logging.DEBUG, logger=ws_xiaoai._LOG.name)

    class Conn:
        errors: list = []

        def send_error(self, *a):
            self.errors.append(a)

    c = Conn()
    ws_xiaoai._fail(c, {"id": 3, "type": "unihome/xiaoai_status"}, RuntimeError("boom"))
    assert c.errors == [(3, "failed", "failed: RuntimeError")]
    assert [r.levelno for r in caplog.records if r.name == ws_xiaoai._LOG.name] == [logging.DEBUG]


async def test_settings_survive_reload_and_unload_stops(harness, http, fake_mina):
    entry, rt = await _setup(harness, http, fake_mina)
    mgr = glue.get_manager(harness.hass, rt)
    await mgr.async_set_speaker("3001", True)
    await mgr.async_set({"enabled": True})
    assert mgr.bridge.running
    await harness.hass.config_entries.async_unload(entry.entry_id)
    await settle()
    assert mgr.bridge.running is False and mgr._closed
    assert harness.hass.data[DOMAIN][glue._MANAGERS] == {}
    await harness.hass.config_entries.async_setup(entry.entry_id)
    rt2 = entry.runtime_data
    mgr2 = await glue.async_attach(harness.hass, rt2)
    assert mgr2 is not mgr and mgr2.settings.speakers == ("3001",) and mgr2.bridge.running
    await mgr2.async_stop()


# ------------------------------------------------------------------ session source

class _Store:
    def __init__(self, v):
        self.v = v

    async def load(self):
        if isinstance(self.v, Exception):
            raise self.v
        return self.v


class _Cookie:
    def __init__(self, key, value):
        self.key, self.value = key, value


class _Acc:
    def __init__(self, tok, cookies=None):
        self.token_store = _Store(tok)
        sess = type("S", (), {"cookie_jar": cookies})() if cookies is not None else None
        self.api = type("A", (), {"auth": type("Au", (), {"_session": sess})()})()


class _Rt:
    def __init__(self, acc):
        self.account = acc


async def test_account_session_source_variants():
    src = glue.account_session_source(_Rt(None))
    assert await src() is None
    legacy = {"kind": "legacy", "user_id": "42", "pass_token": FAKE_PASS}
    assert await glue.account_session_source(_Rt(_Acc(legacy)))() == AccountSession("42", FAKE_PASS)
    oauth = {"kind": "oauth", "access_token": "fake"}
    assert await glue.account_session_source(_Rt(_Acc(oauth)))() is None
    assert await glue.account_session_source(_Rt(_Acc(RuntimeError("x"))))() is None
    jar = [_Cookie("userId", "77"), _Cookie("passToken", FAKE_PASS), _Cookie("other", "z")]
    got = await glue.account_session_source(_Rt(_Acc({"kind": "legacy"}, jar)))()
    assert got == AccountSession("77", FAKE_PASS)
    jar2 = [_Cookie("passToken", FAKE_PASS)]
    got = await glue.account_session_source(_Rt(_Acc({"user_id": "42"}, jar2)))()
    assert got == AccountSession("42", FAKE_PASS)
    assert await glue.account_session_source(_Rt(_Acc({}, jar2)))() is None
    assert await glue.account_session_source(_Rt(_Acc({}, [])))() is None
