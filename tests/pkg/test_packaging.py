"""Release packaging: versions agree, HACS files are valid, the zip is installable."""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "custom_components" / "unihome" / "manifest.json"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def build():
    return _load("build_release_zip")


def test_versions_agree():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(rf'^version = "{re.escape(manifest["version"])}"$', pyproject, re.M)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{manifest['version']}]" in changelog


def test_manifest_has_what_hassfest_and_hacs_need():
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for key in ("domain", "name", "codeowners", "documentation", "issue_tracker",
                "iot_class", "version", "config_flow", "integration_type"):
        assert key in m, key
    keys = list(m)
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])  # hassfest wants sorted keys after domain, name
    assert m["codeowners"] and all(c.startswith("@") for c in m["codeowners"])


def test_hacs_json():
    h = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert h["name"] == "UniHome — Local Multi-Ecosystem Smart Home"
    assert h["zip_release"] is True and h["filename"] == "unihome.zip"
    assert re.fullmatch(r"\d{4}\.\d+\.\d+", h["homeassistant"])
    assert (ROOT / "info.md").is_file()
    brand = ROOT / "custom_components" / "unihome" / "brand"
    assert (brand / "icon.png").is_file() and (brand / "logo.png").is_file()


def test_zip_layout_and_stamped_manifest(build, tmp_path):
    version = build.manifest_version()
    out = build.build(f"v{version}", tmp_path / "unihome.zip")
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert "manifest.json" in names and "__init__.py" in names
        assert "_lib/unihome/__init__.py" in names
        assert "_lib/unihome/transports/cloud/account.py" in names
        assert "_lib/unihome/core/customizes/data/miot_customizes.json.gz" in names
        assert "_lib/unihome/core/customizes/data/miio2miot.json.gz" in names
        assert "_lib/unihome/core/customizes/data/spec_patches.json.gz" in names
        assert "_lib/unihome/core/customizes/data/miot_customizes.json" not in names
        assert not any(n.startswith("_lib/unihome/daemon/") for n in names)
        assert "_lib/unihome/cli/main.py" not in names and "_lib/unihome/cli/__main__.py" not in names
        assert "_lib/unihome/cli/migrate_cmd.py" in names
        assert not any(n.startswith(("custom_components", "/")) for n in names)
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
        stamped = json.loads(z.read("manifest.json"))
    assert out.stat().st_size < 1_650_000, f"compressed zip unexpectedly large: {out.stat().st_size}"
    assert stamped["requirements"] == ["cryptography>=41", "aiohttp>=3.9"]
    # the repository manifest stays unchanged
    assert json.loads(MANIFEST.read_text(encoding="utf-8"))["requirements"] == []


