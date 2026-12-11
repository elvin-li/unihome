"""Tests for lightweight ESPHome YAML config manager and WS refresh/yaml_* actions."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from unihome.platforms.esphome import config_manager as cm


async def test_yaml_config_manager_crud_and_safety(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("wifi_ssid: my-ssid\nwifi_password: super-secret\n", encoding="utf-8")
    inc = tmp_path / ".common.yaml"
    inc.write_text("logger:\n", encoding="utf-8")

    # Reject traversal / invalid filenames / symlink escapes
    with pytest.raises(ValueError):
        await cm.read_yaml_config(str(tmp_path), "../secrets.yaml")
    with pytest.raises(ValueError):
        await cm.read_yaml_config(str(tmp_path), "bad/name.yaml")
    with pytest.raises(ValueError):
        await cm.read_yaml_config(str(tmp_path), "notes.txt")

    outside = tmp_path.parent / f"outside-{tmp_path.name}.yaml"
    outside.write_text("secret: leak\n", encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(outside)
    try:
        with pytest.raises(ValueError, match="symlink"):
            await cm.read_yaml_config(str(tmp_path), "link.yaml")
    finally:
        outside.unlink(missing_ok=True)
        link.unlink(missing_ok=True)

    # Secrets file cannot be read or overwritten in plaintext
    sec_read = await cm.read_yaml_config(str(tmp_path), "secrets.yaml")
    assert sec_read["ok"] is False and sec_read["error"] == "secrets_protected"
    assert sec_read["secret_keys"] == ["wifi_ssid", "wifi_password"]

    sec_save = await cm.save_yaml_config(str(tmp_path), "secrets.yaml", "wifi_password: x\n")
    assert sec_save["ok"] is False and sec_save["error"] == "secrets_protected"

    # Create from template, read, update, list, validate, delete
    content = cm.render_yaml_template("esp32_ble_mesh", "hall-proxy.yaml", friendly_name="Hall Proxy")
    created = await cm.save_yaml_config(str(tmp_path), "hall-proxy.yaml", content, create_only=True)
    assert created["ok"] is True

    dup = await cm.save_yaml_config(str(tmp_path), "hall-proxy.yaml", content, create_only=True)
    assert dup["ok"] is False and dup["error"] == "already_exists"

    files = await cm.list_yaml_configs(str(tmp_path))
    by_name = {f["filename"]: f for f in files}
    assert by_name["hall-proxy.yaml"]["has_ble_proxy"] is True
    assert by_name["hall-proxy.yaml"]["friendly_name"] == "Hall Proxy"
    assert by_name["secrets.yaml"]["is_secret"] is True
    assert by_name[".common.yaml"]["is_include"] is True

    got = await cm.read_yaml_config(str(tmp_path), "hall-proxy.yaml")
    assert got["ok"] is True and "bluetooth_proxy:" in got["content"]

    async def _fake_exec(args, *, timeout_s: float = 60.0):
        assert args[1] == "config"
        return 0, "INFO Reading configuration...\nkey: supersecretkey123\nConfiguration is valid!", ""

    with patch.object(cm, "find_esphome_cli", return_value="/usr/bin/esphome"), patch.object(
        cm, "_run_exec", side_effect=_fake_exec
    ):
        val = await cm.validate_yaml_config(str(tmp_path), "hall-proxy.yaml")
    assert val["ok"] is True
    assert "supersecretkey123" not in val["output"]
    assert "<redacted>" in val["output"]

    # Protected files cannot be deleted
    del_sec = await cm.delete_yaml_config(str(tmp_path), "secrets.yaml")
    assert del_sec["ok"] is False and del_sec["error"] == "protected_file"
    del_inc = await cm.delete_yaml_config(str(tmp_path), ".common.yaml")
    assert del_inc["ok"] is False and del_inc["error"] == "protected_file"

    del_ok = await cm.delete_yaml_config(str(tmp_path), "hall-proxy.yaml")
    assert del_ok["ok"] is True and not (tmp_path / "hall-proxy.yaml").exists()


async def test_ws_esphome_refresh_forces_version_and_spec_reload() -> None:
    from custom_components.unihome.ws import ecosystems as ws_eco

    seen: list[str] = []

    import asyncio as _asyncio

    class _FakeConn:
        user = SimpleNamespace(is_admin=True)

        def __init__(self) -> None:
            self.tasks: list[object] = []
            self.results: list[tuple[int, dict]] = []
            self.errors: list[tuple[int, str, str]] = []

        def send_result(self, mid: int, payload: dict) -> None:
            self.results.append((mid, payload))

        def send_error(self, mid: int, code: str, text: str) -> None:
            self.errors.append((mid, code, text))

    class _FakeEsphome:
        persistent = True

        async def start_persistent(self) -> None:
            seen.append("start_persistent")

    class _FakeBridge:
        async def async_refresh_versions(self, force: bool = False) -> None:
            seen.append(f"bridge:{force}")

    class _FakeRt:
        options = {"esphome": {"enabled": True, "yaml_dir": "/tmp"}}
        esphome = _FakeEsphome()
        esphome_bridge = _FakeBridge()

        def option(self, k: str):
            return self.options.get(k)

    rt = _FakeRt()
    entry = SimpleNamespace(runtime_data=rt)
    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda _d: [entry])
    )

    async def _fake_vers(force: bool = False):
        seen.append(f"vers:{force}")
        return {"cli_version": "2026.11.3", "api_version": "46.25.1"}

    async def _fake_sync(*_a, **_kw):
        seen.append("sync")
        return []

    async def _fake_payload(*_a, **_kw):
        seen.append("payload")
        return {"esphome": {"versions": {"cli_version": "2026.11.3"}}}

    conn = _FakeConn()
    with (
        patch("unihome.platforms.esphome.get_esphome_versions", side_effect=_fake_vers),
        patch("custom_components.unihome.ecosystems.async_sync_esphome_specs", side_effect=_fake_sync),
        patch.object(ws_eco, "_ensure_mesh_pool_attached", side_effect=lambda _r: seen.append("pool")),
        patch.object(ws_eco, "_ecosystems_payload", side_effect=_fake_payload),
    ):
        ws_eco.ws_esphome_action(
            fake_hass,
            conn,
            {"id": 7, "type": "unihome/esphome_action", "action": "refresh"},
        )
        await _asyncio.gather(*conn.tasks)
    assert conn.errors == []
    assert conn.results and conn.results[0][1]["ok"] is True
    assert seen == ["vers:True", "bridge:True", "sync", "pool", "start_persistent", "payload"]
