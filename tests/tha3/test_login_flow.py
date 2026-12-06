"""Line and branch coverage tests for custom_components/unihome/login_flow.py (R8 tha3)."""
from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.const import CONF_CENTRAL_CLIENT_ID, CONF_MODE, DOMAIN, MODE_CLOUD
from custom_components.unihome.core.login_flow import CloudLoginSteps, _flow_account


class FakeAccount:
    def __init__(self, polls=(), *, start_fails: bool = False, close_fails: bool = False,
                 client_id: str = "", omit_close: bool = False, empty_urls: bool = False) -> None:
        self.polls = list(polls)
        self.start_fails = start_fails
        self.close_fails = close_fails
        self.client_id = client_id
        self.empty_urls = empty_urls
        self.starts: list[tuple[str, str]] = []
        self.poll_ids: list[str] = []
        self.closed = 0
        if omit_close:
            self.async_close = None  # type: ignore[assignment]

    async def async_login_start(self, region: str, method: str) -> dict[str, Any]:
        self.starts.append((region, method))
        if self.start_fails:
            raise ConnectionError("network down")
        n = len(self.starts)
        if self.empty_urls:
            return {"flow_id": f"f{n}", "qr_image_url": None, "url": None}
        return {"flow_id": f"f{n}", "qr_image_url": f"data:qr{n}", "url": f"https://example.invalid/{n}"}

    async def async_login_poll(self, flow_id: str) -> dict[str, Any]:
        self.poll_ids.append(flow_id)
        item = self.polls.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"state": item} if item is not None else {}

    async def async_close(self) -> None:
        self.closed += 1
        if self.close_fails:
            raise RuntimeError("close failed")


class Flow(CloudLoginSteps):
    def __init__(self, acc: FakeAccount | None = None, *, central: list[dict[str, Any]] | None = None) -> None:
        data = {DOMAIN: {"account_factory": lambda hass, entry: acc}} if acc is not None else {}
        self.hass = SimpleNamespace(data=data)
        if central is not None:
            self._central = central

    def async_show_form(self, **kw: Any) -> dict[str, Any]:
        return {"type": "form", **kw}

    def async_create_entry(self, **kw: Any) -> dict[str, Any]:
        return {"type": "create_entry", **kw}


# ---------------------------------------------------------------- _flow_account

def test_flow_account_factory_sets_missing_client_id_and_keeps_existing():
    acc1 = FakeAccount(client_id="")
    got1 = _flow_account(SimpleNamespace(data={DOMAIN: {"account_factory": lambda h, e: acc1}}), "cid-1")
    assert got1 is acc1 and acc1.client_id == "cid-1"

    acc2 = FakeAccount(client_id="preset-id")
    got2 = _flow_account(SimpleNamespace(data={DOMAIN: {"account_factory": lambda h, e: acc2}}), "cid-2")
    assert got2 is acc2 and acc2.client_id == "preset-id"


def test_flow_account_default_path_builds_cloud_account_manager(monkeypatch):
    created: dict[str, Any] = {}
    fake_aiohttp = types.ModuleType("homeassistant.helpers.aiohttp_client")
    fake_aiohttp.async_get_clientsession = lambda hass: ("session", hass)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.aiohttp_client", fake_aiohttp)

    import custom_components.unihome.core.cloud as cloud_mod

    class StubManager:
        def __init__(self, hass, *, fetch_qr):
            self.hass = hass
            self.fetch_qr = fetch_qr
            self.client_id = ""
            created["mgr"] = self

    monkeypatch.setattr(cloud_mod, "CloudAccountManager", StubManager)
    monkeypatch.setattr(cloud_mod, "make_qr_fetcher", lambda sess: ("fetcher", sess))
    hass = SimpleNamespace(data={})
    got = _flow_account(hass, "cid-default")
    assert got is created["mgr"]
    assert got.client_id == "cid-default"
    assert got.fetch_qr == ("fetcher", ("session", hass))


# ---------------------------------------------------------------- initial QR, region, skip

async def test_initial_step_shows_qr_and_done_creates_entry():
    acc = FakeAccount(["done"])
    flow = Flow(acc, central=[{"host": "192.0.2.5", "port": 8883}])
    res = await flow.async_step_cloud_qr()
    assert res["type"] == "form" and res["step_id"] == "cloud_qr" and res["errors"] == {}
    assert res["description_placeholders"] == {"qr": "data:qr1", "url": "https://example.invalid/1"}
    assert acc.starts == [("cn", "qr")]

    res2 = await flow.async_step_cloud_qr({"region": "cn"})
    assert res2["type"] == "create_entry"
    assert res2["data"] == {CONF_MODE: MODE_CLOUD}
    assert res2["options"][CONF_CENTRAL_CLIENT_ID] == flow._login_client_id
    assert "cloud_region" not in res2["options"]
    assert res2["options"]["central_hosts"] == [{"host": "192.0.2.5", "port": 8883}]
    assert acc.closed == 1


async def test_skip_login_and_close_variants():
    # skip on very first submission (also tests close raising is swallowed)
    acc = FakeAccount(close_fails=True)
    flow = Flow(acc)
    res = await flow.async_step_cloud_qr({"region": "de", "skip_login": True})
    assert res["type"] == "create_entry" and acc.starts == [] and acc.closed == 1

    # skip when account has no async_close callable
    acc2 = FakeAccount(omit_close=True)
    flow2 = Flow(acc2)
    res2 = await flow2.async_step_cloud_qr({"skip_login": True})
    assert res2["type"] == "create_entry"


