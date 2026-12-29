"""Cancellation at any await point of each transport's start and stop leaves nothing behind."""
from __future__ import annotations

import asyncio
import concurrent.futures as cf
import os
import threading
import time

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo
from unihome.net.mqtt import MqttClient
from unihome.transports.gateway_root import GatewayRootConfig
from unihome.transports.gateway_root.mqtt_bridge import GatewayRootTransport
from unihome.transports.xiaomihub import XhubConfig, XiaomiHubTransport
from unihome.transports.xiaomihub.link import LinkConfig, LinkedXiaomiHubTransport

from ..link.test_transport import LFAST, XFAST, ref_server
from ..xhub.fakes import FakeBroker, FakeHub
from . import rig
from .rig import FlakyBroker, cancel_sweep, free_port
from .vclock import run

PHASES = ("start", "stop", "strict-start", "strict-stop")
JOB_GRACE = 20.0     # real seconds a cancelled start's thread job may take to finish


class _JobExecutor(cf.ThreadPoolExecutor):
    """The loop's default executor, remembering its jobs: a ``to_thread`` whose awaiting task
    was cancelled keeps running (central_mips writes and loads its PEM files there) and holds
    those files until it ends, however loaded the machine is."""

    def __init__(self) -> None:
        super().__init__(thread_name_prefix="asyncio")
        self._lock = threading.Lock()
        self._jobs: set[cf.Future] = set()

    def submit(self, fn, /, *args, **kwargs):
        fut = super().submit(fn, *args, **kwargs)
        with self._lock:
            self._jobs.add(fut)
        fut.add_done_callback(self._done)
        return fut

    def _done(self, fut: cf.Future) -> None:
        with self._lock:
            self._jobs.discard(fut)

    def pending(self) -> list[cf.Future]:
        with self._lock:
            return list(self._jobs)


def _steady(loop, monkeypatch) -> None:
    """Take real time out of the sweep's verdict, nothing else: before the fd recount, wait
    (bounded) for thread jobs still running from a cancelled start; and keep the virtual clock
    still while a loopback connect is in flight (under load macOS may answer it a few ms late,
    and the clock would jump straight to the connect timeout). Tasks, timers and fds are still
    compared exactly."""
    ex = _JobExecutor()
    loop.set_default_executor(ex)
    real_pause = rig.real_pause

    async def pause(seconds: float) -> None:
        cf.wait(ex.pending(), timeout=JOB_GRACE)
        await real_pause(seconds)

    monkeypatch.setattr(rig, "real_pause", pause)
    real_connect = loop.sock_connect

    async def sock_connect(sock, address):
        loop.exec_pending += 1
        try:
            return await real_connect(sock, address)
        finally:
            loop.exec_pending -= 1

    loop.sock_connect = sock_connect


@pytest.mark.parametrize("phase", PHASES)
def test_shared_mqtt_client(phase, monkeypatch):
    async def main(loop):
        _steady(loop, monkeypatch)
        br = await FlakyBroker().up()

        def make():
            c = MqttClient("127.0.0.1", br.port, client_id="c", keepalive=30)
            c.add_subscription("a/#")
            return c

        out = await cancel_sweep(loop, make, phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))
        await br.down()
        return out

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


@pytest.mark.parametrize("phase", PHASES)
def test_gateway_root(phase, monkeypatch):
    async def main(loop):
        _steady(loop, monkeypatch)
        br = await FlakyBroker().up()
        cfg = GatewayRootConfig(port=br.port, devices=[DeviceInfo(did="lumi.1", model="lumi.plug")])
        out = await cancel_sweep(loop, lambda: GatewayRootTransport(EventBus(), cfg), phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))
        await br.down()
        return out

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


@pytest.mark.parametrize("phase", PHASES)
def test_xiaomihub_mqtt(phase, monkeypatch):
    async def main(loop):
        _steady(loop, monkeypatch)
        broker = await FakeBroker().start()
        hub = FakeHub(broker)
        hub.availability(True)
        hub.add_mesh_switch("5001")
        cfg = XhubConfig(**{**dict(mqtt_ports=(broker.port,), http_ports=(free_port(),)), **XFAST})
        out = await cancel_sweep(loop, lambda: XiaomiHubTransport(EventBus(), cfg), phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))
        await broker.stop()
        return out

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("link_up", [True, False])
def test_xiaomihub_link(phase, link_up, sockdir, monkeypatch):
    async def main(loop):
        _steady(loop, monkeypatch)
        broker = await FakeBroker().start()
        hub = FakeHub(broker)
        hub.availability(True)
        hub.add_mesh_switch("5001")
        path = os.path.join(sockdir, "l.sock")
        srv = await ref_server().start_unix(path) if link_up else None
        cfg = XhubConfig(**{**dict(mqtt_ports=(broker.port,), http_ports=(free_port(),)), **XFAST})
        lk = LinkConfig(**{**dict(socket_paths=(path,), tcp_port=0), **LFAST})
        out = await cancel_sweep(loop, lambda: LinkedXiaomiHubTransport(EventBus(), cfg, lk), phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))
        if srv is not None:
            await srv.stop()
        await broker.stop()
        return out

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


