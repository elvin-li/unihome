"""P205: Aqara LAN hostname hosts, background device-list retry, sub-device liveness."""
from __future__ import annotations

import asyncio

from unihome.core.bus import AVAILABILITY, DEVICES
from unihome.platforms.aqara import AqaraLanConfig, AqaraLanTransport, AqaraPlatform
from unihome.platforms.aqara import lan as aqara_lan

from .conftest import FAKE_TOKEN, HUB_IP, HUB_SID, FakeLanHub

HT = "lumi.158d0000aa01"
PLUG = "lumi.158d0000bb02"


def _lan(bus, hub, host=HUB_IP):
    cfg = AqaraLanConfig(host=host, proto=hub.proto, timeout=0.2)
    return AqaraLanTransport(bus, cfg, converter=AqaraPlatform().converters()["lumi_lan"], sock=hub)


def _fake_getaddrinfo(calls):
    async def getaddrinfo(host, port, *, family=0, type=0, proto=0, flags=0):
        calls.append((host, port, family, type))
        return [(family, type, 17, "", (HUB_IP, port))]
    return getaddrinfo


async def test_hostname_host_resolved_async_and_frames_accepted(bus, monkeypatch):
    calls: list = []
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _fake_getaddrinfo(calls))
    hub = FakeLanHub()
    t = _lan(bus, hub, host="aqara-hub.local")
    await t.start()
    assert calls and calls[0][0] == "aqara-hub.local"
    assert t.health.connected and t.hub_sid == HUB_SID and t.token == FAKE_TOKEN
    assert HT in t.devices and PLUG in t.devices
    # Every datagram goes to the resolved IP, never the hostname (no sync DNS in sendto).
    assert hub.sent and all(addr == (HUB_IP, 9898) for _, addr in hub.sent)
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'})
    assert "lumi.cafe01" in t.devices
    await t.stop()


async def test_hostname_updates_udp_socket_peer_filter(bus, monkeypatch):
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _fake_getaddrinfo([]))
    t = AqaraLanTransport(bus, AqaraLanConfig(host="aqara-hub.local"))
    assert isinstance(t.sock, aqara_lan.UdpLanSocket)
    await t._resolve_peer()
    assert t.sock._peer_host == HUB_IP and t._addr == (HUB_IP, 9898)


async def test_list_timeout_does_not_fail_start_and_retries_in_background(bus, monkeypatch):
    monkeypatch.setattr(aqara_lan, "LIST_RETRY_MIN_S", 0.01)
    monkeypatch.setattr(aqara_lan, "LIST_RETRY_MAX_S", 0.02)
    hub = FakeLanHub(silent=True)
    t = _lan(bus, hub)
    published: list = []
    bus.subscribe(DEVICES, published.append)
    await t.start()                      # must not raise
    assert t.health.state == "connecting" and not t.health.connected and not hub.closed
    # Pushes still register devices while the list is unavailable.
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'})
    assert "lumi.cafe01" in t.devices
    hub.silent = False
    for _ in range(200):
        if t.health.connected:
            break
        await asyncio.sleep(0.01)
    assert t.health.connected and t.health.state == "connected"
    assert any(HT in {d.did for d in ev[1]} for ev in published)
    await t.stop()
    assert hub.closed and t._bg_tasks == set()


async def test_silent_sub_devices_go_offline_and_recover(bus):
    hub = FakeLanHub()
    t = _lan(bus, hub)
    now = [1000.0]
    t._clock = lambda: now[0]
    avail: list = []
    bus.subscribe(AVAILABILITY, avail.append)
    await t.start()
    hub.push({"cmd": "report", "model": "sensor_ht", "sid": "158d0000aa01",
              "data": '{"temperature":"2300","voltage":3000}'})
    hub.push({"cmd": "report", "model": "plug", "sid": "158d0000bb02", "data": '{"status":"on"}'})
    assert t.devices[HT].online is True and t.devices[PLUG].online is True

    def hub_heartbeat() -> None:
        hub.push({"cmd": "heartbeat", "model": "gateway", "sid": HUB_SID, "token": FAKE_TOKEN})

    now[0] += aqara_lan.MAINS_STALE_S + 1
    hub_heartbeat()
    assert t.devices[PLUG].online is False and t.devices[HT].online is True   # battery: longer window
    assert (PLUG, False) in [(e[0], e[1]) for e in avail]
    now[0] += aqara_lan.BATTERY_STALE_S
    hub_heartbeat()
    assert t.devices[HT].online is False
    hub.push({"cmd": "report", "model": "plug", "sid": "158d0000bb02", "data": '{"status":"off"}'})
    assert t.devices[PLUG].online is True and avail[-1][0] == PLUG and avail[-1][1] is True
    await t.stop()


