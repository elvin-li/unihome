#!/usr/bin/env python3
"""Build a self-contained HACS release zip with ``custom_components/unihome`` at the zip root.

HACS (``zip_release`` in hacs.json) unpacks the zip into ``custom_components/unihome``.
To ensure offline, China-network, and ARM-box installations work without downloading source
archives from GitHub via pip, the pure-Python ``unihome`` core package is bundled inside
``_lib/unihome/`` and added to ``sys.path`` by ``_bootstrap.py``.

Usage: build_release_zip.py --tag v0.1.1 [--out dist/unihome.zip] [--native all|none|TAG,...]
                            [--split-dir dist] [--slim-universal] [--wheel-req REQ]
"""
from __future__ import annotations



import argparse
import ast
import bisect
import gzip
import io
import json
import keyword
import re
import sys
import tokenize
import warnings
import zipfile
from collections.abc import Callable
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "unihome"
CORE_PKG = ROOT / "unihome"
CORE_REQUIREMENTS = ("cryptography>=41", "aiohttp>=3.9")
_SKIP_DIRS = {"__pycache__", ".pytest_cache", "_lib"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}
_SKIP_NAMES = {".DS_Store", "demo.html", "strings.json", "device_icons.json", "logo.svg"}
_SKIP_CORE_NAMES = {".DS_Store", "README.md"}
_SKIP_CORE_TOP_DIRS = {"daemon"}
_SKIP_CORE_RELS = {
    "cli/main.py",
    "cli/__main__.py",
    "cli/migrate_cli.py",
    "core/customizes/importer.py",
}
_GZ_CONVERT_JSON = frozenset({
    "_lib/unihome/core/customizes/data/miot_customizes.json",
    "_lib/unihome/core/customizes/data/miio2miot.json",
    "_lib/unihome/core/customizes/data/spec_patches.json",
})
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)  # same bytes for the same input
_LEGAL_FILES: tuple[tuple[Path, str], ...] = (
    (ROOT / "LICENSE", "LICENSE"),
    (ROOT / "third_party" / "miot" / "LICENSE", "third_party/miot/LICENSE"),
    (ROOT / "third_party" / "miot" / "NOTICE.md", "third_party/miot/NOTICE.md"),
    (ROOT / "third_party" / "xg3" / "LICENSE.md", "third_party/xg3/LICENSE.md"),
    (ROOT / "third_party" / "xg3" / "NOTICE.md", "third_party/xg3/NOTICE.md"),
)
_FSTRING_START = getattr(tokenize, "FSTRING_START", -2)
_FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", -1)
_FSTRING_END = getattr(tokenize, "FSTRING_END", -2)
_REGEX_AFTER = frozenset("=(:,[!&|?{};~^+-*%<>")
_REGEX_WORDS = frozenset({
    "return", "case", "throw", "in", "of", "typeof", "void", "delete", "new", "else", "do", "yield", "await",
})
_NO_SPACE_BEFORE = frozenset(".,;:([{)]}?&|+-*/%=<>!^~")
_NO_SPACE_AFTER = frozenset(".,;:([{)]}?&|+-*/%=<>!^~")
_CSS_MATH_FN_RE = re.compile(r"\b(?:calc|min|max|clamp)\(")
def _fix_calc_spaces(css: str) -> str:
    """Restore spacing around binary '+' inside calc/min/max/clamp(...) without corrupting '--*' tokens."""
    out: list[str] = []
    i, n = 0, len(css)
    while i < n:
        m = _CSS_MATH_FN_RE.search(css, i)
        if m is None:
            out.append(css[i:])
            break
        pos, open_end = m.start(), m.end()
        fn_head = css[pos:open_end]
        out.append(css[i:pos])
        j, depth = open_end, 1
        while j < n and depth > 0:
            if css[j] == "(":
                depth += 1
            elif css[j] == ")":
                depth -= 1
            j += 1
        expr = css[open_end : j - 1] if depth == 0 else css[open_end:]
        fixed = re.sub(r"(?<=[\w%)])\+(?=[\w(.+-])", " + ", expr)
        out.append(f"{fn_head}{fixed}{')' if depth == 0 else ''}")
        i = j
    return "".join(out)
def _minify_css(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"\s+", " ", css)
    css = re.sub(r"\s*([{}:;,>~+])\s*", r"\1", css)
    css = css.replace(";}", "}")
    return _fix_calc_spaces(css).strip()
_PRE_TAG_RE = re.compile(r"(<(?:pre|textarea)\b[^>]*>.*?</(?:pre|textarea)>)", re.S | re.I)
def _minify_html_static(chunk: str) -> str:
    parts = _PRE_TAG_RE.split(chunk)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
            continue
        p = re.sub(
            r"<style\b([^>]*)>(.*?)</style>",
            lambda m: f"<style{m.group(1)}>{_minify_css(m.group(2))}</style>",
            part,
            flags=re.S | re.I,
        )
        p = re.sub(r">[ \t]*\n\s*<", "><", p)
        p = re.sub(r">\s*\n[ \t]*$", ">", p)
        p = re.sub(r"^\s*\n[ \t]*<", "<", p)
        p = re.sub(r"\s*\n[ \t]*", " ", p)
        out.append(re.sub(r"[ \t]{2,}", " ", p))
    return "".join(out)
def _scan_quoted(src: str, pos: int, n: int) -> int:
    q = src[pos]
    pos += 1
    while pos < n:
        c = src[pos]
        if c == "\\":
            pos += 2
            continue
        if c == q or c in ("\r", "\n"):
            return pos + 1
        pos += 1
    return pos
