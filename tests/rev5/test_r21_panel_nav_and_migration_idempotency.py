"""Regression tests for Release v0.1.27: panel nav tab hiding & migration idempotency."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "tests" / "ha" / "stubs"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome._util import stack_options  # noqa: E402
from custom_components.unihome.const import DEFAULT_OPTIONS, LIVE_KEYS, PANEL_HIDEABLE_TABS  # noqa: E402
from custom_components.unihome.migration import (  # noqa: E402
    async_apply_migration,
    async_scan_migration,
    list_backups,
)
from custom_components.unihome.core.settings import (  # noqa: E402
    SCHEMA,
    apply_flat,
    flat_options,
    hidden_tabs_from_options,
)
from custom_components.unihome.ws.migration import ws_migration_apply  # noqa: E402
from custom_components.unihome.ws.panel import ws_settings_set  # noqa: E402
from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from tests.ha.conftest import FakeConnection, harness, hass, light_info, spec_loader  # noqa: E402,F401
from unihome.cli.migrate_cmd import (  # noqa: E402
    classify_match_action,
    is_parked_backup_entity_id,
    next_parked_entity_id,
    offline_apply_migration,
    offline_scan,
    strip_migrated_backup_suffix,
)
from unihome.core.types import TransportKind  # noqa: E402

FE = ROOT / "custom_components" / "unihome" / "frontend"
SHIM = ROOT / "tests" / "panel" / "dom_shim.mjs"


def _run_node(script: str) -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "--import", str(SHIM), "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return proc.stdout


# ------------------------------------------------------------------ 1. Panel tab hiding (backend + frontend)


def test_panel_nav_options_live_key_and_roundtrip() -> None:
    assert "panel" in DEFAULT_OPTIONS
    assert DEFAULT_OPTIONS["panel"] == {"hidden_tabs": []}
    assert "panel" in LIVE_KEYS

    flat0 = flat_options({})
    assert flat0["hide_energy_tab"] is False
    assert flat0["hide_ecosystems_tab"] is False
    assert flat0["hide_migrate_tab"] is False
    assert flat0["hide_ai_tab"] is False
    assert hidden_tabs_from_options({}) == []

    updated = apply_flat({"hide_energy_tab": True, "hide_ai_tab": True}, {})
    assert updated["panel"] == {"hidden_tabs": ["energy", "ai"]}
    assert stack_options(updated) == stack_options({})

    flat1 = flat_options(updated)
    assert flat1["hide_energy_tab"] is True
    assert flat1["hide_ai_tab"] is True
    assert flat1["hide_ecosystems_tab"] is False
    assert flat1["hide_migrate_tab"] is False

    # Bogus or protected tab names in stored options are ignored cleanly
    assert hidden_tabs_from_options({"panel": {"hidden_tabs": ["devices", "advanced", "ai", "energy"]}}) == [
        "energy",
        "ai",
    ]
    assert set(PANEL_HIDEABLE_TABS) == {"energy", "ecosystems", "migrate", "ai"}
    schema_keys = {f["key"] for f in SCHEMA}
    assert {"hide_energy_tab", "hide_ecosystems_tab", "hide_migrate_tab", "hide_ai_tab"} <= schema_keys


async def test_status_and_ws_settings_set_return_hidden_tabs_without_reload(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    assert rt.status_payload()["hidden_tabs"] == []

    conn = FakeConnection()
    ws_settings_set(hass, conn, {"id": 1, "type": "unihome/settings_set", "options": {"hide_energy_tab": True}})
    assert 1 in conn.results and not conn.errors
    res = conn.results[1]
    assert res["hidden_tabs"] == ["energy"]
    assert res["options"]["hide_energy_tab"] is True
    assert rt.status_payload()["hidden_tabs"] == ["energy"]
    assert hass.config_entries.reloads == 0


def test_panel_frontend_hides_configured_tabs_keeps_core_tabs() -> None:
    fe_uri = FE.as_uri()
    _run_node(
        f"""
