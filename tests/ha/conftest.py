"""Offline harness for the HA integration: HA stubs, a fake config-entry manager, a fake
transport, and the real UniHome stack (build_stack + router + core Hub) running in the test loop.

Nothing here opens a socket: xiaomihub detection uses an injected probe, every transport is a
fake, and the spec loader has no fetcher.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
for p in (str(HERE / "stubs"), str(ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402

from unihome.core import bus as topics  # noqa: E402
from unihome.core.spec import SpecLoader  # noqa: E402
from unihome.core.types import (  # noqa: E402
    ActionCall,
    DeviceInfo,
    PropKey,
    PropValue,
    TransportKind,
)
from unihome.stack import FactoryUnavailable, StackParts  # noqa: E402
from unihome.transports.base import NotSupported, Transport  # noqa: E402

DOMAIN = "unihome"
FIXTURES = HERE / "fixtures"
LIGHT_URN = "urn:miot-spec-v2:device:light:0000A001:fake-light1:1"
PLUG_URN = "urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2"
FAKE_TOKEN = "00112233445566778899aabbccddeeff"   # obviously fake


def load_doc(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ fake transport

class FakeTransport(Transport):
    """In-memory transport: devices, a state dict, push via the bus, and a raw ``request``."""

    def __init__(self, bus, kind: TransportKind, devices: Iterable[DeviceInfo] = (), *,
                 push: bool = True, state: dict | None = None) -> None:
        self.kind = kind
        super().__init__(bus)
        self.devices = {d.did: d for d in devices}
        self.state: dict[tuple[str, int, int], Any] = dict(state or {})
        self.push = push
        self.started = False
        self.writes: list[PropValue] = []
        self.actions: list[ActionCall] = []
        self.requests: list[tuple[str, str, Any]] = []
        self.reject: set[tuple[int, int]] = set()

    @property
    def supports_push(self) -> bool:
        return self.push

    async def start(self) -> None:
        self.started = True
        self.health.connected = True
        self.health.rtt_ms_ewma = 4.0
        self.bus.publish(topics.DEVICES, (self.kind, list(self.devices.values())))

    async def stop(self) -> None:
        self.started = False

    async def list_devices(self):
        return list(self.devices.values())

    def can_reach(self, did: str) -> bool:
        return did in self.devices

    async def get_props(self, keys):
        out = []
        for k in keys:
            if (k.did, k.siid, k.piid) in self.state:
                out.append(PropValue(k, self.state[(k.did, k.siid, k.piid)], source=self.kind))
            else:
                out.append(PropValue(k, None, code=-4004, source=self.kind))
        return out

    async def set_props(self, values):
        out = []
        for v in values:
            self.writes.append(v)
            if (v.key.siid, v.key.piid) in self.reject:
                out.append(PropValue(v.key, None, code=-4003, source=self.kind))
                continue
            self.state[(v.key.did, v.key.siid, v.key.piid)] = v.value
            out.append(PropValue(v.key, v.value, source=self.kind))
        return out

    async def call_action(self, call):
        self.actions.append(call)
        return {"code": 0, "out": []}

    async def request(self, did: str, method: str, params: Any = None) -> Any:
        if did not in self.devices:
            raise NotSupported(did)
        self.requests.append((did, method, params))
        return {"echo": method, "params": params}

    # test helper: a device pushes a change
    def emit(self, did: str, siid: int, piid: int, value: Any) -> None:
        self.state[(did, siid, piid)] = value
        self.bus.publish(topics.PROP, PropValue(PropKey(did, siid, piid), value, source=self.kind))


# ------------------------------------------------------------------ fake config entries

class FakeConfigEntries:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.entries: dict[str, ConfigEntry] = {}
        self.entities: dict[str, list[Any]] = {}
        self.reloads = 0

    def async_entries(self, domain: str | None = None) -> list[ConfigEntry]:
        return [e for e in self.entries.values() if domain is None or e.domain == domain]

    def async_get_entry(self, entry_id: str) -> ConfigEntry | None:
        return self.entries.get(entry_id)

    def async_update_entry(self, entry: ConfigEntry, *, options: dict | None = None,
                           data: dict | None = None, **kw: Any) -> bool:
        changed = False
        if options is not None and options != entry.options:
            entry.options = dict(options)
            changed = True
        if data is not None and data != entry.data:
            entry.data = dict(data)
            changed = True
        if changed:
            for listener in list(entry._update_listeners):
                self.hass.async_create_task(listener(self.hass, entry))
        return changed

    async def async_add(self, entry: ConfigEntry) -> bool:
        self.entries[entry.entry_id] = entry
        return await self.async_setup(entry.entry_id)

    async def async_setup(self, entry_id: str) -> bool:
        entry = self.entries[entry_id]
        integ = importlib.import_module("custom_components.unihome")
        if not self.hass.data.get("_setup_done"):
            await integ.async_setup(self.hass, {})
            self.hass.data["_setup_done"] = True
        entry.state = "setup_in_progress"
        ok = await integ.async_setup_entry(self.hass, entry)
        entry.state = "loaded" if ok else "setup_error"
        await self.hass.async_block_till_done()
        return ok

    async def async_unload(self, entry_id: str) -> bool:
        entry = self.entries[entry_id]
        integ = importlib.import_module("custom_components.unihome")
        ok = await integ.async_unload_entry(self.hass, entry)
        for f in list(entry._on_unload):
            f()
        entry._on_unload.clear()
        entry.state = "not_loaded"
        return ok

    async def async_reload(self, entry_id: str) -> bool:
        self.reloads += 1
        await self.async_unload(entry_id)
        return await self.async_setup(entry_id)

    async def async_forward_entry_setups(self, entry: ConfigEntry, platforms: Iterable[str]) -> None:
        for platform in platforms:
            mod = importlib.import_module(f"custom_components.unihome.{platform}")
            bucket = self.entities.setdefault(entry.entry_id, [])

            def add(ents, _bucket=bucket, _platform=platform):
                for e in ents:
                    e.hass = self.hass
                    e.entity_id = f"{_platform}.{e.unique_id}"    # HA assigns one on add
                    _bucket.append(e)
                    self.hass.async_create_task(e.async_added_to_hass())

            await mod.async_setup_entry(self.hass, entry, add)

    async def async_set_disabled_by(self, entry_id: str, disabled_by: Any) -> bool:
        entry = self.entries[entry_id]
        if entry.disabled_by == disabled_by:
            return False
        entry.disabled_by = disabled_by
        if disabled_by is not None and getattr(entry, "state", "") == "loaded":
            if entry.domain == DOMAIN:
                await self.async_unload(entry_id)
            else:
                entry.state = "not_loaded"
        return True

    async def async_unload_platforms(self, entry: ConfigEntry, platforms: Iterable[str]) -> bool:
        for e in self.entities.pop(entry.entry_id, []):
            await e._test_remove()
        return True


class FakeHttp:
    def __init__(self) -> None:
        self.static: list[Any] = []

    async def async_register_static_paths(self, configs) -> None:
        self.static.extend(configs)


class MemStore:
    """Private HA Store stand-in shared by key."""

    def __init__(self, mem: dict, key: str) -> None:
        self.mem, self.key = mem, key

    async def async_load(self):
        v = self.mem.get(self.key)
        return json.loads(json.dumps(v)) if v is not None else None

    async def async_save(self, data) -> None:
        self.mem[self.key] = json.loads(json.dumps(data))

    async def async_remove(self) -> None:
        self.mem.pop(self.key, None)


# ------------------------------------------------------------------ fixtures

@pytest.fixture
async def hass(tmp_path):
    h = HomeAssistant(str(tmp_path))
    h.config_entries = FakeConfigEntries(h)
    h.http = FakeHttp()
    yield h
    for entry in list(h.config_entries.entries.values()):
        if getattr(entry, "state", "") == "loaded":
            await h.config_entries.async_unload(entry.entry_id)


@pytest.fixture
def spec_loader():
    loader = SpecLoader(None, None)
    loader.add(load_doc("light"), model="fake.light.v1")
    loader.add(load_doc("plug"), model="fake.plug.v1")
    return loader


def light_info(**kw) -> DeviceInfo:
    base = dict(did="1001", model="fake.light.v1", name="Desk Lamp", urn=LIGHT_URN,
                ip="192.0.2.11", protocol="wifi")
    base.update(kw)
    return DeviceInfo(**base)


def plug_info(**kw) -> DeviceInfo:
    base = dict(did="1002", model="fake.plug.v1", name="Kettle Plug", urn=PLUG_URN, protocol="wifi")
    base.update(kw)
    return DeviceInfo(**base)


class Harness:
    """Wires fake transports into the real stack through ``StackParts.factories``."""

    def __init__(self, hass: HomeAssistant, spec_loader: SpecLoader) -> None:
        self.hass = hass
        self.spec_loader = spec_loader
        self.transports: dict[TransportKind, FakeTransport] = {}
        self.specs: dict[TransportKind, dict[str, Any]] = {}
        self.probe_open: set[tuple[str, int]] = set()
        self.probes: list[tuple[str, int]] = []
        self.store_mem: dict[str, Any] = {}
        self.account_kw: dict[str, Any] = {}
        self.account: Any = None
        hass.data.setdefault(DOMAIN, {})

    def add(self, kind: TransportKind, devices: Iterable[DeviceInfo] = (), **kw: Any) -> None:
        self.specs[kind] = {"devices": list(devices), **kw}

    def _factory(self, kind: TransportKind):
        def make(ctx):
            spec = self.specs.get(kind)
            if spec is None:   # never build a real transport in tests
                raise FactoryUnavailable(f"{kind.value} is not faked in this test")
            t = FakeTransport(ctx.bus, kind, spec["devices"], push=spec.get("push", True),
                              state=spec.get("state"))
            t.ctx_options = dict(ctx.options)
            t.ctx_devices = list(ctx.devices)
            self.transports[kind] = t
            return t
        return make

    async def probe(self, host: str, port: int, timeout: float) -> bool:
        self.probes.append((host, port))
        return (host, port) in self.probe_open

    def install(self) -> None:
        from custom_components.unihome.core.cloud import CloudAccountManager

        parts = StackParts(factories={k: self._factory(k) for k in TransportKind},
                           ble_source_factory=lambda adapter: None)
        data = self.hass.data[DOMAIN]
        data["stack_parts"] = parts
        data["spec_loader"] = self.spec_loader
        data["probe"] = self.probe

        def account_factory(hass, entry):
            self.account = CloudAccountManager(
                hass, store_factory=lambda key: MemStore(self.store_mem, key), **self.account_kw)
            return self.account

        data["account_factory"] = account_factory

    async def setup(self, mode: str = "local", options: dict | None = None) -> ConfigEntry:
        self.install()
        opts = {"poll_interval": 0, **(options or {})}
        entry = ConfigEntry(DOMAIN, data={"mode": mode}, options=opts, title="UniHome", unique_id=DOMAIN)
        assert await self.hass.config_entries.async_add(entry)
        return entry

    def entities(self, entry: ConfigEntry) -> dict[str, Any]:
        return {e.unique_id: e for e in self.hass.config_entries.entities.get(entry.entry_id, [])}


@pytest.fixture
def harness(hass, spec_loader):
    return Harness(hass, spec_loader)


# ------------------------------------------------------------------ websocket

class FakeUser:
    def __init__(self, admin: bool = True) -> None:
        self.is_admin = admin
        self.id = "u-admin" if admin else "u-user"


class FakeConnection:
    def __init__(self, admin: bool = True) -> None:
        self.user = FakeUser(admin)
        self.results: dict[int, Any] = {}
        self.errors: dict[int, tuple[str, str]] = {}
        self.messages: list[dict] = []
        self.subscriptions: dict[int, Any] = {}
        self.tasks: list[asyncio.Task] = []

    def send_result(self, iden: int, result: Any = None) -> None:
        self.results[iden] = result

    def send_error(self, iden: int, code: str, message: str) -> None:
        self.errors[iden] = (code, message)

    def send_message(self, msg: dict) -> None:
        self.messages.append(msg)


@pytest.fixture
def ws(hass):
    counter = iter(range(1, 10_000))

    async def call(msg_type: str, admin: bool = True, conn: FakeConnection | None = None, **payload):
        from homeassistant.exceptions import Unauthorized

        conn = conn or FakeConnection(admin)
        handler = hass.data["_ws"][msg_type]
        iden = next(counter)
        msg = {"id": iden, "type": msg_type, **payload}
        try:
            handler(hass, conn, msg)
        except Unauthorized:
            return conn, iden, ("unauthorized", "")
        for t in list(conn.tasks):
            try:
                await t
            except Unauthorized:
                return conn, iden, ("unauthorized", "")
        if iden in conn.errors:
            return conn, iden, conn.errors[iden]
        return conn, iden, conn.results.get(iden)

    return call
