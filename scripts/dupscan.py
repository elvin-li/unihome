"""Find duplicated code in the repo (stdlib only).

Two detectors:

* ``functions``: every ``def`` / ``async def`` whose body, with the docstring
  dropped and local names, strings and numbers replaced by placeholders, has
  the same AST dump as another function's. Groups whose bodies are tiny
  (fewer than ``--min-lines`` source lines) are left out.
* ``windows``: runs of at least ``--window`` normalized tokens (names -> N,
  strings -> S, numbers -> 0, comments and layout dropped) that appear in more
  than one place. Overlapping hits are merged into line ranges.

Usage::

    python scripts/dupscan.py                  # markdown report on stdout
    python scripts/dupscan.py --json           # machine readable
    python scripts/dupscan.py --paths unihome  # only some trees
    python scripts/dupscan.py --rev 35ac997    # a past commit, read from git

Owners come from docs/lanes/R10.md (``owner_of``); paths nobody owns in R10
are reported as ``-``.
"""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import io
import json
import keyword
import subprocess
import sys
import tokenize
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATHS = ("unihome", "custom_components", "bench", "scripts", "tests")
SKIP_PARTS = {"third_party", ".venv", "__pycache__", "node_modules", "rootfs"}

_CC = "custom_components/unihome/"
_DEDUP2_CC = {
    "websocket.py", "websocket_ai.py", "services.py", "migration.py", "ecosystems.py",
    "import_xh.py", "sgcc_hub.py", "esphome_bridge.py", "diagnostics.py", "settings.py",
    "config_flow.py", "update.py",
    "ws/__init__.py", "ws/ai.py", "ws/panel.py", "ws/common.py", "ws/cloud.py", "ws/gateway.py",
    "ws/ecosystems.py", "ws/migration.py", "ws/xiaoai.py",
    "migration/__init__.py", "migration/legacy.py", "migration/import_xh.py",
    "ecosystems/__init__.py", "ecosystems/collect.py", "ecosystems/config.py",
    "ecosystems/payload.py", "ecosystems/aqara.py", "ecosystems/haier_cloud.py",
    "ecosystems/matter_bridge.py", "ecosystems/sgcc_hub.py", "ecosystems/sgcc_sensor.py",
    "bridges/esphome.py", "core/settings.py", "core/settings_labels.py",
}
_PERF5_CC = {
    "runtime.py", "entity.py", "alarm_control_panel.py", "binary_sensor.py", "button.py",
    "camera.py", "climate.py", "cover.py", "device_tracker.py", "event.py", "fan.py",
    "humidifier.py", "light.py", "lock.py", "media_player.py", "notify.py", "number.py",
    "remote.py", "scene.py", "select.py", "sensor.py", "siren.py", "switch.py", "text.py",
    "vacuum.py", "valve.py", "water_heater.py",
}
_STAB1_CC = {"__init__.py", "stack_adapter.py", "core/stack_adapter.py"}


def owner_of(rel: str) -> str:
    """R10 lane that owns ``rel`` (repo-relative, forward slashes)."""
    if rel.startswith("tests/"):
        return "tests"
    if rel.startswith(("unihome/cli/",)):
        return "dedup2"
    if rel.startswith(("unihome/router/", "unihome/core/", "bench/")):
        return "perf5"
    if rel.startswith(
        ("unihome/transports/", "unihome/net/", "unihome/ble/", "unihome/platforms/")
    ) or rel == "unihome/stack.py":
        return "stab1"
    if rel.startswith(_CC + "frontend/"):
        return "perf5"
    if rel.startswith(_CC):
        name = rel[len(_CC):]
        # modules split out of an owned file in R10 (ws_*, eco_*, ws/*, ecosystems/*, migration/*) keep its owner
        if name in _DEDUP2_CC or name.startswith(("ws_", "eco_", "ws/", "ecosystems/", "migration/")):
            return "dedup2"
        if name in _PERF5_CC:
            return "perf5"
        if name in _STAB1_CC:
            return "stab1"
    return "-"


