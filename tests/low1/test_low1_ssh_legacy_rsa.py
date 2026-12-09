"""R9 L2: ``ssh-rsa`` (SHA-1) is only enabled for a retry after a modern handshake failed."""
from __future__ import annotations

import asyncio
from typing import Any

from unihome.transports.central_mips.ssh_bridge import (
    CentralSshBridge,
    CentralSshConfig,
    CentralSshError,
    _base_ssh_argv,
    needs_legacy_rsa,
    probe_central_ssh,
)

HOST = "10.0.0.2"
NO_HOSTKEY = (
    "Unable to negotiate with 10.0.0.2 port 22: no matching host key type found. Their offer: ssh-rsa"
)
OK_OUT = "MODEL=RD08\nPORTS=127.0.0.1:1883,\nSOCAT=1\nPYTHON3=0\nCENTRAL=1\n"


def _has_rsa(argv: list[str]) -> bool:
    return any("ssh-rsa" in a for a in argv)


def test_default_argv_has_no_ssh_rsa_and_legacy_argv_has_both_options() -> None:
    cfg = CentralSshConfig(enabled=True, host=HOST, key_path="/k/id").validated()
    assert not _has_rsa(_base_ssh_argv(cfg))
    legacy = _base_ssh_argv(cfg, legacy_rsa=True)
    assert "HostKeyAlgorithms=+ssh-rsa" in legacy and "PubkeyAcceptedAlgorithms=+ssh-rsa" in legacy


def test_needs_legacy_rsa_only_for_algorithm_negotiation_errors() -> None:
    assert needs_legacy_rsa(NO_HOSTKEY)
    assert needs_legacy_rsa("send_pubkey_test: no mutual signature algorithm")
    assert not needs_legacy_rsa("Permission denied (publickey,password).")
    assert not needs_legacy_rsa("")


async def test_probe_modern_handshake_succeeds_without_ssh_rsa() -> None:
    calls: list[list[str]] = []

    async def runner(argv: list[str], env: Any, timeout: float) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, OK_OUT, ""

    res = await probe_central_ssh({"host": HOST}, runner=runner)
    assert res.reachable and not res.legacy_rsa
    assert len(calls) == 1 and not _has_rsa(calls[0])


async def test_probe_retries_with_ssh_rsa_only_after_no_matching_host_key() -> None:
    calls: list[list[str]] = []

    async def runner(argv: list[str], env: Any, timeout: float) -> tuple[int, str, str]:
        calls.append(list(argv))
        if not _has_rsa(argv):
            return 255, "", NO_HOSTKEY
        return 0, OK_OUT, ""

    res = await probe_central_ssh({"host": HOST}, runner=runner)
    assert res.reachable and res.legacy_rsa and res.local_mips_port == 1883
    assert [_has_rsa(c) for c in calls] == [False, True]


async def test_probe_does_not_retry_on_other_failures() -> None:
    calls: list[list[str]] = []

    async def runner(argv: list[str], env: Any, timeout: float) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 255, "", "Permission denied (publickey,password)."

    res = await probe_central_ssh({"host": HOST, "password": "pw"}, runner=runner)
    assert not res.reachable and len(calls) == 1 and not _has_rsa(calls[0])


class _Proc:
    def __init__(self, rc: int | None, err: bytes = b"") -> None:
        self.returncode = rc
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_data(err)
        self.stderr.feed_eof()

    def terminate(self) -> None:
        self.returncode = -15

    async def wait(self) -> int:
        return self.returncode or 0


