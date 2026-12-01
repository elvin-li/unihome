"""R6 review: a transport whose start() fails during rescan must not drop the others."""
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.stack import Providers, StackParts, build_stack


class FakeRouter:
    def __init__(self, transports, *_a, **_k):
        self.transports = list(transports)

    def add_transport(self, t, **_):
        self.transports.append(t)

    def start(self):
        pass

    def stop(self):
        pass


class FakeT:
    def __init__(self, kind, fail=False):
        self.kind, self.fail, self.started = kind, fail, False

    async def start(self):
        if self.fail:
            raise OSError("boom")
        self.started = True


class Tokens:
    def __init__(self):
        self.session = None

    def devices(self):
        return []

    def cloud(self):
        return self.session


async def test_rescan_keeps_going_after_a_failing_start():
    tokens = Tokens()
    built = {}

    def factory(ctx):
        t = FakeT(ctx.kind, fail=ctx.kind is TransportKind.CLOUD_HTTP)
        built[ctx.kind] = t
        return t

    async def probe(*_):
        return False

    parts = StackParts(factories={TransportKind.CLOUD_HTTP: factory, TransportKind.CLOUD_MQTT: factory},
                       router_factory=FakeRouter, hub_factory=lambda *a: None, ble_factory=lambda *a: None)
    st = await build_stack({}, EventBus(), Providers(tokens=tokens, probe=probe,
                                                    socket_present=lambda p: False), parts=parts)
    await st.start()
    tokens.session = {"fake": "session"}
    added = await st.rescan()
    assert set(added) == {TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT}
    assert built[TransportKind.CLOUD_MQTT].started
    assert {t.kind for t in st.router.transports} == set(added)
    assert any("failed to start" in w for w in st.warnings)
    # a second rescan does not build them again
    assert await st.rescan() == []
