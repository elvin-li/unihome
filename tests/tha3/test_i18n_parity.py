"""Key-parity and placeholder-parity checks across all 13 UI languages (R8 tha3)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from custom_components.unihome.const import SERVICES

ROOT = Path(__file__).resolve().parents[2]
CC = ROOT / "custom_components" / "unihome"
TRANS = CC / "translations"
FE = CC / "frontend"

HA_LANGS = (
    "de", "en", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hans", "zh-Hant",
)
PANEL_LANGS = (
    "de", "en", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh", "zh-Hant",
)
_PH_RE = re.compile(r"\{[a-zA-Z0-9_]+\}|\$\{[^}]+\}")


def _shape(obj):
    if isinstance(obj, dict):
        return {k: _shape(v) for k, v in obj.items()}
    return type(obj).__name__


def _placeholders(obj, path=""):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out.update(_placeholders(v, f"{path}.{k}"))
        return out
    return {path: sorted(_PH_RE.findall(obj))}


def _leaves(obj, path=""):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out.update(_leaves(v, f"{path}.{k}"))
        return out
    return {path: obj}


def test_all_13_ha_translation_files_exist():
    found = sorted(p.stem for p in TRANS.glob("*.json"))
    assert found == sorted(HA_LANGS)


@pytest.mark.parametrize("lang", HA_LANGS)
def test_ha_translation_key_and_placeholder_parity(lang):
    en = json.loads((CC / "strings.json").read_text(encoding="utf-8"))
    tr = json.loads((TRANS / f"{lang}.json").read_text(encoding="utf-8"))
    assert _shape(tr) == _shape(en), f"{lang}: key/type mismatch vs strings.json"
    assert _placeholders(tr) == _placeholders(en), f"{lang}: placeholder mismatch vs strings.json"
    assert set(tr["services"]) == set(SERVICES)
    leaves = _leaves(tr)
    assert all(isinstance(v, str) and v.strip() for v in leaves.values()), f"{lang}: empty leaf"
    if lang != "en":
        assert tr["config"]["step"]["user"]["description"] != en["config"]["step"]["user"]["description"]
        assert tr["issues"]["login_expired"]["title"] != en["issues"]["login_expired"]["title"]


def test_pt_and_pt_br_differ():
    pt = json.loads((TRANS / "pt.json").read_text(encoding="utf-8"))
    pt_br = json.loads((TRANS / "pt-BR.json").read_text(encoding="utf-8"))
    assert pt["config"]["step"]["user"]["description"] != pt_br["config"]["step"]["user"]["description"]


def test_zh_hans_and_zh_hant_differ():
    hans = json.loads((TRANS / "zh-Hans.json").read_text(encoding="utf-8"))
    hant = json.loads((TRANS / "zh-Hant.json").read_text(encoding="utf-8"))
    assert hans["config"]["step"]["user"]["description"] != hant["config"]["step"]["user"]["description"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_panel_i18n_13_languages_keys_placeholders_and_fallback():
    script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const { STR, LANGS, strings, pickLang } = await import(pathToFileURL(process.argv[1]));
const expected = ["de","en","es","fr","it","ja","nl","pt","pt-BR","ru","tr","zh","zh-Hant"];
assert.deepEqual(Object.keys(STR).sort(), expected);
assert.deepEqual(LANGS.map((x) => x[0]).sort(), expected);
const ph = (s) => (s.match(/\{[a-zA-Z0-9_]+\}|\$\{[^}]+\}/g) || []).sort();
const enKeys = Object.keys(STR.en).sort();
for (const lang of expected) {
  assert.deepEqual(Object.keys(STR[lang]).sort(), enKeys, `keys mismatch for ${lang}`);
  for (const k of enKeys) {
    assert.equal(typeof STR[lang][k], "string", `${lang}.${k} not string`);
    assert.ok(STR[lang][k].trim().length > 0, `${lang}.${k} empty`);
    assert.deepEqual(ph(STR[lang][k]), ph(STR.en[k]), `placeholders mismatch for ${lang}.${k}`);
  }
  if (lang !== "en") {
    assert.notEqual(STR[lang].subtitle, STR.en.subtitle, `${lang}.subtitle untranslated`);
    assert.notEqual(STR[lang].setup_hint, STR.en.setup_hint, `${lang}.setup_hint untranslated`);
  }
}
// English fallback for missing key and unknown language
const saved = STR.ja.save;
delete STR.ja.save;
assert.equal(strings("ja").save, STR.en.save);
assert.equal(strings("ja").cancel, STR.ja.cancel);
STR.ja.save = saved;
assert.equal(strings("ja").save, saved);
assert.equal(strings("xx-YY").save, STR.en.save);
// pickLang maps all 13 codes and regional variants
assert.equal(pickLang("auto", "zh-TW"), "zh-Hant");
assert.equal(pickLang("auto", "zh-HK"), "zh-Hant");
assert.equal(pickLang("auto", "zh-Hans"), "zh");
assert.equal(pickLang("auto", "pt-BR"), "pt-BR");
assert.equal(pickLang("auto", "pt-PT"), "pt");
assert.equal(pickLang("auto", "ja-JP"), "ja");
assert.equal(pickLang("auto", "tr_TR"), "tr");
assert.equal(pickLang("auto", "ru-RU"), "ru");
assert.equal(pickLang("auto", "nl-BE"), "nl");
assert.equal(pickLang("auto", "it-CH"), "it");
assert.equal(pickLang("auto", "es-MX"), "es");
assert.equal(pickLang("auto", "fr-CA"), "fr");
assert.equal(pickLang("auto", "de-DE"), "de");
assert.equal(pickLang("auto", "pl"), "en");
console.log("panel i18n parity ok");
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script, str(FE / "i18n.js")],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr + r.stdout
    assert "panel i18n parity ok" in r.stdout
