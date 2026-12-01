"""End-to-end: the fake home (``home.py``) behind build_stack -> router -> Hub -> HA -> panel.

Every scenario asserts which path the router used and how long the command took through
the HA runtime (``rt.async_set`` / ``rt.hub.get_props``). Budgets are the fake device time
of the path plus a fixed allowance for UniHome's own code (``OVERHEAD_MS``), generous on
purpose so the suite stays green on a loaded machine; ``measure.py`` records the real
numbers in docs/perf.md.
"""
from __future__ import annotations

import asyncio
import statistics
import time

import pytest
from homeassistant.exceptions import HomeAssistantError

from unihome.core.types import PropKey, TransportKind

from .helpers import record, until
from .home import LAYOUT, Home

K = TransportKind
OVERHEAD_MS = 25.0                 # UniHome's own share allowed on top of the device time
EXPECTED = {"1001": "xiaomihub", "1002": "gateway_root", "1003": "miio_lan#2",
            "1004": "miio_lan", "1005": "cloud_http"}
FAST_ROUTER = {"attempt_timeout": 0.3, "breaker_cooldown": 0.2, "breaker_max_cooldown": 0.4}


def budget_ms(path: str) -> float:
    """Median budget: device time plus UniHome's allowance."""
    return LAYOUT[path][2] * 1000.0 + OVERHEAD_MS


def once_ms(path: str) -> float:
    """Single-shot budget: one sample, so twice the allowance (scheduler noise)."""
    return LAYOUT[path][2] * 1000.0 + 2 * OVERHEAD_MS


@pytest.fixture
def home(hass, spec_loader):
    return Home(hass, spec_loader, router=FAST_ROUTER)


async def timed(coro) -> float:
    t0 = time.perf_counter()
    await coro
    return (time.perf_counter() - t0) * 1000.0


def first(rt, did: str, op: str = "write") -> str:
    return rt.stack.router.explain(did)["ops"][op]["order"][0]


def live(home, entry) -> list[str]:
    return [u for u, e in home.entities(entry).items() if not getattr(e, "removed", False)]


def calls(home, path: str, op: str = "set", did: str | None = None) -> int:
    return sum(1 for o, d in home.paths[path].calls if o == op and (did is None or d == did))


# ------------------------------------------------------------------ boot and paths

async def test_boot_builds_every_path_and_picks_the_expected_one(hass, home, ws):
    entry = await home.boot()
    rt = entry.runtime_data
    names = sorted(rt.stack.router.name_of(t) for t in rt.stack.router.transports)
    assert names == sorted(LAYOUT)
    assert set(rt.hub.devices) == set(EXPECTED)
    _, _, res = await ws("unihome/devices")
    rows = {d["did"]: d for d in res["devices"]}
    for did, path in EXPECTED.items():
        assert rows[did]["path"] == path, did
        assert rows[did]["badge"]["locality"] == ("cloud" if path.startswith("cloud") else "local")
    assert rows["1001"]["fallbacks"] == ["gateway_root", "central_mips", "miio_lan", "cloud_http"]
    assert {p["name"] for p in rows["1002"]["paths"]} == {"gateway_root", "gateway_root#2", "cloud_http"}
    _, _, st = await ws("unihome/status")
    assert {r["kind"] for r in st["transports"] if r["enabled"]} >= {
        "xiaomihub", "gateway_root", "central_mips", "miio_lan", "cloud_http", "cloud_mqtt"}
    ents = home.entities(entry)
    assert {u.split("_")[0] for u in ents} == set(EXPECTED)


