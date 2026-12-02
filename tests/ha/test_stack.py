"""unihome.stack: detection, built-in transport factories, lifecycle. Nothing is started that
would open a socket; real transports are only constructed."""
from __future__ import annotations

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.stack import (
    BuildContext,
    FactoryUnavailable,
    Providers,
    ServiceRecord,
    StackOptionsError,
    StackParts,
    build_stack,
    default_factory,
    normalize_options,
)

from .conftest import FAKE_TOKEN, FakeTransport


class Tokens:
    def __init__(self, devices=(), session=None):
        self._devices, self._session = list(devices), session

    def devices(self):
        return self._devices

    def cloud(self):
        return self._session


class Zc:
    def __init__(self, records):
        self.records, self.calls = records, []

    async def browse(self, service_type, timeout=3.0):
        self.calls.append(service_type)
        return self.records


class Cert:
    def __init__(self, bundle):
        self.bundle = bundle

    def central_cert(self):
        return self.bundle


async def closed_probe(host, port, timeout):
    return False


def fake_parts(made: dict) -> StackParts:
    def factory(kind):
        def make(ctx):
            t = FakeTransport(ctx.bus, kind, ctx.devices)
            made[kind] = (t, ctx)
            return t
        return make
    return StackParts(factories={k: factory(k) for k in TransportKind}, ble_source_factory=lambda a: None)


def test_normalize_defaults_and_errors():
    opts, warn = normalize_options({"bogus": 1, "transports": {"miio_lan": {"enabled": None}}})
    assert warn == ["unknown option 'bogus' ignored"]
    assert opts["transports"][TransportKind.MIIO_LAN]["priority"] == 40
    with pytest.raises(StackOptionsError):
        normalize_options({"transports": {"nope": {}}})
    with pytest.raises(StackOptionsError):
        normalize_options({"transports": {"miio_lan": {"enabled": "yes"}}})
    with pytest.raises(StackOptionsError):
        normalize_options({"probe_timeout": 0})


async def test_auto_detection_turns_on_only_found_sources():
    made: dict = {}
    devs = [DeviceInfo(did="1", model="m", ip="192.0.2.9", token=FAKE_TOKEN, extra={"room": "Den"}),
            DeviceInfo(did="2", model="m")]
    zc = Zc([ServiceRecord("hub", "192.0.2.40", 8883)])
    providers = Providers(tokens=Tokens(devs, {"api": object()}), cert=Cert(None), zeroconf=zc,
                          probe=closed_probe)
    stack = await build_stack({}, EventBus(), providers, parts=fake_parts(made))
    on = {k for k, s in stack.status.items() if s.enabled}
    assert on == {TransportKind.MIIO_LAN, TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT}
    assert [d.did for d in made[TransportKind.MIIO_LAN][1].devices] == ["1"]
    assert "certificate missing" in stack.status[TransportKind.CENTRAL_MIPS].reason
    assert zc.calls == ["_miot-central._tcp.local."]
    assert TransportKind.BLE not in stack.status
    await stack.start()
    try:
        # token-provider devices are seeded into the hub with their room
        assert stack.hub.device("2") is not None
        assert stack.hub.device("1").extra["room"] == "Den"
        assert all(t.started for t, _ in made.values())
    finally:
        await stack.stop()
    assert not any(t.started for t, _ in made.values())


async def test_forced_on_and_off():
    made: dict = {}
    opts = {"transports": {"xiaomihub": {"enabled": True}, "cloud_http": {"enabled": False}}}
    stack = await build_stack(opts, EventBus(), Providers(tokens=Tokens(session={"api": 1}), probe=closed_probe),
                              parts=fake_parts(made))
    assert stack.status[TransportKind.XIAOMIHUB].enabled
    assert stack.status[TransportKind.XIAOMIHUB].source == "config"
    assert not stack.status[TransportKind.CLOUD_HTTP].enabled
    assert stack.status[TransportKind.CLOUD_HTTP].reason == "switched off"


