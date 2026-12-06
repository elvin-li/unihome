"""R8 wire3 item 2: device added / removed notices (HA notification + bus events)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ..ha import conftest as _ha  # noqa: F401  (puts the HA stubs on sys.path)
from custom_components.unihome.core import device_notices as dn  # noqa: E402
from custom_components.unihome.core.device_notices import DeviceNotices, notice_text  # noqa: E402
from unihome.core.types import DeviceInfo, TransportKind as K  # noqa: E402

CLOUD, HUB, GW = K.CLOUD_HTTP, K.XIAOMIHUB, K.GATEWAY_ROOT


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def async_fire(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))

    def of(self, kind: str) -> list[str]:
        return sorted(d["did"] for t, d in self.events if t == kind)


class MemStore:
    def __init__(self, data=None) -> None:
        self.data = data
        self.saves = 0

    async def async_load(self):
        return self.data

    async def async_save(self, data) -> None:
        import json

        self.data = json.loads(json.dumps(data))
        self.saves += 1


class FakeHub:
    def __init__(self) -> None:
        self.devices: dict[str, DeviceInfo] = {}
        self._src: dict[str, set] = {}

    def device(self, did):
        return self.devices.get(did)

    def sources(self, did):
        return self._src.get(did, set())


class FakeHass:
    def __init__(self, lang: str = "en") -> None:
        self.loop = asyncio.get_running_loop()
        self.bus = FakeBus()
        self.data: dict = {}
        self.config = SimpleNamespace(language=lang)
        self.tasks: list[asyncio.Task] = []

    def async_create_task(self, coro):
        t = self.loop.create_task(coro)
        self.tasks.append(t)
        return t

    @property
    def notes(self) -> dict:
        return self.data.get("_notifications", {})


def dev(did: str, name: str | None = None) -> DeviceInfo:
    return DeviceInfo(did=did, model="fake.model", name=name or f"Dev {did}")


async def make(*, lang="en", stored=None, kinds=(CLOUD, HUB), excluded=(), seed_s=0.0,
               debounce=0.02, max_wait=0.2):
    hass = FakeHass(lang)
    rt = SimpleNamespace(hass=hass, entry=SimpleNamespace(entry_id="e1"), hub=FakeHub(),
                         excluded=set(excluded), _judge=lambda did: False, _tasks=set(),
                         language=lang,
                         _router_transports=lambda: [(k.value, SimpleNamespace(kind=k)) for k in kinds])
    store = MemStore(stored)
    n = DeviceNotices(rt, store=store, debounce_s=debounce, max_wait_s=max_wait, seed_s=seed_s)
    await n.async_start()
    return n, hass, store


def known(*dids, src=("cloud_http",)):
    return {"devices": {d: {"name": f"Dev {d}", "model": "m", "sources": list(src)} for d in dids}}


async def settle(n, s=0.06):
    await asyncio.sleep(s)
    for t in list(n.hass.tasks):
        await t


async def test_added_devices_give_one_notification_and_one_event_each():
    n, hass, store = await make(stored=known("a"))
    n.on_devices((CLOUD, [dev("a"), dev("b", "Desk Lamp")]))
    n.on_devices((HUB, [dev("c", "Plug")]))
    assert hass.notes == {}                                    # debounced
    await settle(n)
    assert hass.bus.of(dn.EVENT_ADDED) == ["b", "c"]
    (note,) = hass.notes.values()
    assert note["title"] == "UniHome device changes"
    assert note["message"] == "2 devices added: Desk Lamp, Plug"
    ev = dict(hass.bus.events)[dn.EVENT_ADDED]
    assert set(ev) == {"entry_id", "did", "name", "model", "sources"}
    assert set(store.data["devices"]) == {"a", "b", "c"}


async def test_removed_when_every_listing_kind_drops_it():
    n, hass, store = await make(stored=known("a", "b", src=("cloud_http", "xiaomihub")))
    n.on_devices((CLOUD, [dev("a")]))                          # b still on the hub
    await settle(n)
    assert hass.bus.events == [] and hass.notes == {}
    n.on_devices((HUB, [dev("a")]))
    await settle(n)
    assert hass.bus.of(dn.EVENT_REMOVED) == ["b"]
    assert next(iter(hass.notes.values()))["message"] == "1 device removed: Dev b"
    assert set(store.data["devices"]) == {"a"}


async def test_empty_list_or_slow_path_never_removes():
    n, hass, _ = await make(stored=known("a", "b"))
    n.on_devices((CLOUD, []))                                  # no information
    n.on_devices((HUB, [dev("a")]))                            # hub never listed b
    await settle(n)
    assert hass.bus.events == [] and hass.notes == {}


async def test_multi_instance_kind_never_removes():
    n, hass, _ = await make(stored=known("a", "b", src=("gateway_root",)), kinds=(GW, GW, CLOUD))
    n.on_devices((GW, [dev("a")]))                             # the other gateway has b
    await settle(n)
    assert hass.bus.events == []


async def test_add_then_remove_inside_one_window_cancels_out():
    n, hass, _ = await make(stored=known("a"))
    n.on_devices((CLOUD, [dev("a"), dev("x")]))
    n.on_devices((CLOUD, [dev("a")]))
    await settle(n)
    assert hass.bus.events == [] and hass.notes == {}
    n2, hass2, _ = await make(stored=known("a", "b"))
    n2.on_devices((CLOUD, [dev("a")]))                         # b removed ...
    n2.on_devices((CLOUD, [dev("a"), dev("b")]))               # ... and back
    await settle(n2)
    assert hass2.bus.events == []


async def test_first_run_seeds_silently_then_announces():
    n, hass, store = await make(stored=None, seed_s=0.05)
    n.on_devices((CLOUD, [dev("a"), dev("b")]))
    await settle(n, 0.08)
    assert hass.bus.events == [] and hass.notes == {}
    assert set(store.data["devices"]) == {"a", "b"}            # the starting list is stored
    n.on_devices((CLOUD, [dev("a"), dev("b"), dev("c")]))
    await settle(n)
    assert hass.bus.of(dn.EVENT_ADDED) == ["c"]


async def test_restart_with_the_same_devices_announces_nothing():
    _, _, store = await make(stored=known("a"))
    n, hass, _ = await make(stored=store.data)
    n.on_devices((CLOUD, [dev("a")]))
    await settle(n)
    assert hass.bus.events == []


async def test_lists_before_the_store_is_read_and_hub_devices_are_replayed():
    hass = FakeHass()
    hub = FakeHub()
    hub.devices["h"] = dev("h", "Hub Lamp")
    hub._src["h"] = {HUB}
    rt = SimpleNamespace(hass=hass, entry=SimpleNamespace(entry_id="e1"), hub=hub, excluded=set(),
                         _judge=lambda d: False, language="en", _router_transports=lambda: [])
    n = DeviceNotices(rt, store=MemStore(known("a")), debounce_s=0.02, seed_s=0)
    n.on_devices((CLOUD, [dev("a"), dev("b")]))                # buffered: not loaded yet
    assert n.added == {}
    await n.async_start()
    await settle(n)
    assert hass.bus.of(dn.EVENT_ADDED) == ["b", "h"]
    assert n.known["h"]["sources"] == ["xiaomihub"]


async def test_excluded_devices_get_no_notice():
    n, hass, store = await make(stored=known("a"), excluded={"z"})
    n.on_devices((CLOUD, [dev("a"), dev("z")]))
    await settle(n)
    assert hass.bus.events == [] and "z" in store.data["devices"]


async def test_debounce_max_wait_caps_a_busy_sync():
    n, hass, _ = await make(stored=known("a"), debounce=0.05, max_wait=0.12)
    for i in range(8):                                         # a change every 30 ms
        n.on_devices((CLOUD, [dev("a")] + [dev(f"n{j}") for j in range(i + 1)]))
        await asyncio.sleep(0.03)
    for t in list(hass.tasks):
        await t
    assert len(hass.bus.of(dn.EVENT_ADDED)) >= 3               # flushed before the sync ended
    await settle(n, 0.1)
    assert len(hass.bus.of(dn.EVENT_ADDED)) == 8               # each device announced once


async def test_stop_flushes_pending_changes():
    n, hass, _ = await make(stored=known("a"), debounce=5.0)
    n.on_devices((CLOUD, [dev("a"), dev("b")]))
    await n.async_stop()
    assert hass.bus.of(dn.EVENT_ADDED) == ["b"] and hass.notes


async def test_names_update_and_malformed_payloads_are_ignored():
    n, hass, store = await make(stored=known("a"))
    n.on_devices("garbage")
    n.on_devices((CLOUD, [SimpleNamespace(did=None), dev("a", "Renamed")]))
    await settle(n)
    assert hass.bus.events == [] and store.data["devices"]["a"]["name"] == "Renamed"


def test_notice_text_chinese_and_long_lists():
    recs = {f"d{i:02d}": {"name": f"灯{i:02d}"} for i in range(12)}
    title, msg = notice_text(recs, {"x": {"name": "插座"}}, "zh-Hans")
    assert title == "UniHome 设备变化"
    assert msg.splitlines()[0].startswith("新增 12 个设备:灯00、灯01")
    assert msg.splitlines()[0].endswith(" 等(另有 2 个)")
    assert msg.splitlines()[1] == "移除 1 个设备:插座"
    _, en = notice_text(recs, {}, "en")
    assert en.endswith(" and 2 more")


@pytest.mark.parametrize("bad", [None, {"devices": "x"}, ["x"]])
async def test_broken_store_data_counts_as_first_run(bad):
    n, hass, _ = await make(stored=bad, seed_s=10.0)
    n.on_devices((CLOUD, [dev("a")]))
    await settle(n)
    assert hass.bus.events == []


async def test_bad_stored_records_are_skipped():
    n, hass, _ = await make(stored={"devices": {"a": "x", "b": {"sources": ["cloud_http", 3]}}})
    assert set(n.known) == {"b"} and n.known["b"]["sources"] == ["cloud_http"]
