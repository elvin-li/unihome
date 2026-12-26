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
import contextlib
import logging
import math
import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from unihome.net.engine import configure_tcp_socket, finish_cleanup, kill_process, safe_close_writer, validate_host
from unihome.transports._common import coerce_int, is_valid_port

_LOG = logging.getLogger(__name__)

# Telnet protocol bytes we must handle well enough to refuse every option.
_IAC = 255
_DONT, _DO, _WONT, _WILL = 254, 253, 252, 251
_SB, _SE = 250, 240


_USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")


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


def _validate_telnet_creds(username: str, password: str) -> None:
    if not isinstance(username, str) or any(ch in username for ch in ("\r", "\n", "\x00")):
        raise ValueError("bad username")
    if username:
        validate_username(username)
    if not isinstance(password, str) or any(ch in password for ch in ("\r", "\n", "\x00")):
        raise ValueError("bad password")


def _scan_telnet(buf: bytes | bytearray) -> tuple[bytes, bytearray, list[tuple[int, int]]]:
    """Extract plain bytes, trailing incomplete IAC bytes, and option negotiations."""
    out = bytearray()
    negs: list[tuple[int, int]] = []
    i = 0
    n = len(buf)
    while i < n:
        b = buf[i]
        if b != _IAC:
            out.append(b)
            i += 1
            continue
        if i + 1 >= n:
            return bytes(out), bytearray(buf[i:]), negs
        cmd = buf[i + 1]
        if cmd == _IAC:  # escaped literal 0xFF
            out.append(_IAC)
            i += 2
        elif cmd in (_DO, _DONT, _WILL, _WONT):
            if i + 2 >= n:
                return bytes(out), bytearray(buf[i:]), negs
            negs.append((cmd, buf[i + 2]))
            i += 3  # option byte follows; we answer elsewhere
        elif cmd == _SB:  # sub-negotiation until IAC SE
            j = i + 2
            while j + 1 < n:
                if buf[j] == _IAC:
                    if buf[j + 1] == _SE:
                        break
                    if buf[j + 1] == _IAC:
                        j += 2
                        continue
                j += 1
            if j + 1 >= n:
                return bytes(out), bytearray(buf[i:]), negs
            i = j + 2
        else:
            i += 2
    return bytes(out), bytearray(), negs


def _strip_telnet(buf: bytearray) -> tuple[bytes, bytearray]:
    """Pull plain bytes out of a telnet stream, dropping IAC negotiations.

    Returns (clean_bytes, leftover) where leftover holds an incomplete trailing
    IAC sequence to be prepended to the next chunk.
    """
    clean, leftover, _ = _scan_telnet(buf)
    return clean, leftover


