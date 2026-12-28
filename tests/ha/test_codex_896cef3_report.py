"""Offline regression & performance tests for Codex 896cef3 report and WebRTC Clash Verge / G2H fixes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from custom_components.unihome.core.light_groups import UniHomeLightGroupEntity
from custom_components.unihome.video.go2rtc import (
    Go2RtcSupervisor,
    UniHomeWebRTCProvider,
    _FallbackWebRTCCandidate as Go2RtcCandidate,
    _is_blocked_webrtc_ip,
    _write_go2rtc_config,
)
from custom_components.unihome.video.manager import VideoManager
from tests.ha.conftest import LIGHT_URN
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import MemoryTokenStore


async def test_light_group_resolve_members_meta_single_home_lookup_and_ambiguity(hass, harness):
    """Report §1: resolve_members_meta must build _home_lookup_maps <= 1x and enforce priority/ambiguity."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

    devs = [
        DeviceInfo(did="l_home1", model="fake.light.v1", name="客厅灯1", urn=LIGHT_URN, protocol="wifi", extra={"room": "客厅", "home": "家A"}),
        DeviceInfo(did="l_hall_b", model="fake.light.v1", name="B走廊灯", urn=LIGHT_URN, protocol="wifi", extra={"room": "走廊", "home": "家B"}),
        DeviceInfo(did="l_hall_a", model="fake.light.v1", name="A走廊灯", urn=LIGHT_URN, protocol="wifi", extra={"room": "走廊", "home": "家A"}),
    ]
    # Seed ~500 devices missing explicit home to ensure resolve_members_meta does not scan all of them.
    for i in range(500):
        devs.append(
            DeviceInfo(
                did=f"dev_{i}",
                model="fake.light.v1",
                name=f"灯{i}",
                urn=LIGHT_URN,
                protocol="wifi",
                extra={"room": "次卧"},
            )
        )
    harness.add(TransportKind.XIAOMIHUB, devs)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt.account.data["homes"] = [
        {"name": "家A", "rooms": [{"name": "客厅", "dids": ["l_home1"]}, {"name": "走廊", "dids": ["l_hall_a"]}]},
        {"name": "家B", "rooms": [{"name": "走廊", "dids": ["l_hall_b"]}]},
    ]

    dreg = dr.async_get(hass)
    areg = ar.async_get(hass)
    ereg = er.async_get(hass)
    area_liv = areg.async_get_or_create("客厅")
    area_bed = areg.async_get_or_create("次卧")
    area_hall = areg.async_get_or_create("走廊")

    dev0 = dreg.async_get_device(identifiers={("unihome", "dev_0")})
    dev1 = dreg.async_get_device(identifiers={("unihome", "dev_1")})
    dev_hall_a = dreg.async_get_device(identifiers={("unihome", "l_hall_a")})
    dreg.async_update_device(dev0.id, area_id=area_liv.id)
    dreg.async_update_device(dev1.id, area_id=area_liv.id)
    dreg.async_update_device(dev_hall_a.id, area_id=area_hall.id)

    e0 = ereg.async_get_or_create("light", "unihome", "dev_0_l", device_id=dev0.id)
    e1 = ereg.async_get_or_create("light", "unihome", "dev_1_l", device_id=dev1.id)
    e_h_a = ereg.async_get_or_create("light", "unihome", "l_hall_a_l", device_id=dev_hall_a.id)
    e_h_b = ereg.async_get_or_create(
        "light", "unihome", "l_hall_b_l", device_id=dreg.async_get_device(identifiers={("unihome", "l_hall_b")}).id
    )

    lookup_calls = 0
    orig_lookup = rt._home_lookup_maps

    def _counting_lookup(*a, **kw):
        nonlocal lookup_calls
        lookup_calls += 1
        return orig_lookup(*a, **kw)

    rt._home_lookup_maps = _counting_lookup

    # 1. HA area overrides stale cloud room ("次卧" -> "客厅"), and lookup runs <= 1 time across 503 Hub devices.
    dids, room, home = rt.light_groups.resolve_members_meta([e0.entity_id, e1.entity_id])
    assert dids == ["dev_0", "dev_1"]
    assert room == "客厅"
    assert home == "家A"
    assert lookup_calls <= 1

    # 2. Moving HA area immediately reflects in next call.
    lookup_calls = 0
    dreg.async_update_device(dev1.id, area_id=area_bed.id)
    dids2, room2, _home2 = rt.light_groups.resolve_members_meta([e0.entity_id, e1.entity_id])
    assert dids2 == ["dev_0", "dev_1"]
    assert room2 == ""
    assert lookup_calls <= 1

    # 3. Duplicate room ("走廊" in both 家A and 家B) -> ambiguous home returns "".
    dids3, room3, home3 = rt.light_groups.resolve_members_meta([e_h_a.entity_id, e_h_b.entity_id])
    assert dids3 == ["l_hall_a", "l_hall_b"]
    assert room3 == "走廊"
    assert home3 == ""

    # 4. Cross-home members -> inferred home returns "".
    _, _, home4 = rt.light_groups.resolve_members_meta([e0.entity_id, e_h_b.entity_id])
    assert home4 == ""

    # 5. Clearing device_homes override falls back cleanly.
    rt.hass.config_entries.async_update_entry(entry, options={**entry.options, "device_homes": {"dev_0": "家B"}})
    assert rt.resolve_devices_home_batch([("dev_0", "客厅")])[0] == "家B"
    rt.hass.config_entries.async_update_entry(entry, options={**entry.options, "device_homes": {}})
    assert rt.resolve_devices_home_batch([("dev_0", "客厅")])[0] == "家A"