async def test_every_path_meets_its_latency_budget(hass, home, ws):
    """Pin each device to each path it has (panel ``path_set``), write and read through HA.

    Regression (R6 t-e2e): the runtime pinned by kind, so "gateway_root#2" pinned the first
    rooted gateway."""
    entry = await home.boot()
    rt = entry.runtime_data
    pairs = [(did, name) for name, (_, dids, _, _) in LAYOUT.items() for did in dids
             if not name.startswith("cloud_mqtt")]
    for did, name in pairs:
        _, _, res = await ws("unihome/path_set", did=did, path=name)
        assert res == {"did": did, "path": name}, (did, name, res)
        assert rt.stack.router.pinned(did) == name
        before = calls(home, name, "set", did)
        w = [await timed(rt.async_set(did, {(2, 1): i % 2 == 0})) for i in range(8)]
        r = [await timed(rt.hub.get_props([PropKey(did, 2, 1)])) for _ in range(8)]
        assert calls(home, name, "set", did) - before == 8, (did, name)
        assert statistics.median(w) < budget_ms(name), (did, name, w)
        assert statistics.median(r) < budget_ms(name), (did, name, r)
        m = rt.stack.router.metrics(did)[name]
        assert m["ops"]["write"]["ok"] >= 8
        record("path_budget", did=did, path=name, device_ms=LAYOUT[name][2] * 1000,
               write_p50_ms=round(statistics.median(w), 2), read_p50_ms=round(statistics.median(r), 2),
               router_write_p50_ms=round(m["ops"]["write"]["p50_ms"], 2), budget_ms=budget_ms(name))
    await ws("unihome/path_set", did="1002", path=None)
    assert rt.stack.router.pinned("1002") is None


# ------------------------------------------------------------------ cold boot offline

async def test_cold_boot_with_everything_offline_then_paths_come_up(hass, home, ws):
    """Regression (R6 t-e2e): a stored pin whose path was not up at setup was dropped for good
    (``router.pin`` raised, the runtime recorded it as applied); it now waits and applies."""
    home.before_start.append(lambda t: setattr(t, "start_fails", True) or setattr(t, "up_now", False))
    entry = await home.boot(extra={"pins": {"1002": "gateway_root#2"}})
    assert entry.state == "loaded"
    rt = entry.runtime_data
    assert rt.hub.devices == {} or all(not rt.available(d) for d in rt.hub.devices)
    _, _, st = await ws("unihome/status")
    assert st is not None and not [r for r in st["transports"] if r.get("connected")]
    with pytest.raises(HomeAssistantError):
        await rt.async_set("1001", {(2, 1): True})
    home.before_start.clear()
    for name in ("gateway_root#2", "gateway_root", "xiaomihub"):
        home.paths[name].up()
    await hass.async_block_till_done()
    assert await until(lambda: "1001_light" in str(list(home.entities(entry))) or
                       any(u.startswith("1001_") for u in home.entities(entry)))
    assert rt.available("1001") and rt.available("1002")
    assert await timed(rt.async_set("1001", {(2, 1): True})) < once_ms("xiaomihub")
    assert home.world.state[("1001", 2, 1)] is True and calls(home, "xiaomihub", "set", "1001") == 1
    # the pin stored before the device existed is applied once the device is reachable
    await rt.async_set("1002", {(2, 1): True})
    assert calls(home, "gateway_root#2", "set", "1002") == 1, home.paths["gateway_root#2"].calls
    assert rt.stack.router.pinned("1002") == "gateway_root#2"


# ------------------------------------------------------------------ cloud down

