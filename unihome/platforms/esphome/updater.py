"""ESPHome CLI discovery, version tracking, OTA updates, and core upgrades."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from unihome.net.engine import kill_process

from .manager import is_fake_ip

_LOG = logging.getLogger(__name__)

_VERSION_CACHE_TTL_S = 1800.0
_version_cache: dict[str, Any] = {}
_version_cache_ts: float = 0.0
_MAX_OUTPUT_BYTES = 64 * 1024
_SUBPROC_EXTRA_ENV = {
    "PIP_NO_CACHE_DIR": "1",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}

_SEMVER_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[.-]?([a-zA-Z0-9]+))?")
_CLI_VER_RE = re.compile(r"(\d+\.\d+\.\d+(?:[.-][a-zA-Z0-9]+)?)")
_CLI_CANDIDATES = (
    "/opt/homebrew/bin/esphome",
    "/usr/local/bin/esphome",
    os.path.expanduser("~/.local/bin/esphome"),
)


def find_esphome_cli() -> str | None:
    """Return the path to the installed `esphome` CLI binary, preferring the active Python venv."""
    py_dir = os.path.dirname(sys.executable)
    venv_cli = os.path.join(py_dir, "esphome")
    if os.path.isfile(venv_cli) and os.access(venv_cli, os.X_OK):
        return venv_cli
    found = shutil.which("esphome")
    if found and os.access(found, os.X_OK):
        return found
    for candidate in _CLI_CANDIDATES:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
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


async def _drain_tail(stream: asyncio.StreamReader | None, limit: int = _MAX_OUTPUT_BYTES) -> bytes:
    """Read *stream* to EOF while retaining at most the trailing *limit* bytes."""
    if stream is None:
        return b""
    buf = bytearray()
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > limit:
            del buf[:-limit]


def _tail_lines(text: str, max_lines: int = 40) -> str:
    """Return at most the trailing *max_lines* lines of *text*."""
    if not text:
        return ""
    return "\n".join(text.splitlines()[-max_lines:])


async def _run_exec(
    args: list[str],
    *,
    timeout_s: float = 60.0,
) -> tuple[int, str, str]:
    """Execute a subprocess asynchronously without shell expansion."""
    env = {**os.environ, **_SUBPROC_EXTRA_ENV}
    proc = await asyncio.create_subprocess_exec(
        *args,
        # never share HA's stdin: `esphome run` asks for an upload port when it finds serial ports
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    async def _collect() -> tuple[bytes, bytes, int]:
        if getattr(proc, "stdout", None) is not None or getattr(proc, "stderr", None) is not None:
            out_b, err_b = await asyncio.gather(
                _drain_tail(proc.stdout),
                _drain_tail(proc.stderr),
            )
            rc = await proc.wait()
            return out_b, err_b, int(rc or 0)
        out_b, err_b = await proc.communicate()
        return (
            (out_b or b"")[-_MAX_OUTPUT_BYTES:],
            (err_b or b"")[-_MAX_OUTPUT_BYTES:],
            int(proc.returncode or 0),
        )

    try:
        stdout_b, stderr_b, rc = await asyncio.wait_for(_collect(), timeout=timeout_s)
    except TimeoutError as err:
        await kill_process(proc, terminate_timeout=0.5)
        raise TimeoutError(f"Command timed out after {timeout_s}s: {' '.join(args)}") from err
    except BaseException:
        await kill_process(proc, terminate_timeout=0.5)
        raise
    stdout = stdout_b.decode("utf-8", errors="replace").strip()
    stderr = stderr_b.decode("utf-8", errors="replace").strip()
    return rc, stdout, stderr


def _probe_local_env() -> tuple[str | None, str, bool]:
    cli_path = find_esphome_cli()
    return cli_path, _read_api_version(), _is_homebrew_cli(cli_path)


async def get_esphome_versions(force: bool = False) -> dict[str, Any]:
    """Return cached local ESPHome CLI and `aioesphomeapi` versions."""
    global _version_cache, _version_cache_ts
    now = time.monotonic()
    if not force and _version_cache and (now - _version_cache_ts) < _VERSION_CACHE_TTL_S:
        return dict(_version_cache)

    cli_path, api_version, homebrew = await asyncio.to_thread(_probe_local_env)
    cli_version = ""
    if cli_path:
        try:
            rc, out, err = await _run_exec([cli_path, "version"], timeout_s=15.0)
            text = out or err
            if rc == 0 and text:
                # Output is usually "Version: 2026.10.1"
                m = _CLI_VER_RE.search(text)
                cli_version = m.group(1) if m else text.splitlines()[-1].strip()
        except Exception as exc:
            _LOG.debug("Failed to query esphome CLI version: %s", exc)

    info = {
        "cli_path": cli_path or "",
        "cli_version": cli_version,
        "api_version": api_version,
        "homebrew": homebrew,
    }
    _version_cache = info
    _version_cache_ts = time.monotonic()
    return dict(info)


def _is_homebrew_cli(cli_path: str | None) -> bool:
    """Return True only when the esphome CLI itself is managed by a Homebrew formula."""
    if not cli_path:
        return False
    try:
        resolved = str(Path(cli_path).resolve())
    except Exception:
        resolved = str(cli_path)
    return "/Cellar/esphome/" in resolved or "/opt/esphome/" in resolved


def _cli_python(cli_path: str | None) -> str | None:
    """Return the Python interpreter from the CLI script's shebang, if any."""
    if not cli_path:
        return None
    p = Path(cli_path)
    if not p.is_file():
        return None
    try:
        with p.open("rb") as fh:
            first = fh.readline(256).decode("utf-8", errors="replace").strip()
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    parts = shlex.split(first[2:].strip())
    if not parts:
        return None
    exe = parts[0]
    if os.path.basename(exe) == "env":
        idx = 1
        while idx < len(parts) and parts[idx].startswith("-"):
            idx += 1
        if idx >= len(parts):
            return None
        resolved_env = shutil.which(parts[idx])
        if not resolved_env:
            return None
        exe = resolved_env
    if "python" not in os.path.basename(exe).lower():
        return None
    return exe if os.path.isfile(exe) and os.access(exe, os.X_OK) else None


