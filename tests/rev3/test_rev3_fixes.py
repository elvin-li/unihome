"""Regression tests for every H and M finding in docs/review/R8.md (lane rev3)."""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.unihome.core.cloud import (
    MAX_ACTIVE_LOGINS,
    MAX_DONE_LOGINS,
    CloudAccountManager,
    make_qr_fetcher,
)
from custom_components.unihome.device_tracker import UniHomeTracker, _num
from custom_components.unihome.diagnostics import REDACTED, redact
from custom_components.unihome.core.redact import scrub
from custom_components.unihome.services import _gateway_control
from custom_components.unihome.ws import ws_root_execute
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.types import DeviceInfo
from unihome.transports.central_mips.renew import CertRenewer
from unihome.transports.gateway_root.control import ControlPlan, ControlStep, execute as run_plan
from unihome.transports.gateway_root.root import LocalExecRunner
from unihome.transports.xiaomihub.link import Endpoint, LinkClient
from unihome.transports.xiaomihub.link import codec as C


# ---- S1 (H): diagnostics redaction & scrub ---------------------------------


def test_s1_redact_secret_collections_and_ip_mac_dict_keys():
    data = {
        "aqara_passwords": {"192.0.2.5": "super-secret-pw"},
        "tokens": ["tok1", "tok2"],
        "client_certs": {"a": "pem-data"},
        "with_token": 7,
        "central_cert": True,
        "central_pins": {
            "10.1.2.3": {"sha256": "abc123"},
            "2001:db8::42": {"sha256": "def456"},
            "AA:BB:CC:11:22:33": {"rssi": -50},
        },
    }
    out = redact(data)
    assert out["aqara_passwords"] == REDACTED
    assert out["tokens"] == REDACTED
    assert out["client_certs"] == REDACTED
    # numeric/bool counters stay visible
    assert out["with_token"] == 7
    assert out["central_cert"] is True
    # IP and MAC dict keys are masked
    assert "10.1.2.3" not in out["central_pins"]
    assert "10.1.2.x" in out["central_pins"]
    assert "2001:db8::42" not in out["central_pins"]
    assert any(k.endswith("x") for k in out["central_pins"])
    assert "AA:BB:CC:11:22:33" not in out["central_pins"]
    assert REDACTED in out["central_pins"]


def test_s1_scrub_bearer_and_pem_private_key():
    pem = (
        "before -----BEGIN EC PRIVATE KEY-----\n"
        "MHcCAQEEIFakeSecretKeyBytes1234567890\n"
        "-----END EC PRIVATE KEY----- after"
    )
    scrubbed_pem = scrub(pem)
    assert "IFakeSecretKeyBytes" not in scrubbed_pem
    assert REDACTED in scrubbed_pem
    assert scrubbed_pem.startswith("before ") and scrubbed_pem.endswith(" after")

    hdr1 = scrub("Authorization: Bearer superSecretOAuthToken99")
    hdr2 = scrub("Authorization: BearerSpacelessXiaomiToken99")
    assert "superSecretOAuthToken99" not in hdr1 and REDACTED in hdr1
    assert "SpacelessXiaomiToken99" not in hdr2 and REDACTED in hdr2


# ---- S2 (M): make_qr_fetcher timeout & redirect rejection ------------------


class _FakeResp:
    def __init__(self, status: int, body: bytes = b"png", ctype: str = "image/png", delay: float = 0.0):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": ctype}
        self._delay = delay
        self.content = SimpleNamespace(read=self._read)

    async def _read(self, n: int) -> bytes:
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._body[:n]

    async def __aenter__(self):
        if self._delay:
            await asyncio.sleep(self._delay)
        return self

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    def __init__(self, resp: _FakeResp):
        self.resp = resp
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return self.resp