def _scan_tpl_expr(src: str, pos: int, n: int) -> int:
    """Scan a ``${...}`` template interpolation starting right after ``${``."""
    depth = 1
    while pos < n and depth > 0:
        c = src[pos]
        if c == "\\":
            pos += 2
            continue
        if c in ("'", '"'):
            pos = _scan_quoted(src, pos, n)
            continue
        if c == "`":
            pos = _scan_tpl(src, pos, n)
            continue
        if c == "/" and pos + 1 < n:
            nxt = src[pos + 1]
            if nxt == "/":
                nl = src.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
                continue
            if nxt == "*":
                end = src.find("*/", pos + 2)
                pos = n if end == -1 else end + 2
                continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        pos += 1
    return pos
def _scan_tpl(src: str, pos: int, n: int) -> int:
    """Scan a JS template literal starting at the opening backtick ``pos``."""
    pos += 1
    while pos < n:
        c = src[pos]
        if c == "\\":
            pos += 2
            continue
        if c == "`":
            return pos + 1
        if c == "$" and pos + 1 < n and src[pos + 1] == "{":
            pos = _scan_tpl_expr(src, pos + 2, n)
            continue
        pos += 1
    return pos
def _minify_tpl(
    tok: str,
    static_fn: Callable[[str], str],
    *,
    preserve_edge_space: bool = False,
) -> str:
    inner = tok[1:-1]
    out: list[str] = ["`"]
    i, n = 0, len(inner)
    seg_start = 0

    def _emit_static(seg: str, *, before_expr: bool, after_expr: bool) -> str:
        res = static_fn(seg)
        if not preserve_edge_space or not res:
            return res
        if after_expr and seg[:1].isspace() and res[:1] not in (" ", "\t", "\n") and (
            res[0].isalnum() or res[0] in "#._-"
        ):
            res = " " + res
        if before_expr and seg[-1:].isspace() and res[-1:] not in (" ", "\t", "\n") and (
            res[-1].isalnum() or res[-1] in "%)"
        ):
            res = res + " "
        return res

    while i < n:
        if inner[i] == "\\":
            i += 2
            continue
        if inner[i] == "$" and i + 1 < n and inner[i + 1] == "{":
            if i > seg_start:
                out.append(
                    _emit_static(inner[seg_start:i], before_expr=True, after_expr=seg_start > 0)
                )
            expr_start = i
            i = _scan_tpl_expr(inner, i + 2, n)
            if i > expr_start + 2 and inner[i - 1] == "}":
                minified = minify_js(inner[expr_start + 2 : i - 1]).rstrip("\n")
                out.append(f"${{{minified}}}" if minified else inner[expr_start:i])
            else:
                out.append(inner[expr_start:i])
            seg_start = i
            continue
        i += 1
    if n > seg_start:
        out.append(_emit_static(inner[seg_start:n], before_expr=False, after_expr=seg_start > 0))
    out.append("`")
    return "".join(out)
def _minify_html_tpl(tok: str) -> str:
    return _minify_tpl(tok, _minify_html_static)
def _parse_js_str_dict(src: str) -> dict[str, str] | None:
    """Parse a flat JS object literal mapping string keys to string values."""
    s = src.strip()
    if not s.startswith("{") or not s.endswith("}"):
        return None
    out: dict[str, str] = {}
    i, n = 1, len(s) - 1

    def _skip_ws_comm(pos: int) -> int:
        while pos < n:
            if s[pos] in " \t\r\n":
                pos += 1
            elif s.startswith("//", pos):
                nl = s.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
            elif s.startswith("/*", pos):
                end = s.find("*/", pos + 2)
                pos = n if end == -1 else end + 2
            else:
                break
        return pos

    def _read_str(pos: int) -> tuple[str, int] | None:
        q = s[pos]
        pos += 1
        buf: list[str] = []
        while pos < n:
            c = s[pos]
            if c == "\\":
                if pos + 1 >= n:
                    return None
                esc = s[pos + 1]
                if esc == "n":
                    buf.append("\n")
                elif esc == "r":
                    buf.append("\r")
                elif esc == "t":
                    buf.append("\t")
                elif esc == "u" and pos + 5 < n:
                    try:
                        buf.append(chr(int(s[pos + 2 : pos + 6], 16)))
                    except ValueError:
                        return None
                    pos += 6
                    continue
                else:
                    buf.append(esc)
                pos += 2
                continue
            if c == q:
                return "".join(buf), pos + 1
            buf.append(c)
            pos += 1
        return None

    while True:
        i = _skip_ws_comm(i)
        if i >= n:
            return out
        if s[i] in ('"', "'"):
            rk = _read_str(i)
            if rk is None:
                return None
            key, i = rk
        elif s[i].isalpha() or s[i] in "_$":
            j = i + 1
            while j < n and (s[j].isalnum() or s[j] in "_$"):
                j += 1
            key, i = s[i:j], j
        else:
            return None
        i = _skip_ws_comm(i)
        if i >= n or s[i] != ":":
            return None
        i = _skip_ws_comm(i + 1)
        if i >= n or s[i] not in ('"', "'"):
            return None
        rv = _read_str(i)
        if rv is None:
            return None
        val, i = rv
        out[key] = val
        i = _skip_ws_comm(i)
        if i < n and s[i] == ",":
            i += 1
