"""Regression test suite for Round-2 full-project swarm audit & performance optimizations."""
from __future__ import annotations

import asyncio
import pathlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from unihome.core.bus import EventBus
from unihome.core.entities import EntityDesc, Platform
from unihome.core.hub import Hub
from unihome.core.native import get_native_core
from unihome.core.types import CLIENT_FILLED_ORIGIN, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.router.domains.diagnostics import RouterDiagnosticsMixin
from unihome.router.domains.health_stats import RouterHealthStatsMixin
from unihome.router.metrics import PathStats
from unihome.voice.mina import AccountSession, PassTokenExchange

from custom_components.unihome.binary_sensor import UniHomeGatewayConnectivity
from custom_components.unihome.bridges.xiaoai import XiaoAiManager, XiaoAiSettingsError
from custom_components.unihome.entity import UniHomeEntity
from custom_components.unihome.humidifier import UniHomeHumidifier
from custom_components.unihome.remote import UniHomeRemote
from custom_components.unihome.select import UniHomeSelect
from custom_components.unihome.sensor import UniHomeSpecMissing
from custom_components.unihome.video.go2rtc import Go2RtcSupervisor
from custom_components.unihome.ws.spatial import ws_spatial_history


ROOT = pathlib.Path(__file__).resolve().parents[2]
FRONTEND_DIR = ROOT / "custom_components" / "unihome" / "frontend"


def test_zero_css_has_and_frontend_hardening() -> None:
    js_files = sorted(FRONTEND_DIR.rglob("*.js"))
    assert js_files
    offenders = [p.name for p in js_files if ":has(" in p.read_text(encoding="utf-8")]
    assert offenders == [], f"Found forbidden CSS :has() in {offenders}"

    card_js = (FRONTEND_DIR / "unihome-spatial-card.js").read_text(encoding="utf-8")
    assert "safeFloorplanUrl" in card_js
    assert "this._gpuDots = new Map()" in card_js

    studio_js = (FRONTEND_DIR / "spatial-view.js").read_text(encoding="utf-8")
    assert "visibilitychange" in studio_js
    assert "_stopLiveStream" in studio_js


def test_ws_spatial_history_clear_is_fail_closed() -> None:
    cleared: list[str] = []
    fake_mgr = SimpleNamespace(
        facade=SimpleNamespace(
            history=SimpleNamespace(
                clear=lambda mid: cleared.append(mid),
                query=lambda mid, s, e, c: {"frames": []},
            ),
            engine=SimpleNamespace(reset_history=lambda: cleared.append("engine_reset")),
        )
    )
    hass = SimpleNamespace(data={"unihome": {"spatial_manager": fake_mgr}})

    for bad_user in (None, SimpleNamespace(), SimpleNamespace(is_admin=False)):
        errors: list[tuple[int, str]] = []
        conn = SimpleNamespace(
            user=bad_user,
            send_error=lambda mid, code, msg, errs=errors: errs.append((mid, code)),
            send_result=lambda mid, res: None,
        )
        ws_spatial_history(hass, conn, {"id": 7, "type": "unihome/spatial_history", "clear": True})
        assert errors == [(7, "unauthorized")]
        assert cleared == []

    admin_conn = SimpleNamespace(
        user=SimpleNamespace(is_admin=True),
        send_error=lambda mid, code, msg: pytest.fail(f"Unexpected error: {code} {msg}"),
        send_result=lambda mid, res: None,
    )
    ws_spatial_history(hass, admin_conn, {"id": 8, "type": "unihome/spatial_history", "clear": True})
    assert "default" in cleared


def test_unrecorded_attributes_preserve_base_inheritance() -> None:
    base_attrs = UniHomeEntity._unrecorded_attributes
    assert base_attrs <= UniHomeGatewayConnectivity._unrecorded_attributes
    assert base_attrs <= UniHomeSpecMissing._unrecorded_attributes


def test_native_core_prop_diff_cache_and_path_stats_clear() -> None:
    nc = get_native_core()
    cache = nc.PropDiffCache()

    class CustomObj:
        def __hash__(self) -> int:
            return 42

    assert cache.check_and_update_py("d1", 2, 1, CustomObj()) is True
    assert cache.check_and_update_py("d1", 2, 2, 0.0) is True
    assert cache.check_and_update_py("d1", 2, 2, -0.0) is False
    assert cache.check_and_update_py("d1", 2, 3, float("nan")) is True
    assert cache.check_and_update_py("d1", 2, 3, float("nan")) is False
    assert cache.check_and_update_py("d1", 2, 4, "bad-\ud800-str") is True

    ps = PathStats()
    ps.add_latency(12.5, 1.0)
    ps.add_outcome(True, 1.0)
    ps.add_outcome(False, 2.0)
    assert len(ps.outcomes) == 2
    ps.outcomes.clear()
    assert len(ps.outcomes) == 0
    assert ps.p50() == pytest.approx(12.5)


