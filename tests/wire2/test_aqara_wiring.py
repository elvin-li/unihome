"""Aqara hubs reach build_stack from the entry options; HA zeroconf adds detected hubs."""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from homeassistant.config_entries import ConfigEntry

from custom_components.unihome.ecosystems import aqara as A
from custom_components.unihome.core import settings as S
from custom_components.unihome.config_flow import UniHomeConfigFlow
from custom_components.unihome.const import SECRET_SETTING_KEYS
from custom_components.unihome.core.stack_adapter import make_providers, to_stack_options
from unihome.core.types import DeviceInfo, TransportKind
from unihome.platforms import PlatformRegistry
from unihome.platforms.base import DeviceCatalog, Platform, TransportSpec

from ..ha.conftest import DOMAIN, FakeTransport, Harness, light_info

FAKE_KEY = "fake-lan-key-0001"
E1 = "lumi.gateway.aqcn02"        # catalog: rooted + cloud
HK = "lumi.gateway.aqhm01"        # catalog: lan + cloud


# ------------------------------------------------------------------ options -> platforms

def test_nothing_known_builds_no_platform():
    assert to_stack_options({})["platforms"] == {}
    assert A.platform_options({"aqara": {"enabled": None}}) == {}


def test_forced_on_without_hubs_enables_an_empty_platform():
    assert A.platform_options({"aqara": {"enabled": True}}) == {
        "aqara": {"enabled": True, "transports": {}}}


def test_manual_host_without_model_is_a_lan_hub():
    got = to_stack_options({"aqara": {"hosts": ["192.0.2.31"]}})["platforms"]
    assert got == {"aqara": {"enabled": True,
                             "transports": {"lan": [{"host": "192.0.2.31", "model": ""}]}}}


def test_detected_hubs_build_only_paths_they_offer():
    opts = {"aqara_hubs": [
        {"host": "192.0.2.40", "model": HK, "transports": ["lan", "cloud"]},
        {"host": "192.0.2.41", "model": E1},                        # rooted capable, not rooted
        {"host": "192.0.2.42", "model": E1, "did": "lumi.1", "rooted": True},
        {"host": "192.0.2.43", "model": "", "transports": ["cloud"]},
        {"model": HK}, "junk",
    ]}
    tr = A.platform_options(opts)["aqara"]["transports"]
    assert tr["lan"] == [{"host": "192.0.2.40", "model": HK}]
    assert tr["rooted"] == [{"host": "192.0.2.42", "model": E1, "did": "lumi.1"}]
    rows = {r["host"]: r for r in A.hub_rows(opts, [{"platform": "aqara", "host": "192.0.2.40"}])}
    assert rows["192.0.2.40"]["running"] is True and rows["192.0.2.40"]["paths"] == ["lan"]
    assert rows["192.0.2.41"]["needs"] == "root" and rows["192.0.2.41"]["running"] is False
    assert rows["192.0.2.43"]["needs"] == "cloud" and rows["192.0.2.43"]["source"] == "zeroconf"
    assert rows["192.0.2.42"]["paths"] == ["rooted"]


def test_manual_host_matching_a_detected_hub_keeps_its_model():
    opts = {"aqara": {"hosts": ["192.0.2.40"]},
            "aqara_hubs": [{"host": "192.0.2.40", "model": E1, "name": "E1", "source": "zeroconf:x"}]}
    (row,) = A.known_hubs(opts)
    assert row["manual"] and row["model"] == E1 and row["paths"] == []
    assert A.hub_rows(opts, [])[0]["source"] == "manual"


def test_disabled_or_raw_options_win():
    hubs = {"aqara": {"hosts": ["192.0.2.31"]}}
    assert A.platform_options({**hubs, "aqara": {"enabled": False, "hosts": ["192.0.2.31"]}}) == {}
    raw = {"aqara": {"transports": {"lan": {"host": "192.0.2.9"}}}, "acme": {"enabled": True}}
    assert A.platform_options({**hubs, "platforms": raw}) == raw
    plug = A.platform_options({**hubs, "platforms": {"acme": {"enabled": True}}})
    assert set(plug) == {"acme", "aqara"}
    assert A.platform_options({"aqara": "bad", "platforms": "bad"}) == {}