async def test_cloud_down_local_paths_unaffected(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    home.paths["cloud_http"].down = True
    home.paths["cloud_mqtt"].drop()
    for did, path in EXPECTED.items():
        if path.startswith("cloud"):
            continue
        ms = await timed(rt.async_set(did, {(2, 1): True}))
        assert ms < once_ms(path) and first(rt, did) == path, (did, ms)
    # the cloud-only device fails, quickly once its circuit is open
    for _ in range(3):
        with pytest.raises(HomeAssistantError):
            await rt.async_set("1005", {(2, 1): True})
    n = calls(home, "cloud_http", "set", "1005")
    ms = await timed(_swallow(rt.async_set("1005", {(2, 1): True})))
    assert calls(home, "cloud_http", "set", "1005") == n and ms < 10.0     # fail fast, no request
    record("cloud_down_open_circuit", fail_ms=round(ms, 2))
    ex = rt.stack.router.explain("1005")
    assert ex["ops"]["write"]["paths"][0]["circuit"] == "open"
    # cloud back: the half-open probe lets the next command through after the cooldown
    home.paths["cloud_http"].down = False
    await asyncio.sleep(0.25)
    await rt.async_set("1005", {(2, 1): True})
    assert home.world.state[("1005", 2, 1)] is True


async def _swallow(coro):
    try:
        await coro
    except HomeAssistantError:
        pass


# ------------------------------------------------------------------ hub down mid-command

async def test_hub_hangs_mid_write_fails_over_within_the_timeout(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    await rt.async_set("1001", {(2, 1): False})
    hub = home.paths["xiaomihub"]
    hub.hang = True
    t0 = time.perf_counter()
    task = asyncio.ensure_future(rt.async_set("1001", {(2, 2): 77}))
    assert await until(lambda: hub.inflight == 1)
    await task
    ms = (time.perf_counter() - t0) * 1000
    record("hub_hangs_mid_write", failover_ms=round(ms, 1), attempt_timeout_ms=300)
    assert home.world.state[("1001", 2, 2)] == 77
    assert calls(home, "gateway_root", "set", "1001") == 1
    assert 300 <= ms < 300 + once_ms("gateway_root"), ms
    # R8 ordering guard: inside the hub's cap window later writes skip the cut hub, so they
    # pay no second timeout and cannot be overtaken by the cut write landing late
    later = [await timed(rt.async_set("1001", {(2, 2): v})) for v in (78, 79, 80)]
    record("hub_hangs_after_cut", write_ms=[round(x, 2) for x in later])
    assert home.world.state[("1001", 2, 2)] == 80
    assert all(x < once_ms("gateway_root") for x in later), later
    assert calls(home, "xiaomihub", "set", "1001") == 2      # the first write and the cut one
    hub_row = next(p for p in rt.stack.router.explain("1001")["ops"]["write"]["paths"]
                   if p["name"] == "xiaomihub")
    assert "write_guard" in hub_row["why"] and hub_row["rank"] > 0


async def test_hub_hangs_mid_action_is_not_repeated_elsewhere(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    home.paths["xiaomihub"].hang = True
    t0 = time.perf_counter()
    with pytest.raises(HomeAssistantError):
        await rt.async_action("1001", 3, 1)
    assert (time.perf_counter() - t0) < 0.3 + 0.1
    assert home.world.actions == []                   # may have run on the hub: not sent again
    assert calls(home, "gateway_root", "action") == 0
    home.paths["xiaomihub"].hang = False
    home.paths["xiaomihub"].down = True               # refused (not a timeout): fails over
    await rt.async_action("1001", 3, 1)
    assert [p for p, _ in home.world.actions] == ["gateway_root"]


async def test_hub_drops_mid_session_availability_moves_traffic_at_once(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    hub = home.paths["xiaomihub"]
    hub.drop()                                        # availability False -> circuit forced open
    await hass.async_block_till_done()
    assert first(rt, "1001") == "gateway_root"
    assert rt.available("1001")                       # other paths still have it
    ms = await timed(rt.async_set("1001", {(2, 1): True}))
    record("hub_drops_availability", write_ms=round(ms, 2))
    assert ms < once_ms("gateway_root") and calls(home, "xiaomihub", "set") == 0
    hub.up()
    await hass.async_block_till_done()
    assert first(rt, "1001") == "xiaomihub"


# ------------------------------------------------------------------ path flaps and slow paths

async def test_flapping_hub_is_demoted_then_returns(hass, spec_loader):
    home = Home(hass, spec_loader, router={**FAST_ROUTER, "failure_memory": 0.5, "demote_min_attempts": 4})
    entry = await home.boot()
    rt = entry.runtime_data
    hub = home.paths["xiaomihub"]
    ok = 0
    for i in range(20):
        hub.fail_next = 1 if i % 2 == 0 else 0        # every other request fails
        await rt.async_set("1001", {(2, 2): i + 1})
        ok += home.world.state[("1001", 2, 2)] == i + 1
    assert ok == 20                                   # every command landed
    record("flapping_hub", commands=20, hub_attempts=calls(home, "xiaomihub", "set", "1001"))
    assert calls(home, "xiaomihub", "set", "1001") < 12   # demoted: stopped trying it first
    ex = rt.stack.router.explain("1001")["ops"]["write"]["paths"]
    rows = {r["name"]: r for r in ex}
    assert ex[0]["name"] == "gateway_root" and "demoted_failures" in rows["xiaomihub"]["why"]
    assert ex[-1]["name"] == "xiaomihub"              # after every working path
    await asyncio.sleep(0.55)                         # failures age out
    assert first(rt, "1001") == "xiaomihub"


async def test_availability_flaps_settle_on_the_last_state(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    gw = home.paths["gateway_root#2"]
    for _ in range(10):
        gw.drop()
        gw.up()
    await hass.async_block_till_done()
    assert rt.available("1002")
    assert rt.stack.router.explain("1002")["ops"]["write"]["paths"][1]["circuit"] == "closed"
    for _ in range(5):
        home.paths["gateway_root"].drop()
        gw.drop()
        home.paths["gateway_root"].up()
    await hass.async_block_till_done()
    assert first(rt, "1002") == "gateway_root"
    await rt.async_set("1002", {(2, 1): True})
    assert calls(home, "gateway_root#2", "set") == 0


async def test_slow_hub_loses_reads_to_a_faster_path(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    home.paths["xiaomihub"].delay = 0.045             # 45 ms vs 4 ms on the rooted gateway
    key = [PropKey("1001", 2, 1)]
    for _ in range(12):
        await rt.hub.get_props(key)
    ex = rt.stack.router.explain("1001")["ops"]["read"]
    assert ex["order"][0] == "gateway_root" and "faster" in ex["paths"][0]["why"]
    r = [await timed(rt.hub.get_props(key)) for _ in range(10)]
    assert statistics.median(r) < budget_ms("gateway_root"), r
    record("slow_hub_reads_move", read_p50_ms=round(statistics.median(r), 2), slow_ms=45)


async def test_hedged_read_answers_when_the_first_path_stalls(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    key = [PropKey("1001", 2, 1)]
    for _ in range(25):                               # learn the hub's p95 (~2 ms)
        await rt.hub.get_props(key)
    home.paths["xiaomihub"].delay = 0.250             # stalls, but still answers
    ms = await timed(rt.hub.get_props(key))
    record("hedged_read_stalled_hub", read_ms=round(ms, 1), stalled_ms=250)
    m = rt.stack.router.metrics("1001")
    assert m["gateway_root"]["ops"]["read"]["hedge_wins"] >= 1
    assert ms < 120, ms


# ------------------------------------------------------------------ duplicates and replays

async def test_duplicate_and_replayed_events_reach_ha_once(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    seen = []
    rt.subscribe("1001", lambda kind, payload: seen.append(payload) if kind == "event" else None)
    hub, gw = home.paths["xiaomihub"], home.paths["gateway_root"]
    hub.event("1001", 3, 1, [{"piid": 1, "value": 1}])
    gw.event("1001", 3, 1, [{"piid": 1, "value": 1}])            # same event, second path
    hub.event("1001", 3, 1, [{"piid": 1, "value": 1}], ts=seen[0].ts)   # exact resend
    assert len(seen) == 1 and seen[0].source is K.XIAOMIHUB
    old_ts = time.monotonic() - 5
    hub.drop()
    await asyncio.sleep(0.01)
    hub.up()
    hub.event("1001", 3, 1, [{"piid": 1, "value": 2}], ts=old_ts)   # replay after reconnect
    assert len(seen) == 1
    hub.event("1001", 3, 1, [{"piid": 1, "value": 3}])              # a genuinely new one
    assert len(seen) == 2
    assert rt.supervisor.events.dropped["other_path"] == 1
    late = rt.stack.router.explain("1001")["ops"]["event"]["sources"]
    assert {s["name"] for s in late} >= {"xiaomihub", "gateway_root"}


async def test_replayed_old_prop_does_not_roll_state_back(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    hub = home.paths["xiaomihub"]
    stale = time.monotonic() - 10
    hub.emit("1001", 2, 2, 90)
    hub.emit("1001", 2, 2, 10, ts=stale)                      # an old value resent
    await hass.async_block_till_done()
    assert rt.value("1001", 2, 2) == 90


# ------------------------------------------------------------------ BLE and miio LAN push

async def test_ble_and_lan_push_devices_are_not_polled(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    for p in home.paths.values():
        p.calls.clear()
    assert await rt.async_poll_once() == 3                    # 1003 aqara, 1004 no LAN push yet, 1005
    assert home.ble_beacon(rt) >= 2                          # the real BLE adapter decodes it
    assert rt.stack.router.push_sources("1005") == [K.BLE]
    home.paths["miio_lan"].lan_push.add("1004")
    home.paths["cloud_http"].calls.clear()
    assert await rt.async_poll_once() == 1                    # only 1003 left
    assert not [c for c in home.paths["cloud_http"].calls if c[1] == "1005"]


# ------------------------------------------------------------------ token expiry and cert renewal

async def test_cert_renewal_moves_central_without_losing_commands(hass, home):
    entry = await home.boot()
    rt = entry.runtime_data
    central = home.paths["central_mips"]
    renewed = []

    def notify_cert_changed():
        renewed.append(time.monotonic())
        central.drop()                                        # reconnects with the new cert
        hass.loop.call_later(0.05, central.up)

    central.notify_cert_changed = notify_cert_changed
    await ws_pin(rt, "1001", "central_mips")
    await rt.async_set("1001", {(2, 1): True})
    assert calls(home, "central_mips", "set") == 1
    rt.account._cert_renewed()
    assert renewed
    await rt.async_set("1001", {(2, 1): False})                # during the reconnect
    assert home.world.state[("1001", 2, 1)] is False
    assert calls(home, "central_mips", "set") == 1             # went to a fallback
    assert await until(lambda: central.health.connected)
    await rt.async_set("1001", {(2, 1): True})
    assert calls(home, "central_mips", "set") == 2             # pinned path back after renewal


async def ws_pin(rt, did, path):
    rt.hass.config_entries.async_update_entry(rt.entry, options={**rt.entry.options,
                                                                 "pins": {**rt.options["pins"], did: path}})
    await rt.hass.async_block_till_done()
    assert rt.stack.router.pinned(did) == path


async def test_token_expiry_starts_reauth_and_local_paths_keep_going(hass, spec_loader):
    from homeassistant.helpers import issue_registry as ir

    home = Home(hass, spec_loader, router=FAST_ROUTER)
    api = home.use_cloud_session()
    entry = await home.boot(mode="cloud")
    rt = entry.runtime_data
    await rt.async_set("1005", {(2, 1): True})
    api.dead = True                                            # the session expired
    with pytest.raises(HomeAssistantError):
        await rt.async_set("1005", {(2, 1): False})
    assert hass.data["_reauth"] == [{"entry_id": entry.entry_id}]
    assert ("unihome", "login_expired") in ir.issues(hass)
    for did, path in EXPECTED.items():
        if path.startswith("cloud"):
            continue
        assert await timed(rt.async_set(did, {(2, 1): False})) < once_ms(path)
    with pytest.raises(HomeAssistantError):
        await rt.async_set("1005", {(2, 1): False})
    assert len(hass.data["_reauth"]) == 1                     # once, not per failed call


# ------------------------------------------------------------------ reload with pins and filters

async def test_reload_keeps_pins_and_filters(hass, home, ws):
    entry = await home.boot()
    rt = entry.runtime_data
    _, _, res = await ws("unihome/path_set", did="1002", path="gateway_root#2")
    assert res == {"did": "1002", "path": "gateway_root#2"}
    _, _, res = await ws("unihome/path_set", did="1001", path="central_mips")
    await rt.async_set("1002", {(2, 1): True})
    assert calls(home, "gateway_root#2", "set", "1002") == 1, home.paths["gateway_root#2"].calls
    _, _, res = await ws("unihome/filters_set", filters={"rooms": {"mode": "exclude", "items": ["Bedroom"]}})
    assert res is not None and not isinstance(res, tuple), res
    await hass.async_block_till_done()
    assert {"1004", "1005"} <= rt.excluded
    assert not [u for u in live(home, entry) if u.startswith(("1004_", "1005_"))]
    assert "1004" not in rt.manager.descs
    builds = home.build_count
    t0 = time.perf_counter()
    assert await hass.config_entries.async_reload(entry.entry_id)
    record("reload_with_pins_filters", reload_ms=round((time.perf_counter() - t0) * 1000, 1))
    assert home.build_count == builds + 1
    rt = entry.runtime_data
    assert rt.stack.router.pinned("1002") == "gateway_root#2"
    assert rt.stack.router.pinned("1001") == "central_mips"
    assert {"1004", "1005"} <= rt.excluded
    assert not [u for u in live(home, entry) if u.startswith(("1004_", "1005_"))]
    assert [u for u in live(home, entry) if u.startswith("1001_")]
    home.paths["gateway_root#2"].calls.clear()
    await rt.async_set("1002", {(2, 1): False})
    await rt.async_set("1001", {(2, 1): False})
    assert calls(home, "gateway_root#2", "set", "1002") == 1
    assert calls(home, "central_mips", "set", "1001") == 1
