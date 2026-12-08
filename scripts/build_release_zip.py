#!/usr/bin/env python3
"""Build a self-contained HACS release zip with ``custom_components/unihome`` at the zip root.

HACS (``zip_release`` in hacs.json) unpacks the zip into ``custom_components/unihome``.
To ensure offline, China-network, and ARM-box installations work without downloading source
archives from GitHub via pip, the pure-Python ``unihome`` core package is bundled inside
``_lib/unihome/`` and added to ``sys.path`` by ``_bootstrap.py``.

Usage: build_release_zip.py --tag v0.1.1 [--out dist/unihome.zip]
"""
from __future__ import annotations

import argparse
import ast
import gzip
import io
import json
import re
import sys
import tokenize
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "unihome"
CORE_PKG = ROOT / "unihome"
CORE_REQUIREMENTS = ("cryptography>=41", "aiohttp>=3.9")
_SKIP_DIRS = {"__pycache__", ".pytest_cache", "_lib"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store", "demo.html"}
_SKIP_CORE_NAMES = {".DS_Store", "README.md"}
_SKIP_CORE_TOP_DIRS = {"daemon"}
_SKIP_CORE_RELS = {"cli/main.py", "cli/__main__.py"}
_GZ_CONVERT_JSON = frozenset({
    "_lib/unihome/core/customizes/data/miot_customizes.json",
    "_lib/unihome/core/customizes/data/miio2miot.json",
    "_lib/unihome/core/customizes/data/spec_patches.json",
})
_KEEP_DOC_PY = frozenset({"_lib/unihome/core/customizes/importer.py"})
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)  # same bytes for the same input
_LEGAL_FILES: tuple[tuple[Path, str], ...] = (
    (ROOT / "LICENSE", "LICENSE"),
    (ROOT / "third_party" / "miot" / "LICENSE", "third_party/miot/LICENSE"),
    (ROOT / "third_party" / "miot" / "NOTICE.md", "third_party/miot/NOTICE.md"),
    (ROOT / "third_party" / "xg3" / "LICENSE.md", "third_party/xg3/LICENSE.md"),
    (ROOT / "third_party" / "xg3" / "NOTICE.md", "third_party/xg3/NOTICE.md"),
)

_REGEX_AFTER = frozenset("=(:,[!&|?{};~^+-*%<>")
_REGEX_WORDS = frozenset({
    "return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "else", "do", "yield", "await",
})
_NO_SPACE_BEFORE = frozenset(".,;:)]}?&|+-*/%=<>!^~")
_NO_SPACE_AFTER = frozenset(".,;:([{?&|+-*/%=<>!^~")


def _minify_css(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"\s+", " ", css)
    css = re.sub(r"\s*([{}:;,>~+])\s*", r"\1", css)
    css = css.replace(";}", "}")
    return re.sub(
        r"calc\(([^)]+)\)",
        lambda m: "calc(" + re.sub(r"(?<=[\w%)])([+-])(?=[\w(])", r" \1 ", m.group(1)) + ")",
        css,
    ).strip()