class TelnetShell:
    """Best-effort telnet client: refuse every option, login, run commands.

    Commands are run by sending ``<cmd>; echo <sentinel> $?`` and reading until
    the sentinel, so a single long-lived session can run many commands.
    """

    __slots__ = (
        "_buf",
        "_connect_timeout",
        "_login_prompt",
        "_password",
        "_password_prompt",
        "_pending",
        "_reader",
        "_shell_prompt",
        "_writer",
        "host",
        "port",
        "username",
    )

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
        connect_timeout: float = 5.0,
    ) -> None:
        self.host = validate_host(host)
        port_i = coerce_int(port)
        if not is_valid_port(port_i):
            raise ValueError("bad port")
        assert port_i is not None
        self.port = port_i
        _validate_telnet_creds(username, password)
        self.username = username
        self._password = password
        self._login_prompt = login_prompt
        self._password_prompt = password_prompt
        self._shell_prompt = shell_prompt
        if isinstance(connect_timeout, bool):
            raise ValueError("bad connect_timeout")
        ct_f = float(connect_timeout)
        if not math.isfinite(ct_f):
            raise ValueError("bad connect_timeout")
        self._connect_timeout = max(0.5, ct_f)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buf = bytearray()
        self._pending = bytearray()  # incomplete IAC tail

    def __repr__(self) -> str:
        return f"TelnetShell(host={self.host!r}, port={self.port!r})"

    async def connect(self) -> None:
        self.host = validate_host(self.host)
        _validate_telnet_creds(self.username, self._password)
        self._buf.clear()
        self._pending.clear()
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port),
            timeout=self._connect_timeout,
        )
        try:
            configure_tcp_socket(self._writer)
        except BaseException:
            await self.close()
            raise
        login_needles = (
            (self._login_prompt, b"Login:", b"Username:", b"username:")
            if self._login_prompt == b"login:"
            else (self._login_prompt,)
        )
        pw_needles = (
            (self._password_prompt, b"Password:", b"password:")
            if self._password_prompt == b"assword:"
            else (self._password_prompt,)
        )
        shell_needles = (
            (self._shell_prompt, b"$ ")
            if self._shell_prompt == b"#" and self.username != "root"
            else (self._shell_prompt,)
        )
        fail_needles = (b"Login incorrect", b"login incorrect", b"Authentication failed")
        try:
            kind, _ = await self._read_until_any(
                [("login", login_needles), ("password", pw_needles), ("shell", shell_needles)],
                timeout=10,
            )
            if kind == "login":
                await self._send_line(self.username)
                kind, _ = await self._read_until_any(
                    [("password", pw_needles), ("shell", shell_needles), ("fail", fail_needles)],
                    timeout=10,
                )
            if kind == "password":
                await self._send_line(self._password)
                kind, _ = await self._read_until_any(
                    [("shell", shell_needles), ("fail", fail_needles), ("login", login_needles)],
                    timeout=10,
                )
            if kind in ("fail", "login") and self.username == "admin" and self._password == "":
                # Xiaomi Multimode Gateway (mgl03) stock firmware often sets admin password to "admin".
                if kind == "fail":
                    with contextlib.suppress(ConnectionError, TimeoutError):
                        kind, _ = await self._read_until_any([("login", login_needles)], timeout=2.0)
                if kind == "login":
                    with contextlib.suppress(ConnectionError, TimeoutError):
                        await self._send_line("admin")
                        kind, _ = await self._read_until_any(
                            [("password", pw_needles), ("shell", shell_needles), ("fail", fail_needles)],
                            timeout=10,
                        )
                        if kind == "password":
                            await self._send_line("admin")
                            kind, _ = await self._read_until_any(
                                [("shell", shell_needles), ("fail", fail_needles), ("login", login_needles)],
                                timeout=10,
                            )
            if kind in ("fail", "login") and self.username == "root":
                # Realtek M1S / mgl03 uses "admin" (with empty password or default "admin") instead of "root".
                admin_shell_needles = (
                    (self._shell_prompt, b"$ ")
                    if self._shell_prompt == b"#"
                    else (self._shell_prompt,)
                )
                admin_pws = ("", "admin") if self._password == "" else (self._password,)
                for admin_pw in admin_pws:
                    if kind == "fail":
                        with contextlib.suppress(ConnectionError, TimeoutError):
                            kind, _ = await self._read_until_any([("login", login_needles)], timeout=2.0)
                    if kind != "login":
                        break
                    with contextlib.suppress(ConnectionError, TimeoutError):
                        await self._send_line("admin")
                        kind, _ = await self._read_until_any(
                            [("password", pw_needles), ("shell", admin_shell_needles), ("fail", fail_needles)],
                            timeout=10,
                        )
                        if kind == "password":
                            await self._send_line(admin_pw)
                            kind, _ = await self._read_until_any(
                                [("shell", admin_shell_needles), ("fail", fail_needles), ("login", login_needles)],
                                timeout=10,
                            )
                    if kind == "shell":
                        break
            if kind != "shell":
                raise PermissionError("telnet authentication failed")
        except BaseException:
            await self.close()
            raise
        _LOG.info("telnet shell ready on %s:%s", self.host, self.port)

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult:
        if self._writer is None:
            raise RuntimeError("TelnetShell.connect() must be awaited first")
        sentinel = "__uh_done__"
        cmd_sentinel = '__uh_""done__'
        await self._send_line(f"{command}; echo {cmd_sentinel} $?")
        before = await self._read_until(sentinel.encode(), timeout=timeout)
        tail = await self._read_until(b"\n", timeout=timeout)
        code_str = tail.decode("utf-8", "replace").strip()
        code_body = code_str[1:] if code_str.startswith("-") else code_str
        code = int(code_str) if code_str.isascii() and code_body.isdigit() and len(code_str) <= 12 else None
        body = before.decode("utf-8", "replace").splitlines()
        # drop the final sentinel line and the echoed command line if present
        if body and sentinel in body[-1]:
            body = body[:-1]
        if body and (command in body[0] or cmd_sentinel in body[0]):
            body = body[1:]
        return ShellResult(stdout="\n".join(body).strip(), exit_code=code)

    async def close(self) -> None:
        w, self._writer, self._reader = self._writer, None, None
        self._buf.clear()
        self._pending.clear()
        await safe_close_writer(w, timeout=1.0)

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
        _, _, negs = _scan_telnet(raw)
        for cmd, opt in negs:
            await self._refuse(cmd, opt)

    async def _read_chunk(self, timeout: float) -> None:
        assert self._reader is not None
        chunk = await asyncio.wait_for(self._reader.read(4096), timeout=timeout)
        if not chunk:
            raise ConnectionError("telnet connection closed")
        raw = bytes(self._pending) + chunk
        clean, self._pending, negs = _scan_telnet(raw)
        for cmd, opt in negs:
            await self._refuse(cmd, opt)
        if len(self._buf) + len(clean) > 1 << 20:
            raise ConnectionError("telnet output exceeded buffer limit")
        self._buf.extend(clean)

    async def _read_until_any(
        self,
        groups: list[tuple[str, tuple[bytes, ...]]],
        *,
        timeout: float,
    ) -> tuple[str, bytes]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            best_idx: int | None = None
            best_end = 0
            best_kind = ""
            for kind, needles in groups:
                for needle in needles:
                    pos = self._buf.find(needle)
                    if pos != -1 and (best_idx is None or pos < best_idx):
                        best_idx = pos
                        best_end = pos + len(needle)
                        best_kind = kind
                        break
            if best_idx is not None:
                out = bytes(self._buf[:best_end])
                del self._buf[:best_end]
                return best_kind, out
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                expected = [n for _, ns in groups for n in ns[:1]]
                raise TimeoutError(f"timed out waiting for {expected!r}")
            await self._read_chunk(remaining)

    async def _read_until(self, needle: bytes, *, timeout: float) -> bytes:
        deadline = asyncio.get_running_loop().time() + timeout
        while needle not in self._buf:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"timed out waiting for {needle!r}")
            await self._read_chunk(remaining)
        idx = self._buf.index(needle) + len(needle)
        out = bytes(self._buf[:idx])
        del self._buf[:idx]
        return out


