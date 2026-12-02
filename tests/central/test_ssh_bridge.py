"""Unit tests for hardware central hub SSH fast-link (ssh_bridge + CentralMipsTransport + stack)."""
from __future__ import annotations

import os
import stat

import pytest

from unihome.core import bus as B
from unihome.core.bus import EventBus
from unihome.core.hub import Hub
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.stack import Providers, StackParts, build_stack
from unihome.transports.central_mips import (
    CentralMipsTransport,
    CentralSshBridge,
    CentralSshConfig,
    CentralSshError,
    CentralSshProbe,
    CertSlot,
    StaticCertProvider,
    probe_central_ssh,
)
from unihome.transports.central_mips.ssh_bridge import parse_probe_output

from .dnsbuild import FakeBrowser, profile, response
from .fakes import FakeHub, Pki

FAST = {
    "request_timeout": 0.5,
    "connect_timeout": 2.0,
    "reconnect_min": 0.05,
    "reconnect_max": 0.2,
    "keepalive": 0,
    "rediscover_interval": 0.1,
}


class _FakeProc:
    def __init__(self, rc: int | None = None) -> None:
        self.returncode = rc
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


@pytest.mark.parametrize("bad", [
    {"host": ""},
    {"host": "-oProxyCommand=evil"},
    {"host": "10.0.0.1; reboot"},
    {"host": "10.0.0.1", "user": "-root"},
    {"host": "10.0.0.1", "user": "root;id"},
    {"host": "10.0.0.1", "port": 0},
    {"host": "10.0.0.1", "port": 70000},
    {"host": "10.0.0.1", "port": True},
    {"host": "10.0.0.1", "key_path": "-oSomething"},
])
def test_validate_rejects_injection_and_bad_values(bad):
    with pytest.raises(ValueError):
        CentralSshConfig.from_dict(bad).validated()


def test_config_repr_hides_password():
    cfg = CentralSshConfig(enabled=True, host="10.0.0.2", password="super-secret-router-pw")
    assert "super-secret-router-pw" not in repr(cfg)


def test_parse_probe_output_rd08_plaintext_and_socat():
    out = (
        "MODEL=RD08\n"
        "PORTS=127.0.0.1:1883,0.0.0.0:18883,0.0.0.0:22,127.0.0.1:54322,\n"
        "SOCAT=1\n"
        "PYTHON3=0\n"
        "CENTRAL=1\n"
    )
    p = parse_probe_output("10.0.0.2", out)
    assert p.reachable is True
    assert p.model == "RD08"
    assert p.local_mips_port == 1883
    assert p.plaintext_available is True
    assert p.has_socat is True
    assert p.has_python3 is False
    assert p.central_running is True
    assert p.recommended_mode == "lan_direct"
    assert 1883 in p.ports and 18883 in p.ports


def test_parse_probe_output_tls_only_no_socat():
    out = "MODEL=AX6000\nPORTS=0.0.0.0:18883,\nSOCAT=0\nPYTHON3=0\nCENTRAL=1\n"
    p = parse_probe_output("10.0.0.2", out)
    assert p.local_mips_port == 18883
    assert p.plaintext_available is False
    assert p.recommended_mode == "ssh_tunnel"


async def test_probe_central_ssh_password_uses_ephemeral_askpass_not_argv():
    seen: dict = {}

    async def fake_runner(argv, env, timeout):
        seen["argv"] = list(argv)
        seen["env"] = dict(env or {})
        askpass = seen["env"].get("SSH_ASKPASS")
        seen["askpass_exists_during_run"] = bool(askpass and os.path.exists(askpass))
        seen["askpass_mode"] = stat.S_IMODE(os.stat(askpass).st_mode) if askpass else 0
        seen["askpass_body"] = open(askpass, "rb").read() if askpass else b""
        return 0, "MODEL=RD08\nPORTS=127.0.0.1:1883,\nSOCAT=1\nPYTHON3=0\nCENTRAL=1\n", ""

    secret = "router-pw-xyz-999"
    res = await probe_central_ssh(
        {"host": "10.0.0.2", "user": "root", "password": secret},
        runner=fake_runner,
    )
    assert res.reachable is True and res.local_mips_port == 1883
    # Secret must never be in argv or written inside the askpass script file.
    assert all(secret not in a for a in seen["argv"])
    assert seen["askpass_exists_during_run"] is True
    assert seen["askpass_mode"] == 0o700
    assert secret.encode() not in seen["askpass_body"]
    assert seen["env"]["UNIHOME_SSH_PASS"] == secret
    # Ephemeral askpass script must be removed immediately after probe finishes.
    assert not os.path.exists(seen["env"]["SSH_ASKPASS"])


