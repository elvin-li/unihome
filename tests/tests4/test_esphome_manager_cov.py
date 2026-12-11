"""Coverage for unihome.platforms.esphome.manager with scripted fake API clients."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.platforms.esphome import manager as mg
from unihome.platforms.esphome.manager import (
    EspHomeManager,
    EspHomeNodeSpec,
    merge_esphome_specs,
    parse_esphome_yaml,
    scan_yaml_dir,
)


class Info(SimpleNamespace):
    pass


class FakeClient:
    """Minimal aioesphomeapi.APIClient stand-in."""

    def __init__(self, spec: EspHomeNodeSpec | None = None, *, fail_connect: bool = False,
                 infos: list[Any] | None = None, dinfo: Any = "default") -> None:
        self.spec = spec
        self.fail_connect = fail_connect
        self.connected = False
        self.connects = 0
        self.disconnects = 0
        self.cmds: list[tuple[str, Any]] = []
        self.state_cb: Any = None
        self.ble_cb: Any = None
        self.infos = infos if infos is not None else [
            Info(key=1, name="A1.开关", object_id="a1"),
            Info(key=2, name="B1.功率", object_id="p"),
            Info(key=None, name="skip"),
        ]
        self.dinfo = (
            SimpleNamespace(name="n", friendly_name="N", mac_address="aa:bb", esphome_version="2026.1",
                            model="m", manufacturer="x", bluetooth_proxy_feature_flags=1)
            if dinfo == "default" else dinfo
        )

    async def connect(self, login: bool = True) -> None:
        self.connects += 1
        if self.fail_connect:
            raise ConnectionError("refused")
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnects += 1
        self.connected = False

    async def device_info(self) -> Any:
        if isinstance(self.dinfo, Exception):
            raise self.dinfo
        return self.dinfo

    async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
        return self.infos, []

    def subscribe_states(self, cb: Any) -> Any:
        self.state_cb = cb
        return lambda: self.cmds.append(("unsub_state", None))

    def subscribe_bluetooth_le_raw_advertisements(self, cb: Any) -> Any:
        self.ble_cb = cb
        return lambda: self.cmds.append(("unsub_ble", None))

    def switch_command(self, key: int, state: bool) -> None:
        self.cmds.append(("switch", (key, state)))

    def number_command(self, key: int, value: float) -> None:
        self.cmds.append(("number", (key, value)))

    def button_command(self, key: int) -> None:
        self.cmds.append(("button", key))

    def light_command(self, key: int, **kw: Any) -> None:
        self.cmds.append(("light", (key, kw)))

    def select_command(self, key: int, option: str) -> None:
        self.cmds.append(("select", (key, option)))


def _spec(nid: str = "n1", host: str = "10.0.0.5", **kw: Any) -> EspHomeNodeSpec:
    return EspHomeNodeSpec(node_id=nid, name=nid, friendly_name=nid.upper(), host=host, **kw)


def test_yaml_parser_variants(tmp_path: Path) -> None:
    (tmp_path / "secrets.yaml").write_text("x: 1\n", encoding="utf-8")
    (tmp_path / ".hidden.yaml").write_text("x: 1\n", encoding="utf-8")
    (tmp_path / "plug.yaml").write_text(
        "# comment\nsubstitutions:\n  node_name: plug1\n  node_name_friendly: 'Plug One'\n"
        "  device_address: plug1.lan\n  node_project_name: acme.plug\n"
        "api:\n  port: 7000\n  encryption:\n    key: abcd1234\nwifi:\n  use_address: ignored.local\n",
        encoding="utf-8",
    )
    (tmp_path / "templ.yaml").write_text(
        "substitutions:\n  device_address: ${base}.lan\nwifi:\n  use_address: \"1.2.3.4\"\n  other: 1\n"
        "api:\n  encryption:\n    key: !secret k\n  reboot: 1\n  use_address: ignored\n",
        encoding="utf-8",
    )
    (tmp_path / "plain.yml").write_text("esphome:\n  name: plain\n", encoding="utf-8")
    assert parse_esphome_yaml(tmp_path / "missing.yaml") is None
    assert parse_esphome_yaml(tmp_path / ".hidden.yaml") is None
    plug = parse_esphome_yaml(tmp_path / "plug.yaml")
    assert plug and (plug.node_id, plug.friendly_name, plug.host, plug.port, plug.noise_psk, plug.project) == (
        "plug1", "Plug One", "plug1.lan", 7000, "abcd1234", "acme.plug")
    templ = parse_esphome_yaml(tmp_path / "templ.yaml")
    assert templ and templ.host == "templ.local" and templ.noise_psk is None
    plain = parse_esphome_yaml(tmp_path / "plain.yml")
    assert plain and plain.host == "plain.local"
    assert [s.node_id for s in scan_yaml_dir(tmp_path)] == ["plain", "plug1", "templ"]
    assert scan_yaml_dir(None) == [] and scan_yaml_dir(tmp_path / "nope") == []
    unreadable = tmp_path / "bad.yaml"
    unreadable.write_text("x: 1\n", encoding="utf-8")
    unreadable.chmod(0)
    try:
        import os
        if not os.access(unreadable, os.R_OK):
            assert parse_esphome_yaml(unreadable) is None
    finally:
        unreadable.chmod(0o600)


def test_fake_ip_and_strip_quotes() -> None:
    assert mg.is_fake_ip("198.19.1.1") and not mg.is_fake_ip("10.0.0.1") and not mg.is_fake_ip("nope")
    assert mg.is_fake_ip("fdfe:dcba:9876::1") and not mg.is_fake_ip("2001:db8::1")
    assert mg._strip_quotes(" 'x' # c") == "x" and mg._strip_quotes("y") == "y"


async def test_listeners_specs_and_accessors() -> None:
    mgr = EspHomeManager(idle_ttl_s=1, client_factory=lambda s: FakeClient(s))
    assert mgr.idle_ttl_s == 10.0 and mgr.persistent is False
    mgr.persistent = True
    assert mgr.persistent is True
    mgr.set_zeroconf_instance("zc")
    mgr.set_ble_adv_callback(None)

    states: list[Any] = []
    nodes: list[Any] = []
    awaited: list[str] = []

    async def async_cb(nid: str, key: int, st: Any) -> None:
        awaited.append(f"{nid}/{key}")

    def boom(*_a: Any) -> None:
        raise RuntimeError("listener bug")

    un1 = mgr.add_state_listener(lambda n, k, s: states.append((n, k, s)))
    un2 = mgr.add_state_listener(async_cb)
    un3 = mgr.add_state_listener(boom)
    un4 = mgr.add_node_listener(lambda n, c: nodes.append((n, c)))
    un5 = mgr.add_node_listener(boom)

    async def async_node(n: str, c: bool) -> None:
        awaited.append(f"node:{n}")

    mgr.add_node_listener(async_node)
    mgr._emit_state("n", 1, "s")
    mgr._emit_node("n", True)
    await asyncio.gather(*list(mgr._bg_tasks))
    assert states == [("n", 1, "s")] and nodes == [("n", True)] and set(awaited) == {"n/1", "node:n"}
    for un in (un1, un2, un3, un4, un5):
        un()
    mgr._emit_state("n", 2, "s")
    assert len(states) == 1

    cli = FakeClient()
    mgr.set_specs([_spec("a"), _spec("b")])
    rl_stopped: list[int] = []
    mgr._nodes["a"].client = cli
    mgr._nodes["b"].reconnect_logic = SimpleNamespace(stop=lambda: _async_none(rl_stopped))
    mgr.set_specs([_spec("a", host="9.9.9.9")])          # b removed with a reconnect loop
    assert mgr.node_ids() == ["a"] and mgr.get_spec("a").host == "9.9.9.9"
    await asyncio.gather(*list(mgr._bg_tasks))
    assert rl_stopped == [1]
    mgr.set_specs([])                                     # a removed with a bare client
    await asyncio.gather(*list(mgr._bg_tasks))
    assert cli.disconnects == 1
    assert mgr.raw_infos("zz") == {} and mgr.raw_states("zz") == {} and mgr.device_info("zz") == {}
    assert mgr.get_spec("zz") is None


async def _async_none(sink: list[int]) -> None:
    sink.append(1)


def test_spawn_bg_without_running_loop_closes_the_coroutine() -> None:
    mgr = EspHomeManager()
    coro = _async_none([])
    mgr._spawn_bg(coro)
    assert mgr._bg_tasks == set()
    assert coro.cr_frame is None          # closed, no "never awaited" warning


async def test_spawn_bg_logs_failures_without_raising() -> None:
    mgr = EspHomeManager()

    async def fail() -> None:
        raise RuntimeError("bg")

    mgr._spawn_bg(fail(), label="x")
    await asyncio.gather(*list(mgr._bg_tasks), return_exceptions=True)
    await asyncio.sleep(0)
    assert mgr._bg_tasks == set()


def test_resolve_client_without_library(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = EspHomeManager()
    monkeypatch.setitem(sys.modules, "aioesphomeapi", None)
    with pytest.raises(RuntimeError, match="aioesphomeapi_unavailable"):
        mgr._resolve_client(_spec())
    seen: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "aioesphomeapi", SimpleNamespace(APIClient=lambda **kw: seen.update(kw) or "c"))
    assert mgr._resolve_client(_spec(password="pw", noise_psk="k")) == "c"
    assert seen["password"] == "pw" and seen["noise_psk"] == "k" and seen["port"] == 6053


async def test_connect_populates_entities_states_and_ble() -> None:
    clients: list[FakeClient] = []

    def factory(spec: EspHomeNodeSpec) -> FakeClient:
        clients.append(FakeClient(spec))
        return clients[-1]

    advs: list[Any] = []
    mgr = EspHomeManager(client_factory=factory, ble_adv_callback=advs.append)
    mgr.set_specs([_spec("n1")])
    seen: list[tuple[str, bool]] = []
    mgr.add_node_listener(lambda n, c: seen.append((n, c)))
    snap = await mgr.connect("n1")
    assert snap["connected"] and snap["entity_count"] == 2 and snap["mac"] == "AA:BB"
    assert snap["switches"] == [{"name": "A1.开关", "state": False}]
    cli = clients[0]
    cli.state_cb(SimpleNamespace(key=2, state=12.345))
    cli.state_cb(SimpleNamespace(key=None, state=1))
    cli.state_cb(SimpleNamespace(key=1, state=True))
    snap = mgr.snapshot_node("n1")
    assert snap["metrics"]["power"] == {"name": "B1.功率", "value": 12.3, "unit": "W"}
    assert snap["switches"][0]["state"] is True
    assert mgr.raw_states("n1")[2].state == 12.345 and mgr.raw_infos("n1")[1].name == "A1.开关"
    assert mgr.device_info("n1")["esphome_version"] == "2026.1"

    # BLE advertisements: bytes of one AD structure (flags) from a string and an int address
    flags = bytes([2, 1, 6])
    cli.ble_cb(SimpleNamespace(advertisements=[
        SimpleNamespace(address="AA:BB:CC:DD:EE:01", data=flags, rssi=-60, address_type=1),
        SimpleNamespace(address=0xAABBCCDDEE02, data=flags),
        SimpleNamespace(address=None, data=flags),
        SimpleNamespace(address="bad", data=None),
        SimpleNamespace(address=object(), data=flags),       # unparsable: skipped
    ]))
    cli.ble_cb([SimpleNamespace(address="AA:BB:CC:DD:EE:03", data=flags)])
    assert len(advs) >= 3

    # idempotent connect and command helpers
    again = await mgr.connect("n1")
    assert again["connected"] and len(clients) == 1
    await mgr.send_switch("n1", 1, True)
    await mgr.send_number("n1", 2, 4)
    await mgr.send_button("n1", 3)
    await mgr.send_light("n1", 4, brightness=0.5)
    await mgr.send_select("n1", 5, "auto")
    assert [c[0] for c in cli.cmds] == ["switch", "number", "button", "light", "select"]
    res = await mgr.set_switch("n1", "A1.开关", False)
    assert res["switches"][0]["state"] is False
    with pytest.raises(PermissionError):
        await mgr.set_switch("n1", "nope", True)
    mgr._nodes["n1"].entities.pop(1)
    with pytest.raises(KeyError, match="switch_entity_missing"):
        await mgr.set_switch("n1", "A1.开关", True)

    await mgr.disconnect("n1")
    assert seen[0] == ("n1", True) and seen[-1] == ("n1", False)
    assert "unsub_state" in [c[0] for c in cli.cmds] and "unsub_ble" in [c[0] for c in cli.cmds]
    with pytest.raises(KeyError):
        await mgr.connect("missing")
    with pytest.raises(KeyError):
        await mgr.disconnect("missing")
    with pytest.raises(KeyError):
        await mgr.send_button("missing", 1)
    await mgr.async_close()


async def test_connect_failure_records_error_and_closes_client() -> None:
    cli = FakeClient(fail_connect=True)
    mgr = EspHomeManager(client_factory=lambda s: cli)
    mgr.set_specs([_spec("n1"), _spec("fake", host="198.18.0.9")])
    with pytest.raises(ConnectionError):
        await mgr.connect("n1")
    assert mgr.snapshot_node("n1")["last_error"] == "refused" and cli.disconnects == 1
    with pytest.raises(ValueError, match="fake_ip_rejected"):
        await mgr.connect("fake")


async def test_device_info_variants_and_subscribe_errors() -> None:
    class Odd(FakeClient):
        def subscribe_states(self, cb: Any) -> Any:
            raise RuntimeError("no sub")

        def subscribe_bluetooth_le_raw_advertisements(self, cb: Any) -> Any:
            raise RuntimeError("no ble sub")

    for dinfo in (None, RuntimeError("nope")):
        cli = Odd(dinfo=dinfo)
        mgr = EspHomeManager(client_factory=lambda s, c=cli: c, ble_adv_callback=lambda a: None)
        mgr.set_specs([_spec("n1", mac="AA")])
        snap = await mgr.connect("n1")
        assert snap["connected"] and snap["mac"] == "AA"
        await mgr.async_close()

    class NoDeviceInfo:
        connected = False

        async def connect(self, login: bool = True) -> None:
            self.connected = True

        async def disconnect(self) -> None:
            self.connected = False

        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            return [], []

        def subscribe_states(self, cb: Any) -> None:
            return None

    mgr = EspHomeManager(client_factory=lambda s: NoDeviceInfo())
    mgr.set_specs([_spec("n1")])
    assert (await mgr.connect("n1"))["entity_count"] == 0
    await mgr.async_close()


async def test_idle_sweep_and_reaper_lifecycle() -> None:
    cli = FakeClient()
    mgr = EspHomeManager(client_factory=lambda s: cli, idle_ttl_s=10)
    mgr.set_specs([_spec("n1")])
    await mgr.connect("n1")
    assert mgr._reaper_task is not None
    rt = mgr._nodes["n1"]
    assert await mgr.sweep_idle(now=rt.last_active + 1) == []
    assert await mgr.sweep_idle(now=rt.last_active + 11) == ["n1"] and not rt.connected
    mgr.persistent = True
    assert await mgr.sweep_idle() == []
    mgr._ensure_reaper()                                       # persistent: no reaper
    await mgr.async_close()
    assert mgr._reaper_task is None


async def test_reaper_loop_exits_when_nothing_is_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = EspHomeManager(client_factory=lambda s: FakeClient(), idle_ttl_s=10)
    mgr.set_specs([_spec("n1")])
    sweeps: list[int] = []
    ticks: asyncio.Queue[None] = asyncio.Queue()

    class Proxy:
        async def sleep(self, seconds: float) -> None:
            if seconds < 1:                  # connect()'s brief settle yield
                await asyncio.sleep(0)
                return
            await ticks.get()                # the reaper's periodic wait, released by the test

        def __getattr__(self, name: str) -> Any:
            return getattr(asyncio, name)

    monkeypatch.setattr(mg, "asyncio", Proxy())
    await mgr.connect("n1")            # starts the reaper, which parks in the fake sleep
    await asyncio.sleep(0)             # let the reaper reach its first (fake) sleep
    orig = mgr.sweep_idle

    async def spy(now: float | None = None) -> list[str]:
        sweeps.append(1)
        return await orig(now)

    mgr.sweep_idle = spy  # type: ignore[method-assign]
    task = mgr._reaper_task
    assert task is not None
    await mgr.disconnect("n1")         # nothing connected any more
    ticks.put_nowait(None)
    await task
    assert sweeps == [1] and mgr._reaper_task is None


async def test_command_paths_for_disconnected_nodes() -> None:
    mgr = EspHomeManager(client_factory=lambda s: FakeClient())
    mgr.set_specs([_spec("n1")])
    rt = mgr._nodes["n1"]
    rt.reconnect_logic = object()
    with pytest.raises(RuntimeError, match="esphome_node_disconnected"):
        await mgr.send_button("n1", 1)
    rt.reconnect_logic = None
    await mgr.connect("n1")
    rt.connected = False
    rt.client = None
    # connect() runs again through the on-demand path inside the command helper
    await mgr.send_button("n1", 1)
    assert rt.client is not None

    async def lose_client(node_id: str) -> Any:
        rt.client = None
        return rt

    mgr._ensure_connected_for_cmd = lose_client  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="esphome_node_disconnected"):
        await mgr.send_button("n1", 1)
    await mgr.async_close()


class _RL:
    """Reconnect loop double that records lifecycle calls."""

    def __init__(self, fail_start: bool = False) -> None:
        self.started = 0
        self.stopped = 0
        self.fail_start = fail_start

    async def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("start failed")
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1


async def test_start_persistent_with_simple_loop_connects_and_reports_disconnects() -> None:
    cli = FakeClient()
    mgr = EspHomeManager(client_factory=lambda s: cli, persistent=True, reconnect_retry_s=0.05)
    mgr.set_specs([_spec("n1"), _spec("fake", host="198.18.0.1")])
    events: list[tuple[str, bool]] = []
    connected = asyncio.Event()
    gone = asyncio.Event()

    def on_node(nid: str, up: bool) -> None:
        events.append((nid, up))
        (connected if up else gone).set()

    mgr.add_node_listener(on_node)
    assert await mgr.start_persistent() == ["n1"]
    assert mgr.snapshot_node("fake")["last_error"].startswith("fake_ip_rejected")
    await asyncio.wait_for(connected.wait(), 5)
    assert await mgr.start_persistent() == []                 # already running
    cli.connected = False                                    # link drops: loop reports disconnect
    await asyncio.wait_for(gone.wait(), 5)
    assert ("n1", False) in events
    await mgr.async_close()
    assert mgr._nodes["n1"].reconnect_logic is None


async def test_start_persistent_noop_when_disabled_and_start_failure_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeClient()
    off = EspHomeManager(client_factory=lambda s: cli)
    assert await off.start_persistent() == []

    mgr = EspHomeManager(client_factory=lambda s: cli, persistent=True)
    mgr.set_specs([_spec("n1")])

    class BadLoop(_RL):
        def __init__(self, **_kw: Any) -> None:
            super().__init__(fail_start=True)

    monkeypatch.setattr(mg, "_SimpleReconnectLoop", BadLoop)
    with pytest.raises(RuntimeError, match="start failed"):
        await mgr.start_persistent()
    assert mgr._nodes["n1"].reconnect_logic is None and cli.disconnects == 1


async def test_start_persistent_uses_aioesphomeapi_reconnect_logic_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[dict[str, Any]] = []

    class RL(_RL):
        def __init__(self, **kw: Any) -> None:
            super().__init__()
            made.append(kw)

    class Cli(FakeClient):
        zeroconf_manager = object()

    monkeypatch.setitem(sys.modules, "aioesphomeapi", SimpleNamespace(ReconnectLogic=RL))
    mgr = EspHomeManager(client_factory=lambda s: Cli(), persistent=True, zeroconf_instance="zc")
    mgr.set_specs([_spec("n1")])
    assert await mgr.start_persistent() == ["n1"]
    kw = made[0]
    assert kw["zeroconf_instance"] == "zc" and kw["name"] == "n1"
    # drive the callbacks the way the library would
    await kw["on_connect"]()
    assert mgr.snapshot_node("n1")["connected"] is True
    await kw["on_disconnect"](False)
    assert mgr.snapshot_node("n1")["connected"] is False
    await kw["on_connect_error"](RuntimeError("tls"))
    assert mgr.snapshot_node("n1")["last_error"] == "tls"
    rt = mgr._nodes["n1"]

    async def bad_list() -> Any:
        raise OSError("list failed")

    rt.client.list_entities_services = bad_list
    await kw["on_connect"]()
    assert rt.last_error == "list failed" and rt.connected is False


async def test_connect_restarts_a_stalled_persistent_node(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = EspHomeManager(client_factory=lambda s: FakeClient(), persistent=True)
    mgr.set_specs([_spec("n1")])
    rt = mgr._nodes["n1"]
    old = _RL()
    rt.reconnect_logic = old
    rt.connected, rt.client = True, FakeClient()
    assert (await mgr.connect("n1"))["connected"] is True       # healthy persistent node: returned as is
    rt.connected = False
    restarted: list[int] = []

    async def fake_start() -> list[str]:
        restarted.append(1)
        return ["n1"]

    monkeypatch.setattr(mgr, "start_persistent", fake_start)
    snap = await mgr.connect("n1")
    assert old.stopped == 1 and restarted == [1] and snap["connected"] is False

    # a node that connects while the lock is contended is not restarted
    rt.reconnect_logic = _RL()
    rt.connected = False
    rt.client = None
    async with rt.lock:
        waiter = asyncio.get_running_loop().create_task(mgr.connect("n1"))
        await asyncio.sleep(0)
        rt.connected, rt.client = True, FakeClient()
    assert (await waiter)["connected"] is True and rt.reconnect_logic.stopped == 0

    # not persistent any more: falls back to an on-demand connection
    mgr.persistent = False
    rt.reconnect_logic = _RL()
    rt.connected, rt.client = False, None
    assert (await mgr.connect("n1"))["connected"] is True
    await mgr.async_close()


async def test_simple_reconnect_loop_error_handling() -> None:
    cli = FakeClient(fail_connect=True)
    errors: list[str] = []

    async def on_err(err: Exception) -> None:
        errors.append(str(err))

    async def noop(*_a: Any) -> None:
        return None

    loop = mg._SimpleReconnectLoop(client=cli, on_connect=noop, on_disconnect=noop,
                                   on_connect_error=on_err, retry_delay_s=0.05)
    await loop.start()
    for _ in range(200):
        if errors:
            break
        await asyncio.sleep(0.01)
    await loop.stop()
    assert errors and errors[0] == "refused" and cli.disconnects >= 1

    class BadDisconnect(FakeClient):
        async def disconnect(self) -> None:
            raise OSError("closing")

    loop2 = mg._SimpleReconnectLoop(client=BadDisconnect(fail_connect=True), on_connect=noop, on_disconnect=noop)
    await loop2.start()
    await asyncio.sleep(0.05)
    await loop2.stop()


async def test_populate_runtime_failure_is_visible_to_callers_and_close_cancels_bg() -> None:
    mgr = EspHomeManager(client_factory=lambda s: FakeClient())
    mgr.set_specs([_spec("n1")])
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    mgr._spawn_bg(forever())
    await started.wait()
    await mgr.async_close()
    assert mgr._bg_tasks == set()


async def test_on_connect_populate_error_records_state_and_disconnects() -> None:
    class FailingPopulateClient(FakeClient):
        async def list_entities_services(self) -> tuple[list[Any], list[Any]]:
            raise ConnectionResetError(54, "Connection reset by peer")

    client = FailingPopulateClient()
    events: list[bool] = []
    mgr = EspHomeManager(
        client_factory=lambda s: client,
        persistent=True,
        reconnect_retry_s=0.05,
    )
    mgr.add_node_listener(lambda nid, ok: events.append(ok))
    mgr.set_specs([_spec("n1", host="192.0.2.10")])
    await mgr.start_persistent()
    try:
        for _ in range(30):
            snap = mgr.snapshot_node("n1")
            if client.disconnects >= 1 and snap.get("last_error"):
                break
            await asyncio.sleep(0.02)
        snap = mgr.snapshot_node("n1")
        assert snap["connected"] is False
        assert "Connection reset by peer" in snap["last_error"]
        assert client.disconnects >= 1
        assert events and events[-1] is False
    finally:
        await mgr.async_close()


def test_merge_specs_fills_gaps_from_yaml_and_skips_junk() -> None:
    yaml_specs = [
        _spec("y1", yaml_path="/a/./y1.yaml", noise_psk="k", password="p", project="proj", ha_entry_id="e", mac="aa"),
        _spec("y2"),
        _spec("y3", yaml_path="/a/y3.yaml"),
    ]
    opts = {"esphome": {"nodes": [
        "junk",
        {"yaml_path": "/a/y1.yaml", "host": "1.1.1.1", "port": 0, "mac": "bb:cc"},
        {"name": "y2", "noise_psk": "", "password": ""},
        {},
        {"node_id": "solo", "host": "2.2.2.2"},
    ]}}
    merged = {s.node_id: s for s in merge_esphome_specs(opts, yaml_specs)}
    assert merged["y1"].host == "1.1.1.1" and merged["y1"].port == 6053 and merged["y1"].mac == "BB:CC"
    assert merged["y1"].noise_psk == "k" and merged["y1"].project == "proj"
    assert merged["y2"].noise_psk == "" and merged["y2"].password == ""
    assert merged["solo"].friendly_name == "solo" and "y3" in merged
    assert merge_esphome_specs(None, yaml_specs) == yaml_specs


async def test_snapshot_node_filters_aux_switches_and_curates_aq_metrics() -> None:
    class SwitchInfo(SimpleNamespace):
        pass

    class SensorInfo(SimpleNamespace):
        pass

    class SelectInfo(SimpleNamespace):
        pass

    strip_infos = [
        SwitchInfo(key=1, name="A1.开关", object_id="a1_switch"),
        SwitchInfo(key=2, name="A5.按键锁", object_id="a5_lock"),
        SwitchInfo(key=3, name="P2.节能关机模式", object_id="p2_eco", entity_category=1),
        SensorInfo(key=4, name="B1.功率", object_id="b1_power", unit_of_measurement="W"),
    ]
    strip_client = FakeClient(infos=strip_infos)
    strip_mgr = EspHomeManager(client_factory=lambda s: strip_client)
    strip_mgr.set_specs([_spec("strip1")])
    await strip_mgr.connect("strip1")
    strip_client.state_cb(Info(key=1, state=True))
    strip_client.state_cb(Info(key=2, state=False))
    strip_client.state_cb(Info(key=4, state=12.3))
    snap_strip = strip_mgr.snapshot_node("strip1")
    assert [s["name"] for s in snap_strip["switches"]] == ["A1.开关"]
    # Explicit set_switch still controls A5.按键锁 when called directly
    await strip_mgr.set_switch("strip1", "A5.按键锁", True)
    assert ("switch", (2, True)) in strip_client.cmds

    aq_infos = [
        SelectInfo(key=10, name="LED Mode 指示灯模式", object_id="led_mode"),
        SwitchInfo(key=11, name="LED 空气质量指示灯", object_id="led_aq"),
        SensorInfo(key=12, name="CO2", object_id="co2", unit_of_measurement="ppm", device_class="carbon_dioxide"),
        SensorInfo(key=13, name="PM2.5", object_id="pm2_5", unit_of_measurement="µg/m³", device_class="pm25"),
        SensorInfo(key=14, name="TVOC", object_id="tvoc", unit_of_measurement="ppb", device_class="volatile_organic_compounds_parts"),
        SensorInfo(key=15, name="CH2O 甲醛", object_id="ch2o", unit_of_measurement="µg/m³"),
        SensorInfo(key=16, name="Temperature 温度", object_id="temp", unit_of_measurement="°C", device_class="temperature"),
        SensorInfo(key=17, name="Humidity 湿度", object_id="hum", unit_of_measurement="%", device_class="humidity"),
    ]
    aq_client = FakeClient(infos=aq_infos)
    aq_mgr = EspHomeManager(client_factory=lambda s: aq_client)
    aq_mgr.set_specs([_spec("aq1")])
    await aq_mgr.connect("aq1")
    aq_client.state_cb(Info(key=10, state="全灭免打扰"))
    aq_client.state_cb(Info(key=11, state=False))
    aq_client.state_cb(Info(key=12, state=480.0))
    aq_client.state_cb(Info(key=13, state=7.0))
    aq_client.state_cb(Info(key=14, state=180.0))
    aq_client.state_cb(Info(key=15, state=21.0))
    aq_client.state_cb(Info(key=16, state=22.4))
    aq_client.state_cb(Info(key=17, state=45.6))
    snap_aq = aq_mgr.snapshot_node("aq1")
    assert snap_aq["switches"] == []
    assert snap_aq["metrics"]["co2"]["value"] == 480
    assert snap_aq["metrics"]["pm25"]["value"] == 7
    assert snap_aq["metrics"]["tvoc"]["value"] == 180
    assert snap_aq["metrics"]["ch2o"]["value"] == 21
    assert snap_aq["metrics"]["temperature"]["value"] == 22.4
    assert snap_aq["metrics"]["humidity"]["value"] == 45.6
    # Primary sensors sort ahead of LED select/switch entries in fallback live_entities
    names = [e["name"] for e in snap_aq["live_entities"]]
    assert names.index("CO2") < names.index("LED Mode 指示灯模式")
