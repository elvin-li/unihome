"""Reauth mixin: entry lookup, QR start/poll outcomes, aborts (unit level, no HA flow manager)."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.core.reauth import ReauthSteps


class FakeAccount:
    def __init__(self, polls=(), *, region: str | None = "de", start_fails: bool = False) -> None:
        self.data = {"region": region} if region else {}
        self.polls = list(polls)
        self.start_fails = start_fails
        self.starts: list[tuple[str, str]] = []

    async def async_login_start(self, region: str, method: str) -> dict[str, Any]:
        self.starts.append((region, method))
        if self.start_fails:
            raise ConnectionError("offline")
        n = len(self.starts)
        return {"flow_id": f"f{n}", "qr_image_url": f"data:qr{n}", "url": None}

    async def async_login_poll(self, flow_id: str) -> dict[str, Any]:
        item = self.polls.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"state": item} if item is not None else {}


class Flow(ReauthSteps):
    def __init__(self, entry=None, *, context=None, getter=None) -> None:
        self.context = context if context is not None else {}
        entries = {entry.entry_id: entry} if entry is not None else {}
        self.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=entries.get))
        if getter is not None:
            self._get_reauth_entry = getter

    def async_show_form(self, **kw):
        return {"type": "form", **kw}

    def async_abort(self, *, reason):
        return {"type": "abort", "reason": reason}


def entry_with(account, options=None):
    return SimpleNamespace(entry_id="e1", options=options or {},
                           runtime_data=SimpleNamespace(account=account) if account else None)


def flow_for(account, **kw):
    entry = entry_with(account, kw.pop("options", None))
    return Flow(entry, context={"entry_id": "e1"}, **kw), entry


# ---------------------------------------------------------------- entry lookup

def test_entry_from_ha_getter():
    entry = entry_with(FakeAccount())
    assert Flow(getter=lambda: entry)._reauth_entry() is entry


def test_getter_that_raises_falls_back_to_context():
    entry = entry_with(FakeAccount())

    def broken():
        raise RuntimeError("no reauth source")

    assert Flow(entry, context={"entry_id": "e1"}, getter=broken)._reauth_entry() is entry


def test_no_entry_id_means_no_entry():
    assert Flow()._reauth_entry() is None
    flow = Flow()
    flow.context = None
    assert flow._reauth_entry() is None


@pytest.mark.parametrize("make", [
    lambda: Flow(),                                            # no entry at all
    lambda: Flow(entry_with(None), context={"entry_id": "e1"}),  # entry not loaded
    lambda: Flow(SimpleNamespace(entry_id="e1", options={}, runtime_data=SimpleNamespace()),
                 context={"entry_id": "e1"}),                # loaded without an account
])
async def test_abort_when_not_loaded(make):
    assert await make().async_step_reauth({}) == {"type": "abort", "reason": "reauth_not_loaded"}


# ---------------------------------------------------------------- QR start

async def test_first_step_shows_qr():
    acc = FakeAccount()
    flow, _ = flow_for(acc)
    res = await flow.async_step_reauth({"mode": "cloud"})
    assert res["step_id"] == "reauth_confirm" and res["errors"] == {}
    assert res["description_placeholders"] == {"qr": "data:qr1", "url": ""}
    assert acc.starts == [("de", "qr")]


async def test_region_falls_back_to_entry_options():
    acc = FakeAccount(region=None)
    flow, _ = flow_for(acc, options={"cloud_region": "sg"})
    await flow.async_step_reauth_confirm()
    assert acc.starts == [("sg", "qr")]
    acc2 = FakeAccount(region=None)
    acc2.data = None
    flow2, _ = flow_for(acc2)
    await flow2.async_step_reauth_confirm()
    assert acc2.starts[0][0]                          # default region from DEFAULT_OPTIONS


async def test_start_failure_aborts_cannot_connect():
    flow, _ = flow_for(FakeAccount(start_fails=True))
    assert await flow.async_step_reauth_confirm() == {"type": "abort", "reason": "cannot_connect"}


async def test_submit_before_qr_starts_a_qr():
    acc = FakeAccount()
    flow, _ = flow_for(acc)
    res = await flow.async_step_reauth_confirm({})    # no login yet: start one
    assert res["type"] == "form" and acc.starts


def test_form_without_qr_has_empty_placeholders():
    flow, _ = flow_for(FakeAccount())
    assert flow._reauth_form()["description_placeholders"] == {"qr": "", "url": ""}


# ---------------------------------------------------------------- poll outcomes

async def test_pending_then_done():
    flow, _ = flow_for(FakeAccount(["pending", "done"]))
    await flow.async_step_reauth_confirm()
    res = await flow.async_step_reauth_confirm({})
    assert res["errors"] == {"base": "scan_pending"}
    assert await flow.async_step_reauth_confirm({}) == {"type": "abort", "reason": "reauth_successful"}
    assert flow._reauth_login is None


@pytest.mark.parametrize(("poll", "error"), [
    ("expired", "qr_expired"), ("error", "login_failed"), (None, "login_failed"),
    (TimeoutError("slow"), "login_failed")])
async def test_failed_poll_shows_a_fresh_qr(poll, error):
    acc = FakeAccount([poll])
    flow, _ = flow_for(acc)
    await flow.async_step_reauth_confirm()
    res = await flow.async_step_reauth_confirm({})
    assert res["errors"] == {"base": error}
    assert res["description_placeholders"]["qr"] == "data:qr2"
    assert flow._reauth_login == "f2"


async def test_failed_poll_and_failed_restart_aborts():
    acc = FakeAccount(["expired"])
    flow, _ = flow_for(acc)
    await flow.async_step_reauth_confirm()
    acc.start_fails = True
    assert await flow.async_step_reauth_confirm({}) == {"type": "abort", "reason": "cannot_connect"}
    assert flow._reauth_login is None