def minify_js(src: str) -> str:
    """Losslessly minify vanilla JS and embedded CSS while preserving ASI, regexes, and templates."""
    out: list[str] = []
    i, n = 0, len(src)
    last_sig = ""
    last_word = ""
    while i < n:
        ch = src[i]
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == ch:
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            last_sig, last_word = ch, ""
            i = j
            continue
        if ch == "`":
            tail = "".join(out[-6:])
            is_css = bool(re.search(r"\bCSS\s*=\s*$", tail))
            j = i + 1
            depth = 0
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if depth == 0 and src[j] == "`":
                    j += 1
                    break
                if src[j] == "$" and j + 1 < n and src[j + 1] == "{":
                    depth += 1
                    j += 2
                    continue
                if depth > 0:
                    if src[j] == "{":
                        depth += 1
                    elif src[j] == "}":
                        depth -= 1
                j += 1
            tok = src[i:j]
            if is_css and "${" not in tok:
                tok = "`" + _minify_css(tok[1:-1]) + "`"
            elif "${" not in tok and "\n" in tok and "<" in tok and not any(
                tag in tok.lower() for tag in ("<pre", "<code", "<textarea")
            ):
                inner = re.sub(r">\s+<", "><", tok[1:-1])
                inner = re.sub(r"\n[ \t]+", "\n", inner)
                tok = "`" + inner + "`"
            out.append(tok)
            last_sig, last_word = "`", ""
            i = j
            continue
        if ch == "/" and i + 1 < n:
            nxt = src[i + 1]
            if nxt == "/":
                j = src.find("\n", i + 2)
                i = n if j == -1 else j
                continue
            if nxt == "*":
                j = src.find("*/", i + 2)
                i = n if j == -1 else j + 2
                if out and out[-1] not in ("\n", " "):
                    out.append(" ")
                continue
            if last_sig == "" or last_sig in _REGEX_AFTER or last_word in _REGEX_WORDS:
                j = i + 1
                in_class = False
                while j < n:
                    c2 = src[j]
                    if c2 == "\\":
                        j += 2
                        continue
                    if c2 == "[":
                        in_class = True
                    elif c2 == "]":
                        in_class = False
                    elif c2 == "/" and not in_class:
                        j += 1
                        while j < n and src[j].isalpha():
                            j += 1
                        break
                    elif c2 == "\n":
                        break
                    j += 1
                out.append(src[i:j])
                last_sig, last_word = "/", ""
                i = j
                continue
        if ch == "\n":
            j = i + 1
            while j < n and src[j] in " \t\r\n":
                j += 1
            if out and out[-1] != "\n":
                out.append("\n")
            i = j
            continue
        if ch in " \t\r":
            j = i + 1
            while j < n and src[j] in " \t\r":
                j += 1
            if out and out[-1] not in ("\n", " "):
                prev_c = out[-1][-1]
                nxt_c = src[j] if j < n else ""
                if nxt_c and nxt_c != "\n":
                    need = False
                    if (prev_c.isalnum() or prev_c in "_$") and (nxt_c.isalnum() or nxt_c in "_$"):
                        need = True
                    elif prev_c == nxt_c and prev_c in "+-/":
                        need = True
                    elif (prev_c == "/" and nxt_c == "*") or (prev_c == "!" and nxt_c == "="):
                        need = True
                    elif prev_c in "+-" and nxt_c in "+-":
                        need = True
                    elif prev_c in ("'", '"', "`") and nxt_c in ("'", '"', "`"):
                        need = True
                    elif prev_c not in _NO_SPACE_AFTER and nxt_c not in _NO_SPACE_BEFORE:
                        need = True
                    if need:
                        out.append(" ")
            i = j
            continue
        if ch.isalnum() or ch in "_$":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in "_$"):
                j += 1
            w = src[i:j]
            out.append(w)
            last_word, last_sig = w, w[-1]
            i = j
            continue
        out.append(ch)
        last_sig, last_word = ch, ""
        i += 1
    return "".join(out).strip() + "\n"


def strip_python(src: str) -> str:
    """Strip comments, standalone docstrings, and blank lines using exact source spans."""
    tree = ast.parse(src)
    doc_nodes: set[tuple[int, int, int, int]] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if len(node.body) > 1 and isinstance(node.body[0], ast.Expr):
                val = node.body[0].value
                if isinstance(val, ast.Constant) and isinstance(val.value, str):
                    doc_nodes.add((
                        node.body[0].lineno,
                        node.body[0].col_offset,
                        node.body[0].end_lineno,
                        node.body[0].end_col_offset,
                    ))
    offs = [0]
    for ln in src.splitlines(keepends=True):
        offs.append(offs[-1] + len(ln))
    cuts: list[tuple[int, int]] = []
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            if tok.start[0] <= 2 and "coding" in tok.string:
                continue
            cuts.append((offs[tok.start[0] - 1] + tok.start[1], offs[tok.end[0] - 1] + tok.end[1]))
        elif tok.type == tokenize.STRING and (
            tok.start[0], tok.start[1], tok.end[0], tok.end[1]
        ) in doc_nodes:
            cuts.append((offs[tok.start[0] - 1] + tok.start[1], offs[tok.end[0] - 1] + tok.end[1]))
    buf: list[str] = []
    prev = 0
    for s, e in sorted(cuts):
        if s > prev:
            buf.append(src[prev:s])
        prev = max(prev, e)
    buf.append(src[prev:])
    cleaned = "".join(buf)
    str_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(cleaned).readline):
        if tok.type == tokenize.STRING and tok.start[0] != tok.end[0]:
            str_lines.update(range(tok.start[0], tok.end[0] + 1))
    out_lines: list[str] = []
    for idx, ln in enumerate(cleaned.splitlines(), 1):
        if idx in str_lines:
            out_lines.append(ln)
        else:
            s = ln.rstrip()
            if s:
                out_lines.append(s)
    res = "\n".join(out_lines) + "\n"
    ast.parse(res)
    return res