def _extract_en_keys(src: str) -> tuple[str, ...]:
    m = re.search(r"\ben\s*:\s*\{", src)
    if m is None:
        m_k = re.search(r'\bK\s*=\s*"([^"]+)"\.split\(\s*" "\s*\)', src)
        return tuple(m_k.group(1).split(" ")) if m_k is not None else ()
    start = m.end() - 1
    i, n, depth = start, len(src), 0
    while i < n:
        c = src[i]
        if c in ('"', "'"):
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                    continue
                if src[i] == c:
                    i += 1
                    break
                i += 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                parsed = _parse_js_str_dict(src[start : i + 1])
                return tuple(parsed) if parsed else ()
        i += 1
    return ()
def pack_locale_module(src: str, en_keys: tuple[str, ...]) -> str | None:
    """Repack ``export default { ... }`` locale dicts into positional value arrays."""
    if not en_keys:
        return None
    body = re.sub(r"^\s*(?://[^\n]*\n\s*)*export\s+default\s+", "", src.strip())
    body = body.rstrip("; \t\r\n")
    parsed = _parse_js_str_dict(body)
    if parsed is None or not (set(parsed) <= set(en_keys)):
        return None
    arr = [parsed.get(k) for k in en_keys]
    while arr and arr[-1] is None:
        arr.pop()
    return f"export default{json.dumps(arr, ensure_ascii=False, separators=(',', ':'))}\n"
def _locale_key_tables() -> tuple[tuple[str, ...], tuple[str, ...]]:
    fe = INTEGRATION / "frontend"
    ui_keys = _extract_en_keys((fe / "i18n.js").read_text(encoding="utf-8"))
    ai_keys = _extract_en_keys((fe / "ai-i18n.js").read_text(encoding="utf-8"))
    return ui_keys, ai_keys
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
            is_css = bool(re.search(r"\b(?:[A-Z0-9_]*CSS|[A-Z0-9_]*STYLES?)\s*=\s*$", tail))
            j = _scan_tpl(src, i, n)
            tok = src[i:j]
            if is_css:
                tok = (
                    _minify_tpl(tok, _minify_css, preserve_edge_space=True)
                    if "${" in tok
                    else "`" + _minify_css(tok[1:-1]) + "`"
                )
            elif re.search(r"</?[a-zA-Z][\w:-]*[\s>/]", tok):
                tok = _minify_html_tpl(tok)
            elif "${" in tok:
                tok = _minify_tpl(tok, lambda s: s)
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
            last_tok = out[-1] if out else ""
            skip_nl = last_sig in ("(", "[", "=", "?", ":", "&", "|", "!", ",", ";", "{") or last_tok.endswith("=>")
            if out and out[-1] != "\n" and not skip_nl:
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
                if nxt_c and nxt_c != "\n" and (
                    ((prev_c.isalnum() or prev_c in "_$") and (nxt_c.isalnum() or nxt_c in "_$"))
                    or (prev_c == nxt_c and prev_c in "+-/")
                    or (prev_c == "/" and nxt_c == "*")
                    or (prev_c == "!" and nxt_c == "=")
                    or (prev_c in "+-" and nxt_c in "+-")
                    or (prev_c in ("'", '"', "`") and nxt_c in ("'", '"', "`"))
                    or (prev_c not in _NO_SPACE_AFTER and nxt_c not in _NO_SPACE_BEFORE)
                ):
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
def _ast_col_char(lines: list[str], offs: list[int], lineno: int, col_bytes: int) -> int:
    ln = lines[lineno - 1]
    char_col = col_bytes if ln.isascii() else len(ln.encode("utf-8")[:col_bytes].decode("utf-8"))
    return offs[lineno - 1] + char_col
