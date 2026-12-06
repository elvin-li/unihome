"""R9 L6: diagnostics redact ESPHome-style keys and passwords inside URLs."""
from __future__ import annotations

from custom_components.unihome.diagnostics import redact
from custom_components.unihome.core.redact import REDACTED, scrub


def test_noise_psk_encryption_key_and_api_key_values_are_redacted() -> None:
    data = {
        "esphome": {
            "nodes": [
                {"name": "plug", "noise_psk": "Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmE=", "port": 6053},
                {"name": "strip", "encryption_key": "abc123secretvalue", "api_key": "k-777"},
                {"name": "x", "apiEncryptionKey": "zzz-top-secret", "wifi_psk_value": "pskpsk"},
            ]
        }
    }
    out = redact(data)
    blob = repr(out)
    for secret in ("Zm9vYmFy", "abc123secretvalue", "k-777", "zzz-top-secret", "pskpsk"):
        assert secret not in blob, secret
    assert out["esphome"]["nodes"][0]["port"] == 6053
    assert out["esphome"]["nodes"][0]["name"] == "plug"


def test_url_with_user_and_password_is_scrubbed() -> None:
    out = redact({"update": {"source": "http://admin:hunter2@example.invalid:8080/pkg.zip", "note": "ok"}})
    assert "hunter2" not in repr(out)
    assert "admin" in out["update"]["source"] and REDACTED in out["update"]["source"]
    assert out["update"]["note"] == "ok"


def test_scrub_handles_urls_in_log_lines_and_plain_urls_stay() -> None:
    line = "connect failed mqtt://user:p@ss:word@10.0.0.2:1883/topic retry"
    got = scrub(line)
    assert "p@ss" not in got and "word" not in got and "10.0.0.2:1883/topic" in got
    assert scrub("see https://example.invalid/a/b?x=1") == "see https://example.invalid/a/b?x=1"