import assert from "node:assert/strict";
globalThis.document = {{
  createElement: () => ({{
    setAttribute() {{}},
    removeAttribute() {{}},
    querySelector: () => null,
    classList: {{ add() {{}}, remove() {{}} }},
    style: {{}},
    hidden: false,
    textContent: "",
    innerHTML: "",
  }}),
}};
const P = await import("{fe_uri}/unihome-panel.js");
const p = new P.UniHomePanel();
p.shadowRoot.replaceChildren = () => {{}};
p._paintDlg = () => {{}};
p._hass = {{
  locale: {{ language: "en" }},
  language: "en",
  states: {{}},
  connection: {{
    sendMessagePromise: async (m) => {{
      if (m.type === "unihome/settings_set") {{
        return {{ options: {{ hide_energy_tab: true }}, hidden_tabs: ["energy"] }};
      }}
      return {{}};
    }},
    subscribeMessage: async () => () => {{}},
  }},
}};
p._s.devices = [];
p._s.settings = {{ hide_energy_tab: false }};
p._s.status = {{ hidden_tabs: ["energy", "ai", "devices", "advanced"] }};
p._s.page = "energy";
p._ss(p._s.status);
assert.equal(p._s.page, "devices");
p._paint();
const html = p._mount.innerHTML;
assert.match(html, /data-p="devices"/);
assert.match(html, /data-p="advanced"/);
assert.match(html, /data-p="ecosystems"/);
assert.match(html, /data-p="migrate"/);
assert.doesNotMatch(html, /data-p="energy"/);
assert.doesNotMatch(html, /data-p="ai"/);

