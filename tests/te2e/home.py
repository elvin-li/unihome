"""A fake home for end-to-end tests: one of each path behind the real stack.

``build_stack`` -> ``TransportRouter`` -> core ``Hub`` -> HA runtime and entities -> panel
websocket, all real. Only the transports are fakes (:class:`HomeTransport`): they share one
device state (:class:`World`), so whichever path wins a request the house stays consistent,
and each one can be broken on purpose (down, hanging, slow, flapping, failing to start).

Paths (router names):

=================  =====================  ==============================================
name               kind                   reaches
=================  =====================  ==============================================
xiaomihub          xiaomihub (link/MQTT)  1001 lamp
gateway_root       gateway_root, gw A     1001 lamp, 1002 plug
gateway_root#2     gateway_root, gw B     1002 plug
central_mips       central_mips           1001 lamp
miio_lan           miio_lan (LAN push)    1001 lamp, 1004 wifi plug
miio_lan#2         Aqara platform "lan"   1003 aqara lamp
cloud_http         cloud_http             every device
cloud_mqtt         cloud_mqtt (push only) nothing (push)
(BLE adapter)      ble                    1005 BLE plug (push only, via the real adapter)
=================  =====================  ==============================================

Delays are per call and stand for a device answering; they are what the latency budgets
in ``test_home.py`` are measured against. Every address is TEST-NET (192.0.2.0/24) and
never contacted: the factories are fakes and the t-e2e conftest refuses non-loopback sockets.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from unihome.core import bus as topics
from unihome.core.types import ActionCall, DeviceInfo, Event, PropKey, PropValue, TransportKind
from unihome.platforms import PlatformRegistry
from unihome.platforms.base import DeviceCatalog, Platform, TransportSpec
from unihome.stack import FactoryUnavailable, StackParts, build_stack
from unihome.transports.base import NotSupported, Transport, TransportError

from ..ha.conftest import DOMAIN, LIGHT_URN, PLUG_URN, Harness

K = TransportKind
GW_A, GW_B = "192.0.2.21", "192.0.2.22"
AQARA_HOST = "192.0.2.31"
BLE_MAC = "A4:C1:38:00:00:05"
BLE_KEY = bytes(range(16))                     # obviously fake

#: path name -> (kind, dids, per-call delay in seconds, push)
LAYOUT: dict[str, tuple[TransportKind, tuple[str, ...], float, bool]] = {
    "xiaomihub": (K.XIAOMIHUB, ("1001",), 0.002, True),
    "gateway_root": (K.GATEWAY_ROOT, ("1001", "1002"), 0.004, True),
    "gateway_root#2": (K.GATEWAY_ROOT, ("1002",), 0.004, True),
    "central_mips": (K.CENTRAL_MIPS, ("1001",), 0.006, True),
    "miio_lan": (K.MIIO_LAN, ("1001", "1004"), 0.010, True),
    "miio_lan#2": (K.MIIO_LAN, ("1003",), 0.010, False),
    "cloud_http": (K.CLOUD_HTTP, ("1001", "1002", "1003", "1004", "1005"), 0.060, False),
    "cloud_mqtt": (K.CLOUD_MQTT, (), 0.0, True),
}

DEVICES: dict[str, dict[str, Any]] = {
    "1001": dict(model="fake.light.v1", name="Desk Lamp", urn=LIGHT_URN, protocol="wifi",
                 extra={"room": "Study"}),
    "1002": dict(model="fake.plug.v1", name="Kettle Plug", urn=PLUG_URN, protocol="zigbee",
                 extra={"room": "Kitchen"}),
    "1003": dict(model="fake.light.v1", name="Aqara Lamp", urn=LIGHT_URN, protocol="zigbee",
                 extra={"room": "Hall"}),
    "1004": dict(model="fake.plug.v1", name="Heater Plug", urn=PLUG_URN, protocol="wifi",
                 extra={"room": "Bedroom"}),
    "1005": dict(model="fake.plug.v1", name="BLE Plug", urn=PLUG_URN, protocol="ble",
                 mac=BLE_MAC, extra={"room": "Bedroom"}),
}


def device(did: str, **kw: Any) -> DeviceInfo:
    base = dict(DEVICES.get(did) or _generated(did))
    base.update(kw)
    return DeviceInfo(did=did, **base)


def _generated(did: str) -> dict[str, Any]:
    """Devices of a big home (``big_layout``): even dids are lamps, odd ones plugs."""
    n = int(did) if did.isdigit() else 0
    light = n % 2 == 0
    return dict(model="fake.light.v1" if light else "fake.plug.v1", name=f"dev {did}",
                urn=LIGHT_URN if light else PLUG_URN, protocol="wifi", extra={"room": f"Room {n % 10}"})


def big_layout(n: int, first: int = 3000) -> tuple[list[str], dict]:
    """``n`` devices spread over the local paths (one each), every one also on the cloud."""
    dids = [str(first + i) for i in range(n)]
    local = ["xiaomihub", "gateway_root", "gateway_root#2", "central_mips", "miio_lan", "miio_lan#2"]
    layout = {}
    for j, name in enumerate(local):
        kind, _, delay, push = LAYOUT[name]
        layout[name] = (kind, tuple(d for i, d in enumerate(dids) if i % len(local) == j), delay, push)
    kind, _, delay, push = LAYOUT["cloud_http"]
    layout["cloud_http"] = (kind, tuple(dids), delay, push)
    layout["cloud_mqtt"] = LAYOUT["cloud_mqtt"]
    return dids, layout


@dataclass
class World:
    """The house itself: device state every path reads and writes."""
    state: dict[tuple[str, int, int], Any] = field(default_factory=dict)
    actions: list[tuple[str, ActionCall]] = field(default_factory=list)   # (path, call): ran

    def seed(self, dids: Iterable[str]) -> None:
        for did in dids:
            model = (DEVICES.get(did) or _generated(did))["model"]
            if model == "fake.light.v1":
                self.state.update({(did, 2, 1): False, (did, 2, 2): 40, (did, 2, 3): 4000,
                                   (did, 2, 5): 0, (did, 3, 1): 0, (did, 3, 2): False})
            else:
                self.state.update({(did, 2, 1): False, (did, 2, 2): 21.5, (did, 3, 1): 0.5,
                                   (did, 3, 2): 0.0, (did, 4, 1): True, (did, 5, 1): False})


class HomeTransport(Transport):
    """A fake path with knobs for failure injection. Times are real (asyncio.sleep)."""

    def __init__(self, bus, name: str, kind: TransportKind, devices: Iterable[DeviceInfo], world: World,
                 *, delay: float = 0.0, push: bool = True) -> None:
        self.kind = kind
        super().__init__(bus)
        self.name = name
        self.world = world
        self.devices = {d.did: d for d in devices}
        self.delay = delay
        self.push = push
        # knobs
        self.down = False             # every request raises TransportError (refused)
        self.hang = False             # requests never answer (router timeout)
        self.fail_next = 0            # the next n requests raise TransportError
        self.start_fails = False      # start() raises; can_reach stays false until up()
        self.up_now = True            # reachable at all (cold boot offline: False)
        self.channel: str | None = "link-unix" if kind is K.XIAOMIHUB else None
        self.lan_push: set[str] = set()   # dids with a live LAN push subscription (miio)
        if kind is K.MIIO_LAN:
            self.has_push = lambda did: did in self.lan_push
        self.started = False
        self.calls: list[tuple[str, str]] = []    # (op, did) that reached the transport
        self.requests = 0                          # requests that reached the transport (one per call)
        self.offline_dids: set[str] = set()       # answer every prop of these with -704042011
        self.miss_dids: set[str] = set()          # answer -4001: a push-only cache with nothing yet
        self.inflight = 0
        self.session_api: Any = None  # cloud_http in cloud mode: LiveCloudApi of the account

    # ---- lifecycle
    @property
    def supports_push(self) -> bool:
        return self.push

    async def start(self) -> None:
        if self.start_fails:
            self.health.connected, self.health.state = False, "error"
            raise TransportError(f"{self.name}: cannot connect")
        self.started = True
        if self.up_now:
            self._announce()

    def _announce(self) -> None:
        self.health.connected, self.health.state = True, "connected"
        self.health.rtt_ms_ewma = self.delay * 1000.0 or 0.1
        self.bus.publish(topics.DEVICES, (self.kind, list(self.devices.values())))
        for did in self.devices:
            self.bus.publish(topics.AVAILABILITY, (did, True, self.kind))

    def up(self) -> None:
        """The path comes (back) up: devices announced, available again."""
        self.up_now, self.start_fails, self.down, self.hang = True, False, False, False
        self.started = True
        self._announce()

    def drop(self) -> None:
        """The path goes away: devices unavailable through it."""
        self.up_now = False
        self.health.connected, self.health.state = False, "searching"
        for did in self.devices:
            self.bus.publish(topics.AVAILABILITY, (did, False, self.kind))

    async def stop(self) -> None:
        self.started = False

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices.values()) if self.up_now else []

    def can_reach(self, did: str) -> bool:
        return self.kind is not K.CLOUD_MQTT and self.up_now and did in self.devices

    # ---- requests
    async def _gate(self, op: str, dids: Iterable[str]) -> None:
        dids = list(dids)
        self.requests += 1
        for d in dids:
            self.calls.append((op, d))
        if self.kind is K.CLOUD_MQTT:
            raise NotSupported("push only")
        if not self.up_now or any(d not in self.devices for d in dids):
            raise NotSupported(f"{self.name} cannot reach")
        self.inflight += 1
        try:
            if self.session_api is not None:      # cloud: the account's live session
                await self.session_api._call(f"/{op}", {})
            if self.hang:
                await asyncio.Event().wait()
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.down:
                raise TransportError(f"{self.name}: connection refused")
            if self.fail_next > 0:
                self.fail_next -= 1
                raise TransportError(f"{self.name}: injected failure")
        finally:
            self.inflight -= 1

    async def get_props(self, keys):
        keys = list(keys)
        await self._gate("get", (k.did for k in keys))
        now = time.monotonic()
        out = []
        for k in keys:
            v = self.world.state.get((k.did, k.siid, k.piid))
            if k.did in self.offline_dids:
                out.append(PropValue(k, None, -704042011, now, self.kind))
            elif k.did in self.miss_dids:
                out.append(PropValue(k, None, -4001, now, self.kind))
            else:
                out.append(PropValue(k, v, 0 if v is not None else -4004, now, self.kind))
        return out

    async def set_props(self, values):
        values = list(values)
        await self._gate("set", (v.key.did for v in values))
        out = []
        for v in values:
            self.world.state[(v.key.did, v.key.siid, v.key.piid)] = v.value
            out.append(PropValue(v.key, v.value, 0, source=self.kind))
        for v in values:                       # the device reports the change back
            if self.push:
                self.bus.publish(topics.PROP, PropValue(v.key, v.value, 0, time.monotonic(), self.kind))
        return out

    async def call_action(self, call: ActionCall) -> dict:
        await self._gate("action", (call.did,))
        self.world.actions.append((self.name, call))
        return {"code": 0, "out": []}

    # ---- pushes
    def emit(self, did: str, siid: int, piid: int, value: Any, ts: float | None = None) -> None:
        self.world.state[(did, siid, piid)] = value
        self.bus.publish(topics.PROP, PropValue(PropKey(did, siid, piid), value, 0,
                                                time.monotonic() if ts is None else ts, self.kind))

    def event(self, did: str, siid: int, eiid: int, args: list | None = None, ts: float | None = None) -> Event:
        ev = Event(did, siid, eiid, list(args or []), time.monotonic() if ts is None else ts, self.kind)
        self.bus.publish(topics.EVENT, ev)
        return ev


class FakeAqara(Platform):
    """Stands in for the Aqara platform: one LAN gateway path (router kind miio_lan)."""
    name = "aqara"
    title = "Aqara (fake)"

    def __init__(self, home: Home) -> None:
        self.home = home

    def transports(self):
        return [TransportSpec("lan", K.MIIO_LAN, self._make, requires=("host",), priority=45)]

    def catalog(self) -> DeviceCatalog:
        return DeviceCatalog()

    def _make(self, bus, options, providers):
        return self.home.make("miio_lan#2", bus)


class Home(Harness):
    """The fake home wired into the HA test harness (``tests/ha/conftest.py``)."""

    def __init__(self, hass, spec_loader, *, dids: Iterable[str] = tuple(DEVICES),
                 layout: dict | None = None, router: dict | None = None) -> None:
        super().__init__(hass, spec_loader)
        self.world = World()
        self.layout = dict(layout or LAYOUT)
        self.dids = list(dids)
        self.world.seed(self.dids)
        self.router_options = dict(router or {})
        self.paths: dict[str, HomeTransport] = {}
        self.before_start: list = []          # callbacks(path) run when a path is built
        self.ble_frames = 0
        self.probe_open.add(("127.0.0.1", 1883))
        self.build_count = 0

    # ---- transports
    def make(self, name: str, bus) -> HomeTransport:
        kind, dids, delay, push = self.layout[name]
        infos = [device(d) for d in dids if d in self.dids]
        t = HomeTransport(bus, name, kind, infos, self.world, delay=delay, push=push)
        if kind is K.CLOUD_HTTP and getattr(self, "cloud_api", None) is not None:
            t.session_api = self._live_api()
        old = self.paths.get(name)
        if old is not None:                    # a reload builds new ones: keep the knobs
            t.down, t.hang, t.up_now, t.start_fails = old.down, old.hang, old.up_now, old.start_fails
            t.delay, t.channel, t.lan_push = old.delay, old.channel, set(old.lan_push)
        self.paths[name] = t
        for cb in self.before_start:
            cb(t)
        return t

    def _live_api(self) -> Any:
        from custom_components.unihome.core.cloud import LiveCloudApi

        return LiveCloudApi(self.account) if self.account is not None else self.cloud_api

    def _factory(self, kind: TransportKind):
        def make(ctx):
            if kind is K.GATEWAY_ROOT:
                name = "gateway_root" if ctx.options.get("host") == GW_A else "gateway_root#2"
            else:
                name = kind.value
            if name not in self.layout:
                raise FactoryUnavailable(f"{name} is not in this home")
            return self.make(name, ctx.bus)
        return make

    def options(self, extra: dict | None = None) -> dict:
        kinds = {self.layout[n][0].value for n in self.layout}
        return {
            "poll_interval": 0,
            "transports": {k: {"enabled": True if k in kinds else False} for k in
                           ("gateway_root", "central_mips", "miio_lan", "cloud_mqtt", "cloud_http",
                            "xiaomihub")},
            "gateways": [{"host": GW_A}, {"host": GW_B}],
            **({"aqara": {"hosts": [AQARA_HOST]}} if "miio_lan#2" in self.layout else {}),
            **(extra or {}),
        }

    def install(self) -> None:
        super().install()
        data = self.hass.data[DOMAIN]
        registry = PlatformRegistry()
        registry.register(FakeAqara(self))
        parts: StackParts = data["stack_parts"]
        parts.platform_registry = registry
        home = self

        async def factory(options, bus, providers, parts=None):
            # Aqara comes from the entry options (see options()); router knobs the panel does
            # not offer (failure_memory, ...) are added here for the fast test timings
            opts = dict(options)
            if home.router_options:
                opts["router"] = dict(home.router_options)
            home.build_count += 1
            return await build_stack(opts, bus, providers, parts=parts)

        data["stack_factory"] = factory

    def use_cloud_session(self) -> Any:
        """Cloud mode with a stored, restorable session; returns the fake session API, whose
        ``dead = True`` makes every cloud call fail the way an expired login does."""
        from ..xa.conftest import FakeSessionApi, stored_account

        api = FakeSessionApi("old")
        self.store_mem["unihome.cloud_account"] = stored_account(
            [{"did": d, "model": DEVICES[d]["model"], "name": DEVICES[d]["name"], "protocol": "wifi"}
             for d in self.dids if d in DEVICES])
        self.store_mem["unihome.cloud_token"] = {"kind": "legacy", "note": "fake session"}
        self.account_kw = {"restore": lambda region, store: api}
        self.cloud_api = api
        return api

    async def boot(self, extra: dict | None = None, mode: str = "local"):
        return await self.setup(mode=mode, options=self.options(extra))

    # ---- BLE through the real adapter
    def ble_beacon(self, rt, *, temp_c10: int = 254) -> int:
        """A MiBeacon v5 temperature/humidity frame for the BLE plug (did 1005)."""
        import struct

        from unihome.ble import BleKeyInfo, CachedKeyProvider
        from unihome.ble.mibeacon import build_frame

        ble = rt.stack.ble
        if not isinstance(ble.keys, CachedKeyProvider) or ble.keys.lookup(BLE_MAC) is None:
            ble.keys = CachedKeyProvider([BleKeyInfo.from_hex(BLE_MAC, BLE_KEY.hex(), did="1005",
                                                              model="lywsd03mmc")])
            ble.forget_cache()
        self.ble_frames += 1
        frame = build_frame(version=5, product_id=0x055B, frame_cnt=self.ble_frames, mac=BLE_MAC,
                            objects=struct.pack("<HBhH", 0x100D, 4, temp_c10, 480), bindkey=BLE_KEY,
                            ext_cnt=self.ble_frames)
        return ble.ingest_mibeacon(frame, -60)
