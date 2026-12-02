"""ESPHome CLI discovery, version tracking, OTA updates, and core upgrades."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .manager import is_fake_ip

_LOG = logging.getLogger(__name__)

_VERSION_CACHE_TTL_S = 60.0
_version_cache: dict[str, Any] = {}
_version_cache_ts: float = 0.0

_SEMVER_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[.-]?([a-zA-Z0-9]+))?")
_CLI_CANDIDATES = (
    "/opt/homebrew/bin/esphome",
    "/usr/local/bin/esphome",
    os.path.expanduser("~/.local/bin/esphome"),
)


def find_esphome_cli() -> str | None:
    """Return the path to the installed `esphome` CLI binary, if available."""
    found = shutil.which("esphome")
    if found and os.access(found, os.X_OK):
        return found
    for candidate in _CLI_CANDIDATES:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    py_dir = os.path.dirname(sys.executable)
    venv_cli = os.path.join(py_dir, "esphome")
    if os.path.isfile(venv_cli) and os.access(venv_cli, os.X_OK):
        return venv_cli
    return None


def _parse_version_tuple(raw: str) -> tuple[int, int, int, str]:
    """Parse a version string such as '2026.10.1' into a sortable tuple."""
    text = str(raw or "").strip()
    m = _SEMVER_RE.search(text)
    if not m:
        return (0, 0, 0, "")
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    suffix = m.group(4) or ""
    return (major, minor, patch, suffix)


def compare_version(installed: str | None, target: str | None) -> int:
    """Compare two version strings.

    Returns -1 if installed < target, 0 if equal or incomparable, 1 if installed > target.
    """
    a_raw = str(installed or "").strip()
    b_raw = str(target or "").strip()
    if not a_raw or not b_raw:
        return 0
    a = _parse_version_tuple(a_raw)
    b = _parse_version_tuple(b_raw)
    if a[:3] != b[:3]:
        return -1 if a[:3] < b[:3] else 1
    if a[3] == b[3]:
        return 0
    # Pre-release suffix sorts before final release (empty suffix)
    if not a[3] and b[3]:
        return 1
    if a[3] and not b[3]:
        return -1
    return -1 if a[3] < b[3] else 1


def _read_api_version() -> str:
    """Return the installed `aioesphomeapi` package version string."""
    try:
        from importlib.metadata import version

        return str(version("aioesphomeapi") or "")
    except Exception:
        try:
            import aioesphomeapi  # type: ignore[import-not-found]

            return str(getattr(aioesphomeapi, "__version__", "") or "")
        except Exception:
            return ""


async def _run_exec(
    args: list[str],
    *,
    timeout_s: float = 60.0,
) -> tuple[int, str, str]:
    """Execute a subprocess asynchronously without shell expansion."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except TimeoutError as err:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise TimeoutError(f"Command timed out after {timeout_s}s: {' '.join(args)}") from err
    stdout = (stdout_b or b"").decode("utf-8", errors="replace").strip()
    stderr = (stderr_b or b"").decode("utf-8", errors="replace").strip()
    return int(proc.returncode or 0), stdout, stderr


async def get_esphome_versions(force: bool = False) -> dict[str, Any]:
    """Return cached local ESPHome CLI and `aioesphomeapi` versions."""
    global _version_cache, _version_cache_ts
    now = time.monotonic()
    if not force and _version_cache and (now - _version_cache_ts) < _VERSION_CACHE_TTL_S:
        return dict(_version_cache)

    cli_path = await asyncio.to_thread(find_esphome_cli)
    cli_version = ""
    if cli_path:
        try:
            rc, out, err = await _run_exec([cli_path, "version"], timeout_s=15.0)
            text = out or err
            if rc == 0 and text:
                # Output is usually "Version: 2026.10.1"
                m = re.search(r"(\d+\.\d+\.\d+(?:[.-][a-zA-Z0-9]+)?)", text)
                cli_version = m.group(1) if m else text.splitlines()[-1].strip()
        except Exception as exc:
            _LOG.debug("Failed to query esphome CLI version: %s", exc)

    api_version, homebrew = await asyncio.gather(
        asyncio.to_thread(_read_api_version),
        asyncio.to_thread(_is_homebrew_cli, cli_path),
    )
    info = {
        "cli_path": cli_path or "",
        "cli_version": cli_version,
        "api_version": api_version,
        "homebrew": homebrew,
    }
    _version_cache = dict(info)
    _version_cache_ts = time.monotonic()
    return dict(info)


