"""Regression tests for Swarm Round 5 (Waves 3 + 4) backend, PyO3, HA 2026.9+, frontend & packaging fixes."""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest
import voluptuous as vol

ROOT = pathlib.Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "custom_components" / "unihome" / "frontend"


def test_unihome_core_smarthome_rev_and_pybool_rejection() -> None:
    import re

    from custom_components.unihome.native import try_native_core

    core = try_native_core()
    assert core is not None
    cargo_toml = (ROOT / "rust" / "unihome_core" / "Cargo.toml").read_text(encoding="utf-8")
    m = re.search(r'smarthome-core\.git",\s*rev\s*=\s*"([0-9a-f]{12,40})"', cargo_toml)
    assert m is not None
    assert str(core.SMARTHOME_CORE_REV).startswith(m.group(1)[:12])

    if hasattr(core, "BleMeshEngine"):
        eng = core.BleMeshEngine()
        with pytest.raises((TypeError, ValueError)):
            eng.set_tracked_macs([True])

    if hasattr(core, "MeshRuntimeCore"):
        rt = core.MeshRuntimeCore()
        with pytest.raises((TypeError, ValueError)):
            rt.set_tracked_macs([False])

    if hasattr(core, "SpatialEngine"):
        sp = core.SpatialEngine()
        # Non-finite now_ts must raise ValueError rather than poisoning state
        for bad_ts in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="finite"):
                sp.set_radar_online("radar.test", True, bad_ts)


def test_speech_config_repr_redacts_api_keys() -> None:
    from unihome.ai.speech import SttConfig, TaskConfig, TtsConfig

    secret = "sk-super-secret-round5-key"
    img_secret = "sk-img-secret-round5-key"
    for cfg in (
        SttConfig(api_key=secret),
        TtsConfig(api_key=secret),
        TaskConfig(api_key=secret, image_api_key=img_secret),
    ):
        r = repr(cfg)
        assert secret not in r
        assert img_secret not in r
        assert "api_key" not in r or "***" in r or "REDACTED" in r.upper()


def test_hue_protocol_error_redacts_application_key() -> None:
    from unihome.platforms.hue.client import _redact_hue_secret

    raw = "/api/secretAppKey123456/lights/1"
    redacted = _redact_hue_secret(raw, "secretAppKey123456")
    assert "secretAppKey123456" not in redacted
    assert "/lights/1" in redacted


def test_daemon_http_api_rejects_simple_csrf_content_type() -> None:
    src = (ROOT / "unihome" / "daemon" / "http_api.py").read_text(encoding="utf-8")
    assert "application/json" in src
    assert "415" in src


def test_ws_spatial_history_admin_flag_parity() -> None:
    ws_init = (ROOT / "custom_components" / "unihome" / "ws" / "__init__.py").read_text(encoding="utf-8")
    ws_spatial = (ROOT / "custom_components" / "unihome" / "ws" / "spatial.py").read_text(encoding="utf-8")
    assert '"unihome/spatial_history"' in ws_init
    assert "require_admin=False" in ws_spatial


def test_spatial_fall_alert_and_camera_unrecorded_attributes() -> None:
    from homeassistant.components.binary_sensor import BinarySensorDeviceClass

    from custom_components.unihome.camera import UniHomeCamera
    from custom_components.unihome.spatial.entities import (
        UniHomeSpatialFallAlertSensor,
        UniHomeSpatialZoneCountSensor,
        UniHomeSpatialZoneOccupancySensor,
    )

    assert UniHomeSpatialFallAlertSensor._attr_device_class == BinarySensorDeviceClass.SAFETY
    assert "fall_status" in UniHomeSpatialFallAlertSensor._unrecorded_attributes
    assert "map_group" in UniHomeSpatialFallAlertSensor._unrecorded_attributes
    assert hasattr(UniHomeSpatialZoneOccupancySensor, "_unrecorded_attributes")
    assert hasattr(UniHomeSpatialZoneCountSensor, "_unrecorded_attributes")
    for attr in ("last_clip_time", "last_clip_type", "last_clip_media_source_id"):
        assert attr in UniHomeCamera._unrecorded_attributes


def test_rmm_reset_tracking_history_strict_bool_confirm() -> None:
    from custom_components.unihome.spatial.rmm_schemas import RMM_SERVICE_SCHEMAS

    schema = RMM_SERVICE_SCHEMAS["reset_tracking_history"]
    assert schema({"confirm": True}) == {"confirm": True}
    for bad in (False, 1, 0, "true", None):
        with pytest.raises(vol.Invalid):
            schema({"confirm": bad})


def test_manifest_has_no_homeassistant_key() -> None:
    import json

    for path in (
        ROOT / "custom_components" / "unihome" / "manifest.json",
    ):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert "homeassistant" not in data


def test_frontend_zero_css_has_and_safe_img_src_and_dotpill() -> None:
    for js in sorted(FRONTEND.glob("*.js")):
        text = js.read_text(encoding="utf-8")
        assert ":has(" not in text, f"Forbidden CSS :has( found in {js.name}"

    bridges = (FRONTEND / "ecosystems-view-bridges.js").read_text(encoding="utf-8")
    assert 'dotPill(esc(connected ? (isZh ? "WAN 已连通" : "WAN Connected") : (isZh ? "轮询中" : "Polling")), connected ? "ok" : "warn")' in bridges

    view_utils = FRONTEND / "view-utils.js"
    probe = (
        f"import {{ safeImgSrc }} from {view_utils.as_uri()!r};\n"
        "const cases = [\n"
        "  ['data:image/svg+xml;base64,PHN2Zz4=', ''],\n"
        "  ['data:image/svg+xml,%3Cscript%3Ealert(1)%3C/script%3E', ''],\n"
        "  ['/\\\\evil.example/x.png', ''],\n"
        "  ['https://example.com/a.png', 'https://example.com/a.png'],\n"
        "];\n"
        "for (const [inp, exp] of cases) {\n"
        "  const got = safeImgSrc(inp);\n"
        "  if (got !== exp) { console.error({ inp, exp, got }); process.exit(1); }\n"
        "}\n"
    )
    res = subprocess.run(
        ["node", "--input-type=module", "-e", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr or res.stdout


def test_release_zip_minifier_preserves_inline_tag_spacing() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_release_zip as brz

    assert "</span> <span>" in brz._minify_html_static("<span>a</span> <span>b</span>")