def test_lan_password_goes_to_providers_not_to_options():
    opts = {"aqara": {"hosts": ["192.0.2.31"], "lan_password": FAKE_KEY}}
    assert FAKE_KEY not in str(to_stack_options(opts))
    prov = make_providers(account=None, options=opts, spec_loader=None)
    assert prov.aqara_lan_password("192.0.2.31") == FAKE_KEY
    assert make_providers(account=None, options={}, spec_loader=None).aqara_lan_password("x") is None


# ------------------------------------------------------------------ panel settings

def test_settings_roundtrip_hosts_tristate_and_masked_key():
    out = S.apply_flat({"aqara_enabled": "on", "aqara_hosts": "192.0.2.31, hub.lan 192.0.2.31",
                        "aqara_lan_password": FAKE_KEY}, {})
    assert out["aqara"] == {"enabled": True, "hosts": ["192.0.2.31", "hub.lan"], "lan_password": FAKE_KEY}
    flat = S.flat_options(out)
    assert flat["aqara_enabled"] == "on" and flat["aqara_hosts"] == "192.0.2.31, hub.lan"
    assert flat["aqara_lan_password"] == "***" and FAKE_KEY not in str(flat)
    kept = S.apply_flat({"aqara_lan_password": "***", "aqara_hosts": ["192.0.2.32"]}, out)
    assert kept["aqara"]["lan_password"] == FAKE_KEY and kept["aqara"]["hosts"] == ["192.0.2.32"]
    cleared = S.apply_flat({"aqara_lan_password": "", "aqara_hosts": None}, kept)
    assert cleared["aqara"]["lan_password"] == "" and cleared["aqara"]["hosts"] == []
    assert S.flat_options(cleared)["aqara_lan_password"] == ""
    assert "aqara_lan_password" in SECRET_SETTING_KEYS
    f = next(f for f in S.SCHEMA if f["key"] == "aqara_lan_password")
    assert f["secret"] is True and f["section"] == "hubs"


@pytest.mark.parametrize("bad", [
    {"aqara_enabled": "maybe"}, {"aqara_hosts": "ok.lan, bad host;rm"}, {"aqara_hosts": 5},
    {"aqara_hosts": [1]}, {"aqara_hosts": ",".join(f"192.0.2.{i}" for i in range(17))},
    {"aqara_lan_password": 12}, {"aqara_lan_password": "x" * 65},
])
def test_bad_aqara_settings_are_rejected(bad):
    with pytest.raises(S.SettingsError):
        S.apply_flat(bad, {})


# ------------------------------------------------------------------ zeroconf (browse only)

@dataclass
class Zc:
    host: str
    port: int
    type: str = "_aqara._tcp.local."
    name: str = "Aqara Hub E1._aqara._tcp.local."
    properties: dict = field(default_factory=lambda: {"model": E1, "did": "lumi.abc"})


def flow(hass) -> UniHomeConfigFlow:
    f = UniHomeConfigFlow()
    f.hass, f.context = hass, {}
    return f


def test_hub_from_zeroconf_parses_and_filters():
    hub = A.hub_from_zeroconf("_aqara-setup._tcp.local.", "x", "192.0.2.50", 0, {"md": HK, "n": None})
    assert hub["model"] == HK and hub["port"] is None and hub["transports"] == ["lan", "cloud"]
    assert A.hub_from_zeroconf("_hap._tcp.local.", "x", "192.0.2.50", 1, {}) is None
    assert A.hub_from_zeroconf("_aqara._tcp.local.", "x", "", 1, {}) is None
    assert A.hub_from_zeroconf("_aqara._tcp.local.", "x", "192.0.2.5", 1, None)["transports"] == ["cloud"]


def test_merge_hub_updates_by_did_or_host_and_caps():
    a = {"host": "192.0.2.1", "did": "lumi.1", "model": E1}
    assert A.merge_hub([], a) == [a]
    assert A.merge_hub([a], dict(a)) is None
    moved = A.merge_hub([a], {"host": "192.0.2.9", "did": "lumi.1", "model": ""})
    assert moved == [{"host": "192.0.2.9", "did": "lumi.1", "model": E1}]
    full = [{"host": f"192.0.2.{i}"} for i in range(A.MAX_HUBS)]
    assert A.merge_hub(full, {"host": "192.0.2.200"}) is None