async def test_bridge_retries_once_with_ssh_rsa_when_the_modern_ssh_exits_early() -> None:
    argvs: list[list[str]] = []

    async def spawn(argv: list[str], env: Any) -> _Proc:
        argvs.append(list(argv))
        return _Proc(255, NO_HOSTKEY.encode()) if not _has_rsa(argv) else _Proc(None)

    async def wait(host: str, port: int, timeout: float, proc: Any) -> None:
        if proc.returncode is not None:
            raise CentralSshError(f"ssh bridge exited early (rc={proc.returncode})")

    bridge = CentralSshBridge({"host": HOST, "remote_port": 1883}, spawn_fn=spawn, wait_fn=wait)
    await bridge.start()
    assert [_has_rsa(a) for a in argvs] == [False, True]
    assert bridge.running
    await bridge.stop()
    # the next start on the same bridge goes straight to the legacy options
    await bridge.start()
    assert _has_rsa(argvs[-1]) and len(argvs) == 3
    await bridge.stop()


async def test_bridge_does_not_retry_when_the_failure_is_not_an_algorithm_mismatch() -> None:
    argvs: list[list[str]] = []

    async def spawn(argv: list[str], env: Any) -> _Proc:
        argvs.append(list(argv))
        return _Proc(255, b"Permission denied (publickey).")

    async def wait(host: str, port: int, timeout: float, proc: Any) -> None:
        raise CentralSshError("ssh bridge exited early (rc=255)")

    bridge = CentralSshBridge({"host": HOST, "remote_port": 1883}, spawn_fn=spawn, wait_fn=wait)
    try:
        await bridge.start()
    except CentralSshError:
        pass
    else:  # pragma: no cover
        raise AssertionError("start() should have failed")
    assert len(argvs) == 1 and not _has_rsa(argvs[0])


async def test_bridge_gives_up_after_the_legacy_retry_also_fails() -> None:
    argvs: list[list[str]] = []

    async def spawn(argv: list[str], env: Any) -> _Proc:
        argvs.append(list(argv))
        return _Proc(255, NO_HOSTKEY.encode())

    async def wait(host: str, port: int, timeout: float, proc: Any) -> None:
        raise CentralSshError("ssh bridge exited early (rc=255)")

    bridge = CentralSshBridge({"host": HOST, "remote_port": 1883}, spawn_fn=spawn, wait_fn=wait)
    try:
        await bridge.start()
    except CentralSshError:
        pass
    assert len(argvs) == 2
    assert bridge.endpoint is None and bridge._proc is None


async def test_bridge_takes_legacy_flag_from_the_probe() -> None:
    from unihome.transports.central_mips.ssh_bridge import CentralSshProbe

    async def probe(cfg: Any) -> CentralSshProbe:
        return CentralSshProbe(reachable=True, host=HOST, local_mips_port=1883, plaintext_available=True, legacy_rsa=True)

    argvs: list[list[str]] = []

    async def spawn(argv: list[str], env: Any) -> _Proc:
        argvs.append(list(argv))
        return _Proc(None)

    async def wait(host: str, port: int, timeout: float, proc: Any) -> None:
        return None

    bridge = CentralSshBridge({"host": HOST}, probe_fn=probe, spawn_fn=spawn, wait_fn=wait)
    await bridge.start()
    assert len(argvs) == 1 and _has_rsa(argvs[0])
    await bridge.stop()


