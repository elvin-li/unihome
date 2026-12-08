"""End-to-end integration tests for the 14 built-in LAN brands and Ecosystems UI."""
from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.unihome.ecosystems.aqara import platform_options
from custom_components.unihome.ecosystems.lan_brands import (
    ALL_ECOSYSTEM_BRANDS,
    LAN_BRANDS,
    async_handle_lan_brands_action,
    async_scan_lan_brands,
    extract_ha_brand_hints,
)
from unihome.platforms.hue import HueDiscoveryInfo
from unihome.platforms.registry import default_registry
from unihome.platforms.shelly import ShellyDiscoveryInfo
from unihome.platforms.tplink import TpLinkDiscoveryInfo
from unihome.platforms.wiz import WizDiscoveryInfo
from unihome.platforms.yeelight import YeelightDiscoveryInfo

_ROOT = Path(__file__).resolve().parents[2]
_ECO_VIEW = _ROOT / "custom_components" / "unihome" / "frontend" / "ecosystems-view.js"


class _FakeEntries:
    def __init__(self, mapping: dict[str, list[SimpleNamespace]]) -> None:
        self._map = mapping

    def async_entries(self, domain: str):
        return list(self._map.get(domain, ()))


def test_registry_has_14_builtin_platforms() -> None:
    reg = default_registry()
    names = set(reg.names())
    assert not reg.errors
    assert {"tplink", "shelly", "yeelight", "wiz", "hue"}.issubset(names)
    assert len(names) == 14
    assert {"tplink", "shelly", "yeelight", "wiz", "hue"}.issubset(set(LAN_BRANDS))
    assert set(LAN_BRANDS).issubset(set(ALL_ECOSYSTEM_BRANDS))


def test_build_platform_options_includes_five_new_brands() -> None:
    opts = {
        "tplink": {"enabled": True, "devices": [{"host": "10.0.0.10", "port": 9999}]},
        "shelly": {"enabled": True, "devices": [{"host": "10.0.0.11", "port": 80}]},
        "yeelight": {"enabled": True, "devices": [{"host": "10.0.0.12", "port": 55443}]},
        "wiz": {"enabled": True, "devices": [{"host": "10.0.0.13", "port": 38899}]},
        "hue": {"enabled": True, "devices": [{"host": "10.0.0.14", "port": 443, "key": "appkey123"}]},
    }
    built = platform_options(opts)
    for brand in ("tplink", "shelly", "yeelight", "wiz", "hue"):
        assert built[brand]["enabled"] is True
        assert len(built[brand]["transports"]["lan"]) == 1


def test_extract_ha_hints_for_new_brands() -> None:
    hass = SimpleNamespace(
        config_entries=_FakeEntries(
            {
                "tplink": [SimpleNamespace(entry_id="e1", title="Kasa Plug", data={"host": "10.0.0.21"}, options={}, source="user")],
                "shelly": [SimpleNamespace(entry_id="e2", title="Shelly 1PM", data={"host": "10.0.0.22", "gen": 2}, options={}, source="user")],
                "yeelight": [SimpleNamespace(entry_id="e3", title="Desk Lamp", data={"host": "10.0.0.23"}, options={}, source="user")],
                "wiz": [SimpleNamespace(entry_id="e4", title="Hallway Bulb", data={"host": "10.0.0.24"}, options={}, source="user")],
                "hue": [SimpleNamespace(entry_id="e5", title="Hue Bridge", data={"host": "10.0.0.25", "api_key": "hue-secret"}, options={}, source="user")],
            }
        )
    )
    hints = extract_ha_brand_hints(hass)
    by_brand = {h["brand"]: h for h in hints}
    assert set(by_brand) == {"tplink", "shelly", "yeelight", "wiz", "hue"}
    assert by_brand["hue"]["has_key"] is True
    assert by_brand["hue"]["ready_zero_key"] is True
    assert "api_key" not in by_brand["hue"]
    assert "key" not in by_brand["hue"]
    assert by_brand["wiz"]["ready_zero_key"] is True
    assert by_brand["yeelight"]["ready_zero_key"] is True


