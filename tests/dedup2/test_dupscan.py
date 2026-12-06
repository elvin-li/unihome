"""scripts/dupscan.py finds renamed copies, repeated token runs and copied tables."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("dupscan", ROOT / "scripts" / "dupscan.py")
dupscan = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("dupscan", dupscan)
_spec.loader.exec_module(dupscan)

A = '''
def total(items, start=0):
    """Sum prices."""
    acc = start
    for it in items:
        if it.price > 10:
            acc += it.price * 2
    return acc
'''
B = '''
def summe(rows, base=5):
    acc2 = base
    for r in rows:
        if r.price > 99:
            acc2 += r.price * 3
    return acc2
'''
C = '''
def other(x):
    return [x, x, x, x, x]
'''
TABLE = 'NAMES = {"a": "A", "b": "B", "c": "C", "d": "D", "e": "E"}\n'


def _tree(tmp_path, files):
    for name, text in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return list(dupscan.iter_files(["pkg"], root=tmp_path))


def test_functions_match_after_renaming_and_ignore_docstrings(tmp_path):
    files = _tree(tmp_path, {"pkg/a.py": A, "pkg/b.py": B, "pkg/c.py": C})
    groups = dupscan.scan_functions(files, root=tmp_path, min_lines=3)
    assert [[s.name for s in g] for g in groups] == [["total", "summe"]]
    assert dupscan.scan_functions(files, root=tmp_path, min_lines=10) == []


def test_windows_merge_overlaps_and_skip_literal_tables(tmp_path):
    body = "".join(f"    y{i} = call(x, {i})\n    if y{i}:\n        x = x + y{i}\n" for i in range(12))
    files = _tree(tmp_path, {
        "pkg/one.py": "def f(x):\n" + body + "    return x\n",
        "pkg/two.py": "def g(z):\n" + body.replace("x", "z") + "    return z\n",
        "pkg/t1.py": "T = [" + ", ".join(f'"s{i}"' for i in range(200)) + "]\n",
        "pkg/t2.py": "U = [" + ", ".join(f'"q{i}"' for i in range(200)) + "]\n",
    })
    groups = dupscan.scan_windows(files, root=tmp_path, window=40)
    assert len(groups) == 1
    assert [s.path for s in groups[0]] == ["pkg/one.py", "pkg/two.py"]
    assert all(s.lines >= 30 for s in groups[0])


def test_tables_and_owner_and_markdown(tmp_path):
    files = _tree(tmp_path, {"pkg/x.py": TABLE, "pkg/y.py": TABLE.replace("NAMES", "OTHER")})
    tables = dupscan.scan_tables(files, root=tmp_path)
    assert [[s.name for s in g] for g in tables] == [["NAMES", "OTHER"]]
    assert dupscan.owner_of("unihome/cli/migrate_plan.py") == "dedup2"
    assert dupscan.owner_of("custom_components/unihome/ws_panel.py") == "dedup2"
    assert dupscan.owner_of("custom_components/unihome/ws/panel.py") == "dedup2"
    assert dupscan.owner_of("custom_components/unihome/eco_config.py") == "dedup2"
    assert dupscan.owner_of("custom_components/unihome/ecosystems/config.py") == "dedup2"
    assert dupscan.owner_of("custom_components/unihome/light.py") == "perf5"
    assert dupscan.owner_of("unihome/net/mqtt.py") == "stab1"
    assert dupscan.owner_of("tests/x/test_y.py") == "tests"
    assert dupscan.owner_of("unihome/ai/plan.py") == "-"
    md = dupscan.render_markdown([], [], tables=tables)
    assert "Copied literal tables: 1" in md and "`NAMES`" in md


def test_iter_git_files_reads_blobs_without_checkout():
    import shutil
    import subprocess

    import pytest

    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("needs the git checkout")
    got = dupscan.iter_git_files("HEAD", ["scripts"], root=ROOT)
    paths = [p for p, _ in got]
    assert "scripts/dupscan.py" in paths and all(p.endswith(".py") for p in paths)
    want = subprocess.run(
        ["git", "-C", str(ROOT), "show", "HEAD:scripts/dupscan.py"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert dict(got)["scripts/dupscan.py"] == want
