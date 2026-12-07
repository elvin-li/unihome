"""Checks for the UniHome sidebar panel (frontend/) and brand assets."""
from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CC = ROOT / "custom_components" / "unihome"
FE = CC / "frontend"
BRAND = CC / "brand"
HERE = Path(__file__).resolve().parent

PANEL_FILES = ["unihome-panel.js", "i18n.js", "mdi-icons.js"]
LAZY_FILES = ["view-utils.js", "device-view.js", "ecosystems-view.js", "energy-view.js", "customizes-view.js", "migration-view.js",
              "root-view.js", "ai-view.js", "ai-i18n.js"]
# zh and en are inside i18n.js / ai-i18n.js; every other UI language is fetched when it is chosen (perf4)
LANG_FILES = [f"i18n-{c}.js" for c in ("de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant")]
AI_LANG_FILES = [f"ai-i18n-{c}.js" for c in ("de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant")]
WS_COMMANDS = {
    "unihome/devices", "unihome/status", "unihome/cloud_login_start", "unihome/cloud_login_poll", "unihome/cloud_oauth_submit",
    "unihome/cloud_xh_accounts", "unihome/cloud_logout", "unihome/cloud_import_xh",
    "unihome/root_detect", "unihome/root_attach", "unihome/root_plan", "unihome/root_execute", "unihome/settings_get",
    "unihome/settings_set", "unihome/logs", "unihome/subscribe", "unihome/path_set",
    "unihome/filters_get", "unihome/filters_preview", "unihome/filters_set", "unihome/spec_refresh", "unihome/display_set",
    "unihome/gateway_control", "unihome/central_ssh_probe", "unihome/central_ssh_save", "unihome/central_ssh_clear",
    "unihome/central_host_save", "unihome/central_host_clear",
    "unihome/ecosystems", "unihome/ecosystem_action", "unihome/esphome_action",
    "unihome/bridge_overview", "unihome/homekit_action", "unihome/expose_apply",
    "unihome/sgcc_status", "unihome/sgcc_save", "unihome/sgcc_sync",
    "unihome/csg_qr_start", "unihome/csg_qr_poll", "unihome/csg_sms_send", "unihome/csg_sms_login",
    "unihome/haier_probe", "unihome/haier_save",
    "unihome/customizes_get", "unihome/customizes_search", "unihome/customizes_set",
    "unihome/migration_scan", "unihome/migration_backups", "unihome/migration_backup",
    "unihome/migration_apply", "unihome/migration_restore", "unihome/migration_export",
    "unihome/migration_delete", "unihome/migration_import",
    # AI page (lane ai2) on the admin-only commands of websocket_ai.py
    "unihome/ai_status", "unihome/ai_settings_get", "unihome/ai_settings_set", "unihome/ai_detect",
    "unihome/ai_models", "unihome/ai_allow", "unihome/ai_plan", "unihome/ai_run", "unihome/ai_discard",
    "unihome/ai_audit", "unihome/ai_undo", "unihome/ai_stop", "unihome/ai_rules", "unihome/ai_rule_compile",
    "unihome/ai_rule_approve", "unihome/ai_rule_disable", "unihome/ai_rule_delete",
    "unihome/ai_voice_get", "unihome/ai_voice_set", "unihome/ai_voice_test", "unihome/ai_pipeline_create",  # R12 voice2
    "unihome/ai_voice_audit", "unihome/ai_voice_fix", "unihome/ai_shortcut_recipes",
    "unihome/xiaoai_status", "unihome/xiaoai_speakers", "unihome/xiaoai_settings_set", "unihome/xiaoai_speaker_set",
}


def _png_size(p: Path) -> tuple[int, int]:
    head = p.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def test_panel_under_250kb():
    # 150 KB before the 11 extra UI languages (R8 tha3) -> 220 KB -> 250 KB after Modern Web UI polish & fast-link i18n; served gzip-compressed (~71 KB)
    total = sum((FE / f).stat().st_size for f in PANEL_FILES)
    assert total < 250 * 1024, total


def test_first_load_stays_small():
    # perf4: the first screen needs the panel, zh + en strings and the icons; other languages and
    # the root wizard load when they are used. 254 KB raw / 77 KB gzip before, 148 KB / 47 KB after.
    import gzip

    raw = sum((FE / f).stat().st_size for f in PANEL_FILES)
    gz = sum(len(gzip.compress((FE / f).read_bytes(), 9)) for f in PANEL_FILES)
    assert raw < 160 * 1024, raw
    assert gz < 52 * 1024, gz


