"""Regression tests for UniHome audit slice S4a_cc_core."""
from __future__ import annotations



import asyncio
import gc
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from custom_components.unihome import diagnostics as diag_mod
from custom_components.unihome.core import filters as flt
from custom_components.unihome.core import latency_store
from custom_components.unihome.core import stack_adapter as sa
from custom_components.unihome.core.cloud import CloudAccountManager, LoginError
from custom_components.unihome.core.device_notices import DeviceNotices
from custom_components.unihome.core.ha_entity_cards import build_ha_entity_card_row
from custom_components.unihome.core.light_groups import LightGroupManager, UniHomeLightGroupEntity
from custom_components.unihome.core.login_flow import CloudLoginSteps
from custom_components.unihome.core.mesh_self_heal import MeshResetSelfHealer
from custom_components.unihome.core.reauth import ReauthSteps
from custom_components.unihome.core.redact import REDACTED, mask_middle, scrub
from custom_components.unihome.core.supervisor import ISSUE_CENTRAL, Supervisor
from custom_components.unihome.core.wizard import RootWizard
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud.account import AccountSnapshot

from .conftest import DOMAIN
class _MemStore:
    def __init__(self, key: str = "") -> None:
        self.key = key
        self.data: Any = None

    async def async_load(self) -> Any:
        return self.data

    async def async_save(self, data: Any) -> None:
        self.data = data

    async def load(self) -> Any:
        return self.data

    async def save(self, data: Any) -> None:
        self.data = data

    async def clear(self) -> None:
        self.data = None
class _FakeStates:
    def __init__(self) -> None:
        self._map: dict[str, SimpleNamespace] = {}

    def get(self, entity_id: str) -> SimpleNamespace | None:
        return self._map.get(entity_id)

    def set(self, entity_id: str, state: str, attributes: dict[str, Any] | None = None) -> None:
        self._map[entity_id] = SimpleNamespace(
            entity_id=entity_id,
            state=state,
            attributes=dict(attributes or {}),
        )
def _make_snap(dids: list[str], *, uid: str = "u1") -> AccountSnapshot:
    return AccountSnapshot(
        region="cn",
        auth_style="oauth",
        user_id=uid,
        devices=[DeviceInfo(did=d, model="m1", name=f"Dev {d}", protocol="wifi") for d in dids],
        homes=[],
        ble_bindkeys={},
    )
# ------------------------------------------------------------------ [63], [64], [226] Security & redaction


def test_redact_scrub_url_params_compound_keys_and_mask_middle() -> None:
    url = "https://example.com/auth?password=Secret123&ssecurity=AbcDef&api_key=sk-999&cookie=sid1&psk=k1&code=c1"
    cleaned = scrub(url)
    for secret in ("Secret123", "AbcDef", "sk-999", "sid1", "k1", "c1"):
        assert secret not in cleaned
    assert f"password={REDACTED}" in cleaned
    assert f"ssecurity={REDACTED}" in cleaned
    assert f"api_key={REDACTED}" in cleaned

    for line in (
        "api_key=sk-1234567890",
        "servicetoken=mysecrettok",
        "passtoken=ptok999",
        "encryption_key=enc123",
        "noise_psk=npsk123",
        "authorization=Basic_abc",
    ):
        assert line.split("=", 1)[1] not in scrub(line)
        assert REDACTED in scrub(line)

    assert mask_middle("secret", 0, 3) == "******"
    assert mask_middle("ab", 2, 3) == "***"
    assert mask_middle("abcd", 2, 2) == "****"
    assert mask_middle("abcdefghij", 2, 2) == "ab******ij"
def test_diagnostics_redacts_username_iv_and_external_ip() -> None:
    payload = {
        "entry": {
            "options": {
                "lan_brands": {
                    "hc1": {"iv": "base64-iv-value", "code_verifier": "cv-123"},
                    "tp1": {"username": "user@example.com", "password": "pw1"},
                }
            }
        },
        "router_wan": {
            "host": "192.168.1.1",
            "data": {"external_ip": "203.0.113.45", "wan_ip": "2001:db8:1:2::99"},
        },
    }
    out = diag_mod.redact(payload)
    assert out["entry"]["options"]["lan_brands"]["hc1"]["iv"] == REDACTED
    assert out["entry"]["options"]["lan_brands"]["hc1"]["code_verifier"] == REDACTED
    assert out["entry"]["options"]["lan_brands"]["tp1"]["username"] == REDACTED
    assert out["router_wan"]["host"] == "192.168.1.x"
    assert out["router_wan"]["data"]["external_ip"] == "203.0.113.x"
    assert out["router_wan"]["data"]["wan_ip"] == "2001:db8:1:2::x"
