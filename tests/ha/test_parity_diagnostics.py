"""Parity, diagnostics redaction, device triggers, and spec normalization tests."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from custom_components.unihome import device_trigger as dt
from custom_components.unihome import diagnostics as diag_mod
from unihome.core import bus as topics
from unihome.core.customizes.spec_patch import (
    SHIPPED,
    SpecPatchError,
    load_patches,
    normalize_document,
    validate,
)
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind

from .conftest import DOMAIN, FAKE_TOKEN, light_info, load_doc

ROOT = Path(__file__).resolve().parent.parent.parent
NS = "miot-spec-v2"

MOTION_DOOR_LOCK_URN = f"urn:{NS}:device:sensor:0000A001:fake-mdl:1"
MOTION_DOOR_LOCK_SPEC = {
    "type": MOTION_DOOR_LOCK_URN,
    "description": "Multi Sensor & Lock",
    "services": [
        {
            "iid": 2,
            "type": f"urn:{NS}:service:motion-sensor:00007825:fake:1",
            "description": "Motion",
            "properties": [
                {
                    "iid": 1,
                    "type": f"urn:{NS}:property:motion-state:0000007D:fake:1",
                    "description": "Motion",
                    "format": "bool",
                    "access": ["read", "notify"],
                }
            ],
            "actions": [],
            "events": [],
        },
        {
            "iid": 3,
            "type": f"urn:{NS}:service:magnet-sensor:00007827:fake:1",
            "description": "Contact",
            "properties": [
                {
                    "iid": 1,
                    "type": f"urn:{NS}:property:contact-state:0000007C:fake:1",
                    "description": "Contact",
                    "format": "bool",
                    "access": ["read", "notify"],
                }
            ],
            "actions": [],
            "events": [],
        },
        {
            "iid": 4,
            "type": f"urn:{NS}:service:lock:00007855:fake:1",
            "description": "Lock",
            "properties": [
                {
                    "iid": 1,
                    "type": f"urn:{NS}:property:lock-action:00000090:fake:1",
                    "description": "Locked",
                    "format": "bool",
                    "access": ["read", "write", "notify"],
                }
            ],
            "actions": [],
            "events": [],
        },
        {
            "iid": 5,
            "type": f"urn:{NS}:service:switch-sensor:00007828:fake:1",
            "description": "Button",
            "properties": [],
            "actions": [],
            "events": [
                {
                    "iid": 1,
                    "type": f"urn:{NS}:event:click:00005007:fake:1",
                    "description": "Click",
                    "arguments": [],
                },
                {
                    "iid": 2,
                    "type": f"urn:{NS}:event:long-press:00005009:fake:1",
                    "description": "Long Press",
                    "arguments": [],
                },
            ],
        },
    ],
}


# ------------------------------------------------------------------ diagnostics


async def test_diagnostics_payload_and_ha_redact_delegation(hass, harness, spec_loader, monkeypatch):
    called: list[set[str]] = []

    def fake_ha_redact(data, to_redact):
        called.append({str(k).lower() for k in to_redact})
        redact_set = {str(k).lower() for k in to_redact}
        return {
            k: (diag_mod.REDACTED if str(k).lower() in redact_set else v)
            for k, v in data.items()
        }

    monkeypatch.setattr(diag_mod, "_ha_async_redact_data", fake_ha_redact)
    spec_loader.set_patches(load_patches())
    spec_loader.add(load_doc("light"), model="fake.light.v1")

    harness.add(
        TransportKind.XIAOMIHUB,
        [light_info(did="2001", token=FAKE_TOKEN, mac="AA:BB:CC:11:22:33", ip="2001:db8::1")],
        state={("2001", 2, 1): True},
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(
        options={
            "central_ssh": {
                "enabled": True,
                "host": "10.9.8.7",
                "key_path": "/secret/id_ed25519",
                "password": "ssh-pass-value",
            },
            "sgcc": {
                "enabled": True,
                "account": "955981234567",
                "password": "sgcc-pass-value",
            },
            "ble_bindkeys": {"A4:C1:38:00:00:02": "00112233445566778899aabbccddeeff"},
        }
    )

    diag = await diag_mod.async_get_config_entry_diagnostics(hass, entry)
    assert called, "expected HA async_redact_data delegation to run"

    text = json.dumps(diag, default=str)
    for secret in (
        FAKE_TOKEN,
        "ssh-pass-value",
        "/secret/id_ed25519",
        "sgcc-pass-value",
        "955981234567",
        "00112233445566778899aabbccddeeff",
        "AA:BB:CC:11:22:33",
    ):
        assert secret not in text

    assert diag["integration"]["domain"] == DOMAIN
    assert diag["integration"]["version"]
    assert diag["entry"]["options"]["central_ssh"]["host"] == "10.9.8.x"
    assert diag["entry"]["options"]["central_ssh"]["key_path"] == diag_mod.REDACTED
    assert diag["entry"]["options"]["central_ssh"]["password"] == diag_mod.REDACTED
    assert diag["entry"]["options"]["sgcc"]["account"] == diag_mod.REDACTED
    assert diag["entry"]["options"]["sgcc"]["password"] == diag_mod.REDACTED
    assert diag["routing"]["excluded_count"] == 0
    assert diag["spec_patches"]["entries"] >= 155
    assert diag["spec_patches"]["errors"] == []

    dev = diag["devices"][0]
    assert dev["ip"] == "2001:db8::x"
    assert dev["mac"] == diag_mod.REDACTED
    assert dev["token"] == diag_mod.REDACTED

    from homeassistant.helpers import device_registry as dr

    dev_entry = dr.async_get(hass).async_get_device({(DOMAIN, "2001")})
    dev_diag = await diag_mod.async_get_device_diagnostics(hass, entry, dev_entry)
    assert dev_diag["state"]["2.1"] is True
    assert "explain" in dev_diag
    assert dev_diag["customizes"] is not None


def test_diagnostics_redacts_dict_keys_ipv6_and_cookies():
    payload = {
        "10.0.0.42": {"cookie": "sid=abc", "note": "mac 11:22:33:44:55:66"},
        "AA:BB:CC:DD:EE:FF": {"authorization": "Bearer xyz12345678"},
        "ips": ["10.20.30.40", "2001:db8:1:2::99"],
        "status": {"account": {"logged_in": False}},
    }
    out = diag_mod.redact(payload)
    assert "10.0.0.x" in out
    assert out["10.0.0.x"]["cookie"] == diag_mod.REDACTED
    assert "11:22:33" not in out["10.0.0.x"]["note"]
    assert diag_mod.REDACTED in out
    assert out[diag_mod.REDACTED]["authorization"] == diag_mod.REDACTED
    assert out["ips"] == ["10.20.30.x", "2001:db8:1:2::x"]
    assert out["status"]["account"] == {"logged_in": False}


# ------------------------------------------------------------------ device triggers


async def test_device_triggers_for_binary_motion_door_and_events(hass, harness, spec_loader):
    from homeassistant.helpers import device_registry as dr

    spec_loader.add(MOTION_DOOR_LOCK_SPEC)
    harness.add(
        TransportKind.XIAOMIHUB,
        [DeviceInfo(did="5001", model="fake.mdl.v1", name="Hallway Sensor", urn=MOTION_DOOR_LOCK_URN)],
        state={("5001", 2, 1): False, ("5001", 3, 1): True},
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    await harness.setup()
    await hass.async_block_till_done()

    t = harness.transports[TransportKind.XIAOMIHUB]
    dev_id = dr.async_get(hass).async_get_device({(DOMAIN, "5001")}).id
    triggers = await dt.async_get_triggers(hass, dev_id)
    pairs = {(tr["subtype"], tr["type"]) for tr in triggers}

    assert ("event_5_1", "click") in pairs
    assert ("event_5_2", "long-press") in pairs
    assert any(tr["type"] == "detected" for tr in triggers)
    assert any(tr["type"] == "cleared" for tr in triggers)
    assert any(tr["type"] == "opened" for tr in triggers)
    assert any(tr["type"] == "closed" for tr in triggers)

    motion_tr = next(tr for tr in triggers if tr["type"] == "detected")
    door_tr = next(tr for tr in triggers if tr["type"] == "opened")

    cfg_motion = await dt.async_validate_trigger_config(hass, motion_tr)
    cfg_door = await dt.async_validate_trigger_config(hass, door_tr)

    motion_fired: list[dict] = []
    door_fired: list[dict] = []
    unsub_m = await dt.async_attach_trigger(hass, cfg_motion, motion_fired.append)
    unsub_d = await dt.async_attach_trigger(hass, cfg_door, door_fired.append)

    # Motion: False -> True fires once; duplicate True is suppressed.
    t.bus.publish(topics.PROP, PropValue(PropKey("5001", 2, 1), True, source=TransportKind.XIAOMIHUB))
    await hass.async_block_till_done()
    t.bus.publish(topics.PROP, PropValue(PropKey("5001", 2, 1), True, source=TransportKind.XIAOMIHUB))
    await hass.async_block_till_done()
    assert len(motion_fired) == 1
    assert motion_fired[0]["trigger"]["type"] == "detected"

    # Door contact-state: True = closed, False = open (inverted in UniHome).
    t.bus.publish(topics.PROP, PropValue(PropKey("5001", 3, 1), False, source=TransportKind.XIAOMIHUB))
    await hass.async_block_till_done()
    assert len(door_fired) == 1
    assert door_fired[0]["trigger"]["type"] == "opened"

    unsub_m()
    unsub_d()

    with pytest.raises(dt.InvalidDeviceAutomationConfig):
        await dt.async_attach_trigger(
            hass,
            {"platform": "device", "domain": DOMAIN, "device_id": "missing-dev", "type": "click", "subtype": "x"},
            lambda _: None,
        )


# ------------------------------------------------------------------ spec normalization & hygiene


def test_spec_patches_normalization_and_builder_cli():
    from scripts.port_xh_spec_patches import build_summary, main, validate_document

    doc = json.loads(SHIPPED.read_text(encoding="utf-8"))
    assert validate(doc) == []
    assert validate_document(doc) == []
    assert doc["source"] == "unihome unified spec normalization table"

    summ = build_summary(doc)
    assert summ["total_urns"] >= 155
    assert summ["sorted"] is True
    assert main(["--validate"]) == 0
    assert main(["--summary"]) == 0

    sp = load_patches()
    assert sp.errors == []
    s = sp.summary()
    assert s["entries"] == len(doc["patches"])
    assert s["rules"] + s["aliases"] == s["entries"]

    unordered = {
        "format": "unihome-spec-patch",
        "version": 1,
        "patches": {
            "urn:miot-spec-v2:device:b:0000A001:v:1": {
                "modify": {"p:10.1": {"unit": None}, "p:2.1": {"unit": "W"}},
                "add": [{"iid": 3, "type": "urn:s:3"}, {"iid": 2, "type": "urn:s:2"}],
                "drop": ["s:5", "s:5"],
            },
            "urn:miot-spec-v2:device:a:0000A001:v:1": {"drop": ["s:1"]},
        },
    }
    norm = normalize_document(unordered, source="unihome unified spec normalization table")
    assert list(norm["patches"].keys()) == sorted(unordered["patches"].keys())
    b_entry = norm["patches"]["urn:miot-spec-v2:device:b:0000A001:v:1"]
    assert list(b_entry.keys()) == ["drop", "add", "modify"]
    assert b_entry["drop"] == ["s:5"]
    assert [s["iid"] for s in b_entry["add"]] == [2, 3]
    assert list(b_entry["modify"].keys()) == ["p:2.1", "p:10.1"]

    with pytest.raises(SpecPatchError):
        normalize_document({"format": "bad", "version": 1, "patches": {}})


def test_parity_compliance_and_hygiene():
    forbidden = re.compile(
        r"(?i)(copyright|infring|legal\s+risk|\bcopied\b|\brewrit|\b192\.168\.\d+|/Users/[^/\s]+/|/Volumes/[^/\s]+)"
    )
    checked_paths = [
        ROOT / "custom_components" / "unihome" / "migration" / "import_xh.py",
        ROOT / "custom_components" / "unihome" / "diagnostics.py",
        ROOT / "custom_components" / "unihome" / "device_trigger.py",
        ROOT / "scripts" / "port_xh_spec_patches.py",
        ROOT / "unihome" / "core" / "customizes" / "spec_patch.py",
        ROOT / "unihome" / "core" / "customizes" / "data" / "spec_patches.json",
        ROOT / "docs" / "PARITY.md",
        ROOT / "docs" / "VS_XIAOMI_HOME.md",
        Path(__file__),
    ]
    for path in checked_paths:
        content = path.read_text(encoding="utf-8")
        if path == Path(__file__):
            # Exclude the regex literal line itself when checking this test file.
            content = "\n".join(line for line in content.splitlines() if "forbidden = re.compile" not in line and "r\"(?i)" not in line)
        assert not forbidden.search(content), f"compliance/hygiene match in {path}"