async def test_broken_factory_does_not_stop_others():
    made: dict = {}
    parts = fake_parts(made)

    def boom(ctx):
        raise RuntimeError("bad")

    parts.factories[TransportKind.MIIO_LAN] = boom
    devs = [DeviceInfo(did="1", model="m", ip="192.0.2.9", token=FAKE_TOKEN)]
    stack = await build_stack({}, EventBus(), Providers(tokens=Tokens(devs, {"api": 1}), probe=closed_probe),
                              parts=parts)
    assert stack.status[TransportKind.MIIO_LAN].error == "RuntimeError: bad"
    assert stack.status[TransportKind.CLOUD_HTTP].enabled


async def test_rescan_adds_new_transport_after_login():
    made: dict = {}
    tokens = Tokens()
    stack = await build_stack({}, EventBus(), Providers(tokens=tokens, probe=closed_probe), parts=fake_parts(made))
    await stack.start()
    try:
        assert not stack.status[TransportKind.CLOUD_HTTP].enabled
        tokens._session = {"api": object()}
        added = await stack.rescan()
        assert TransportKind.CLOUD_HTTP in added
        assert made[TransportKind.CLOUD_HTTP][0].started
    finally:
        await stack.stop()


# ------------------------------------------------------------------ built-in factories

def ctx(kind, options=None, providers=None, devices=()):
    return BuildContext(kind, EventBus(), dict(options or {}), providers or Providers(), list(devices))


def test_builtin_xiaomihub():
    t = default_factory(ctx(TransportKind.XIAOMIHUB, {"host": "192.0.2.5", "port": 18883}))
    assert t.kind is TransportKind.XIAOMIHUB
    assert t.cfg.host == "192.0.2.5"
    assert t.cfg.mqtt_ports[0] == 18883
    t2 = default_factory(ctx(TransportKind.XIAOMIHUB, {"host": "127.0.0.1", "port": 1883}))
    assert t2.cfg.host == "" and t2.cfg.mqtt_ports == (1883, 18883)
    t3 = default_factory(ctx(TransportKind.XIAOMIHUB, {"host": "127.0.0.1", "port": 18883}))
    assert t3.cfg.mqtt_ports == (18883, 1883)


async def test_builtin_central_uses_found_hub_and_cert_adapter():
    from unihome.transports.central_mips import CertsUnavailable

    cert = Cert(None)
    t = default_factory(ctx(TransportKind.CENTRAL_MIPS,
                            {"hubs": [{"name": "h", "host": "192.0.2.40", "port": 8883}]},
                            Providers(cert=cert)))
    assert t.kind is TransportKind.CENTRAL_MIPS
    assert (t.config.host, t.config.port) == ("192.0.2.40", 8883)
    with pytest.raises(CertsUnavailable):
        await t.cert_provider.get_certs()
    cert.bundle = "bundle"
    assert await t.cert_provider.get_certs() == "bundle"


def test_builtin_cloud():
    class Api:
        style = "legacy"

    t = default_factory(ctx(TransportKind.CLOUD_HTTP, {"session": {"api": Api()}}))
    assert t.kind is TransportKind.CLOUD_HTTP
    with pytest.raises(FactoryUnavailable):
        default_factory(ctx(TransportKind.CLOUD_HTTP, {"session": {}}))
    with pytest.raises(FactoryUnavailable, match="OAuth"):
        default_factory(ctx(TransportKind.CLOUD_MQTT, {"session": {"api": Api(), "oauth": None}}))


def test_builtin_gateway_root():
    t = default_factory(ctx(TransportKind.GATEWAY_ROOT, {"gateways": [{"host": "192.0.2.50", "port": 1883,
                                                                         "model_class": "x"}]}))
    assert t.kind is TransportKind.GATEWAY_ROOT
    assert t.config.host == "192.0.2.50"


async def test_builtin_miio():
    dev = DeviceInfo(did="1", model="m", ip="192.0.2.9", token=FAKE_TOKEN)
    t = default_factory(ctx(TransportKind.MIIO_LAN, {"timeout": 2.0, "junk": 1}, devices=[dev]))
    assert t.kind is TransportKind.MIIO_LAN
    assert t.timeout == 2.0 and [d.did for d in t._configured] == ["1"]   # not started: no socket


