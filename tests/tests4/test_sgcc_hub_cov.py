"""Coverage for custom_components.unihome.ecosystems.sgcc_hub (loop, start/stop, sync, statistics)."""
from __future__ import annotations

import asyncio
import datetime as dt
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.ecosystems import sgcc_hub
from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
from unihome.platforms.sgcc import ApiError, ApiRateLimited, SGCCApi

CFG = {
    "enabled": True,
    "account": "13800009999",
    "password": "pw",
    "daily_budget": 1,
    "fresh_hours": 2,
}


def _runtime(cfg: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(option=lambda k: cfg if k == "sgcc" else {})


class _Api:
    cooldown_until = 0.0
    accounts_rows: list[dict[str, Any]] = []
    fail = False

    def __init__(self, **kw: Any) -> None:
        self.kw = kw

    def connect(self) -> None:
        if _Api.fail:
            raise ApiError("down", "x")

    def accounts(self) -> list[dict[str, Any]]:
        return _Api.accounts_rows

    def balance(self, acct: dict) -> dict:
        return {"sumMoney": "1"}

    def month_bills(self, acct: dict, year: int) -> dict:
        return {"mothEleList": [{"month": f"{year}-01", "monthEleNum": "10", "monthEleCost": "5"}]}

    def daily(self, acct: dict, start: str, end: str) -> list[dict]:
        return [{"day": end.replace("-", ""), "dayElePq": "4", "thisVPq": "1", "thisPPq": "1"}]


@pytest.fixture(autouse=True)
def _reset_api() -> None:
    _Api.accounts_rows = [{"consNo_dst": "3500000000012", "proNo": "35"}, {"proNo": "35"}]
    _Api.fail = False
    _Api.cooldown_until = 0.0


def _hub(tmp_path: Path, cfg: dict[str, Any] | None = None, **kw: Any) -> SgccHub:
    kw.setdefault("api_factory", lambda **k: _Api(**k))
    return SgccHub(SimpleNamespace(config=None), _runtime(CFG if cfg is None else cfg), data_dir=tmp_path, **kw)


def test_storage_dir_and_timezone_helpers(tmp_path: Path) -> None:
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda *a: str(tmp_path.joinpath(*a))))
    assert sgcc_hub._storage_dir(hass) == tmp_path / ".storage" / "unihome_sgcc"
    assert sgcc_hub._storage_dir(SimpleNamespace()).name == "unihome_sgcc"
    suffix = sgcc_hub._local_tz_suffix()
    assert suffix[0] in "+-" and suffix[3] == ":"
    spans = sgcc_hub._year_spans(dt.date(2025, 12, 20), dt.date(2026, 1, 5))
    assert spans == [("2025-12-20", "2025-12-31"), ("2026-01-01", "2026-01-05")]
    assert sgcc_hub._year_spans(dt.date(2026, 2, 1), dt.date(2026, 1, 1)) == []


async def test_run_blocking_prefers_hass_executor(tmp_path: Path) -> None:
    seen: list[str] = []

    async def job(fn: Any, *args: Any) -> Any:
        seen.append("hass")
        return fn(*args)

    hub = SgccHub(SimpleNamespace(config=None, async_add_executor_job=job), _runtime(CFG), data_dir=tmp_path)
    assert await hub._run_blocking(lambda x: x + 1, 1) == 2
    assert seen == ["hass"]
    assert await _hub(tmp_path)._run_blocking(lambda x: x * 2, 3) == 6


async def test_start_and_stop_manage_the_background_task(tmp_path: Path) -> None:
    cfg = dict(CFG)
    started: list[str] = []

    def bg(coro: Any, name: str) -> asyncio.Task:
        started.append(name)
        return asyncio.get_running_loop().create_task(coro)

    hass = SimpleNamespace(config=None, async_create_background_task=bg)
    hub = SgccHub(hass, _runtime(cfg), data_dir=tmp_path)
    hub.start()
    first = hub._task
    assert first is not None and started == ["unihome_sgcc_sync"]
    hub.start()                       # already running: no second task
    assert hub._task is first and len(started) == 1
    cfg["enabled"] = False
    hub.start()                       # disabled: running task is cancelled
    assert hub._task is None
    with pytest.raises(asyncio.CancelledError):
        await first
    hub.start()                       # disabled and nothing running
    await hub.async_close()           # no task: no-op

    cfg["enabled"] = True
    hub.start()
    assert hub._task is not None
    await hub.async_close()
    assert hub._task is None

    # without a background-task helper nothing is started
    quiet = _hub(tmp_path)
    quiet.start()
    assert quiet._task is None


class _SleepProxy:
    """Stands in for `asyncio` inside sgcc_hub only; sleep() waits for an explicit release."""

    def __init__(self) -> None:
        self.requested: list[float] = []
        self.release: asyncio.Queue[None] = asyncio.Queue()
        self.parked = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        self.requested.append(seconds)
        self.parked.set()
        await self.release.get()

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


async def test_periodic_loop_syncs_then_stops_when_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proxy = _SleepProxy()
    monkeypatch.setattr(sgcc_hub, "asyncio", proxy)
    cfg = dict(CFG)
    hub = _hub(tmp_path, cfg)
    calls: list[bool] = []

    async def fake_sync(*, force: bool = False) -> dict:
        calls.append(force)
        raise RuntimeError("boom")      # failures are swallowed by the loop

    monkeypatch.setattr(hub, "async_sync", fake_sync)
    task = asyncio.get_running_loop().create_task(hub._loop())
    await proxy.parked.wait()
    assert proxy.requested == [2 * 3600]
    proxy.parked.clear()
    proxy.release.put_nowait(None)
    await proxy.parked.wait()           # second sleep reached means the first sync ran and failed
    assert calls == [False]
    cfg["enabled"] = False
    proxy.release.put_nowait(None)
    await task                          # disabled after waking: the loop ends on its own

    # disabled before the first sleep
    await hub._loop()


