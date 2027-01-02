"""Phase 2A unit tests: zero-LLM memory capture, one-click safe allow, unified quick setup,
Guard+Trigger household tasks, and admin-only WS commands."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from custom_components.unihome.ai.control import AiManager
from custom_components.unihome.ws import ai as ws_ai
from unihome.ai.agent_core import extract_forget_command, extract_memory_command
from unihome.core.bus import EventBus
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue


def _light_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:light:0000A001:yeelink-lamp1:1",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:light:00007802:yeelink-lamp1:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:yeelink-lamp1:1",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        }
                    ],
                }
            ],
        }
    )


def _sensor_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:lumi-v1:1",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:0000780A:lumi-v1:1",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:temperature:00000020:lumi-v1:1",
                            "format": "float",
                            "access": ["read", "notify"],
                        }
                    ],
                }
            ],
        }
    )


def _lock_spec():
    return parse_spec(
        {
            "type": "urn:miot-spec-v2:device:lock:0000A038:lumi-lock:1",
            "services": [],
        }
    )


def _make_fake_env():
    bus = EventBus()
    specs = {
        "d_light": _light_spec(),
        "d_temp": _sensor_spec(),
        "d_lock": _lock_spec(),
        "d_fridge": _light_spec(),
    }
    devs = {
        "d_light": DeviceInfo(did="d_light", model="yeelink.light.lamp1", name="客厅灯"),
        "d_temp": DeviceInfo(did="d_temp", model="lumi.sensor_ht.v1", name="客厅温湿度"),
        "d_lock": DeviceInfo(did="d_lock", model="lumi.lock.v1", name="入户门锁"),
        "d_fridge": DeviceInfo(did="d_fridge", model="cuco.plug.v1", name="厨房冰箱插座"),
    }
    cached: dict[PropKey, PropValue] = {
        PropKey("d_light", 2, 1): PropValue(PropKey("d_light", 2, 1), False, code=0),
        PropKey("d_temp", 2, 1): PropValue(PropKey("d_temp", 2, 1), 22.0, code=0),
    }
    writes: list[PropValue] = []

    class _FakeHub:
        devices = devs

        def device(self, did: str):
            return devs.get(did)

        def spec_for(self, did: str):
            return specs.get(did)

        def cached(self, key: PropKey):
            return cached.get(key)

        def state(self, did: str):
            return {(k.siid, k.piid): v.value for k, v in cached.items() if k.did == did}

        async def set_props(self, did: str, values: dict[tuple[int, int], Any]):
            out = []
            for (siid, piid), val in values.items():
                pv = PropValue(PropKey(did, siid, piid), val, code=0)
                cached[pv.key] = pv
                writes.append(pv)
                out.append(pv)
            return out

    entry = SimpleNamespace(options={"ai": {"enabled": True, "actions_enabled": True}})

    class _FakeConfigEntries:
        def async_update_entry(self, ent, *, options=None, **_kw):
            if options is not None:
                ent.options = dict(options)

    gemini_saved: list[dict[str, Any]] = []

    class _FakeGemini:
        async def async_save_config(self, patch: dict[str, Any]):
            gemini_saved.append(dict(patch))
            return {"ok": True}

    class _FakeLoop:
        def call_later(self, _delay, _cb):
            return SimpleNamespace(cancel=lambda: None)

    hass = SimpleNamespace(
        config_entries=_FakeConfigEntries(),
        async_create_task=asyncio.create_task,
        loop=_FakeLoop(),
    )
    rt = SimpleNamespace(
        entry=entry,
        hub=_FakeHub(),
        bus=bus,
        language="zh",
        smartcore=SimpleNamespace(gemini=_FakeGemini()),
        _reg_lookups=lambda: (None, None),
        _reg_name_and_room=lambda _did, info, **_kw: (info.name, "客厅"),
        panel_push=lambda *_a, **_kw: None,
    )
    mgr = AiManager(hass, rt)  # type: ignore[arg-type]
    return mgr, entry, cached, writes, gemini_saved


def test_extract_memory_command_cn_and_en() -> None:
    assert extract_memory_command("记住：卧室空调晚上保持26度") == (
        "preference",
        "bedroom",
        "卧室空调晚上保持26度",
    )
    assert extract_memory_command("请记住客厅灯太亮了") == (
        "feedback",
        "living_room",
        "客厅灯太亮了",
    )
    assert extract_memory_command("remember: don't turn off study lamp") == (
        "feedback",
        "study",
        "don't turn off study lamp",
    )
    assert extract_memory_command("打开客厅灯") is None


def test_allow_safe_devices_excludes_risky_and_protected() -> None:
    mgr, _entry, _cached, _writes, _gem = _make_fake_env()
    res = mgr.allow_safe_devices()
    assert set(res["allowed"]) == {"d_light", "d_temp"}
    assert set(res["skipped_risky"]) == {"d_lock", "d_fridge"}


async def test_quick_setup_unifies_ai_safe_allow_and_gemini_sync() -> None:
    mgr, entry, _cached, _writes, gemini_saved = _make_fake_env()
    res = await mgr.quick_setup(
        enabled=True,
        base_url="https://generativelanguage.googleapis.com",
        api_key="test-key-123",
        model="gemini-2.5-flash",
        auto_allow_safe=True,
        steward=True,
        sync_gemini=True,
    )
    assert res["status"]["enabled"] is True
    assert set(res["safe_allow"]["allowed"]) == {"d_light", "d_temp"}
    assert res["gemini_synced"] is True
    assert gemini_saved and gemini_saved[-1]["model"] == "gemini-2.5-flash"
    assert entry.options["ai"]["steward"] is True


async def test_zero_llm_memory_command_and_persistence() -> None:
    mgr, entry, _cached, _writes, _gem = _make_fake_env()
    out = await mgr.command("记住：晚上书房灯别关太早", lang="zh", source="panel")
    assert out["fast"] is True
    assert out["memory_saved"]["scope"] == "study"
    assert len(mgr.memory_rows()) == 1
    assert len(entry.options["ai_memory"]) == 1

    eid = out["memory_saved"]["id"]
    assert mgr.delete_memory(eid) is True
    assert mgr.memory_rows() == []


async def test_household_task_guard_fires_on_prop_and_records_ledger() -> None:
    mgr, _entry, cached, writes, _gem = _make_fake_env()
    mgr.allow_safe_devices()
    mgr.upsert_task(
        {
            "id": "hot_light",
            "name": "高温提示灯",
            "enabled": True,
            "rules": [
                {
                    "id": "r_hot",
                    "role": "trigger",
                    "entry_conditions": [
                        {
                            "device": "d_temp",
                            "prop": "temperature-humidity-sensor.temperature",
                            "op": "ge",
                            "value": 28.0,
                        }
                    ],
                    "exit_conditions": [
                        {
                            "device": "d_temp",
                            "prop": "temperature-humidity-sensor.temperature",
                            "op": "le",
                            "value": 25.0,
                        }
                    ],
                    "actions": [{"device": "d_light", "prop": "light.on", "value": True}],
                }
            ],
        }
    )

    # Trigger property update above 28C -> fires task & writes d_light.
    pv_hot = PropValue(PropKey("d_temp", 2, 1), 29.0, code=0)
    cached[pv_hot.key] = pv_hot
    mgr._on_prop(pv_hot)
    if mgr._tasks:
        await asyncio.gather(*list(mgr._tasks))

    assert any(w.key == PropKey("d_light", 2, 1) and w.value is True for w in writes)
    ledger = mgr.ledger_rows(10)
    assert len(ledger) == 1
    assert ledger[0]["task_id"] == "hot_light"
    assert ledger[0]["trigger_event_id"] == "prop:d_temp:2.1"


def test_phase2a_ws_commands_registered() -> None:
    names = {fn.__name__ for fn in ws_ai.AI_COMMANDS}
    for expected in (
        "ws_ai_quick_setup",
        "ws_ai_allow_safe",
        "ws_ai_memory_list",
        "ws_ai_memory_upsert",
        "ws_ai_memory_delete",
        "ws_ai_tasks_list",
        "ws_ai_task_upsert",
        "ws_ai_task_delete",
        "ws_ai_ledger",
    ):
        assert expected in names


async def test_phase2c_dry_run_memory_fast_path() -> None:
    mgr, entry, _cached, _writes, _gem = _make_fake_env()
    out = await mgr.command("记住：客厅空调保持26度", dry_run=True, lang="zh", source="panel")
    assert out["fast"] is True
    assert out["memory_saved"]["scope"] == "living_room"
    assert len(entry.options["ai_memory"]) == 1


def test_phase2c_watched_scope_o1_gating_and_toggle() -> None:
    mgr, _entry, cached, _writes, _gem = _make_fake_env()
    assert mgr.task_engine.watched_scope() == (frozenset(), frozenset())

    task = {
        "id": "hot_light",
        "name": "高温提示灯",
        "enabled": True,
        "rules": [
            {
                "id": "r_hot",
                "role": "trigger",
                "entry_conditions": [
                    {
                        "device": "d_temp",
                        "prop": "temperature-humidity-sensor.temperature",
                        "op": "ge",
                        "value": 28.0,
                    }
                ],
                "actions": [{"device": "d_light", "prop": "light.on", "value": True}],
            }
        ],
    }
    mgr.upsert_task(task)
    dids, keys = mgr.task_engine.watched_scope()
    assert dids == frozenset({"d_temp"})
    assert keys == frozenset({("d_temp", "temperature-humidity-sensor.temperature")})

    pv_other = PropValue(PropKey("d_light", 2, 1), True, code=0)
    cached[pv_other.key] = pv_other
    mgr._on_prop(pv_other)
    assert mgr.ledger_rows(10) == []

    mgr.upsert_task({**task, "enabled": False})
    assert mgr.task_engine.watched_scope() == (frozenset(), frozenset())
    assert mgr.task_rows()[0]["enabled"] is False


async def test_phase2d_forget_fast_path_and_extract() -> None:
    assert extract_forget_command("忘记：客厅空调保持26度") == "客厅空调保持26度"
    assert extract_forget_command("forget: study lamp rule") == "study lamp rule"
    assert extract_forget_command("打开客厅灯") is None

    mgr, entry, _cached, _writes, _gem = _make_fake_env()
    await mgr.command("记住：卧室空调保持26度", dry_run=True, lang="zh", source="panel")
    assert len(mgr.memory_rows()) == 1

    out = await mgr.command("忘记：卧室空调", dry_run=True, lang="zh", source="panel")
    assert out["fast"] is True
    assert out["memory_deleted"] is not None
    assert out["memory_deleted"]["scope"] == "bedroom"
    assert mgr.memory_rows() == []
    assert entry.options["ai_memory"] == []

    miss = await mgr.command("忘记：根本不存在的条目xyz", dry_run=True, lang="zh", source="panel")
    assert miss["fast"] is True
    assert miss["memory_deleted"] is None


async def test_phase2d_ledger_anti_fight_and_anti_echo() -> None:
    mgr, _entry, cached, writes, _gem = _make_fake_env()
    mgr.allow_safe_devices()
    mgr.upsert_task(
        {
            "id": "hot_light",
            "name": "高温提示灯",
            "enabled": True,
            "rules": [
                {
                    "id": "r_hot",
                    "role": "trigger",
                    "entry_conditions": [
                        {
                            "device": "d_temp",
                            "prop": "temperature-humidity-sensor.temperature",
                            "op": "ge",
                            "value": 28.0,
                        }
                    ],
                    "actions": [{"device": "d_light", "prop": "light.on", "value": True}],
                }
            ],
        }
    )

    # Simulate a recent manual/panel action on d_light.light.on recorded via _on_audit.
    mgr._on_audit(
        {
            "source": "panel",
            "did": "d_light",
            "target": "light.on",
            "after": False,
            "ok": True,
        }
    )
    pv_hot = PropValue(PropKey("d_temp", 2, 1), 29.5, code=0)
    cached[pv_hot.key] = pv_hot
    mgr._on_prop(pv_hot)
    if mgr._tasks:
        await asyncio.gather(*list(mgr._tasks))
    # Anti-fight suppresses task write within fight_s of manual action.
    assert writes == []

    # Self-echo suppression: if d_temp itself was just written in the ledger, skip re-eval.
    mgr.action_ledger.record(
        task_id="t_echo",
        rule_id="r_echo",
        trigger_event_id="ev_echo",
        device="d_temp",
        target="temperature-humidity-sensor.temperature",
        value=30.0,
        source="task:t_echo",
        status="ok",
    )
    pv_echo = PropValue(PropKey("d_temp", 2, 1), 30.0, code=0)
    cached[pv_echo.key] = pv_echo
    mgr._on_prop(pv_echo)
    if mgr._tasks:
        await asyncio.gather(*list(mgr._tasks))
    assert writes == []


def test_phase2d_apply_options_hot_reloads_memory_and_tasks() -> None:
    mgr, entry, _cached, _writes, _gem = _make_fake_env()
    # Touch lazy properties so they are materialized.
    assert mgr.memory_rows() == []
    assert mgr.task_rows() == []

    entry.options = {
        **entry.options,
        "ai_memory": [
            {
                "id": "m_ext",
                "kind": "preference",
                "scope": "bedroom",
                "text": "卧室灯保持柔和",
            }
        ],
        "ai_tasks": [
            {
                "id": "t_ext",
                "name": "外部同步任务",
                "enabled": True,
                "rules": [
                    {
                        "id": "r1",
                        "role": "trigger",
                        "entry_conditions": [
                            {
                                "device": "d_temp",
                                "prop": "temperature-humidity-sensor.temperature",
                                "op": "ge",
                                "value": 30.0,
                            }
                        ],
                        "actions": [{"device": "d_light", "prop": "light.on", "value": True}],
                    }
                ],
            }
        ],
    }
    mgr.apply_options()
    assert [m["id"] for m in mgr.memory_rows()] == ["m_ext"]
    assert [t["id"] for t in mgr.task_rows()] == ["t_ext"]


async def test_phase2d_vision_gate_on_demand_and_ws_registered() -> None:
    names = {fn.__name__ for fn in ws_ai.AI_COMMANDS}
    assert "ws_ai_vision_gate" in names

    mgr, _entry, _cached, _writes, _gem = _make_fake_env()
    assert mgr.vision_gate_status() == {"cameras": [], "count": 0}

    w, h = 16, 12
    dark = bytes([10] * (w * h))
    bright = bytes([240] * (w * h))

    first = await mgr.vision_gate_check("camera.door", luma=dark, width=w, height=h, ts_s=100.0)
    assert first["camera_id"] == "camera.door"
    assert first["triggered"] is False

    moved = await mgr.vision_gate_check("camera.door", luma=bright, width=w, height=h, ts_s=105.0)
    assert moved["camera_id"] == "camera.door"
    assert moved["triggered"] is True
    assert moved["crop"] is not None
    assert mgr.vision_gate_status() == {"cameras": ["camera.door"], "count": 1}

    assert mgr.vision_gate_reset("camera.door") == {"cameras": [], "count": 0}