async def test_invalid_region_falls_back_to_cn_and_non_cn_persists():
    acc = FakeAccount(["done"])
    flow = Flow(acc)
    # unknown region falls back to cn
    res = await flow.async_step_cloud_qr({"region": "mars"})
    assert res["type"] == "form" and acc.starts == [("cn", "qr")]

    # switching to de issues a new QR for de
    res2 = await flow.async_step_cloud_qr({"region": "de"})
    assert res2["type"] == "form" and res2["errors"] == {}
    assert acc.starts == [("cn", "qr"), ("de", "qr")]

    # confirming in de writes cloud_region="de"
    res3 = await flow.async_step_cloud_qr({"region": "de"})
    assert res3["type"] == "create_entry"
    assert res3["options"]["cloud_region"] == "de"
    assert "central_hosts" not in res3["options"]


async def test_start_failure_shows_cannot_connect_and_empty_placeholders():
    acc = FakeAccount(start_fails=True)
    flow = Flow(acc)
    res = await flow.async_step_cloud_qr()
    assert res["type"] == "form" and res["errors"] == {"base": "cannot_connect"}
    assert res["description_placeholders"] == {"qr": "", "url": ""}
    assert flow._login_flow is None

    # submitting again while _login_flow is None retries starting a QR
    acc.start_fails = False
    acc.empty_urls = True
    res2 = await flow.async_step_cloud_qr({"region": "cn"})
    assert res2["type"] == "form" and res2["errors"] == {}
    assert res2["description_placeholders"] == {"qr": "", "url": ""}


# ---------------------------------------------------------------- poll outcomes

async def test_pending_keeps_same_flow_until_done():
    acc = FakeAccount(["pending", "done"])
    flow = Flow(acc)
    await flow.async_step_cloud_qr()
    res = await flow.async_step_cloud_qr({"region": "cn"})
    assert res["errors"] == {"base": "scan_pending"} and flow._login_flow == "f1"
    res2 = await flow.async_step_cloud_qr({"region": "cn"})
    assert res2["type"] == "create_entry" and acc.poll_ids == ["f1", "f1"]


@pytest.mark.parametrize(("poll", "expected_err"), [
    ("expired", "qr_expired"),
    ("error", "login_failed"),
    (None, "login_failed"),
    (TimeoutError("slow"), "login_failed"),
])
async def test_non_done_poll_issues_fresh_qr(poll, expected_err):
    acc = FakeAccount([poll])
    flow = Flow(acc)
    await flow.async_step_cloud_qr()
    res = await flow.async_step_cloud_qr({"region": "cn"})
    assert res["type"] == "form" and res["errors"] == {"base": expected_err}
    assert flow._login_flow == "f2"
    assert res["description_placeholders"]["qr"] == "data:qr2"


async def test_failed_poll_and_failed_restart_shows_cannot_connect():
    acc = FakeAccount(["expired"])
    flow = Flow(acc)
    await flow.async_step_cloud_qr()
    acc.start_fails = True
    res = await flow.async_step_cloud_qr({"region": "cn"})
    assert res["type"] == "form" and res["errors"] == {"base": "cannot_connect"}
    assert flow._login_flow is None and flow._login_qr is None


# ---------------------------------------------------------------- LoginManager edges (QR + OAuth)

async def test_login_manager_qr_expiry_gc_and_cancel():
    import asyncio

    from unihome.transports.cloud.login import LoginManager

    now = [100.0]
    closed: list[int] = []
    started = asyncio.Event()

    class HangingLegacy:
        async def qr_start(self):
            return {"lp": "https://lp.example", "login_url": "https://login.example", "qr": "https://qr.example"}

        async def qr_wait(self, lp, *, deadline, poll_timeout):
            started.set()
            await asyncio.Event().wait()

        async def close(self):
            closed.append(1)

    mgr = LoginManager(make_legacy=HangingLegacy, ttl=10.0, clock=lambda: now[0])
    s1 = await mgr.start("qr")
    await started.wait()
    await mgr.cancel(s1.flow_id)
    await asyncio.sleep(0)
    assert len(closed) == 1

    started.clear()
    s2 = await mgr.start("qr")
    await started.wait()
    now[0] += 11.0                                         # past deadline: expired + cancelled
    st = await mgr.poll(s2.flow_id)
    await asyncio.sleep(0)
    assert st.state == "expired" and len(closed) == 2

    now[0] += 11.0                                         # past deadline + ttl: evicted by _gc
    st2 = await mgr.poll(s2.flow_id)
    assert st2.state == "expired" and "unknown" in st2.error


async def test_login_manager_oauth_submit_after_expiry_returns_expired():
    from unihome.transports.cloud.login import LoginManager

    now = [200.0]

    class StubOAuth:
        def authorize_url(self, *, state=None):
            return f"https://auth.example?state={state}"

        async def close(self):
            pass

    mgr = LoginManager(make_oauth=StubOAuth, ttl=5.0, clock=lambda: now[0])
    s = await mgr.start("oauth")
    state = mgr._flows[s.flow_id].oauth_state
    now[0] += 6.0                                          # expired before submit
    res = await mgr.submit_oauth_code(s.flow_id, "code", state)
    assert res.state == "expired"
    await mgr.close()