async def test_light_group_coalesces_64_member_burst_and_preserves_edges(hass, monkeypatch):
    """Report §2: 64 simultaneous member off->on transitions write immediate edge + 1 coalesced write."""
    class _StateBus:
        def __init__(self) -> None:
            self._map: dict[str, SimpleNamespace] = {}
            self.gets = 0

        def get(self, eid: str) -> SimpleNamespace | None:
            self.gets += 1
            return self._map.get(eid)

        def set_raw(self, eid: str, st: str, attrs: dict[str, Any]) -> None:
            self._map[eid] = SimpleNamespace(entity_id=eid, state=st, attributes=dict(attrs))

    hass.states = _StateBus()
    eids = [f"light.lg_m_{i}" for i in range(64)]
    for eid in eids:
        hass.states.set_raw(eid, "off", {"supported_color_modes": ["brightness", "color_temp"], "brightness": 100, "color_temp_kelvin": 3000})

    ent = UniHomeLightGroupEntity(
        SimpleNamespace(),
        "lg64",
        {"id": "lg64", "name": "64灯组", "entities": eids, "all_mode": False},
    )
    ent.hass = hass
    ent.entity_id = "light.lg64"

    writes: list[tuple[bool | None, int | None, int | None]] = []

    def _capture_write(self_ent) -> None:
        writes.append((self_ent.is_on, self_ent.brightness, self_ent.color_temp_kelvin))

    # Instrument the base class write hook via monkeypatch so teardown removes it cleanly from __dict__.
    monkeypatch.setattr(UniHomeLightGroupEntity.__mro__[1], "_async_write_ha_state", _capture_write, raising=False)
    hass.states.gets = 0
    ent.async_write_ha_state()
    assert len(writes) == 1
    assert writes[-1] == (False, None, None)
    # Single pass over 64 entities + 1 pre-write edge check would be 64*2 at most; cached snapshot makes properties free.
    assert hass.states.gets <= 128

    writes.clear()
    hass.states.gets = 0
    # Flip all 64 lights in one event-loop turn.
    for idx, eid in enumerate(eids):
        hass.states.set_raw(
            eid,
            "on",
            {
                "supported_color_modes": ["brightness", "color_temp"],
                "brightness": 120 + (idx % 20),
                "color_temp_kelvin": 4000,
            },
        )
        ent._on_member_event()

    # First member edge writes immediately; remaining 63 members coalesce into one tick flush.
    assert len(writes) == 1
    assert writes[0][0] is True
    await asyncio.sleep(0.18)
    assert len(writes) == 2
    assert writes[-1][0] is True
    assert writes[-1][2] == 4000
    # Without per-write snapshot caching, 2 writes x ~9 properties x 64 members would be > 1,100 gets.
    assert hass.states.gets <= 280

    # Cancellation guard on removal.
    hass.states.set_raw(eids[0], "on", {"supported_color_modes": ["brightness"], "brightness": 255})
    ent._on_member_event()
    assert ent._coalesce_handle is not None
    await ent.async_will_remove_from_hass()
    assert ent._coalesce_handle is None
    writes.clear()
    await asyncio.sleep(0.18)
    assert writes == []


