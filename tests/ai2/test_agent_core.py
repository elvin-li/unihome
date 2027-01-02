"""Unit tests for clean-room lightweight AI agent primitives (agent_core + AiService wiring)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from unihome.ai.agent_core import (
    ActionLedger,
    HomeMemoryStore,
    HouseholdTaskEngine,
    VisionGateConfig,
    VisionMotionGate,
    analyze_luma_diff,
)
from unihome.ai.catalog import AiDevice, AiProp, build_catalog
from unihome.ai.service import AiService


def test_household_task_guard_asymmetric_hysteresis_and_device_slots() -> None:
    engine = HouseholdTaskEngine(ledger_capacity=64, echo_s=5.0, fight_s=120.0)
    engine.upsert_task(
        {
            "id": "night_cooling",
            "name": "Night Cooling",
            "enabled": True,
            "rules": [
                {
                    "id": "guard_home",
                    "role": "guard",
                    "entry_conditions": [
                        {"device": "presence", "prop": "home", "op": "eq", "value": True}
                    ],
                    "exit_conditions": [
                        {"device": "presence", "prop": "home", "op": "eq", "value": False}
                    ],
                    "actions": [],
                },
                {
                    "id": "ac_on",
                    "role": "trigger",
                    "entry_conditions": [
                        {"device": "temp", "prop": "temperature", "op": "ge", "value": 28.0}
                    ],
                    "exit_conditions": [
                        {"device": "temp", "prop": "temperature", "op": "le", "value": 25.0}
                    ],
                    "actions": [
                        {"device": "ac", "prop": "air_conditioner.on", "value": True}
                    ],
                    "cooldown_s": 10.0,
                    "max_per_hour": 6,
                },
            ],
        }
    )

    # Away -> guard blocks trigger even at 29C.
    assert (
        engine.evaluate(
            {("presence", "home"): False, ("temp", "temperature"): 29.0},
            trigger_event_id="ev1",
            now_s=100.0,
        )
        == []
    )
    assert engine.rule_phase("night_cooling", "guard_home") == "idle"

    # Home + 29C -> fires once.
    fired = engine.evaluate(
        {("presence", "home"): True, ("temp", "temperature"): 29.0},
        trigger_event_id="ev2",
        now_s=110.0,
    )
    assert len(fired) == 1
    assert fired[0]["trigger_event_id"] == "ev2"
    assert engine.rule_phase("night_cooling", "ac_on") == "active"

    # Hysteresis band (26.5C between 25 and 28): stays active, does not re-fire.
    assert (
        engine.evaluate(
            {("presence", "home"): True, ("temp", "temperature"): 26.5},
            trigger_event_id="ev3",
            now_s=130.0,
        )
        == []
    )
    assert engine.rule_phase("night_cooling", "ac_on") == "active"

    # Drops below exit threshold (24.5C): returns to idle.
    assert (
        engine.evaluate(
            {("presence", "home"): True, ("temp", "temperature"): 24.5},
            trigger_event_id="ev4",
            now_s=140.0,
        )
        == []
    )
    assert engine.rule_phase("night_cooling", "ac_on") == "idle"

    # Rises back above entry threshold -> fires again.
    fired2 = engine.evaluate(
        {("presence", "home"): True, ("temp", "temperature"): 28.5},
        trigger_event_id="ev5",
        now_s=160.0,
    )
    assert len(fired2) == 1

    # Per-device concurrency slot lease & expiry.
    assert engine.try_acquire_device_slot("ac", "task_a", now_s=10.0, lease_s=5.0)
    assert not engine.try_acquire_device_slot("ac", "task_b", now_s=12.0, lease_s=5.0)
    assert engine.try_acquire_device_slot("ac", "task_b", now_s=16.0, lease_s=5.0)
    assert engine.release_device_slot("ac", "task_b")


def test_action_ledger_echo_and_conflict_guard() -> None:
    ledger = ActionLedger(max_entries=16)
    ledger.record(
        task_id="t1",
        rule_id="r1",
        trigger_event_id="ev10",
        device="d1",
        target="light.on",
        value=True,
        source="rule:r1",
        ts_s=50.0,
        status="ok",
    )
    assert ledger.is_recent_echo("d1", "light.on", now_s=53.0, echo_s=5.0)
    assert not ledger.is_recent_echo("d1", "light.on", now_s=56.0, echo_s=5.0)
    assert ledger.conflict_rule("d1", "light.on", False, "r2", now_s=60.0, fight_s=120.0) == "r1"
    assert ledger.conflict_rule("d1", "light.on", True, "r2", now_s=60.0, fight_s=120.0) is None
    assert ledger.recent(1)[0]["trigger_event_id"] == "ev10"


def test_home_memory_store_cjk_scoring_decay_and_json_roundtrip() -> None:
    store = HomeMemoryStore(max_entries=16)
    store.upsert(
        kind="preference",
        scope="bedroom",
        text="晚上睡觉前卧室空调保持26度静音模式",
        tags=("sleep", "ac"),
        weight=1.2,
        now_ts=1_000_000.0,
    )
    store.upsert(
        kind="feedback",
        scope="living_room",
        text="客厅灯晚上太亮了，调到30%就好",
        tags=("light",),
        weight=1.0,
        now_ts=1_000_000.0,
    )
    store.upsert(
        kind="fact",
        scope="global",
        text="旧习惯：冬天开加湿器",
        weight=0.8,
        now_ts=100_000.0,
    )

    hits = store.query("卧室空调太热了", scope="bedroom", now_ts=1_000_500.0, top_k=2)
    assert hits and hits[0]["entry"]["scope"] == "bedroom"

    ctx = store.render_prompt_context(
        "客厅灯", scope="living_room", now_ts=1_000_500.0, top_k=2, max_chars=200
    )
    assert "[feedback:living_room]" in ctx

    loaded = HomeMemoryStore.from_json(store.to_json())
    assert len(loaded) == 3
    assert loaded.remove(hits[0]["entry"]["id"])
    assert len(loaded) == 2


def test_vision_motion_gate_and_smart_crop() -> None:
    cfg = VisionGateConfig(
        diff_threshold=20,
        min_changed_ratio=0.02,
        grid_cols=8,
        grid_rows=8,
        tile_ratio_threshold=0.1,
        pad_ratio=0.05,
        min_crop_fraction=0.25,
        cooldown_s=3.0,
    )
    gate = VisionMotionGate(cfg)
    w, h = 64, 64
    blank = bytes([10] * (w * h))

    d0 = gate.push_frame(blank, w, h, ts_s=1.0)
    assert not d0.triggered and d0.reason == "baseline"

    moved = bytearray(blank)
    for y in range(40, 56):
        for x in range(40, 56):
            moved[y * w + x] = 200
    d1 = gate.push_frame(moved, w, h, ts_s=2.0)
    assert d1.triggered and d1.reason == "motion"
    assert d1.crop is not None
    assert d1.crop.x >= 30 and d1.crop.y >= 30
    assert d1.crop.width >= 16 and d1.crop.height >= 16

    # Cooldown suppresses immediate subsequent motion.
    d2 = gate.push_frame(blank, w, h, ts_s=3.5)
    assert not d2.triggered and d2.reason == "cooldown"

    # After cooldown expires, triggers again.
    d3 = gate.push_frame(moved, w, h, ts_s=6.0)
    assert d3.triggered

    # Invalid size rejected cleanly.
    with pytest.raises(ValueError):
        analyze_luma_diff(b"\x00", b"\x00\x01", 2, 1, cfg)


async def test_ai_service_injects_home_memory_and_records_action_ledger() -> None:
    seen_messages: list[list[dict[str, str]]] = []

    class _FakeClient:
        async def chat_json(self, msgs: list[dict[str, str]]) -> dict[str, Any]:
            seen_messages.append(msgs)
            return {
                "actions": [{"device": "d1", "prop": "light.on", "value": True}],
                "reply": "已打开客厅灯",
                "reason": "user request",
            }

    @dataclass
    class _FakeExecRes:
        done: list[dict[str, Any]]
        skipped: list[dict[str, Any]]
        batch: Any = None

    class _FakeExecutor:
        async def run(self, steps, *, source: str, reason: str, cooldown: bool = True, confirm: bool = False):
            return _FakeExecRes(
                done=[
                    {"did": s.did, "name": s.name, "kind": s.kind, "target": s.target, "value": s.value}
                    for s in steps
                ],
                skipped=[],
            )

    cat = build_catalog(
        [
            AiDevice(
                did="d1",
                name="客厅灯",
                room="客厅",
                props=(AiProp(id="light.on", siid=2, piid=1, type="bool", readable=True, writable=True),),
            )
        ]
    )

    mem = HomeMemoryStore()
    mem.upsert(kind="preference", scope="living_room", text="客厅灯偏好柔和亮度30%", now_ts=1_000_000.0)
    ledger = ActionLedger()

    svc = AiService(
        client=lambda: _FakeClient(),
        catalog=lambda: cat,
        executor=_FakeExecutor(),  # type: ignore[arg-type]
        clock=lambda: 123.0,
        home_memory=mem,
        action_ledger=ledger,
    )
    svc.fast_enabled = False

    res = await svc.command(
        "帮我调一下客厅灯",
        lang="zh",
        source="assist",
        conversation_id="conv-1",
    )
    assert res["done"]
    assert seen_messages and "客厅灯偏好柔和亮度30%" in seen_messages[0][0]["content"]
    recent = ledger.recent(5)
    assert len(recent) == 1
    assert recent[0]["device"] == "d1"
    assert recent[0]["trigger_event_id"] == "conv-1"
