import asyncio

from unihome.core.bus import EventBus
from unihome.core.hub import Hub


class _Router:
    async def get_props(self, keys): return []
    async def set_props(self, vals): return list(vals)
    async def call_action(self, call): return {}


class _Specs:
    def __init__(self):
        self.calls = 0

    async def resolve(self, urn, model):
        self.calls += 1
        await asyncio.sleep(0.02)
        raise __import__("unihome.core.spec", fromlist=["SpecError"]).SpecError("none")


async def test_ensure_spec_resolves_once_for_concurrent_callers():
    from unihome.core.types import DeviceInfo
    from unihome.core import bus as busmod, types
    bus = EventBus()
    specs = _Specs()
    hub = Hub(bus, _Router(), spec_loader=specs)
    hub.start()
    bus.publish(busmod.DEVICES, (types.TransportKind.MIIO_LAN, [DeviceInfo(did="d1", model="x.y.z")]))
    await asyncio.gather(*(hub.ensure_spec("d1") for _ in range(8)))
    assert specs.calls == 1