async def test_flush_panel_multi_full_rows_shares_home_lookup_maps(hass, harness):
    """Report §3: _flush_panel with multiple full-row devices calls _home_lookup_maps once."""
    devs = [
        DeviceInfo(did=f"d_{i}", model="fake.plug.v1", name=f"插座{i}", protocol="wifi", extra={"room": "客厅"})
        for i in range(60)
    ]
    harness.add(TransportKind.XIAOMIHUB, devs)
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    rt.account.data["homes"] = [{"name": "主家庭", "rooms": [{"name": "客厅", "dids": []}]}]

    pushed: list[dict[str, Any]] = []
    rt._panel_subs.append(pushed.append)
    rt._dirty = {f"d_{i}" for i in range(60)}
    rt._dirty_state_only = set()

    calls = 0
    orig = rt._home_lookup_maps

    def _count(*a, **kw):
        nonlocal calls
        calls += 1
        return orig(*a, **kw)

    rt._home_lookup_maps = _count
    rt._flush_panel()
    assert calls == 1
    assert len(pushed) == 1
    assert pushed[0]["event"] == "devices_delta"
    assert len(pushed[0]["data"]["items"]) == 60
    assert all(row.get("home") == "主家庭" for row in pushed[0]["data"]["items"])


async def test_video_panel_summary_singleflight_and_warm_cache(monkeypatch):
    """Report §4: 16 hosts x 5 concurrent summary calls issue <= 16 probes; warm cache issues 0."""
    sources = {
        f"cam_{i}": {"id": f"cam_{i}", "kind": "rtsp", "name": f"Cam{i}", "host": f"10.0.0.{10 + i}", "port": 554, "path": "/1", "enabled": True}
        for i in range(16)
    }
    opts: dict[str, Any] = {"video": {"enabled": True, "sources": sources, "lock_cameras": {}}}
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set(), _stopped=False)
    entry = SimpleNamespace(options=opts, entry_id="e1")
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
    mgr = VideoManager(hass, entry, rt, token_store=MemoryTokenStore())
    mgr._scan_done = True
    monkeypatch.setattr(mgr.xiaomi, "async_status", lambda: asyncio.sleep(0, result={"ready": False, "source": None}))
    monkeypatch.setattr(mgr.archive, "async_status", lambda: asyncio.sleep(0, result={"clip_count": 0, "disk_free_bytes": 0}))

    probe_calls: list[str] = []

    async def _probe(host: str, ports: tuple[int, ...], timeout: float = 0.65):
        probe_calls.append(host)
        await asyncio.sleep(0.02)
        return {554}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_probe_host_ports", _probe)

    summaries = await asyncio.gather(*(mgr.async_build_panel_summary() for _ in range(5)))
    assert len(probe_calls) == 16
    assert all(len(s["sources"]) == 16 for s in summaries)
    assert all(s == summaries[0] for s in summaries[1:])

    # Warm call within TTL makes 0 probes.
    probe_calls.clear()
    warm = await mgr.async_build_panel_summary()
    assert probe_calls == []
    assert all(r["rtsp_open"] is True for r in warm["sources"])

    # Option change invalidates config epoch & warm probe cache cleanly; async_stop cleans tasks.
    mgr.apply_options()
    assert mgr._config_epoch >= 1
    assert mgr._host_probe_ts == {}
    await mgr.async_stop()


