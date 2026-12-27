"""Lightweight zero-daemon ESPHome YAML configuration file manager."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

from .manager import _HOST_RE, is_fake_ip
from .updater import _run_exec, _tail_lines, find_esphome_cli

_LOG = logging.getLogger(__name__)
_MAX_YAML_BYTES = 512 * 1024
_NAME_LINE_RE = re.compile(r"^\s*name:\s*[\"']?([^\"'\s#]+)[\"']?")
_FRIENDLY_LINE_RE = re.compile(r"^\s*friendly_name:\s*[\"']?([^\"'#\r\n]+?)[\"']?\s*(?:#.*)?$")
_SECRET_KEY_RE = re.compile(r"^\s*([a-zA-Z0-9_.-]+)\s*:")
_REDACT_LINE_RE = re.compile(
    r"(?im)^(\s*(?:password|key|noise_psk|ap_password|ota_password|wifi_password|encryption_key)\s*:\s*)(.+)$"
)

_YAML_COMMON = (
    "wifi:\n"
    "  ssid: !secret wifi_ssid\n"
    "  password: !secret wifi_password\n\n"
    "api:\n"
    "  encryption:\n"
    "    key: !secret api_encryption_key\n\n"
    "ota:\n"
    "  - platform: esphome\n"
    "    password: !secret ota_password\n\n"
)

_YAML_HDR = "esphome:\n  name: {name}\n  friendly_name: \"{friendly_name}\"\n\n"

YAML_TEMPLATES: dict[str, str] = {
    "esp32_ble_mesh": (
        _YAML_HDR
        + "esp32:\n  board: esp32dev\n  framework:\n    type: esp-idf\n\n"
        + _YAML_COMMON
        + "bluetooth_proxy:\n  active: true\n"
    ),
    "esp32_sensor": (
        _YAML_HDR
        + "esp32:\n  board: esp32dev\n  framework:\n    type: esp-idf\n\n"
        + _YAML_COMMON
        + "logger:\n"
    ),
    "esp8266_switch": (
        _YAML_HDR
        + "esp8266:\n  board: esp01_1m\n\n"
        + _YAML_COMMON
        + "logger:\n"
    ),
}


def render_yaml_template(template_id: str, filename: str, *, friendly_name: str = "") -> str:
    """Render a starter YAML template from *template_id* for *filename*."""
    tpl = YAML_TEMPLATES.get(template_id) or YAML_TEMPLATES["esp32_ble_mesh"]
    stem = Path(filename or "new-node.yaml").stem
    slug = re.sub(r"[^a-z0-9-]+", "-", stem.lower()).strip("-") or "new-node"
    friendly = (friendly_name or slug).replace('"', "'").strip()
    return tpl.format(name=slug, friendly_name=friendly)


def _resolve_yaml_dir(yaml_dir: str) -> Path:
    raw = str(yaml_dir or "").strip()
    if not raw:
        raise ValueError("yaml_dir_missing")
    base = Path(raw).resolve()
    if not base.is_dir():
        raise ValueError(f"yaml_dir_not_found:{raw}")
    return base


def _is_secrets_name(name: str) -> bool:
    return name.lower() in ("secrets.yaml", "secrets.yml", "secrets.yaml.example")


def _safe_yaml_path(yaml_dir: str, filename: str, *, allow_missing: bool = False) -> Path:
    base = _resolve_yaml_dir(yaml_dir)
    name = str(filename or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        raise ValueError("invalid_filename")
    p = base / name
    if p.suffix.lower() not in (".yaml", ".yml"):
        raise ValueError("invalid_extension")
    if p.is_symlink():
        raise ValueError("symlink_not_allowed")
    resolved = p.resolve()
    if resolved.parent != base:
        raise ValueError("path_traversal")
    if not allow_missing and not resolved.is_file():
        raise FileNotFoundError(name)
    return resolved


def _extract_secret_keys(text: str) -> list[str]:
    keys: list[str] = []
    for line in text.splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        m = _SECRET_KEY_RE.match(line)
        if m:
            keys.append(m.group(1))
    return keys


def _redact_yaml_output(text: str) -> str:
    if not text:
        return ""
    return _REDACT_LINE_RE.sub(r"\1<redacted>", text)


def _list_yaml_configs_sync(yaml_dir: str) -> list[dict[str, Any]]:
    base = _resolve_yaml_dir(yaml_dir)
    rows: list[dict[str, Any]] = []
    for entry in sorted(base.iterdir(), key=lambda p: (p.name.startswith("."), p.name.lower())):
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.suffix.lower() not in (".yaml", ".yml"):
            continue
        name = entry.name
        is_secret = _is_secrets_name(name)
        is_include = name.startswith(".")
        stat_res = entry.stat()
        row: dict[str, Any] = {
            "filename": name,
            "size": int(stat_res.st_size),
            "mtime": int(stat_res.st_mtime),
            "is_secret": is_secret,
            "is_include": is_include,
            "node_name": "",
            "friendly_name": "",
            "host": "",
            "has_ble_proxy": False,
            "has_mesh_adv": False,
        }
        if stat_res.st_size <= _MAX_YAML_BYTES:
            try:
                text = entry.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if is_secret:
                row["secret_keys"] = _extract_secret_keys(text)
            else:
                low = text.lower()
                row["has_ble_proxy"] = "bluetooth_proxy:" in low
                row["has_mesh_adv"] = "xiaomi_mesh_adv" in low or "send_mesh_pdu" in low
                for line in text.splitlines():
                    if not row["node_name"]:
                        if nm := _NAME_LINE_RE.match(line):
                            val = nm.group(1).strip()
                            if not val.startswith("$"):
                                row["node_name"] = val
                    if not row["friendly_name"]:
                        if fm := _FRIENDLY_LINE_RE.match(line):
                            val = fm.group(1).strip()
                            if not val.startswith("$"):
                                row["friendly_name"] = val
                    if not row["host"]:
                        if hm := _HOST_RE.match(line):
                            val = hm.group(1).strip()
                            if val and not val.startswith("$") and not is_fake_ip(val):
                                row["host"] = val
        rows.append(row)
    return rows


async def list_yaml_configs(yaml_dir: str) -> list[dict[str, Any]]:
    """Return sorted metadata for YAML config files inside *yaml_dir*."""
    return await asyncio.to_thread(_list_yaml_configs_sync, yaml_dir)


def _read_yaml_config_sync(yaml_dir: str, filename: str) -> dict[str, Any]:
    path = _safe_yaml_path(yaml_dir, filename)
    if _is_secrets_name(path.name):
        text = path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size <= _MAX_YAML_BYTES else ""
        return {
            "ok": False,
            "error": "secrets_protected",
            "filename": path.name,
            "secret_keys": _extract_secret_keys(text),
        }
    st = path.stat()
    if st.st_size > _MAX_YAML_BYTES:
        return {"ok": False, "error": "file_too_large", "filename": path.name, "size": int(st.st_size)}
    content = path.read_text(encoding="utf-8", errors="replace")
    return {
        "ok": True,
        "filename": path.name,
        "content": content,
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
    }


async def read_yaml_config(yaml_dir: str, filename: str) -> dict[str, Any]:
    """Read one YAML config file safely; refuses plaintext reads of ``secrets.yaml``."""
    return await asyncio.to_thread(_read_yaml_config_sync, yaml_dir, filename)


def _save_yaml_config_sync(
    yaml_dir: str, filename: str, content: str, *, create_only: bool = False
) -> dict[str, Any]:
    path = _safe_yaml_path(yaml_dir, filename, allow_missing=True)
    if _is_secrets_name(path.name):
        return {"ok": False, "error": "secrets_protected", "filename": path.name}
    if create_only and path.exists():
        return {"ok": False, "error": "already_exists", "filename": path.name}
    raw_bytes = str(content or "").encode("utf-8")
    if len(raw_bytes) > _MAX_YAML_BYTES:
        return {"ok": False, "error": "file_too_large", "filename": path.name, "size": len(raw_bytes)}
    target_mode = 0o600
    try:
        existing_st = os.lstat(path)
    except FileNotFoundError:
        existing_st = None
    if existing_st is not None and stat.S_ISREG(existing_st.st_mode):
        target_mode = stat.S_IMODE(existing_st.st_mode) & 0o600
    tmp_path = path.with_name(f".unihome-tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}-{path.name}")
    created_tmp = False
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        open_flags |= os.O_NOFOLLOW
    try:
        fd = os.open(tmp_path, open_flags, 0o600)
        created_tmp = True
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), target_mode)
            os.fsync(f.fileno())
        if not hasattr(os, "fchmod"):
            os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
        created_tmp = False
    finally:
        if created_tmp:
            with contextlib.suppress(OSError):
                tmp_path.unlink()
    st = path.stat()
    return {"ok": True, "filename": path.name, "size": int(st.st_size), "mtime": int(st.st_mtime)}


async def save_yaml_config(
    yaml_dir: str, filename: str, content: str, *, create_only: bool = False
) -> dict[str, Any]:
    """Atomically write *content* to *filename* inside *yaml_dir*."""
    return await asyncio.to_thread(_save_yaml_config_sync, yaml_dir, filename, content, create_only=create_only)


def _delete_yaml_config_sync(yaml_dir: str, filename: str) -> dict[str, Any]:
    path = _safe_yaml_path(yaml_dir, filename)
    if _is_secrets_name(path.name) or path.name.startswith("."):
        return {"ok": False, "error": "protected_file", "filename": path.name}
    path.unlink()
    return {"ok": True, "filename": path.name}


async def delete_yaml_config(yaml_dir: str, filename: str) -> dict[str, Any]:
    """Delete a non-protected YAML config file inside *yaml_dir*."""
    return await asyncio.to_thread(_delete_yaml_config_sync, yaml_dir, filename)


async def validate_yaml_config(
    yaml_dir: str,
    filename: str,
    *,
    cli_path: str | None = None,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Validate syntax/schema with ``esphome config <file>`` without compiling firmware."""
    def _prep() -> tuple[Path, str | None]:
        p = _safe_yaml_path(yaml_dir, filename)
        return p, cli_path or find_esphome_cli()

    target, exe = await asyncio.to_thread(_prep)
    if _is_secrets_name(target.name):
        return {"ok": False, "error": "secrets_protected", "filename": target.name}
    if not exe:
        return {"ok": False, "error": "esphome CLI not found", "filename": target.name}

    rc, out, err = await _run_exec([exe, "config", str(target)], timeout_s=timeout_s)
    combined = _redact_yaml_output("\n".join(part for part in (out, err) if part))
    tail = _tail_lines(combined, 40)
    if rc != 0:
        err_redacted = _redact_yaml_output(err)
        return {
            "ok": False,
            "filename": target.name,
            "returncode": rc,
            "error": err_redacted.splitlines()[-1] if err_redacted else f"esphome config exited with code {rc}",
            "output": tail,
        }
    return {"ok": True, "filename": target.name, "returncode": 0, "output": tail}