def _strip_fn_annotations(
    tree: ast.AST,
    lines: list[str],
    offs: list[int],
    tokens: list[tokenize.TokenInfo],
) -> list[tuple[int, int, str]]:
    """Collect safe parameter/return annotation cuts for ``from __future__ import annotations`` modules."""
    cuts: list[tuple[int, int, str]] = []
    ret_starts: set[int] = set()
    dc_classes: set[int] = set()
    has_annotations_ref = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "__annotations__":
            has_annotations_ref = True
        if isinstance(node, ast.ClassDef):
            is_dc = any(
                (isinstance(d, ast.Name) and d.id == "dataclass")
                or (isinstance(d, ast.Attribute) and d.attr == "dataclass")
                or (
                    isinstance(d, ast.Call)
                    and (
                        (isinstance(d.func, ast.Name) and d.func.id == "dataclass")
                        or (isinstance(d.func, ast.Attribute) and d.func.attr == "dataclass")
                    )
                )
                for d in node.decorator_list
            )
            is_typed = any(
                (isinstance(b, ast.Name) and b.id in ("TypedDict", "NamedTuple", "Protocol"))
                or (isinstance(b, ast.Attribute) and b.attr in ("TypedDict", "NamedTuple", "Protocol"))
                for b in node.bases
            )
            if is_dc or is_typed:
                dc_classes.add(id(node))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
            node.args.vararg,
            node.args.kwarg,
        ):
            if (
                arg is not None
                and arg.annotation is not None
                and arg.end_lineno is not None
                and arg.end_col_offset is not None
            ):
                s = _ast_col_char(lines, offs, arg.lineno, arg.col_offset) + len(arg.arg)
                e = _ast_col_char(lines, offs, arg.end_lineno, arg.end_col_offset)
                if e > s:
                    cuts.append((s, e, ""))
        if node.returns is not None:
            ret_starts.add(_ast_col_char(lines, offs, node.returns.lineno, node.returns.col_offset))
    if ret_starts:
        for i, tok in enumerate(tokens):
            if tok.type == tokenize.OP and tok.string == "->":
                depth = 0
                hit_ret = False
                for tk in tokens[i + 1 :]:
                    k_off = offs[tk.start[0] - 1] + tk.start[1]
                    if k_off in ret_starts:
                        hit_ret = True
                    if tk.type == tokenize.OP:
                        if tk.string in "([{":
                            depth += 1
                        elif tk.string in ")]}":
                            depth -= 1
                        elif tk.string == ":" and depth == 0 and hit_ret:
                            cuts.append((offs[tok.start[0] - 1] + tok.start[1], k_off, ""))
                            break
    eq_offs = [offs[tk.start[0] - 1] + tk.start[1] for tk in tokens if tk.type == tokenize.OP and tk.string == "="]
    if not has_annotations_ref:
        def _walk_ann(stmts: list[ast.stmt], in_dc: bool = False, in_cls: bool = False) -> None:
            for stmt in stmts:
                if isinstance(stmt, ast.ClassDef):
                    _walk_ann(stmt.body, in_dc or id(stmt) in dc_classes, True)
                elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _walk_ann(stmt.body, False, False)
                elif isinstance(stmt, ast.AnnAssign):
                    if not in_dc and stmt.value is not None:
                        if (
                            stmt.target.end_lineno is not None
                            and stmt.target.end_col_offset is not None
                            and stmt.annotation.end_lineno is not None
                            and stmt.annotation.end_col_offset is not None
                        ):
                            s = _ast_col_char(lines, offs, stmt.target.end_lineno, stmt.target.end_col_offset)
                            ann_e = _ast_col_char(lines, offs, stmt.annotation.end_lineno, stmt.annotation.end_col_offset)
                            eq_idx = bisect.bisect_left(eq_offs, ann_e)
                            if eq_idx < len(eq_offs) and eq_offs[eq_idx] > s:
                                cuts.append((s, eq_offs[eq_idx], ""))
                    elif (
                        not in_dc
                        and stmt.value is None
                        and stmt.end_lineno is not None
                        and stmt.end_col_offset is not None
                    ):
                        s = _ast_col_char(lines, offs, stmt.lineno, stmt.col_offset)
                        e = _ast_col_char(lines, offs, stmt.end_lineno, stmt.end_col_offset)
                        if e > s:
                            cuts.append((s, e, "pass" if len(stmts) == 1 else ""))
                for child_list_name in ("body", "orelse", "finalbody"):
                    child = getattr(stmt, child_list_name, None)
                    if isinstance(child, list) and not isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        _walk_ann(child, in_dc, in_cls)
                if isinstance(stmt, ast.Try):
                    for h in stmt.handlers:
                        _walk_ann(h.body, in_dc, in_cls)

        if isinstance(tree, ast.Module):
            _walk_ann(tree.body)
    return cuts
def _compact_py_tokens(src: str, expected_dump: str, *, reindent: bool = False) -> str:
    """Drop redundant whitespace and optionally 1-space indent Python while verifying AST & warning equivalence."""
    lines = src.splitlines(keepends=True)
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    drop_comma_idx: set[int] = set()
    scan_fdepth = 0
    stack: list[list[int | str | bool]] = []
    for idx, t in enumerate(toks):
        tt = t.type
        if tt == _FSTRING_START:
            scan_fdepth += 1
            continue
        if tt == _FSTRING_END:
            scan_fdepth = max(0, scan_fdepth - 1)
            continue
        if scan_fdepth > 0 or tt != tokenize.OP:
            continue
        if t.string in "([{":
            prev_sig = None
            k = idx - 1
            while k >= 0:
                if toks[k].type not in (
                    tokenize.NL,
                    tokenize.NEWLINE,
                    tokenize.INDENT,
                    tokenize.DEDENT,
                    tokenize.ENCODING,
                ):
                    prev_sig = toks[k]
                    break
                k -= 1
            is_call_or_def = t.string == "(" and prev_sig is not None and (
                (prev_sig.type == tokenize.NAME and not keyword.iskeyword(prev_sig.string))
                or (prev_sig.type == tokenize.OP and prev_sig.string in (")", "]"))
            )
            stack.append([t.string, 0, is_call_or_def, -1])
        elif t.string == "," and stack:
            stack[-1][1] += 1
            stack[-1][3] = idx
        elif t.string in ")]}" and stack:
            kind, commas, is_call_or_def, last_comma = stack.pop()
            j = idx - 1
            while j >= 0 and toks[j].type in (tokenize.NL, tokenize.NEWLINE):
                j -= 1
            if j == last_comma and (kind in ("[", "{") or is_call_or_def or commas >= 2):
                drop_comma_idx.add(last_comma)
    out: list[str] = []
    depth = 0
    fdepth = 0
    prev: tokenize.TokenInfo | None = None
    at_sol = True
    for idx, t in enumerate(toks):
        if idx in drop_comma_idx:
            continue
        tt = t.type
        if tt in (tokenize.ENCODING, tokenize.ENDMARKER):
            continue
        if tt == tokenize.INDENT:
            depth += 1
            if not reindent:
                prev = t
            continue
        if tt == tokenize.DEDENT:
            depth = max(0, depth - 1)
            if not reindent:
                prev = t
            continue
        if tt in (tokenize.NEWLINE, tokenize.NL):
            out.append("\n")
            at_sol = True
            prev = t
            continue
        cur_start = offs[t.start[0] - 1] + t.start[1]
        cur_end = offs[t.end[0] - 1] + t.end[1]
        tok_txt = src[cur_start:cur_end] if tt == _FSTRING_MIDDLE else t.string
        if at_sol:
            if fdepth == 0:
                out.append(" " * depth if reindent else " " * t.start[1])
            elif prev is not None:
                prev_end = offs[prev.end[0] - 1] + prev.end[1]
                if cur_start > prev_end:
                    out.append(src[prev_end:cur_start])
            at_sol = False
        elif prev is not None and prev.type not in (
            tokenize.NEWLINE,
            tokenize.NL,
            tokenize.INDENT,
            tokenize.DEDENT,
        ):
            if fdepth > 0:
                prev_end = offs[prev.end[0] - 1] + prev.end[1]
                if cur_start > prev_end:
                    out.append(src[prev_end:cur_start])
            else:
                ps, cs = prev.string, tok_txt
                if prev.end[0] != t.start[0] or prev.end[1] < t.start[1]:
                    p_word = ps[-1].isalnum() or ps[-1] == "_"
                    c_word = bool(cs) and (cs[0].isalnum() or cs[0] == "_")
                    p_quote = ps[-1] in "\"'"
                    c_quote = bool(cs) and cs[0] in "\"'"
                    if (
                        (p_word and (c_word or c_quote))
                        or (p_quote and (c_word or c_quote))
                        or (prev.type == tokenize.NUMBER and (c_word or cs.startswith(".")))
                        or (ps == "." and tt == tokenize.NUMBER)
                        or (ps[-1] in "+-" and cs[:1] in "+-")
                        or (ps == "=" and cs[:1] == "=")
                        or (ps in ("!", "<", ">", "*", "/", "%", "&", "|", "^", "~") and cs[:1] == "=")
                    ):
                        out.append(" ")
        if tt == _FSTRING_START:
            fdepth += 1
        elif tt == _FSTRING_END:
            fdepth = max(0, fdepth - 1)
        out.append(tok_txt)
        prev = t
    cand = "".join(out)
    if not cand.endswith("\n"):
        cand += "\n"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            if ast.dump(ast.parse(cand)) == expected_dump:
                return cand
    except (SyntaxError, Warning):
        pass
    return src
