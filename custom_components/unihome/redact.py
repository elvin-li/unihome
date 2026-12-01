"""Masking and scrubbing used by logs, diagnostics, services and the panel.

* :func:`scrub` removes token-like strings from free text (log lines, shell output).
* :data:`REDACTED` replaces a secret value in diagnostics; :data:`MASK` stands for a
  stored secret in panel forms (sending it back keeps the stored value).
* :func:`mask_middle` keeps a few characters at both ends of an identifier.
"""
from __future__ import annotations

import re

REDACTED = "**REDACTED**"
MASK = "***"

_HEX_SECRET = re.compile(r"\b[0-9a-fA-F]{24,}\b")
_KV_SECRET = re.compile(r"(?i)\b(token|password|bindkey|key|secret|ssecurity|cookie)(\W{1,3})(\S+)")
_BEARER_SECRET = re.compile(r"(?i)\b(bearer)(\s*)([A-Za-z0-9._~+/=-]{8,})")
_PEM_PRIVATE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)


def scrub(text: str) -> str:
    """Remove token-like strings, bearer headers and PEM private keys from a log line."""
    text = _PEM_PRIVATE.sub(REDACTED, text)
    text = _BEARER_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    text = _KV_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    return _HEX_SECRET.sub(REDACTED, text)


def mask_middle(value: str, keep: int, min_stars: int) -> str:
    """``keep`` characters at each end, at least ``min_stars`` stars between them.
    Callers decide what a value too short for this becomes."""
    return value[:keep] + "*" * max(min_stars, len(value) - 2 * keep) + value[-keep:]