@pytest.mark.parametrize("phase", PHASES)
def test_central_mips(phase, monkeypatch):
    from unihome.transports.central_mips import CentralMipsTransport, StaticCertProvider

    from ..central.fakes import FakeHub as CentralHub
    from ..central.fakes import Pki
    from ..central.test_transport import FAST as CFAST
    from ..central.test_transport import browser_for

    pki = Pki()

    async def main(loop):
        _steady(loop, monkeypatch)
        hub = CentralHub(pki.server_context())
        await hub.start()
        out = await cancel_sweep(loop, lambda: CentralMipsTransport(
            EventBus(), CFAST, cert_provider=StaticCertProvider(pki.client_bundle()),
            browser=browser_for(hub)), phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))
        await hub.stop()
        return out

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


@pytest.mark.parametrize("phase", PHASES)
def test_miio_lan(phase, monkeypatch):
    from unihome.transports.miio_lan.transport import MiioLanTransport

    from ..ha.conftest import FAKE_TOKEN

    async def no_broadcast(self, *a, **kw):        # never broadcast HELLO onto a real LAN
        return 0

    monkeypatch.setattr(MiioLanTransport, "rediscover_stale", no_broadcast)

    async def main(loop):
        _steady(loop, monkeypatch)
        dev = DeviceInfo(did="901", model="fake.plug.v1", ip="127.0.0.1", token=FAKE_TOKEN)
        return await cancel_sweep(loop, lambda: MiioLanTransport(EventBus(), devices=[dev], bind_host="127.0.0.1", subscribe=True), phase=phase.removeprefix("strict-"), strict=phase.startswith("strict"))

    out = run(main, monkeypatch=monkeypatch)
    for p in out:
        print("PROBLEM", p)
    assert out == []


class _StubbornProc:
    """A fake ssh process that ignores SIGTERM (as a wedged ssh can); only SIGKILL ends it."""

    def __init__(self) -> None:
        import asyncio as _a
        self.returncode = None
        self.terms = self.kills = 0
        self._exit = _a.Event()
        self.stderr = None

    def terminate(self) -> None:
        self.terms += 1

    def kill(self) -> None:
        self.kills += 1
        self.returncode = -9
        self._exit.set()

    async def wait(self) -> int:
        await self._exit.wait()
        return self.returncode


@pytest.mark.parametrize("k", [0, 1, 2, 5])
def test_cancelled_ssh_bridge_stop_still_kills_the_process(k, monkeypatch):
    """A cancelled stop used to drop the ssh process after SIGTERM: one that ignored it ran on."""
    import asyncio

    from unihome.transports.central_mips.ssh_bridge import CentralSshBridge

    async def main(loop):
        procs = []

        async def spawn(argv, env):
            procs.append(_StubbornProc())
            return procs[-1]

        async def wait(host, port, timeout, proc):
            return None

        b = CentralSshBridge({"enabled": True, "host": "192.0.2.9", "remote_port": 1883},
                             spawn_fn=spawn, wait_fn=wait)
        await b.start()
        task = asyncio.ensure_future(b.stop())
        for _ in range(k):
            await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(10)
        if b._proc is procs[0]:              # cancelled before stop() ran: still owned, stop again
            await b.stop()
        return procs[0].returncode, procs[0].terms, procs[0].kills

    rc, terms, kills = run(main, monkeypatch=monkeypatch)
    assert rc is not None and terms == 1 and kills == 1


def test_cancelled_central_drop_still_stops_the_ssh_fast_link(monkeypatch):
    """``_drop`` detached the MQTT client and the SSH bridge, then awaited the client: a stop
    cancelled there never stopped the bridge, and its ssh/socat child ran on."""
    import asyncio

    from unihome.transports.central_mips import CentralMipsTransport

    class SlowClient:
        async def disconnect(self):
            await asyncio.sleep(2)

    class Bridge:
        stopped = 0

        async def stop(self):
            Bridge.stopped += 1

    async def main(loop):
        t = CentralMipsTransport(EventBus(), {"enabled": True, "host": "192.0.2.5"})
        t._mqtt, t._ssh_bridge = SlowClient(), Bridge()
        task = asyncio.ensure_future(t.stop())
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(10)
        return Bridge.stopped

    assert run(main, monkeypatch=monkeypatch) == 1


def test_cancelled_ble_scanner_source_stop_still_stops_the_scanner(monkeypatch):
    import asyncio

    from unihome.ble.sources import BleakSource

    class Scanner:
        stopped = 0

        def __init__(self, detection_callback=None):
            pass

        async def start(self):
            pass

        async def stop(self):
            await asyncio.sleep(1)
            Scanner.stopped += 1

    async def main(loop):
        src = BleakSource(None, scanner_factory=Scanner)
        await src.start()
        task = asyncio.ensure_future(src.stop())
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(5)
        return Scanner.stopped

    assert run(main, monkeypatch=monkeypatch) == 1


class _SlowFileStart:
    """``start`` loads a file in a thread job that outlives a cancel by a second of real time."""

    def __init__(self, path) -> None:
        self.path = path

    @staticmethod
    def _load(path) -> None:
        with open(path, "rb"):
            time.sleep(1.0)

    async def start(self) -> None:
        await asyncio.to_thread(self._load, self.path)

    async def stop(self) -> None:
        pass


def test_sweep_waits_for_a_cancelled_start_thread_job(tmp_path, monkeypatch):
    """The fd recount used to give such a job 0.3 s: a slow disk or a loaded machine made a
    file that is closed a moment later look leaked (central_mips[start]: 2 extra fds)."""
    path = tmp_path / "c.pem"
    path.write_bytes(b"x")

    async def main(loop):
        _steady(loop, monkeypatch)
        return await cancel_sweep(loop, lambda: _SlowFileStart(path), phase="start", max_k=3)

    assert run(main, monkeypatch=monkeypatch) == []
