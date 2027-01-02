"""Tests for Round 3 slice R3_uh_py_core and GitHub #116 (Xiaomi S400 scale)."""
from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any

import pytest

from unihome.core import bus as topics
from unihome.core.bus import EventBus
from unihome.core.customizes import store as cust_store
from unihome.core.customizes.spec_patch import SpecPatches
from unihome.core.entities import Platform, build_entities
from unihome.core.hub import Hub
from unihome.core.scale_s400 import (
    S400_MODELS,
    S400_VIRTUAL_SIID,
    decode_s400_packed,
    extract_s400_event_raw,
    is_s400_model,
)
from unihome.core.spec import SpecLoader, parse_spec
from unihome.core.types import DeviceInfo, Event, PropKey, PropValue, TransportKind


class _DummyRouter:
    async def get_props(self, keys):
        return []

    async def set_props(self, values):
        return list(values)

    async def call_action(self, call):
        return {}


# ---------------------------------------------------------------------------
# GitHub #116: S400 decoder, entities, Hub event dispatch, release bundling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (260823, {31: 72.7}),
        (260901, {31: 80.5}),
        (1338768096, {31: 73.6, 34: 510.6}),
        (1234960384, {33: 471.1}),
        (1174444720, {31: 68.8, 32: 69, 34: 448.0}),
        (0, {}),
        (-1, {}),
        (True, {}),
        (False, {}),
        ("260823", {}),
        (260823.0, {}),
        (None, {}),
    ],
)
def test_s400_decode_packed_vectors_and_guards(raw: Any, expected: dict[int, float | int]) -> None:
    assert decode_s400_packed(raw) == expected


def test_s400_extract_event_raw() -> None:
    assert extract_s400_event_raw([{"piid": 1, "value": 99}, {"piid": 2, "value": 260823}]) == 260823
    assert extract_s400_event_raw({"piid": 2, "value": 1234960384}) == 1234960384
    assert extract_s400_event_raw([{"piid": True, "value": 1}]) is None
    assert extract_s400_event_raw("bad") is None


@pytest.mark.parametrize("model", sorted(S400_MODELS))
def test_s400_build_entities_appends_four_sensors_without_dupes(model: str) -> None:
    assert is_s400_model(model)
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:scale:0000A07D:yunmai-ms103:1",
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:battery:00007805:yunmai-ms103:1",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:battery-level:00000014:yunmai-ms103:1",
                        "format": "uint8",
                        "access": ["read", "notify"],
                        "unit": "percentage",
                    }
                ],
            }
        ],
    })
    ents = build_entities(spec, model, customizes=False)
    s400_ents = [e for e in ents if e.siid == S400_VIRTUAL_SIID]
    assert [(e.key, e.unit, e.device_class, e.options.get("state_class")) for e in s400_ents] == [
        ("sensor_90_31", "kg", "weight", "measurement"),
        ("sensor_90_32", "bpm", None, "measurement"),
        ("sensor_90_33", "Ω", None, "measurement"),
        ("sensor_90_34", "Ω", None, "measurement"),
    ]
    assert all(e.platform is Platform.SENSOR for e in s400_ents)

    # Also works via overrides={} path and never duplicates pre-existing piids.
    ents_ov = build_entities(spec, model, overrides={})
    assert len([e for e in ents_ov if e.siid == S400_VIRTUAL_SIID]) == 4

    # Non-S400 model does not receive S400 virtual sensors.
    other = build_entities(spec, "yunmai.scales.other", customizes=False)
    assert not any(e.siid == S400_VIRTUAL_SIID for e in other)


def test_s400_build_entities_sets_sensor_precision() -> None:
    spec = parse_spec({
        "type": "urn:miot-spec-v2:device:scale:0000A07D:yunmai-ms103:1",
        "services": [],
    })
    ents = build_entities(spec, "xiaomi.scales.ms110", customizes=False)
    s400_prec = {e.key: e.options.get("precision") for e in ents if e.siid == S400_VIRTUAL_SIID}
    assert s400_prec == {
        "sensor_90_31": 1,
        "sensor_90_32": 0,
        "sensor_90_33": 1,
        "sensor_90_34": 1,
    }