# ------------------------------------------------------------------ [9] ha_entity_cards


def test_ha_entity_card_preserves_real_domain_on_entity_row() -> None:
    hass = SimpleNamespace(states=_FakeStates())
    hass.states.set("input_boolean.away_mode", "on", {"friendly_name": "Away"})
    hass.states.set("input_button.ring_bell", "unknown", {"friendly_name": "Ring"})
    hass.states.set("valve.water_main", "open", {"friendly_name": "Main Valve"})

    r_bool = build_ha_entity_card_row(hass, "input_boolean.away_mode")
    assert r_bool["type"] == "switch"
    assert r_bool["category"] == "switch"
    assert r_bool["entities"][0]["platform"] == "input_boolean"
    assert r_bool["entities"][0]["domain"] == "input_boolean"

    r_btn = build_ha_entity_card_row(hass, "input_button.ring_bell")
    assert r_btn["type"] == "button"
    assert r_btn["entities"][0]["platform"] == "input_button"
    assert r_btn["entities"][0]["domain"] == "input_button"

    r_valve = build_ha_entity_card_row(hass, "valve.water_main")
    assert r_valve["type"] == "switch"
    assert r_valve["entities"][0]["platform"] == "valve"
    assert r_valve["entities"][0]["domain"] == "valve"
# ------------------------------------------------------------------ [11] RootWizard


async def test_root_wizard_execute_preserves_token_passes_model_class_and_aligns_order() -> None:
    known_dev = DeviceInfo(did="gw-1", model="", ip="10.0.0.10", token="a" * 32)
    seen_plan_kwargs: list[dict[str, Any]] = []
    seen_enable_kwargs: list[dict[str, Any]] = []

    steps = [
        SimpleNamespace(where="device", manual=False, command="dev_cmd_1", argv=None, description="Device step 1"),
        SimpleNamespace(where="host", manual=False, command=None, argv=["echo", "hi"], description="Host step 1"),
        SimpleNamespace(where="device", manual=True, command="manual_cmd", argv=None, description="Manual step"),
    ]
    fake_plan = SimpleNamespace(model_class="multimode_gw1", method="telnet", auto_runnable=True, steps=steps)
    fake_res = SimpleNamespace(
        executed=True,
        message="ok",
        plan=fake_plan,
        results=[
            SimpleNamespace(ok=True, exit_code=0, stdout="host-out", stderr=""),
            SimpleNamespace(ok=True, exit_code=0, stdout="dev-out", stderr=""),
        ],
    )

    class _FakeMgr:
        def plan(self, device, *, model_class=None):
            seen_plan_kwargs.append({"device": device, "model_class": model_class})
            return fake_plan

        async def enable(self, device, *, dry_run, confirm, runner, host_runner, model_class=None):
            seen_enable_kwargs.append({"device": device, "model_class": model_class})
            return fake_res

    wiz = RootWizard(
        lambda: [known_dev],
        manager_factory=lambda: _FakeMgr(),
        runner_factory=lambda _m, _h: object(),
    )
    wiz._host_runner_factory = lambda: object()

    out = await wiz.execute("10.0.0.10", {"model_class": "multimode_gw1"}, "I-UNDERSTAND")
    assert out["ok"] is True
    assert seen_plan_kwargs[0]["device"].token == "a" * 32
    assert seen_plan_kwargs[0]["model_class"] == "multimode_gw1"
    assert seen_enable_kwargs[0]["device"].token == "a" * 32
    assert seen_enable_kwargs[0]["model_class"] == "multimode_gw1"
    assert [r["description"] for r in out["results"]] == ["Host step 1", "Device step 1"]
# ------------------------------------------------------------------ [80], [176] Reauth & LoginFlow


