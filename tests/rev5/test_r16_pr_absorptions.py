"""Regression tests for v0.1.22 absorptions (OpenSSL CA fallback, split_names, ghost pruning)."""
from __future__ import annotations

import hashlib
import ssl
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cryptography import x509

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT / "tests" / "ha" / "stubs"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402

from custom_components.unihome.core.cloud import CloudAccountManager, snapshot_to_dict  # noqa: E402
from custom_components.unihome.const import DOMAIN  # noqa: E402
from custom_components.unihome.migration.legacy import async_prune_ghost_registry_entries  # noqa: E402
from tests.central.fakes import Pki  # noqa: E402
from tests.ha.conftest import harness, hass, spec_loader  # noqa: E402,F401
from unihome.account_providers import MIJIA_ROOT_DER_SHA256  # noqa: E402
from unihome.core.types import DeviceInfo, TransportKind  # noqa: E402
from unihome.transports.central_mips import CertBundle  # noqa: E402
from unihome.transports.central_mips.certs import build_ssl_context_with_pin, is_ca_cert  # noqa: E402

# Public Mijia Root PEM (its signature AlgorithmIdentifier has trailing NULL bytes).
MIJIA_ROOT_PEM = b"""-----BEGIN CERTIFICATE-----
MIIBazCCAQ+gAwIBAgIEA/UKYDAMBggqhkjOPQQDAgUAMCIxEzARBgNVBAoTCk1p
amlhIFJvb3QxCzAJBgNVBAYTAkNOMCAXDTE2MTEyMzAxMzk0NVoYDzIwNjYxMTEx
MDEzOTQ1WjAiMRMwEQYDVQQKEwpNaWppYSBSb290MQswCQYDVQQGEwJDTjBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABL71iwLa4//4VBqgRI+6xE23xpovqPCxtv96
2VHbZij61/Ag6jmi7oZ/3Xg/3C+whglcwoUEE6KALGJ9vccV9PmjLzAtMAwGA1Ud
EwQFMAMBAf8wHQYDVR0OBBYEFJa3onw5sblmM6n40QmyAGDI5sURMAwGCCqGSM49
BAMCBQADSAAwRQIgchciK9h6tZmfrP8Ka6KziQ4Lv3hKfrHtAZXMHPda4IYCIQCG
az93ggFcbrG9u2wixjx1HKW4DUA5NXZG0wWQTpJTbQ==
-----END CERTIFICATE-----
"""


class _MemStore:
    def __init__(self, mem: dict[str, Any], key: str) -> None:
        self._mem = mem
        self._key = key

    async def async_load(self) -> Any:
        return self._mem.get(self._key)

    async def async_save(self, data: Any) -> None:
        self._mem[self._key] = data

    async def async_remove(self) -> None:
        self._mem.pop(self._key, None)