def test_hub_s400_event_dispatch_preserves_event_and_emits_virtual_props() -> None:
    bus = EventBus()
    hub = Hub(bus, _DummyRouter())  # type: ignore[arg-type]
    seen_events: list[Event] = []
    seen_props: list[PropValue] = []
    bus.subscribe(topics.EVENT, seen_events.append)
    bus.subscribe(topics.PROP, seen_props.append)
    hub.start()
    try:
        hub.merge_devices(
            TransportKind.BLE,
            [
                DeviceInfo(did="s400", model="xiaomi.scales.ms110", name="Scale"),
                DeviceInfo(did="other", model="xiaomi.scales.v1", name="Other Scale"),
            ],
        )
        ev1 = Event("s400", 11, 1022, [{"piid": 2, "value": 1174444720}], ts=100.0, source=TransportKind.BLE)
        bus.publish(topics.EVENT, ev1)
        assert seen_events == [ev1]
        assert {(pv.key, pv.value) for pv in seen_props} == {
            (PropKey("s400", 90, 31), 68.8),
            (PropKey("s400", 90, 32), 69),
            (PropKey("s400", 90, 34), 448.0),
        }
        assert hub.cached_value("s400", 90, 31) == 68.8
        assert hub.cached_value("s400", 90, 32) == 69
        assert hub.cached_value("s400", 90, 34) == 448.0

        # High-freq impedance frame (weight == 0, imp > 0) populates piid=33 without overwriting weight=31.
        ev2 = Event("s400", 11, 1022, [{"piid": 2, "value": 1234960384}], ts=101.0, source=TransportKind.BLE)
        bus.publish(topics.EVENT, ev2)
        assert hub.cached_value("s400", 90, 33) == 471.1
        assert hub.cached_value("s400", 90, 31) == 68.8

        # Non-S400 device event must not emit virtual props.
        seen_props.clear()
        ev3 = Event("other", 11, 1022, [{"piid": 2, "value": 260823}], ts=102.0, source=TransportKind.BLE)
        bus.publish(topics.EVENT, ev3)
        assert seen_props == []
    finally:
        hub.stop()


def test_build_release_zip_bundles_scale_s400() -> None:
    from scripts.build_release_zip import _entries

    arcnames = {arc for _src, arc in _entries(native_tags=())}
    assert "_lib/unihome/core/scale_s400.py" in arcnames


# ---------------------------------------------------------------------------
# R3[20, 21]: SpecLoader.set_patches inline docs + resolve override fallback
# ---------------------------------------------------------------------------


async def test_spec_loader_set_patches_keeps_inline_docs_and_skips_noop() -> None:
    urn_add = "urn:miot-spec-v2:device:outlet:0000A002:fake-add:1"
    urn_prime = "urn:miot-spec-v2:device:light:0000A001:fake-prime:1"
    doc_add = {
        "type": urn_add,
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:switch:0000780C:fake-add:1",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:on:00000006:fake-add:1",
                        "format": "bool",
                        "access": ["read", "write", "notify"],
                    }
                ],
            }
        ],
    }
    doc_prime = {"type": urn_prime, "services": []}

    loader = SpecLoader(None)
    loader.add(doc_add, model="fake.add.v1")
    loader.prime(urn_prime, doc_prime, model="fake.prime.v1")

    empty_patches_1 = SpecPatches({})
    loader.set_patches(empty_patches_1)
    assert loader._generation == 1
    assert loader.cached(urn_add) is not None
    assert loader.cached(urn_prime) is not None

    # Identical patches do not bump generation or clear _specs.
    gen_before = loader._generation
    spec_before = loader.cached(urn_add)
    loader.set_patches(SpecPatches({}))
    assert loader._generation == gen_before
    assert loader.cached(urn_add) is spec_before

    # Changing patches bumps generation and re-applies patches to inline docs.
    loader.set_patches(SpecPatches({urn_add: {"drop": ["p:2.1"]}}))
    assert loader._generation == gen_before + 1
    patched = await loader.resolve(urn_add, "fake.add.v1")
    assert patched.prop(2, 1) is None


