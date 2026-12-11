"""Masking and scrubbing used by logs, diagnostics, services and the panel.

* :func:`scrub` removes token-like strings from free text (log lines, shell output).
* :data:`REDACTED` replaces a secret value in diagnostics; :data:`MASK` stands for a
  stored secret in panel forms (sending it back keeps the stored value).
* :func:`mask_middle` keeps a few characters at both ends of an identifier.
* :func:`mask_ip` masks IPv4 addresses to ``a.b.c.x`` and IPv6 addresses to ``/64``.
"""
from __future__ import annotations

import ipaddress
import re
from functools import lru_cache
from typing import Any

from unihome.net.pathlog import common_redact_patterns

REDACTED = "**REDACTED**"
MASK = "***"
MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}\b")


@lru_cache(maxsize=1)
def _scrub_patterns() -> tuple[re.Pattern[str], ...]:
    pem, bearer = common_redact_patterns()
    return (
        pem,
        # ``scheme://user:password@host``: keep the user name, drop the password.
        re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s/:@]*:)[^\s/]+(@)"),
        # OAuth callback URL query/fragment credentials.
        re.compile(r"(?i)([?&#](?:code|state|access_token|refresh_token|oauth_token|client_secret|token)=)([^&#\s\"']+)"),
        bearer,
        re.compile(r"(?i)(?<![?&#])\b(token|access_token|refresh_token|oauth_token|client_secret|local_key|password|bindkey|key|secret|ssecurity|cookie)(\W{1,3})(\S+)"),
        re.compile(r"\b[0-9a-fA-F]{24,}\b"),
    )


_KV_HINTS = ("token", "key", "secret", "password", "ssecurity", "cookie")
_QS_HINTS = ("code=", "state=", "token=", "secret=")


def scrub(text: str) -> str:
    """Remove token-like strings, OAuth callback params, bearer headers and PEM private keys from a log line."""
    if not text:
        return text
    pem, url_pw, url_qs, bearer, kv, hex_tok = _scrub_patterns()
    if "PRIVATE KEY-----" in text:
        text = pem.sub(REDACTED, text)
    if "://" in text and "@" in text:
        text = url_pw.sub(rf"\g<1>{REDACTED}\g<2>", text)
    low = text.lower()
    if ("?" in text or "&" in text or "#" in text) and any(h in low for h in _QS_HINTS):
        text = url_qs.sub(rf"\g<1>{REDACTED}", text)
    if "bearer" in low:
        text = bearer.sub(rf"\g<1>\g<2>{REDACTED}", text)
    if any(h in low for h in _KV_HINTS):
        text = kv.sub(rf"\g<1>\g<2>{REDACTED}", text)
    if len(text) >= 24:
        text = hex_tok.sub(REDACTED, text)
    return text


def mask_ip(v: str) -> str:
    """Mask an IPv4 address to ``a.b.c.x`` or an IPv6 address to its ``/64`` prefix."""
    if not isinstance(v, str):
        return v
    if "." in v and ":" not in v:
        parts = v.split(".")
        if len(parts) == 4 and all(
            p.isascii() and p.isdigit() and (len(p) == 1 or p[0] != "0") and int(p) <= 255
            for p in parts
        ):
            return f"{parts[0]}.{parts[1]}.{parts[2]}.x"
        return v
    if ":" not in v:
        return v
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        return v
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "x"


def mask_middle(value: str, keep: int, min_stars: int) -> str:
    """``keep`` characters at each end, at least ``min_stars`` stars between them.
    Callers decide what a value too short for this becomes."""
    return value[:keep] + "*" * max(min_stars, len(value) - 2 * keep) + value[-keep:]


def resolve_masked_secret(raw: Any, stored: Any, *, keep: bool = False) -> str:
    """Return *stored* when *raw* is ``MASK`` (or empty with *keep*), else ``str(raw or "")``."""
    val = str(raw or "")
    if val == MASK or (not val and keep):
        return str(stored or "")
    return val
