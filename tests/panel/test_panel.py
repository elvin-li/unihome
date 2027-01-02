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
LAZY_FILES = [
    "ai-i18n.js", "ai-view.js", "customizes-view.js", "device-drawer.js", "device-topology.js",
    "device-view-actions.js", "device-view-charts.js", "device-view-controls.js", "device-view-hero.js", "device-view-i18n.js",
    "device-view-logs.js", "device-view-prefs-actions.js", "device-view-prefs.js", "device-view.js", "ecosystem-wizard.js",
    "ecosystems-view-actions-curator.js", "ecosystems-view-actions-devices.js", "ecosystems-view-actions-media.js", "ecosystems-view-bridges.js", "ecosystems-view-cameras.js",
    "ecosystems-view-curator.js", "ecosystems-view-i18n-zh.js", "ecosystems-view-i18n.js", "ecosystems-view-protocols.js", "ecosystems-view-ui.js",
    "ecosystems-view.js", "energy-view.js", "migration-i18n.js", "migration-view.js", "root-sub-views.js",
    "root-view.js", "smartcore-modal.js", "smartcore-view.js", "spatial-view-canvas.js", "spatial-view.js", "unihome-spatial-card.js", "view-utils.js", "view-webrtc.js",
]
# zh and en are inside i18n.js / ai-i18n.js; every other UI language is fetched when it is chosen (perf4)
LANG_FILES = [f"i18n-{c}.js" for c in ("de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant")]
AI_LANG_FILES = [f"ai-i18n-{c}.js" for c in ("de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant")]
WS_COMMANDS = {
    "unihome/devices", "unihome/device_extended_detail", "unihome/status", "unihome/cloud_login_start", "unihome/cloud_login_poll", "unihome/cloud_oauth_submit",
    "unihome/cloud_xh_accounts", "unihome/cloud_logout", "unihome/cloud_import_xh",
    "unihome/root_detect", "unihome/root_attach", "unihome/root_plan", "unihome/root_execute", "unihome/settings_get",
    "unihome/settings_set", "unihome/logs", "unihome/log_level_set", "unihome/subscribe", "unihome/path_set", "unihome/device_home_set",
    "unihome/ha_entity_card_save", "unihome/ha_entity_card_delete",
    "unihome/light_group_save", "unihome/light_group_delete",
    "unihome/filters_get", "unihome/filters_preview", "unihome/filters_set", "unihome/spec_refresh", "unihome/display_set",
    "unihome/gateway_control", "unihome/central_ssh_probe", "unihome/central_ssh_save", "unihome/central_ssh_clear",
    "unihome/central_host_save", "unihome/central_host_clear",
    "unihome/ecosystems", "unihome/ecosystem_action", "unihome/esphome_action",
    "unihome/bridge_overview", "unihome/homekit_action", "unihome/expose_apply",
    "unihome/room_mapping_get", "unihome/room_mapping_set", "unihome/room_manage", "unihome/ecosystem_curate_plan",
    "unihome/ecosystem_curate_apply", "unihome/ecosystem_curate_rollback",
    "unihome/sgcc_status", "unihome/sgcc_save", "unihome/sgcc_sync", "unihome/sgcc_sms_send", "unihome/sgcc_sms_login",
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
    "unihome/ai_quick_setup", "unihome/ai_allow_safe",
    "unihome/ai_memory_list", "unihome/ai_memory_upsert", "unihome/ai_memory_delete",
    "unihome/ai_tasks_list", "unihome/ai_task_upsert", "unihome/ai_task_delete",
    "unihome/ai_ledger",
    "unihome/xiaoai_status", "unihome/xiaoai_speakers", "unihome/xiaoai_settings_set", "unihome/xiaoai_speaker_set",
    "unihome/smartcore_status", "unihome/smartcore_hap_action", "unihome/smartcore_matter_action", "unihome/smartcore_gemini_action",
    "unihome/migrate_switch_as_x", "unihome/router_wan_status", "unihome/router_wan_adopt",
    "unihome/system_optimizer_scan", "unihome/system_optimizer_apply", "unihome/system_optimizer_config",
    "unihome/proactive_diagnostics",
    "unihome/spatial_status", "unihome/spatial_map_save", "unihome/spatial_map_delete",
    "unihome/spatial_floorplan_upload", "unihome/spatial_radar_save", "unihome/spatial_radar_delete",
    "unihome/spatial_zone_save", "unihome/spatial_calibrate", "unihome/spatial_hw_sync",
    "unihome/spatial_import_rmm", "unihome/spatial_import_vacuum", "unihome/spatial_export_rmm", "unihome/spatial_history",
    "unihome/spatial_stream",
}