def _needs_break_system_packages(py_exe: str) -> bool:
    """True when *py_exe* belongs to a PEP-668 EXTERNALLY-MANAGED Python install."""
    p = Path(py_exe)
    raw_root = p.parent.parent
    roots: tuple[Path, ...] = (raw_root,)
    with contextlib.suppress(OSError):
        res_root = p.resolve().parent.parent
        if res_root != raw_root:
            roots = (raw_root, res_root)
    for root in roots:
        lib_dir = root / "lib"
        if not lib_dir.is_dir():
            continue
        try:
            for sub in lib_dir.glob("python*"):
                if (sub / "EXTERNALLY-MANAGED").is_file():
                    return True
        except OSError:
            continue
    return False


def _pip_upgrade_cmd(py_exe: str, *pkgs: str, no_build_isolation: bool = False) -> list[str]:
    """Build a `pip install -U` command respecting PEP-668 EXTERNALLY-MANAGED markers."""
    cmd = [
        py_exe,
        "-m",
        "pip",
        "install",
        "-U",
        "--no-cache-dir",
        "--disable-pip-version-check",
        "--prefer-binary",
    ]
    if no_build_isolation:
        cmd.append("--no-build-isolation")
    if _needs_break_system_packages(py_exe):
        cmd.append("--break-system-packages")
    cmd.extend(pkgs)
    return cmd


def _ota_checks(path: Path, cli_path: str | None) -> tuple[bool, str | None]:
    """Whether the YAML file exists and the CLI to run it with (the CLI is only looked up when it does)."""
    if not path.is_file():
        return False, None
    return True, cli_path or find_esphome_cli()


def _find_brew() -> str | None:
    return shutil.which("brew") or (
        "/opt/homebrew/bin/brew" if os.path.isfile("/opt/homebrew/bin/brew") else None
    )


def _same_python(target_py: str) -> bool:
    try:
        return Path(target_py).resolve() == Path(sys.executable).resolve()
    except OSError:
        return target_py == sys.executable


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
    # stat calls and the PATH search run off the event loop
    found, exe = await asyncio.to_thread(_ota_checks, p, cli_path)
    if not found:
        return {"ok": False, "error": f"YAML file not found: {path_str}"}
    if not exe:
        return {"ok": False, "error": "esphome CLI not found"}

    cmd = [exe, "run", str(p), "--no-logs"]
    clean_host = str(host or "").strip()
    valid_host = clean_host if clean_host and not is_fake_ip(clean_host) else ""
    if valid_host:
        cmd.extend(["--device", valid_host])

    rc, out, err = await _run_exec(cmd, timeout_s=timeout_s)
    combined = "\n".join(part for part in (out, err) if part)
    tail = _tail_lines(combined, 40)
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
        "host": valid_host,
        "output": tail,
    }