async def test_snapshot_has_rows_and_router():
    made: dict = {}
    devs = [DeviceInfo(did="1", model="m", ip="192.0.2.9", token=FAKE_TOKEN)]
    stack = await build_stack({}, EventBus(), Providers(tokens=Tokens(devs), probe=closed_probe),
                              parts=fake_parts(made))
    snap = stack.snapshot()
    row = next(r for r in snap["transports"] if r["kind"] == "miio_lan")
    assert row["enabled"] and row["source"] == "auto"
    assert "router" in snap and "ble" in snap
    assert FAKE_TOKEN not in str(snap)


async def test_miio_lan_candidate_rules_wifi_light_wan_and_dhcp_collision(monkeypatch):
    from unihome.core.types import TransportKind
    from unihome.stack import _miio_lan_candidates

    devs = [
        # Wi-Fi light with :0000C801 template & private LAN IP -> accepted
        DeviceInfo(did="101", model="xiaomi.light.lamp34", ip="10.0.0.34", token=FAKE_TOKEN,
                   urn="urn:miot-spec-v2:device:light:0000A001:xiaomi-lamp34:1:0000C801"),
        # BLE Mesh switch with public WAN IP -> rejected
        DeviceInfo(did="102", model="lemesh.switch.sw0a02", ip="36.249.160.23", token=FAKE_TOKEN,
                   urn="urn:miot-spec-v2:device:switch:0000A003:lemesh-sw0a02:1:0000C808"),
        # 2-way stale DHCP IP collision (no router/gateway) -> both kept for hello disambiguation
        DeviceInfo(did="103", model="dreame.vacuum.mc1808", ip="10.0.0.57", token=FAKE_TOKEN),
        DeviceInfo(did="104", model="hfjh.fishbowl.m100", ip="10.0.0.57", token=FAKE_TOKEN),
        # Gateway + child sharing gateway IP -> only gateway kept
        DeviceInfo(did="105", model="lumi.gateway.mgl03", ip="10.0.0.203", token=FAKE_TOKEN),
        DeviceInfo(did="106", model="lumi.sensor.v1", ip="10.0.0.203", token=FAKE_TOKEN),
        # Router + co-IP child excluded; Roborock S5 legacy vacuum included via native driver
        DeviceInfo(did="107", model="xiaomi.router.rd08", ip="10.0.0.202", token=FAKE_TOKEN),
        DeviceInfo(did="108", model="lumi.sensor.v2", ip="10.0.0.202", token=FAKE_TOKEN),
        DeviceInfo(did="109", model="roborock.vacuum.s5", ip="10.0.0.58", token=FAKE_TOKEN),
    ]
    cands = {d.did for d in _miio_lan_candidates(devs)}
    assert cands == {"101", "103", "104", "105", "109"}

    # Non-Roborock without_props legacy models are still excluded
    import unihome.core.customizes.miio2miot as m2m

    orig_legacy = m2m.is_unsupported_legacy
    monkeypatch.setattr(m2m, "is_unsupported_legacy", lambda model: model == "acme.legacy.v1" or orig_legacy(model))
    devs_with_legacy = [*devs, DeviceInfo(did="110", model="acme.legacy.v1", ip="10.0.0.59", token=FAKE_TOKEN)]
    assert "110" not in {d.did for d in _miio_lan_candidates(devs_with_legacy)}

    # apply_account uses the same filter before adding to running MiioLanTransport
    added_calls: list[str] = []

    class _FakeMiio:
        kind = TransportKind.MIIO_LAN

        def add_device(self, d):
            added_calls.append(d.did)
            return True

    stack = await build_stack({}, EventBus(), Providers(tokens=Tokens(devs), probe=closed_probe))
    stack.transports = [_FakeMiio()]
    await stack.apply_account(None)
    assert set(added_calls) == {"101", "103", "104", "105", "109"}