async def test_external_registry_index_parity_and_ambiguous_rejection(hass, harness):
    """Report §5: _get_external_reg_index speeds up matching while enforcing disabled & conflict checks."""
    from homeassistant.helpers import device_registry as dr

    entry = await harness.setup()
    rt = entry.runtime_data
    dreg = dr.async_get(hass)

    for i in range(300):
        dreg.async_get_or_create(
            config_entry_id=f"ext_{i}",
            identifiers={("homeconnect", f"hc_id_{i}")},
            connections={("mac", f"aa:bb:cc:dd:{i // 256:02x}:{i % 256:02x}")},
            manufacturer="Bosch",
            model="MOD9000" if i != 299 else "UNIQMODEL",
            name=f"Ext {i}",
        )
    # Two devices share VIB DUPLVIB -> ambiguous unless exact ID/MAC matches; disabled entry ignored.
    dreg.async_get_or_create(
        config_entry_id="ext_dup1",
        identifiers={("other", "dup_1")},
        model="DUPLVIB",
        name="Dup 1",
    )
    dreg.async_get_or_create(
        config_entry_id="ext_dup2",
        identifiers={("other", "dup_2")},
        model="DUPLVIB",
        name="Dup 2",
    )
    dis = dreg.async_get_or_create(
        config_entry_id="ext_dis",
        identifiers={("homeconnect", "hc_disabled")},
        model="DISVIB",
        name="Disabled",
    )
    dis.disabled_by = "user"

    info_exact = DeviceInfo(did="homeconnect:hc_id_250", model="b.x", name="X", protocol="homeconnect")
    info_mac = DeviceInfo(did="homeconnect:missing", model="b.x", name="M", mac="aa:bb:cc:dd:00:c8", protocol="homeconnect")
    info_vib = DeviceInfo(did="ha_vib_299", model="b.uniq", name="U", protocol="homeconnect", extra={"vib": "UNIQMODEL"})
    info_ambig = DeviceInfo(did="homeconnect:other2", model="b.dup", name="D", protocol="homeconnect", extra={"vib": "DUPLVIB"})
    info_dis = DeviceInfo(did="homeconnect:hc_disabled", model="b.dis", name="Dis", protocol="homeconnect")

    rt.hub = SimpleNamespace(devices={})
    assert rt._find_matching_external_ha_device(dreg, info_exact).name == "Ext 250"
    assert rt._find_matching_external_ha_device(dreg, info_mac).name == "Ext 200"
    assert rt._find_matching_external_ha_device(dreg, info_vib).name == "Ext 299"
    assert rt._find_matching_external_ha_device(dreg, info_ambig) is None
    assert rt._find_matching_external_ha_device(dreg, info_dis) is None