class SshShell:
    """Run commands over the system ``ssh`` client, one subprocess per command.

    A persistent master connection is out of scope; routers expose only a few
    commands during rooting, so per-command exec keeps the code simple and safe.
    """

    __slots__ = ("host", "options", "port", "ssh_path", "username")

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
        port_i = coerce_int(port)
        if not is_valid_port(port_i):
            raise ValueError("bad port")
        assert port_i is not None
        self.port = port_i
        self.username = validate_username(username)
        self.ssh_path = ssh_path
        self.options = options

    async def connect(self) -> None:  # nothing to do; exec is per-command
        return None

    async def run(self, command: str, *, timeout: float = 15.0) -> ShellResult:
        host = validate_host(self.host)
        user = validate_username(self.username)
        port = coerce_int(self.port)
        if not is_valid_port(port):
            raise ValueError("bad port")
        dest = f"{user}@{host}"
        argv = [
            self.ssh_path, "-p", str(port),
            *self.options,
            "--", dest, command,
        ]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except (TimeoutError, asyncio.CancelledError):
            await finish_cleanup(kill_process(proc))
            raise
        return ShellResult(
            stdout=out.decode("utf-8", "replace").strip(),
            stderr=err.decode("utf-8", "replace").strip(),
            exit_code=proc.returncode,
        )

    async def close(self) -> None:
        return None