async def test_probe_central_ssh_handles_nonzero_exit_and_timeout():
    async def fail_runner(argv, env, timeout):
        return 255, "", "Permission denied (publickey,password)\nmore"

    res = await probe_central_ssh({"host": "10.0.0.2"}, runner=fail_runner)
    assert not res.reachable and "Permission denied" in res.error

    async def timeout_runner(argv, env, timeout):
        raise TimeoutError()

    res2 = await probe_central_ssh({"host": "10.0.0.2"}, runner=timeout_runner)
    assert not res2.reachable and "timeout" in res2.error.lower()


async def test_bridge_ssh_tunnel_and_lan_direct_lifecycle():
    spawned: list[list[str]] = []
    procs: list[_FakeProc] = []

    async def fake_probe(cfg):
        return CentralSshProbe(
            reachable=True,
            host=cfg.host,
            model="RD08",
            ports=[1883, 18883],
            local_mips_port=1883,
            plaintext_available=True,
            has_socat=True,
            central_running=True,
            recommended_mode="lan_direct",
        )

    async def fake_spawn(argv, env):
        spawned.append(list(argv))
        p = _FakeProc()
        procs.append(p)
        return p

    async def fake_wait(host, port, timeout, proc):
        return None

    # 1) ssh_tunnel mode
    b1 = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True},
        probe_fn=fake_probe,
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
    )
    ep1 = await b1.start()
    assert ep1[0] == "127.0.0.1" and ep1[1] > 0
    assert b1.use_tls is False and b1.active_mode == "ssh_tunnel" and b1.running
    assert "-N" in spawned[-1] and "-L" in spawned[-1]
    assert f"127.0.0.1:{ep1[1]}:127.0.0.1:1883" in spawned[-1]
    await b1.stop()
    assert procs[-1].terminated and not b1.running

    # 2) lan_direct mode (RAM-only socat)
    b2 = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "lan_port": 18889},
        probe_fn=fake_probe,
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
    )
    ep2 = await b2.start()
    assert ep2 == ("10.0.0.2", 18889)
    assert b2.use_tls is False and b2.active_mode == "lan_direct"
    assert "exec socat TCP-LISTEN:18889,reuseaddr,fork,nodelay TCP:127.0.0.1:1883,nodelay" in spawned[-1][-1]
    await b2.stop()
    assert procs[-1].terminated

    # 3) lan_direct falls back to ssh_tunnel when router lacks socat
    async def no_socat_probe(cfg):
        return CentralSshProbe(
            reachable=True, host=cfg.host, local_mips_port=1883, plaintext_available=True, has_socat=False
        )

    b3 = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct"},
        probe_fn=no_socat_probe,
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
    )
    ep3 = await b3.start()
    assert ep3[0] == "127.0.0.1" and b3.active_mode == "ssh_tunnel"
    await b3.stop()


async def test_central_transport_connects_plaintext_ssh_without_cert():
    hub = FakeHub(ssl_ctx=None)  # plaintext loopback broker (like router 127.0.0.1:1883)
    await hub.start()
    stopped = {"n": 0}

    class _FakeBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = cfg.mode

        async def start(self):
            return ("127.0.0.1", hub.port)

        async def stop(self):
            stopped["n"] += 1

    bus = EventBus()
    tr = CentralMipsTransport(
        bus,
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}},
        cert_provider=CertSlot(),  # NO certificate at all!
        ssh_bridge_factory=_FakeBridge,
    )
    try:
        await tr.start()
        assert tr.connected and tr.state == "connected"
        assert tr.channel == "ssh_tunnel"
        assert tr.can_reach("1001")
        vals = await tr.get_props([PropKey("1001", 2, 1)])
        assert vals[0].value is True and vals[0].code == 0
        out = await tr.set_props([PropValue(PropKey("1001", 2, 1), False)])
        assert out[0].code == 0 and hub.props[("1001", 2, 1)] is False
    finally:
        await tr.stop()
        await hub.stop()
    assert stopped["n"] >= 1 and tr.channel is None