async def test_periodic_loop_stops_when_account_removed_before_sleep(tmp_path: Path) -> None:
    hub = _hub(tmp_path, {"enabled": True, "account": ""})
    await hub._loop()


def test_gate_enforces_daily_budget_and_default_api_is_built(tmp_path: Path) -> None:
    captured: dict[str, Any] = {}

    def factory(**kw: Any) -> _Api:
        captured.update(kw)
        return _Api(**kw)

    hub = _hub(tmp_path, api_factory=factory)
    hub._make_api(CFG)
    gate = captured["login_gate"]
    gate()
    with pytest.raises(ApiRateLimited, match="budget exhausted"):
        gate()
    real = SgccHub(SimpleNamespace(config=None), _runtime(CFG), data_dir=tmp_path)._make_api({"account": 5})
    assert isinstance(real, SGCCApi) and real.account == "5"
    real.close()


def test_sync_blocking_resyncs_from_stored_history(tmp_path: Path) -> None:
    hub = _hub(tmp_path)
    assert hub._sync_blocking(CFG) == ["3500000000012"]     # the row without an id is skipped
    snap = hub._store.account_snapshot("3500000000012")
    assert snap["daily"] and snap["balance"]["amount_due"] == 1.0
    _Api.cooldown_until = 123.0
    assert hub._sync_blocking(CFG) == ["3500000000012"]      # second pass starts from the stored last day
    assert hub.cooldown_until == 123.0
    _Api.fail = True
    with pytest.raises(ApiError):
        hub._sync_blocking(CFG)


def test_publish_statistics_through_importer_and_via_ha_recorder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    series = [{
        "mean_type": 0, "name": "n", "source": "sgcc", "statistic_id": "sgcc:x", "unit_class": None,
        "unit_of_measurement": "CNY",
        "stats": [{"start": "2026-11-01T00:00:00+08:00", "state": 1, "sum": 2}],
    }]
    assert _hub(tmp_path)._publish_statistics([]) == 0
    got: list[Any] = []
    hub = _hub(tmp_path, stats_importer=lambda h, m, r: got.append((m, r)))
    assert hub._publish_statistics(series) == 1
    assert got[0][0]["statistic_id"] == "sgcc:x" and got[0][1][0]["sum"] == 2

    plain = _hub(tmp_path)
    for name in ("homeassistant", "homeassistant.components", "homeassistant.components.recorder",
                 "homeassistant.components.recorder.models"):
        monkeypatch.setitem(sys.modules, name, None)
    assert plain._publish_statistics(series) == 0           # recorder not importable

    pushed: list[Any] = []
    recorder = types.ModuleType("homeassistant.components.recorder")
    models = types.ModuleType("homeassistant.components.recorder.models")
    recorder.statistics = SimpleNamespace(
        StatisticMeanType=lambda v: ("mean", v),
        async_add_external_statistics=lambda hass, meta, rows: pushed.append((meta, rows)),
    )
    models.statistics = SimpleNamespace(
        StatisticMetaData=lambda **kw: SimpleNamespace(**kw),
        StatisticData=lambda **kw: SimpleNamespace(**kw),
    )
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder", recorder)
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder.models", models)
    assert plain._publish_statistics(series) == 1
    meta, rows = pushed[0]
    assert meta.statistic_id == "sgcc:x" and rows[0].sum == 2.0 and meta.mean_type == ("mean", 0)


async def test_async_sync_paths(tmp_path: Path) -> None:
    imported: list[Any] = []
    cfg = dict(CFG, enabled=False)
    hub = _hub(tmp_path, cfg, stats_importer=lambda h, m, r: imported.append(m))
    skipped = await hub.async_sync()
    assert skipped["reason"] == "disabled"

    cfg["password"] = ""
    with pytest.raises(ValueError, match="must be configured"):
        await hub.async_sync(force=True)
    cfg["password"] = "pw"

    _Api.fail = True
    with pytest.raises(ApiError):
        await hub.async_sync(force=True)
    assert hub.last_error == "down"
    _Api.fail = False

    cfg["enabled"] = True
    done = await hub.async_sync()
    assert done["skipped"] is False and done["accounts"] == 1 and done["imported_series"] >= 2
    assert hub.last_error == ""
    fresh = await hub.async_sync()
    assert fresh["reason"] == "fresh"
    assert hub.last_sync_at <= time.time()

    # a hub that starts with a recent sync stored on disk is fresh immediately
    other = _hub(tmp_path, cfg)
    assert (await other.async_sync())["reason"] == "fresh"


def test_status_payload_masks_account_and_reports_cooldown(tmp_path: Path) -> None:
    hub = _hub(tmp_path, {"enabled": True, "account": "123", "password": ""})
    hub.cooldown_until = time.time() + 100
    status = hub.status_payload()
    assert status["account_masked"] == "***" and status["has_password"] is False
    assert status["cooldown_active"] is True and status["accounts"] == []
    assert _hub(tmp_path / "e", {"enabled": False}).status_payload()["account_masked"] == ""
