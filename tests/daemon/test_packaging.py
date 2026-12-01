import re
import subprocess
from pathlib import Path

from unihome.daemon import yamlmini
from unihome.daemon.config import load_config

ROOT = Path(__file__).resolve().parents[2]


def test_example_config_loads_and_has_no_secrets():
    cfg = load_config(ROOT / "unihome/daemon/config.example.yaml", env={})
    assert cfg.http.host == "127.0.0.1" and cfg.mqtt.password is None and cfg.http.token is None
    assert cfg.devices["123456789"].entities[0]["component"] == "light"
    assert cfg.devices["987654321"].ignore


def test_addon_yaml_files_parse_and_are_consistent():
    c = yamlmini.loads((ROOT / "addon/config.yaml").read_text())
    assert c["slug"] == "unihome" and c["host_network"] is True
    assert set(c["arch"]) == {"aarch64", "amd64", "armv7"}
    assert set(c["options"]) == set(c["schema"])
    b = yamlmini.loads((ROOT / "addon/build.yaml").read_text())
    assert set(b["build_from"]) == set(c["arch"])
    t = yamlmini.loads((ROOT / "addon/translations/en.yaml").read_text())
    assert set(t["configuration"]) == set(c["options"])


def test_run_sh_is_valid_and_does_not_echo_secrets():
    sh = ROOT / "addon/run.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    text = sh.read_text()
    assert sh.stat().st_mode & 0o111
    assert "echo" not in text
    for line in text.splitlines():
        if "bashio::log" in line:
            assert "$(" not in line and "${UNIHOME_MQTT_PASSWORD" not in line


def test_dockerfile_is_non_root_slim_and_healthchecked():
    d = (ROOT / "Dockerfile").read_text()
    assert "FROM python:3.12-slim" in d
    assert re.search(r"^USER 10001", d, re.M)
    assert "HEALTHCHECK" in d and "/healthz" in d
    assert 'ENTRYPOINT ["unihome"]' in d
    ign = (ROOT / ".dockerignore").read_text()
    assert ".venv" in ign and "secrets" in ign


def test_addon_dockerfile_installs_package_and_run_script():
    d = (ROOT / "addon/Dockerfile").read_text()
    assert "ARG BUILD_FROM" in d and "/run.sh" in d and "pip install" in d


def test_console_script_target_exists():
    import tomllib
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    mod, func = scripts["unihome"].split(":")
    assert mod == "unihome.cli.main" and func == "main"
    from unihome.cli import main
    assert callable(main.main)