def _apply_cuts(src: str, cuts: list[tuple[int, int, str]]) -> str:
    buf: list[str] = []
    prev = 0
    for s, e, repl in sorted(cuts):
        if s > prev:
            buf.append(src[prev:s])
        if s >= prev:
            if repl:
                buf.append(repl)
            prev = e
    buf.append(src[prev:])
    return "".join(buf)
def _prune_unused_type_imports(src: str) -> str:
    """Drop top-level ``typing`` / ``collections.abc`` / ``types`` / ``__future__`` imports left unused after stripping annotations."""
    if "load_split_part" in src:
        return src
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src
    exported: set[str] = set()
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets)
        ) or (
            isinstance(n, ast.AnnAssign)
            and isinstance(n.target, ast.Name)
            and n.target.id == "__all__"
        ):
            val = n.value
            if (
                isinstance(val, (ast.List, ast.Tuple, ast.Set))
                and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in val.elts)
            ):
                exported.update(e.value for e in val.elts)  # type: ignore[misc]
            else:
                return src
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id == "__all__":
            return src
    loaded = {
        n.id for n in ast.walk(tree)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    } | exported
    has_any_ann = any(
        (isinstance(n, ast.arg) and n.annotation is not None)
        or (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.returns is not None)
        or isinstance(n, ast.AnnAssign)
        for n in ast.walk(tree)
    )
    lines = src.splitlines(keepends=True)
    changed = False
    repl_lines: dict[int, str] = {}
    drop_set: set[int] = set()
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.ImportFrom)
            and stmt.level == 0
            and stmt.module in ("typing", "collections.abc", "types", "__future__")
            and stmt.end_lineno is not None
        ):
            if stmt.module == "__future__":
                if not has_any_ann and len(stmt.names) == 1 and stmt.names[0].name == "annotations":
                    drop_set.update(range(stmt.lineno, stmt.end_lineno + 1))
                    changed = True
                continue
            if any(a.name == "*" for a in stmt.names):
                continue
            kept = [a for a in stmt.names if (a.asname or a.name) in loaded]
            if len(kept) == len(stmt.names):
                continue
            changed = True
            if not kept:
                drop_set.update(range(stmt.lineno, stmt.end_lineno + 1))
            else:
                parts = [f"{a.name} as {a.asname}" if a.asname else a.name for a in kept]
                if stmt.end_lineno > stmt.lineno:
                    drop_set.update(range(stmt.lineno + 1, stmt.end_lineno + 1))
                repl_lines[stmt.lineno] = f"from {stmt.module} import {','.join(parts)}\n"
    if not changed:
        return src
    cand = "".join(
        repl_lines[idx] if idx in repl_lines else ln
        for idx, ln in enumerate(lines, 1)
        if idx in repl_lines or idx not in drop_set
    ) or "\n"
    try:
        ast.parse(cand)
        return cand
    except SyntaxError:
        return src
