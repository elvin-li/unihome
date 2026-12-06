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

REDACTED = "**REDACTED**"
MASK = "***"
MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}\b")

_SCRUB_RES: tuple[re.Pattern[str], ...] | None = None


def _scrub_patterns() -> tuple[re.Pattern[str], ...]:
    global _SCRUB_RES
    pats = _SCRUB_RES
    if pats is None:
        pats = _SCRUB_RES = (
            re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
            # ``scheme://user:password@host``: keep the user name, drop the password.
            re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s/:@]*:)[^\s/]+(@)"),
            # OAuth callback URL query/fragment credentials.
            re.compile(r"(?i)([?&#](?:code|state|access_token|refresh_token|oauth_token|client_secret|token)=)([^&#\s\"']+)"),
            re.compile(r"(?i)\b(bearer)(\s*)([A-Za-z0-9._~+/=-]{8,})"),
            re.compile(r"(?i)(?<![?&#])\b(token|access_token|refresh_token|oauth_token|client_secret|local_key|password|bindkey|key|secret|ssecurity|cookie)(\W{1,3})(\S+)"),
            re.compile(r"\b[0-9a-fA-F]{24,}\b"),
        )
    return pats


def scrub(text: str) -> str:
    """Remove token-like strings, OAuth callback params, bearer headers and PEM private keys from a log line."""
    pem, url_pw, url_qs, bearer, kv, hex_tok = _scrub_patterns()
    text = pem.sub(REDACTED, text)
    text = url_pw.sub(rf"\g<1>{REDACTED}\g<2>", text)
    text = url_qs.sub(rf"\g<1>{REDACTED}", text)
    text = bearer.sub(rf"\g<1>\g<2>{REDACTED}", text)
    text = kv.sub(rf"\g<1>\g<2>{REDACTED}", text)
    return hex_tok.sub(REDACTED, text)


def mask_ip(v: str) -> str:
    """Mask an IPv4 address to ``a.b.c.x`` or an IPv6 address to its ``/64`` prefix."""
    try:
        ip = ipaddress.ip_address(v)
    except ValueError:
        return v
    if ip.version == 4:
        return ".".join(str(ip).split(".")[:3] + ["x"])
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "x"


def mask_middle(value: str, keep: int, min_stars: int) -> str:
    """``keep`` characters at each end, at least ``min_stars`` stars between them.
    Callers decide what a value too short for this becomes."""
    return value[:keep] + "*" * max(min_stars, len(value) - 2 * keep) + value[-keep:]