async def test_central_transport_falls_back_to_mtls_when_ssh_fails():
    pki = Pki()
    hub = FakeHub(pki.server_context())
    await hub.start()

    class _FailingBridge:
        def __init__(self, cfg):
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            raise CentralSshError("ssh unreachable")

        async def stop(self):
            return None

    browser = FakeBrowser([response("hub", "xq.local", "127.0.0.1", hub.port, {"profile": profile(0x14, 777)})])
    tr = CentralMipsTransport(
        EventBus(),
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2"}},
        cert_provider=StaticCertProvider(pki.client_bundle()),
        browser=browser,
        ssh_bridge_factory=_FailingBridge,
    )
    try:
        await tr.start()
        assert tr.connected and tr.channel is None and tr.can_reach("1001")
    finally:
        await tr.stop()
        await hub.stop()


async def test_stack_detects_central_mips_with_ssh_without_zeroconf_or_cert():
    built_opts: list[dict] = []

    class _StubTransport:
        kind = TransportKind.CENTRAL_MIPS

        def __init__(self, opts):
            built_opts.append(dict(opts))

        async def start(self):
            pass

        async def stop(self):
            pass

        def can_reach(self, did):
            return False

    stack = await build_stack(
        {
            "transports": {
                "central_mips": {"options": {"ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel"}}}
            }
        },
        EventBus(),
        Providers(),  # no zeroconf, no cert
        parts=StackParts(factories={TransportKind.CENTRAL_MIPS: lambda ctx: _StubTransport(ctx.options)}),
    )
    st = stack.status[TransportKind.CENTRAL_MIPS]
    assert st.enabled is True and "SSH fast-link" in st.reason
    assert built_opts and built_opts[0]["ssh"]["host"] == "10.0.0.2"


def test_hub_virtual_index_o1_cache():
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:temperature-humidity-sensor:0000A00A:miaomiaoce-t2:1",
        "description": "TH Sensor",
        "services": [{
            "iid": 2,
            "type": "urn:miot-spec-v2:service:temperature-humidity-sensor:0000780D:miaomiaoce-t2:1",
            "description": "Environment",
            "properties": [
                {"iid": 1, "type": "urn:miot-spec-v2:property:temperature:00000020:miaomiaoce-t2:1",
                 "description": "Temperature", "format": "float", "access": ["read", "notify"]},
                {"iid": 2, "type": "urn:miot-spec-v2:property:relative-humidity:0000000C:miaomiaoce-t2:1",
                 "description": "Humidity", "format": "float", "access": ["read", "notify"]},
            ],
        }],
    })
    bus = EventBus()
    hub = Hub(bus, router=None)
    hub.start()
    hub.merge_devices(TransportKind.XIAOMIHUB, [DeviceInfo(did="blt.3.1", model="miaomiaoce.sensor_ht.t2", name="TH")])
    hub.set_spec("blt.3.1", spec)
    published: list[PropValue] = []
    bus.subscribe(B.PROP, published.append)
    # Publish virtual MiBeacon temperature (siid=90, piid=1)
    bus.publish(B.PROP, PropValue(PropKey("blt.3.1", 90, 1), 23.4, source=TransportKind.XIAOMIHUB))
    assert hub.cached(PropKey("blt.3.1", 2, 1)).value == 23.4
    assert id(spec) in hub._virtual_index
    idx_obj = hub._virtual_index[id(spec)]
    # Second push reuses cached O(1) index without rebuilding
    bus.publish(B.PROP, PropValue(PropKey("blt.3.1", 90, 2), 51.0, source=TransportKind.XIAOMIHUB))
    assert hub._virtual_index[id(spec)] is idx_obj
    assert hub.cached(PropKey("blt.3.1", 2, 2)).value == 51.0
    hub.stop()