def manifest_version() -> str:
    return json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))["version"]


def stamped_manifest(tag: str) -> str:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    if tag != f"v{manifest['version']}":
        raise SystemExit(f"tag {tag} does not match manifest version v{manifest['version']}")
    reqs = list(manifest.get("requirements", []))
    for dep in CORE_REQUIREMENTS:
        if dep not in reqs:
            reqs.append(dep)
    manifest["requirements"] = reqs
    return json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))


def _collect(
    base: Path,
    prefix: str = "",
    *,
    skip_names: set[str] | None = None,
    skip_top_dirs: set[str] | None = None,
    skip_rels: set[str] | None = None,
) -> list[tuple[Path, str]]:
    bad_names = _SKIP_NAMES if skip_names is None else skip_names
    out: list[tuple[Path, str]] = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        rel_posix = rel.as_posix()
        if not p.is_file() or _SKIP_DIRS & set(rel.parts):
            continue
        if skip_top_dirs and rel.parts[0] in skip_top_dirs:
            continue
        if skip_rels and rel_posix in skip_rels:
            continue
        if p.suffix in _SKIP_SUFFIXES or p.name in bad_names:
            continue
        arcname = f"{prefix}/{rel_posix}" if prefix else rel_posix
        out.append((p, arcname))
    return out


def _entries() -> list[tuple[Path, str]]:
    entries = _collect(INTEGRATION) + _collect(
        CORE_PKG,
        "_lib/unihome",
        skip_names=_SKIP_CORE_NAMES,
        skip_top_dirs=_SKIP_CORE_TOP_DIRS,
        skip_rels=_SKIP_CORE_RELS,
    )
    for src, arcname in _LEGAL_FILES:
        if not src.is_file():
            raise FileNotFoundError(f"required legal file missing: {src}")
        entries.append((src, arcname))
    return entries


def files() -> list[Path]:
    return [p for p, _ in _entries()]


def _transform_entry(p: Path, name: str, manifest_text: str) -> tuple[str, bytes, int]:
    if name == "manifest.json":
        return name, manifest_text.encode("utf-8"), zipfile.ZIP_DEFLATED
    data = p.read_bytes()
    if name in _GZ_CONVERT_JSON:
        compact = json.dumps(json.loads(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return f"{name}.gz", gzip.compress(compact, compresslevel=9, mtime=0), zipfile.ZIP_STORED
    if name.endswith((".gz", ".png")):
        return name, data, zipfile.ZIP_STORED
    if name.endswith(".json"):
        compact = json.dumps(json.loads(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return name, compact, zipfile.ZIP_DEFLATED
    if name.endswith(".js") and name.startswith("frontend/"):
        return name, minify_js(data.decode("utf-8")).encode("utf-8"), zipfile.ZIP_DEFLATED
    if name.endswith(".py") and name not in _KEEP_DOC_PY:
        return name, strip_python(data.decode("utf-8")).encode("utf-8"), zipfile.ZIP_DEFLATED
    return name, data, zipfile.ZIP_DEFLATED


def build(tag: str, out: Path) -> Path:
    manifest = stamped_manifest(tag)
    entries = _entries()
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p, name in entries:
            arcname, data, ctype = _transform_entry(p, name, manifest)
            info = zipfile.ZipInfo(arcname, _FIXED_TIME)
            info.compress_type = ctype
            info.external_attr = 0o644 << 16
            if ctype == zipfile.ZIP_DEFLATED:
                z.writestr(info, data, compresslevel=9)
            else:
                z.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True, help="release tag, for example v0.1.1")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "unihome.zip")
    args = ap.parse_args(argv)
    out = build(args.tag, args.out)
    print(f"{out} ({out.stat().st_size} bytes, {len(files())} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