def test_unpacked_zip_resolves_vendored_unihome(build, tmp_path):
    import shutil
    import subprocess

    version = build.manifest_version()
    out = build.build(f"v{version}", tmp_path / "unihome.zip")
    integ = tmp_path / "ha_config" / "custom_components" / "unihome"
    integ.mkdir(parents=True)
    with zipfile.ZipFile(out) as z:
        z.extractall(integ)
    code = (
        "import importlib.util; "
        f"spec = importlib.util.spec_from_file_location('_bootstrap', {str(integ / '_bootstrap.py')!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert mod.ensure_core_importable(); "
        "import unihome; from unihome.transports.cloud.account import new_client_id; "
        "from unihome.core.customizes import catalog, miio2miot, spec_patch, store; "
        f"assert unihome.__file__.startswith({str(integ / '_lib')!r}); "
        "assert new_client_id(); "
        "assert 'yl_bath_heater' in (store.load_customizes().model_options('yeelink.bhf_light.v13').get('exclude_miot_services') or ()); "
        "assert miio2miot.for_model('zhimi.fan.v3') is not None; "
        "assert spec_patch.load_patches().patches; "
        "assert len(catalog.load_market_index()[0]) > 10000"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    if shutil.which("node") is not None:
        fe = integ / "frontend"
        for js in sorted(fe.glob("*.js")):
            chk = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True, timeout=30)
            assert chk.returncode == 0, f"{js.name}: {chk.stderr}"
        # panel_smoke.mjs validates demo.html wiring too; copy repo demo.html into tmp unpacked dir only
        shutil.copy2(ROOT / "custom_components" / "unihome" / "frontend" / "demo.html", fe / "demo.html")
        smoke = subprocess.run(
            [
                "node",
                "--import",
                str(ROOT / "tests" / "panel" / "dom_shim.mjs"),
                str(ROOT / "tests" / "panel" / "panel_smoke.mjs"),
                str(fe),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert smoke.returncode == 0, smoke.stderr + smoke.stdout
        assert "panel smoke ok" in smoke.stdout


def test_unpacked_zip_overrides_stale_site_packages_unihome(build, tmp_path):
    """Regression for v0.1.15 upgrade crash: an older pip-installed ``unihome`` (without
    ``unihome.core.codes``) already imported or ahead on ``sys.path`` must not shadow ``_lib``."""
    import subprocess

    version = build.manifest_version()
    out = build.build(f"v{version}", tmp_path / "unihome.zip")
    integ = tmp_path / "ha_config" / "custom_components" / "unihome"
    integ.mkdir(parents=True)
    with zipfile.ZipFile(out) as z:
        z.extractall(integ)

    stale_site = tmp_path / "stale_deps"
    (stale_site / "unihome" / "core").mkdir(parents=True)
    (stale_site / "unihome" / "__init__.py").write_text("# stale 0.1.0\n", encoding="utf-8")
    (stale_site / "unihome" / "core" / "__init__.py").write_text("# no codes.py\n", encoding="utf-8")

    code = (
        "import importlib.util, sys; "
        f"sys.path.insert(0, {str(stale_site)!r}); "
        "import unihome, unihome.core; "
        f"spec = importlib.util.spec_from_file_location('_bootstrap', {str(integ / '_bootstrap.py')!r}); "
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
        "assert mod.ensure_core_importable(); "
        "from unihome.core.codes import CLOUD_REGIONS; "
        "import unihome as uh2; "
        f"assert uh2.__file__.startswith({str(integ / '_lib')!r}), uh2.__file__; "
        "assert 'cn' in CLOUD_REGIONS"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_source_copy_without_lib_imports_config_flow_cleanly(tmp_path):
    """Regression: installing Source code (zip) without _lib still loads config_flow and aborts with core_missing."""
    import shutil
    import subprocess

    ha_root = tmp_path / "ha_cfg"
    integ = ha_root / "custom_components" / "unihome"
    shutil.copytree(ROOT / "custom_components" / "unihome", integ)
    ha_stub_root = ROOT / "tests" / "ha" / "stubs"
    code = f"""
import importlib.abc, sys
_orig_finders = list(sys.meta_path)
class _OnlyNonUnihome(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "unihome" or fullname.startswith("unihome."):
            return None
        for f in _orig_finders:
            fn = getattr(f, "find_spec", None)
            if fn is not None:
                spec = fn(fullname, path, target)
                if spec is not None:
                    return spec
        return None
sys.meta_path[:] = [_OnlyNonUnihome()]
sys.path = [{str(ha_root)!r}, {str(ha_stub_root)!r}] + [
    p for p in sys.path if "unihome" not in p or "site-packages" in p
]
import custom_components.unihome as uh
import custom_components.unihome.config_flow as cf
assert uh.DOMAIN == "unihome"
assert cf.UniHomeConfigFlow
assert not cf.ensure_core_importable()
"""
    proc = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_zip_is_reproducible(build, tmp_path):
    tag = f"v{build.manifest_version()}"
    a = build.build(tag, tmp_path / "a.zip").read_bytes()
    b = build.build(tag, tmp_path / "b.zip").read_bytes()
    assert a == b


def test_tag_must_match_manifest(build, tmp_path):
    with pytest.raises(SystemExit):
        build.build("v9.9.9", tmp_path / "x.zip")


def test_changelog_section():
    sec = _load("changelog_section")
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    body012 = sec.section("0.1.2", text)
    assert "xiaomi_home" in body012 and "client_id" in body012
    body011 = sec.section("0.1.1", text)
    assert "Receive Maximum" in body011 and "_lib/unihome/" in body011
    body = sec.section("0.1.0", text)
    assert body.startswith("First public version.")
    assert "## [" not in body
    with pytest.raises(SystemExit):
        sec.section("9.9.9", text)