async def test_reauth_and_login_flow_cancel_previous_flow_on_retry() -> None:
    cancelled_reauth: list[str] = []

    class _ReauthAcc:
        data = {"region": "cn", "auth_style": "oauth"}
        methods = lambda _self, _r: ["qr", "oauth"]  # noqa: E731

        def __init__(self) -> None:
            self.n = 0

        async def async_login_start(self, region, method):
            self.n += 1
            return {"flow_id": f"rf-{self.n}", "qr_image_url": "", "url": "https://oauth.example/r"}

        async def async_oauth_submit(self, fid, code_or_url):
            return {"state": "error"}

        async def async_login_cancel(self, fid):
            cancelled_reauth.append(fid)

    class _Flow(ReauthSteps):
        def __init__(self, entry) -> None:
            self.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda _eid: entry))
            self.context = {"entry_id": "e1"}

        def async_show_form(self, **kw):
            return {"type": "form", **kw}

        def async_abort(self, *, reason):
            return {"type": "abort", "reason": reason}

    racc = _ReauthAcc()
    entry = SimpleNamespace(entry_id="e1", options={}, runtime_data=SimpleNamespace(account=racc))
    rf = _Flow(entry)
    form1 = await rf.async_step_reauth()
    assert form1["step_id"] == "reauth_oauth"
    assert "qr" not in form1["description_placeholders"]
    assert form1["description_placeholders"]["url"] == "https://oauth.example/r"
    assert rf._reauth_login == "rf-1"

    form2 = await rf.async_step_reauth_oauth({"code_or_url": "bad"})
    assert form2["step_id"] == "reauth_oauth"
    assert cancelled_reauth == ["rf-1"]
    assert rf._reauth_login == "rf-2"

    cancelled_login: list[str] = []

    class _LoginAcc:
        def __init__(self) -> None:
            self.n = 0

        async def async_login_start(self, region, method):
            self.n += 1
            return {"flow_id": f"lf-{self.n}", "qr_image_url": "data:qr", "url": ""}

        async def async_login_poll(self, fid):
            return {"state": "error"}

        async def async_login_cancel(self, fid):
            cancelled_login.append(fid)

    class _LFlow(CloudLoginSteps):
        def __init__(self, acc) -> None:
            self.hass = None
            self._login_account = acc
            self._login_region = "cn"
            self._login_client_id = "cid"
            self._xh_pick_done = True

        def async_show_form(self, **kw):
            return {"type": "form", **kw}

    lf = _LFlow(_LoginAcc())
    await lf.async_step_cloud_qr()
    assert lf._login_flow == "lf-1"
    await lf.async_step_cloud_qr({})
    assert cancelled_login == ["lf-1"]
    assert lf._login_flow == "lf-2"
# ------------------------------------------------------------------ [78] latency_store


async def test_latency_store_throttle_isolated_per_hass_instance() -> None:
    store1 = _MemStore(latency_store.STORE_KEY)
    store2 = _MemStore(latency_store.STORE_KEY)
    h1 = SimpleNamespace(data={"_stores": {latency_store.STORE_KEY: store1}})
    h2 = SimpleNamespace(data={"_stores": {latency_store.STORE_KEY: store2}})
    router = SimpleNamespace(export_latency_seeds=lambda: {"d1": {"miio_lan": 5.0}})

    assert await latency_store.async_save_seeds(h1, router, min_interval_s=3600.0) == 1
    assert await latency_store.async_save_seeds(h1, router, min_interval_s=3600.0) == 0
    # Distinct hass instance must not inherit h1's throttle timestamp.
    assert await latency_store.async_save_seeds(h2, router, min_interval_s=3600.0) == 1
    del h1
    gc.collect()
    assert await latency_store.async_save_seeds(h2, router, min_interval_s=3600.0) == 0
# ------------------------------------------------------------------ [81] stack_adapter


async def test_stack_adapter_reload_empty_patch_paths_and_malformed_options() -> None:
    opts = sa.to_stack_options({"transports": "bad", "xiaomihub": ["bad"]})
    assert isinstance(opts["transports"], dict)
    assert opts["xiaomihub"]["host"]

    applied: list[dict] = []
    loader = SimpleNamespace(patch_paths=(), set_patches=lambda p: applied.append(p))
    count = await sa.async_reload_spec_patches(loader)
    assert count is not None and count > 0
    assert len(applied) == 1
# ------------------------------------------------------------------ [82], [209] supervisor & filters & device_notices


