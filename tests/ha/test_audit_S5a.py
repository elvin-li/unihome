"""Regression tests for UniHome audit slice S5a (ecosystems, bridges, cloud managers, router WAN, SGCC)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.unihome.const import DOMAIN


def _make_entry(entry_id: str = "uh_s5a", options: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(
        entry_id=entry_id,
        domain=DOMAIN,
        options=options if options is not None else {},
        data={},
        state="loaded",
        _update_listeners=[],
    )


# ---------------------------------------------------------------------------
# [180], [228], [86], [84]: ecosystems/__init__.py, config.py, aqara.py
# ---------------------------------------------------------------------------


async def test_s5a_180_228_http_probe_security_ipv6_and_chunked_streaming() -> None:
    from custom_components.unihome import ecosystems as eco

    assert eco._clean_host("") == ""
    with pytest.raises(ValueError):
        eco._clean_host("", allow_empty=False)

    for bad_url in (
        "http:///node/state",
        "ftp://127.0.0.1/node/state",
        "http://127.0.0.1/node state",
        "http://127.0.0.1/a\r\nInjected: 1",
    ):
        with pytest.raises(ValueError):
            await eco._http_get_probe(bad_url)

    with pytest.raises(ValueError):
        await eco._http_get_probe("http://127.0.0.1:8081", "/bad path")

    # Multi-packet + Transfer-Encoding: chunked (> 4096 bytes) must not truncate.
    payload_obj = {"State": "leader", "pad": "x" * 5000}
    body_bytes = json.dumps(payload_obj).encode("utf-8")
    half = len(body_bytes) // 2
    chunk1 = f"{half:x}\r\n".encode("ascii") + body_bytes[:half] + b"\r\n"
    chunk2 = f"{len(body_bytes) - half:x}\r\n".encode("ascii") + body_bytes[half:] + b"\r\n0\r\n\r\n"

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read(2048)
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        await writer.drain()
        writer.write(chunk1)
        await writer.drain()
        await asyncio.sleep(0.01)
        writer.write(chunk2)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        res = await eco._http_get_probe(f"http://127.0.0.1:{port}", "/node/state", timeout=2.0)
        assert res["reachable"] is True
        assert res["status"] == 200
        assert json.loads(res["body"]) == payload_obj
    finally:
        server.close()
        await server.wait_closed()

    # IPv6 Host header uses brackets [::1]:port.
    seen_req: list[bytes] = []

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            seen_req.append(data)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            return None

        async def wait_closed(self) -> None:
            return None

    class _FakeReader:
        async def read(self, _n: int) -> bytes:
            return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"

    async def _fake_open(host: str, port_num: int, *, ssl: Any = None) -> tuple[Any, Any]:
        assert host == "::1" and port_num == 8081 and ssl is None
        return _FakeReader(), _FakeWriter()

    with patch("asyncio.open_connection", side_effect=_fake_open):
        v6_res = await eco._http_get_probe("http://[::1]:8081/node/state")
    assert v6_res["reachable"] is True
    assert b"Host: [::1]:8081\r\n" in seen_req[0]


async def test_s5a_86_aqara_string_hosts_and_probe_validation(hass: Any) -> None:
    from custom_components.unihome import ecosystems as eco
    from custom_components.unihome.ecosystems.aqara import known_hubs
    from custom_components.unihome.ecosystems.config import apply_aqara_update, normalize_ecosystems_config

    norm = normalize_ecosystems_config({"aqara": {"enabled": True, "hosts": "10.0.0.6, 10.0.0.7"}})
    assert norm["aqara"]["hosts"] == ["10.0.0.6", "10.0.0.7"]

    upd = apply_aqara_update({"enabled": True, "hosts": "10.0.0.6"}, {"enabled": True})
    assert upd["hosts"] == ["10.0.0.6"]

    hubs = known_hubs({"aqara": {"hosts": "10.0.0.6"}})
    assert [h["host"] for h in hubs] == ["10.0.0.6"]

    with pytest.raises(ValueError, match="mqtt_port"):
        await eco.async_probe_protocol(hass, "lan_iot", {"mqtt_host": "127.0.0.1", "mqtt_port": True})
    with pytest.raises(ValueError, match="mqtt_port"):
        await eco.async_probe_protocol(hass, "lan_iot", {"mqtt_host": "127.0.0.1", "mqtt_port": 99999})
    with pytest.raises(ValueError, match="z2m_url"):
        await eco.async_probe_protocol(hass, "zigbee", {"z2m_url": "ftp://127.0.0.1:8080"})


async def test_s5a_84_ecosystems_payload_isolates_manager_failure(hass: Any) -> None:
    from custom_components.unihome import ecosystems as eco
    from unihome.platforms.esphome import EspHomeManager

    entry = _make_entry(options={"haier": {"enabled": True}, "panasonic": {"enabled": True}})
    with (
        patch(
            "custom_components.unihome.ecosystems.haier_cloud.HaierAccountManager.async_status",
            AsyncMock(side_effect=RuntimeError("haier boom")),
        ),
        patch(
            "custom_components.unihome.ecosystems.panasonic_cloud.PanasonicAccountManager.async_status",
            AsyncMock(return_value={"logged_in": True, "account_hint": "p***1"}),
        ),
    ):
        payload = await eco.async_build_ecosystems_payload(
            hass,
            EspHomeManager(),
            entry.options,
            entry=entry,
        )
    assert payload["haier_account"] == {"logged_in": False}
    assert payload["panasonic_account"]["logged_in"] is True


# ---------------------------------------------------------------------------
# [85]: bridges_summary Google + Matter overlap count
# ---------------------------------------------------------------------------


def test_s5a_85_bridges_summary_counts_google_matter_overlaps(hass: Any) -> None:
    from custom_components.unihome.ecosystems.bridges import bridges_summary

    st = SimpleNamespace(entity_id="light.living_lamp", state="on", attributes={"friendly_name": "Living Lamp"})
    hass.states = SimpleNamespace(
        async_all=lambda _dom=None: [st],
        get=lambda eid: st if eid == "light.living_lamp" else None,
    )
    mb_summary = {
        "config": {
            "enabled": True,
            "filter": {
                "mode": "include",
                "domains": ["light"],
                "include_entities": ["light.living_lamp"],
                "exclude_entities": [],
                "areas": [],
                "labels": [],
            },
        }
    }
    exposure = {
        "exposed_entities_available": True,
        "assistants": {
            "cloud.google_assistant": {
                "exposed_count": 1,
                "entity_ids": ["light.living_lamp"],
                "sensitive_exposed": [],
            }
        },
        "cloud": {"configured": False, "loaded": 0, "disabled": 0, "logged_in": False},
        "google_assistant": {"configured": True, "loaded": 1, "disabled": 0, "request_sync_service": False},
        "alexa": {"configured": False, "loaded": 0, "disabled": 0, "smart_home_configured": False},
    }
    with patch("custom_components.unihome.ecosystems.bridges.inspect_native_exposure", return_value=exposure):
        summary = bridges_summary(hass, _make_entry(), matter_bridge=mb_summary)
    assert summary["overlap_count"] == 1


# ---------------------------------------------------------------------------
# [41], [65], [90], [91]: Haier, Panasonic, MatterBridge Store security & locks
# ---------------------------------------------------------------------------


async def test_s5a_41_65_haier_private_store_legacy_load_and_concurrency(hass: Any) -> None:
    from custom_components.unihome.ecosystems.haier_cloud import STORE_KEY, HaierAccountManager

    entry = _make_entry("e_haier")
    seen_store_kwargs: list[dict[str, Any]] = []
    orig_store = hass.data.setdefault("_stores", {})

    class _TrackingStore:
        def __init__(self, h: Any, ver: int, key: str, **kw: Any) -> None:
            seen_store_kwargs.append({"ver": ver, "key": key, **kw})
            self._mem = h.data.setdefault("_stores", {})
            self.key = key

        async def async_load(self) -> Any:
            await asyncio.sleep(0.01)
            return self._mem.get(self.key)

        async def async_save(self, data: Any) -> None:
            await asyncio.sleep(0.01)
            self._mem[self.key] = data

    # Legacy flat top-level record in Store
    orig_store[STORE_KEY] = {
        "access_token": "tok_legacy",
        "refresh_token": "rt_legacy",
        "username": "13800001111",
    }
    with patch("custom_components.unihome.ecosystems.haier_cloud.Store", _TrackingStore):
        mgr = HaierAccountManager(hass, entry)
        assert seen_store_kwargs and seen_store_kwargs[0].get("private") is True
        creds = await mgr.async_load()
        assert creds.access_token == "tok_legacy"
        assert STORE_KEY in orig_store and "e_haier" in orig_store[STORE_KEY]

        # Concurrent _save_creds + async_save_digital_model must not lose either key.
        from unihome.platforms.haier.cloud import HaierCredentials

        await asyncio.gather(
            mgr._save_creds(HaierCredentials(access_token="tok_new", refresh_token="rt_new")),
            mgr.async_save_digital_model("TEST-MODEL-1", "Washer", [{"name": "status", "type": "bool"}]),
        )
    saved = orig_store[STORE_KEY]
    assert saved["e_haier"]["access_token"] == "tok_new"
    assert "TEST-MODEL-1" in saved["_digital_models"]


async def test_s5a_41_65_91_panasonic_private_legacy_sync_guard_and_logout(hass: Any) -> None:
    from custom_components.unihome.ecosystems.panasonic_cloud import STORE_KEY, PanasonicAccountManager

    entry = _make_entry(
        "e_pana",
        options={"panasonic": {"enabled": True, "cloud_devices": [{"device_id": "d1", "name": "AC"}]}},
    )
    seen_store_kwargs: list[dict[str, Any]] = []
    stores = hass.data.setdefault("_stores", {})

    class _TrackingStore:
        def __init__(self, h: Any, ver: int, key: str, **kw: Any) -> None:
            seen_store_kwargs.append({"ver": ver, "key": key, **kw})
            self._mem = h.data.setdefault("_stores", {})
            self.key = key

        async def async_load(self) -> Any:
            return self._mem.get(self.key)

        async def async_save(self, data: Any) -> None:
            self._mem[self.key] = data

    stores[STORE_KEY] = {
        "ss_id": "ss_legacy",
        "usr_id": "uid_legacy",
        "username": "u1",
        "device_tokens": {"d1": "t1"},
    }
    with patch("custom_components.unihome.ecosystems.panasonic_cloud.Store", _TrackingStore):
        mgr = PanasonicAccountManager(hass, entry)
        assert seen_store_kwargs and seen_store_kwargs[0].get("private") is True
        creds = await mgr.async_load()
        assert creds.ss_id == "ss_legacy"
        assert "e_pana" in stores[STORE_KEY]

    # Second query returning None after refresh must raise and NOT wipe cloud_devices.
    closed_calls: list[int] = []

    class _FakeSess:
        generation = 1

        async def async_list_bound_devices(self) -> None:
            return None

        async def async_refresh_session(self, _gen: int) -> bool:
            return True

        async def close(self) -> None:
            closed_calls.append(1)

    mgr._session_obj = _FakeSess()  # type: ignore[assignment]
    hass.data.setdefault(DOMAIN, {})["panasonic_cloud_session"] = _FakeSess()
    with pytest.raises(RuntimeError, match="Failed to query Panasonic Smart China bound devices"):
        await mgr.async_sync()
    assert len(entry.options["panasonic"]["cloud_devices"]) == 1

    # async_logout closes owned/attached _session_obj cleanly.
    await mgr.async_logout()
    assert closed_calls == [1]
    assert mgr._session_obj is None


async def test_s5a_41_90_matter_bridge_masked_token_and_concurrency(hass: Any) -> None:
    from custom_components.unihome.ecosystems.matter_bridge import MatterBridgeManager

    mgr = MatterBridgeManager(hass, "e_mb")
    await mgr.async_save_config({"enabled": True, "auth_token": "super-secret-token"})

    # Masked placeholders must preserve the real auth_token.
    for placeholder in ("••••", "***", ""):
        res = await mgr.async_save_config({"bridge_name": f"Bridge-{placeholder}", "auth_token": placeholder})
        assert res["config"]["has_auth_token"] is True
        loaded = await mgr.async_load()
        assert loaded["auth_token"] == "super-secret-token"

    # Concurrent updates serialize through _lock without losing changes.
    await asyncio.gather(
        mgr.async_save_config({"bridge_name": "ConcurrentBridge"}),
        mgr.async_save_config({"selected_bridge_id": "br_42"}),
    )
    final_cfg = await mgr.async_load()
    assert final_cfg["auth_token"] == "super-secret-token"
    assert final_cfg["selected_bridge_id"] == "br_42"

    # Explicit clear removes auth_token.
    await mgr.async_save_config({"clear_auth_token": True})
    assert (await mgr.async_load())["auth_token"] == ""


# ---------------------------------------------------------------------------
# [13], [50]: RouterWanCoordinator & upnp adoption
# ---------------------------------------------------------------------------


async def test_s5a_13_50_router_wan_stability_timers_and_adoption(
    hass: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.update_coordinator import UpdateFailed

    from custom_components.unihome.ecosystems.router_wan import (
        RouterWanCoordinator,
        async_adopt_upnp_router_entities,
    )

    # [50]: IPv6 default location_url brackets, apply_options unschedule/schedule, location_url preserved on retry failure.
    entry = _make_entry("e_rw_v6", options={"router_wan": {"enabled": True, "host": "fe80::1"}})
    coord = RouterWanCoordinator(hass, entry)
    assert coord._location_url == "http://[fe80::1]:5351/rootDesc.xml"

    unsched_calls: list[int] = []
    sched_calls: list[int] = []
    coord._listeners = {1: (lambda: None, None)}  # type: ignore[assignment]
    coord._unschedule_refresh = lambda: unsched_calls.append(1)  # type: ignore[method-assign]
    coord._schedule_refresh = lambda: sched_calls.append(1)  # type: ignore[method-assign]

    entry.options["router_wan"]["enabled"] = False
    res_off = coord.apply_options()
    assert res_off["enabled"] is False and unsched_calls == [1]

    entry.options["router_wan"]["enabled"] = True
    res_on = coord.apply_options()
    assert res_on["enabled"] is True and sched_calls == [1]

    # _maybe_fetch_miwifi_meta retries after transient error, and _async_update_data preserves _location_url.
    miwifi_attempts = {"n": 0}

    class _FlakyCore:
        @staticmethod
        def miwifi_fetch_init_info(_host: str, _timeout: int = 2000) -> str:
            miwifi_attempts["n"] += 1
            if miwifi_attempts["n"] == 1:
                raise RuntimeError("transient")
            return json.dumps({"mac": "aa:bb:cc:dd:ee:ff", "routername": "MiWiFi"})

        @staticmethod
        def upnp_igd_discover(*_a: Any) -> list[str]:
            return []

        @staticmethod
        def upnp_igd_fetch_description(*_a: Any) -> dict[str, Any]:
            raise RuntimeError("offline")

        @staticmethod
        def upnp_igd_poll_status(*_a: Any) -> dict[str, Any]:
            raise RuntimeError("poll fail")

    hass.async_add_executor_job = lambda fn, *a: asyncio.sleep(0, result=fn(*a))
    monkeypatch.setattr("custom_components.unihome.ecosystems.router_wan.get_native_core", lambda: _FlakyCore)
    coord._description = {"wan_conn_control_url": "http://[fe80::1]:5351/ctl", "wan_conn_service_type": "x"}
    with pytest.raises(UpdateFailed):
        await coord._async_update_data()
    assert coord._miwifi_checked is False
    assert coord._location_url == "http://[fe80::1]:5351/rootDesc.xml"

    # P212: inside the retry window the probe is skipped; once it elapses the retry runs.
    await coord._maybe_fetch_miwifi_meta(_FlakyCore)
    assert miwifi_attempts["n"] == 1 and coord._miwifi_checked is False
    coord._miwifi_retry_at = 1e-9

    # Second attempt succeeds in miwifi meta fetch and sets _miwifi_checked = True.
    await coord._maybe_fetch_miwifi_meta(_FlakyCore)
    assert coord._miwifi_checked is True and coord.mac == "aa:bb:cc:dd:ee:ff"

    # [13]: Empty host device_key does not drift from default to udn.
    ssdp_entry = _make_entry("uh_ssdp", options={"router_wan": {"enabled": True}})
    ssdp_coord = RouterWanCoordinator(hass, ssdp_entry)
    key_before = ssdp_coord.device_key
    ssdp_coord._description = {"udn": "uuid:discovered-udn"}
    assert ssdp_coord.device_key == key_before == "uh_ssdp"

    # [13]: async_adopt_upnp_router_entities checks conflicts before unloading and sets new_device_id.
    ereg = er.async_get(hass)
    upnp_1 = SimpleNamespace(entry_id="upnp_a", domain="upnp", state="loaded")
    upnp_2 = SimpleNamespace(entry_id="upnp_b", domain="upnp", state="loaded")
    uh_adopt = _make_entry("uh_adopt", options={"router_wan": {"host": "192.168.50.1"}})
    hass.config_entries.entries.update({"upnp_a": upnp_1, "upnp_b": upnp_2, "uh_adopt": uh_adopt})

    ereg.async_get_or_create("binary_sensor", "upnp", "u1_wan", config_entry=upnp_1, suggested_object_id="r1_wan_status")
    ereg.async_get_or_create("binary_sensor", "upnp", "u2_wan", config_entry=upnp_2, suggested_object_id="r2_wan_status")

    unloaded: list[str] = []
    seen_migrate_kw: list[dict[str, Any]] = []
    orig_update_plat = ereg.async_update_entity_platform

    def _spy_update_plat(entity_id: str, new_platform: str, **kw: Any) -> Any:
        seen_migrate_kw.append({"entity_id": entity_id, **kw})
        return orig_update_plat(entity_id, new_platform, **kw)

    async def _fake_unload(eid: str) -> bool:
        unloaded.append(eid)
        hass.config_entries.entries[eid].state = "not_loaded"
        return True

    hass.config_entries.async_unload = _fake_unload
    monkeypatch.setattr(ereg, "async_update_entity_platform", _spy_update_plat)

    adopted = await async_adopt_upnp_router_entities(hass, uh_adopt)
    assert adopted == ["binary_sensor.r1_wan_status"]
    # Second colliding router (upnp_b) must NOT be unloaded.
    assert unloaded == ["upnp_a"]
    assert seen_migrate_kw and seen_migrate_kw[0].get("new_device_id")

    # Running again when UniHome entity already exists must NOT unload upnp_b.
    unloaded.clear()
    adopted_again = await async_adopt_upnp_router_entities(hass, uh_adopt)
    assert adopted_again == [] and unloaded == []


# ---------------------------------------------------------------------------
# [89]: lan_brands validation, _cfg_int, delete, scan, OAuth state/TTL
# ---------------------------------------------------------------------------


async def test_s5a_89_lan_brands_validation_delete_and_oauth(hass: Any) -> None:
    from custom_components.unihome.ecosystems.lan_brands import (
        _build_stored_device,
        _cfg_int,
        _probe_single_brand_device,
        async_handle_lan_brands_action,
    )

    with pytest.raises(ValueError, match="fake IP"):
        _build_stored_device("gree", {"host": "198.18.0.5"})
    with pytest.raises(ValueError, match="invalid host"):
        await _probe_single_brand_device("gree", {"host": "bad host!"})

    # Panasonic probe uses _valid_port and does not crash on invalid port string/bool.
    with patch("unihome.platforms.panasonic.probe_panasonic_lan", AsyncMock(return_value={"reachable": True})) as p_mock:
        await _probe_single_brand_device("panasonic", {"host": "10.0.0.22", "port": "not-int"})
        assert p_mock.await_args.kwargs["port"] is None

    assert _cfg_int({"devtype": ""}, {"devtype": "0x5200"}, "devtype", 0x4E2A) == 0x5200
    assert _cfg_int({"devtype": True}, {"devtype": 10}, "devtype", 0x4E2A) == 0x4E2A

    entry = _make_entry(options={"gree": {"enabled": True, "devices": [{"host": "10.0.0.10", "port": 7000}]}})
    rt = SimpleNamespace(options=entry.options)
    hass.config_entries.async_update_entry = lambda e, options=None: e.options.update(options or {})

    # Delete with both host and device_id still deletes device lacking device_id.
    res_del = await async_handle_lan_brands_action(
        hass, entry, rt, "delete", {"brand": "gree", "config": {"host": "10.0.0.10", "device_id": "missing_did"}}
    )
    assert res_del["lan_brands"]["brands"]["gree"]["devices"] == []

    # scan rejects string brands or invalid timeout.
    with pytest.raises(ValueError, match="brands"):
        await async_handle_lan_brands_action(hass, entry, rt, "scan", {"config": {"brands": "gree"}})
    with pytest.raises(ValueError, match="timeout"):
        await async_handle_lan_brands_action(hass, entry, rt, "scan", {"config": {"timeout": True}})

    # hc_oauth_start -> hc_oauth_submit enforces state and TTL.
    start_res = await async_handle_lan_brands_action(hass, entry, rt, "hc_oauth_start", {"config": {"region": "cn"}})
    with pytest.raises(ValueError, match="state mismatch"):
        await async_handle_lan_brands_action(
            hass,
            entry,
            rt,
            "hc_oauth_submit",
            {"config": {"code_or_url": "hcauth://auth/prod?code=abc&state=wrong"}},
        )
    rt._hc_oauth_flow["ts"] -= 700.0
    with pytest.raises(ValueError, match="expired"):
        await async_handle_lan_brands_action(
            hass,
            entry,
            rt,
            "hc_oauth_submit",
            {"config": {"code_or_url": f"hcauth://auth/prod?code=abc&state={start_res['state']}"}},
        )


# ---------------------------------------------------------------------------
# [51], [92], [93], [211]: SGCC sensor last_reset & SgccHub lifecycle
# ---------------------------------------------------------------------------


def test_s5a_51_sgcc_sensor_state_classes_and_last_reset() -> None:
    from homeassistant.components.sensor import SensorStateClass

    from custom_components.unihome.ecosystems.sgcc_sensor import _SGCC_METRICS, UniHomeSgccSensor

    by_key = {d.key: d for d in _SGCC_METRICS}
    assert by_key["last_day_usage"].state_class is None
    assert by_key["last_day_cost"].state_class is None
    assert by_key["month_usage"].state_class == SensorStateClass.TOTAL
    assert by_key["month_cost"].state_class == SensorStateClass.TOTAL

    rec: dict[str, Any] = {
        "uid": "u1",
        "month": {"month": "2026-11", "usage": 300.0, "cost": 180.0},
        "last_day_usage": 10.0,
        "last_day_cost": 5.5,
    }
    bridge = SimpleNamespace(record=lambda uid: rec if uid == "u1" else None)

    m_usage = UniHomeSgccSensor(bridge, "u1", by_key["month_usage"])
    m_cost = UniHomeSgccSensor(bridge, "u1", by_key["month_cost"])
    d_usage = UniHomeSgccSensor(bridge, "u1", by_key["last_day_usage"])

    assert d_usage.last_reset is None
    lr_nov = m_usage.last_reset
    assert lr_nov is not None and lr_nov.year == 2026 and lr_nov.month == 11 and lr_nov.day == 1
    assert m_cost.last_reset == lr_nov

    # Billing month rollover updates last_reset so HA Recorder resets instead of logging negative sum.
    rec["month"] = {"month": "2026-12", "usage": 10.0, "cost": 5.0}
    lr_dec = m_usage.last_reset
    assert lr_dec is not None and lr_dec.month == 12 and lr_dec != lr_nov


async def test_s5a_92_93_211_sgcc_hub_start_close_and_partial_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.unihome.ecosystems.sgcc_hub import SgccHub
    from unihome.platforms.sgcc.client import ApiError

    # [92]: start() must not spawn background task without password or valid session file.
    started: list[str] = []
    hass = SimpleNamespace(
        config=None,
        async_create_background_task=lambda coro, name: (started.append(name), coro.close())[0],
    )
    cfg_no_pw = {"enabled": True, "account": "13800001111", "password": ""}
    hub_no_pw = SgccHub(hass, SimpleNamespace(option=lambda k: cfg_no_pw if k == "sgcc" else {}), data_dir=tmp_path)
    hub_no_pw.start()
    assert hub_no_pw._task is None and started == []

    # _async_has_credentials re-checks disk rather than permanently caching True.
    app_sess_path = tmp_path / "sgcc_app_session.json"
    app_sess_path.write_text(json.dumps({"token": "t", "expiresAt": 9999999999}), encoding="utf-8")
    with patch("unihome.platforms.sgcc.app_client.has_valid_app_session", side_effect=[True, False]):
        assert await hub_no_pw._async_has_credentials(cfg_no_pw, require_password=True) is True
        assert await hub_no_pw._async_has_credentials(cfg_no_pw, require_password=True) is False

    # [211]: async_sgcc_sms_send & async_sgcc_sms_login call close() on SGCCAppApi.
    closed: list[str] = []

    class _FakeSmsApi:
        def send_login_sms(self, phone: str) -> dict[str, str]:
            return {"code_key": f"ck_{phone}", "business_type": "login"}

        def login_with_sms(self, _p: str, _c: str, **_kw: Any) -> dict[str, Any]:
            return {"logged_in": True}

        def close(self) -> None:
            closed.append("closed")

    monkeypatch.setattr(hub_no_pw, "_make_sgcc_app_api", lambda _p="": _FakeSmsApi())
    await hub_no_pw.async_sgcc_sms_send("13800001111")
    await hub_no_pw.async_sgcc_sms_login("13800001111", "123456")
    assert closed == ["closed", "closed"]

    # [93]: Partial multi-account sync failure flushes updated account 1, and stats failure doesn't advance last_sync_at.
    class _PartialApi:
        cooldown_until = 0.0

        def connect(self) -> None:
            return None

        def accounts(self) -> list[dict[str, Any]]:
            return [{"consNo_dst": "10000000001", "proNo": "35"}, {"consNo_dst": "10000000002", "proNo": "35"}]

        def balance(self, acct: dict[str, Any]) -> dict[str, Any]:
            if acct["consNo_dst"] == "10000000002":
                raise ApiError("acct2 boom", "err")
            return {"sumMoney": "50.0"}

        def month_bills(self, _acct: dict[str, Any], year: int) -> dict[str, Any]:
            return {"mothEleList": [{"month": f"{year}-01", "monthEleNum": "10", "monthEleCost": "5"}]}

        def daily(self, _acct: dict[str, Any], _s: str, end: str) -> list[dict[str, Any]]:
            return [{"day": end, "dayElePq": "3.0"}]

        def close(self) -> None:
            return None

    cfg_ok = {"enabled": True, "account": "13800001111", "password": "pw"}
    hub_dir2 = tmp_path / "hub2"
    hub_partial = SgccHub(
        SimpleNamespace(config=None),
        SimpleNamespace(option=lambda k: cfg_ok if k == "sgcc" else {}),
        data_dir=hub_dir2,
        api_factory=lambda **_k: _PartialApi(),
    )
    with pytest.raises(ApiError, match="acct2 boom"):
        await hub_partial.async_sync(force=True)
    # Reloading from disk must show account 1 was flushed despite account 2 failing.
    reloaded = SgccHub(
        SimpleNamespace(config=None),
        SimpleNamespace(option=lambda k: cfg_ok if k == "sgcc" else {}),
        data_dir=hub_dir2,
    )
    assert reloaded._store.list_account_ids() == ["10000000001"]

    # If statistics publishing raises, last_sync_at must remain 0.0.
    class _OkOneApi(_PartialApi):
        def accounts(self) -> list[dict[str, Any]]:
            return [{"consNo_dst": "10000000001", "proNo": "35"}]

    hub_stat_fail = SgccHub(
        SimpleNamespace(config=None),
        SimpleNamespace(option=lambda k: cfg_ok if k == "sgcc" else {}),
        data_dir=tmp_path / "hub3",
        api_factory=lambda **_k: _OkOneApi(),
        stats_importer=lambda *_a: (_ for _ in ()).throw(RuntimeError("stats boom")),
    )
    with pytest.raises(RuntimeError, match="stats boom"):
        await hub_stat_fail.async_sync(force=True)
    assert hub_stat_fail.last_sync_at == 0.0