async def test_tcp_probe_returns_none_on_runtime_error(monkeypatch: Any) -> None:
    from unihome.net.engine import tcp_probe

    async def boom(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("File descriptor 30 is used by transport")

    monkeypatch.setattr(asyncio, "open_connection", boom)
    assert await tcp_probe("127.0.0.1", 18889, timeout=0.2) is None


async def test_bridge_honors_probe_lan_direct_open_without_spawning() -> None:
    from unihome.transports.central_mips.ssh_bridge import CentralSshProbe

    async def direct_false(_h: str, _p: int, _t: float) -> bool:
        return False

    async def probe(_cfg: Any) -> CentralSshProbe:
        return CentralSshProbe(
            reachable=True,
            host=HOST,
            local_mips_port=1883,
            plaintext_available=True,
            has_socat=True,
            lan_direct_open=True,
            recommended_mode="lan_direct",
        )

    spawn_calls: list[Any] = []

    async def spawn(argv: list[str], env: Any) -> Any:
        spawn_calls.append(argv)
        raise AssertionError("spawn must not run when lan_direct_open is True")

    bridge = CentralSshBridge(
        {"host": HOST, "mode": "lan_direct", "lan_port": 18889, "plaintext": True},
        probe_fn=probe,
        spawn_fn=spawn,
        direct_probe_fn=direct_false,
    )
    ep = await bridge.start()
    assert ep == (HOST, 18889)
    assert bridge.active_mode == "lan_direct"
    assert bridge.use_tls is False
    assert spawn_calls == []


async def test_central_mips_start_recovers_from_runtime_error_and_skips_certs_on_plaintext(
    monkeypatch: Any,
) -> None:
    from unihome.core.bus import EventBus
    from unihome.transports.central_mips.transport import CentralMipsConfig, CentralMipsTransport

    cert_calls = 0

    class BoomCertProvider:
        generation = 0

        async def get_certs(self) -> Any:
            nonlocal cert_calls
            cert_calls += 1
            raise RuntimeError("cert fetch triggered")

    class BoomBridge:
        use_tls = False
        active_mode = "lan_direct"
        remote_port = 8884

        async def start(self) -> tuple[str, int]:
            raise RuntimeError("transient fd reuse")

        async def stop(self) -> None:
            return None

    tr = CentralMipsTransport(
        EventBus(),
        CentralMipsConfig(
            enabled=True,
            client_id="cid_test_1",
            ssh={"enabled": True, "host": HOST, "lan_port": 18889, "mode": "lan_direct", "plaintext": True},
        ),
        cert_provider=BoomCertProvider(),
        ssh_bridge_factory=lambda _cfg: BoomBridge(),
    )

    class BoomBrowser:
        async def browse(self, *_a: Any, **_kw: Any) -> list[Any]:
            raise RuntimeError("no mdns")

    tr._browser = BoomBrowser()
    await tr.start()
    try:
        assert tr.state != "connecting"
        assert tr.health.errors >= 1
        assert tr._supervisor is not None and not tr._supervisor.done()
    finally:
        await tr.stop()

    # Plaintext lan_direct with client_id connects without touching cert_provider.get_certs()
    ok_bridge = CentralSshBridge({"host": HOST, "mode": "lan_direct", "lan_port": 18889, "plaintext": True})
    monkeypatch.setattr(ok_bridge, "start", lambda: asyncio.sleep(0, result=(HOST, 18889)))
    ok_bridge.use_tls = False
    ok_bridge.active_mode = "lan_direct"
    ok_bridge.remote_port = 8884
    tr2 = CentralMipsTransport(
        EventBus(),
        CentralMipsConfig(
            enabled=True,
            client_id="cid_test_2",
            ssh={"enabled": True, "host": HOST, "lan_port": 18889, "mode": "lan_direct", "plaintext": True},
        ),
        cert_provider=BoomCertProvider(),
        ssh_bridge_factory=lambda _cfg: ok_bridge,
    )
    from unihome.transports.central_mips import mqtt as cm_mqtt

    class FakeMqtt:
        connected = True
        receive_maximum = 65535
        peer_cert = None
        peer_cert_der = None

        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def connect(self, *a: Any, **kw: Any) -> None:
            return None

        async def subscribe(self, filters: Any) -> list[int]:
            return [0] * len(filters)

        async def ping(self, timeout: float = 2.0) -> float:
            return 1.2

        async def disconnect(self) -> None:
            self.connected = False

    monkeypatch.setattr(cm_mqtt, "MqttClient", FakeMqtt)
    monkeypatch.setattr("unihome.transports.central_mips.transport.MqttClient", FakeMqtt)
    monkeypatch.setattr(tr2, "list_devices", lambda: asyncio.sleep(0, result=[]))
    cert_calls = 0
    await tr2._connect_once()
    try:
        assert tr2.state == "connected"
        assert tr2.channel == "lan_direct"
        assert cert_calls == 0
    finally:
        await tr2.stop()
