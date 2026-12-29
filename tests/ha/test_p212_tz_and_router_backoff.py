"""P212: SGCC timestamps follow HA's configured time zone; Router WAN probes back off when they fail."""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.unihome.const import DOMAIN
from custom_components.unihome.ecosystems import router_wan, sgcc_hub
from custom_components.unihome.ecosystems.router_wan import RouterWanCoordinator
from custom_components.unihome.ecosystems.sgcc_sensor import _SGCC_METRICS, UniHomeSgccSensor


@pytest.fixture
def system_utc_ha_tz(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Process (system) TZ = UTC while HA's ``homeassistant.util.dt`` default zone differs.

    The offline ``tests/ha`` stubs have no ``homeassistant.util.dt``, so a minimal one that
    mirrors HA's ``DEFAULT_TIME_ZONE`` / ``now()`` contract is injected.
    """
    fake = ModuleType("homeassistant.util.dt")
    fake.DEFAULT_TIME_ZONE = dt.UTC  # type: ignore[attr-defined]
    fake.get_default_time_zone = lambda: fake.DEFAULT_TIME_ZONE  # type: ignore[attr-defined]
    fake.now = lambda time_zone=None: dt.datetime.now(time_zone or fake.DEFAULT_TIME_ZONE)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "homeassistant.util.dt", fake)
    import homeassistant.util as ha_util

    monkeypatch.setattr(ha_util, "dt", fake, raising=False)
    old_env = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()

    def _set(name: str) -> None:
        fake.DEFAULT_TIME_ZONE = ZoneInfo(name)  # type: ignore[attr-defined]

    try:
        yield _set
    finally:
        if old_env is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_env
        time.tzset()


def _month_sensor(metric: str = "month_usage") -> UniHomeSgccSensor:
    desc = next(d for d in _SGCC_METRICS if d.key == metric)
    bridge = SimpleNamespace(record=lambda uid: {"month": {"month": "2026-12", "usage": 10.0}})
    return UniHomeSgccSensor(bridge, "u1", desc)  # type: ignore[arg-type]


def test_sgcc_last_reset_uses_ha_time_zone_not_system(system_utc_ha_tz: Any) -> None:
    system_utc_ha_tz("Asia/Shanghai")
    assert dt.datetime.now().astimezone().utcoffset() == dt.timedelta(0)
    for metric in ("month_usage", "month_cost"):
        reset = _month_sensor(metric).last_reset
        assert reset is not None
        assert reset.utcoffset() == dt.timedelta(hours=8)
        assert reset.astimezone(dt.UTC) == dt.datetime(2026, 11, 30, 16, 0, tzinfo=dt.UTC)


def test_sgcc_tz_suffix_uses_ha_time_zone(system_utc_ha_tz: Any) -> None:
    system_utc_ha_tz("Asia/Shanghai")
    assert sgcc_hub._local_tz_suffix() == "+08:00"


def test_sgcc_tz_suffix_utc_is_not_mistaken_for_plus_eight(system_utc_ha_tz: Any) -> None:
    system_utc_ha_tz("UTC")
    assert sgcc_hub._local_tz_suffix() == "+00:00"
    system_utc_ha_tz("America/St_Johns")
    assert sgcc_hub._local_tz_suffix() in ("-03:30", "-02:30")


def _entry() -> Any:
    return SimpleNamespace(
        entry_id="uh_p212",
        domain=DOMAIN,
        options={"router_wan": {"host": "192.168.31.1"}},
        data={},
        state="loaded",
    )


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _install(monkeypatch: pytest.MonkeyPatch, hass: Any, core: Any) -> _Clock:
    async def _exec(fn: Any, *args: Any) -> Any:
        return fn(*args)

    hass.async_add_executor_job = _exec
    clock = _Clock()
    monkeypatch.setattr(router_wan.time, "monotonic", clock)
    monkeypatch.setattr(router_wan.random, "uniform", lambda a, b: 1.0)
    monkeypatch.setattr(router_wan, "get_native_core", lambda: core)
    return clock


_DESC = {
    "wan_conn_service_type": "urn:schemas-upnp-org:service:WANIPConnection:1",
    "wan_conn_control_url": "http://192.168.31.1:5351/ctl/IPConn",
}


async def test_miwifi_probe_failure_is_retried_only_after_long_interval(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"miwifi": 0}

    class _Core:
        @staticmethod
        def upnp_igd_discover(*_a: Any) -> list[str]:
            return ["http://192.168.31.1:5351/rootDesc.xml"]

        @staticmethod
        def upnp_igd_fetch_description(*_a: Any) -> dict[str, Any]:
            return dict(_DESC)

        @staticmethod
        def upnp_igd_poll_status(*_a: Any) -> dict[str, Any]:
            return {"connected": True}

        @staticmethod
        def miwifi_fetch_init_info(*_a: Any) -> str:
            calls["miwifi"] += 1
            raise ConnectionRefusedError("not a Xiaomi router")

    clock = _install(monkeypatch, hass, _Core)
    coord = RouterWanCoordinator(hass, _entry())
    await coord._async_update_data()
    clock.t += 60
    await coord._async_update_data()
    clock.t += 600
    await coord._async_update_data()
    assert calls["miwifi"] == 1
    clock.t += 3600
    await coord._async_update_data()
    assert calls["miwifi"] == 2


async def test_router_offline_ssdp_rediscovery_backs_off(
    hass: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = {"online": True}
    calls = {"discover": 0, "desc": 0}

    class _Core:
        @staticmethod
        def upnp_igd_discover(*_a: Any) -> list[str]:
            calls["discover"] += 1
            return ["http://192.168.31.1:5351/rootDesc.xml"] if state["online"] else []

        @staticmethod
        def upnp_igd_fetch_description(*_a: Any) -> dict[str, Any]:
            calls["desc"] += 1
            if not state["online"]:
                raise TimeoutError("offline")
            return dict(_DESC)

        @staticmethod
        def upnp_igd_poll_status(*_a: Any) -> dict[str, Any]:
            if not state["online"]:
                raise TimeoutError("offline")
            return {"connected": True}

        @staticmethod
        def miwifi_fetch_init_info(*_a: Any) -> str:
            return "{}"

    clock = _install(monkeypatch, hass, _Core)
    coord = RouterWanCoordinator(hass, _entry())
    await coord._async_update_data()
    assert calls["discover"] == 1

    state["online"] = False
    # Poll every 60 s for 20 minutes while the router is offline.
    for _ in range(20):
        clock.t += 60
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()
    # Without backoff: 20 multicast discoveries. With 2^n x 60 s: at t+60, +180, +420, +900.
    assert 1 + 3 <= calls["discover"] <= 1 + 5

    # Backoff delay is capped.
    for _ in range(200):
        clock.t += 60
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()
    assert coord._rediscover_at - clock.t <= router_wan._REDISCOVER_MAX_S * 1.1

    # Router returns at the same location: recovered on the next poll without waiting for SSDP.
    state["online"] = True
    clock.t += 60
    n_disc = calls["discover"]
    data = await coord._async_update_data()
    assert data["connected"] is True
    assert calls["discover"] == n_disc
    assert coord._ssdp_attempts == 0

    # After recovery the next failure re-discovers immediately again.
    state["online"] = False
    clock.t += 60
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()
    assert calls["discover"] == n_disc + 1