async def test_scan_lan_brands_normalizes_five_new_brands() -> None:
    hass = SimpleNamespace(config_entries=_FakeEntries({}))

    async def _none():
        return []

    discoverers = {
        "gree": _none,
        "midea": _none,
        "daikin": _none,
        "broadlink": _none,
        "tuya": _none,
        "homeconnect": _none,
        "aqara": _none,
        "tplink": lambda: asyncio.sleep(0, result=[
            TpLinkDiscoveryInfo(host="10.0.0.31", port=9999, device_id="TP1", mac="AA:BB:CC:00:00:01", model="HS110", name="Plug 1", protocol="kasa")
        ]),
        "shelly": lambda: asyncio.sleep(0, result=[
            ShellyDiscoveryInfo(host="10.0.0.32", port=80, device_id="sh1", mac="AA:BB:CC:00:00:02", model="SNSW-001P16EU", app="Plus1PM", name="Shelly PM", gen=2, auth_en=False)
        ]),
        "yeelight": lambda: asyncio.sleep(0, result=[
            YeelightDiscoveryInfo(host="10.0.0.33", port=55443, device_id="0x01", mac="AA:BB:CC:00:00:03", model="color4", name="Yee Color")
        ]),
        "wiz": lambda: asyncio.sleep(0, result=[
            WizDiscoveryInfo(host="10.0.0.34", port=38899, mac="AA:BB:CC:00:00:04", module_name="ESP01_SHRGB_03")
        ]),
        "hue": lambda: asyncio.sleep(0, result=[
            HueDiscoveryInfo(host="10.0.0.35", port=443, bridge_id="001788FFFE000001", model_id="BSB002", mac="00:17:88:00:00:01", name="Hue Hub")
        ]),
    }
    res = await async_scan_lan_brands(hass, {}, discoverers=discoverers)
    assert not res["errors"]
    by_brand = {d["brand"]: d for d in res["discovered"]}
    assert set(by_brand) == {"tplink", "shelly", "yeelight", "wiz", "hue"}
    assert by_brand["tplink"]["ready_zero_key"] is True
    assert by_brand["shelly"]["ready_zero_key"] is True
    assert by_brand["yeelight"]["ready_zero_key"] is True
    assert by_brand["wiz"]["ready_zero_key"] is True
    assert by_brand["hue"]["needs_key"] == "app_key"


async def test_hue_pair_action_saves_key_redacted() -> None:
    entry = SimpleNamespace(entry_id="e_hue", data={}, options={})
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda _d: [],
            async_update_entry=lambda ent, options=None: setattr(ent, "options", options or {}),
        )
    )
    fake_pair = {
        "paired": True,
        "host": "10.0.0.40",
        "port": 443,
        "use_ssl": True,
        "key": "hue-appkey-secret-value",
        "bridge_id": "001788FFFE112233",
    }
    with patch("unihome.platforms.hue.async_pair_hue_bridge", return_value=fake_pair):
        res = await async_handle_lan_brands_action(
            hass,
            entry,
            None,
            "hue_pair",
            {"protocol": "lan_brands", "action": "hue_pair", "brand": "hue", "config": {"host": "10.0.0.40"}},
        )
    assert res["ok"] is True
    assert res["paired"] is True
    assert res["device"]["has_key"] is True
    assert "key" not in res["device"]
    assert entry.options["hue"]["devices"][0]["key"] == "hue-appkey-secret-value"


def test_ecosystems_view_renders_all_11_lan_brands_and_hue_pair() -> None:
    js = f"""
import {{ renderEcosystems }} from '{_ECO_VIEW.as_uri()}';
const html = renderEcosystems({{
  data: {{
    counts: {{ lan_brands: 1 }},
    lan_brands: {{
      total_configured: 1,
      brands: {{ hue: {{ devices: [] }} }},
      discovered: [
        {{ brand: "hue", host: "10.0.0.40", port: 443, name: "Hue Bridge", ready_zero_key: false, configured: false }},
        {{ brand: "wiz", host: "10.0.0.41", port: 38899, name: "WiZ Bulb", ready_zero_key: true, configured: false }}
      ],
      ha_hints: []
    }},
    esphome: {{ enabled: false, nodes: [] }},
    protocols: {{}},
    appliances: [],
    cameras: []
  }},
  busy: new Set(),
  icon: (n) => `<i data-icon="${{n}}"></i>`,
  lang: "zh",
  draft: {{ lb_brand: "hue", lb_host: "10.0.0.40" }},
}});
console.log(JSON.stringify({{
  hasTplink: html.includes("TP-Link Kasa / Tapo"),
  hasShelly: html.includes("Shelly Gen1/2/3"),
  hasYeelight: html.includes("Yeelight Wi-Fi"),
  hasWiz: html.includes("WiZ"),
  hasHue: html.includes("Philips Hue Bridge"),
  hasHuePairBtn: html.includes('data-fn="lan_hue_pair"'),
}}));
"""
    out = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        check=True,
        capture_output=True,
        text=True,
    )
    assert '"hasTplink":true' in out.stdout
    assert '"hasShelly":true' in out.stdout
    assert '"hasYeelight":true' in out.stdout
    assert '"hasWiz":true' in out.stdout
    assert '"hasHue":true' in out.stdout
    assert '"hasHuePairBtn":true' in out.stdout