def test_ssh_argv_includes_dropbear_ssh_rsa_and_password_only_flags():
    from unihome.transports.central_mips.ssh_bridge import _base_ssh_argv

    pw_argv = _base_ssh_argv(CentralSshConfig(enabled=True, host="10.0.0.2", password="secret").validated())
    assert "HostKeyAlgorithms=+ssh-rsa" in pw_argv
    assert "PubkeyAcceptedAlgorithms=+ssh-rsa" in pw_argv
    assert "PubkeyAuthentication=no" in pw_argv
    assert "PreferredAuthentications=password,keyboard-interactive" in pw_argv

    key_argv = _base_ssh_argv(CentralSshConfig(enabled=True, host="10.0.0.2", key_path="/tmp/id_rsa").validated())
    assert "HostKeyAlgorithms=+ssh-rsa" in key_argv
    assert "IdentitiesOnly=yes" in key_argv
    assert "PubkeyAuthentication=no" not in key_argv


async def test_central_transport_local_mips_bus_8884_protocol():
    import asyncio
    import json
    from unihome.transports.central_mips import mqtt as M
    from unihome.transports.central_mips import protocol as P

    class _LocalBusFakeHub(FakeHub):
        async def _handle(self, w, topic: str, raw: bytes) -> None:
            if not topic.startswith("local/"):
                return
            method = topic[len("local/"):]
            fr = P.unpack_frame(raw)
            inner = json.loads(fr.payload)
            self.requests.append((method, inner))
            if method == "appMsg/getDevList":
                res = self._answer("proxy/getDevList", inner)
            elif method == "appMsg/get":
                assert inner["type"] == "iot"
                res = self._answer("proxy/get", inner["params"])
            elif method == "appMsg/rpcReq":
                assert inner["type"] == "iot" and "RPC" in inner["params"]
                rpc = inner["params"]["RPC"]
                res = self._answer("proxy/rpcReq", {"did": inner["params"]["did"], "rpc": rpc})
            elif method == "automation/getMijiaActionGroupList":
                res = {"result": ["sc1"]}
            else:
                res = {"error": {"code": -1}}
            await self._send(w, fr.ret_topic, self.frame(res, fr.mid))

        async def notify_local(self, did: str, siid: int, piid: int, value):
            topic = f"local/appMsg/notify/iot/{did}/property/{siid}.{piid}"
            for w in list(self.clients):
                if any(M.topic_matches(f, topic) for f in self.subs[w]):
                    await self._send(w, topic, self.frame({"did": did, "siid": siid, "piid": piid, "value": value}))

    hub = _LocalBusFakeHub(ssl_ctx=None)
    await hub.start()

    class _FakeBridge8884:
        def __init__(self, cfg):
            self.remote_port = 8884
            self.use_tls = False
            self.active_mode = "ssh_tunnel"

        async def start(self):
            return ("127.0.0.1", hub.port)

        async def stop(self):
            return None

    bus = EventBus()
    pushes = []
    bus.subscribe(B.PROP, pushes.append)
    tr = CentralMipsTransport(
        bus,
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "ssh_tunnel", "plaintext": True}},
        cert_provider=CertSlot(),
        ssh_bridge_factory=_FakeBridge8884,
    )
    try:
        await tr.start()
        assert tr.connected and tr._local_bus is True and tr.health.errors == 0
        vals = await tr.get_props([PropKey("1001", 2, 1)])
        assert vals[0].value is True and vals[0].code == 0
        out = await tr.set_props([PropValue(PropKey("1001", 2, 1), False)])
        assert out[0].code == 0 and hub.props[("1001", 2, 1)] is False
        assert await tr.list_scenes() == ["sc1"]
        await hub.notify_local("1001", 2, 2, 77)
        for _ in range(30):
            if pushes:
                break
            await asyncio.sleep(0.02)
        assert pushes and pushes[0].value == 77
        assert tr.health.errors == 0
    finally:
        await tr.stop()
        await hub.stop()


