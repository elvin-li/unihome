"""Tiny YAML-subset reader (the project may only depend on stdlib, cryptography, aiohttp).

Supported: block mappings, block sequences (including sequences of mappings),
scalars (null, bool, int, float, quoted and plain strings), flow sequences and
flow mappings on one line (``[a, b]``, ``{k: v}``), ``#`` comments, ``---``.
Not supported: anchors, tags, multi-line scalars, multi-document files.
Anything unsupported raises :class:`YamlError` instead of being guessed.
"""
from __future__ import annotations

import json
import re
from typing import Any


class YamlError(ValueError):
    pass


_INT = re.compile(r"^[-+]?\d+$")
_FLOAT = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _strip_comment(line: str) -> str:
    out: list[str] = []
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote and line[i - 1] != "\\":
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _scalar(text: str) -> Any:
    t = text.strip()
    if t == "" or t in ("~", "null", "Null", "NULL"):
        return None
    if t[0] in "\"'":
        if len(t) < 2 or t[-1] != t[0]:
            raise YamlError(f"unterminated string: {text!r}")
        if t[0] == '"':
            try:
                return json.loads(t)
            except ValueError as exc:
                raise YamlError(f"bad double-quoted string: {text!r}") from exc
        return t[1:-1].replace("''", "'")
    if t in ("true", "True", "TRUE"):
        return True
    if t in ("false", "False", "FALSE"):
        return False
    if t[0] in "[{":
        return _flow(t)
    if t[0] in "&*!|>":
        raise YamlError(f"unsupported YAML construct: {text!r}")
    if _INT.match(t):
        return int(t)
    if _FLOAT.match(t):
        return float(t)
    return t


def _split_flow(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    quote = ""
    cur: list[str] = []
    for ch in body:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    if depth != 0 or quote:
        raise YamlError(f"unbalanced flow collection: {body!r}")
    tail = "".join(cur)
    if tail.strip():
        parts.append(tail)
    return parts


def _split_key(text: str) -> tuple[str, str] | None:
    """Split ``key: value`` honouring quotes. Returns None for a plain scalar."""
    quote = ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
        elif ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return text[:i].strip(), text[i + 1:].strip()
    return None


def _flow(text: str) -> Any:
    t = text.strip()
    if t[0] == "[":
        if t[-1] != "]":
            raise YamlError(f"bad flow sequence: {text!r}")
        return [_scalar(p) for p in _split_flow(t[1:-1])]
    if t[-1] != "}":
        raise YamlError(f"bad flow mapping: {text!r}")
    out: dict[str, Any] = {}
    for part in _split_flow(t[1:-1]):
        kv = _split_key(part)
        if kv is None:
            raise YamlError(f"bad flow mapping entry: {part!r}")
        out[_key(kv[0])] = _scalar(kv[1])
    return out


def _key(text: str) -> str:
    v = _scalar(text)
    return v if isinstance(v, str) else str(v) if v is not None else "null"


class _Parser:
    def __init__(self, text: str) -> None:
        self.lines: list[tuple[int, str, int]] = []  # (indent, content, lineno)
        for no, raw in enumerate(text.splitlines(), 1):
            if "\t" in raw[: len(raw) - len(raw.lstrip())]:
                raise YamlError(f"line {no}: tabs are not allowed for indentation")
            line = _strip_comment(raw)
            if not line.strip() or line.strip() == "---":
                continue
            indent = len(line) - len(line.lstrip(" "))
            self.lines.append((indent, line.strip(), no))
        self.pos = 0

    def parse(self) -> Any:
        if not self.lines:
            return {}
        indent = self.lines[0][0]
        value = self._block(indent)
        if self.pos != len(self.lines):
            raise YamlError(f"line {self.lines[self.pos][2]}: unexpected indentation")
        return value

    def _block(self, indent: int) -> Any:
        content = self.lines[self.pos][1]
        if content.startswith("- ") or content == "-":
            return self._seq(indent)
        return self._map(indent)

    def _map(self, indent: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        while self.pos < len(self.lines):
            ind, content, no = self.lines[self.pos]
            if ind < indent:
                break
            if ind > indent:
                raise YamlError(f"line {no}: unexpected indentation")
            if content.startswith("- ") or content == "-":
                break
            kv = _split_key(content)
            if kv is None:
                raise YamlError(f"line {no}: expected 'key: value'")
            key, rest = kv
            key = _key(key)
            if key in out:
                raise YamlError(f"line {no}: duplicate key {key!r}")
            self.pos += 1
            out[key] = self._value(rest, indent, no)
        return out

    def _value(self, rest: str, parent_indent: int, no: int) -> Any:
        if rest:
            return _scalar(rest)
        if self.pos < len(self.lines):
            ind, content, _ = self.lines[self.pos]
            is_seq = content.startswith("- ") or content == "-"
            # a sequence may sit at the same indent as its parent key
            if ind > parent_indent or (ind == parent_indent and is_seq):
                return self._block(ind)
        return None

    def _seq(self, indent: int) -> list[Any]:
        out: list[Any] = []
        while self.pos < len(self.lines):
            ind, content, no = self.lines[self.pos]
            if ind != indent or not (content.startswith("- ") or content == "-"):
                if ind > indent:
                    raise YamlError(f"line {no}: unexpected indentation")
                break
            item = content[1:].strip()
            if not item:
                self.pos += 1
                if self.pos < len(self.lines) and self.lines[self.pos][0] > indent:
                    out.append(self._block(self.lines[self.pos][0]))
                else:
                    out.append(None)
                continue
            kv = _split_key(item) if item[0] not in "[{\"'" else None
            if kv is None:
                self.pos += 1
                out.append(_scalar(item))
                continue
            # "- key: value" starts a mapping whose keys align after the dash
            child_indent = indent + (len(content) - len(content[1:].lstrip()))
            self.lines[self.pos] = (child_indent, item, no)
            out.append(self._map(child_indent))
        return out


def loads(text: str) -> Any:
    return _Parser(text).parse()