async def test_webrtc_clash_verge_candidate_filtering_and_stop_listener(tmp_path, monkeypatch):
    """Clash Verge TUN/Fake-IP/link-local ICE candidates are filtered and 127.0.0.1 is prioritized."""
    assert _is_blocked_webrtc_ip("198.18.0.1") is True
    assert _is_blocked_webrtc_ip("198.19.255.10") is True
    assert _is_blocked_webrtc_ip("fdfe:dcba:9876::1") is True
    assert _is_blocked_webrtc_ip("fe80::1%en0") is True
    assert _is_blocked_webrtc_ip("169.254.12.34") is True
    assert _is_blocked_webrtc_ip("10.10.0.1", frozenset({"10.10.0.1"})) is True
    assert _is_blocked_webrtc_ip("127.0.0.1") is False
    assert _is_blocked_webrtc_ip("192.168.1.206") is False

    cfg_path = tmp_path / "go2rtc.yaml"
    _write_go2rtc_config(
        str(cfg_path),
        str(tmp_path / "go2rtc.sock"),
        18554,
        "/opt/homebrew/bin/ffmpeg",
        webrtc_port=28555,
        candidates=["127.0.0.1:28555", "192.168.1.206:28555"],
    )
    cfg_txt = cfg_path.read_text()
    assert 'listen: ":28555"' in cfg_txt
    assert '"127.0.0.1:28555"' in cfg_txt
    assert '"192.168.1.206:28555"' in cfg_txt
    assert '"udp4"' in cfg_txt and '"tcp4"' in cfg_txt

    unsub_calls = 0

    def _listen(ev, _cb):
        def _unsub():
            nonlocal unsub_calls
            unsub_calls += 1
        return _unsub

    hass = SimpleNamespace(
        data={},
        async_create_task=lambda c: asyncio.create_task(c),
        bus=SimpleNamespace(async_listen=_listen),
    )
    sup = Go2RtcSupervisor(hass, idle_ttl_s=45.0, binary_path="/bin/true")
    sup.attach_stop_listener()
    assert sup._stop_unsub is not None
    await sup.async_stop()
    await sup.async_stop()
    assert unsub_calls == 1

    # Verify ensure_started strips HTTP_PROXY/HTTPS_PROXY/ALL_PROXY and sets NO_PROXY="*".
    captured_env: dict[str, str] = {}

    class _FakeProc:
        returncode = None
        stderr = None

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return 0

    async def _fake_exec(*_args, env=None, **_kw):
        captured_env.update(env or {})
        return _FakeProc()

    class _FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    class _FakeSession:
        closed = False

        def get(self, *_a, **_kw):
            return _FakeResp()

        async def close(self):
            self.closed = True

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7897")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:7897")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7897")
    monkeypatch.setattr("custom_components.unihome.video.go2rtc.asyncio.create_subprocess_exec", _fake_exec)
    monkeypatch.setattr("custom_components.unihome.video.go2rtc.aiohttp.UnixConnector", lambda **_kw: object())
    monkeypatch.setattr("custom_components.unihome.video.go2rtc.aiohttp.ClientSession", lambda **_kw: _FakeSession())
    monkeypatch.setattr(
        "custom_components.unihome.video.go2rtc._discover_webrtc_network_profile",
        lambda: (["192.168.1.206"], frozenset({"10.10.0.1"})),
    )
    monkeypatch.setattr("custom_components.unihome.video.go2rtc._pick_webrtc_port", lambda: 28555)

    await sup.ensure_started()
    assert "HTTP_PROXY" not in captured_env
    assert "https_proxy" not in captured_env
    assert "ALL_PROXY" not in captured_env
    assert captured_env["NO_PROXY"] == "*"
    await sup.async_stop()

    # Verify outgoing candidate filtering & ordering in UniHomeWebRTCProvider.
    sup._blocked_webrtc_ips = frozenset({"10.10.0.1"})
    sup._preferred_webrtc_ips = ("192.168.1.206",)
    sup.ensure_started = lambda: asyncio.sleep(0, result=(object(), "http://localhost"))  # type: ignore[method-assign]
    sup.async_set_stream = lambda *_a: asyncio.sleep(0)  # type: ignore[method-assign]
    sent_to_browser: list[Any] = []
    sent_to_go2rtc: list[str] = []

    class _MockWsClient:
        def __init__(self, *_a, **_kw) -> None:
            self._cb = None

        def subscribe(self, cb):
            self._cb = cb

        async def send(self, msg):
            if isinstance(msg, Go2RtcCandidate):
                sent_to_go2rtc.append(msg.candidate)
                return
            from custom_components.unihome.video.go2rtc import _FallbackWebRTCAnswer

            self._cb(_FallbackWebRTCAnswer("v=0\r\n"))
            self._cb(Go2RtcCandidate("candidate:1 1 udp 2 198.18.0.1 9 typ host"))
            self._cb(Go2RtcCandidate("candidate:2 1 udp 2 10.10.0.1 9 typ host"))
            self._cb(Go2RtcCandidate("candidate:3 1 udp 2 fdfe:dcba:9876::1 9 typ host"))
            self._cb(Go2RtcCandidate("candidate:4 1 udp 2 192.168.64.1 28555 typ host"))
            self._cb(Go2RtcCandidate("candidate:5 1 udp 2 192.168.1.206 28555 typ host"))
            self._cb(Go2RtcCandidate("candidate:6 1 udp 2 127.0.0.1 28555 typ host"))

        async def close(self):
            return None

    monkeypatch.setattr(
        "custom_components.unihome.video.go2rtc._get_ws_primitives",
        lambda: (
            _MockWsClient,
            __import__("custom_components.unihome.video.go2rtc", fromlist=["_FallbackWebRTCAnswer"])._FallbackWebRTCAnswer,
            Go2RtcCandidate,
            __import__("custom_components.unihome.video.go2rtc", fromlist=["_FallbackWebRTCOffer"])._FallbackWebRTCOffer,
            __import__("custom_components.unihome.video.go2rtc", fromlist=["_FallbackWsError"])._FallbackWsError,
        ),
    )

    prov = UniHomeWebRTCProvider(
        hass,
        sup,
        resolve_stream=lambda _cam: asyncio.sleep(0, result=["rtsp://192.168.1.76:554/14"]),
        on_close=lambda _cam: asyncio.sleep(0),
    )
    cam = SimpleNamespace(
        entity_id="camera.living_g2h",
        async_get_webrtc_client_configuration=lambda: SimpleNamespace(configuration=SimpleNamespace(ice_servers=[])),
    )
    await prov.async_handle_async_webrtc_offer(cam, "v=0\r\nm=video 9\r\n", "sess1", sent_to_browser.append)
    await asyncio.sleep(0.1)

    cands_out = [m.candidate.candidate for m in sent_to_browser if hasattr(m, "candidate")]
    assert len(cands_out) == 3
    assert "127.0.0.1" in cands_out[0]
    assert "192.168.1.206" in cands_out[1]
    assert "192.168.64.1" in cands_out[2]

    # Incoming client TUN/Fake-IP candidates must also be dropped.
    await prov.async_on_webrtc_candidate("sess1", SimpleNamespace(candidate="candidate:9 1 udp 1 198.18.0.249 9 typ host"))
    await prov.async_on_webrtc_candidate("sess1", SimpleNamespace(candidate="candidate:10 1 udp 1 192.168.1.50 51234 typ host"))
    assert len(sent_to_go2rtc) == 1
    assert "192.168.1.50" in sent_to_go2rtc[0]
    prov.async_close_session("sess1")
    await asyncio.sleep(0.02)