async def test_zeroconf_adds_aqara_hub_to_existing_entry(hass):
    entry = ConfigEntry(DOMAIN, data={"mode": "local"}, unique_id=DOMAIN)
    hass.config_entries.entries[entry.entry_id] = entry
    res = await flow(hass).async_step_zeroconf(Zc("192.0.2.60", 443))
    assert res["reason"] == "already_configured"
    (hub,) = entry.options["aqara_hubs"]
    assert hub["host"] == "192.0.2.60" and hub["model"] == E1 and hub["did"] == "lumi.abc"
    assert hub["name"] == "Aqara Hub E1" and hub["source"] == "zeroconf:_aqara._tcp.local."
    before = dict(entry.options)
    await flow(hass).async_step_zeroconf(Zc("192.0.2.60", 443))       # same: no update
    assert entry.options == before
    await flow(hass).async_step_zeroconf(Zc("192.0.2.61", 443))       # same did, new IP
    assert [h["host"] for h in entry.options["aqara_hubs"]] == ["192.0.2.61"]
    assert "central_hosts" not in entry.options


async def test_zeroconf_aqara_on_new_install_and_without_host(hass):
    f = flow(hass)
    res = await f.async_step_zeroconf(Zc("192.0.2.60", 443))
    assert res["type"] == "form" and f.context["title_placeholders"] == {"name": "Aqara Hub E1"}
    res = await f.async_step_user({"mode": "local"})
    assert res["options"]["aqara_hubs"][0]["host"] == "192.0.2.60"
    assert (await flow(hass).async_step_zeroconf(Zc("", 0)))["reason"] == "no_host"


# ------------------------------------------------------------------ through HA

class FakeAqara(Platform):
    name = "aqara"
    title = "Aqara (fake)"

    def __init__(self) -> None:
        self.built: list[tuple[dict, str | None]] = []

    def transports(self):
        return [TransportSpec("lan", TransportKind.MIIO_LAN, self._make, requires=("host",), priority=45)]

    def catalog(self) -> DeviceCatalog:
        return DeviceCatalog()

    def _make(self, bus, options, providers):
        self.built.append((dict(options), providers.aqara_lan_password(options["host"])))
        return FakeTransport(bus, TransportKind.MIIO_LAN, [
            DeviceInfo(did="lumi.158d0001", model="fake.plug.v1", name="Aqara plug", protocol="zigbee")])


class AqaraHarness(Harness):
    def __init__(self, hass, spec_loader) -> None:
        super().__init__(hass, spec_loader)
        self.aqara = FakeAqara()

    def install(self) -> None:
        super().install()
        reg = PlatformRegistry()
        reg.register(self.aqara)
        self.hass.data[DOMAIN]["stack_parts"].platform_registry = reg


async def test_panel_settings_set_up_an_aqara_hub_end_to_end(hass, spec_loader, ws):
    h = AqaraHarness(hass, spec_loader)
    h.add(TransportKind.XIAOMIHUB, [light_info()])
    h.probe_open.add(("127.0.0.1", 1883))
    entry = await h.setup()
    assert h.aqara.built == [] and entry.runtime_data.hub.device("lumi.158d0001") is None
    await ws("unihome/settings_set", options={"aqara_hosts": "192.0.2.31", "aqara_lan_password": FAKE_KEY})
    await hass.async_block_till_done()
    assert h.aqara.built == [({"host": "192.0.2.31", "model": ""}, FAKE_KEY)]
    rt = entry.runtime_data
    assert rt.hub.device("lumi.158d0001") is not None
    assert rt.stack.platforms[0]["host"] == "192.0.2.31"
    _, _, st = await ws("unihome/status")
    assert st["hubs"]["aqara"] == [{"host": "192.0.2.31", "name": "", "model": "", "source": "manual",
                                    "paths": ["lan"], "running": True, "needs": ""}]
    assert FAKE_KEY not in str(st)
    # a hub HA's zeroconf browser finds later is added by the reload
    await flow(hass).async_step_zeroconf(Zc("192.0.2.70", 443, properties={"model": HK}))
    await hass.async_block_till_done()
    assert [b[0]["host"] for b in h.aqara.built[1:]] == ["192.0.2.70", "192.0.2.31"]