async def test_supervisor_clears_central_issue_on_removal_and_awaits_workers() -> None:
    removed_notices: list[str] = []
    hass = SimpleNamespace(data={}, loop=asyncio.get_running_loop())
    rt = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        hub=SimpleNamespace(devices={}, sources=lambda _d: (), device=lambda _d: None, spec_for=lambda _d: None),
        _router_transports=lambda: [],
        _spawn=lambda coro: asyncio.create_task(coro),
    )
    sup = Supervisor(rt, DOMAIN)
    sup.issues.raise_issue(ISSUE_CENTRAL, {"count": "1"})
    sup._central_notice_active = True
    sup._dismiss_central_notice = lambda: removed_notices.append("dismissed")  # type: ignore[method-assign]

    sup._tick()
    assert ISSUE_CENTRAL not in sup.issues.active
    assert removed_notices == ["dismissed"]

    cancelled_done = asyncio.Event()

    async def _worker() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.01)
            cancelled_done.set()
            raise

    t = asyncio.create_task(_worker())
    sup.reads._workers.add(t)
    await asyncio.sleep(0)
    await sup.async_stop(timeout=1.0)
    assert not sup.reads._workers
    assert cancelled_done.is_set()
async def test_filters_consistency_and_loop_safe_choices() -> None:
    devs = [
        DeviceInfo(did="d1", model="xiaomi.router.rd08", name="R1", protocol="wifi", extra={"home": "H1", "room": "Study"}),
        DeviceInfo(did="d2", model="lumi.sensor.v1", name="S1", protocol="zigbee", extra={"home": "H1", "room": "Bath"}),
    ]
    raw = {
        "homes": ["H1"],
        "rooms": {"mode": "include", "items": ["Study"]},
        "connection": {"mode": "exclude", "items": ["zigbee"]},
        "logic": "and",
    }
    norm = flt.normalize(raw)
    cf = flt.compile_filters(norm)
    for d in devs:
        assert cf.matches(d) == flt.matches(d, norm)

    ch = flt.choices(devs)
    assert "xiaomi.router.rd08" in ch["model_names"]
async def test_device_notices_stop_during_load_excluded_removal_and_save_retry() -> None:
    load_started = asyncio.Event()
    load_release = asyncio.Event()

    class _SlowStore:
        def __init__(self) -> None:
            self.fail_save = False
            self.saved: list[dict[str, Any]] = []

        async def async_load(self):
            load_started.set()
            await load_release.wait()
            return {"devices": {"d1": {"name": "D1", "model": "m1", "sources": ["miio_lan"]}}}

        async def async_save(self, data):
            if self.fail_save:
                raise OSError("disk full")
            self.saved.append(data)

    loop = asyncio.get_running_loop()
    hass = SimpleNamespace(
        loop=loop,
        async_create_task=lambda c: loop.create_task(c),
        bus=SimpleNamespace(async_fire=lambda *_a: None),
    )
    excluded = {"d_exc"}
    rt = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=excluded,
        _judge=lambda d: d in excluded,
        _router_transports=lambda: [("miio_lan", SimpleNamespace(kind=TransportKind.MIIO_LAN))],
        hub=SimpleNamespace(devices={}, sources=lambda _d: (), device=lambda _d: None),
        _tasks=set(),
    )
    st = _SlowStore()
    dn = DeviceNotices(rt, store=st, debounce_s=0.01, seed_s=0.0)
    start_t = asyncio.create_task(dn.async_start())
    await load_started.wait()
    await dn.async_stop()
    load_release.set()
    await start_t
    assert dn.loaded is False

    # Excluded removal produces no removed notice, and failed save keeps _dirty=True
    st2 = _SlowStore()
    st2.fail_save = True
    dn2 = DeviceNotices(rt, store=st2, debounce_s=0.01, seed_s=0.0)
    dn2.loaded = True
    dn2.known["d_exc"] = {"name": "Excluded", "model": "m1", "sources": ["miio_lan"]}
    dn2.known["d_keep"] = {"name": "Keep", "model": "m1", "sources": ["miio_lan"]}
    dn2.on_devices((TransportKind.MIIO_LAN, [DeviceInfo(did="d_keep", model="m1", name="Keep")]))
    assert "d_exc" not in dn2.removed
    await dn2._flush()
    assert dn2._dirty is True
# ------------------------------------------------------------------ [10], [152], [218] light_groups


