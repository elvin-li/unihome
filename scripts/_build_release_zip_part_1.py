# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'build_release_zip' == '__init__' else _il.import_module('.build_release_zip', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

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