// Simulate saving from UI when currently on energy -> switches back to devices and updates nav
p._s.page = "energy";
p._s.draft = {{ hide_energy_tab: true }};
await p._act("set_save", {{ dataset: {{}} }});
assert.deepEqual(p._s.status.hidden_tabs, ["energy"]);
assert.equal(p._s.page, "devices");
p._paint();
assert.doesNotMatch(p._mount.innerHTML, /data-p="energy"/);
"""
    )


# ------------------------------------------------------------------ 2. Migration idempotency & suffix safety


def test_migrated_backup_suffix_helpers_never_stack() -> None:
    raw = "switch.linp_cn_2253925512_t2dsb2_on_p_3_1"
    once = f"{raw}_migrated_backup"
    twice = f"{once}_migrated_backup"
    thrice = f"{twice}_migrated_backup"

    assert is_parked_backup_entity_id(raw) is False
    assert is_parked_backup_entity_id(once) is True
    assert is_parked_backup_entity_id(twice) is True
    assert is_parked_backup_entity_id(thrice) is True
    assert is_parked_backup_entity_id(f"{once}_2") is True

    assert strip_migrated_backup_suffix(raw) == raw
    assert strip_migrated_backup_suffix(once) == raw
    assert strip_migrated_backup_suffix(twice) == raw
    assert strip_migrated_backup_suffix(thrice) == raw

    assert next_parked_entity_id(raw, {raw}) == once
    assert next_parked_entity_id(once, {once}) == f"{once}_2"
    assert next_parked_entity_id(thrice, {once}) == f"{once}_2"


async def test_live_three_click_rescan_and_apply_never_stacks_suffix(hass) -> None:
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    xh_entry = ConfigEntry(domain="xiaomi_home", title="Xiaomi Home", unique_id="xh_1")
    xh_entry.state = "loaded"
    hass.config_entries.entries[xh_entry.entry_id] = xh_entry

    uh_entry = ConfigEntry(domain="unihome", title="UniHome", unique_id="unihome")
    uh_entry.state = "loaded"
    hass.config_entries.entries[uh_entry.entry_id] = uh_entry

    d_xh = dev_reg.async_get_or_create(
        identifiers={("xiaomi_home", "u1_1001")},
        config_entry_id=xh_entry.entry_id,
        name="Study Lamp",
        model="yeelink.light.lamp1",
    )
    d_uh = dev_reg.async_get_or_create(
        identifiers={("unihome", "1001")},
        config_entry_id=uh_entry.entry_id,
        name="Desk Lamp",
        model="yeelink.light.lamp1",
    )

    e_xh = ent_reg.async_get_or_create(
        "light",
        "xiaomi_home",
        "xiaomi_home.light_1001_s_2",
        config_entry=xh_entry,
        suggested_object_id="study_lamp",
        device_id=d_xh.id,
    )
    e_uh = ent_reg.async_get_or_create(
        "light",
        "unihome",
        "1001_light_2",
        config_entry=uh_entry,
        suggested_object_id="1001_light_2",
        device_id=d_uh.id,
    )
    assert e_xh.entity_id == "light.study_lamp"
    assert e_uh.entity_id == "light.1001_light_2"

    # Click 1
    plan1 = await async_scan_migration(hass)
    assert plan1["counts"]["matched_entities"] == 1
    assert plan1["counts"]["already_migrated"] == 0
    res1 = await async_apply_migration(hass, plan1, backup=True)
    assert res1["applied"] is True
    assert len(list_backups(hass)) == 1

    # Click 2: re-scan then apply (simulates UI auto re-scan + second click)
    plan2 = await async_scan_migration(hass)
    assert plan2["counts"]["matched_entities"] == 0
    assert plan2["counts"]["already_migrated"] == 1
    res2 = await async_apply_migration(hass, plan2, backup=True)
    assert res2["applied"] is False
    assert len(list_backups(hass)) == 1

    # Click 3: re-scan then apply again
    plan3 = await async_scan_migration(hass)
    assert plan3["counts"]["matched_entities"] == 0
    assert plan3["counts"]["already_migrated"] == 1
    res3 = await async_apply_migration(hass, plan3, backup=True)
    assert res3["applied"] is False
    assert len(list_backups(hass)) == 1

    # Even if an old/corrupted match pointing at *_migrated_backup is fed to classify_match_action:
    action, _ = classify_match_action(
        {
            "source_entity_id": "light.study_lamp_migrated_backup",
            "target_entity_id": "light.study_lamp",
            "source_platform": "xiaomi_home",
            "source_unique_id": "xiaomi_home.light_1001_s_2",
            "target_unique_id": "1001_light_2",
        },
        ("light.study_lamp_migrated_backup", "user"),
        ("light.study_lamp", None),
        None,
        rename_entity_ids=True,
        disable_source_entities=True,
    )
    assert action == "already_migrated"

    uh_live = ent_reg.async_get("light.study_lamp")
    xh_parked = ent_reg.async_get("light.study_lamp_migrated_backup")
    assert uh_live is not None and uh_live.platform == "unihome" and uh_live.disabled_by is None
    assert xh_parked is not None and xh_parked.platform == "xiaomi_home" and xh_parked.disabled_by == "user"


async def test_already_corrupted_triple_suffix_entity_is_immune(hass) -> None:
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    miot_entry = ConfigEntry(domain="xiaomi_miot", title="Xiaomi Miot", unique_id="miot_1")
    miot_entry.state = "loaded"
    hass.config_entries.entries[miot_entry.entry_id] = miot_entry

    uh_entry = ConfigEntry(domain="unihome", title="UniHome", unique_id="unihome")
    uh_entry.state = "loaded"
    hass.config_entries.entries[uh_entry.entry_id] = uh_entry

    d_miot = dev_reg.async_get_or_create(
        identifiers={("xiaomi_miot", "2253925512")},
        config_entry_id=miot_entry.entry_id,
        name="Linp Switch",
        model="linp.switch.t2dsb2",
    )
    d_uh = dev_reg.async_get_or_create(
        identifiers={("unihome", "2253925512")},
        config_entry_id=uh_entry.entry_id,
        name="Linp Switch",
        model="linp.switch.t2dsb2",
    )

    triple_src = "linp_cn_2253925512_t2dsb2_on_p_3_1_migrated_backup_migrated_backup_migrated_backup"
    twice_tgt = "linp_cn_2253925512_t2dsb2_on_p_3_1_migrated_backup_migrated_backup"

    ent_reg.async_get_or_create(
        "switch",
        "xiaomi_miot",
        "2253925512-3-1",
        config_entry=miot_entry,
        suggested_object_id=triple_src,
        device_id=d_miot.id,
        disabled_by="user",
    )
    ent_reg.async_get_or_create(
        "switch",
        "unihome",
        "2253925512_switch_3_1",
        config_entry=uh_entry,
        suggested_object_id=twice_tgt,
        device_id=d_uh.id,
    )

    plan = await async_scan_migration(hass)
    assert plan["counts"]["matched_entities"] == 0
    assert plan["counts"]["already_migrated"] == 1
    assert plan["unmatched"] == []

    res = await async_apply_migration(hass, plan, backup=True)
    assert res["applied"] is False
    assert ent_reg.async_get(f"switch.{triple_src}_migrated_backup") is None
    assert ent_reg.async_get(f"switch.{triple_src}") is not None
    assert ent_reg.async_get(f"switch.{twice_tgt}") is not None


def test_offline_scan_and_apply_repeated_rounds_idempotent(tmp_path: Path) -> None:
    ha_dir = tmp_path / "ha_cfg"
    storage = ha_dir / ".storage"
    storage.mkdir(parents=True)
    (storage / "core.config_entries").write_text(
        json.dumps(
            {
                "data": {
                    "entries": [
                        {"entry_id": "ce_xh", "domain": "xiaomi_home", "title": "XH"},
                        {"entry_id": "ce_uh", "domain": "unihome", "title": "UH"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (storage / "core.device_registry").write_text(
        json.dumps(
            {
                "data": {
                    "devices": [
                        {
                            "id": "dev_xh",
                            "identifiers": [["xiaomi_home", "u1_1001"]],
                            "config_entries": ["ce_xh"],
                            "name": "Lamp",
                            "model": "yeelink.light.lamp1",
                        },
                        {
                            "id": "dev_uh",
                            "identifiers": [["unihome", "1001"]],
                            "config_entries": ["ce_uh"],
                            "name": "Lamp",
                            "model": "yeelink.light.lamp1",
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (storage / "core.entity_registry").write_text(
        json.dumps(
            {
                "data": {
                    "entities": [
                        {
                            "id": "reg_xh",
                            "entity_id": "light.study_lamp",
                            "platform": "xiaomi_home",
                            "unique_id": "xiaomi_home.light_1001_s_2",
                            "device_id": "dev_xh",
                            "config_entry_id": "ce_xh",
                        },
                        {
                            "id": "reg_uh",
                            "entity_id": "light.1001_light_2",
                            "platform": "unihome",
                            "unique_id": "1001_light_2",
                            "device_id": "dev_uh",
                            "config_entry_id": "ce_uh",
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    p1 = offline_scan(ha_dir)
    assert p1["counts"]["matched_entities"] == 1
    r1 = offline_apply_migration(ha_dir, p1, backup=True)
    assert r1["applied"] is True

    p2 = offline_scan(ha_dir)
    assert p2["counts"]["matched_entities"] == 0
    assert p2["counts"]["already_migrated"] == 1
    r2 = offline_apply_migration(ha_dir, p2, backup=True)
    assert r2["applied"] is False

    ent_doc = json.loads((storage / "core.entity_registry").read_text(encoding="utf-8"))
    eids = {e["platform"]: e["entity_id"] for e in ent_doc["data"]["entities"]}
    assert eids == {
        "unihome": "light.study_lamp",
        "xiaomi_home": "light.study_lamp_migrated_backup",
    }


async def test_ws_migration_apply_concurrent_double_click_returns_busy(hass, harness) -> None:
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    await harness.setup()

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_apply(*_args, **_kwargs):
        entered.set()
        await release.wait()
        return {"applied": False, "already_migrated": True}

    conn1 = FakeConnection()
    conn2 = FakeConnection()
    fake_plan = {
        "sources": ["xiaomi_home"],
        "matches": [],
        "source_entries": [],
        "target_entries": [],
        "cross_domain": [],
        "warnings": [],
    }
    with patch("custom_components.unihome.migration.async_apply_migration", side_effect=slow_apply):
        ws_migration_apply(hass, conn1, {"id": 1, "type": "unihome/migration_apply", "plan": fake_plan})
        await entered.wait()
        ws_migration_apply(hass, conn2, {"id": 2, "type": "unihome/migration_apply", "plan": fake_plan})
        await asyncio.gather(*conn2.tasks)
        assert 2 in conn2.errors
        assert conn2.errors[2][0] == "busy"
        release.set()
        await asyncio.gather(*conn1.tasks)
        assert 1 in conn1.results and not conn1.errors


def test_migration_view_disables_apply_after_migrated_and_confirms_delete() -> None:
    fe_uri = FE.as_uri()
    _run_node(
        f"""
