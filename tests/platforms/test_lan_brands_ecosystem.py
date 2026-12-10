"""Tests for multi-brand LAN direct ecosystem wiring, discovery, HA import, and redaction."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.unihome.core.device_notices import _ECOSYSTEM_PREFIXES, _is_ecosystem_transport
from custom_components.unihome.ecosystems import aqara as aqara_mod
from custom_components.unihome.ecosystems.lan_brands import (
    _upsert_brand_device,
    async_discover_aqara_whois,
    async_handle_lan_brands_action,
    async_scan_lan_brands,
    extract_ha_brand_hints,
    redact_lan_brand_options,
    sanitize_stored_lan_brands,
)
from custom_components.unihome.runtime import manufacturer


def _fake_entry(options: dict | None = None, *, domain: str = "unihome", data: dict | None = None, entry_id: str = "e1", title: str = "Entry"):
    return SimpleNamespace(entry_id=entry_id, domain=domain, title=title, data=data or {}, options=options or {}, source="user")


def _fake_hass(entries_by_domain: dict[str, list] | None = None):
    store = entries_by_domain or {}

    class _CfgEntries:
        def async_entries(self, domain=None):
            if domain is None:
                return [e for lst in store.values() for e in lst]
            return list(store.get(domain, ()))

        def async_update_entry(self, entry, *, options=None):
            if options is not None:
                entry.options = options

    return SimpleNamespace(config_entries=_CfgEntries())


def test_platform_options_empty_and_multi_brand():
    assert aqara_mod.platform_options({}) == {}

    opts = {
        "gree": {"enabled": True, "devices": [{"host": "10.0.0.10", "mac": "aabbccddeeff", "key": "secretkey"}]},
        "midea": {"enabled": True, "devices": [{"host": "10.0.0.11", "port": 6444, "version": 2}]},
        "daikin": {"enabled": True, "devices": [{"host": "10.0.0.12"}]},
        "broadlink": {"enabled": True, "devices": [{"host": "10.0.0.13", "devtype": 0x4E2A}]},
        "tuya": {
            "enabled": True,
            "devices": [{"host": "10.0.0.14", "device_id": "bf12345", "local_key": "0123456789abcdef"}],
        },
    }
    res = aqara_mod.platform_options(opts)
    for brand in ("gree", "midea", "daikin", "broadlink", "tuya"):
        assert brand in res
        assert res[brand]["enabled"] is True
        assert len(res[brand]["transports"]["lan"]) == 1


@pytest.mark.asyncio
async def test_aqara_udp_whois_discovery():
    sent_payloads: list[tuple[bytes, tuple[str, int]]] = []

    class _FakeTransport:
        def sendto(self, data, addr):
            sent_payloads.append((data, addr))

        def close(self):
            pass

    async def _fake_endpoint(proto_factory, **_kw):
        proto = proto_factory()
        proto.datagram_received(
            json.dumps({
                "cmd": "iam",
                "ip": "10.0.0.50",
                "port": "9898",
                "sid": "158d00012345",
                "model": "lumi.gateway.mgl03",
                "proto_version": "1.1.2",
            }).encode("utf-8"),
            ("10.0.0.50", 4321),
        )
        return _FakeTransport(), proto

    res = await async_discover_aqara_whois(timeout=0.05, create_datagram_endpoint=_fake_endpoint)
    assert any(addr == ("224.0.0.50", 4321) and data == b'{"cmd":"whois"}' for data, addr in sent_payloads)
    assert len(res) == 1
    assert res[0]["brand"] == "aqara"
    assert res[0]["host"] == "10.0.0.50"
    assert res[0]["device_id"] == "158d00012345"
    assert res[0]["model"] == "lumi.gateway.mgl03"


@pytest.mark.asyncio
async def test_scan_lan_brands_concurrent_tolerance_and_hints():
    ha_entries = {
        "localtuya": [
            _fake_entry(
                domain="localtuya",
                title="LocalTuya",
                data={
                    "devices": {
                        "dev1": {
                            "host": "10.0.0.40",
                            "device_id": "dev1",
                            "local_key": "supersecretkey16",
                            "protocol_version": "3.3",
                            "friendly_name": "Living Lamp",
                        }
                    }
                },
            )
        ],
        "midea_ac_lan": [
            _fake_entry(
                domain="midea_ac_lan",
                title="Master AC",
                data={"host": "10.0.0.21", "device_id": "123456", "token": "tok_abc", "key": "key_xyz", "protocol": 3},
            )
        ],
    }
    hass = _fake_hass(ha_entries)

    hints = extract_ha_brand_hints(hass)
    assert len(hints) == 2
    for h in hints:
        assert "local_key" not in h
        assert "token" not in h
        assert "key" not in h
        assert h["has_credentials"] is True

    async def _fail_daikin():
        raise OSError("socket unavailable")

    discoverers = {
        "gree": AsyncMock(return_value=[SimpleNamespace(host="10.0.0.10", port=7000, mac="aabbccddeeff", name="Gree Duct", model="gree", mid="10001", cipher_version=2, sub_cnt=0)]),
        "midea": AsyncMock(return_value=[{"host": "10.0.0.21", "port": 6444, "device_id": "123456", "version": 3, "device_type": 0xAC}]),
        "daikin": _fail_daikin,
        "broadlink": AsyncMock(return_value=[SimpleNamespace(host="10.0.0.30", port=80, mac="112233445566", name="AUX AC", model="AUX", devtype=0x4E2A)]),
        "tuya": AsyncMock(return_value=[SimpleNamespace(host="10.0.0.40", port=6668, gw_id="dev1", version="3.3", product_key="pk1", name="Plug")]),
        "aqara": AsyncMock(return_value=[]),
    }

    scan = await async_scan_lan_brands(
        hass,
        {"gree": {"enabled": True, "devices": [{"host": "10.0.0.10", "mac": "aa:bb:cc:dd:ee:ff"}]}},
        discoverers=discoverers,
    )
    assert "daikin" in scan["errors"]
    by_brand = {d["brand"]: d for d in scan["discovered"]}
    assert by_brand["gree"]["configured"] is True
    assert by_brand["gree"]["ready_zero_key"] is True
    assert by_brand["broadlink"]["ready_zero_key"] is True
    assert by_brand["midea"]["ready_zero_key"] is False
    assert by_brand["midea"]["ha_has_credentials"] is True
    assert by_brand["tuya"]["ready_zero_key"] is False
    assert by_brand["tuya"]["ha_has_credentials"] is True


@pytest.mark.asyncio
async def test_handle_lan_brands_actions_crud_connect_import_and_probe():
    ha_entries = {
        "localtuya": [
            _fake_entry(
                domain="localtuya",
                data={"devices": {"ty1": {"host": "10.0.0.40", "device_id": "ty1", "local_key": "0123456789abcdef"}}},
            )
        ]
    }
    hass = _fake_hass(ha_entries)
    entry = _fake_entry(options={})
    rt = SimpleNamespace(entry=entry, options=entry.options, stack=SimpleNamespace(transports=[]))

    # save tuya device and ensure secret is never echoed
    res_save = await async_handle_lan_brands_action(
        hass,
        entry,
        rt,
        "save",
        {"config": {"brand": "tuya", "host": "10.0.0.41", "device_id": "ty2", "local_key": "secret_key_val"}},
    )
    assert res_save["ok"] is True
    tuya_devs = res_save["lan_brands"]["brands"]["tuya"]["devices"]
    assert len(tuya_devs) == 1
    assert "local_key" not in tuya_devs[0]
    assert tuya_devs[0]["has_local_key"] is True

    # update with MASK preserves existing local_key
    await async_handle_lan_brands_action(
        hass,
        entry,
        rt,
        "update",
        {"config": {"brand": "tuya", "host": "10.0.0.41", "device_id": "ty2", "local_key": "***", "name": "Renamed"}},
    )
    assert entry.options["tuya"]["devices"][0]["local_key"] == "secret_key_val"
    assert entry.options["tuya"]["devices"][0]["name"] == "Renamed"

    # import_ha imports ty1 from localtuya without exposing secret
    res_imp = await async_handle_lan_brands_action(hass, entry, rt, "import_ha", {})
    assert res_imp["imported"] == 1
    assert len(entry.options["tuya"]["devices"]) == 2
    assert all("local_key" not in d for d in res_imp["lan_brands"]["brands"]["tuya"]["devices"])

    # connect_ready auto-adds zero-key gree device
    mock_scan = {
        "discovered": [
            {"brand": "gree", "host": "10.0.0.10", "port": 7000, "mac": "aa:bb:cc:dd:ee:ff", "name": "Gree VRF", "ready_zero_key": True, "configured": False},
            {"brand": "tuya", "host": "10.0.0.99", "port": 6668, "device_id": "ty99", "ready_zero_key": False, "configured": False},
        ],
        "ha_hints": [],
        "errors": {},
        "elapsed_ms": 5.0,
    }
    with patch("custom_components.unihome.ecosystems.lan_brands.async_scan_lan_brands", AsyncMock(return_value=mock_scan)):
        res_conn = await async_handle_lan_brands_action(hass, entry, rt, "connect_ready", {})
    assert res_conn["added"] == 1
    assert entry.options["gree"]["enabled"] is True
    assert entry.options["gree"]["devices"][0]["host"] == "10.0.0.10"
    assert len(entry.options["tuya"]["devices"]) == 2

    # probe fills stored secret for tuya
    probe_mock = AsyncMock(return_value={"reachable": True, "dps": {"1": True}, "local_key": "should_strip"})
    with patch("unihome.platforms.tuya.probe_tuya_lan", probe_mock):
        res_probe = await async_handle_lan_brands_action(
            hass, entry, rt, "probe", {"brand": "tuya", "config": {"host": "10.0.0.41", "device_id": "ty2"}}
        )
    assert res_probe["ok"] is True
    assert probe_mock.await_args.kwargs["local_key"] == "secret_key_val"
    assert "local_key" not in res_probe["probe"]

    # toggle + delete
    res_tog = await async_handle_lan_brands_action(hass, entry, rt, "toggle", {"brand": "gree", "enabled": False})
    assert res_tog["lan_brands"]["brands"]["gree"]["enabled"] is False
    res_del = await async_handle_lan_brands_action(hass, entry, rt, "delete", {"brand": "gree", "config": {"host": "10.0.0.10"}})
    assert res_del["lan_brands"]["brands"]["gree"]["devices"] == []


def test_redaction_manufacturer_and_device_notices():
    red = redact_lan_brand_options("midea", {"enabled": True, "devices": [{"host": "10.0.0.2", "token": "t", "key": "k"}]})
    assert "token" not in red["devices"][0]
    assert "key" not in red["devices"][0]
    assert red["devices"][0]["has_token"] is True
    assert red["devices"][0]["has_key"] is True

    assert manufacturer("gree.ac.wifi") == "Gree"
    assert manufacturer("midea.ac.vrf") == "Midea"
    assert manufacturer("daikin.ac.http") == "Daikin"
    assert manufacturer("broadlink.aux.ac") == "Broadlink"
    assert manufacturer("tuya.switch.lan") == "Tuya"
    assert manufacturer("haier.ac.lan") == "Haier"

    for pfx in ("gree:", "midea:", "daikin:", "broadlink:", "tuya:"):
        assert pfx in _ECOSYSTEM_PREFIXES

    for cls_name in ("GreeTransport", "MideaTransport", "DaikinTransport", "BroadlinkTransport", "TuyaTransport"):
        obj = type(cls_name, (), {})()
        assert _is_ecosystem_transport(obj) is True

    _ = MagicMock()


@pytest.mark.asyncio
async def test_hc_oauth_start_and_import_profile_formats():
    import base64
    from types import SimpleNamespace

    hass = SimpleNamespace(
        config=SimpleNamespace(language="zh-Hans"),
        config_entries=SimpleNamespace(
            async_entries=lambda _dom=None: [],
            async_update_entry=lambda e, options=None: e.options.update(options or {}),
        ),
    )
    entry = SimpleNamespace(options={})
    rt = SimpleNamespace(options=entry.options)

    res_oauth = await async_handle_lan_brands_action(
        hass, entry, rt, "hc_oauth_start", {"config": {"region": "cn"}}
    )
    assert res_oauth["ok"] is True
    assert res_oauth["authorize_url"] == res_oauth["url"]
    assert res_oauth["url"].startswith("https://api.home-connect.cn/security/oauth/authorize?")

    raw_profile = json.dumps({
        "haId": "BOSCH-SJS4HMB99C-112233",
        "key": "00112233445566778899aabbccddeeff",
        "brand": "Bosch",
        "type": "Dishwasher",
        "vib": "SJS4HMB99C",
    })
    with patch("custom_components.unihome.ecosystems.lan_brands._attach_hc_lan_hosts", AsyncMock(return_value=[])):
        res_json = await async_handle_lan_brands_action(
            hass, entry, rt, "hc_import_profile", {"config": {"content": raw_profile}}
        )
        res_b64 = await async_handle_lan_brands_action(
            hass,
            entry,
            rt,
            "hc_import_profile",
            {"config": {"content_b64": base64.b64encode(raw_profile.encode("utf-8")).decode("ascii"), "filename": "p.json"}},
        )
    assert res_json["ok"] is True and res_json["imported"] == 1
    assert res_b64["ok"] is True and res_b64["imported"] == 1


def test_build_lan_brands_summary_filters_configured_and_aqara_hubs():
    from custom_components.unihome.ecosystems.lan_brands import build_lan_brands_summary

    hass = _fake_hass({
        "aqara_gateway": [
            SimpleNamespace(
                entry_id="aq1",
                domain="aqara_gateway",
                title="Camera-Hub-G2H-F30A",
                unique_id="54ef44112233",
                data={"host": "192.0.2.11", "model": "lumi.camera.gwagl02"},
                options={},
                source="user",
            ),
        ],
        "gree": [
            SimpleNamespace(
                entry_id="g1",
                domain="gree",
                title="Living AC",
                unique_id="aabbccddeeff",
                data={"host": "192.0.2.21"},
                options={},
                source="user",
            ),
            SimpleNamespace(
                entry_id="g2",
                domain="gree",
                title="Guest AC",
                unique_id="112233445566",
                data={"host": "192.0.2.22"},
                options={},
                source="user",
            ),
        ],
    })
    opts = {
        "gree": {"enabled": True, "devices": [{"host": "192.0.2.21", "mac": "aa:bb:cc:dd:ee:ff"}]},
    }
    rt = SimpleNamespace(
        _lan_scan_cache=[
            {"brand": "gree", "host": "192.0.2.21", "port": 7000, "mac": "aa:bb:cc:dd:ee:ff", "name": "Living AC"},
            {"brand": "gree", "host": "192.0.2.22", "port": 7000, "mac": "11:22:33:44:55:66", "name": "Guest AC"},
            {"brand": "aqara", "host": "192.0.2.11", "port": 9898, "mac": "54:ef:44:11:22:33", "name": "G2H"},
        ],
        excluded=set(),
        hub=SimpleNamespace(devices={}),
    )

    summary = build_lan_brands_summary(hass, opts, rt)
    # Already-configured gree (192.0.2.21) and non-lan_brands aqara G2H are filtered from summary lists.
    assert [d["host"] for d in summary["discovered"]] == ["192.0.2.22"]
    assert [h["host"] for h in summary["ha_hints"]] == ["192.0.2.22"]
    assert next(h for h in extract_ha_brand_hints(hass) if h["brand"] == "aqara")["mac"] == "54:ef:44:11:22:33"


def test_homeconnect_oauth_merges_into_existing_ip_record_and_sanitizes_duplicates():
    opts = {
        "homeconnect": {
            "enabled": True,
            "devices": [
                {
                    "host": "192.0.2.244",
                    "port": 443,
                    "device_id": "294050535841001629",
                    "mac": "c8:d7:78:ec:81:ef",
                    "psk": "dGVzdHBzaw==",
                    "key": "dGVzdHBzaw==",
                    "tls": True,
                }
            ],
        }
    }
    added, saved = _upsert_brand_device(
        opts,
        "homeconnect",
        {
            "host": "bosch-dishwasher-294050535841001629.local",
            "port": 443,
            "ha_id": "294050535841001629",
            "device_id": "294050535841001629",
            "mac": "c8:d7:78:ec:81:ef",
            "psk": "bmV3cHNr",
            "vib": "SJS4HMB99C",
            "appliance_type": "Dishwasher",
            "brand_name": "Bosch",
            "tls": True,
        },
    )
    assert added is False
    assert len(opts["homeconnect"]["devices"]) == 1
    assert saved["host"] == "192.0.2.244"
    assert saved["vib"] == "SJS4HMB99C"
    assert saved["psk"] == "bmV3cHNr"

    entry = _fake_entry(
        options={
            "homeconnect": {
                "enabled": True,
                "devices": [
                    {
                        "host": "192.0.2.244",
                        "port": 443,
                        "device_id": "294050535841001629",
                        "mac": "c8:d7:78:ec:81:ef",
                        "psk": "dGVzdHBzaw==",
                        "key": "dGVzdHBzaw==",
                        "tls": True,
                    },
                    {
                        "host": "bosch-dishwasher-294050535841001629.local",
                        "port": 443,
                        "ha_id": "294050535841001629",
                        "device_id": "294050535841001629",
                        "mac": "c8:d7:78:ec:81:ef",
                        "psk": "bmV3cHNr",
                        "vib": "SJS4HMB99C",
                        "appliance_type": "Dishwasher",
                        "brand_name": "Bosch",
                        "tls": True,
                    },
                ],
            }
        }
    )
    hass = _fake_hass()
    assert sanitize_stored_lan_brands(hass, entry) is True
    deduped = entry.options["homeconnect"]["devices"]
    assert len(deduped) == 1
    assert deduped[0]["host"] == "192.0.2.244"
    assert deduped[0]["vib"] == "SJS4HMB99C"
    assert deduped[0]["psk"] == "bmV3cHNr"
