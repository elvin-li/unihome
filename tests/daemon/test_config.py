import json
import os
import stat

import pytest

from unihome.core.types import TransportKind
from unihome.daemon.config import SECRET_MASK, ConfigError, ConfigStore, load_config, parse_config

SAMPLE = {
    "node_id": "home1",
    "log_level": "debug",
    "mqtt": {"host": "broker.local", "port": 8883, "tls": True, "username": "user#1", "password": "pw"},
    "http": {"host": "0.0.0.0", "port": 8099, "token": "secret-token"},
    "transports": {
        "xiaomihub": {"enabled": True, "options": {"host": "127.0.0.1", "port": 1883}},
        "miio_lan": {"priority": 45, "timeout": 3},
    },
    "devices": [
        {"did": "123", "name": "Lamp", "room": "Living",
         "entities": [{"component": "switch", "object_id": "power", "siid": 2, "piid": 1}]},
        {"did": "abc", "ignore": True},
    ],
}


def test_full_json_config(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(SAMPLE))
    cfg = load_config(p, env={})
    assert cfg.node_id == "home1" and cfg.log_level == "DEBUG"
    assert (cfg.mqtt.host, cfg.mqtt.port, cfg.mqtt.tls) == ("broker.local", 8883, True)
    assert cfg.http.token == "secret-token"
    miio = cfg.transports[TransportKind.MIIO_LAN]
    assert miio.priority == 45 and miio.options == {"timeout": 3}
    assert cfg.devices["123"].entities[0]["object_id"] == "power"
    assert cfg.devices["abc"].ignore


def test_empty_and_missing_config_are_valid(tmp_path):
    cfg = load_config(tmp_path / "absent.json", env={})
    assert cfg.node_id == "unihome" and cfg.mqtt.host == "" and cfg.http.host == "127.0.0.1"
    assert load_config(None, env={}).http.port == 8099
    assert parse_config({}, env={}).transports == {}


def test_env_overrides_file_and_secrets_not_in_repr():
    cfg = parse_config({"mqtt": {"password": "from-file"}},
                       env={"UNIHOME_MQTT_PASSWORD": "from-env", "UNIHOME_HTTP_TOKEN": "tok",
                            "UNIHOME_MQTT_PORT": "1884", "UNIHOME_LOG_LEVEL": "warning"})
    assert cfg.mqtt.password == "from-env" and cfg.http.token == "tok"
    assert cfg.mqtt.port == 1884 and cfg.log_level == "WARNING"
    text = repr(cfg) + repr(cfg.mqtt) + repr(cfg.http)
    assert "from-env" not in text and "'tok'" not in text


@pytest.mark.parametrize("data,msg", [
    ({"bogus": 1}, "unknown key"),
    ({"mqtt": {"port": 0}}, "mqtt.port"),
    ({"mqtt": {"port": "1883"}}, "mqtt.port"),
    ({"node_id": "a/b"}, "node_id"),
    ({"log_level": "loud"}, "log_level"),
    ({"transports": {"carrier_pigeon": {}}}, "unknown transport"),
    ({"devices": [{"name": "x"}]}, "did"),
    ({"http": {"enabled": "yes"}}, "http.enabled"),
])
def test_validation_errors(data, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_config(data, env={})


def test_bad_env_port():
    with pytest.raises(ConfigError):
        parse_config({}, env={"UNIHOME_MQTT_PORT": "abc"})


def test_malformed_and_non_object_file(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ConfigError, match="cannot parse"):
        load_config(bad, env={})
    arr = tmp_path / "arr.json"
    arr.write_text("[]")
    with pytest.raises(ConfigError, match="JSON object"):
        load_config(arr, env={})


def test_store_update_merges_persists_0600_and_masks(tmp_path):
    p = tmp_path / "sub" / "unihome.json"
    store = ConfigStore.load(p, env={})
    store.update({"mqtt": {"host": "h", "password": "pw"}, "http": {"token": "tk"},
                  "transports": {"xiaomihub": {"options": {"token": "t0p"}}}})
    store.update({"mqtt": {"port": 1884}})
    on_disk = json.loads(p.read_text())
    assert on_disk["mqtt"] == {"host": "h", "password": "pw", "port": 1884}
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    pub = store.public()
    assert pub["mqtt"]["password"] == SECRET_MASK and pub["http"]["token"] == SECRET_MASK
    assert pub["transports"]["xiaomihub"]["options"]["token"] == SECRET_MASK
    # a round-tripped masked form must not overwrite secrets; None deletes a key
    store.update(pub)
    store.update({"mqtt": {"username": None}})
    assert json.loads(p.read_text())["mqtt"]["password"] == "pw"
    assert [f.name for f in p.parent.iterdir()] == ["unihome.json"]  # no temp files left


def test_store_invalid_update_changes_nothing(tmp_path):
    p = tmp_path / "unihome.json"
    store = ConfigStore.load(p, env={})
    store.update({"mqtt": {"host": "h"}})
    before = p.read_text()
    with pytest.raises(ConfigError):
        store.update({"mqtt": {"port": 99999}})
    assert p.read_text() == before and store.cfg.mqtt.port == 1883
