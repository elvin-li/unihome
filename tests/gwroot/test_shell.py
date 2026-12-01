"""Shell backends: telnet IAC stripping + loopback login/run, ssh subprocess."""
from __future__ import annotations

import asyncio
import os
import stat

import pytest

from unihome.transports.gateway_root.shell import (
    SshShell,
    TelnetShell,
    _strip_telnet,
)

_IAC, _DO, _WILL, _SB, _SE = 255, 253, 251, 250, 240


def test_strip_telnet_removes_negotiation():
    data = bytearray(bytes((_IAC, _DO, 1)) + b"log" + bytes((_IAC, _WILL, 3)) + b"in:")
    clean, leftover = _strip_telnet(data)
    assert clean == b"login:"
    assert leftover == bytearray()


def test_strip_telnet_escaped_ff_and_subneg():
    data = bytearray(b"a" + bytes((_IAC, _IAC)) + b"b"
                     + bytes((_IAC, _SB, 24)) + b"xyz" + bytes((_IAC, _SE)) + b"c")
    clean, leftover = _strip_telnet(data)
    assert clean == b"a\xffbc"
    assert leftover == bytearray()


def test_strip_telnet_keeps_incomplete_tail():
    data = bytearray(b"ok" + bytes((_IAC, _DO)))  # option byte missing
    clean, leftover = _strip_telnet(data)
    assert clean == b"ok"
    assert bytes(leftover) == bytes((_IAC, _DO))


async def test_telnet_login_and_run_loopback():
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # negotiate then prompt, to exercise IAC stripping
        writer.write(bytes((_IAC, _DO, 1)) + b"login:")
        await writer.drain()
        await reader.readline()  # username
        writer.write(b"Password:")
        await writer.drain()
        await reader.readline()  # password
        writer.write(b"# ")
        await writer.drain()
        line = await reader.readline()
        assert b"uname" in line
        writer.write(b"Linux gw\r\n__uh_done__ 0\r\n# ")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        shell = TelnetShell("127.0.0.1", port=port, password="secret")
        await shell.connect()
        res = await shell.run("uname -a")
        await shell.close()
    assert res.stdout == "Linux gw"
    assert res.exit_code == 0 and res.ok


async def test_ssh_subprocess(tmp_path):
    script = tmp_path / "fakessh.sh"
    script.write_text('#!/bin/sh\necho "ok:$*"\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    shell = SshShell("10.0.0.9", username="root", ssh_path=str(script))
    await shell.connect()
    res = await shell.run("id")
    await shell.close()
    assert res.exit_code == 0
    assert "ok:" in res.stdout and "root@10.0.0.9" in res.stdout and "id" in res.stdout