async def test_spec_loader_resolve_shipped_vs_user_miot_type_fallback() -> None:
    urn_v1 = "urn:miot-spec-v2:device:vacuum:0000A006:dreame-p2008:1"
    loader = SpecLoader(None)
    s1 = loader.add({"type": urn_v1, "services": []}, model="dreame.vacuum.p2008")
    # Shipped miot_customizes.json hints :2 for dreame.vacuum.p2008, but :1 is cached inline.
    got = await loader.resolve(urn_v1, "dreame.vacuum.p2008")
    assert got is s1

    # Explicit user miot_type override still takes precedence over cached :1 when resolvable.
    urn_user = "urn:miot-spec-v2:device:vacuum:0000A006:dreame-p2008:99"
    s99 = loader.add({"type": urn_user, "services": []})
    cust_store.set_user_customizes({"dreame.vacuum.p2008": {"miot_type": urn_user}})
    try:
        assert await loader.resolve(urn_v1, "dreame.vacuum.p2008") is s99
    finally:
        cust_store.set_user_customizes(None)


# ---------------------------------------------------------------------------
# R3[10, 48, 63, 64, 67]: router_ssh_proxy + io_hub
# ---------------------------------------------------------------------------


def test_router_ssh_proxy_scripts_and_lua_guards() -> None:
    from unihome.ble.router_ssh_proxy import (
        _ROUTER_PROBE_SH,
        _ROUTER_RESTORE_SH,
        _ROUTER_STREAM_LUA,
        _ROUTER_TAP_LUA,
        _build_ensure_tap_sh,
    )

    # R3[10]: 0x1827/0x1828/0x29 in stream & tap Lua filters.
    assert "0x29" in _ROUTER_STREAM_LUA
    assert "0x1827" in _ROUTER_STREAM_LUA and "0x1828" in _ROUTER_STREAM_LUA
    assert "0x29" in _ROUTER_TAP_LUA

    # R3[48]: saved tty file check and fd 0/1/2 + console skip.
    ensure_sh = _build_ensure_tap_sh()
    for script in (_ROUTER_PROBE_SH, ensure_sh):
        assert "/tmp/unihome_bt_tap.tty" in script
        assert "^[012]$" in script
        assert "ttyS0" in script

    # R3[63]: _ROUTER_RESTORE_SH tracks/waits OLDSHP and falls back to kill -9.
    assert "OLDSHP=$(cat /tmp/unihome_bt_tap.sh.pid" in _ROUTER_RESTORE_SH
    assert 'kill -9 "$TP"' in _ROUTER_RESTORE_SH
    assert 'kill -9 "$OLDSHP"' in _ROUTER_RESTORE_SH

    # R3[67]: poll HUP/ERR/NVAL and EOF/EIO exits in stream and tap Lua.
    assert "r1.ERR or r1.HUP or r1.NVAL" in _ROUTER_STREAM_LUA
    assert "fds[cli] = nil" in _ROUTER_STREAM_LUA
    assert "ur.HUP or ur.NVAL" in _ROUTER_TAP_LUA
    assert "mr.HUP or mr.NVAL" in _ROUTER_TAP_LUA


def test_io_hub_detects_router_ble_unfiltered_empty_tuple() -> None:
    from unihome.ble.router_ssh_proxy import RouterBleProxyClient, RouterBleProxyConfig
    from unihome.net.io_hub import AsyncIoHub

    calls: list[tuple[str, Any]] = []
    hub = AsyncIoHub.__new__(AsyncIoHub)
    hub._closed = False
    hub._conns = {1: object()}  # type: ignore[assignment]
    hub._taps = {1: object()}  # type: ignore[assignment]
    hub._last_allow_untracked = None
    hub._last_tracked_macs = None
    hub._native = SimpleNamespace(
        set_allow_untracked=lambda flag: calls.append(("allow", flag)),
        set_tracked_macs=lambda macs: calls.append(("macs", frozenset(macs))),
    )

    cli_unfiltered = RouterBleProxyClient(RouterBleProxyConfig(host="10.0.0.1"), lambda _a, _p: None)
    hub._tracked_providers = {
        ("conn", 1): lambda: {0x112233445566},
        ("tap", 1): cli_unfiltered._resolve_tracked_macs,
    }
    hub.refresh_tracked_macs()
    assert ("allow", True) in calls
    assert hub._last_allow_untracked is True


