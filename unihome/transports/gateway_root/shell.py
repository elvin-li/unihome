"""Async shell access to a rooted gateway/router.

Two real backends, both exposing the same :class:`ShellRunner` interface so the
rest of the lane (and tests) can inject a fake:

* :class:`TelnetShell` - raw telnet over ``asyncio`` streams (no third-party lib).
  Multimode Gateway 1 and most Aqara hubs expose telnet after rooting.
* :class:`SshShell`    - wraps the system ``ssh`` binary via
  ``asyncio.create_subprocess_exec`` (asyncssh is not an allowed dependency).
  Multimode Gateway 2 and Xiaomi routers (RD08) expose ssh.

Safety: nothing here connects on import or construction; a connection happens
only when a caller awaits :meth:`connect`/:meth:`run`. Credentials are never
logged. Tests use loopback fakes, never a real host.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

_LOG = logging.getLogger(__name__)

# Telnet protocol bytes we must handle well enough to refuse every option.
_IAC = 255
_DONT, _DO, _WONT, _WILL = 254, 253, 252, 251
_SB, _SE = 250, 240


_HOSTNAME_RE = re.compile(
    r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
)
_USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")


def validate_host(host: str) -> str:
    """Accept an IP literal or a plain DNS hostname; never a string that could
    be parsed as a command-line option (e.g. ``-oProxyCommand=...``)."""
    if not isinstance(host, str) or not host:
        raise ValueError("bad host")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not _HOSTNAME_RE.fullmatch(host):
        raise ValueError("bad host: expected an IP literal or hostname")
    return host


def validate_username(username: str) -> str:
    if not isinstance(username, str) or not _USER_RE.fullmatch(username):
        raise ValueError("bad username")
    return username


@dataclass(slots=True)
class ShellResult:
    """Outcome of one command. ``exit_code`` is best-effort for telnet."""

    stdout: str
    stderr: str = ""
    exit_code: int | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code in (0, None)


@runtime_checkable
class ShellRunner(Protocol):
    """Minimal contract the root manager depends on; easy to fake in tests."""

    async def connect(self) -> None: ...

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult: ...

    async def close(self) -> None: ...


def _strip_telnet(buf: bytearray) -> tuple[bytes, bytearray]:
    """Pull plain bytes out of a telnet stream, dropping IAC negotiations.

    Returns (clean_bytes, leftover) where leftover holds an incomplete trailing
    IAC sequence to be prepended to the next chunk.
    """
    out = bytearray()
    i = 0
    n = len(buf)
    while i < n:
        b = buf[i]
        if b != _IAC:
            out.append(b)
            i += 1
            continue
        if i + 1 >= n:
            return bytes(out), buf[i:]
        cmd = buf[i + 1]
        if cmd == _IAC:  # escaped literal 0xFF
            out.append(_IAC)
            i += 2
        elif cmd in (_DO, _DONT, _WILL, _WONT):
            if i + 2 >= n:
                return bytes(out), buf[i:]
            i += 3  # option byte follows; we answer elsewhere
        elif cmd == _SB:  # sub-negotiation until IAC SE
            j = i + 2
            while j + 1 < n and not (buf[j] == _IAC and buf[j + 1] == _SE):
                j += 1
            if j + 1 >= n:
                return bytes(out), buf[i:]
            i = j + 2
        else:
            i += 2
    return bytes(out), bytearray()


class TelnetShell:
    """Best-effort telnet client: refuse every option, login, run commands.

    Commands are run by sending ``<cmd>; echo <sentinel> $?`` and reading until
    the sentinel, so a single long-lived session can run many commands.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = 23,
        username: str = "root",
        password: str = "",
        login_prompt: bytes = b"login:",
        password_prompt: bytes = b"assword:",
        shell_prompt: bytes = b"#",
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self._password = password
        self._login_prompt = login_prompt
        self._password_prompt = password_prompt
        self._shell_prompt = shell_prompt
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buf = bytearray()
        self._pending = bytearray()  # incomplete IAC tail

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        await self._read_until(self._login_prompt, timeout=10)
        await self._send_line(self.username)
        if self._password:
            await self._read_until(self._password_prompt, timeout=10)
            await self._send_line(self._password)
        await self._read_until(self._shell_prompt, timeout=10)
        _LOG.info("telnet shell ready on %s:%s", self.host, self.port)

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult:
        if self._writer is None:
            raise RuntimeError("TelnetShell.connect() must be awaited first")
        sentinel = "__uh_done__"
        await self._send_line(f"{command}; echo {sentinel} $?")
        before = await self._read_until(sentinel.encode(), timeout=timeout)
        tail = await self._read_until(b"\n", timeout=timeout)
        code_str = tail.decode("utf-8", "replace").strip()
        code = int(code_str) if code_str.lstrip("-").isdigit() else None
        body = before.decode("utf-8", "replace").splitlines()
        # drop the final sentinel line and the echoed command line if present
        if body and sentinel in body[-1]:
            body = body[:-1]
        if body and command in body[0]:
            body = body[1:]
        return ShellResult(stdout="\n".join(body).strip(), exit_code=code)

    async def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:  # pragma: no cover - best effort
                pass
            self._writer = None
            self._reader = None

    # -- internals ---------------------------------------------------------
    async def _send_line(self, line: str) -> None:
        assert self._writer is not None
        self._writer.write(line.encode() + b"\r\n")
        await self._writer.drain()

    async def _refuse(self, cmd: int, option: int) -> None:
        """Answer a telnet option negotiation with a flat refusal."""
        assert self._writer is not None
        if cmd == _DO:
            resp = bytes((_IAC, _WONT, option))
        elif cmd == _WILL:
            resp = bytes((_IAC, _DONT, option))
        else:
            return
        self._writer.write(resp)
        await self._writer.drain()

    async def _handle_negotiation(self, raw: bytes) -> None:
        i = 0
        while i + 2 < len(raw) + 1:
            if i + 2 >= len(raw):
                break
            if raw[i] == _IAC and raw[i + 1] in (_DO, _WILL, _DONT, _WONT):
                await self._refuse(raw[i + 1], raw[i + 2])
                i += 3
            else:
                i += 1

    async def _read_until(self, needle: bytes, *, timeout: float) -> bytes:
        assert self._reader is not None
        deadline = asyncio.get_running_loop().time() + timeout
        while needle not in self._buf:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"timed out waiting for {needle!r}")
            chunk = await asyncio.wait_for(self._reader.read(4096), timeout=remaining)
            if not chunk:
                raise ConnectionError("telnet connection closed")
            raw = bytes(self._pending) + chunk
            await self._handle_negotiation(raw)
            clean, self._pending = _strip_telnet(bytearray(raw))
            self._buf.extend(clean)
        idx = self._buf.index(needle) + len(needle)
        out = bytes(self._buf[:idx])
        del self._buf[:idx]
        return out


class SshShell:
    """Run commands over the system ``ssh`` client, one subprocess per command.

    A persistent master connection is out of scope; routers expose only a few
    commands during rooting, so per-command exec keeps the code simple and safe.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = 22,
        username: str = "root",
        ssh_path: str = "ssh",
        options: tuple[str, ...] = (
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "BatchMode=yes",
        ),
    ) -> None:
        self.host = validate_host(host)
        self.port = port
        self.username = validate_username(username)
        self.ssh_path = ssh_path
        self.options = options

    async def connect(self) -> None:  # nothing to do; exec is per-command
        return None

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult:
        host = validate_host(self.host)
        user = validate_username(self.username)
        port = int(self.port)
        if not 0 < port < 65536:
            raise ValueError("bad port")
        dest = f"{user}@{host}"
        argv = [
            self.ssh_path, "-p", str(port),
            *self.options,
            "--", dest, command,
        ]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            raise
        return ShellResult(
            stdout=out.decode("utf-8", "replace").strip(),
            stderr=err.decode("utf-8", "replace").strip(),
            exit_code=proc.returncode,
        )

    async def close(self) -> None:
        return None