def _is_homebrew_cli(cli_path: str | None) -> bool:
    """Return True if the esphome CLI is managed by Homebrew."""
    if not cli_path:
        return False
    try:
        resolved = str(Path(cli_path).resolve())
    except Exception:
        resolved = str(cli_path)
    return (
        "/Cellar/esphome/" in resolved
        or "/opt/homebrew/" in str(cli_path)
        or "/opt/homebrew/" in resolved
    )


async def ota_update_node(
    yaml_path: str,
    *,
    host: str = "",
    cli_path: str | None = None,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Compile and OTA-flash a single ESPHome node from its YAML config."""
    path_str = str(yaml_path or "").strip()
    if not path_str:
        return {"ok": False, "error": "yaml_path is required"}
    p = Path(path_str)
    if p.suffix.lower() not in (".yaml", ".yml"):
        return {"ok": False, "error": f"Invalid YAML extension: {p.name}"}
    if not p.is_file():
        return {"ok": False, "error": f"YAML file not found: {path_str}"}

    exe = cli_path or find_esphome_cli()
    if not exe:
        return {"ok": False, "error": "esphome CLI not found"}

    cmd = [exe, "run", str(p), "--no-logs"]
    clean_host = str(host or "").strip()
    if clean_host and not is_fake_ip(clean_host):
        cmd.extend(["--device", clean_host])

    rc, out, err = await _run_exec(cmd, timeout_s=timeout_s)
    combined = "\n".join(part for part in (out, err) if part)
    tail = "\n".join(combined.splitlines()[-40:]) if combined else ""
    if rc != 0:
        return {
            "ok": False,
            "returncode": rc,
            "error": err.splitlines()[-1] if err else f"esphome run exited with code {rc}",
            "output": tail,
        }
    return {
        "ok": True,
        "returncode": 0,
        "yaml_path": str(p),
        "host": clean_host if (clean_host and not is_fake_ip(clean_host)) else "",
        "output": tail,
    }


async def upgrade_esphome_core(
    *,
    cli_path: str | None = None,
    timeout_s: float = 300.0,
) -> dict[str, Any]:
    """Upgrade the local ESPHome CLI and/or `aioesphomeapi` library."""
    before = await get_esphome_versions(force=True)
    exe = cli_path or before.get("cli_path") or find_esphome_cli()
    brew = shutil.which("brew") or (
        "/opt/homebrew/bin/brew" if os.path.isfile("/opt/homebrew/bin/brew") else None
    )

    commands: list[list[str]] = []
    if _is_homebrew_cli(exe) and brew:
        commands.append([brew, "upgrade", "esphome"])
    elif exe:
        commands.append([sys.executable, "-m", "pip", "install", "-U", "esphome", "aioesphomeapi"])
    else:
        commands.append([sys.executable, "-m", "pip", "install", "-U", "aioesphomeapi"])

    outputs: list[str] = []
    for cmd in commands:
        rc, out, err = await _run_exec(cmd, timeout_s=timeout_s)
        if out:
            outputs.append(out)
        if err:
            outputs.append(err)
        # `brew upgrade esphome` exits 0 even if already up-to-date, or non-zero on failure
        if rc != 0:
            after_fail = await get_esphome_versions(force=True)
            return {
                "ok": False,
                "returncode": rc,
                "command": cmd[0],
                "error": (err.splitlines()[-1] if err else f"upgrade exited with code {rc}"),
                "before": before,
                "after": after_fail,
                "output": "\n".join("\n".join(outputs).splitlines()[-40:]),
            }

    # Also ensure aioesphomeapi stays current inside the runtime Python environment
    if _is_homebrew_cli(exe):
        rc_pip, out_pip, err_pip = await _run_exec(
            [sys.executable, "-m", "pip", "install", "-U", "aioesphomeapi"],
            timeout_s=timeout_s,
        )
        if out_pip:
            outputs.append(out_pip)
        if err_pip:
            outputs.append(err_pip)
        if rc_pip != 0:
            _LOG.warning("pip upgrade of aioesphomeapi exited with %s", rc_pip)

    after = await get_esphome_versions(force=True)
    return {
        "ok": True,
        "before": before,
        "after": after,
        "output": "\n".join("\n".join(outputs).splitlines()[-40:]),
    }