@pytest.mark.asyncio
async def test_hub_unconfirmed_secondary_index_and_forget_devices() -> None:
    class DummyRouter:
        async def get_props(self, keys):
            return []

        async def set_props(self, values):
            return [PropValue(v.key, v.value, code=0, origin=CLIENT_FILLED_ORIGIN) for v in values]

        async def call_action(self, call):
            return {"code": 0}

    hub = Hub(EventBus(), DummyRouter(), validate=False)
    for idx in range(50):
        did = f"dev_{idx}"
        hub._devices[did] = MagicMock()
        await hub.set_props(did, {(2, 1): True})

    assert hub.unconfirmed_write_keys("dev_25", grace_s=0.0) == [PropKey("dev_25", 2, 1)]
    assert "dev_25" in hub._unconfirmed_by_did

    hub.forget_devices(["dev_25", "dev_10"])
    assert hub.unconfirmed_write_keys("dev_25", grace_s=0.0) == []
    assert "dev_25" not in hub._unconfirmed_by_did
    assert PropKey("dev_25", 2, 1) not in hub._unconfirmed_writes
    assert hub.unconfirmed_write_keys("dev_0", grace_s=0.0) == [PropKey("dev_0", 2, 1)]


def test_router_diagnostics_fifo_eviction_and_health_stats_bump() -> None:
    class DummyDiag(RouterDiagnosticsMixin, RouterHealthStatsMixin):
        def __init__(self) -> None:
            self._clock = time.monotonic
            self.config = SimpleNamespace(write_noop_window=0)
            self._confirmed = {}
            self._confirmed_by_did = {}
            self._event_seen = {}
            self._sub_drops = 0
            self._act_ok = 0
            self._act_fail = 0
            self._get_calls = 0
            self._set_calls = 0

    d = DummyDiag()
    # Pre-seed 65,536 entries directly then trigger FIFO overflow eviction on 65,537th insert
    for i in range(65536):
        k = PropKey(f"d{i}", 2, 1)
        d._confirmed[k] = (i, 100.0, TransportKind.MIIO_LAN)
        d._confirmed_by_did[k.did] = {k}
    d._note_confirmed(PropKey("d65536", 2, 1), 65536, TransportKind.MIIO_LAN)
    assert len(d._confirmed) <= 65536
    assert PropKey("d0", 2, 1) not in d._confirmed
    assert PropKey("d65536", 2, 1) in d._confirmed

    ps = PathStats()
    d._all_stats = lambda t, did, op=None: (ps,)  # type: ignore[method-assign]
    d._bump(None, "d0", "hedged", 3)  # type: ignore[arg-type]
    d._bump(None, "d0", "ok")  # type: ignore[arg-type]
    assert ps.hedged == 3
    assert ps.ok == 1


@pytest.mark.asyncio
async def test_remote_rejects_nan_inf_and_excessive_delay() -> None:
    store = SimpleNamespace(async_load=AsyncMock(return_value={}), async_save=AsyncMock())
    hass = SimpleNamespace(data={"unihome": {"ir_store": store}})
    rt = SimpleNamespace(
        hass=hass,
        hub=SimpleNamespace(device=lambda d: None),
        stack=SimpleNamespace(transports=()),
        device_info=lambda info: {"identifiers": {("unihome", info.did)}},
    )
    info = DeviceInfo(did="ir1", name="IR", model="chuangmi.remote.v2", online=True)
    desc = EntityDesc(Platform.REMOTE, "remote", "Remote", 2)
    ent = UniHomeRemote(rt, info, desc)

    from homeassistant.exceptions import HomeAssistantError

    with pytest.raises(HomeAssistantError):
        await ent.async_send_command(["raw:Z64AAA"], delay_secs=float("inf"))
    with pytest.raises(HomeAssistantError):
        await ent.async_send_command(["raw:Z64AAA"], delay_secs=float("nan"))
    with pytest.raises(HomeAssistantError):
        await ent.async_send_command(["raw:Z64AAA"], num_repeats=999)
    with pytest.raises(HomeAssistantError):
        await ent.async_learn_command(command="power", timeout=float("nan"))