async def test_light_group_recovery_edge_overlap_inflight_and_single_observe(hass, caplog) -> None:
    states = _FakeStates()
    states.set("light.a", "on", {"supported_color_modes": ["brightness"], "brightness": 200})
    states.set("light.b", "unavailable", {})
    hass.states = states

    calls: list[tuple[str, str, dict[str, Any]]] = []
    call_gate = asyncio.Event()
    call_started = asyncio.Event()

    async def _async_call(domain, service, data, **_kw):
        calls.append((domain, service, dict(data)))
        if domain == "light" and not call_gate.is_set():
            call_started.set()
            await call_gate.wait()

    hass.services = SimpleNamespace(async_call=_async_call)

    ent = UniHomeLightGroupEntity(
        SimpleNamespace(hass=hass, manager=None, hub=None, excluded=set()),
        "g1",
        {"name": "G1", "entities": ["light.a", "light.b"], "sync_on_off": True},
    )
    ent.hass = hass
    ent.entity_id = "light.g1"
    ent._consensus_on = True

    # [10] Recovery edge unavailable -> off must NOT invert _consensus_on (stays True, aligns to True)
    ent._on_member_event(
        SimpleNamespace(
            data={
                "entity_id": "light.b",
                "old_state": SimpleNamespace(entity_id="light.b", state="unavailable"),
                "new_state": SimpleNamespace(entity_id="light.b", state="off"),
            },
            context=SimpleNamespace(id="c1", parent_id=None, user_id=None),
        )
    )
    states.set("light.b", "off", {"supported_color_modes": ["onoff"]})
    ent._on_member_event(
        SimpleNamespace(
            data={
                "entity_id": "light.b",
                "old_state": SimpleNamespace(entity_id="light.b", state="unavailable"),
                "new_state": SimpleNamespace(entity_id="light.b", state="off"),
            },
            context=SimpleNamespace(id="c2", parent_id=None, user_id=None),
        )
    )
    call_gate.set()
    await ent._async_enforce_sync_on_off()
    assert not any(c[1] == "turn_off" for c in calls)

    # [152] Overlapping async_turn_on / async_turn_off keeps _group_cmd_inflight True until both finish
    calls.clear()
    call_gate.clear()
    call_started.clear()
    t1 = asyncio.create_task(ent.async_turn_on())
    await call_started.wait()
    assert ent._group_cmd_inflight is True
    t2 = asyncio.create_task(ent.async_turn_off())
    await asyncio.sleep(0)
    assert ent._group_cmd_inflight is True
    call_gate.set()
    await asyncio.gather(t1, t2)
    assert ent._group_cmd_inflight is False

    # [218] async_write_ha_state observes member states at most once
    observe_count = 0
    orig_observe = ent._observe_member_states

    def _counting_observe(m_states):
        nonlocal observe_count
        observe_count += 1
        return orig_observe(m_states)

    ent._observe_member_states = _counting_observe  # type: ignore[method-assign]
    ent.async_write_ha_state = lambda: None  # bypass entity platform write
    # Invoke UniHomeLightGroupEntity.async_write_ha_state directly with patched super().async_write_ha_state
    ent2 = UniHomeLightGroupEntity(
        SimpleNamespace(hass=hass, manager=None, hub=None, excluded=set()),
        "g2",
        {"name": "G2", "entities": ["light.a", "light.b"]},
    )
    ent2.hass = hass
    ent2_obs = 0
    orig_obs2 = ent2._observe_member_states

    def _count2(m):
        nonlocal ent2_obs
        ent2_obs += 1
        return orig_obs2(m)

    ent2._observe_member_states = _count2  # type: ignore[method-assign]
    ent2._cached_mstates = [("light.a", states.get("light.a"))]
    ent2._observed_in_write = False
    _ = (
        ent2.supported_color_modes,
        ent2.min_color_temp_kelvin,
        ent2.max_color_temp_kelvin,
        ent2.color_mode,
        ent2.effect_list,
        ent2.supported_features,
    )
    assert ent2_obs == 1
    ent2._cached_mstates = None

    # [152] _done callback logs exception on _sync_task failure
    caplog.set_level(logging.WARNING, logger="custom_components.unihome.core.light_groups")

    async def _boom():
        raise RuntimeError("sync boom")

    ent._async_enforce_sync_on_off = _boom  # type: ignore[method-assign]
    ent._on_sync_timer()
    await asyncio.sleep(0.02)
    assert any("sync_on_off task failed" in rec.message for rec in caplog.records)