# ---------------------------------------------------------------------------
# R3[49, 50, 51, 52, 71, 104]: CLI, central_mips, link, gateway_root
# ---------------------------------------------------------------------------


def test_migrate_cmd_reexports_count_entity_ids() -> None:
    from unihome.cli import migrate_cmd, migrate_offline

    assert migrate_cmd._count_entity_ids is migrate_offline._count_entity_ids


def test_central_ssh_ipv6_lan_direct_and_pgrep_guard() -> None:
    from unihome.transports.central_mips.ssh_bridge import _PROBE_CMD, lan_direct_command

    assert "[c]entral_service|[m]iot_central|[m]osquitto" in _PROBE_CMD
    cmd = lan_direct_command(18889, 1883)
    assert "TCP6-LISTEN:18889" in cmd
    assert "c=\"${c%%%*}\"" in cmd
    assert "exec socat TCP-LISTEN:18889,reuseaddr,fork,nodelay,range=$r TCP:127.0.0.1:1883,nodelay" in cmd


async def test_link_client_and_transport_ipv6_socket_bound_and_non_finite_float(monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.transports.xiaomihub import protocol as P
    from unihome.transports.xiaomihub.link.client import Endpoint, LinkClient, LinkError
    from unihome.transports.xiaomihub.link.transport import LinkedXiaomiHubTransport

    # R3[51]: long unix socket path (>103 UTF-8 bytes) rejected cleanly.
    long_sock = "/" + "a" * 103
    assert len(long_sock.encode("utf-8")) == 104
    cli_unix = LinkClient(Endpoint("unix", long_sock))
    with pytest.raises(LinkError, match="too long"):
        await cli_unix.connect()

    # R3[51]: bracketed IPv6 literal stripped before asyncio.open_connection.
    seen_hosts: list[str] = []

    async def _fake_open_conn(host: str, _port: int):
        seen_hosts.append(host)
        raise OSError("boom")

    monkeypatch.setattr(asyncio, "open_connection", _fake_open_conn)
    cli_v6 = LinkClient(Endpoint("tcp", "[::1]", 18089))
    with pytest.raises(LinkError):
        await cli_v6.connect()
    assert seen_hosts == ["::1"]

    # R3[52]: non-finite floats rejected locally with P.ERR_INVALID without hitting client.request.
    t = LinkedXiaomiHubTransport.__new__(LinkedXiaomiHubTransport)
    t._devs = {"d1": SimpleNamespace(extra={"writable": True})}
    t._resolve = lambda did: did  # type: ignore[assignment]
    t._wire_did = lambda did: did  # type: ignore[assignment]
    t._last_op_rtt_ms = {}
    sent_reqs: list[Any] = []

    class _FakeLink:
        async def request(self, ftype, body, _timeout):
            sent_reqs.append((ftype, body))
            return [0] * len(body)

    t._link = lambda: _FakeLink()  # type: ignore[assignment]
    res = await t.set_props([
        PropValue(PropKey("d1", 2, 1), float("nan")),
        PropValue(PropKey("d1", 2, 2), float("inf")),
        PropValue(PropKey("d1", 2, 3), float("-inf")),
    ])
    assert sent_reqs == []
    assert [r.code for r in res] == [P.ERR_INVALID, P.ERR_INVALID, P.ERR_INVALID]
    assert math.isnan(res[0].value) and math.isinf(res[1].value) and math.isinf(res[2].value)


async def test_gateway_root_ssh_shell_isolates_stdin_and_cleans_up(monkeypatch: pytest.MonkeyPatch) -> None:
    from unihome.transports.gateway_root.shell import SshShell

    captured_kwargs: dict[str, Any] = {}

    class _HangingProc:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.killed = False

        async def communicate(self):
            await asyncio.sleep(5.0)
            return b"", b""

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.killed = True
            self.returncode = -9

        async def wait(self) -> int:
            return -9 if self.killed else -15

    proc = _HangingProc()

    async def _fake_exec(*_args, **kwargs):
        captured_kwargs.update(kwargs)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    sh = SshShell("127.0.0.1")
    with pytest.raises(TimeoutError):
        await sh.run("id", timeout=0.01)
    assert captured_kwargs.get("stdin") == asyncio.subprocess.DEVNULL
    assert proc.returncode is not None
