import json

import pytest

from unihome.core.types import TransportKind
from unihome.daemon import yamlmini
from unihome.daemon.config import ConfigError, load_config, parse_config

YAML = """
# sample
node_id: home1
log_level: debug
mqtt:
  host: broker.local   # trailing comment
  port: 8883
  tls: true
  username: "user#1"
  password: 'p''w'
http:
  host: 0.0.0.0
  port: 8099
  token: secret-token
transports:
  xiaomihub:
    enabled: true
    options:
      host: 127.0.0.1
      port: 1883
  miio_lan:
    priority: 45
    timeout: 3
devices:
  - did: "123"
    name: Lamp
    room: Living
    entities:
      - component: switch
        object_id: power
        siid: 2
        piid: 1
  - did: abc
    ignore: true
"""


def test_yaml_basic_structures():
    data = yamlmini.loads("a: 1\nb: [1, two, \"3\"]\nc: {x: 1, y: true}\nd:\n  - 1\n  - k: v\n    z: 2\ne: null\n")
    assert data == {"a": 1, "b": [1, "two", "3"], "c": {"x": 1, "y": True},
                    "d": [1, {"k": "v", "z": 2}], "e": None}


def test_yaml_sequence_at_parent_indent_and_nested():
    data = yamlmini.loads("items:\n- a: 1\n  sub:\n    - x\n    - y\n- b: 2\n")
    assert data == {"items": [{"a": 1, "sub": ["x", "y"]}, {"b": 2}]}


@pytest.mark.parametrize("bad", ["a: &x 1", "a:\n\tb: 1", "a: 1\na: 2", "a: [1, 2", "just text", "a: |\n  x"])
def test_yaml_rejects_unsupported(bad):
    with pytest.raises(yamlmini.YamlError):
        yamlmini.loads(bad)


def test_full_yaml_config(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(YAML)
    cfg = load_config(p, env={})
    assert cfg.node_id == "home1" and cfg.log_level == "DEBUG"
    assert (cfg.mqtt.host, cfg.mqtt.port, cfg.mqtt.tls) == ("broker.local", 8883, True)
    assert cfg.mqtt.username == "user#1" and cfg.mqtt.password == "p'w"
    assert cfg.http.token == "secret-token"
    assert cfg.transports[TransportKind.XIAOMIHUB].priority == 10
    miio = cfg.transports[TransportKind.MIIO_LAN]
    assert miio.priority == 45 and miio.options == {"timeout": 3}
    assert cfg.devices["123"].entities[0]["object_id"] == "power"
    assert cfg.devices["abc"].ignore


def test_json_config_and_defaults(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"mqtt": {"host": "h"}}))
    cfg = load_config(p, env={})
    assert cfg.mqtt.host == "h" and cfg.mqtt.port == 1883
    assert cfg.http.host == "127.0.0.1"  # safe default bind
    assert load_config(None, env={}).node_id == "unihome"


def test_env_overrides_file_and_secrets_not_in_repr():
    cfg = parse_config({"mqtt": {"password": "from-file"}},
                       env={"UNIHOME_MQTT_PASSWORD": "from-env", "UNIHOME_HTTP_TOKEN": "tok",
                            "UNIHOME_MQTT_PORT": "1884", "UNIHOME_LOG_LEVEL": "warning"})
    assert cfg.mqtt.password == "from-env" and cfg.http.token == "tok"
    assert cfg.mqtt.port == 1884 and cfg.log_level == "WARNING"
    text = repr(cfg) + repr(cfg.mqtt) + repr(cfg.http)
    assert "from-env" not in text and "tok'" not in text


@pytest.mark.parametrize("data,msg", [
    ({"bogus": 1}, "unknown key"),
    ({"mqtt": {"port": 0}}, "mqtt.port"),
    ({"mqtt": {"port": "1883"}}, "mqtt.port"),
    ({"mqtt": {"base_topic": "a b"}}, "invalid characters"),
    ({"node_id": "a/b"}, "node_id"),
    ({"log_level": "loud"}, "log_level"),
    ({"transports": {"carrier_pigeon": {}}}, "unknown transport"),
    ({"devices": [{"name": "x"}]}, "did is required"),
    ({"devices": [{"did": "1", "entities": ["x"]}]}, "entities"),
    ({"http": {"enabled": "yes"}}, "http.enabled"),
])
def test_validation_errors(data, msg):
    with pytest.raises(ConfigError, match=msg):
        parse_config(data, env={})


def test_bad_env_port():
    with pytest.raises(ConfigError):
        parse_config({}, env={"UNIHOME_MQTT_PORT": "abc"})


def test_missing_and_malformed_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "nope.yaml", env={})
    p = tmp_path / "bad.json"
    p.write_text("{not json")
    with pytest.raises(ConfigError, match="cannot parse"):
        load_config(p, env={})
