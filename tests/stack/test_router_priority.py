"""Router per-transport (instance) priority."""
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.router import RouterConfig, TransportRouter
from unihome.transports.base import Transport


class T(Transport):
    def __init__(self, bus, kind):
        super().__init__(bus)
        self.kind = kind

    async def start(self): pass
    async def stop(self): pass
    def can_reach(self, did): return True
    async def get_props(self, keys): return []
    async def set_props(self, values): return []
    async def call_action(self, call): return {}
    async def list_devices(self): return []


def test_instance_priority_beats_kind_priority():
    bus = EventBus()
    a, b = T(bus, TransportKind.GATEWAY_ROOT), T(bus, TransportKind.GATEWAY_ROOT)
    c = T(bus, TransportKind.CLOUD_HTTP)
    r = TransportRouter([], bus)
    r.add_transport(c)
    r.add_transport(a)
    r.add_transport(b, priority=-5)
    assert r.candidates("d")[0] is b
    assert r.name_of(b) == "gateway_root#2"
    r.set_priority(b, None)
    assert r.candidates("d")[0] is a


def test_transport_priority_by_name_in_config():
    bus = EventBus()
    a, b = T(bus, TransportKind.MIIO_LAN), T(bus, TransportKind.MIIO_LAN)
    r = TransportRouter([a, b], bus, config=RouterConfig(transport_priority={"miio_lan#2": 0}))
    assert r.candidates("d")[0] is b


async def test_stack_passes_gateway_priority_to_router():
    from unihome.stack import Providers, StackParts, build_stack

    async def closed(host, port, timeout):
        return False
    opts = {"gateways": [{"host": "192.0.2.10"}, {"host": "192.0.2.11", "priority": -1}]}
    st = await build_stack(opts, bus := EventBus(), Providers(probe=closed, socket_present=lambda p: False),
                           parts=StackParts(ble_factory=lambda *a: None))
    gws = [t for t in st.transports if t.kind is TransportKind.GATEWAY_ROOT]
    assert st.router._priority(gws[1]) == -1
    assert st.router._priority(gws[0]) == st.router.config.priority[TransportKind.GATEWAY_ROOT]
    del bus