def _probe_upgrade_env(initial_exe: str | None) -> tuple[str | None, str | None, str | None, bool, bool]:
    exe = initial_exe or find_esphome_cli()
    brew = _find_brew()
    cli_py = _cli_python(exe)
    use_brew = _is_homebrew_cli(exe) and bool(brew)
    same_py = _same_python(cli_py or sys.executable) if exe else True
    return exe, brew, cli_py, use_brew, same_py


async def upgrade_esphome_core(
    *,
    cli_path: str | None = None,
    timeout_s: float = 420.0,
) -> dict[str, Any]:
    """Upgrade the local ESPHome CLI and/or `aioesphomeapi` library."""
    before = await get_esphome_versions(force=True)
    exe, brew, cli_py, use_brew, same_py = await asyncio.to_thread(
        _probe_upgrade_env,
        cli_path or before.get("cli_path") or None,
    )

    outputs: list[str] = []

    async def _run_upgrade(cmd: list[str]) -> tuple[int, str, str]:
        rc, out, err = await _run_exec(cmd, timeout_s=timeout_s)
        if out:
            outputs.append(out)
        if err:
            outputs.append(err)
        return rc, out, err

    async def _run_pip(py_exe: str, *pkgs: str) -> tuple[int, list[str], str]:
        pip_cmd = await asyncio.to_thread(_pip_upgrade_cmd, py_exe, *pkgs)
        rc, _out, err = await _run_upgrade(pip_cmd)
        low = err.lower()
        if rc != 0 and ("getting requirements to build wheel" in low or "build dependencies" in low):
            pip_cmd = await asyncio.to_thread(
                _pip_upgrade_cmd, py_exe, *pkgs, no_build_isolation=True
            )
            rc, _out, err = await _run_upgrade(pip_cmd)
        return rc, pip_cmd, err

    async def _upgrade_api_best_effort() -> None:
        rc_pip, _pip_cmd, e2 = await _run_pip(sys.executable, "aioesphomeapi")
        if rc_pip != 0:
            _LOG.warning("pip upgrade of aioesphomeapi exited with %s: %s", rc_pip, e2)

    async def _fail_result(rc: int, cmd: list[str], err: str) -> dict[str, Any]:
        return {
            "ok": False,
            "returncode": rc,
            "command": cmd[0],
            "error": (err.splitlines()[-1] if err else f"upgrade exited with code {rc}"),
            "before": before,
            "after": await get_esphome_versions(force=True),
            "output": _tail_lines("\n".join(outputs), 40),
        }

    if use_brew:
        assert brew is not None
        cmd = [brew, "upgrade", "esphome"]
        rc, _out, err = await _run_upgrade(cmd)
        if rc != 0 and "not installed" in err.lower():
            rc, cmd, err = await _run_pip(cli_py or sys.executable, "esphome")
        if rc != 0:
            return await _fail_result(rc, cmd, err)
        await _upgrade_api_best_effort()
    elif exe:
        if same_py:
            rc, cmd, err = await _run_pip(sys.executable, "esphome", "aioesphomeapi")
            if rc != 0:
                return await _fail_result(rc, cmd, err)
        else:
            rc, cmd, err = await _run_pip(cli_py or sys.executable, "esphome")
            if rc != 0 and cli_py:
                # Fallback to installing inside the active HA venv if an external CLI python cannot upgrade.
                rc2, cmd2, err2 = await _run_pip(sys.executable, "esphome", "aioesphomeapi")
                if rc2 != 0:
                    return await _fail_result(rc2, cmd2, err2)
            elif rc != 0:
                return await _fail_result(rc, cmd, err)
            else:
                await _upgrade_api_best_effort()
    else:
        rc, cmd, err = await _run_pip(sys.executable, "aioesphomeapi")
        if rc != 0:
            return await _fail_result(rc, cmd, err)

    after = await get_esphome_versions(force=True)
    return {
        "ok": True,
        "before": before,
        "after": after,
        "output": _tail_lines("\n".join(outputs), 40),
    }