def _read_js_family(prefix: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(FE.glob(f"{prefix}*.js")))


def _png_size(p: Path) -> tuple[int, int]:
    head = p.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def test_panel_files_non_empty():
    for f in PANEL_FILES:
        assert (FE / f).stat().st_size > 0, f


def test_first_load_gzip_compressible():
    import gzip

    raw = sum((FE / f).stat().st_size for f in PANEL_FILES)
    gz = sum(len(gzip.compress((FE / f).read_bytes(), 9)) for f in PANEL_FILES)
    assert 0 < gz < raw, (gz, raw)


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
    # panel.py serves versioned path + unihome-panel.js keeps versioned fallback
    panel_py = (CC / "panel.py").read_text()
    assert "{PANEL_STATIC_URL}/{ver}/{PANEL_FILE}" in panel_py
    assert "/unihome_static/version.json" in src
    assert "/unihome_static/${nv}/${name}-view.js" in src
    assert "`/unihome_static/${name}-view.js" not in src



def test_kpi_tiles_and_camera_archive_shortcuts():
    panel_src = (FE / "unihome-panel.js").read_text(encoding="utf-8")
    mig_src = _read_js_family("migration-")
    root_src = _read_js_family("root-")
    dev_src = _read_js_family("device-view")
    utils_src = _read_js_family("view-")
    assert ".tile>:not(.ic){flex:1 1 0;min-inline-size:0}" in panel_src
    assert "white-space:normal;overflow-wrap:break-word" in panel_src
    assert ".mig-page .opt-kpis{grid-template-columns:repeat(4,minmax(0,1fr))" in mig_src
    assert "@container(max-width:760px){.mig-page .opt-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}}" in mig_src
    assert ".mig-page .opt-kpis .tile .n.opt-n-sm{" in mig_src
    assert 's.opt_alloc, esc, "opt-n-sm"' in mig_src
    assert "export function openCameraArchive(" in utils_src
    assert 'data-fn="set_open_cameras"' in root_src
    assert 'data-fn="go_cam_archive"' in dev_src


def test_per_camera_archive_ui_contracts():
    utils_src = _read_js_family("view-")
    eco_src = _read_js_family("ecosystems-view")
    dev_src = _read_js_family("device-view")
    for fn_name in (
        "safeClipUrl",
        "clipAuthSigExpMs",
        "isClipUrlFresh",
        "areClipUrlsFresh",
        "fmtClipBytes",
        "fmtClipTime",
        "fmtClipDuration",
        "fmtClipEventType",
        "arcDraftKey",
        "getClipCacheVersion",
        "bumpClipCacheVersion",
    ):
        assert f"export function {fn_name}(" in utils_src
    assert 's.startsWith("https://")' not in utils_src.split("export function safeClipUrl", 1)[1].split("}", 1)[0]
    assert "areClipUrlsFresh(" in utils_src and "isClipUrlFresh(" in utils_src
    assert "areClipUrlsFresh(" in dev_src and "isClipUrlFresh(" in dev_src
    assert "areClipUrlsFresh(" in eco_src and "isClipUrlFresh(" in eco_src
    assert ".cam-arc-row{" in eco_src
    assert 'role="tablist"' in eco_src
    assert 'eb("vid_arc_del_arm"' in eco_src
    assert 'data-fn="vid_open_cam_arc"' in eco_src
    assert "d.eco_rtc_eid" in eco_src and "panel._s.ecosystems" not in eco_src and "ecoRtcEid" not in eco_src
    assert "vid_arc_loaded_ver" in eco_src
    assert "_resolveArchiveCam" in dev_src and "_renderDeviceClipsCard" in dev_src
    assert 'data-fn="dev_clip_play"' in dev_src and 'data-mode="dev_arc_toggle"' in dev_src
    assert "archiveDid ?" in dev_src
    assert "xiaomi_p2p_webrtc" in dev_src
    assert "panel._s?.ecosystems" not in dev_src and "panel?._s?.ecosystems" not in dev_src


