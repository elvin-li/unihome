"""Regression tests for UniHome v0.2.7: shared EntityDesc templates, idle trims, v2 catalogs, and locale packing."""
from __future__ import annotations

import gzip
import importlib.util
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import MappingProxyType

import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from custom_components.unihome.entity import EntityManager, _EMPTY_MAP  # noqa: E402
from tests.ha.conftest import LIGHT_URN, harness, hass, light_info, spec_loader  # noqa: E402, F401
from unihome.core import spec_i18n  # noqa: E402
from unihome.core.customizes import product_names  # noqa: E402
from unihome.core.entities import EntityDesc, Platform, PropRef, build_entities  # noqa: E402
from unihome.core.spec import parse_spec  # noqa: E402
from unihome.core.types import DeviceInfo, TransportKind  # noqa: E402
from unihome.transports.gateway_root.converters import catalog as xg3_catalog  # noqa: E402


def _build_release_mod():
    spec = importlib.util.spec_from_file_location("build_release_zip", _ROOT / "scripts" / "build_release_zip.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_release_zip"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_spec_i18n_localize_copy_on_write() -> None:
    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:switch:0000A003:lumi-v1:1",
            "description": "Switch",
            "services": [
                {
                    "iid": 2,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:lumi-v1:1",
                    "description": "Switch",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:on:00000006:lumi-v1:1",
                            "description": "Switch Status",
                            "format": "bool",
                            "access": ["read", "write", "notify"],
                        },
                        {
                            "iid": 2,
                            "type": "urn:miot-spec-v2:property:mode:00000008:lumi-v1:1",
                            "description": "Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [{"value": 0, "description": "Fast"}],
                        },
                    ],
                }
            ],
        }
    )
    opts_unchanged = {"entity_category": "config"}
    d_unchanged = EntityDesc(
        platform=Platform.SWITCH,
        key="custom_fixed",
        name="Custom Fixed Name",
        siid=2,
        props={"on": PropRef(2, 1)},
        options=opts_unchanged,
    )
    opts_name_only = {"entity_category": "diagnostic"}
    d_name_only = EntityDesc(
        platform=Platform.SWITCH,
        key="switch_2_1",
        name="Switch Switch Status",
        siid=2,
        props={"on": PropRef(2, 1)},
        options=opts_name_only,
    )
    opts_labels = {"original": 1}
    d_labels = EntityDesc(
        platform=Platform.SELECT,
        key="select_2_2",
        name="Mode",
        siid=2,
        props={"value": PropRef(2, 2)},
        options=opts_labels,
    )
    tr = {"s:2": "开关", "p:2:1": "状态", "p:2:2": "模式", "v:2:2:0": "快速"}
    out = spec_i18n.localize(spec, [d_unchanged, d_name_only, d_labels], tr, lang="zh")

    # Unchanged name + no value_labels -> zero copy
    assert out[0] is d_unchanged
    # Name-only change -> clones desc, shares original options dict
    assert out[1] is not d_name_only
    assert out[1].options is opts_name_only
    # Value labels present -> copy-on-write options dict without mutating input
    assert out[2] is not d_labels
    assert out[2].options is not opts_labels
    assert out[2].options["value_labels"] == {0: "快速"}
    assert "value_labels" not in opts_labels