def test_is_ca_cert_mijia_root_and_non_valueerror_fallback(monkeypatch) -> None:
    der = ssl.PEM_cert_to_DER_cert(MIJIA_ROOT_PEM.decode("ascii"))
    assert hashlib.sha256(der).hexdigest() == MIJIA_ROOT_DER_SHA256
    assert is_ca_cert(MIJIA_ROOT_PEM) is True

    bundle = Pki().client_bundle()
    ctx, pin = build_ssl_context_with_pin(
        CertBundle(ca_pem=MIJIA_ROOT_PEM, cert_pem=bundle.cert_pem, key_pem=bundle.key_pem)
    )
    assert ctx.verify_mode == ssl.CERT_REQUIRED and pin is None
    assert is_ca_cert(bundle.cert_pem) is False
    assert is_ca_cert(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n") is False

    # Force a non-ValueError exception during cryptography x509 parsing: OpenSSL still decides accurately.
    monkeypatch.setattr("unihome.transports.central_mips.certs._KNOWN_CA_DER_SHA256", frozenset())

    def _boom(_pem_bytes: bytes) -> Any:
        raise RuntimeError("simulated x509 parse quirk")

    monkeypatch.setattr(x509, "load_pem_x509_certificate", _boom)
    assert is_ca_cert(bundle.ca_pem) is True
    assert is_ca_cert(bundle.cert_pem) is False


def test_cloud_snapshot_roundtrip_legacy_folding_and_key_isolation(tmp_path) -> None:
    mem: dict[str, Any] = {}
    acc = CloudAccountManager(
        SimpleNamespace(config=SimpleNamespace(config_dir=str(tmp_path))),
        store_factory=lambda k: _MemStore(mem, k),
    )

    snap = SimpleNamespace(
        region="cn",
        auth_style="oauth",
        user_id="10001",
        devices=[
            DeviceInfo(
                did="100000001",
                model="xiaomi.switch.pro3",
                name="Hall Switch",
                token="11" * 16,
                mac="AA:BB:CC:DD:EE:01",
                extra={"split_names": {2: "Left Spot", 3: "Middle Strip"}},
            ),
        ],
        scenes=[],
        miio_tokens={},
        ble_bindkeys={"100000001": "ab" * 16},
        central_cert=None,
        warnings=[],
        fetched_at=1700000000.0,
    )
    saved = snapshot_to_dict(snap)
    assert saved["devices"][0]["split_names"] == {"2": "Left Spot", "3": "Middle Strip"}

    acc.data = saved
    restored = list(acc.devices())
    assert len(restored) == 1
    assert restored[0].extra["split_names"] == {2: "Left Spot", 3: "Middle Strip"}

    # Legacy snapshot containing pre-v0.1.21 <did>.sN and miwifi.* rows still folds cleanly on load.
    acc.data = {
        "devices": [
            {
                "did": "100000001",
                "model": "xiaomi.switch.pro3",
                "name": "Hall Switch",
                "mac": "AA:BB:CC:DD:EE:01",
                "token": "11" * 16,
            },
            {
                "did": "100000001.s2",
                "model": "xiaomi.switch.pro3",
                "name": "Left Spot",
                "mac": "AA:BB:CC:DD:EE:01",
                "token": "22" * 16,
            },
            {
                "did": "100000001.s3",
                "model": "xiaomi.switch.pro3",
                "name": "Middle Strip",
            },
            {
                "did": "miwifi.router1",
                "model": "xiaomi.router.rd08",
                "name": "Router",
                "token": "33" * 16,
            },
            {
                "did": "blt.3.1abcdefgh0s00",
                "model": "miaomiaoce.sensor_ht.t8",
                "name": "Thermometer",
                "mac": "AA:BB:CC:DD:EE:02",
            },
        ],
        "bindkeys": {"100000001": "cd" * 16, "blt.3.1abcdefgh0s00": "ef" * 16},
    }

    folded = list(acc.devices())
    assert [d.did for d in folded] == ["100000001", "blt.3.1abcdefgh0s00"]
    assert folded[0].extra["split_names"] == {2: "Left Spot", 3: "Middle Strip"}

    keys = {entry.did: entry.bindkey.hex() for entry in acc.key_entries() if entry.bindkey is not None}
    assert keys["100000001"] == "cd" * 16
    assert "100000001.s2" not in keys
    assert acc.tokens() == {"100000001": "11" * 16}


def _triple_switch_doc() -> dict[str, Any]:
    switch_props = [
        {
            "iid": 1,
            "type": "urn:miot-spec-v2:property:on:00000006:fake-sw3:1",
            "format": "bool",
            "access": ["read", "write", "notify"],
        }
    ]
    return {
        "type": "urn:miot-spec-v2:device:switch:0000A003:fake-sw3:1",
        "description": "Triple Switch",
        "services": [
            {"iid": 1, "type": "urn:miot-spec-v2:service:device-information:00007801:fake-sw3:1", "properties": []},
            *(
                {
                    "iid": siid,
                    "type": "urn:miot-spec-v2:service:switch:0000780C:fake-sw3:1",
                    "description": f"Switch {idx}",
                    "properties": list(switch_props),
                }
                for idx, siid in enumerate((2, 3, 4), 1)
            ),
        ],
    }


async def test_multi_gang_split_names_apply_to_switch_entities_without_mutating_cache(hass, harness) -> None:
    spec_doc = _triple_switch_doc()
    harness.spec_loader.add(spec_doc, model="fake.sw3.v1")
    sw_named = DeviceInfo(
        did="3001",
        model="fake.sw3.v1",
        name="Hall Switch",
        urn=spec_doc["type"],
        protocol="wifi",
        extra={"split_names": {2: "Left Spot", 3: "Middle Strip"}},
    )
    sw_plain = DeviceInfo(
        did="3002",
        model="fake.sw3.v1",
        name="Bedroom Switch",
        urn=spec_doc["type"],
        protocol="wifi",
    )
    harness.add(TransportKind.XIAOMIHUB, [sw_named, sw_plain])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    await hass.async_block_till_done()
    rt = entry.runtime_data

    # Unique IDs stay frozen; siid 2 and 3 adopt split_names; siid 4 keeps its normal spec label.
    assert rt.manager.objects["3001_switch_2"]._attr_name == "Left Spot"
    assert rt.manager.objects["3001_switch_3"]._attr_name == "Middle Strip"
    plain_s3 = rt.manager.objects["3002_switch_3"]._attr_name
    plain_s4 = rt.manager.objects["3002_switch_4"]._attr_name
    assert rt.manager.objects["3001_switch_4"]._attr_name == plain_s4

    # Cached EntityDesc for same model on another device is untouched.
    assert rt.manager.objects["3002_switch_2"]._attr_name is None  # use_device_name for first primary switch
    assert plain_s3 != "Middle Strip" and plain_s4 != "Left Spot"


async def test_async_prune_ghost_registry_entries_removes_stale_splits_and_miwifi(hass) -> None:
    entry = SimpleNamespace(entry_id="entry_1")
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    real_sw = dev_reg.async_get_or_create(identifiers={(DOMAIN, "100000001")}, config_entry_id="entry_1", name="Switch")
    ghost_s2 = dev_reg.async_get_or_create(identifiers={(DOMAIN, "100000001.s2")}, config_entry_id="entry_1", name="Left")
    ghost_mw = dev_reg.async_get_or_create(identifiers={(DOMAIN, "miwifi.dev1")}, config_entry_id="entry_1", name="Router")
    real_ble = dev_reg.async_get_or_create(
        identifiers={(DOMAIN, "blt.3.1abcdefgh0s00")}, config_entry_id="entry_1", name="TH"
    )

    ent_reg.async_get_or_create("switch", DOMAIN, "100000001_switch_2", config_entry=entry, device_id=real_sw.id)
    ent_reg.async_get_or_create("sensor", DOMAIN, "blt.3.1abcdefgh0s00_temp", config_entry=entry, device_id=real_ble.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "100000001.s2_switch_2", config_entry=entry, device_id=ghost_s2.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "miwifi.dev1_switch_2", config_entry=entry, device_id=ghost_mw.id)
    ent_reg.async_get_or_create("switch", DOMAIN, "100000001.s3_switch_3", config_entry=entry, device_id=None)

    removed_devs, removed_ents = await async_prune_ghost_registry_entries(hass, entry)
    assert (removed_devs, removed_ents) == (2, 3)

    assert dev_reg.async_get_device({(DOMAIN, "100000001")}) is not None
    assert dev_reg.async_get_device({(DOMAIN, "blt.3.1abcdefgh0s00")}) is not None
    assert dev_reg.async_get_device({(DOMAIN, "100000001.s2")}) is None
    assert dev_reg.async_get_device({(DOMAIN, "miwifi.dev1")}) is None

    assert ent_reg.async_get_entity_id("switch", DOMAIN, "100000001_switch_2") is not None
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, "blt.3.1abcdefgh0s00_temp") is not None
    assert ent_reg.async_get_entity_id("switch", DOMAIN, "100000001.s2_switch_2") is None
    assert ent_reg.async_get_entity_id("switch", DOMAIN, "100000001.s3_switch_3") is None
    assert ent_reg.async_get_entity_id("switch", DOMAIN, "miwifi.dev1_switch_2") is None
