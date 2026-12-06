"""Lane dedup: HA-side masking and scrubbing give the same output as before the move to
``redact.py`` (golden data from lane base a84d586, see tests/dedup/golden_cases.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path

GOLDEN = Path(__file__).parent.parent / "dedup" / "golden" / "ha_redact.json"

TEXTS = ["", "plain line", "token=abc def", "Token: 'xyz'", "password = hunter2 more", "bindkey->0011",
         "key:v secret:s ssecurity=q cookie=c", "a" * 24, "0123456789abcdef01234567", "0123456789abcdef0123456",
         "did 123456789 token=" + "f" * 32, "TOKEN" + "=" * 4 + "x", "keyboard=1", "monkey=2",
         "ip 192.0.2.10 mac 01:23:45:67:89:ab"]
IDS = ["", "a", "ab", "abcd", "abcde", "abcdefgh", "abcdefghi", "0123456789ab", "x" * 40, 12345678901]
DIAG = {"token": "t", "password": "", "nested": {"ssecurity": "s", "list": [{"bindkey": "k"}, "ff" * 12]},
        "host": "192.0.2.10", "ip": "2001:db8::1", "mac": "01:23:45:67:89:ab", "name": "x",
        "access_token": None, "cert_pem": "-----BEGIN", "count": 3, "msg": "token=abc", "flag": True,
        "private_key": b"raw", "tuple": ("a", {"secret": "s"})}


def _cases():
    from custom_components.unihome.core import cloud, settings
    from custom_components.unihome import diagnostics, runtime, services

    return {
        "scrub": [runtime.scrub(t) for t in TEXTS],
        "mask_secret": [services.mask_secret(v) for v in IDS],
        "mask_user": [cloud.mask_user(v) for v in IDS + [None, 0]],
        "diag": json.loads(json.dumps(diagnostics.redact(DIAG), default=repr)),
        "consts": [settings.MASK, diagnostics.REDACTED],
    }


def test_ha_redaction_matches_old_code():
    got = json.loads(json.dumps(_cases()))
    out = os.environ.get("UNIHOME_GOLDEN_WRITE")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "ha_redact.json").write_text(json.dumps(got, indent=1, ensure_ascii=False))
        return
    assert got == json.loads(GOLDEN.read_text())