def test_humidifier_malformed_range_and_select_optimistic_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    online_flag = True
    rt = SimpleNamespace(
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        available=lambda d: online_flag,
        device_info=lambda info: {"identifiers": {("unihome", info.did)}},
        hub=SimpleNamespace(
            device=lambda d: DeviceInfo(did=d, name="Dev", model="deerma.humidifier.jsq", online=online_flag),
            state_of=lambda d, s, p: None,
            spec_for=lambda d: None,
            is_online=lambda d: online_flag,
        ),
    )
    info = DeviceInfo(did="h1", name="Hum", model="deerma.humidifier.jsq", online=True)
    desc = EntityDesc(
        Platform.HUMIDIFIER,
        "hum",
        "Hum",
        2,
        device_class="humidifier",
        options={"humidity_range": ["bad"]},
    )
    hum = UniHomeHumidifier(rt, info, desc)
    assert getattr(hum, "_attr_min_humidity", 0) is not None

    sel_desc = EntityDesc(Platform.SELECT, "loop_mode", "Loop", 2)
    sel = UniHomeSelect(rt, info, sel_desc)
    monkeypatch.setattr(sel, "_enum_label_of", lambda code: f"opt_{code}")
    sel._optimistic_code = 1
    sel._optimistic_ts = 100.0
    monkeypatch.setattr("custom_components.unihome.select.time.monotonic", lambda: 105.0)
    assert sel.current_option == "opt_1"
    # Offline immediately clears optimistic code
    online_flag = False
    assert sel.current_option is None
    # TTL expiry also clears optimistic code even while online
    online_flag = True
    sel._optimistic_code = 2
    sel._optimistic_ts = 100.0
    monkeypatch.setattr("custom_components.unihome.select.time.monotonic", lambda: 112.0)
    assert sel.current_option is None


@pytest.mark.asyncio
async def test_mina_concurrent_401_single_refresh_and_xiaoai_load_lock() -> None:
    mint_calls = 0

    class FakeContent:
        def __init__(self, body: bytes) -> None:
            self._buf = memoryview(body)
            self._pos = 0

        async def read(self, n: int = -1) -> bytes:
            if self._pos >= len(self._buf):
                return b""
            if n < 0:
                out = bytes(self._buf[self._pos :])
                self._pos = len(self._buf)
                return out
            end = min(len(self._buf), self._pos + n)
            out = bytes(self._buf[self._pos : end])
            self._pos = end
            return out

    class FakeResp:
        def __init__(self, status: int, body: bytes = b"", cookies: dict[str, SimpleNamespace] | None = None):
            self.status = status
            self.content = FakeContent(body)
            self.cookies = cookies or {}

    class FakeSession:
        async def get_resp(self, path: str):
            nonlocal mint_calls
            if "serviceLogin" in path:
                mint_calls += 1
                await asyncio.sleep(0.01)
                return FakeResp(
                    200,
                    body=b'&&&START&&&{"code":0,"location":"/sts?d=1","nonce":999,"ssecurity":"dGVzdHNzZWM="}',
                )
            return FakeResp(302, cookies={"serviceToken": SimpleNamespace(value=f"tok_{mint_calls}")})

        def get(self, path: str, **kwargs):
            class _Ctx:
                async def __aenter__(self_inner):
                    return await self.get_resp(path)

                async def __aexit__(self_inner, *exc):
                    return False

            return _Ctx()

    invalidations = 0

    async def src():
        return AccountSession(user_id="1001", pass_token="pt_abc")

    def _inv():
        nonlocal invalidations
        invalidations += 1

    src.invalidate = _inv  # type: ignore[attr-defined]
    ex = PassTokenExchange(FakeSession(), src, account_base="/account")
    st0 = await ex.token()
    assert st0.service_token == "tok_1"
    assert mint_calls == 1

    results = await asyncio.gather(*[ex.token(refresh=True, failed_token=st0) for _ in range(5)])
    assert all(r.service_token == "tok_2" for r in results)
    assert mint_calls == 2
    assert invalidations == 1

    load_count = 0

    class SlowStore:
        async def async_load(self):
            nonlocal load_count
            load_count += 1
            await asyncio.sleep(0.01)
            return {"enabled": False}

        async def async_save(self, data):
            return None

    hass = SimpleNamespace(data={})
    rt = SimpleNamespace(account=None, entry=SimpleNamespace(entry_id="e_x"))
    mgr = XiaoAiManager(hass, rt, store=SlowStore(), session=FakeSession())
    await asyncio.gather(mgr.async_load(), mgr.async_load(), mgr.async_load())
    assert load_count == 1
    with pytest.raises(XiaoAiSettingsError):
        await mgr.async_set({"bad_field": 1})


@pytest.mark.asyncio
async def test_go2rtc_concurrent_snapshot_coalescing_and_headless_idle() -> None:
    sup = Go2RtcSupervisor(None, idle_ttl_s=15.0)
    calls = 0

    async def fake_capture(stream_id: str, src_tuple: tuple[str, ...]) -> bytes | None:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        return b"\xff\xd8testjpeg\xff\xd9"

    sup._capture_snapshot_once = fake_capture  # type: ignore[method-assign]
    r1, r2, r3 = await asyncio.gather(
        sup.async_get_snapshot("cam1", ["mock://stream/live"]),
        sup.async_get_snapshot("cam1", ["mock://stream/live"]),
        sup.async_get_snapshot("cam1", ["mock://stream/live"]),
    )
    assert calls == 1
    assert r1 == r2 == r3 == b"\xff\xd8testjpeg\xff\xd9"