async def test_g2h_background_auto_heal_only_when_started_and_opted_in(monkeypatch):
    """After G2H power-cycle (:23 open, :554 closed), background auto-heal runs only if started & auto_ram_rtsp=True."""
    healed_hosts: list[str] = []

    async def _fake_enable(host: str, **_kw):
        healed_hosts.append(host)
        return {"ok": True}

    monkeypatch.setattr("custom_components.unihome.video.manager.async_enable_g2h_ram_rtsp", _fake_enable)

    opts = {
        "video": {
            "enabled": True,
            "sources": {
                "g2h_living": {
                    "id": "g2h_living",
                    "kind": "g2h_ram",
                    "host": "192.168.1.76",
                    "port": 554,
                    "path": "/14",
                    "enabled": True,
                    "auto_ram_rtsp": True,
                },
                "g2h_noauto": {
                    "id": "g2h_noauto",
                    "kind": "g2h_ram",
                    "host": "192.168.1.77",
                    "port": 554,
                    "path": "/14",
                    "enabled": True,
                    "auto_ram_rtsp": False,
                },
            },
        }
    }
    rt = SimpleNamespace(options=opts, option=lambda k, d=None: opts.get(k, d), excluded=set(), _stopped=False)
    hass = SimpleNamespace(data={}, async_create_task=lambda c: asyncio.create_task(c))
    mgr = VideoManager(hass, SimpleNamespace(options=opts, entry_id="e1"), rt, token_store=MemoryTokenStore())
    mgr._started = True

    mgr._record_host_ports("192.168.1.77", {23}, replace_ports=(23, 554))
    mgr._record_host_ports("192.168.1.76", {23}, replace_ports=(23, 554))
    await asyncio.sleep(0.05)

    assert healed_hosts == ["192.168.1.76"]
    assert 554 in mgr._host_open_ports["192.168.1.76"]
    assert 554 not in mgr._host_open_ports["192.168.1.77"]
    await mgr.async_stop()
