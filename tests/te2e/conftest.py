"""t-e2e safety net: sockets may only reach loopback (connect and sendto), never the LAN."""
from __future__ import annotations

import ipaddress
import socket

import pytest

from ..ha.conftest import harness, hass, spec_loader, ws  # noqa: F401  (HA harness fixtures)

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_sendto = socket.socket.sendto


def _check(addr) -> None:
    if isinstance(addr, tuple) and addr:
        host = addr[0]
        try:
            ip = ipaddress.ip_address(host)
        except ValueError as exc:
            raise AssertionError(f"tests must not resolve/connect to names: {host!r}") from exc
        if not ip.is_loopback:
            raise AssertionError(f"tests must not connect to non-loopback {host}")


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch):
    def connect(self, addr):
        _check(addr)
        return _real_connect(self, addr)

    def connect_ex(self, addr):
        _check(addr)
        return _real_connect_ex(self, addr)

    def sendto(self, data, *args):
        _check(args[-1])
        return _real_sendto(self, data, *args)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)


@pytest.fixture
def sockdir():
    """Short private directory for Unix sockets (sun_path is limited to ~104 bytes)."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="uhe")
    yield d
    shutil.rmtree(d, ignore_errors=True)