@pytest.mark.asyncio
async def test_entity_manager_shares_frozen_descs_and_isolates_per_device_overrides(hass, harness) -> None:
    d1 = DeviceInfo(
        did="did_1",
        model="fake.switch.2ch",
        name="Living Switch",
        urn="urn:miot-spec-v2:device:switch:0000A003:fake-v1:1",
        extra={"split_names": {2: "Left Button", 3: "Right Button"}},
    )
    d2 = DeviceInfo(
        did="did_2",
        model="fake.switch.2ch",
        name="Bedroom Switch",
        urn="urn:miot-spec-v2:device:switch:0000A003:fake-v1:1",
    )
    d3 = DeviceInfo(
        did="did_3",
        model="fake.switch.2ch",
        name="Study Switch",
        urn="urn:miot-spec-v2:device:switch:0000A003:fake-v1:1",
    )
    spec_doc = {
        "type": "urn:miot-spec-v2:device:switch:0000A003:fake-v1:1",
        "description": "Two-Gang Switch",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:fake-v1:1",
                "description": "Left Switch",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:fake-v1:1",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:switch:0000780C:fake-v1:1",
                "description": "Right Switch",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:fake-v1:1",
                        "description": "Switch Status",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            },
        ],
    }
    spec = parse_spec(spec_doc)
    harness.spec_loader.add(spec_doc, model="fake.switch.2ch")
    harness.probe_open.add(("127.0.0.1", 1883))
    harness.add(TransportKind.XIAOMIHUB, [d1, d2, d3])
    entry = await harness.setup()
    await hass.async_block_till_done()
    rt = entry.runtime_data
    mgr: EntityManager = rt.manager

    descs1 = mgr.descs["did_1"]
    descs2 = mgr.descs["did_2"]
    descs3 = mgr.descs["did_3"]
    assert len(descs2) == len(descs3) >= 2
    # Sibling devices without overrides share exact frozen EntityDesc & MappingProxyType objects.
    assert descs2[0] is descs3[0]
    assert descs2[0].props is descs3[0].props
    assert descs2[0].actions is _EMPTY_MAP
    assert descs2[0].events is _EMPTY_MAP
    assert isinstance(descs2[0].props, MappingProxyType)
    assert build_entities(spec, d2.model) is not None

    # Split-name device overrides copy-on-write without mutating sibling cached descriptions.
    names1 = [d.name for d in descs1]
    assert "Left Button" in names1 and "Right Button" in names1
    assert all(d.name not in ("Left Button", "Right Button") for d in descs2)

    # Panel row templates share the exact immutable tuple across sibling devices.
    rows2 = mgr.entity_rows("did_2")
    rows3 = mgr.entity_rows("did_3")
    assert mgr._row_tpl_cache["did_2"][3] is mgr._row_tpl_cache["did_3"][3]
    assert rows2[0]["entity_id"] != rows3[0]["entity_id"] or rows2[0] is not rows3[0]


@pytest.mark.asyncio
async def test_trim_memory_evicts_idle_row_tpl_and_model_desc_caches(hass, harness) -> None:
    d1 = light_info(did="did_a")
    harness.probe_open.add(("127.0.0.1", 1883))
    harness.add(TransportKind.XIAOMIHUB, [d1])
    entry = await harness.setup()
    await hass.async_block_till_done()
    rt = entry.runtime_data
    mgr: EntityManager = rt.manager

    assert mgr._model_desc_cache
    mgr.entity_rows("did_a")
    assert "did_a" in mgr._row_tpl_cache
    assert mgr._shared_row_tpls

    # While a panel subscriber is active, row template caches are preserved; model desc cache trims.
    rt._panel_subs.append(lambda _msg: None)
    rt._trim_memory()
    await hass.async_block_till_done()
    assert not mgr._model_desc_cache
    assert "did_a" in mgr._row_tpl_cache

    # When no panel subscriber is active, idle row template caches are released too.
    rt._panel_subs.clear()
    rt._trim_memory()
    await hass.async_block_till_done()
    assert not mgr._row_tpl_cache
    assert not mgr._shared_row_tpls


