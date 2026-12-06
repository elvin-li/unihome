"""One debug line per path per window, with the error type and a short redacted reason.

The panel's Path Health shows each path's last error type and reason from memory. Nothing
reaches the Home Assistant log unless debug logging is turned on for ``unihome.path``.
:func:`warn_path` logs the first error of each path (and each topic) per ``WINDOW_S``
seconds; the rest of that window stays silent.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

_LOG = logging.getLogger("unihome.path")

WINDOW_S = 600.0
MAX_REASON = 120
_MAX_KEYS = 256

_last: dict[tuple[str, str], float] = {}
_clock = time.monotonic

_REDACTED = "***"
_REASON_RES: tuple[re.Pattern[str], ...] | None = None


def _reason_patterns() -> tuple[re.Pattern[str], ...]:
    global _REASON_RES
    pats = _REASON_RES
    if pats is None:
        pats = _REASON_RES = (
            re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
            re.compile(r"\?[^\s]*"),
            re.compile(r"(?i)\b(bearer)(\s*)([A-Za-z0-9._~+/=-]{8,})"),
            re.compile(
                r"(?i)\b(token|password|passwd|bindkey|secret|ssecurity|cookie|authorization|api[_-]?key|key)"
                r"(\W{1,3})(\S+)"
            ),
            re.compile(r"\b[0-9a-zA-Z+/=_-]{32,}\b"),
        )
    return pats


def short_reason(text: Any) -> str:
    """``text`` with secrets removed and cut to a short single line."""
    pem, url_query, bearer, kv, long_tok = _reason_patterns()
    s = " ".join(str(text or "").split())
    s = pem.sub(_REDACTED, s)
    s = url_query.sub("?...", s)
    s = bearer.sub(rf"\g<1>\g<2>{_REDACTED}", s)
    s = kv.sub(rf"\g<1>\g<2>{_REDACTED}", s)
    s = long_tok.sub(_REDACTED, s)
    return s[:MAX_REASON]


def path_name(health: Any) -> str:
    kind = getattr(health, "kind", None)
    name = str(getattr(kind, "value", kind) or "path")
    inst = str(getattr(health, "instance_id", "") or "")
    return f"{name}#{inst}" if inst else name


def warn_path(health: Any, topic: str, etype: str, reason: Any) -> bool:
    """Log ``topic`` for this path unless it was logged within the window. True if logged."""
    name = path_name(health)
    key = (name, topic)
    now = _clock()
    prev = _last.get(key)
    if prev is not None and now - prev < WINDOW_S:
        return False
    if len(_last) >= _MAX_KEYS:
        for k in [k for k, ts in _last.items() if now - ts >= WINDOW_S]:
            del _last[k]
        if len(_last) >= _MAX_KEYS:
            _last.clear()
    _last[key] = now
    if _LOG.isEnabledFor(logging.DEBUG):
        _LOG.debug("path %s %s: %s: %s", name, topic, etype or "error", short_reason(reason))
    return True


def reset() -> None:
    """Forget what was logged (tests)."""
    _last.clear()