def strip_python(src: str, *, prune_imports: bool = True) -> str:
    """Strip comments, standalone docstrings, type-only blocks, deferred annotations, and excess indentation."""
    tree = ast.parse(src)
    has_future_annotations = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )
    lines = src.splitlines(keepends=True)
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))

    cuts: list[tuple[int, int, str]] = []
    doc_nodes: dict[tuple[int, int, int, int], str] = {}
    stripped_tc_nodes: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
        ):
            val = node.body[0].value
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                sc = _ast_col_char(lines, offs, node.body[0].lineno, node.body[0].col_offset) - offs[node.body[0].lineno - 1]
                ec = _ast_col_char(lines, offs, node.body[0].end_lineno, node.body[0].end_col_offset) - offs[node.body[0].end_lineno - 1]
                repl = "pass" if len(node.body) == 1 and not isinstance(node, ast.Module) else ""
                doc_nodes[(node.body[0].lineno, sc, node.body[0].end_lineno, ec)] = repl
        if (
            has_future_annotations
            and isinstance(node, ast.If)
            and not node.orelse
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
            and node.end_lineno is not None
            and node.end_col_offset is not None
        ):
            cuts.append((
                _ast_col_char(lines, offs, node.lineno, node.col_offset),
                _ast_col_char(lines, offs, node.end_lineno, node.end_col_offset),
                "",
            ))
            for sub in ast.walk(node):
                stripped_tc_nodes.add(id(sub))

    if stripped_tc_nodes:
        # Remove `from typing import TYPE_CHECKING` only if no other reference exists outside stripped blocks.
        other_tc_refs = any(
            isinstance(n, ast.Name) and n.id == "TYPE_CHECKING" and id(n) not in stripped_tc_nodes
            for n in ast.walk(tree)
        )
        if not other_tc_refs:
            for node in tree.body:
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "typing"
                    and len(node.names) == 1
                    and node.names[0].name == "TYPE_CHECKING"
                    and node.names[0].asname is None
                    and node.end_lineno is not None
                    and node.end_col_offset is not None
                ):
                    cuts.append((
                        _ast_col_char(lines, offs, node.lineno, node.col_offset),
                        _ast_col_char(lines, offs, node.end_lineno, node.end_col_offset),
                        "",
                    ))

    tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            if tok.start[0] <= 2 and "coding" in tok.string:
                continue
            cuts.append((offs[tok.start[0] - 1] + tok.start[1], offs[tok.end[0] - 1] + tok.end[1], ""))
        elif tok.type == tokenize.STRING and (
            doc_repl := doc_nodes.get((tok.start[0], tok.start[1], tok.end[0], tok.end[1]))
        ) is not None:
            cuts.append((offs[tok.start[0] - 1] + tok.start[1], offs[tok.end[0] - 1] + tok.end[1], doc_repl))

    ann_cuts = _strip_fn_annotations(tree, lines, offs, tokens) if has_future_annotations else []
    cleaned = _apply_cuts(src, cuts + ann_cuts) if ann_cuts else _apply_cuts(src, cuts)
    try:
        ast.parse(cleaned)
    except SyntaxError:
        if not ann_cuts:
            return src
        cleaned = _apply_cuts(src, cuts)
        try:
            ast.parse(cleaned)
        except SyntaxError:
            return src
    if prune_imports:
        cleaned = _prune_unused_type_imports(cleaned)
    str_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(cleaned).readline):
        if tok.type in (tokenize.STRING, _FSTRING_MIDDLE) and tok.start[0] != tok.end[0]:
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
    res_tree = ast.parse(res)
    res_dump = ast.dump(res_tree)
    res_str_lines: set[int] = set()
    first_tok_depth: dict[int, int] = {}
    depth = 0
    for tok in tokenize.generate_tokens(io.StringIO(res).readline):
        if tok.type in (tokenize.STRING, _FSTRING_MIDDLE) and tok.start[0] != tok.end[0]:
            res_str_lines.update(range(tok.start[0], tok.end[0] + 1))
        if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING, tokenize.ENDMARKER):
            first_tok_depth.setdefault(tok.start[0], depth)
            if tok.type == tokenize.OP:
                if tok.string in "([{":
                    depth += 1
                elif tok.string in ")]}":
                    depth = max(0, depth - 1)
    res_lines = [
        ln if idx in res_str_lines or first_tok_depth.get(idx, 0) == 0 else ln.lstrip(" ")
        for idx, ln in enumerate(res.splitlines(), 1)
    ]
    merged_lines: list[str] = []
    for idx, ln in enumerate(res_lines, 1):
        if (
            merged_lines
            and idx not in res_str_lines
            and (idx - 1) not in res_str_lines
            and first_tok_depth.get(idx, 0) > 0
            and not merged_lines[-1].endswith("\\")
        ):
            prev = merged_lines[-1]
            cur = ln.lstrip(" ")
            sep = "" if (not prev or prev[-1] in "([{" or cur.startswith((")", "]", "}", ",", ":", "."))) else " "
            merged_lines[-1] = prev + sep + cur
        else:
            merged_lines.append(ln)
    if merged_lines != res_lines:
        candidate_joined = "\n".join(merged_lines) + "\n"
        try:
            if ast.dump(ast.parse(candidate_joined)) == res_dump:
                res_lines = merged_lines
        except SyntaxError:
            pass
    indents = [
        len(ln) - len(ln.lstrip(" "))
        for idx, ln in enumerate(res_lines, 1)
        if idx not in res_str_lines and ln and not ln.startswith("\t")
    ]
    for div in (4, 2, 1):
        if div > 1 and not (indents and all(n % div == 0 for n in indents)):
            continue
        compact = "\n".join(
            ln
            if idx in res_str_lines
            else (" " * ((len(ln) - len(ln.lstrip(" "))) // div) + ln.lstrip(" "))
            for idx, ln in enumerate(res_lines, 1)
        ) + "\n"
        try:
            if ast.dump(ast.parse(compact)) == res_dump:
                return _compact_py_tokens(compact, res_dump, reindent=True)
        except SyntaxError:
            pass
    return _compact_py_tokens(res, res_dump, reindent=True)
def manifest_version() -> str:
    return json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))["version"]