@pytest.mark.asyncio
async def test_s2_qr_fetcher_disables_redirects_and_times_out():
    sess = _FakeSession(_FakeResp(302))
    fetch = make_qr_fetcher(sess, timeout=1.0)
    assert await fetch("https://account.xiaomi.com/qr") is None
    assert sess.calls[0][1].get("allow_redirects") is False
    assert await fetch("https://") is None

    slow = _FakeSession(_FakeResp(200, delay=1.0))
    fetch_fast = make_qr_fetcher(slow, timeout=0.02)
    with pytest.raises(TimeoutError):
        await fetch_fast("https://account.xiaomi.com/qr")


# ---- C1 (M): ws_root_execute saves canonical host --------------------------


@pytest.mark.asyncio
async def test_c1_ws_root_execute_uses_canonical_host():
    updated: list[dict] = []

    async def _exec(host, plan, confirm):
        return {"ok": True, "host": "192.0.2.10", "plan": {"model_class": "multimode_gw1"}}

    entry = SimpleNamespace(options={"gateways": [{"host": "192.0.2.10", "port": 1883}]}, runtime_data=None)
    rt = SimpleNamespace(
        entry=entry,
        options=entry.options,
        wizard=SimpleNamespace(execute=_exec),
    )
    entry.runtime_data = rt
    hass = SimpleNamespace(
        data={"unihome": {"entries": {"e1": rt}}},
        config_entries=SimpleNamespace(
            async_entries=lambda dom: [entry],
            async_update_entry=lambda e, *, options: updated.append(options),
        ),
    )
    conn = MagicMock()
    conn.user = SimpleNamespace(is_admin=True)
    # Call inner handler directly (bypassing HA websocket decorators' outer wrapper if any)
    fn = ws_root_execute
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    await fn(hass, conn, {"id": 1, "type": "unihome/root_execute",
                          "plan": {"host": " 192.0.2.10 "}, "confirm": "I-UNDERSTAND"})
    assert len(updated) == 1
    gws = updated[0]["gateways"]
    assert len(gws) == 1
    assert gws[0]["host"] == "192.0.2.10"


# ---- C2 (M): device_tracker rejects infinity -------------------------------


def test_c2_device_tracker_rejects_infinity():
    assert _num(float("inf")) is None
    assert _num(float("-inf")) is None
    assert _num("inf") is None

    desc = EntityDesc(
        platform=Platform.DEVICE_TRACKER,
        key="tracker_2",
        name="Tracker",
        siid=2,
        props={"latitude": PropRef(2, 1), "longitude": PropRef(2, 2), "accuracy": PropRef(2, 3)},
    )
    state = {(2, 1): float("inf"), (2, 2): 116.4, (2, 3): float("inf")}
    hub = SimpleNamespace(get=lambda did, s, p: state.get((s, p)), spec_for=lambda did: None,
                          sources=lambda did: ())
    rt = SimpleNamespace(hub=hub, entry_id="e1", is_available=lambda did: True, route=lambda did: {},
                         device_info=lambda info: {}, value=lambda did, s, p: state.get((s, p)))
    ent = UniHomeTracker(rt, DeviceInfo(did="d1", model="x.y.z"), desc, False)
    assert ent.latitude is None
    assert ent.location_accuracy == 0
    state[(2, 3)] = 12.7
    assert ent.location_accuracy == 12


# ---- C3 (M): _gateway_control validates seconds ----------------------------


@pytest.mark.asyncio
async def test_c3_gateway_control_rejects_bad_seconds():
    from homeassistant.exceptions import HomeAssistantError

    gw = SimpleNamespace(
        kind="gateway_root",
        config=SimpleNamespace(host="192.0.2.1"),
        control=MagicMock(),
    )
    rt = SimpleNamespace(stack=SimpleNamespace(transports=[gw]))
    entry = SimpleNamespace(runtime_data=rt)
    hass = SimpleNamespace(
        data={"unihome": {"entries": {"e1": rt}}},
        config_entries=SimpleNamespace(async_entries=lambda dom: [entry]),
        auth=SimpleNamespace(async_get_user=lambda uid: asyncio.sleep(0, result=SimpleNamespace(is_admin=True))),
    )
    for bad in (True, False, 0, -10, "abc"):
        call = SimpleNamespace(
            data={"action": "pair", "seconds": bad},
            context=SimpleNamespace(user_id="u1"),
        )
        with pytest.raises(HomeAssistantError):
            await _gateway_control(hass, call)


