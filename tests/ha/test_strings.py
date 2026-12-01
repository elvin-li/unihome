"""zh-Hans and en strings are complete and in step with the code (PARITY P0-8)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.unihome.const import SERVICES

ROOT = Path(__file__).parents[2] / "custom_components" / "unihome"


def load(name: str) -> dict:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def shape(o):
    if isinstance(o, dict):
        return {k: shape(v) for k, v in o.items()}
    return type(o).__name__


def placeholders(o, path=""):
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            out.update(placeholders(v, f"{path}.{k}"))
        return out
    return {path: sorted(re.findall(r"\{(\w+)\}", o))}


def yaml_services() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    cur = None
    for line in (ROOT / "services.yaml").read_text().splitlines():
        if re.match(r"^[a-z_]+:", line):
            cur = line.split(":")[0]
            out[cur] = set()
        elif cur and re.match(r"^    [a-z_]+:", line):
            out[cur].add(line.strip().split(":")[0])
    return out


def test_en_equals_strings_json():
    assert load("translations/en.json") == load("strings.json")


def test_zh_has_the_same_keys_and_placeholders():
    en, zh = load("strings.json"), load("translations/zh-Hans.json")
    assert shape(en) == shape(zh)
    assert placeholders(en) == placeholders(zh)
    assert zh["config"]["step"]["user"]["description"] != en["config"]["step"]["user"]["description"]


def test_every_service_and_field_is_translated():
    ys = yaml_services()
    assert set(ys) == set(SERVICES)
    for lang in ("strings.json", "translations/zh-Hans.json"):
        svc = load(lang)["services"]
        assert set(svc) == set(SERVICES), lang
        for name, fields in ys.items():
            assert svc[name]["name"] and svc[name]["description"]
            assert set(svc[name].get("fields", {})) == fields, (lang, name)


def test_config_and_options_steps_are_translated():
    for lang in ("strings.json", "translations/zh-Hans.json"):
        d = load(lang)
        assert {"user"} <= set(d["config"]["step"])
        assert "init" in d["options"]["step"]
        assert {"cloud", "local"} == set(d["selector"]["mode"]["options"])
