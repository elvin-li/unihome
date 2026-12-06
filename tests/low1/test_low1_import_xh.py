"""R9 L4: xiaomi_home import checks the uid from the entry data and that cert and key are a pair."""
from __future__ import annotations

from pathlib import Path

from custom_components.unihome.migration.import_xh import discover_xiaomi_home_storage
from tests.xh_import.test_import_xh import (
    _make_self_signed_cert,
    _populate_fake_xh_storage,
    _write_sha256_dict,
)
from unihome.transports.cloud.account import default_central_cn

PAYLOAD = {
    "auth_info": {
        "access_token": "fake-access-token-abc",
        "refresh_token": "fake-refresh-token-xyz",
        "device_id": "ha.deadbeef01",
        "expires_ts": 4102444800,
    }
}


def test_entry_uid_with_path_parts_is_not_used_as_a_file_name(tmp_path: Path) -> None:
    _populate_fake_xh_storage(tmp_path, uid="1234567890")
    xh = tmp_path / ".storage" / "xiaomi_home"
    # a valid-looking bundle one directory above miot_config, reachable only through "../"
    _write_sha256_dict(xh / "evil_cn.dict", PAYLOAD)
    for bad_uid in ("../evil", "..", "12/../../x", "12345 ", "abc"):
        got = discover_xiaomi_home_storage(
            tmp_path,
            entry_data={"uid": bad_uid, "cloud_server": "cn", "virtual_did": "9988776655443322"},
        )
        assert got is not None, bad_uid
        assert got.user_id == "1234567890", bad_uid


def test_entry_uid_traversal_into_a_sibling_file_is_ignored(tmp_path: Path) -> None:
    st = tmp_path / ".storage" / "xiaomi_home"
    (st / "miot_config").mkdir(parents=True)
    _write_sha256_dict(st / "evil_cn.dict", PAYLOAD)
    assert discover_xiaomi_home_storage(tmp_path, entry_data={"uid": "../evil", "cloud_server": "cn"}) is None


def test_cert_and_key_that_do_not_pair_are_not_imported(tmp_path: Path) -> None:
    _populate_fake_xh_storage(tmp_path, uid="1234567890")
    cert_dir = tmp_path / ".storage" / "xiaomi_home" / "cert"
    _, other_key = _make_self_signed_cert(default_central_cn("1234567890", "9988776655443322"))
    (cert_dir / "1234567890_cn.key").write_bytes(other_key)
    got = discover_xiaomi_home_storage(tmp_path)
    assert got is not None and got.access_token  # OAuth part still imported
    assert got.central_cert_pem == "" and got.central_key_pem == "" and got.central_cn == ""


def test_matching_cert_and_key_are_still_imported(tmp_path: Path) -> None:
    _populate_fake_xh_storage(tmp_path, uid="1234567890")
    got = discover_xiaomi_home_storage(tmp_path)
    assert got is not None
    assert "BEGIN CERTIFICATE" in got.central_cert_pem and "PRIVATE KEY" in got.central_key_pem