import assert from "node:assert/strict";
const M = await import("{fe_uri}/migration-view.js");
const html = M.render({{
  lang: "zh",
  data: {{
    plan: {{
      sources: ["xiaomi_home"],
      counts: {{
        source_devices: 1,
        matched_devices: 1,
        matched_entities: 0,
        already_migrated: 1,
        cross_domain: 0,
        references_total: 0,
        references_preserved: 0,
        references_warn: 0,
      }},
      by_source: {{}},
      matches: [],
      cross_domain: [],
      references: [],
    }},
    backups: [{{ backup_id: "b1", valid: true, entity_count: 1, sha256: "abc" }}],
  }},
  busy: new Set(),
  icon: (n) => `<i data-i="${{n}}"></i>`,
}});
assert.match(html, /data-fn="apply" disabled/);
assert.match(html, /已完成接管/);

// Backup delete requires confirmation
let wsCalled = 0;
globalThis.window = {{ confirm: () => false }};
await M.handleAction({{
  fn: "delete",
  ds: {{ id: "b1" }},
  panel: {{
    _s: {{ migration: {{}} }},
    _busy: new Set(),
    _effLang: () => "zh",
    _ws: async () => {{ wsCalled += 1; return []; }},
    _render: () => {{}},
  }},
  WS: {{ MIGRATION_DELETE: "unihome/migration_delete" }},
}});
assert.equal(wsCalled, 0);
"""
    )
