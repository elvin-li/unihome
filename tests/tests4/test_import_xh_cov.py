"""Edge cases for custom_components.unihome.migration.import_xh storage discovery."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_STUBS = str(Path(__file__).resolve().parents[1] / "ha" / "stubs")
if _STUBS not in sys.path:
    sys.path.insert(0, _STUBS)

from custom_components.unihome.migration import import_xh as ix  # noqa: E402
from custom_components.unihome.migration.import_xh import discover_xiaomi_home_storage  # noqa: E402
from tests.xh_import.test_import_xh import _make_self_signed_cert, _write_sha256_dict  # noqa: E402

UID = "1234567890"
VDID = "9988776655443322"


def _auth(**over: Any) -> dict[str, Any]:
    ai = {"access_token": "ACCESS-SECRET", "refresh_token": "REFRESH-SECRET", "device_id": "ha.x", "expires_ts": 4102444800}
    ai.update(over)
    return {"auth_info": ai}


def _dict_path(tmp: Path, uid: str = UID, region: str = "cn") -> Path:
    return tmp / ".storage" / "xiaomi_home" / "miot_config" / f"{uid}_{region}.dict"


def test_read_regular_capped_rejects_odd_files(tmp_path: Path) -> None:
    f = tmp_path / "f.bin"
    f.write_bytes(b"x" * 10)
    assert ix._read_regular_capped(f, 100) == b"x" * 10
    assert ix._read_regular_capped(f, 5) is None                  # over the cap
    assert ix._read_regular_capped(tmp_path / "missing", 100) is None
    assert ix._read_regular_capped(tmp_path, 100) is None          # directory
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert ix._read_regular_capped(empty, 100) is None
    link = tmp_path / "link"
    link.symlink_to(f)
    assert ix._read_regular_capped(link, 100) is None             # O_NOFOLLOW refuses symlinks


def test_read_regular_capped_survives_read_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = tmp_path / "f.bin"
    f.write_bytes(b"abc")

    def boom(fd: int, n: int) -> bytes:
        raise OSError("io")

    monkeypatch.setattr(ix, "os", SimpleNamespace(**{**vars(os), "read": boom}))
    assert ix._read_regular_capped(f, 100) is None


def test_sha256_json_validation(tmp_path: Path) -> None:
    p = tmp_path / "a.dict"
    assert ix._read_sha256_json(p) is None
    p.write_bytes(b"short")
    assert ix._read_sha256_json(p) is None
    body = b'{"a":1}'
    p.write_bytes(body + b"\x00" * 32)
    assert ix._read_sha256_json(p) is None                         # wrong digest
    for bad in (b"\xff\xfe", b"[1,2]", b"{oops"):
        p.write_bytes(bad + hashlib.sha256(bad).digest())
        assert ix._read_sha256_json(p) is None
    deep = b"[" * 100_000
    p.write_bytes(deep + hashlib.sha256(deep).digest())
    assert ix._read_sha256_json(p) is None                         # recursion guard
    p.write_bytes(body + hashlib.sha256(body).digest())
    assert ix._read_sha256_json(p) == {"a": 1}


def test_entry_data_from_storage_shapes(tmp_path: Path) -> None:
    st = tmp_path / ".storage"
    st.mkdir()
    cfg = st / "core.config_entries"
    assert ix._entry_data_from_storage(tmp_path) == {}
    for text in ("\xff", "{bad", "[]", json.dumps({"data": {"entries": "x"}}),
                 json.dumps({"data": {"entries": [1, {"domain": "other"}, {"domain": "xiaomi_home", "data": 5}]}})):
        cfg.write_bytes(text.encode("latin-1") if text == "\xff" else text.encode())
        assert ix._entry_data_from_storage(tmp_path) == {}
    cfg.write_text(json.dumps({"data": {"entries": [{"domain": "xiaomi_home", "data": {"uid": UID}}]}}),
                   encoding="utf-8")
    assert ix._entry_data_from_storage(tmp_path) == {"uid": UID}


def test_extract_cn_handles_garbage_and_missing_cn() -> None:
    assert ix._extract_cn(b"not pem") == ""
    pem, _key = _make_self_signed_cert("mips.1.abc.2")
    assert ix._extract_cn(pem) == "mips.1.abc.2"


def test_discovery_requires_config_directory_and_valid_tokens(tmp_path: Path) -> None:
    assert discover_xiaomi_home_storage(tmp_path) is None
    (_dict_path(tmp_path).parent).mkdir(parents=True)
    assert discover_xiaomi_home_storage(tmp_path) is None          # no files at all
    (_dict_path(tmp_path).parent / "junk.dict").write_bytes(b"x")
    (_dict_path(tmp_path, "1234567890", "zz")).write_bytes(b"x")    # unknown region is ignored
    assert discover_xiaomi_home_storage(tmp_path) is None
    for doc in ({"auth_info": "x"}, {}, _auth(access_token=""), _auth(refresh_token=" ")):
        _write_sha256_dict(_dict_path(tmp_path), doc)
        assert discover_xiaomi_home_storage(tmp_path) is None


def test_discovery_without_certificates_and_bad_expiry(tmp_path: Path) -> None:
    _write_sha256_dict(_dict_path(tmp_path), _auth(expires_ts="soon"))
    got = discover_xiaomi_home_storage(tmp_path)
    assert got is not None and got.expires_at == 0.0 and got.central_record() is None
    assert got.user_id == UID and got.region == "cn" and "SECRET" not in repr(got)
    assert got.token_record()["access_token"] == "ACCESS-SECRET" and got.redirect_uri == ix.DEFAULT_HA_OAUTH_REDIRECT


def test_discovery_uses_entry_hints_and_checks_cert_hash(tmp_path: Path) -> None:
    other = "5550001111"
    _write_sha256_dict(_dict_path(tmp_path, other, "de"), _auth(access_token="other-token"))
    _write_sha256_dict(_dict_path(tmp_path), _auth())
    cert_dir = tmp_path / ".storage" / "xiaomi_home" / "cert"
    cert_dir.mkdir(parents=True)
    good_hash = hashlib.sha1(VDID.encode()).hexdigest()
    pem, key = _make_self_signed_cert(f"mips.{UID}.{good_hash}.2")
    (cert_dir / f"{UID}_cn.cert").write_bytes(pem)
    (cert_dir / f"{UID}_cn.key").write_bytes(key)

    hint = {"uid": other, "cloud_server": "de", "oauth_redirect_url": " http://ha.lan:8123 "}
    got = discover_xiaomi_home_storage(tmp_path, entry_data=hint)
    assert got.user_id == other and got.access_token == "other-token" and got.redirect_uri == "http://ha.lan:8123"
    # a hint naming a file that does not exist falls back to scanning
    scanned = discover_xiaomi_home_storage(tmp_path, entry_data={"uid": "999999", "cloud_server": "cn"})
    assert scanned.user_id in {UID, other}

    match = discover_xiaomi_home_storage(tmp_path, entry_data={"uid": UID, "cloud_server": "cn", "virtual_did": VDID})
    assert match.central_client_id == VDID and match.central_cn.startswith("mips.") and match.central_record()
    mismatch = discover_xiaomi_home_storage(tmp_path, entry_data={"uid": UID, "cloud_server": "cn", "virtual_did": "other"})
    assert mismatch.central_client_id == "" and mismatch.central_cn == match.central_cn
    # a certificate without a readable CN is dropped
    (cert_dir / f"{UID}_cn.cert").write_bytes(b"garbage")
    assert discover_xiaomi_home_storage(tmp_path, entry_data={"uid": UID, "cloud_server": "cn"}).central_record() is None


def test_discovery_keeps_only_the_mijia_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_sha256_dict(_dict_path(tmp_path), _auth())
    cert_dir = tmp_path / ".storage" / "xiaomi_home" / "cert"
    cert_dir.mkdir(parents=True)
    (cert_dir / "mihome_ca.cert").write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    assert discover_xiaomi_home_storage(tmp_path).central_ca_pem == ""
    monkeypatch.setattr(ix, "mijia_root_from", lambda raw: b"ROOT-PEM")
    assert discover_xiaomi_home_storage(tmp_path).central_ca_pem == "ROOT-PEM"


async def test_async_import_from_ha_paths(tmp_path: Path) -> None:
    assert await ix.async_import_from_ha(SimpleNamespace()) is None
    assert await ix.async_import_from_ha(SimpleNamespace(config=SimpleNamespace(config_dir=""))) is None
    _write_sha256_dict(_dict_path(tmp_path, "777777", "sg"), _auth())
    entries = [SimpleNamespace(data="not a mapping"), SimpleNamespace(data={"uid": "777777", "cloud_server": "sg"})]
    hass = SimpleNamespace(config=SimpleNamespace(config_dir=str(tmp_path)),
                           config_entries=SimpleNamespace(async_entries=lambda domain: entries))
    got = await ix.async_import_from_ha(hass)
    assert got is not None and got.user_id == "777777"
    bare = SimpleNamespace(config=SimpleNamespace(config_dir=str(tmp_path)), config_entries=SimpleNamespace())
    assert (await ix.async_import_from_ha(bare)).user_id == "777777"