@dataclass(frozen=True, slots=True)
class Site:
    path: str
    start: int
    end: int
    name: str = ""

    @property
    def lines(self) -> int:
        return self.end - self.start + 1

    def label(self) -> str:
        tail = f" `{self.name}`" if self.name else ""
        return f"{self.path}:{self.start}-{self.end}{tail}"


def iter_files(paths: Sequence[str], root: Path = ROOT) -> Iterable[Path]:
    for p in paths:
        base = root / p
        if base.is_file() and base.suffix == ".py":
            yield base
            continue
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*.py")):
            if SKIP_PARTS.intersection(f.relative_to(root).parts):
                continue
            yield f


def iter_git_files(rev: str, paths: Sequence[str], root: Path = ROOT) -> list[tuple[str, str]]:
    """``(path, text)`` of every ``.py`` file under ``paths`` at git revision ``rev``.

    Reads blobs straight from the object store, so nothing is checked out or written.
    """
    names = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "--name-only", rev, "--", *paths],
        check=True, capture_output=True, text=True,
    ).stdout.split("\n")
    names = [
        n for n in names
        if n.endswith(".py") and not SKIP_PARTS.intersection(Path(n).parts)
    ]
    out: list[tuple[str, str]] = []
    with subprocess.Popen(
        ["git", "-C", str(root), "cat-file", "--batch"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        for n in names:
            proc.stdin.write(f"{rev}:{n}\n".encode())
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) < 3 or header[1] != b"blob":
                continue
            data = proc.stdout.read(int(header[2]))
            proc.stdout.read(1)  # trailing newline
            out.append((n, data.decode("utf-8", errors="replace")))
        proc.stdin.close()
    return out


def _read(files: Iterable[Path | tuple[str, str]], root: Path) -> Iterable[tuple[str, str]]:
    for f in files:
        if isinstance(f, tuple):
            yield f
        else:
            yield f.relative_to(root).as_posix(), f.read_text(encoding="utf-8", errors="replace")


def _parsed(files: Iterable[Path | tuple[str, str]], root: Path) -> Iterable[tuple[str, ast.Module]]:
    for rel, text in _read(files, root):
        try:
            yield rel, ast.parse(text)
        except SyntaxError:
            continue


def _groups(groups: dict[str, list[Site]]) -> list[list[Site]]:
    """Keys with more than one site, biggest duplication first."""
    out = [sorted(g, key=lambda s: (s.path, s.start)) for g in groups.values() if len(g) > 1]
    out.sort(key=lambda g: (-(len(g) - 1) * g[0].lines, g[0].path, g[0].start))
    return out


# ---------------------------------------------------------------- functions


class _Normalize(ast.NodeTransformer):
    """Replace local names and literals so renamed copies compare equal."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def _n(self, name: str) -> str:
        return self.names.setdefault(name, f"v{len(self.names)}")

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return ast.copy_location(ast.Name(id=self._n(node.id), ctx=node.ctx), node)

    def visit_arg(self, node: ast.arg) -> ast.AST:
        return ast.copy_location(ast.arg(arg=self._n(node.arg), annotation=None), node)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        v = node.value
        if isinstance(v, str):
            v = "S"
        elif isinstance(v, bool) or v is None:
            pass
        elif isinstance(v, int | float | complex):
            v = 0
        return ast.copy_location(ast.Constant(value=v), node)


def _strip_doc(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def function_fingerprint(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, int]:
    """(hash, body source lines) of a function body after normalisation."""
    body = _strip_doc(list(node.body))
    if not body:
        return "", 0
    lines = (body[-1].end_lineno or body[-1].lineno) - body[0].lineno + 1
    norm = _Normalize()
    sig = norm.visit(copy.deepcopy(node.args))
    module = ast.Module(body=[norm.visit(copy.deepcopy(s)) for s in body], type_ignores=[])
    dump = ast.dump(sig) + ast.dump(module)
    return hashlib.sha1(dump.encode()).hexdigest(), lines


def scan_functions(
    files: Iterable[Path | tuple[str, str]], root: Path = ROOT, min_lines: int = 4
) -> list[list[Site]]:
    groups: dict[str, list[Site]] = defaultdict(list)
    for rel, tree in _parsed(files, root):
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            key, lines = function_fingerprint(node)
            if not key or lines < min_lines:
                continue
            groups[key].append(
                Site(rel, node.lineno, node.end_lineno or node.lineno, node.name)
            )
    return _groups(groups)


# ------------------------------------------------------------------- tables


_WRAPPERS = frozenset({"frozenset", "set", "tuple", "list", "dict", "MappingProxyType"})


def scan_tables(
    files: Iterable[Path | tuple[str, str]], root: Path = ROOT, min_items: int = 5
) -> list[list[Site]]:
    """Module or class level literal dicts/lists/sets that are copied verbatim."""
    groups: dict[str, list[Site]] = defaultdict(list)
    for rel, tree in _parsed(files, root):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Module | ast.ClassDef):
                continue
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    targets, value = stmt.targets, stmt.value
                elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                    targets, value = [stmt.target], stmt.value
                else:
                    continue
                inner = value
                if isinstance(inner, ast.Call):
                    fname = ast.unparse(inner.func).rsplit(".", 1)[-1]
                    if fname not in _WRAPPERS or not inner.args:
                        continue
                    inner = inner.args[0]  # frozenset({...}), tuple([...])
                if isinstance(inner, ast.Dict):
                    n = len(inner.keys)
                elif isinstance(inner, ast.List | ast.Set | ast.Tuple):
                    n = len(inner.elts)
                else:
                    continue
                if n < min_items:
                    continue
                key = hashlib.sha1(ast.dump(inner).encode()).hexdigest()
                name = ast.unparse(targets[0])
                groups[key].append(
                    Site(rel, stmt.lineno, stmt.end_lineno or stmt.lineno, name)
                )
    return _groups(groups)


# ------------------------------------------------------------------ windows

_SKIP_TOK = {
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT,
    tokenize.ENCODING, tokenize.ENDMARKER,
}


def normalized_tokens(text: str) -> list[tuple[str, int]]:
    """(normalized token, line) pairs; docstring-like bare strings kept as S."""
    out: list[tuple[str, int]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in _SKIP_TOK:
                continue
            if tok.type == tokenize.NAME:
                s = tok.string if tok.string in _KEYWORDS else "N"
            elif tok.type == tokenize.STRING or tok.type in _FSTRING_TYPES:
                s = "S"
            elif tok.type == tokenize.NUMBER:
                s = "0"
            else:
                s = tok.string
            if s == "S" and out and out[-1][0] == "S":
                continue  # implicit concatenation and f-string parts
            out.append((s, tok.start[0]))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []
    return out


_DATA_TOKENS = frozenset(
    {"S", "0", "N", ",", ":", "[", "]", "{", "}", "(", ")", "-", "True", "False", "None"}
)
_KEYWORDS = set(keyword.kwlist) | {"self", "cls"}
_FSTRING_TYPES = {
    getattr(tokenize, n) for n in ("FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END")
    if hasattr(tokenize, n)
}


def scan_windows(
    files: Iterable[Path | tuple[str, str]], root: Path = ROOT, window: int = 80
) -> list[list[Site]]:
    """Groups of line ranges that share at least ``window`` normalized tokens."""
    toks: dict[str, list[tuple[str, int]]] = {}
    index: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for rel, text in _read(files, root):
        t = normalized_tokens(text)
        if len(t) < window:
            continue
        toks[rel] = t
        seq = [s for s, _ in t]
        # literal tables (dicts/lists of strings and numbers) are data, not code
        code = [0]
        for s in seq:
            code.append(code[-1] + (s not in _DATA_TOKENS))
        for i in range(0, len(seq) - window + 1):
            if code[i + window] - code[i] < window // 10:
                continue
            h = hash(tuple(seq[i : i + window]))
            index[h].append((rel, i))
    # pairs of (a, b) start positions; extend greedily into maximal runs
    pair_runs: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    for hits in index.values():
        if len(hits) < 2 or len(hits) > 50:
            continue
        for x in range(len(hits)):
            for y in range(x + 1, len(hits)):
                a, b = hits[x], hits[y]
                if a[0] == b[0] and abs(a[1] - b[1]) < window:
                    continue
                pair_runs[(a[0], b[0])].append((a[1], b[1]))
    ranges: list[tuple[Site, Site]] = []
    for (pa, pb), starts in pair_runs.items():
        starts.sort()
        seen: set[tuple[int, int]] = set()
        for ia, ib in starts:
            if (ia, ib) in seen:
                continue
            ja, jb = ia, ib
            # walk forward while consecutive windows also match
            sa, sb = toks[pa], toks[pb]
            while (
                ja + window < len(sa) and jb + window < len(sb)
                and sa[ja + window][0] == sb[jb + window][0]
            ):
                ja += 1
                jb += 1
            for k in range(ja - ia + 1):
                seen.add((ia + k, ib + k))
            end_a, end_b = ja + window - 1, jb + window - 1
            ranges.append(
                (Site(pa, sa[ia][1], sa[end_a][1]), Site(pb, sb[ib][1], sb[end_b][1]))
            )
    return _cluster(ranges)


def _cluster(pairs: list[tuple[Site, Site]]) -> list[list[Site]]:
    """Union pairs whose sites overlap into groups of distinct ranges."""
    parent: dict[Site, Site] = {}

    def find(s: Site) -> Site:
        while parent.setdefault(s, s) != s:
            parent[s] = parent[parent[s]]
            s = parent[s]
        return s

    for a, b in pairs:
        parent[find(a)] = find(b)
    # ranges that overlap in the same file describe the same code: one group
    by_path: dict[str, list[Site]] = defaultdict(list)
    for s in list(parent):
        by_path[s.path].append(s)
    for items in by_path.values():
        items.sort(key=lambda s: (s.start, s.end))
        cur = items[0]
        for s in items[1:]:
            if s.start <= cur.end:
                parent[find(s)] = find(cur)
                if s.end > cur.end:
                    cur = s
            else:
                cur = s
    groups: dict[Site, list[Site]] = defaultdict(list)
    for s in list(parent):
        groups[find(s)].append(s)
    out: list[list[Site]] = []
    for sites in groups.values():
        merged = _merge_overlaps(sites)
        if len(merged) > 1:
            out.append(merged)
    out.sort(key=lambda g: (-sum(s.lines for s in g[1:]), g[0].path, g[0].start))
    return out


def _merge_overlaps(sites: list[Site]) -> list[Site]:
    by_path: dict[str, list[Site]] = defaultdict(list)
    for s in sites:
        by_path[s.path].append(s)
    out: list[Site] = []
    for path, items in by_path.items():
        items.sort(key=lambda s: s.start)
        cur = items[0]
        for s in items[1:]:
            if s.start <= cur.end:
                cur = Site(path, cur.start, max(cur.end, s.end))
            else:
                out.append(cur)
                cur = s
        out.append(cur)
    return sorted(out, key=lambda s: (s.path, s.start))


# ------------------------------------------------------------------- report


def _owners(group: Sequence[Site]) -> str:
    return ", ".join(sorted({owner_of(s.path) for s in group}))


def render_markdown(
    funcs: list[list[Site]],
    wins: list[list[Site]],
    limit: int = 60,
    tables: list[list[Site]] | None = None,
) -> str:
    tables = tables or []
    lines: list[str] = []
    dup_f = sum((len(g) - 1) * g[0].lines for g in funcs)
    dup_w = sum(sum(s.lines for s in g[1:]) for g in wins)
    dup_t = sum((len(g) - 1) * g[0].lines for g in tables)
    lines.append(
        f"Function groups: {len(funcs)} (about {dup_f} duplicated lines). "
        f"Token-window groups: {len(wins)} (about {dup_w} duplicated lines). "
        f"Copied literal tables: {len(tables)} (about {dup_t} duplicated lines)."
    )
    lines.append("")
    by_owner: dict[str, int] = defaultdict(int)
    for g in funcs:
        for o in {owner_of(s.path) for s in g}:
            by_owner[o] += 1
    for g in [*wins, *tables]:
        for o in {owner_of(s.path) for s in g}:
            by_owner[o] += 1
    lines.append("| owner | groups touching it |")
    lines.append("| --- | ---: |")
    for o, n in sorted(by_owner.items(), key=lambda kv: -kv[1]):
        lines.append(f"| {o} | {n} |")
    lines.append("")
    lines.append("### Identical function bodies (after renaming)")
    lines.append("")
    lines.append("| # | copies | lines each | owners | sites |")
    lines.append("| ---: | ---: | ---: | --- | --- |")
    for i, g in enumerate(funcs[:limit], 1):
        sites = "<br>".join(s.label() for s in g)
        lines.append(f"| F{i} | {len(g)} | {g[0].lines} | {_owners(g)} | {sites} |")
    if len(funcs) > limit:
        lines.append(f"| | | | | ... {len(funcs) - limit} smaller groups |")
    lines.append("")
    lines.append("### Repeated token runs")
    lines.append("")
    lines.append("| # | copies | lines | owners | sites |")
    lines.append("| ---: | ---: | ---: | --- | --- |")
    for i, g in enumerate(wins[:limit], 1):
        sites = "<br>".join(s.label() for s in g)
        lines.append(
            f"| W{i} | {len(g)} | {max(s.lines for s in g)} | {_owners(g)} | {sites} |"
        )
    if len(wins) > limit:
        lines.append(f"| | | | | ... {len(wins) - limit} smaller groups |")
    lines.append("")
    lines.append("### Copied literal tables")
    lines.append("")
    lines.append("| # | copies | lines each | owners | sites |")
    lines.append("| ---: | ---: | ---: | --- | --- |")
    for i, g in enumerate(tables[:limit], 1):
        sites = "<br>".join(s.label() for s in g)
        lines.append(f"| T{i} | {len(g)} | {g[0].lines} | {_owners(g)} | {sites} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--paths", nargs="*", default=list(DEFAULT_PATHS))
    ap.add_argument("--min-lines", type=int, default=4)
    ap.add_argument("--window", type=int, default=80)
    ap.add_argument("--limit", type=int, default=60)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rev", help="scan this git revision instead of the working tree")
    ns = ap.parse_args(argv)
    files: list[Path | tuple[str, str]] = (
        list(iter_git_files(ns.rev, ns.paths)) if ns.rev else list(iter_files(ns.paths))
    )
    funcs = scan_functions(files, min_lines=ns.min_lines)
    wins = scan_windows(files, window=ns.window)
    tables = scan_tables(files)
    if ns.json:
        def enc(gs: list[list[Site]]) -> list[list[dict[str, object]]]:
            return [
                [
                    {
                        "path": s.path,
                        "start": s.start,
                        "end": s.end,
                        "name": s.name,
                        "owner": owner_of(s.path),
                    }
                    for s in g
                ]
                for g in gs
            ]
        json.dump({"functions": enc(funcs), "windows": enc(wins), "tables": enc(tables)}, sys.stdout, indent=1)
        print()
    else:
        print(render_markdown(funcs, wins, limit=ns.limit, tables=tables))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
