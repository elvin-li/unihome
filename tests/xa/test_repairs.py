"""P0-6: repair issues for login expired, central hub gone > 60 s, cert renewal failed."""
from __future__ import annotations

import json
from pathlib import Path

from homeassistant.helpers import issue_registry as ir

from unihome.core.types import TransportKind

from tests.ha.conftest import light_info
from .conftest import DOMAIN, Clock, stored_account

STRINGS = Path(__file__).parents[2] / "custom_components" / "unihome"


async def _central(harness):
    acc = stored_account([])
    acc["central"] = {"cn": "fake-cn", "cert_pem": "FAKE CERT", "key_pem": "FAKE KEY", "ca_pem": "FAKE CA"}
    harness.store_mem["unihome.cloud_account"] = acc
    harness.account_kw = {"restore": None}
    harness.add(TransportKind.CENTRAL_MIPS, [light_info()])
    entry = await harness.setup(options={"central_hosts": [{"host": "192.0.2.40", "port": 8883}]})
    rt = entry.runtime_data
    t = harness.transports[TransportKind.CENTRAL_MIPS]
    clock = Clock(0.0)
    rt.supervisor.watch.clock = clock
    return rt, t, clock


def tick(rt, clock, at):
    clock.t = at
    rt.supervisor._tick()


def issue(hass, name):
    return ir.issues(hass).get((DOMAIN, name))


async def test_central_unreachable_after_60s_and_clears(hass, harness):
    rt, t, clock = await _central(harness)
    tick(rt, clock, 0)
    t.health.connected = False
    tick(rt, clock, 1)
    tick(rt, clock, 60)
    assert issue(hass, "central_unreachable") is None
    tick(rt, clock, 61.5)
    got = issue(hass, "central_unreachable")
    assert got["translation_key"] == "central_unreachable"
    assert got["translation_placeholders"] == {"count": "1"} and got["is_fixable"] is False
    tick(rt, clock, 90)
    assert hass.data["_issue_log"].count(("create", "central_unreachable")) == 1
    t.health.connected = True
    tick(rt, clock, 91)
    assert issue(hass, "central_unreachable") is None


async def test_central_flap_under_60s_raises_nothing(hass, harness):
    rt, t, clock = await _central(harness)
    tick(rt, clock, 0)
    for start in (10, 100, 200):
        t.health.connected = False
        for s in range(start, start + 59, 5):
            tick(rt, clock, s)
        t.health.connected = True
        tick(rt, clock, start + 59)
    assert ("create", "central_unreachable") not in hass.data.get("_issue_log", [])


async def test_cert_renewal_failure_issue(hass, harness):
    rt, t, clock = await _central(harness)
    t.cert_renew_error = "renewal request rejected"
    tick(rt, clock, 1)
    assert issue(hass, "cert_renewal_failed")["translation_placeholders"] == {"error": "renewal request rejected"}
    t.cert_renew_error = ""
    tick(rt, clock, 2)
    assert issue(hass, "cert_renewal_failed") is None
    rt.supervisor.report_cert_renewal(False, "no account session")
    assert issue(hass, "cert_renewal_failed") is not None
    tick(rt, clock, 3)
    assert issue(hass, "cert_renewal_failed") is not None
    rt.supervisor.report_cert_renewal(True)
    assert issue(hass, "cert_renewal_failed") is None


async def test_unload_removes_issues(hass, harness):
    rt, t, clock = await _central(harness)
    rt.supervisor.issues.raise_issue("login_expired")
    await hass.config_entries.async_unload(rt.entry.entry_id)
    assert ir.issues(hass) == {}


def test_issue_strings_in_both_languages():
    for name in ("strings.json", "translations/en.json", "translations/zh-Hans.json"):
        issues = json.loads((STRINGS / name).read_text(encoding="utf-8"))["issues"]
        assert set(issues) >= {"login_expired", "central_unreachable", "cert_renewal_failed"}, name
        for v in issues.values():
            assert v["title"] and v["description"]


async def test_idle_central_hub_does_not_raise_and_clears_stale_issue(hass, harness):
    rt, t, clock = await _central(harness)
    ir.async_create_issue(
        hass, DOMAIN, "central_unreachable", is_fixable=False, is_persistent=True,
        severity=ir.IssueSeverity.ERROR, translation_key="central_unreachable",
        translation_placeholders={"count": "1"},
    )
    rt.supervisor.issues._cleared.clear()  # simulate issue persisted before boot
    t.idle_hub = True
    t.health.connected = False
    tick(rt, clock, 0)
    tick(rt, clock, 120)
    assert issue(hass, "central_unreachable") is None
