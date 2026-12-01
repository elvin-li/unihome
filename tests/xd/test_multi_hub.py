"""P1-9: two central hubs proxy one device; pulling one hub moves the device to the other
within one request, and the panel shows the switch."""
from __future__ import annotations

from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.base import TransportError

from tests.ha.conftest import FakeTransport
from tests.xa.conftest import XaHarness, stored_account

LIGHT_URN = "urn:miot-spec-v2:device:light:0000A001:fake-light1:1"
HUBS = [{"host": "192.0.2.41", "port": 8883}, {"host": "192.0.2.42", "port": 8883}]


class HubPath(FakeTransport):
    """One central hub. ``pull()`` is the plug coming out of the wall: the next call fails
    the way a dead TLS link does, before the transport itself has noticed."""

    def __init__(self, bus, devices, state, host) -> None:
        super().__init__(bus, TransportKind.CENTRAL_MIPS, devices, state=state)
        self.host = host
        self.pulled = False
        self.calls = 0

    @property
    def endpoint(self):
        return (self.host, 8883)

    def pull(self) -> None:
        self.pulled = True

    def can_reach(self, did):
        # like the real transport: a hub whose link dropped reaches nothing
        return self.health.connected and super().can_reach(did)

    def _dead(self):
        self.health.connected = False            # the failed call is how it notices
        return TransportError(f"central_mips {self.host}: connection reset")

    async def get_props(self, keys):
        self.calls += 1
        if self.pulled:
            raise self._dead()
        return await super().get_props(keys)

    async def set_props(self, values):
        self.calls += 1
        if self.pulled:
            raise self._dead()
        return await super().set_props(values)


async def _setup(hass, spec_loader):
    h = XaHarness(hass, spec_loader)
    acc = stored_account([{"did": "c1", "model": "fake.light.v1", "name": "Hall Lamp"}])
    acc["central"] = {"cn": "fake-cn", "cert_pem": "FAKE CERT", "key_pem": "FAKE KEY", "ca_pem": "FAKE CA"}
    h.store_mem["unihome.cloud_account"] = acc
    h.store_mem["unihome.cloud_token"] = {"kind": "legacy", "note": "fake session"}
    h.account_kw = {"restore": None}
    state = {("c1", 2, 1): False, ("c1", 2, 2): 40}
    lamp = DeviceInfo(did="c1", model="fake.light.v1", name="Hall Lamp", urn=LIGHT_URN, online=True)
    h.add(TransportKind.CENTRAL_MIPS, [lamp], state=state)
    built: list[HubPath] = []

    def make(ctx, spec):
        assert len(ctx.options["hubs"]) == 1          # one path per hub
        t = HubPath(ctx.bus, spec["devices"], spec["state"], ctx.options["host"])
        built.append(t)
        return t

    h.custom[TransportKind.CENTRAL_MIPS] = make
    entry = await h.setup(options={"central_hosts": HUBS})
    return h, entry, built


async def test_two_hubs_become_two_paths(hass, spec_loader):
    _, entry, built = await _setup(hass, spec_loader)
    rt = entry.runtime_data
    assert [t.host for t in built] == ["192.0.2.41", "192.0.2.42"]
    names = [n for n, t in rt._router_transports() if t.kind is TransportKind.CENTRAL_MIPS]
    assert names == ["central_mips", "central_mips#2"]
    central = rt.status_payload()["hubs"]["central"]
    assert [(c["name"], c["host"]) for c in central] == [("central_mips", "192.0.2.41"),
                                                         ("central_mips#2", "192.0.2.42")]


async def test_pulling_a_hub_fails_over_inside_one_request(hass, spec_loader):
    _, entry, built = await _setup(hass, spec_loader)
    rt = entry.runtime_data
    first, second = built
    await rt.async_set("c1", {(2, 1): True})
    assert first.state[("c1", 2, 1)] is True
    assert rt.route("c1")["path"] == "central_mips"
    assert rt.route("c1")["fallbacks"] == ["central_mips#2"]

    first.pull()
    before = second.calls
    await rt.async_set("c1", {(2, 2): 80})          # ONE request: no error reaches the caller
    assert second.state[("c1", 2, 2)] == 80 and second.calls == before + 1
    assert await rt.hub.get("c1", 2, 2, max_age=0) == 80

    # the panel shows the device on the other hub now
    dev = rt.device_payload("c1")                     # panel device page data
    assert dev["path"] == "central_mips#2"
    assert dev["fallbacks"] == []                     # the pulled hub reaches nothing now
    hubs = {c["host"]: c for c in rt.status_payload()["hubs"]["central"]}
    assert hubs["192.0.2.42"]["devices"] == 1
    rows = {r["host"]: r for r in rt.transport_rows() if r["kind"] == "central_mips"}
    assert rows["192.0.2.42"]["connected"] and not rows["192.0.2.41"]["connected"]
    assert hubs["192.0.2.41"]["devices"] == 0