def test_every_other_ui_language_is_its_own_file_and_is_versioned():
    block = re.search(r"export const LANGS = \[(.*?)\];", (FE / "i18n.js").read_text(encoding="utf-8"), re.S).group(1)
    langs = set(re.findall(r'\["([A-Za-z-]+)", "', block))
    assert langs - {"zh", "en"} == {f[5:-3] for f in LANG_FILES}
    panel_py = (CC / "panel.py").read_text()
    for name in LANG_FILES + LAZY_FILES + AI_LANG_FILES:
        assert (FE / name).is_file(), name
        assert f'"{name}"' in panel_py, name           # part of the asset version hash


def test_no_build_step_plain_modules():
    src = (FE / "unihome-panel.js").read_text()
    imports = re.findall(r'^import .* from "([^"]+)";', src, re.M)
    assert imports and all(i.startswith("./") for i in imports)
    assert 'customElements.define("unihome-panel"' in src


def test_ws_commands_match_contract_and_demo():
    src = (FE / "unihome-panel.js").read_text()
    used = set(re.findall(r'"(unihome/[a-z_]+)"', src))
    assert used == WS_COMMANDS
    demo = (FE / "demo.html").read_text()
    handled = set(re.findall(r'"(unihome/[a-z_]+)":', demo))
    assert handled == WS_COMMANDS - {"unihome/subscribe"}
    assert 'msg.type !== "unihome/subscribe"' in demo


def test_only_theme_variables_for_colors_in_panel():
    css = re.search(r"const CSS = `(.*?)`;", (FE / "unihome-panel.js").read_text(), re.S).group(1)
    # every hex colour must be a fallback inside var(--x, #...) or a fixed toast/white
    for m in re.finditer(r"#[0-9a-fA-F]{3,6}\b", css):
        before = css[max(0, m.start() - 60):m.start()]
        assert "var(--" in before or m.group(0) in {"#fff", "#323232"}, m.group(0)


def test_no_private_lan_or_secrets_in_frontend():
    for p in FE.iterdir():
        if p.is_file():
            text = p.read_text(errors="ignore")
            assert "192.168.1." not in text, p
            assert not re.search(r"\b[0-9a-f]{32}\b", text), p  # no token-like hex


def test_brand_assets():
    assert _png_size(BRAND / "icon.png") == (256, 256)
    assert _png_size(BRAND / "icon@2x.png") == (512, 512)
    assert _png_size(BRAND / "logo.png") == (640, 200)
    svg = (BRAND / "icon.svg").read_text()
    assert "<text" not in svg  # no lettering (no "MI"-like mark)
    assert "#ff6700" not in svg.lower() and "#f60" not in svg.lower()  # not Mi orange


def test_device_icon_map_matches_panel_and_mdi_subset():
    data = json.loads((BRAND / "device_icons.json").read_text())
    mdi = (FE / "mdi-icons.js").read_text()
    names = set(re.findall(r'"([a-z0-9-]+)":"M', mdi))
    for group in ("type", "device_class", "transport"):
        for v in data[group].values():
            assert v.startswith("mdi:") and v[4:] in names, v
    for t in ("light", "switch", "climate", "cover", "sensor", "vacuum", "lock", "gateway", "other"):
        assert t in data["type"]
    for k in ("xiaomihub", "gateway_root", "central_mips", "miio_lan", "cloud_mqtt", "cloud_http", "ble"):
        assert k in data["transport"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_node_smoke():
    r = subprocess.run(
        ["node", "--import", str(HERE / "dom_shim.mjs"), str(HERE / "panel_smoke.mjs"), str(FE)],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert "panel smoke ok" in r.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("name", PANEL_FILES + LAZY_FILES + LANG_FILES + AI_LANG_FILES)
def test_js_syntax(name):
    r = subprocess.run(["node", "--check", str(FE / name)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert f'"{name}"' in (CC / "panel.py").read_text()


def test_central_ssh_card_redesign():
    src = (FE / "unihome-panel.js").read_text()
    css = re.search(r"const CSS = `(.*?)`;", src, re.S).group(1)
    assert ".mode-card" in css and ".form-grid" in css
    assert "@media (forced-colors:active)" in css
    assert "in oklab" in css and "in oklch" not in css
    card_src = re.search(r"_centralSshCard\(h\)\s*\{(.*?)\n  \}", src, re.S).group(1)
    assert 'class="mode-card"' in card_src
    assert 'class="form-grid"' in card_src
    assert 'data-bind="cssh.lan_port"' in card_src
    assert "undefined" not in card_src
    assert "lan_port: Number(c.lan_port || 18889)" in src
    # panel.py serves versioned path + unihome-panel.js keeps lazy fallback
    panel_py = (CC / "panel.py").read_text()
    assert "{PANEL_STATIC_URL}/{ver}/{PANEL_FILE}" in panel_py
    assert "/unihome_static/${name}-view.js" in src