# -- M2: bounded DNS, sid filter while unresolved, re-resolve on the slow tick ----

async def test_hanging_getaddrinfo_does_not_block_start(bus, monkeypatch):
    monkeypatch.setattr(aqara_lan, "LIST_RETRY_MIN_S", 3600.0)
    gate = asyncio.Event()

    async def hang(*_a, **_k):
        await gate.wait()
        return []

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", hang)
    hub = FakeLanHub()
    t = AqaraLanTransport(bus, AqaraLanConfig(host="aqara-hub.local", timeout=5.0),
                          converter=AqaraPlatform().converters()["lumi_lan"], sock=hub)
    t0 = loop.time()
    await asyncio.wait_for(t.start(), 4.0)
    assert loop.time() - t0 < 2.5
    assert t._started and not t.health.connected and t.health.state == "connecting"
    assert t._peer_ip is None and t._bg_tasks
    await t.stop()
    gate.set()


def test_real_socket_has_no_hostname_peer_filter():
    t = AqaraLanTransport(None, AqaraLanConfig(host="aqara-hub.local"))  # type: ignore[arg-type]
    assert isinstance(t.sock, aqara_lan.UdpLanSocket) and t.sock._peer_host is None
    t2 = AqaraLanTransport(None, AqaraLanConfig(host=HUB_IP))  # type: ignore[arg-type]
    assert t2.sock._peer_host == HUB_IP


async def test_unresolved_accepts_known_sids_and_drops_unknown(bus, monkeypatch):
    calls: list = []
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _fake_getaddrinfo(calls))
    hub = FakeLanHub()
    t = _lan(bus, hub, host="aqara-hub.local")
    await t.start()
    assert t.hub_sid == HUB_SID and PLUG in t.devices
    t._peer_ip = None                     # DNS lost (e.g. restart with a stale resolver)
    hub.push({"cmd": "report", "model": "plug", "sid": "158d0000bb02", "data": '{"status":"on"}'},
             ip="10.9.9.9")
    assert t.devices[PLUG].online is True
    hub.push({"cmd": "heartbeat", "model": "gateway", "sid": HUB_SID, "token": "tok2"}, ip="10.9.9.9")
    assert t.token == "tok2"
    # Another hub's frames (unknown sids) are dropped.
    hub.push({"cmd": "report", "model": "magnet", "sid": "beef02", "data": '{"status":"open"}'},
             ip="10.9.9.8")
    hub.push({"cmd": "heartbeat", "model": "gateway", "sid": "otherhub", "token": "evil"}, ip="10.9.9.8")
    assert "lumi.beef02" not in t.devices and t.token == "tok2" and t.hub_sid == HUB_SID
    await t.stop()


async def test_unresolved_cold_start_drops_unknown_frames(bus, monkeypatch):
    monkeypatch.setattr(aqara_lan, "LIST_RETRY_MIN_S", 3600.0)

    async def fail(*_a, **_k):
        raise OSError("dns down")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail)
    hub = FakeLanHub()
    t = _lan(bus, hub, host="aqara-hub.local")
    await t.start()
    hub.push({"cmd": "heartbeat", "model": "gateway", "sid": "anyhub", "token": "x"})
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'})
    assert t.hub_sid is None and t.token is None and "lumi.cafe01" not in t.devices
    await t.stop()


async def test_slow_tick_re_resolves_hub_host(bus, monkeypatch):
    monkeypatch.setattr(aqara_lan, "SUPERVISE_TICK_S", 0.01)
    current = [HUB_IP]

    async def gai(host, port, *, family=0, type=0, proto=0, flags=0):
        return [(family, type, 17, "", (current[0], port))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", gai)
    hub = FakeLanHub()
    t = _lan(bus, hub, host="aqara-hub.local")
    await t.start()
    assert t._peer_ip == HUB_IP
    current[0] = "10.0.0.77"              # DHCP moved the hub
    for _ in range(200):
        if t._peer_ip == "10.0.0.77":
            break
        await asyncio.sleep(0.01)
    assert t._peer_ip == "10.0.0.77"
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe01", "data": '{"status":"open"}'},
             ip="10.0.0.77")
    assert "lumi.cafe01" in t.devices
    hub.push({"cmd": "report", "model": "magnet", "sid": "cafe02", "data": '{"status":"open"}'},
             ip=HUB_IP)
    assert "lumi.cafe02" not in t.devices
    await t.stop()