async def test_light_group_hide_members_recovers_after_reload_delete(hass) -> None:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    ereg = er.async_get(hass)
    dreg = dr.async_get(hass)
    entry = SimpleNamespace(entry_id="e_lg", options={"light_groups": {
        "g1": {"name": "G1", "entities": ["light.m1"], "hide_members": True},
    }})
    dev = dreg.async_get_or_create(config_entry_id="e_lg", identifiers={(DOMAIN, "did_m1")}, name="M1")
    e_m1 = ereg.async_get_or_create("light", DOMAIN, "did_m1_light", suggested_object_id="m1", device_id=dev.id, config_entry=entry)

    rt = SimpleNamespace(hass=hass, entry=entry, option=lambda k, d=None: entry.options.get(k, d), _stopped=False, excluded=set())
    mgr1 = LightGroupManager(hass, entry, rt)
    mgr1.apply_options()
    assert ereg.async_get(e_m1.entity_id).hidden_by == er.RegistryEntryHider.INTEGRATION
    await mgr1.async_stop()

    # Simulate reload with group deleted -> new LightGroupManager restores hidden_by=None
    entry.options["light_groups"] = {}
    mgr2 = LightGroupManager(hass, entry, rt)
    mgr2.apply_options()
    assert ereg.async_get(e_m1.entity_id).hidden_by is None
    await mgr2.async_stop()
# ------------------------------------------------------------------ [40], [77], [149], [150] CloudAccountManager


async def test_cloud_logout_vs_renew_race_and_import_xh_atomic(monkeypatch) -> None:
    stores: dict[str, _MemStore] = {}
    mgr = CloudAccountManager(None, store_factory=lambda k: stores.setdefault(k, _MemStore(k)))
    old_api = SimpleNamespace(closed=False)

    async def _close():
        old_api.closed = True

    old_api.close = _close
    mgr.api = old_api
    mgr._allow_session = True
    mgr.data = {"region": "cn", "user_id": "u1", "devices": []}

    sync_started = asyncio.Event()
    sync_release = asyncio.Event()

    async def _slow_sync(_api, _region, **_kw):
        sync_started.set()
        await sync_release.wait()
        return _make_snap(["d1"], uid="u1")

    mgr._sync = _slow_sync
    renew_task = asyncio.create_task(mgr.async_renew())
    await sync_started.wait()

    await mgr.async_logout()
    sync_release.set()
    with pytest.raises(LoginError):
        await renew_task

    assert mgr.logged_in is False
    assert mgr.api is None
    assert old_api.closed is True
    assert stores["unihome.cloud_account"].data == {"logged_out": True}

    # [40] Part 2: async_import_xiaomi_home closes previous api, preserves old devices during _run_sync,
    # and rolls back token_store when _restore fails.
    import custom_components.unihome.migration.import_xh as import_xh_mod

    fake_imported = SimpleNamespace(
        region="cn",
        user_id="u2",
        central_client_id="cid-2",
        central_ca_pem="CA",
        token_record=lambda: {"kind": "oauth", "access_token": "tok2"},
        central_record=lambda: {"client_id": "cid-2", "ca_pem": "CA", "cert_pem": "CERT2"},
    )
    monkeypatch.setattr(import_xh_mod, "async_import_from_ha", AsyncMock(return_value=fake_imported))

    mgr2 = CloudAccountManager(
        SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda _d: [])),
        store_factory=lambda k: stores.setdefault(k + "_2", _MemStore(k)),
    )
    await mgr2.token_store.save({"access_token": "prev_tok"})
    prev_api = SimpleNamespace(closed=False)

    async def _close_prev():
        prev_api.closed = True

    prev_api.close = _close_prev
    mgr2.api = prev_api
    mgr2.data = {"region": "cn", "user_id": "u_prev", "devices": [{"did": "keep_during_sync"}]}

    # Failed restore must NOT overwrite token_store
    mgr2._restore = lambda *_a: (_ for _ in ()).throw(RuntimeError("restore boom"))
    assert await mgr2.async_import_xiaomi_home() is False
    assert await mgr2.token_store.load() == {"access_token": "prev_tok"}

    # Successful restore keeps prev devices visible during _run_sync, then atomically switches & closes prev_api
    new_api = SimpleNamespace(closed=False)
    seen_dids_during_sync: list[int] = []

    async def _import_sync(_api, _region, **_kw):
        seen_dids_during_sync.append(len(mgr2.data.get("devices") or ()))
        return _make_snap(["imported_dev"], uid="u2")

    mgr2._restore = lambda _r, _ts, _tok: new_api
    mgr2._sync = _import_sync
    assert await mgr2.async_import_xiaomi_home() is True
    assert seen_dids_during_sync == [1]
    assert prev_api.closed is True
    assert mgr2.api is new_api
    assert [d["did"] for d in mgr2.data["devices"]] == ["imported_dev"]


