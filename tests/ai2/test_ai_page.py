"""Lane ai2: the panel's AI page, its strings and its contract with websocket_ai.py."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import tests.ha.conftest  # noqa: F401  (puts the HA stubs on sys.path)
from tests.helpers import leaves

ROOT = Path(__file__).resolve().parents[2]
CC = ROOT / "custom_components" / "unihome"
FE = CC / "frontend"
HERE = Path(__file__).resolve().parent
OTHER_LANGS = ("de", "es", "fr", "it", "ja", "nl", "pt", "pt-BR", "ru", "tr", "zh-Hant")


_leaves = leaves


@pytest.mark.parametrize("lang", OTHER_LANGS)
def test_ai_command_service_is_translated(lang):
    en = json.loads((CC / "strings.json").read_text(encoding="utf-8"))["services"]["ai_command"]
    tr = json.loads((CC / "translations" / f"{lang}.json").read_text(encoding="utf-8"))["services"]["ai_command"]
    en_l, tr_l = _leaves(en), _leaves(tr)
    assert set(tr_l) == set(en_l)
    for k, v in tr_l.items():
        assert v.strip(), (lang, k)
        # every sentence is our own translation (a one-word field name may match, e.g. German "Text")
        if k.endswith("description") or k == ".name":
            assert v != en_l[k], (lang, k)
    assert "zh-Hans" in tr["fields"]["language"]["description"]


def test_panel_uses_every_ai_command_and_nothing_else():
    from custom_components.unihome.ws.ai import AI_COMMANDS

    src = (FE / "unihome-panel.js").read_text(encoding="utf-8")
    block = re.search(r"export const WS = \{(.*?)\n\};", src, re.S).group(1)
    ai_in_panel = {v for k, v in re.findall(r'(AI_[A-Z_]+): "(unihome/[a-z_]+)"', block)}
    assert ai_in_panel == {c._ws_command for c in AI_COMMANDS}
    view = (FE / "ai-view.js").read_text(encoding="utf-8")
    # the page names commands only through the panel's WS map, never as raw strings
    assert '"unihome/' not in view
    used = set(re.findall(r"WS\.(AI_[A-Z_]+)", view))
    keys = set(re.findall(r'(AI_[A-Z_]+): "unihome/', block))
    assert used == keys


def test_ai_commands_stay_admin_only():
    from custom_components.unihome.ws.ai import AI_COMMANDS

    src = (CC / "ws" / "ai.py").read_text(encoding="utf-8")
    common_src = (CC / "ws" / "common.py").read_text(encoding="utf-8")
    # Every handler uses @websocket_api.require_admin directly or via make_ws_cmd / _rule_cmd factories.
    assert "@websocket_api.require_admin" in common_src.split("def make_ws_cmd(", 1)[1] or (
        "websocket_api.require_admin(" in common_src.split("def make_ws_cmd(", 1)[1]
    )
    assert "make_ws_cmd(" in src.split("def _rule_cmd(", 1)[1].split("def handler(", 1)[0]
    direct = src.count("@websocket_api.require_admin") + src.count("@make_ws_cmd(") + src.count("= _rule_cmd(") - 1
    assert direct == len(AI_COMMANDS)


def test_ai_page_is_lazy_and_versioned():
    panel_py = (CC / "panel.py").read_text(encoding="utf-8")
    for name in ("ai-view.js", "ai-i18n.js"):
        assert (FE / name).is_file()
        assert f'"{name}"' in panel_py
    src = (FE / "unihome-panel.js").read_text(encoding="utf-8")
    # nothing on the first screen imports the AI page; it is fetched by _lazyMod("ai")
    assert "ai-view" not in re.findall(r'^import .* from "([^"]+)";', src, re.M)
    assert '_lazyMod("ai")' in src
    first = sum((FE / f).stat().st_size for f in ("unihome-panel.js", "i18n.js", "mdi-icons.js"))
    assert first < 160 * 1024


def test_demo_mocks_every_ai_command():
    from custom_components.unihome.ws.ai import AI_COMMANDS

    demo = (FE / "demo.html").read_text(encoding="utf-8")
    handled = set(re.findall(r'"(unihome/ai_[a-z_]+)":', demo))
    assert handled == {c._ws_command for c in AI_COMMANDS}
    # the demo never talks to a real AI endpoint
    assert "fetch(" not in demo


def test_no_new_log_calls_in_frontend_or_page():
    view = (FE / "ai-view.js").read_text(encoding="utf-8")
    assert "console." not in view
    assert "fetch(" not in view and "XMLHttpRequest" not in view


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_ai_page_node_smoke():
    r = subprocess.run(
        ["node", "--import", str(ROOT / "tests" / "panel" / "dom_shim.mjs"), str(HERE / "ai_smoke.mjs"), str(FE)],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 0, r.stderr + r.stdout
    assert "ai page smoke ok" in r.stdout
    # every message the page sent passes the real handler's schema (no unknown or missing keys)
    import voluptuous as vol

    from custom_components.unihome.ws.ai import AI_COMMANDS

    handlers = {c._ws_command: c for c in AI_COMMANDS}
    line = next(x for x in r.stdout.splitlines() if x.startswith("SENT "))
    sent = json.loads(line[5:])
    assert {m["type"] for m in sent} == set(handlers)
    for m in sent:
        vol.Schema(handlers[m["type"]]._ws_schema)(m)