# ---- L1 (M): CloudAccountManager cleanup & bounds --------------------------


class _MemStore:
    def __init__(self):
        self.val = None

    async def async_load(self):
        return self.val

    async def async_save(self, v):
        self.val = v


class _FakeApi:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


@dataclass
class _Start:
    flow_id: str
    url: str = "https://example.invalid/qr"
    qr_image_url: str = ""
    expires_in: int = 60


class _FakeLoginMgr:
    def __init__(self, flow_id: str, state: str = "done", api: _FakeApi | None = None, fail_start: bool = False):
        self.flow_id = flow_id
        self.state = state
        self.api = api or _FakeApi()
        self.fail_start = fail_start
        self.closed = False

    def methods(self):
        return ["qr"]

    async def start(self, method: str):
        if self.fail_start:
            raise RuntimeError("boom")
        return _Start(flow_id=self.flow_id)

    async def poll(self, flow_id: str):
        return SimpleNamespace(method="qr", state=self.state, error="err" if self.state != "done" else "")

    def take_api(self, flow_id: str):
        return self.api

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_l1_cloud_manager_closes_api_managers_and_bounds_dicts():
    created: list[_FakeLoginMgr] = []
    idx = 0

    def factory(region, ts):
        nonlocal idx
        idx += 1
        m = _FakeLoginMgr(f"f{idx}")
        created.append(m)
        return m

    async def ok_sync(api, region):
        return SimpleNamespace(region=region, auth_style="legacy", user_id="123456",
                               devices=[], homes=[], miio_tokens={}, ble_bindkeys={},
                               central_cert=None, warnings=[], fetched_at=1.0)

    acc = CloudAccountManager(None, store_factory=lambda k: _MemStore(),
                              login_factory=factory, sync=ok_sync)

    # Bound _logins and close evicted managers
    for _ in range(MAX_ACTIVE_LOGINS + 3):
        await acc.async_login_start("cn")
    assert len(acc._logins) == MAX_ACTIVE_LOGINS
    # First 3 evicted managers must be closed (index 0 was used by methods() probe)
    evicted = [m for m in created if m.closed]
    assert len(evicted) >= 3

    # Poll done -> closes manager and keeps active api
    fid = next(iter(acc._logins))
    mgr_done = acc._logins[fid][0]
    res = await acc.async_login_poll(fid)
    assert res["state"] == "done"
    assert mgr_done.closed is True
    active_api = acc.api
    assert active_api is not None and active_api.closed is False

    # async_close closes active api + remaining managers
    await acc.async_close()
    assert active_api.closed is True
    assert len(acc._logins) == 0

    # async_logout closes api and clears reference
    acc.api = _FakeApi()
    logout_api = acc.api
    await acc.async_logout()
    assert logout_api.closed is True
    assert acc.api is None

    # Failed sync closes the freshly taken api
    bad_api = _FakeApi()
    bad_mgr = _FakeLoginMgr("f_bad", state="done", api=bad_api)

    async def fail_sync(api, region):
        raise RuntimeError("sync boom")

    acc2 = CloudAccountManager(None, store_factory=lambda k: _MemStore(),
                               login_factory=lambda r, ts: bad_mgr, sync=fail_sync)
    await acc2.async_login_start("cn")
    r_bad = await acc2.async_login_poll("f_bad")
    assert r_bad["state"] == "error"
    assert bad_mgr.closed is True
    assert bad_api.closed is True

    # _done is bounded to MAX_DONE_LOGINS
    acc3 = CloudAccountManager(None, store_factory=lambda k: _MemStore(),
                               login_factory=factory, sync=ok_sync)
    for _ in range(MAX_DONE_LOGINS + 4):
        st = await acc3.async_login_start("cn")
        await acc3.async_login_poll(st["flow_id"])
    assert len(acc3._done) == MAX_DONE_LOGINS
    await acc3.async_close()