def test_thermometer_battery_tile_preserved_and_clickable():
    dev_src = _read_js_family("device-view")
    sec = dev_src.split("function renderTempHumiditySection(", 1)[1].split("const _STATELESS_CTL_PLATFORMS", 1)[0]
    assert "const usedEnts = new Set([tempEnt, humEnt].filter(Boolean));" in sec
    assert "new Set([tempEnt, humEnt, batEnt]" not in sec
    assert 'data-fn="more_info"' in sec
    assert 'data-eid="${esc(batEnt.entity_id)}"' in sec
    assert ': "–"' in sec


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_clip_auth_sig_freshness_helpers():
    script = f"""
import assert from "node:assert/strict";
import {{ clipAuthSigExpMs, isClipUrlFresh, areClipUrlsFresh }} from {json.dumps((FE / "view-utils.js").as_uri())};

const b64url = (obj) => Buffer.from(JSON.stringify(obj)).toString("base64url");
const mkUrl = (exp, ext = "jpg") =>
  `/api/unihome/video/clip/397000173/20261218_181309_abc123.${{ext}}?authSig=hdr.${{b64url({{ exp }})}}.sig`;
const nowSec = Math.floor(Date.now() / 1000);

const freshUrl = mkUrl(nowSec + 3600);
const nearExpUrl = mkUrl(nowSec + 30);
const expiredUrl = mkUrl(nowSec - 60);
const malformedUrl = "/api/unihome/video/clip/397000173/20261218_181309_abc123.jpg?authSig=not-a-jwt";
const unsignedUrl = "/api/unihome/video/clip/397000173/20261218_181309_abc123.jpg";

assert.equal(clipAuthSigExpMs(freshUrl), (nowSec + 3600) * 1000);
assert.equal(clipAuthSigExpMs(unsignedUrl), null);
assert.equal(clipAuthSigExpMs(malformedUrl), 0);

assert.equal(isClipUrlFresh(freshUrl), true);
assert.equal(isClipUrlFresh(nearExpUrl), false);
assert.equal(isClipUrlFresh(expiredUrl), false);
assert.equal(isClipUrlFresh(malformedUrl), false);
assert.equal(isClipUrlFresh(unsignedUrl), true);
assert.equal(isClipUrlFresh("javascript:alert(1)"), false);

assert.equal(areClipUrlsFresh(null), false);
assert.equal(areClipUrlsFresh([]), true);
assert.equal(areClipUrlsFresh([{{ url: mkUrl(nowSec + 3600, "mp4"), thumb_url: freshUrl }}]), true);
assert.equal(areClipUrlsFresh([
  {{ url: mkUrl(nowSec + 3600, "mp4"), thumb_url: freshUrl }},
  {{ url: mkUrl(nowSec + 3600, "mp4"), thumb_url: expiredUrl }},
]), false);
assert.equal(areClipUrlsFresh([{{ url: mkUrl(nowSec - 10, "mp4"), thumb_url: "" }}]), false);
console.log("freshness ok");
"""
    r = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert "freshness ok" in r.stdout


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_device_dialog_dual_layout_and_tab_bar():
    """Device dialog defaults to 600px centered frosted modal and toggles cleanly to 560px clear side drawer."""
    drawer_js = (FE / "device-drawer.js").read_text(encoding="utf-8")
    dev_js = (FE / "device-view.js").read_text(encoding="utf-8")
    assert "width:min(94vw,600px)" in drawer_js
    assert "width:min(560px,calc(100vw - 24px))" in drawer_js
    assert "backdrop-filter:none !important" in drawer_js
    assert '.dev-tabs [role="tab"]{position:relative;flex:1 1 auto;justify-content:center;' in dev_js

    script = """
import assert from "node:assert/strict";
import "./tests/panel/dom_shim.mjs";
const { UniHomePanel } = await import("./custom_components/unihome/frontend/unihome-panel.js");
const devMod = await import("./custom_components/unihome/frontend/device-view.js");

const p = new UniHomePanel();
assert.equal(p._dp.dl, "center");

const dev = {
  did: "xm.strip.1",
  name: "餐厅灯带",
  room: "餐厅",
  model: "yeelink.light.strip8",
  online: true,
  local: true,
  kind: "xiaomihub",
  path: "xiaomihub",
  p50_ms: 1.2,
  entities: [
    { key: "light", platform: "light", domain: "light", entity_id: "light.dining_strip", name: "照明", primary: true },
    { key: "mode", platform: "select", domain: "select", entity_id: "select.dining_mode", name: "模式", entity_category: "config" },
    { key: "rssi", platform: "sensor", domain: "sensor", entity_id: "sensor.dining_rssi", name: "信号", entity_category: "diagnostic" },
  ],
};
p._hass = {
  locale: { language: "zh-Hans" },
  states: {
    "light.dining_strip": { state: "off", attributes: { supported_color_modes: ["rgb", "color_temp"] } },
    "select.dining_mode": { state: "normal", attributes: { options: ["normal", "music"] } },
    "sensor.dining_rssi": { state: "-52", attributes: { unit_of_measurement: "dBm" } },
  },
};
p._s.devices = [dev];
p._s.devDid = dev.did;

const htmlCenter = devMod.renderDeviceDialog({
  dev,
  panel: p,
  icon: () => "<svg></svg>",
  sparkline: () => "",
  localityOf: () => "local",
  deviceType: () => "light",
  deviceIcon: () => "led-strip-variant",
  KIND_ICONS: {},
  lang: "zh-Hans",
  tab: "control",
  draft: {},
  busy: new Set(),
});
assert.ok(htmlCenter.includes('data-fn="prefs_dlg_layout"'));
assert.ok(htmlCenter.includes("切换为侧边弹出（主界面无毛玻璃）"));
assert.ok(htmlCenter.includes("设备控制"));
assert.ok(htmlCenter.includes("功能设置"));
assert.ok(htmlCenter.includes("状态与日志"));
assert.ok(htmlCenter.includes("设备设置"));

const classes = new Set(["centered-modal"]);
p._dlg = {
  classList: {
    toggle(c, on) { if (on) classes.add(c); else classes.delete(c); },
  },
};
const scrimClasses = new Set();
p._scrim = {
  classList: {
    toggle(c, on) { if (on) scrimClasses.add(c); else scrimClasses.delete(c); },
  },
};

await devMod.handleAction({ fn: "prefs_dlg_layout", el: {}, ds: {}, panel: p, WS: {} });
assert.equal(p._dp.dl, "side");
assert.equal(classes.has("side-drawer"), true);
assert.equal(classes.has("centered-modal"), false);
assert.equal(scrimClasses.has("side-mode"), true);

const prefsHtml = devMod.renderDevicePrefsDialog({ panel: p, icon: () => "<svg></svg>", lang: "zh-Hans" });
assert.ok(prefsHtml.includes("居中毛玻璃"));
assert.ok(prefsHtml.includes("侧边无毛玻璃"));

await devMod.handleAction({ fn: "prefs_dlg_layout", el: {}, ds: { val: "center" }, panel: p, WS: {} });
assert.equal(p._dp.dl, "center");
assert.equal(classes.has("centered-modal"), true);
assert.equal(classes.has("side-drawer"), false);
assert.equal(scrimClasses.has("side-mode"), false);
console.log("dual layout ok");
"""
    r = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert "dual layout ok" in r.stdout
