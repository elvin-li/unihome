"""Safety net: tests may only open sockets to loopback."""
import ipaddress
import socket

import pytest

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _check(addr):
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

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


@pytest.fixture
def sockdir():
    """Short private directory for Unix sockets (sun_path is limited to ~104 bytes)."""
    import shutil
    import tempfile
    d = tempfile.mkdtemp(prefix="uhl")
    yield d
    shutil.rmtree(d, ignore_errors=True)