async def test_bridge_lan_direct_preprobe_skips_ssh_and_falls_back():
    spawned: list[list[str]] = []

    async def fail_probe(cfg):
        raise AssertionError("SSH probe should not run when direct TCP probe succeeds")

    async def direct_ok(host, port, timeout):
        assert host == "10.0.0.2" and port == 18889
        return True

    b_fast = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "lan_port": 18889, "plaintext": True},
        probe_fn=fail_probe,
        direct_probe_fn=direct_ok,
    )
    ep = await b_fast.start()
    assert ep == ("10.0.0.2", 18889)
    assert b_fast.use_tls is False
    assert b_fast.active_mode == "lan_direct"
    assert b_fast._proc is None
    assert b_fast.running is True
    await b_fast.stop()

    async def direct_closed(host, port, timeout):
        return False

    async def fake_probe(cfg):
        return CentralSshProbe(
            reachable=True, host=cfg.host, local_mips_port=8884, plaintext_available=True, has_socat=False
        )

    async def fake_spawn(argv, env):
        spawned.append(list(argv))
        return _FakeProc()

    async def fake_wait(host, port, timeout, proc):
        return None

    b_fallback = CentralSshBridge(
        {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "lan_port": 18889, "plaintext": True},
        probe_fn=fake_probe,
        spawn_fn=fake_spawn,
        wait_fn=fake_wait,
        direct_probe_fn=direct_closed,
    )
    ep2 = await b_fallback.start()
    assert ep2[0] == "127.0.0.1"
    assert b_fallback.active_mode == "ssh_tunnel"
    assert len(spawned) == 1
    await b_fallback.stop()


async def test_central_mqtt_ping_tracks_link_rtt_without_slow_get_pollution():
    import asyncio
    from unihome.transports.central_mips.mqtt import MqttClient
    from unihome.transports.central_mips import protocol as P

    hub = FakeHub(ssl_ctx=None)
    await hub.start()
    ping_rtts: list[float] = []

    mc = MqttClient("ping_test", keepalive=30, on_ping=ping_rtts.append, ack_timeout=3.0, version=P.MQTT_VERSION)
    await mc.connect("127.0.0.1", hub.port, ssl_ctx=None, timeout=2.0)
    rtt = await mc.ping(timeout=2.0)
    assert rtt >= 0.0 and ping_rtts and mc.ping_rtt_ms is not None
    await mc.disconnect()

    class _LanDirectBridge:
        def __init__(self, cfg):
            self.remote_port = 0
            self.use_tls = False
            self.active_mode = "lan_direct"

        async def start(self):
            return ("127.0.0.1", hub.port)

        async def stop(self):
            return None

    bus = EventBus()
    tr = CentralMipsTransport(
        bus,
        {**FAST, "ssh": {"enabled": True, "host": "10.0.0.2", "mode": "lan_direct", "plaintext": True}},
        cert_provider=CertSlot(),
        ssh_bridge_factory=_LanDirectBridge,
    )
    try:
        await tr.start()
        assert tr.connected and tr._local_bus is False
        assert tr.health.rtt_ms_ewma is not None and tr.health.rtt_ms_ewma < 50.0
        # Seeded RTT is fixed once populated; slow GET responses must not overwrite it.
        tr.health.rtt_ms_ewma = 2.0
        orig_request = tr._request

        async def slow_get(method, payload, timeout=None, *, count_error=True):
            await asyncio.sleep(0.06)
            return await orig_request(method, payload, timeout=timeout, count_error=count_error)

        await slow_get(P.M_DEVLIST, P.devlist_payload())
        assert tr.health.rtt_ms_ewma == 2.0
        # MQTT PING callback updates link RTT EWMA cleanly.
        tr._on_ping_rtt(4.0)
        assert abs(tr.health.rtt_ms_ewma - 2.6) < 1e-6
    finally:
        await tr.stop()
        await hub.stop()