def stamped_manifest(tag: str, *, extra_requirements: tuple[str, ...] = ()) -> str:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    if tag != f"v{manifest['version']}":
        raise SystemExit(f"tag {tag} does not match manifest version v{manifest['version']}")
    reqs = list(manifest.get("requirements", []))
    for dep in (*CORE_REQUIREMENTS, *extra_requirements):
        if dep and dep not in reqs:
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
def _migrate_offline_deferred() -> bool:
    """Only skip cli/migrate_offline.py when cli/migrate_cmd.py does not import it at module top level."""
    cmd_py = CORE_PKG / "cli" / "migrate_cmd.py"
    if not cmd_py.is_file():
        return False
    tree = ast.parse(cmd_py.read_text(encoding="utf-8"))
    return not any(
        isinstance(n, ast.ImportFrom) and n.module == "migrate_offline"
        for n in tree.body
    )
def _is_native_binary_arcname(arcname: str) -> bool:
    return arcname.startswith("_native/") and arcname.endswith((".so", ".pyd"))
def _native_tag_from_filename(filename: str) -> str:
    for suffix in (".abi3.so", ".abi3.pyd", ".so", ".pyd"):
        if filename.endswith(suffix):
            return filename[: -len(suffix)]
    return Path(filename).stem
def split_zip_filename(native_tag: str) -> str:
    """Return the split release zip filename for a native arch tag."""
    slug = native_tag.replace("x86_64", "x86\x0064").replace("_", "-").replace("\x00", "_")
    return f"unihome-{slug}.zip"
def available_native_tags(integration_dir: Path | None = None) -> tuple[str, ...]:
    """Return sorted native binary tags currently staged under `_native/`."""
    native_dir = (integration_dir or INTEGRATION) / "_native"
    if not native_dir.is_dir():
        return ()
    return tuple(
        sorted(
            _native_tag_from_filename(p.name)
            for p in native_dir.iterdir()
            if p.is_file() and p.name.endswith((".so", ".pyd"))
        )
    )
def _entries(native_tags: tuple[str, ...] | None = None) -> list[tuple[Path, str]]:
    skip_core_rels = set(_SKIP_CORE_RELS)
    if _migrate_offline_deferred():
        skip_core_rels.add("cli/migrate_offline.py")
    entries = _collect(INTEGRATION) + _collect(
        CORE_PKG,
        "_lib/unihome",
        skip_names=_SKIP_CORE_NAMES,
        skip_top_dirs=_SKIP_CORE_TOP_DIRS,
        skip_rels=skip_core_rels,
    )
    if native_tags is not None:
        wanted = set(native_tags)
        present = set(available_native_tags(INTEGRATION))
        missing = sorted(wanted - present)
        if missing:
            raise FileNotFoundError(
                f"missing requested native binary for tag(s): {', '.join(missing)}"
            )
        entries = [
            (p, arcname)
            for p, arcname in entries
            if not _is_native_binary_arcname(arcname)
            or _native_tag_from_filename(arcname.rsplit("/", 1)[-1]) in wanted
        ]
    for src, arcname in _LEGAL_FILES:
        if not src.is_file():
            raise FileNotFoundError(f"required legal file missing: {src}")
        entries.append((src, arcname))
    return entries
def files(native_tags: tuple[str, ...] | None = None) -> list[Path]:
    return [p for p, _ in _entries(native_tags=native_tags)]
def _minify_svg(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r">\s+<", "><", src)
    return re.sub(r"\s+", " ", src).strip() + "\n"
