"""options["platforms"] (Aqara) -> transports in the stack; Providers Aqara hooks."""
from unihome.core.bus import EventBus
from unihome.core.types import TransportKind
from unihome.stack import Providers, StackParts, build_stack


async def closed(host, port, timeout):
    return False


def prov(**kw):
    return Providers(probe=closed, socket_present=lambda p: False, **kw)


def test_aqara_hooks():
    p = Providers(aqara_lan_passwords={"192.0.2.6": "fake-pass"}, aqara_cloud_api=lambda: "API")
    assert p.aqara_lan_password("192.0.2.6") == "fake-pass"
    assert p.aqara_lan_password("192.0.2.7") is None
    assert p.aqara_cloud() == "API"
    assert Providers(aqara_lan_passwords=lambda h: h.upper()).aqara_lan_password("x") == "X"
    assert Providers().aqara_lan_password("x") is None and Providers().aqara_cloud() is None


async def test_aqara_platform_transports_join_the_router():
    api = object()
    opts = {"platforms": {"aqara": {"transports": {
        "rooted": [{"host": "192.0.2.5", "priority": 3}],
        "lan": {"host": "192.0.2.6"},
        "cloud": {},
    }}}}
    st = await build_stack(opts, EventBus(), prov(aqara_lan_passwords={"192.0.2.6": "fake-pass"},
                                                  aqara_cloud_api=api),
                           parts=StackParts(ble_factory=lambda *a: None))
    rows = {(r["platform"], r["transport"]): r for r in st.platforms}
    assert set(rows) == {("aqara", "rooted"), ("aqara", "lan"), ("aqara", "cloud")}
    assert rows[("aqara", "rooted")]["priority"] == 3
    by_kind = {t.kind: t for t in st.router.transports}
    assert by_kind[TransportKind.GATEWAY_ROOT].config.host == "192.0.2.5"
    assert st.router._priority(by_kind[TransportKind.GATEWAY_ROOT]) == 3
    lan = by_kind[TransportKind.MIIO_LAN]
    assert lan.config.password == "fake-pass"
    assert "fake-pass" not in repr(st.snapshot())
    assert st.snapshot()["platforms"]


async def test_bad_platform_is_a_warning():
    st = await build_stack({"platforms": {"nope": {}}}, EventBus(), prov(),
                           parts=StackParts(ble_factory=lambda *a: None))
    assert any("nope" in w for w in st.warnings)