# ---- L2 (M): LocalExecRunner kills subprocess on cancel --------------------


@pytest.mark.asyncio
async def test_l2_local_exec_runner_kills_proc_on_cancel(monkeypatch):
    killed = False
    waited = False

    class _FakeProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(10)
            return b"", b""

        def kill(self):
            nonlocal killed
            killed = True
            self.returncode = -9

        async def wait(self):
            nonlocal waited
            waited = True
            return -9

    async def fake_exec(*argv, **kw):
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    task = asyncio.create_task(LocalExecRunner().run_argv([sys.executable, "-c", "pass"], timeout=10.0))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert killed and waited


# ---- L3 (M): gateway_root.control.run_plan closes shell on connect failure -


@pytest.mark.asyncio
async def test_l3_control_run_plan_closes_shell_on_connect_error():
    closed = False

    class _BrokenShell:
        async def connect(self):
            raise OSError("refused")

        async def run(self, cmd, timeout=10.0):
            raise AssertionError("must not run")

        async def close(self):
            nonlocal closed
            closed = True

    plan = ControlPlan(
        action="reboot",
        gateway="192.0.2.1",
        steps=[ControlStep("shell", "shell", "reboot", "reboot gateway")],
        needs_root_word=True,
    )
    with pytest.raises(OSError):
        await run_plan(plan, dry_run=False, confirm="reboot", root_word="I-UNDERSTAND", shell=_BrokenShell())
    assert closed is True


# ---- L4 (M): CertRenewer._wait awaits cancelled tasks ----------------------


@pytest.mark.asyncio
async def test_l4_cert_renewer_wait_drains_cancelled_tasks():
    cancelled_cleaned = False

    async def fake_sleep(delay: float) -> None:
        nonlocal cancelled_cleaned
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            cancelled_cleaned = True
            raise

    r = CertRenewer(current=lambda: None, issue=lambda reason: asyncio.sleep(0, result=True),
                    sleep=fake_sleep)
    r._kick.set()
    await r._wait(60.0)
    assert cancelled_cleaned is True


# ---- L5 (M): LinkClient cleans up on connect cancel and peer close ---------


@pytest.mark.asyncio
async def test_l5_link_client_cleans_up_on_peer_close_and_connect_cancel():
    # Peer sends WELCOME/READY then closes immediately -> _read_loop calls _abort cleanly
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        ftype, _, body = await C.read_frame(reader)
        assert ftype == C.HELLO
        writer.write(C.encode_frame(C.WELCOME, 0, [C.VERSION, "srv", b"0" * 16, False, None]))
        await writer.drain()
        ftype, _, _ = await C.read_frame(reader)
        assert ftype == C.AUTH
        writer.write(C.encode_frame(C.READY, 0, []))
        await writer.drain()
        await asyncio.sleep(0.02)
        writer.close()
        await writer.wait_closed()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    try:
        cli = LinkClient(Endpoint("tcp", "127.0.0.1", port), keepalive=60.0)
        await cli.connect()
        await asyncio.wait_for(cli.closed.wait(), timeout=2.0)
        # All internal tasks have been awaited and cleared
        assert cli._tasks == []
        assert cli._writer is None
    finally:
        srv.close()
        await srv.wait_closed()

    # Connect cancelled mid-handshake -> socket aborted cleanly
    hold = asyncio.Event()

    async def stall(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await hold.wait()
        writer.close()

    srv2 = await asyncio.start_server(stall, "127.0.0.1", 0)
    port2 = srv2.sockets[0].getsockname()[1]
    try:
        cli2 = LinkClient(Endpoint("tcp", "127.0.0.1", port2), connect_timeout=5.0)
        t = asyncio.create_task(cli2.connect())
        await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert cli2.closed.is_set()
        assert cli2._writer is None
    finally:
        hold.set()
        srv2.close()
        await srv2.wait_closed()