_TRANSFORM_CACHE: dict[tuple[str, int, int, tuple[tuple[str, ...], tuple[str, ...]]], tuple[str, bytes, int]] = {}
def _transform_entry(
    p: Path,
    name: str,
    manifest_text: str,
    locale_keys: tuple[tuple[str, ...], tuple[str, ...]] = ((), ()),
) -> tuple[str, bytes, int]:
    if name == "manifest.json":
        return name, manifest_text.encode("utf-8"), zipfile.ZIP_DEFLATED
    st = p.stat()
    cacheable = not name.endswith((".so", ".pyd"))
    ckey = (name, st.st_mtime_ns, st.st_size, locale_keys)
    if cacheable and (cached := _TRANSFORM_CACHE.get(ckey)) is not None:
        return cached
    data = p.read_bytes()
    if name in _GZ_CONVERT_JSON:
        compact = json.dumps(json.loads(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = bytearray(gzip.compress(compact, compresslevel=9, mtime=0))
        gz[9] = 0xFF
        res = (f"{name}.gz", bytes(gz), zipfile.ZIP_STORED)
        if cacheable:
            _TRANSFORM_CACHE[ckey] = res
        return res
    if name.endswith((".gz", ".png")):
        return name, data, zipfile.ZIP_STORED
    if name.endswith(".svg"):
        return name, _minify_svg(data.decode("utf-8")).encode("utf-8"), zipfile.ZIP_DEFLATED
    if name.endswith(".json"):
        compact = json.dumps(json.loads(data), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return name, compact, zipfile.ZIP_DEFLATED
    if name.endswith(".js") and name.startswith("frontend/"):
        text = data.decode("utf-8")
        fname = name.rsplit("/", 1)[-1]
        keys = (
            locale_keys[0]
            if fname.startswith("i18n-")
            else locale_keys[1]
            if fname.startswith("ai-i18n-")
            else ()
        )
        if keys and (packed := pack_locale_module(text, keys)) is not None:
            res = (name, packed.encode("utf-8"), zipfile.ZIP_DEFLATED)
        else:
            res = (name, minify_js(text).encode("utf-8"), zipfile.ZIP_DEFLATED)
        if cacheable:
            _TRANSFORM_CACHE[ckey] = res
        return res
    if name.endswith(".py"):
        py_src = data.decode("utf-8")
        res = (name, strip_python(py_src, prune_imports=("compile(" not in py_src)).encode("utf-8"), zipfile.ZIP_DEFLATED)
        if cacheable:
            _TRANSFORM_CACHE[ckey] = res
        return res
    res = (name, data, zipfile.ZIP_DEFLATED)
    if cacheable:
        _TRANSFORM_CACHE[ckey] = res
    return res
def _write_zip_from_transformed(out: Path, items: list[tuple[str, bytes, int]]) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out.with_suffix(f"{out.suffix}.tmp")
    try:
        with zipfile.ZipFile(tmp_out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for arcname, data, ctype in items:
                info = zipfile.ZipInfo(arcname, _FIXED_TIME)
                info.compress_type = ctype
                info.external_attr = (0o755 if arcname.endswith((".so", ".pyd")) else 0o644) << 16
                if ctype == zipfile.ZIP_DEFLATED:
                    z.writestr(info, data, compresslevel=9)
                else:
                    z.writestr(info, data)
        tmp_out.replace(out)
    except BaseException:
        if tmp_out.exists():
            tmp_out.unlink()
        raise
    return out
def _build_with_count(
    tag: str,
    out: Path,
    *,
    native_tags: tuple[str, ...] | None = None,
    extra_requirements: tuple[str, ...] = (),
) -> tuple[Path, int]:
    manifest = stamped_manifest(tag, extra_requirements=extra_requirements)
    entries = _entries(native_tags=native_tags)
    locale_keys = _locale_key_tables()
    transformed = [_transform_entry(p, name, manifest, locale_keys) for p, name in entries]
    return _write_zip_from_transformed(out, transformed), len(transformed)


def build(
    tag: str,
    out: Path,
    *,
    native_tags: tuple[str, ...] | None = None,
    extra_requirements: tuple[str, ...] = (),
) -> Path:
    return _build_with_count(
        tag,
        out,
        native_tags=native_tags,
        extra_requirements=extra_requirements,
    )[0]


def build_split_releases(
    tag: str,
    out_dir: Path,
    *,
    include_universal: bool = True,
    slim_universal: bool = False,
    wheel_requirement: str | None = None,
) -> list[Path]:
    """Build Marketplace `unihome.zip` and one offline per-arch zip per staged native binary."""
    manifest = stamped_manifest(tag)
    entries = _entries()
    locale_keys = _locale_key_tables()
    transformed = [_transform_entry(p, name, manifest, locale_keys) for p, name in entries]

    outputs: list[Path] = []
    if include_universal:
        if slim_universal:
            univ_manifest = stamped_manifest(
                tag,
                extra_requirements=(wheel_requirement,) if wheel_requirement else (),
            ).encode("utf-8")
            univ_items = [
                (
                    arcname,
                    univ_manifest if arcname == "manifest.json" else data,
                    ctype,
                )
                for arcname, data, ctype in transformed
                if not _is_native_binary_arcname(arcname)
            ]
            outputs.append(_write_zip_from_transformed(out_dir / "unihome.zip", univ_items))
        else:
            outputs.append(_write_zip_from_transformed(out_dir / "unihome.zip", transformed))

    tags = sorted(
        {
            _native_tag_from_filename(arcname.rsplit("/", 1)[-1])
            for arcname, _, _ in transformed
            if _is_native_binary_arcname(arcname)
        }
    )
    for native_tag in tags:
        arch_items = [
            item
            for item in transformed
            if not _is_native_binary_arcname(item[0])
            or _native_tag_from_filename(item[0].rsplit("/", 1)[-1]) == native_tag
        ]
        outputs.append(_write_zip_from_transformed(out_dir / split_zip_filename(native_tag), arch_items))
    return outputs


def _parse_native_arg(raw: str) -> tuple[str, ...] | None:
    cleaned = raw.strip()
    if cleaned.lower() in ("all", "*"):
        return None
    if cleaned.lower() in ("none", ""):
        return ()
    return tuple(part.strip() for part in cleaned.split(",") if part.strip())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True, help="release tag, for example v0.1.1")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "unihome.zip")
    ap.add_argument(
        "--native",
        default="all",
        help=(
            "native binaries to include: 'all', 'none' (unbundled zip requiring "
            "UNIHOME_NATIVE_DIR or a preinstalled unihome-core wheel, unlike "
            "--slim-universal with --wheel-req), or comma-separated arch tags"
        ),
    )
    ap.add_argument(
        "--split-dir",
        type=Path,
        default=None,
        help="directory for universal unihome.zip plus per-arch split zips",
    )
    ap.add_argument(
        "--slim-universal",
        action="store_true",
        help="omit bundled _native/*.abi3.so from unihome.zip (pairs with --wheel-req)",
    )
    ap.add_argument(
        "--wheel-req",
        default="",
        help="PEP 508 requirement added to unihome.zip manifest.json when --slim-universal is set",
    )
    args = ap.parse_args(argv)
    if args.split_dir is not None:
        outs = build_split_releases(
            args.tag,
            args.split_dir,
            slim_universal=args.slim_universal,
            wheel_requirement=args.wheel_req.strip() or None,
        )
        for out in outs:
            print(f"{out} ({out.stat().st_size} bytes)")
        return 0
    native_tags = _parse_native_arg(args.native)
    out, file_count = _build_with_count(args.tag, args.out, native_tags=native_tags)
    print(f"{out} ({out.stat().st_size} bytes, {file_count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