async def test_cloud_mesh_key_error_preservation_mutation_locking_and_singleflight_cancel() -> None:
    stores: dict[str, _MemStore] = {}
    mgr = CloudAccountManager(None, store_factory=lambda k: stores.setdefault(k, _MemStore(k)))
    mgr._allow_session = True
    mgr.data = {
        "region": "cn",
        "auth_style": "oauth",
        "user_id": "u1",
        "devices": [{"did": "101", "model": "m1", "name": "D1", "protocol": "mesh"}],
        "bindkeys": {},
        "ble_mesh_keys": {},
    }

    # [77] Legacy fallback returning empty must NOT wipe primary AuthError
    class AuthError(Exception):
        pass

    class _PrimaryApi:
        style = "legacy"

        async def ble_mesh_keys(self, *_a):
            raise AuthError("401 unauthorized")

    class _EmptyLeg:
        async def blemesh_ctl_info(self, *_a):
            return {}

        async def blemesh_query_dev(self, *_a):
            return []

    mgr.api = _PrimaryApi()
    mgr._open_sibling_legacy_api = AsyncMock(return_value=_EmptyLeg())  # type: ignore[method-assign]
    auth_calls: list[BaseException] = []
    mgr.on_auth_error = auth_calls.append
    res_bk = await mgr.async_sync_ble_mesh_keys(["101"])
    assert res_bk["ok"] is False
    assert mgr.auth_failed is True and len(auth_calls) == 1

    # [149] Direct mutation during _run_sync bumps snapshot_version so stale incremental refresh aborts
    sync_started = asyncio.Event()
    sync_release = asyncio.Event()

    async def _inc_sync(_api, _region, **_kw):
        sync_started.set()
        await sync_release.wait()
        return _make_snap(["101"], uid="u1")

    mgr._sync = _inc_sync
    t_inc = asyncio.create_task(mgr.async_refresh_devices_incremental())
    await sync_started.wait()
    await mgr.async_record_device_room("101", "Bedroom", "HomeA")
    sync_release.set()
    inc_res = await t_inc
    assert inc_res["ok"] is False and inc_res["reason"] == "stale_version"
    assert mgr.data["room_overrides"]["101"]["room"] == "Bedroom"

    # [150] Cancelling first caller keeps singleflight task alive for second caller
    sync_started.clear()
    sync_release.clear()
    call_count = 0

    async def _counting_sync(_api, _region, **_kw):
        nonlocal call_count
        call_count += 1
        sync_started.set()
        await sync_release.wait()
        return _make_snap(["101", "102"], uid="u1")

    mgr._sync = _counting_sync
    c1 = asyncio.create_task(mgr.async_refresh_devices_incremental())
    await sync_started.wait()
    c2 = asyncio.create_task(mgr.async_refresh_devices_incremental())
    await asyncio.sleep(0)
    c1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await c1
    assert mgr._coord.inflight_inc  # still registered while running
    sync_release.set()
    res2 = await c2
    assert res2["ok"] is True
    assert call_count == 1
    assert not mgr._coord.inflight_inc


# ------------------------------------------------------------------ [57], [79], [153], [227] mesh_self_heal


