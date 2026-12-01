import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _top_level_keys(text: str) -> set[str]:
    return set(re.findall(r"^([A-Za-z_]+):", text, re.M))


def _block_keys(text: str, block: str) -> set[str]:
    m = re.search(rf"^{block}:\n((?:[ \t]+.*\n|\n)*)", text, re.M)
    assert m, block
    return set(re.findall(r"^  ([A-Za-z0-9_]+):", m.group(1), re.M))


def test_addon_files_are_consistent():
    c = (ROOT / "addon/config.yaml").read_text()
    assert re.search(r"^slug: unihome$", c, re.M) and re.search(r"^host_network: true$", c, re.M)
    arch = set(re.findall(r"^  - (\w+)$", c.split("arch:")[1].split("\n\n")[0].split("init:")[0], re.M))
    assert arch == {"aarch64", "amd64", "armv7"}
    assert _block_keys(c, "options") == _block_keys(c, "schema")
    b = (ROOT / "addon/build.yaml").read_text()
    assert _block_keys(b, "build_from") == arch
    t = (ROOT / "addon/translations/en.yaml").read_text()
    assert _block_keys(t, "configuration") == _block_keys(c, "options")


def test_no_stale_yaml_config_references():
    for rel in ("Dockerfile", "addon/Dockerfile", "addon/run.sh", "unihome/daemon/README.md"):
        text = (ROOT / rel).read_text()
        assert "config.example.yaml" not in text and "unihome.yaml" not in text, rel
    assert not (ROOT / "unihome/daemon/config.example.yaml").exists()


def test_run_sh_is_valid_and_does_not_echo_secrets():
    sh = ROOT / "addon/run.sh"
    assert subprocess.run(["bash", "-n", str(sh)]).returncode == 0
    text = sh.read_text()
    assert sh.stat().st_mode & 0o111
    assert not re.search(r"^\s*echo\b", text, re.M) and "/config/unihome.json" in text
    for line in text.splitlines():
        if "bashio::log" in line:
            assert "$(" not in line and "UNIHOME_MQTT_PASSWORD" not in line


def test_dockerfile_is_non_root_slim_and_healthchecked():
    d = (ROOT / "Dockerfile").read_text()
    assert "FROM python:3.12-slim" in d
    assert re.search(r"^USER 10001", d, re.M)
    assert "HEALTHCHECK" in d and "/healthz" in d
    assert 'ENTRYPOINT ["unihome"]' in d and "/config/unihome.json" in d
    ign = (ROOT / ".dockerignore").read_text()
    assert ".venv" in ign and "secrets" in ign


def test_addon_dockerfile_installs_package_and_run_script():
    d = (ROOT / "addon/Dockerfile").read_text()
    assert "ARG BUILD_FROM" in d and "/run.sh" in d and "pip install" in d


def test_console_script_target_exists():
    import tomllib
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    mod, func = scripts["unihome"].split(":")
    assert (mod, func) == ("unihome.cli.main", "main")
    from unihome.cli import main
    assert callable(main.main)
