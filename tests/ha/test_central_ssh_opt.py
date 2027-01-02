"""Offline unit tests for CentralSshBridge & CentralMipsTransport SSH fast-link optimizations."""
from __future__ import annotations

import asyncio
import math
from typing import Any

import pytest

from unihome.core.bus import EventBus
from unihome.transports.central_mips.ssh_bridge import (
    CentralSshBridge,
    CentralSshConfig,
    CentralSshError,
    CentralSshProbe,
    _wait_tcp_open,
)
from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport


class _FakeProc:
    def __init__(self, returncode: int | None = None) -> None:
        self.returncode = returncode
        self.stderr = None

    def terminate(self) -> None:
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode or 0


def test_ssh_config_validated_rejects_bool_and_non_finite_timeout() -> None:
    for bad in (True, False, float("nan"), float("inf"), float("-inf"), "not-a-number"):
        cfg = CentralSshConfig(enabled=True, host="192.168.1.1", connect_timeout=bad)  # type: ignore[arg-type]
        validated = cfg.validated()
        assert validated.connect_timeout == 8.0
        assert math.isfinite(validated.connect_timeout)

    assert CentralSshConfig(enabled=True, host="192.168.1.1", connect_timeout=0.5).validated().connect_timeout == 2.0
    assert CentralSshConfig(enabled=True, host="192.168.1.1", connect_timeout=99.0).validated().connect_timeout == 30.0


@pytest.mark.asyncio
async def test_ssh_bridge_caches_probe_across_reconnects_and_invalidates_on_launch_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "unihome.transports.central_mips.ssh_bridge._pick_free_loopback_port",
        lambda: 41234,
    )
    probes = 0

    async def fake_probe(cfg: CentralSshConfig) -> CentralSshProbe:
        nonlocal probes
        probes += 1
        return CentralSshProbe(
            reachable=True,
            host=cfg.host,
            local_mips_port=1883,
            plaintext_available=True,
            has_socat=False,
            recommended_mode="ssh_tunnel",
        )

    fail_wait = False

    async def fake_spawn(argv: list[str], env: dict[str, str] | None) -> _FakeProc:
        return _FakeProc()

    async def fake_wait(host: str, port: int, timeout: float, proc: Any) -> None:
        if fail_wait:
            raise CentralSshError("simulated tunnel launch failure")

    bridge = CentralSshBridge(
        CentralSshConfig(enabled=True, host="192.168.1.1", mode="ssh_tunnel", remote_port=0),
        probe_fn=fake_probe,
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
    )

    ep1 = await bridge.start()
    assert ep1 == ("127.0.0.1", 41234)
    assert probes == 1
    assert bridge.last_probe is not None
    assert bridge.last_probe.local_mips_port == 1883

    await bridge.stop()
    ep2 = await bridge.start()
    assert ep2 == ("127.0.0.1", 41234)
    assert probes == 1  # reused cached probe

    # When launch fails using cached probe, cache is invalidated so next start re-probes.
    await bridge.stop()
    fail_wait = True
    with pytest.raises(CentralSshError, match="simulated tunnel launch failure"):
        await bridge.start()
    assert bridge.last_probe is None

    fail_wait = False
    ep3 = await bridge.start()
    assert ep3 == ("127.0.0.1", 41234)
    assert probes == 2
    assert bridge.last_probe is not None
    await bridge.stop()


@pytest.mark.asyncio
async def test_wait_tcp_open_uses_adaptive_polling_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    sleeps: list[float] = []

    async def fake_tcp_probe(host: str, port: int, timeout: float = 0.5) -> float | None:
        nonlocal attempts
        attempts += 1
        return 1.0 if attempts >= 4 else None

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("unihome.transports.central_mips.ssh_bridge.tcp_probe", fake_tcp_probe)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    await _wait_tcp_open("127.0.0.1", 1883, timeout=5.0)
    assert attempts == 4
    assert sleeps == [0.03, 0.06, 0.12]


def test_central_mips_transport_invalidates_cached_ssh_probe_on_failure() -> None:
    bus = EventBus()
    tr = CentralMipsTransport(
        bus,
        CentralMipsConfig(
            enabled=True,
            ssh={"enabled": True, "host": "192.168.1.1", "port": 22, "user": "root"},
        ),
    )
    probe = CentralSshProbe(
        reachable=True,
        host="192.168.1.1",
        local_mips_port=1883,
        plaintext_available=True,
    )
    tr._last_ssh_probe = (("192.168.1.1", 22, "root"), probe)
    assert tr._last_ssh_probe is not None
    tr._note_ssh_failure()
    assert tr._last_ssh_probe is None
