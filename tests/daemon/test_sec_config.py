"""R2 sec regression (S6): secret masking at any depth and safe round trip."""
from __future__ import annotations

import json

from unihome.daemon.config import SECRET_MASK, ConfigStore

PATCH = {
    "transports": {
        "miio_lan": {
            "token": "FAKE0000",
            "options": {"devices": [
                {"did": "1", "ip": "192.0.2.10", "token": "FAKE1111"},
                {"did": "2", "ip": "192.0.2.11", "token": "FAKE2222",
                 "extra": {"bindkey": "FAKE3333", "nested": [{"api_key": "FAKE4444"}]}},
            ]},
        },
        "cloud_http": {"options": {"service_token": "FAKE5555", "ssecurity": "FAKE6666",
                              "cookie": "FAKE7777", "region": "cn"}},
    },
}
SECRETS = ["FAKE0000", "FAKE1111", "FAKE2222", "FAKE3333", "FAKE4444",
           "FAKE5555", "FAKE6666", "FAKE7777"]


def _store(tmp_path):
    store = ConfigStore.load(tmp_path / "unihome.json", env={})
    store.update(PATCH)
    return store


def test_s6_public_masks_flat_nested_and_list_secrets(tmp_path):
    pub = _store(tmp_path).public()
    text = json.dumps(pub)
    for s in SECRETS:
        assert s not in text
    assert pub["transports"]["miio_lan"]["token"] == SECRET_MASK
    dev = pub["transports"]["miio_lan"]["options"]["devices"][1]
    assert dev["token"] == SECRET_MASK and dev["extra"]["bindkey"] == SECRET_MASK
    assert dev["extra"]["nested"][0]["api_key"] == SECRET_MASK
    assert dev["ip"] == "192.0.2.11" and pub["transports"]["cloud_http"]["options"]["region"] == "cn"


def test_s6_round_trip_keeps_nested_secrets(tmp_path):
    store = _store(tmp_path)
    store.update(store.public())
    raw = json.loads((tmp_path / "unihome.json").read_text())
    assert SECRET_MASK not in json.dumps(raw)
    for s in SECRETS:
        assert s in json.dumps(raw)


def test_s6_round_trip_with_reordered_list_matches_by_did(tmp_path):
    store = _store(tmp_path)
    pub = store.public()
    devs = pub["transports"]["miio_lan"]["options"]["devices"]
    devs.reverse()
    devs[0]["ip"] = "192.0.2.99"  # did 2 edited
    store.update(pub)
    raw = store.raw["transports"]["miio_lan"]["options"]["devices"]
    assert raw[0] == {"did": "2", "ip": "192.0.2.99", "token": "FAKE2222",
                      "extra": {"bindkey": "FAKE3333", "nested": [{"api_key": "FAKE4444"}]}}
    assert raw[1]["token"] == "FAKE1111"


def test_s6_new_list_item_with_mask_never_stores_mask(tmp_path):
    store = _store(tmp_path)
    store.update({"transports": {"miio_lan": {"options": {"devices": [
        {"did": "9", "token": SECRET_MASK}]}}}})
    assert store.raw["transports"]["miio_lan"]["options"]["devices"] == [{"did": "9"}]


def test_s6_new_secret_value_replaces_old(tmp_path):
    store = _store(tmp_path)
    pub = store.public()
    pub["transports"]["miio_lan"]["options"]["devices"][0]["token"] = "FAKE9999"
    store.update(pub)
    assert store.raw["transports"]["miio_lan"]["options"]["devices"][0]["token"] == "FAKE9999"


def test_s6_bools_and_empty_values_not_masked(tmp_path):
    store = ConfigStore.load(tmp_path / "u.json", env={})
    store.update({"transports": {"cloud_http": {"options": {"passive": True, "api_key": ""}}}})
    opts = store.public()["transports"]["cloud_http"]["options"]
    assert opts == {"passive": True, "api_key": ""}
