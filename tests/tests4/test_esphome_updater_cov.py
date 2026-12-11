"""Coverage for unihome.platforms.esphome.updater using fake subprocess results and tmp files."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.platforms.esphome import updater as up


def _exe(path: Path, text: str = "#!/bin/sh\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(up, "_version_cache", {})
    monkeypatch.setattr(up, "_version_cache_ts", 0.0)


def test_find_cli_search_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    on_path = _exe(tmp_path / "path" / "esphome")
    cand = _exe(tmp_path / "cand" / "esphome")
    venv = _exe(tmp_path / "venv" / "esphome")
    monkeypatch.setattr(up, "_CLI_CANDIDATES", (str(tmp_path / "missing"), str(cand)))
    monkeypatch.setattr(up, "sys", SimpleNamespace(executable=str(tmp_path / "venv" / "python")))

    monkeypatch.setattr(up, "shutil", SimpleNamespace(which=lambda _n: str(on_path)))
    assert up.find_esphome_cli() == str(venv)
    venv.unlink()
    assert up.find_esphome_cli() == str(on_path)
    monkeypatch.setattr(up, "shutil", SimpleNamespace(which=lambda _n: None))
    assert up.find_esphome_cli() == str(cand)
    monkeypatch.setattr(up, "_CLI_CANDIDATES", ())
    assert up.find_esphome_cli() is None


def test_version_parsing_and_comparison() -> None:
    assert up._parse_version_tuple("2026.10.1") == (2026, 10, 1, "")
    assert up._parse_version_tuple("2026.10.1b2") == (2026, 10, 1, "b2")
    assert up._parse_version_tuple("2026") == (2026, 0, 0, "")
    assert up._parse_version_tuple("none") == (0, 0, 0, "")
    cmp = up.compare_version
    assert cmp("", "1.0.0") == 0 and cmp("1.0.0", None) == 0
    assert cmp("2026.9.0", "2026.10.0") == -1 and cmp("2026.11.0", "2026.10.9") == 1
    assert cmp("2026.10.0", "2026.10.0") == 0
    assert cmp("2026.10.0", "2026.10.0b1") == 1      # final beats pre-release
    assert cmp("2026.10.0b1", "2026.10.0") == -1
    assert cmp("2026.10.0b1", "2026.10.0b2") == -1 and cmp("2026.10.0b3", "2026.10.0b2") == 1


def test_read_api_version_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata as md

    monkeypatch.setattr(md, "version", lambda _n: "9.9.9")
    assert up._read_api_version() == "9.9.9"

    def boom(_n: str) -> str:
        raise md.PackageNotFoundError

    monkeypatch.setattr(md, "version", boom)
    monkeypatch.setitem(sys.modules, "aioesphomeapi", SimpleNamespace(__version__="1.2.3"))
    assert up._read_api_version() == "1.2.3"
    monkeypatch.setitem(sys.modules, "aioesphomeapi", None)
    assert up._read_api_version() == ""


async def test_run_exec_real_subprocess_paths() -> None:
    rc, out, err = await up._run_exec([sys.executable, "-c", "import sys; print('o'); sys.stderr.write('e'); sys.exit(3)"])
    assert (rc, out, err) == (3, "o", "e")
    with pytest.raises(TimeoutError, match="timed out"):
        await up._run_exec([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.3)


async def test_get_versions_parsing_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli = _exe(tmp_path / "Cellar" / "esphome" / "bin" / "esphome")
    calls: list[list[str]] = []
    outputs = iter([(0, "Version: 2026.10.1", ""), (0, "", "weird\nlast line"), (1, "x", ""), RuntimeError("boom")])

    async def fake_run(args: list[str], *, timeout_s: float = 60.0) -> Any:
        calls.append(args)
        out = next(outputs)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(up, "_run_exec", fake_run)
    monkeypatch.setattr(up, "find_esphome_cli", lambda: str(cli))
    monkeypatch.setattr(up, "_read_api_version", lambda: "42")
    info = await up.get_esphome_versions(force=True)
    assert info["cli_version"] == "2026.10.1" and info["api_version"] == "42" and info["homebrew"] is True
    again = await up.get_esphome_versions()
    assert again == info and len(calls) == 1                           # served from cache
    assert (await up.get_esphome_versions(force=True))["cli_version"] == "last line"
    assert (await up.get_esphome_versions(force=True))["cli_version"] == ""
    assert (await up.get_esphome_versions(force=True))["cli_version"] == ""
    monkeypatch.setattr(up, "find_esphome_cli", lambda: None)
    none = await up.get_esphome_versions(force=True)
    assert none["cli_path"] == "" and none["homebrew"] is False


def test_homebrew_detection_and_shebang_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert up._is_homebrew_cli(None) is False
    assert up._is_homebrew_cli("/opt/homebrew/Cellar/esphome/1/bin/esphome") is True
    assert up._is_homebrew_cli("/usr/local/bin/esphome") is False

    py = _exe(tmp_path / "bin" / "python3")
    assert up._cli_python(None) is None
    assert up._cli_python(str(tmp_path / "nofile")) is None
    assert up._cli_python(str(_exe(tmp_path / "a", "no shebang\n"))) is None
    assert up._cli_python(str(_exe(tmp_path / "b", "#!\n"))) is None
    assert up._cli_python(str(_exe(tmp_path / "c", f"#!{py}\n"))) == str(py)
    assert up._cli_python(str(_exe(tmp_path / "d", "#!/bin/sh\n"))) is None
    assert up._cli_python(str(_exe(tmp_path / "e", f"#!{tmp_path}/bin/python-missing\n"))) is None
    # `env` shebangs resolve through PATH lookup
    monkeypatch.setattr(up, "shutil", SimpleNamespace(which=lambda n: str(py) if n == "python3" else None))
    assert up._cli_python(str(_exe(tmp_path / "f", "#!/usr/bin/env -S python3\n"))) == str(py)
    assert up._cli_python(str(_exe(tmp_path / "g", "#!/usr/bin/env python9\n"))) is None
    assert up._cli_python(str(_exe(tmp_path / "h", "#!/usr/bin/env -S\n"))) is None
    unreadable = _exe(tmp_path / "i", "#!/bin/sh\n")
    unreadable.chmod(0)
    try:
        if not os.access(unreadable, os.R_OK):
            assert up._cli_python(str(unreadable)) is None
    finally:
        unreadable.chmod(0o700)


def test_pip_command_honours_externally_managed(tmp_path: Path) -> None:
    root = tmp_path / "py"
    py = _exe(root / "bin" / "python3")
    assert up._needs_break_system_packages(str(py)) is False
    (root / "lib" / "python3.12").mkdir(parents=True)
    assert up._needs_break_system_packages(str(py)) is False
    (root / "lib" / "python3.12" / "EXTERNALLY-MANAGED").write_text("", encoding="utf-8")
    assert up._needs_break_system_packages(str(py)) is True
    cmd = up._pip_upgrade_cmd(str(py), "esphome", "x")
    assert cmd[:5] == [str(py), "-m", "pip", "install", "-U"]
    assert "--break-system-packages" in cmd and cmd[-2:] == ["esphome", "x"]
    assert "--break-system-packages" not in up._pip_upgrade_cmd(str(_exe(tmp_path / "o" / "bin" / "python")), "y")


async def test_ota_update_validation_and_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await up.ota_update_node(""))["error"] == "yaml_path is required"
    assert "Invalid YAML extension" in (await up.ota_update_node("x.txt"))["error"]
    assert "not found" in (await up.ota_update_node(str(tmp_path / "a.yaml")))["error"]
    yaml = tmp_path / "node.yaml"
    yaml.write_text("esphome: {}\n", encoding="utf-8")
    monkeypatch.setattr(up, "find_esphome_cli", lambda: None)
    assert (await up.ota_update_node(str(yaml)))["error"] == "esphome CLI not found"

    seen: list[list[str]] = []
    results = iter([(0, "built\nflashed", "warn"), (2, "", "line1\nfatal"), (2, "", "")])

    async def fake_run(args: list[str], *, timeout_s: float = 60.0) -> Any:
        seen.append(args)
        return next(results)

    monkeypatch.setattr(up, "_run_exec", fake_run)
    ok = await up.ota_update_node(str(yaml), host="10.0.0.9", cli_path="/x/esphome")
    assert ok["ok"] and ok["host"] == "10.0.0.9" and "--device" in seen[0] and "flashed" in ok["output"]
    bad = await up.ota_update_node(str(yaml), host="10.0.0.9", cli_path="/x/esphome")
    assert bad["ok"] is False and bad["error"] == "fatal" and bad["returncode"] == 2
    assert (await up.ota_update_node(str(yaml), cli_path="/x/esphome"))["error"] == "esphome run exited with code 2"
    monkeypatch.setattr(up, "is_fake_ip", lambda _h: True)
    results2 = iter([(0, "", "")])

    async def fake_run2(args: list[str], *, timeout_s: float = 60.0) -> Any:
        seen.append(args)
        return next(results2)

    monkeypatch.setattr(up, "_run_exec", fake_run2)
    quiet = await up.ota_update_node(str(yaml), host="1.2.3.4", cli_path="/x/esphome")
    assert quiet["host"] == "" and "--device" not in seen[-1] and quiet["output"] == ""


class _Upgrade:
    """Scripted environment for upgrade_esphome_core."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, cli: str | None, py: str | None,
                 brew: str | None, rcs: list[tuple[int, str, str]]) -> None:
        self.cmds: list[list[str]] = []
        self.rcs = list(rcs)
        monkeypatch.setattr(up, "shutil", SimpleNamespace(which=lambda n: brew if n == "brew" else None))
        monkeypatch.setattr(up, "find_esphome_cli", lambda: cli)
        monkeypatch.setattr(up, "_cli_python", lambda _c: py)
        monkeypatch.setattr(up, "_needs_break_system_packages", lambda _p: False)
        monkeypatch.setattr(up, "_is_homebrew_cli", lambda c: bool(c) and "Cellar" in str(c))

        async def versions(force: bool = False) -> dict[str, Any]:
            return {"cli_path": cli or "", "cli_version": "1", "api_version": "2", "homebrew": False}

        async def run(args: list[str], *, timeout_s: float = 60.0) -> Any:
            self.cmds.append(args)
            return self.rcs.pop(0) if self.rcs else (0, "", "")

        monkeypatch.setattr(up, "get_esphome_versions", versions)
        monkeypatch.setattr(up, "_run_exec", run)


