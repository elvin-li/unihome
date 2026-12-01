"""R1 I1: every transport package exposes create_transport(kind, bus, options, providers)."""
import importlib

import pytest

from unihome.core.bus import EventBus
from unihome.core.types import DeviceInfo, TransportKind
from unihome.stack import TRANSPORT_MODULES, BuildContext, Providers, SourceUnavailable, default_factory
from unihome.transports.base import Transport


class Tokens:
    def __init__(self, session=None, devices=()):
        self._s, self._d = session, list(devices)

    def devices(self):
        return self._d

    def cloud(self):
        return self._s


def ctx(kind, options=None, providers=None, devices=()):
    return BuildContext(kind, EventBus(), dict(options or {}), providers or Providers(), list(devices))


@pytest.mark.parametrize("kind", [k for k in TransportKind if k is not TransportKind.BLE])
def test_every_package_has_create_transport(kind):
    mod = importlib.import_module(TRANSPORT_MODULES[kind])
    assert callable(mod.create_transport)
    assert "create_transport" in mod.__all__


def test_xiaomihub_is_link_first():
    from unihome.transports.xiaomihub.link import LinkedXiaomiHubTransport
    t = default_factory(ctx(TransportKind.XIAOMIHUB, {"host": "127.0.0.1", "port": 1883}))
    assert isinstance(t, LinkedXiaomiHubTransport) and isinstance(t, Transport)
    assert t.link_cfg.enabled is True
    t2 = default_factory(ctx(TransportKind.XIAOMIHUB, {"link": False, "link_tcp_port": 18090}))
    assert t2.link_cfg.enabled is False and t2.link_cfg.tcp_port == 18090


def test_central_without_cert_provider_waits():
    from unihome.transports.central_mips import CertSlot
    t = default_factory(ctx(TransportKind.CENTRAL_MIPS, {}))
    assert t.kind is TransportKind.CENTRAL_MIPS and isinstance(t.cert_provider, CertSlot)


def test_cloud_http_and_mqtt():
    import types
    api, oauth = object(), types.SimpleNamespace(endpoints=types.SimpleNamespace(mqtt_tls=False, mqtt_host="h", mqtt_port=1))
    t = default_factory(ctx(TransportKind.CLOUD_HTTP, {}, Providers(tokens=Tokens({"api": api}))))
    assert t.kind is TransportKind.CLOUD_HTTP
    with pytest.raises(SourceUnavailable, match="OAuth"):
        default_factory(ctx(TransportKind.CLOUD_MQTT, {"session": {"api": api}}))
    with pytest.raises(SourceUnavailable):
        default_factory(ctx(TransportKind.CLOUD_HTTP, {}))
    t2 = default_factory(ctx(TransportKind.CLOUD_MQTT, {"session": {"api": api, "oauth": oauth}}))
    assert t2.kind is TransportKind.CLOUD_MQTT


def test_gateway_root_one_per_gateway_and_cache_ttl():
    t = default_factory(ctx(TransportKind.GATEWAY_ROOT,
                            {"cache_ttl": 0, "gateways": [{"host": "192.0.2.9", "port": 1884}]}))
    assert t.kind is TransportKind.GATEWAY_ROOT
    assert (t.config.host, t.config.port, t.config.cache_ttl) == ("192.0.2.9", 1884, 0)
    with pytest.raises(SourceUnavailable):
        default_factory(ctx(TransportKind.GATEWAY_ROOT, {}))


def test_miio_devices_from_context_or_provider():
    d = DeviceInfo(did="1", model="m", ip="192.0.2.3", token="00" * 16)
    t = default_factory(ctx(TransportKind.MIIO_LAN, {"timeout": 1.0}, devices=[d]))
    assert t.kind is TransportKind.MIIO_LAN and [d.did for d in t._configured] == ["1"]
    mod = importlib.import_module("unihome.transports.miio_lan")
    t2 = mod.create_transport(TransportKind.MIIO_LAN, EventBus(), {}, Providers(tokens=Tokens(devices=[d])))
    assert [d.did for d in t2._configured] == ["1"]


def test_wrong_kind_is_refused():
    mod = importlib.import_module("unihome.transports.miio_lan")
    with pytest.raises(ValueError):
        mod.create_transport(TransportKind.CLOUD_HTTP, EventBus(), {}, None)
