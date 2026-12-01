"""Stack detection: xiaomihub link-first sources, one transport per rooted gateway, G3 cache_ttl."""
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.stack import Providers, StackParts, build_stack


def probe_with(open_ports, log):
    async def probe(host, port, timeout):
        log.append((host, port))
        return (host, port) in open_ports
    return probe


def no_router(transports, bus, router_options, priorities, **_):
    class R:
        def __init__(self):
            self.transports = list(transports)
        def add_transport(self, t, **_):
            self.transports.append(t)
        def start(self): pass
        def stop(self): pass
    return R()


PARTS = dict(router_factory=no_router, hub_factory=lambda *a: None, ble_factory=lambda *a: None)


async def test_xiaomihub_found_by_link_socket_without_mqtt():
    log = []
    prov = Providers(probe=probe_with(set(), log), socket_present=lambda p: p == "/tmp/xiaomihub/link.sock")
    st = await build_stack({}, EventBus(), prov, parts=StackParts(**PARTS))
    row = st.status[TransportKind.XIAOMIHUB]
    assert row.enabled and row.source == "auto" and "link socket" in row.reason
    assert log == [("127.0.0.1", 1883)]
    t = next(t for t in st.transports if t.kind is TransportKind.XIAOMIHUB)
    assert type(t).__name__ == "LinkedXiaomiHubTransport"


async def test_xiaomihub_found_by_link_tcp_port():
    log = []
    prov = Providers(probe=probe_with({("127.0.0.1", 18089)}, log), socket_present=lambda p: False)
    st = await build_stack({}, EventBus(), prov, parts=StackParts(**PARTS))
    assert st.status[TransportKind.XIAOMIHUB].enabled
    assert log == [("127.0.0.1", 1883), ("127.0.0.1", 18089)]


async def test_xiaomihub_link_off_only_probes_mqtt():
    log = []
    prov = Providers(probe=probe_with(set(), log), socket_present=lambda p: True)
    opts = {"transports": {"xiaomihub": {"options": {"link": False}}}}
    st = await build_stack(opts, EventBus(), prov, parts=StackParts(**PARTS))
    assert not st.status[TransportKind.XIAOMIHUB].enabled
    assert log == [("127.0.0.1", 1883)]


async def test_one_gateway_root_transport_per_gateway_with_cache_ttl_and_priority():
    prov = Providers(probe=probe_with(set(), []), socket_present=lambda p: False)
    opts = {"gateways": [{"host": "192.0.2.10"}, {"host": "192.0.2.11", "priority": 7}],
            "transports": {"gateway_root": {"options": {"cache_ttl": 5}}}}
    st = await build_stack(opts, EventBus(), prov, parts=StackParts(**PARTS))
    gws = [t for t in st.transports if t.kind is TransportKind.GATEWAY_ROOT]
    assert [t.config.host for t in gws] == ["192.0.2.10", "192.0.2.11"]
    assert all(t.config.cache_ttl == 5 for t in gws)
    assert st.instance_priority == {id(gws[1]): 7}
    assert st.status[TransportKind.GATEWAY_ROOT].enabled