async def test_upgrade_via_homebrew(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _Upgrade(monkeypatch, cli="/Cellar/esphome/bin/esphome", py=None, brew="/b/brew",
                   rcs=[(0, "brewed", ""), (1, "", "pip trouble")])
    res = await up.upgrade_esphome_core()
    assert res["ok"] and env.cmds[0] == ["/b/brew", "upgrade", "esphome"] and "brewed" in res["output"]

    env = _Upgrade(monkeypatch, cli="/Cellar/esphome/bin/esphome", py="/p/python3", brew="/b/brew",
                   rcs=[(1, "", "Error: esphome not installed"), (0, "", "")])
    res = await up.upgrade_esphome_core()
    assert res["ok"] and env.cmds[1][:3] == ["/p/python3", "-m", "pip"]

    env = _Upgrade(monkeypatch, cli="/Cellar/esphome/bin/esphome", py=None, brew="/b/brew",
                   rcs=[(1, "", "other failure\nreason")])
    res = await up.upgrade_esphome_core()
    assert res["ok"] is False and res["error"] == "reason" and res["command"] == "/b/brew"
    env = _Upgrade(monkeypatch, cli="/Cellar/esphome/bin/esphome", py=None, brew="/b/brew", rcs=[(5, "", "")])
    assert "code 5" in (await up.upgrade_esphome_core())["error"]


async def test_upgrade_via_pip_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    # CLI lives in this interpreter: one combined pip command
    env = _Upgrade(monkeypatch, cli="/usr/bin/esphome", py=sys.executable, brew=None, rcs=[(0, "", "")])
    assert (await up.upgrade_esphome_core())["ok"]
    assert env.cmds[0][-2:] == ["esphome", "aioesphomeapi"]
    env = _Upgrade(monkeypatch, cli="/usr/bin/esphome", py=sys.executable, brew=None, rcs=[(1, "", "bad")])
    assert (await up.upgrade_esphome_core())["error"] == "bad"

    # CLI lives in another interpreter: two commands, a failing second one is only logged
    env = _Upgrade(monkeypatch, cli="/usr/bin/esphome", py="/other/python3", brew=None,
                   rcs=[(0, "", ""), (1, "", "api fail")])
    assert (await up.upgrade_esphome_core())["ok"]
    assert env.cmds[0][0] == "/other/python3" and env.cmds[1][0] == sys.executable
    # If external CLI interpreter upgrade fails, fall back cleanly to active HA interpreter
    env = _Upgrade(monkeypatch, cli="/usr/bin/esphome", py="/other/python3", brew=None,
                   rcs=[(1, "", "no"), (0, "", "")])
    assert (await up.upgrade_esphome_core())["ok"]
    assert env.cmds[1][0] == sys.executable and env.cmds[1][-2:] == ["esphome", "aioesphomeapi"]
    env = _Upgrade(monkeypatch, cli="/usr/bin/esphome", py="/other/python3", brew=None,
                   rcs=[(1, "", "no"), (1, "", "fallback fail")])
    assert (await up.upgrade_esphome_core())["ok"] is False

    # no CLI at all: only the API library is upgraded
    env = _Upgrade(monkeypatch, cli=None, py=None, brew=None, rcs=[(0, "", "")])
    assert (await up.upgrade_esphome_core())["ok"] and env.cmds[0][-1] == "aioesphomeapi"
    env = _Upgrade(monkeypatch, cli=None, py=None, brew=None, rcs=[(1, "", "no")])
    assert (await up.upgrade_esphome_core())["ok"] is False
