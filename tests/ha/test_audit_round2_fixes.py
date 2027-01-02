"""Regression tests for Round 2 deep audit fixes (non-socket, offline)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ai_task import UniHomeAiTaskEntity
from custom_components.unihome.bridges import smartcore_hap as hap_mod
from custom_components.unihome.bridges.esphome import EspHomeHaBridge
from custom_components.unihome.ecosystems.sgcc_hub import SgccHub


class _DummyOmni:
    def __init__(self) -> None:
        self._native: Any = None
        self.switchboard: Any = None
        self.mdns = SimpleNamespace(set_records_json=lambda _raw: None)
        self.recompute_calls = 0

    def recompute_tracked_entities(self) -> None:
        self.recompute_calls += 1

    def update_module_options(self, _mod: str, _patch: dict[str, Any]) -> None:
        return None

    def smartcore_options(self) -> dict[str, Any]:
        return {}


@pytest.mark.asyncio
async def test_smartcore_hap_async_stop_awaits_cancelled_poll_task() -> None:
    mgr = hap_mod.SmartCoreHapManager(None, _DummyOmni())
    mgr._running = True

    started = asyncio.Event()
    finished = asyncio.Event()

    async def _slow_poll() -> None:
        started.set()
        try:
            await asyncio.sleep(60.0)
        finally:
            finished.set()

    task = asyncio.create_task(_slow_poll())
    await started.wait()

    cancelled_handle = SimpleNamespace(cancelled=False)
    cancelled_handle.cancel = lambda: setattr(cancelled_handle, "cancelled", True)
    mgr._poll_handle = cancelled_handle  # type: ignore[assignment]
    mgr._poll_task = task

    await mgr.async_stop()

    assert cancelled_handle.cancelled is True
    assert mgr._poll_handle is None
    assert mgr._poll_task is None
    assert task.done()
    assert finished.is_set()
    assert mgr.is_bridge_running is False


@pytest.mark.asyncio
async def test_smartcore_hap_port_checks_use_run_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def _fake_run_blocking(_hass: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(getattr(fn, "__name__", str(fn)))
        if fn is hap_mod._is_tcp_port_bindable:
            return False if args[0] == 21099 else True
        if fn is hap_mod._alloc_free_port:
            return 21077
        return fn(*args, **kwargs)

    monkeypatch.setattr(hap_mod, "run_blocking", _fake_run_blocking)

    mgr = hap_mod.SmartCoreHapManager(None, _DummyOmni())
    assert await mgr._wait_port_free(21088, timeout_s=0.5) is True
    assert calls == ["_is_tcp_port_bindable"]

    calls.clear()
    mgr._config = {"enabled": True, "active": {"port": 21065, "bridge_name": "Primary"}, "bridges": {}}
    res = await mgr.async_create_bridge(bridge_name="Sub", port=21099, as_sub_bridge=True)
    assert res == {"ok": False, "error": "port_in_use", "port": 21099}
    assert calls == ["_is_tcp_port_bindable"]

    calls.clear()
    started_sub: list[tuple[str, int]] = []

    async def _fake_start_sub(_self: Any, bid: str, cfg: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        started_sub.append((bid, int(cfg["port"])))
        return {"ok": True, "port": int(cfg["port"])}

    monkeypatch.setattr(hap_mod.SmartCoreHapManager, "_async_start_sub_bridge", _fake_start_sub)
    snaps = [{"entity_id": "light.living_main", "domain": "light", "room": "客厅"}]
    room_res = await mgr.async_set_room_bridges(enabled=True, snapshots=snaps)
    assert room_res["ok"] is True
    assert "_alloc_free_port" in calls
    assert started_sub and started_sub[0][1] == 21077


@pytest.mark.asyncio
async def test_ai_task_attachment_fallback_runs_in_worker_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    loop_tid = threading.get_ident()
    worker_tids: list[int] = []

    from custom_components.unihome import ai_task as ai_task_mod

    orig_read = ai_task_mod._read_attachments

    def _spy_read(atts: Any) -> list[tuple[str, str]]:
        worker_tids.append(threading.get_ident())
        return orig_read(atts)

    monkeypatch.setattr(ai_task_mod, "_read_attachments", _spy_read)

    class _FakeClient:
        async def chat(self, messages: list[dict[str, Any]], response_format: Any = None) -> str:
            del response_format
            assert isinstance(messages[1]["content"], list)
            return "ok"

    fake_ai = SimpleNamespace(
        enabled=True,
        task_cfg=SimpleNamespace(enabled=True, image_model=""),
        task_client=lambda: _FakeClient(),
    )

    entity = UniHomeAiTaskEntity.__new__(UniHomeAiTaskEntity)
    entity.hass = None
    entity._attr_unique_id = "test_ai_task"
    entity._ai = lambda: fake_ai  # type: ignore[method-assign]

    task = SimpleNamespace(
        instructions="describe",
        structure=None,
        attachments=[SimpleNamespace(mime_type="image/png", path=str(img))],
    )
    chat_log = SimpleNamespace(conversation_id="conv-1", async_add_assistant_content_without_tools=lambda _c: None)

    result = await entity._async_generate_data(task, chat_log)
    assert result.data == "ok"
    assert len(worker_tids) == 1
    assert worker_tids[0] != loop_tid


@pytest.mark.asyncio
async def test_sgcc_hub_csg_login_resets_cooldown_and_error(tmp_path: Path) -> None:
    rt = SimpleNamespace(option=lambda _k: {"provider": "csg", "enabled": True})
    hub = SgccHub(None, rt, data_dir=tmp_path)

    class _FakeCsgApi:
        def __init__(self, *, qr_result: tuple[bool, str], sms_result: str) -> None:
            self._qr_result = qr_result
            self._sms_result = sms_result
            self.closed = False

        def poll_login_qr(self, _login_id: str) -> tuple[bool, str]:
            return self._qr_result

        def login_with_sms(self, _phone: str, _code: str, _password: str = "") -> str:
            return self._sms_result

        def close(self) -> None:
            self.closed = True

    hub.cooldown_until = 9999999999.0
    hub.last_error = "stale error"
    hub._csg_session_present = False
    hub._make_csg_auth_api = lambda: _FakeCsgApi(qr_result=(False, ""), sms_result="")  # type: ignore[method-assign]

    assert await hub.async_csg_qr_poll("id-1") == (False, "")
    assert hub.cooldown_until == 9999999999.0
    assert hub.last_error == "stale error"
    assert hub._csg_session_present is False

    hub._make_csg_auth_api = lambda: _FakeCsgApi(qr_result=(True, "tok-qr"), sms_result="")  # type: ignore[method-assign]
    assert await hub.async_csg_qr_poll("id-1") == (True, "tok-qr")
    assert hub.cooldown_until == 0.0
    assert hub.last_error == ""
    assert hub._csg_session_present is True

    hub.cooldown_until = 8888888888.0
    hub.last_error = "sms expired"
    hub._csg_session_present = False
    hub._make_csg_auth_api = lambda: _FakeCsgApi(qr_result=(False, ""), sms_result="")  # type: ignore[method-assign]
    assert await hub.async_csg_sms_login("13800000000", "123456") == ""
    assert hub.cooldown_until == 8888888888.0
    assert hub.last_error == "sms expired"
    assert hub._csg_session_present is False

    hub._make_csg_auth_api = lambda: _FakeCsgApi(qr_result=(False, ""), sms_result="tok-sms")  # type: ignore[method-assign]
    assert await hub.async_csg_sms_login("13800000000", "123456") == "tok-sms"
    assert hub.cooldown_until == 0.0
    assert hub.last_error == ""
    assert hub._csg_session_present is True


def test_esphome_bridge_close_idempotent_and_cancels_sensor_coalesce() -> None:
    unsub_counts = {"state": 0, "node": 0}

    class _FakeManager:
        def add_state_listener(self, _cb: Any) -> Any:
            def _unsub() -> None:
                unsub_counts["state"] += 1

            return _unsub

        def add_node_listener(self, _cb: Any) -> Any:
            def _unsub() -> None:
                unsub_counts["node"] += 1

            return _unsub

    rt = SimpleNamespace(hass=None, esphome=_FakeManager())
    bridge = EspHomeHaBridge(rt)
    assert bridge.is_bridge_running is True

    coalesce_cancelled = {"close": 0, "remove": 0}
    sensor_for_remove = SimpleNamespace(
        unique_id="esphome:AA:sensor:a",
        entity_id="",
        hass=None,
        _cancel_coalesce=lambda: coalesce_cancelled.__setitem__("remove", coalesce_cancelled["remove"] + 1),
    )
    bridge._entities_by_node["node_rm"] = [sensor_for_remove]  # type: ignore[list-item]
    bridge._remove_mem_entities(None, "node_rm", ())
    assert coalesce_cancelled["remove"] == 1

    sensor_for_close = SimpleNamespace(
        unique_id="esphome:BB:sensor:b",
        _cancel_coalesce=lambda: coalesce_cancelled.__setitem__("close", coalesce_cancelled["close"] + 1),
    )
    bridge._entities_by_node["node_close"] = [sensor_for_close]  # type: ignore[list-item]

    bridge.close()
    assert bridge.is_bridge_running is False
    assert unsub_counts == {"state": 1, "node": 1}
    assert coalesce_cancelled["close"] == 1

    bridge.close()
    assert bridge.is_bridge_running is False
    assert unsub_counts == {"state": 1, "node": 1}