async def test_mesh_self_heal_backoff_metadata_contract_and_persistence() -> None:
    mac = "AA:BB:CC:11:22:77"
    did = "990077"
    dev = DeviceInfo(
        did=did,
        model="lemesh.switch.sw0a02",
        name="Hall Light",
        mac=mac,
        protocol="mesh",
        extra={"room": "Hall", "home": "H1", "subclass_id": 7},
    )
    hub_devs = {did: dev}
    acct = SimpleNamespace(
        api=object(),
        devices=lambda: [dev],
        ble_bindkeys=lambda: {},
        async_restore_cloud_device_metadata=AsyncMock(
            side_effect=[
                {"ok": True, "renamed": True, "subclass_restored": False},  # partial failure!
                {"ok": True, "renamed": False, "subclass_restored": True},  # retry succeeds!
            ]
        ),
        async_restore_cloud_device_room=AsyncMock(return_value={"ok": True, "room_name": "Hall"}),
        async_record_device_room=AsyncMock(),
    )
    rt = SimpleNamespace(
        _stopped=False,
        hass=None,
        entry=SimpleNamespace(entry_id="e1"),
        excluded=set(),
        account=acct,
        option=lambda _k, d=None: d,
        hub=SimpleNamespace(devices=hub_devs, device=lambda d: hub_devs.get(d), spec_for=lambda _d: None),
        stack=SimpleNamespace(ble=SimpleNamespace(_unknown_seen={})),
        _spawn=lambda c: asyncio.create_task(c),
        panel_push=lambda *_a: None,
    )
    st = _MemStore("mh_s4a")
    healer = MeshResetSelfHealer(rt, store=st, poll_delays=(0.0,), rescan_delay_s=0.0, require_live_read=False)

    # [57] Repeated note_reset_detected must NOT reset backoff / attempt counters
    assert healer.note_reset_detected(mac) is not None
    norm = mac.lower()
    healer._mac_gatt_attempts[norm] = 5
    healer._mac_cooldown_step[norm] = 3
    healer._mac_cooldown[norm] = 12345.0
    healer.note_reset_detected(mac)
    assert healer._mac_gatt_attempts[norm] == 5
    assert healer._mac_cooldown_step[norm] == 3
    assert healer._mac_cooldown[norm] == 12345.0

    # [79] & [227] Partial failure (renamed=True, subclass_restored=False) stages only "subclass",
    # then retry clears pending AND cleans cooldown/attempt/beacon caches
    rebound = DeviceInfo(
        did=did,
        model="lemesh.switch.sw0a02",
        name="Default",
        mac=mac,
        protocol="mesh",
        extra={"room": "Hall", "home": "H1", "subclass_id": 1},
    )
    acct.devices = lambda: [rebound]
    healer._last_beacon_ts[norm] = 999.0
    healer._logged_warn_keys[("fresh_reg_block", norm)] = "x"
    snap = healer._snapshots[norm]
    entry = await healer._complete_restore(snap, did, rebound, "mi_home_app")
    assert entry is not None and entry["metadata_pending"] == ["subclass"]

    retried = await healer._retry_pending_metadata()
    assert len(retried) == 1 and retried[0]["ok"] is True
    assert norm not in healer._pending_reset_macs
    assert norm not in healer._mac_cooldown
    assert norm not in healer._mac_cooldown_step
    assert norm not in healer._mac_gatt_attempts
    assert norm not in healer._last_beacon_ts
    assert ("fresh_reg_block", norm) not in healer._logged_warn_keys

    # [153] async_load keeps _store_loaded=False on error; async_scan_gateways isolates errors & bad ints
    broken_store = SimpleNamespace(async_load=AsyncMock(side_effect=RuntimeError("io err")), async_save=AsyncMock())
    healer2 = MeshResetSelfHealer(rt, store=broken_store)
    await healer2.async_load()
    assert healer2._store_loaded is False

    gw1 = DeviceInfo(did="gw1", model="xiaomi.router.rd08", ip="10.0.0.1", token="a" * 32, protocol="lan", online=True)
    gw2 = DeviceInfo(did="gw2", model="xiaomi.router.rd08", ip="10.0.0.2", token="b" * 32, protocol="lan", online=True)
    rt.hub.devices.update({"gw1": gw1, "gw2": gw2})

    async def _rpc(ip, _tok, _m, _p, _t):
        if ip == "10.0.0.1":
            raise TimeoutError("gw1 timeout")
        return {"result": [{"mac": "11:22:33:44:55:66", "did": "blt.1", "pdid": "bad", "rssi": "bad"}]}

    healer3 = MeshResetSelfHealer(rt, rpc_fn=_rpc, store=st)
    hits = await healer3.async_scan_gateways()
    assert "11:22:33:44:55:66" in hits
    assert hits["11:22:33:44:55:66"][0].pdid == 0
    assert hits["11:22:33:44:55:66"][0].rssi == -75

    # [153] _spawn_save keeps _save_dirty until save completes and async_flush_save awaits in-flight save
    save_started = asyncio.Event()
    save_release = asyncio.Event()
    saved_payloads: list[dict[str, Any]] = []

    class _SlowSaveStore:
        async def async_load(self):
            return None

        async def async_save(self, payload):
            save_started.set()
            await save_release.wait()
            saved_payloads.append(payload)

    healer4 = MeshResetSelfHealer(rt, store=_SlowSaveStore())
    healer4.note_reset_detected(mac)
    await save_started.wait()
    assert healer4._save_dirty is True
    flush_t = asyncio.create_task(healer4.async_flush_save())
    await asyncio.sleep(0)
    assert not flush_t.done()
    save_release.set()
    await flush_t
    assert healer4._save_dirty is False
    assert len(saved_payloads) == 1
