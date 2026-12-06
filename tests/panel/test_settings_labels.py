"""Every Settings label, help line, section title and auto/on/off choice exists in all 13 panel languages (R11 ui5)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ..ha import conftest as _ha_stubs  # noqa: F401  (puts the Home Assistant stubs on the path)
from custom_components.unihome.core import settings as S  # noqa: E402,I001
from custom_components.unihome.core import settings_labels as L  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "custom_components" / "unihome" / "frontend"
HERE = Path(__file__).resolve().parent

PANEL_LANGS = ("zh", "en", "zh-Hant", "de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr")
OTHER = tuple(x for x in PANEL_LANGS if x not in ("zh", "en"))


def _field_ids() -> dict[str, dict[str, str]]:
    """id -> {lang: text} for everything the schema labels, read from the schema itself."""
    out: dict[str, dict[str, str]] = {}
    for f in S.SCHEMA:
        out[f["key"]] = f["label"]
        if f.get("help"):
            out[f["key"] + ".help"] = f["help"]
        out["section." + f["section"]] = f["section_label"]
        for o in f.get("options") or ():
            if isinstance(o, dict):
                out["opt." + o["value"]] = o["label"]
    return out


def test_label_languages_are_the_panel_languages():
    assert set(L.LANGS) == set(OTHER)
    js = (FE / "i18n.js").read_text(encoding="utf-8")
    codes = re.findall(r'\["([A-Za-z-]+)", "[^"]+"\]', re.search(r"export const LANGS = \[(.*?)\];", js, re.S).group(1))
    assert sorted(codes) == sorted(PANEL_LANGS)


def test_ids_match_the_schema_exactly():
    # a new field, help line, section or choice needs a row entry in every language (and vice versa)
    assert set(L.IDS) == set(_field_ids())
    assert len(L.IDS) == len(set(L.IDS))
    for lang, texts in L.TEXTS.items():
        assert list(texts) == list(L.IDS), lang


def test_every_label_is_in_all_13_languages():
    for ident, by_lang in _field_ids().items():
        assert set(by_lang) == set(PANEL_LANGS), ident
        for lang, text in by_lang.items():
            assert isinstance(text, str) and text.strip() == text and text, (ident, lang)


def test_numbers_and_addresses_survive_translation():
    # "0 = default", "at least 300 s", the three local ports: a translation may not change them
    for ident, by_lang in _field_ids().items():
        want = sorted(re.findall(r"\d+", by_lang["en"]))
        for lang in OTHER:
            assert sorted(re.findall(r"\d+", by_lang[lang])) == want, (ident, lang, by_lang[lang])
    assert sorted(re.findall(r"\d+", _field_ids()["ai_base_url.help"]["zh"])) == sorted(
        re.findall(r"\d+", _field_ids()["ai_base_url.help"]["en"]))


def test_translations_are_not_english_copies():
    # only product words and loanwords may stay the same as English; this pins that list
    same = {(lang, ident) for ident, by in _field_ids().items() for lang in OTHER
            if lang != "zh-Hant" and by[lang] == by["en"]}
    allowed = {(lang, "section.ble") for lang in OTHER} | {("de", "section.routing"), ("es", "section.general")}
    assert same <= allowed, sorted(same - allowed)
    for lang in OTHER:
        differ = sum(1 for by in _field_ids().values() if by[lang] != by["en"])
        assert differ >= len(L.IDS) - 4, lang
    # traditional Chinese is its own text, not the simplified one
    hant = sum(1 for by in _field_ids().values() if by["zh-Hant"] != by["zh"])
    assert hant >= len(L.IDS) * 0.6


def test_ai_section_has_every_label_in_every_language():
    ai = [f for f in S.SCHEMA if f["section"] == "ai"]
    assert {f["key"] for f in ai} >= {"ai_enabled", "ai_base_url", "ai_api_key", "ai_model", "ai_actions_enabled",
                                      "ai_steward", "ai_steward_interval"}
    for f in ai:
        assert set(f["label"]) == set(PANEL_LANGS) and set(f["help"]) == set(PANEL_LANGS), f["key"]
        assert set(f["section_label"]) == set(PANEL_LANGS)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_settings_page_shows_each_language(tmp_path):
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps(S.schema(), ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(["node", "--import", str(HERE / "dom_shim.mjs"), str(HERE / "settings_langs.mjs"), str(FE), str(schema)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    shown = json.loads(r.stdout.strip().splitlines()[-1])
    assert set(shown) == set(PANEL_LANGS)
    ids = _field_ids()
    for lang in PANEL_LANGS:
        for f in S.SCHEMA:
            assert shown[lang]["labels"][f["key"]] == ids[f["key"]][lang], (lang, f["key"])
        secs = {s["section"] for s in S.SCHEMA}
        for sec in secs:
            assert ids["section." + sec][lang] in shown[lang]["sections"], (lang, sec)
        assert shown[lang]["options"][:3] == [ids["opt.auto"][lang], ids["opt.on"][lang], ids["opt.off"][lang]]