def test_xg3_catalog_v2_pools_conv_objects_and_supports_v1_dict() -> None:
    c = xg3_catalog.load()
    all_convs = [conv for prof in c.profiles for conv in prof.spec]
    unique_ids = {id(conv) for conv in all_convs}
    assert len(all_convs) > len(unique_ids) + 100
    assert any(conv.params is xg3_catalog._EMPTY_MAP for conv in all_convs)

    # Verify v1 backward-compatibility in Catalog constructor.
    legacy = xg3_catalog.Catalog(
        {
            "meta": {"source": "test"},
            "devices": [
                {
                    "section": "zigbee_lumi",
                    "models": [{"model": "legacy.plug.v1", "kind": "zigbee", "brand": "Test", "name": "Plug", "market": None, "alias": []}],
                    "spec": [{"conv": "BoolConv", "attr": "plug", "domain": "switch", "mi": "2.p.1"}],
                }
            ],
        }
    )
    hit = legacy.lookup("legacy.plug.v1")
    assert hit is not None and hit[0].spec[0].attr == "plug"


def test_product_names_v2_grouped_and_v1_flat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    zh_shipped, en_shipped = product_names.load_product_names()
    assert zh_shipped["zhonghong.vrf.indoor"] == "中弘中央空调内机"
    assert en_shipped["xiaomi.switch.pro1"] == "Xiaomi Smart Wall Switch Pro (1 Gang)"

    flat_file = tmp_path / "product_names.json.gz"
    flat_file.write_bytes(gzip.compress(json.dumps({"zh": {"demo.dev.v1": "演示设备"}, "en": {"demo.dev.v1": "Demo Device"}}).encode("utf-8")))
    monkeypatch.setattr(product_names, "PRODUCT_NAMES_FILE", flat_file)
    product_names.clear_product_names_cache()
    try:
        zh_flat, en_flat = product_names.load_product_names()
        assert zh_flat["demo.dev.v1"] == "演示设备"
        assert en_flat["demo.dev.v1"] == "Demo Device"
    finally:
        product_names.clear_product_names_cache()


def test_packed_locale_modules_and_svg_minify_work_in_unpacked_zip(tmp_path: Path) -> None:
    b = _build_release_mod()
    version = b.manifest_version()
    out = b.build(f"v{version}", tmp_path / "unihome.zip")
    integ = tmp_path / "ha_config" / "custom_components" / "unihome"
    integ.mkdir(parents=True)
    with zipfile.ZipFile(out) as z:
        z.extractall(integ)
        svg = z.read("brand/icon.svg").decode("utf-8")
        assert "\n" not in svg.strip()
        assert "<svg" in svg
        de_js = z.read("frontend/i18n-de.js").decode("utf-8")
        ai_de_js = z.read("frontend/ai-i18n-de.js").decode("utf-8")
        assert de_js.startswith("export default[")
        assert ai_de_js.startswith("export default[")

    if shutil.which("node") is not None:
        fe = integ / "frontend"
        shutil.copy2(_ROOT / "custom_components" / "unihome" / "frontend" / "demo.html", fe / "demo.html")
        # Run all 13 UI & AI locale checks against unpacked positional-array bundles.
        js_check = (
            "import assert from 'node:assert/strict';"
            "import {pathToFileURL} from 'node:url';"
            f"const {{loadAllLangs, STR}} = await import(pathToFileURL({str(fe / 'i18n.js')!r}));"
            f"const {{loadAllAiLangs, AI_STR}} = await import(pathToFileURL({str(fe / 'ai-i18n.js')!r}));"
            "await loadAllLangs(); await loadAllAiLangs();"
            "const ek = Object.keys(STR.en).sort();"
            "const ak = Object.keys(AI_STR.en).sort();"
            "for (const [k, v] of Object.entries(STR)) assert.deepEqual(Object.keys(v).sort(), ek, k);"
            "for (const [k, v] of Object.entries(AI_STR)) assert.deepEqual(Object.keys(v).sort(), ak, k);"
            "assert.equal(STR.de.subtitle, 'Lokale Multi-Ökosystem-Smart-Home-Steuerung');"
            "assert.equal(AI_STR.de.title, 'KI-Steuerung');"
        )
        proc = subprocess.run(["node", "--input-type=module", "-e", js_check], capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr + proc.stdout
