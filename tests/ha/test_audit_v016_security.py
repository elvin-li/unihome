"""Regression tests for v0.1.6 audit findings: Priority #5, #6, #7 and Batch 2 rows #3-#4."""
from __future__ import annotations



import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, User
from homeassistant.exceptions import Unauthorized

import custom_components.unihome as integ
from custom_components.unihome.core import stack_adapter as sa
from custom_components.unihome.core.cloud import SNAPSHOT_KEY, TOKEN_KEY, CloudAccountManager
from custom_components.unihome.const import CONF_MODE, DEFAULT_OPTIONS, LIVE_KEYS, MODE_CLOUD, MODE_LOCAL
from unihome.account_providers import AccountProviders, PinningCertProvider, fingerprint
from unihome.core.bus import EventBus
from unihome.core.customizes.store import set_user_customizes
from unihome.core.types import DeviceInfo, TransportKind
from unihome.platforms.esphome.manager import EspHomeNodeSpec
from unihome.stack import ServiceRecord, StackParts, build_stack
from unihome.transports.cloud.account import AccountSnapshot, CentralCert
from tests.helpers import self_signed

from .conftest import DOMAIN, FAKE_TOKEN, MemStore, light_info, plug_info
def _self_signed_pem(cn: str) -> bytes:
    serial = int.from_bytes(cn.encode("utf-8"), "big") or 1
    return self_signed(cn, valid_for=datetime.timedelta(days=30), serial=serial)[0]
def _client_key_and_cert(cn: str = "mips.1.x.1") -> tuple[bytes, bytes]:
    return self_signed(cn, valid_for=datetime.timedelta(days=30), serial=99)
class _Perms:
    def __init__(self, allowed: dict[str, set[str]]) -> None:
        self._allowed = allowed

    def check_entity(self, entity_id: str, key: str) -> bool:
        return key in self._allowed.get(entity_id, set())
# ------------------------------------------------------------------ Priority #5


async def test_two_central_hubs_pin_independently_and_persist_across_reload(hass):
    assert "central_pins" in DEFAULT_OPTIONS
    assert "central_pins" in LIVE_KEYS

    pem_a = _self_signed_pem("hub-a.local")
    pem_b = _self_signed_pem("hub-b.local")
    cert_pem, key_pem = _client_key_and_cert()

    snap = AccountSnapshot(
        region="cn",
        auth_style="oauth",
        user_id="100",
        devices=[],
        homes=[],
        miio_tokens={},
        ble_bindkeys={},
        central_cert=CentralCert(cn="mips.1.x.1", key_pem=key_pem, cert_pem=cert_pem.decode(), client_id="9000001"),
    )
    acct = AccountProviders(snap)

    class _TwoHubBrowser:
        async def browse(self, service_type: str, timeout: float = 3.0) -> list[ServiceRecord]:
            return [
                ServiceRecord(name="hub-a", host="127.0.0.1", port=18883),
                ServiceRecord(name="hub-b", host="127.0.0.1", port=18884),
            ]

    fetch_calls: list[tuple[str, int]] = []

    async def fake_fetch(host: str, port: int, bundle: Any, timeout: float) -> bytes:
        fetch_calls.append((host, port))
        return pem_a if port == 18883 else pem_b

    entry = ConfigEntry(DOMAIN, data={"mode": MODE_LOCAL}, options={"poll_interval": 0}, unique_id=DOMAIN)
    hass.config_entries.entries[entry.entry_id] = entry

    reloaded: list[str] = []

    async def _listener(_h, e):
        rt_ = getattr(e, "runtime_data", None)
        if rt_ is not None:
            reloaded.append("listener_ran")

    entry._update_listeners.append(_listener)

    prov = sa.make_providers(
        account=acct,
        options=dict(entry.options),
        spec_loader=None,
        probe=lambda *_a: _false(),
        hass=hass,
        entry=entry,
    )
    prov.zeroconf = _TwoHubBrowser()
    prov.tls_fetch = fake_fetch
    assert prov.persist is not None

    stack = await build_stack(
        sa.to_stack_options(entry.options),
        EventBus(),
        prov,
        parts=StackParts(ble_source_factory=lambda a: None),
    )
    centrals = [t for t in stack.transports if t.kind is TransportKind.CENTRAL_MIPS]
    assert len(centrals) == 2

    bundle_a = await centrals[0].cert_provider.get_certs()
    bundle_b = await centrals[1].cert_provider.get_certs()
    assert bundle_a.ca_pem == pem_a
    assert bundle_b.ca_pem == pem_b
    assert bundle_a.ca_pem != bundle_b.ca_pem
    assert fetch_calls == [("127.0.0.1", 18883), ("127.0.0.1", 18884)]

    saved_pins = entry.options.get("central_pins") or {}
    assert saved_pins["hub-a"]["sha256"] == fingerprint(pem_a)
    assert saved_pins["hub-b"]["sha256"] == fingerprint(pem_b)

    # Reload from persisted entry.options: must read back each hub's pin with zero fetches
    async def fail_fetch(*_a):
        raise AssertionError("should not re-fetch when pin is persisted")

    prov2 = sa.make_providers(
        account=acct,
        options=dict(entry.options),
        spec_loader=None,
        probe=lambda *_a: _false(),
        hass=hass,
        entry=entry,
    )
    prov2.zeroconf = _TwoHubBrowser()
    prov2.tls_fetch = fail_fetch

    stack2 = await build_stack(
        sa.to_stack_options(entry.options),
        EventBus(),
        prov2,
        parts=StackParts(ble_source_factory=lambda a: None),
    )
    centrals2 = [t for t in stack2.transports if t.kind is TransportKind.CENTRAL_MIPS]
    assert (await centrals2[0].cert_provider.get_certs()).ca_pem == pem_a
    assert (await centrals2[1].cert_provider.get_certs()).ca_pem == pem_b
async def _false() -> bool:
    return False
async def test_pinning_provider_mismatch_raises_and_retrust_clears():
    from unihome.account_providers import CertPinMismatchError
    from unihome.transports.central_mips import CertsUnavailable

    assert issubclass(CertPinMismatchError, CertsUnavailable)

    pem_1 = _self_signed_pem("hub-one")
    pem_2 = _self_signed_pem("hub-two")
    cert_pem, key_pem = _client_key_and_cert()

    class _Base:
        def central_cert(self):
            from unihome.transports.central_mips import CertBundle

            return CertBundle(ca_pem=b"", cert_pem=cert_pem, key_pem=key_pem, client_id="9000001")

    persisted: list[dict[str, Any]] = []
    hub_a = {"hub_id": "hub-stable-a", "name": "living-hub", "host": "192.0.2.10", "port": 8883}

    prov = PinningCertProvider(
        _Base(),
        hubs=[hub_a],
        fetch=lambda *_a: _return(pem_1),
        persist=lambda _k, v: persisted.append(dict(v)),
    )
    ca1 = await prov.verify_or_pin(hub_a)
    assert ca1 == pem_1
    assert prov.pins["hub-stable-a"]["sha256"] == fingerprint(pem_1)

    # IP change with same stable hub_id still matches the pin and detects cert mismatch
    hub_a_new_ip = {"hub_id": "hub-stable-a", "name": "living-hub", "host": "192.0.2.99", "port": 8883}
    with pytest.raises(CertPinMismatchError) as exc_info:
        await prov.verify_or_pin(hub_a_new_ip, pem=pem_2)
    assert exc_info.value.hub_key == "hub-stable-a"
    assert exc_info.value.expected_sha256 == fingerprint(pem_1)
    assert exc_info.value.actual_sha256 == fingerprint(pem_2)
    # Pin was NOT silently overwritten
    assert prov.pins["hub-stable-a"]["sha256"] == fingerprint(pem_1)

    # Explicit retrust clears the pin so the new cert can be trusted
    prov.retrust("hub-stable-a")
    assert "hub-stable-a" not in prov.pins
    assert persisted[-1] == {}

    ca2 = await prov.verify_or_pin(hub_a_new_ip, pem=pem_2)
    assert ca2 == pem_2
    assert prov.pins["hub-stable-a"]["sha256"] == fingerprint(pem_2)
async def _return(v: Any) -> Any:
    return v
# ------------------------------------------------------------------ Priority #6


async def test_service_authorization_enforces_entity_and_admin_permissions(hass, harness):
    speaker_urn = "urn:miot-spec-v2:device:speaker:0000A015:fake-spk:1"
    speaker_doc = {
        "type": speaker_urn,
        "services": [
            {
                "iid": 2,
                "type": "urn:miot-spec-v2:service:speaker:0000781C:fake-spk:1",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:volume:00000013:fake-spk:1",
                        "format": "uint8",
                        "access": ["read", "write"],
                    }
                ],
            },
            {
                "iid": 3,
                "type": "urn:miot-spec-v2:service:intelligent-speaker:0000789B:fake-spk:1",
                "properties": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:property:text-content:000000FA:fake-spk:1",
                        "format": "string",
                        "access": [],
                    }
                ],
                "actions": [
                    {
                        "iid": 1,
                        "type": "urn:miot-spec-v2:action:play-text:00002841:fake-spk:1",
                        "in": [1],
                    }
                ],
            },
        ],
    }
    speaker_info = DeviceInfo(did="1003", model="fake.speaker.v1", name="Speaker", urn=speaker_urn)
    harness.spec_loader.add(speaker_doc, model="fake.speaker.v1")
    harness.add(
        TransportKind.XIAOMIHUB,
        [light_info(), plug_info(), speaker_info],
        state={("1001", 2, 1): False, ("1002", 2, 1): False, ("1002", 3, 2): 12.5, ("1003", 2, 1): 30},
    )
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    t = harness.transports[TransportKind.XIAOMIHUB]
    rt = entry.runtime_data

    light_eids = [
        e.entity_id
        for d in rt.manager.descs["1001"]
        if (e := rt.manager.objects.get(f"1001_{d.key}")) is not None and e.entity_id
    ]
    assert light_eids

    admin = User("admin", is_admin=True)
    reader_a = User("reader_a", is_admin=False)
    reader_a.permissions = _Perms({eid: {"read"} for eid in light_eids})  # type: ignore[attr-defined]
    ctrl_a = User("ctrl_a", is_admin=False)
    ctrl_a.permissions = _Perms({eid: {"read", "control"} for eid in light_eids})  # type: ignore[attr-defined]
    hass.auth.users["admin"] = admin
    hass.auth.users["reader_a"] = reader_a
    hass.auth.users["ctrl_a"] = ctrl_a

    # Missing user -> Unauthorized before transport
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "get_property",
            {"did": "1001", "siid": 2, "piid": 1},
            context=Context(user_id="ghost"),
            return_response=True,
        )

    # Read-only user can read 1001, cannot control 1001, cannot read 1002
    r = await hass.services.async_call(
        DOMAIN,
        "get_property",
        {"did": "1001", "siid": 2, "piid": 1},
        context=Context(user_id="reader_a"),
        return_response=True,
    )
    assert r["value"] is False
    writes_before = len(t.writes)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "set_property", {"did": "1001", "siid": 2, "piid": 1, "value": True},
            context=Context(user_id="reader_a"),
        )
    assert len(t.writes) == writes_before

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "get_property",
            {"did": "1002", "siid": 2, "piid": 1},
            context=Context(user_id="reader_a"),
            return_response=True,
        )

    # User authorized for A can control A and call A actions, but cannot control B or speaker 1003
    res = await hass.services.async_call(
        DOMAIN, "set_property", {"did": "1001", "siid": 2, "piid": 1, "value": True},
        context=Context(user_id="ctrl_a"), return_response=True,
    )
    assert res["code"] == 0
    res_act = await hass.services.async_call(
        DOMAIN, "call_action", {"did": "1001", "siid": 3, "aiid": 1, "params": []},
        context=Context(user_id="ctrl_a"), return_response=True,
    )
    assert res_act["result"]["code"] == 0

    writes_before = len(t.writes)
    actions_before = len(t.actions)
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "set_property", {"did": "1002", "siid": 2, "piid": 1, "value": True},
            context=Context(user_id="ctrl_a"),
        )
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "intelligent_speaker", {"did": "1003", "text": "hello", "mode": "play"},
            context=Context(user_id="ctrl_a"),
        )
    # Unmapped property/action on 1001 requires admin
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "set_property", {"did": "1001", "siid": 99, "piid": 1, "value": 1},
            context=Context(user_id="ctrl_a"),
        )
    assert len(t.writes) == writes_before
    assert len(t.actions) == actions_before

    # Admin and system automation (user_id=None) succeed on 1002 & 1003
    await hass.services.async_call(
        DOMAIN, "set_property", {"did": "1002", "siid": 2, "piid": 1, "value": True},
        context=Context(user_id="admin"),
    )
    await hass.services.async_call(
        DOMAIN, "intelligent_speaker", {"did": "1003", "text": "hello", "mode": "play"},
        context=Context(user_id=None),
    )
    assert t.state[("1002", 2, 1)] is True
# ------------------------------------------------------------------ Priority #7


async def test_legacy_mode_local_upgrade_quarantines_cloud_session_and_preserves_local_materials(hass, harness):
    cert_pem, key_pem = _client_key_and_cert()
    mem = {
        SNAPSHOT_KEY: {
            "region": "cn",
            "auth_style": "oauth",
            "user_id": "12345",
            "devices": [
                {
                    "did": "w1",
                    "model": "fake.plug.v1",
                    "name": "Plug",
                    "ip": "192.0.2.50",
                    "token": FAKE_TOKEN,
                    "mac": "A4:C1:38:00:00:11",
                    "protocol": "wifi",
                }
            ],
            "scenes": [],
            "bindkeys": {"w1": "00112233445566778899aabbccddeeff"},
            "central": {
                "cn": "mips.1.x.1",
                "cert_pem": cert_pem.decode(),
                "key_pem": key_pem.decode(),
                "ca_pem": "",
                "client_id": "9000001",
            },
        },
        TOKEN_KEY: {"kind": "oauth", "access_token": "legacy-tok"},
    }
    restore_calls: list[tuple[str, Any]] = []

    class _FakeApi:
        style = "oauth"

        async def close(self):
            pass

    def fake_restore(region, _ts, _tok):
        restore_calls.append((region, _tok))
        return _FakeApi()

    harness.add(TransportKind.CLOUD_HTTP, [light_info()])
    harness.add(TransportKind.CLOUD_MQTT, [light_info()])
    harness.install()

    def acc_factory(h, _e):
        return CloudAccountManager(h, store_factory=lambda k: MemStore(mem, k), restore=fake_restore)

    hass.data[DOMAIN]["account_factory"] = acc_factory

    # Legacy v0.1.3 MODE_LOCAL entry: options has NO explicit transports disables -> restores cloud fallback & promotes
    entry = ConfigEntry(
        DOMAIN,
        data={"mode": MODE_LOCAL},
        options={"poll_interval": 0},
        title="UniHome",
        unique_id=DOMAIN,
    )
    assert await hass.config_entries.async_add(entry)
    rt = entry.runtime_data

    assert len(restore_calls) == 1
    assert rt.account.api is not None
    assert rt.account.cloud() is not None
    assert entry.data[CONF_MODE] == MODE_CLOUD
    assert hass.config_entries.reloads == 0
    assert TransportKind.CLOUD_HTTP in harness.transports
    assert TransportKind.CLOUD_MQTT in harness.transports

    # Local materials ARE preserved
    assert rt.account.tokens() == {"w1": FAKE_TOKEN}
    assert rt.account.bindkeys() == {"w1": "00112233445566778899aabbccddeeff"}
    assert rt.account.central_cert() is not None

    await hass.config_entries.async_unload(entry.entry_id)
    harness.transports.clear()
    restore_calls.clear()

    # Explicit local-only mode (both cloud_http and cloud_mqtt disabled) quarantines cloud session
    entry2 = ConfigEntry(
        DOMAIN,
        data={"mode": MODE_LOCAL},
        options={"poll_interval": 0, "transports": {"cloud_http": {"enabled": False}, "cloud_mqtt": {"enabled": False}}},
        title="UniHome",
        unique_id=f"{DOMAIN}_2",
    )
    assert await hass.config_entries.async_add(entry2)
    rt2 = entry2.runtime_data

    assert restore_calls == []
    assert rt2.account.api is None
    assert rt2.account.cloud() is None
    assert entry2.data[CONF_MODE] == MODE_LOCAL
    assert TransportKind.CLOUD_HTTP not in harness.transports
    assert TransportKind.CLOUD_MQTT not in harness.transports
    assert rt2.account.tokens() == {"w1": FAKE_TOKEN}
    assert rt2.account.bindkeys() == {"w1": "00112233445566778899aabbccddeeff"}
    assert rt2.account.central_cert() is not None

    # Later enabling cloud_http activates the cloud session cleanly on reload and promotes mode
    hass.config_entries.async_update_entry(
        entry2,
        options={"poll_interval": 0, "transports": {"cloud_http": {"enabled": True}, "cloud_mqtt": {"enabled": False}}},
    )
    await hass.async_block_till_done()
    assert len(restore_calls) == 1
    assert entry2.data[CONF_MODE] == MODE_CLOUD
    assert entry2.runtime_data.account.api is not None
    assert entry2.runtime_data.account.cloud() is not None
    assert TransportKind.CLOUD_HTTP in harness.transports
# ------------------------------------------------------------------ Batch 2 #3 & #4


async def test_remove_config_entry_device_checks_hub_esphome_and_setup_state(hass, harness):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    # Simulate production Stack where stack has no .devices attribute; rt.hub.devices is authoritative
    if hasattr(rt.stack, "devices"):
        delattr(rt.stack, "devices")
    rt.esphome.set_specs([
        EspHomeNodeSpec(
            node_id="esp-node-1",
            name="esp-node-1",
            friendly_name="ESP Node 1",
            host="192.0.2.80",
            mac="AA:BB:CC:DD:EE:01",
        )
    ])

    assert await integ.async_remove_config_entry_device(
        hass, entry, SimpleNamespace(identifiers={(DOMAIN, "1001")})
    ) is False
    assert await integ.async_remove_config_entry_device(
        hass, entry, SimpleNamespace(identifiers={(DOMAIN, "esphome:esp-node-1")})
    ) is False
    assert await integ.async_remove_config_entry_device(
        hass, entry, SimpleNamespace(identifiers={(DOMAIN, "esphome:AA:BB:CC:DD:EE:01")})
    ) is False
    assert await integ.async_remove_config_entry_device(
        hass, entry, SimpleNamespace(identifiers={(DOMAIN, "stale-9999")})
    ) is True

    # Setup-in-progress guard when runtime_data is None
    pending_entry = ConfigEntry(DOMAIN, data={"mode": MODE_LOCAL}, unique_id="pending")
    pending_entry.state = "setup_in_progress"
    pending_entry.runtime_data = None
    assert await integ.async_remove_config_entry_device(
        hass, pending_entry, SimpleNamespace(identifiers={(DOMAIN, "1001")})
    ) is False

    pending_entry.state = "not_loaded"
    assert await integ.async_remove_config_entry_device(
        hass, pending_entry, SimpleNamespace(identifiers={(DOMAIN, "1001")})
    ) is True
async def test_apply_customizes_rebuilds_deleted_model_and_skips_empty(hass, harness):
    dev_a = DeviceInfo(did="d_a", model="fake.model.a", name="A", urn=light_info().urn)
    dev_b = DeviceInfo(did="d_b", model="fake.model.b", name="B", urn=light_info().urn)
    dev_c = DeviceInfo(did="d_c", model="fake.model.c", name="C", urn=light_info().urn)
    harness.add(TransportKind.XIAOMIHUB, [dev_a, dev_b, dev_c])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data

    rebuilt_dids: list[str] = []
    orig_rebuild = rt._rebuild_entities

    async def spy_rebuild(did: str) -> int:
        rebuilt_dids.append(did)
        return await orig_rebuild(did)

    rt._rebuild_entities = spy_rebuild  # type: ignore[method-assign]
    try:
        set_user_customizes({})
        assert await rt.async_apply_customizes({}) == 0
        assert rebuilt_dids == []

        await rt.async_apply_customizes({"fake.model.a": {"sensor_attributes": ["x"]}, "fake.model.b": {"sensor_attributes": ["y"]}})
        assert sorted(rebuilt_dids) == ["d_a", "d_b"]
        rebuilt_dids.clear()

        # Delete model A while keeping model B: model A MUST also be rebuilt
        await rt.async_apply_customizes({"fake.model.b": {"sensor_attributes": ["y"]}})
        assert sorted(rebuilt_dids) == ["d_a", "d_b"]
        assert "d_c" not in rebuilt_dids
    finally:
        set_user_customizes({})
async def test_unload_entry_keeps_runtime_when_platform_unload_fails(hass, harness, monkeypatch):
    harness.add(TransportKind.XIAOMIHUB, [light_info()])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup()
    rt = entry.runtime_data
    stopped: list[bool] = []
    orig_stop = rt.async_stop

    async def spy_stop():
        stopped.append(True)
        await orig_stop()

    rt.async_stop = spy_stop  # type: ignore[method-assign]

    async def fail_unload(_entry, _platforms):
        return False

    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", fail_unload)
    assert await integ.async_unload_entry(hass, entry) is False
    assert stopped == []
    assert entry.runtime_data is rt
async def test_pinning_provider_legacy_host_key_and_mijia_root_intact():
    from unihome.account_providers import mijia_root_from

    pem_1 = _self_signed_pem("legacy-hub")
    cert_pem, key_pem = _client_key_and_cert()

    class _Base:
        def central_cert(self):
            from unihome.transports.central_mips import CertBundle

            return CertBundle(ca_pem=b"", cert_pem=cert_pem, key_pem=key_pem, client_id="9000001")

    legacy_pins = {"192.0.2.40": {"ca_pem": pem_1.decode("ascii"), "sha256": fingerprint(pem_1)}}
    prov = PinningCertProvider(
        _Base(),
        hubs=[{"name": "hub-legacy", "host": "192.0.2.40", "port": 8883}],
        pins=legacy_pins,
        fetch=lambda *_a: _return(b""),
    )
    bundle = await prov.get_certs()
    assert bundle.ca_pem == pem_1
    assert mijia_root_from(pem_1) == b""
def test_to_stack_options_mode_local_quarantines_cloud_unless_explicitly_enabled():
    opts_auto = sa.to_stack_options({CONF_MODE: MODE_LOCAL, "transports": {"cloud_http": {"enabled": None}}})
    assert opts_auto["transports"]["cloud_http"]["enabled"] is None
    assert "cloud_mqtt" not in opts_auto["transports"]

    opts_explicit = sa.to_stack_options({
        CONF_MODE: MODE_LOCAL,
        "transports": {
            "cloud_http": {"enabled": True},
            "cloud_mqtt": {"enabled": False},
        },
    })
    assert opts_explicit["transports"]["cloud_http"]["enabled"] is True
    assert opts_explicit["transports"]["cloud_mqtt"]["enabled"] is False
@pytest.mark.parametrize("method", ["qr", "oauth"])
async def test_panel_login_promotes_mode_local_disabled_cloud_to_cloud_auto_fallback(hass, harness, ws, method):
    class _PanelLoginMgr:
        methods = ("qr", "oauth")

        def __init__(self, _region, store):
            self._store = store
            self._flows = {"flow-p0": SimpleNamespace(oauth_state="st-p0")}

        async def start(self, m="qr"):
            return SimpleNamespace(
                flow_id="flow-p0",
                method=m,
                url="https://example.invalid/login",
                qr_image_url="https://example.invalid/qr.png" if m == "qr" else "",
                expires_in=300.0,
            )

        async def poll(self, fid):
            await self._store.save({"kind": "oauth", "access_token": "tok-p0"})
            return SimpleNamespace(flow_id=fid, method="qr", state="done", error="")

        async def submit_oauth_code(self, fid, _code, _state):
            await self._store.save({"kind": "oauth", "access_token": "tok-p0"})
            return SimpleNamespace(flow_id=fid, method="oauth", state="done", error="")

        def take_api(self, _fid):
            return SimpleNamespace(style="oauth", close=lambda: None)

        async def close(self):
            pass

    async def _fake_sync(_api, region, **_kw):
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="12345",
            devices=[light_info(token=FAKE_TOKEN)],
            homes=[],
            miio_tokens={"1001": FAKE_TOKEN},
            ble_bindkeys={},
        )

    harness.account_kw = {
        "login_factory": _PanelLoginMgr,
        "sync": _fake_sync,
        "restore": lambda _r, _ts, _t: SimpleNamespace(style="oauth", close=lambda: None),
    }
    harness.add(TransportKind.CLOUD_HTTP, [light_info()])
    harness.add(TransportKind.CLOUD_MQTT, [light_info()])

    entry = await harness.setup(
        mode=MODE_LOCAL,
        options={"transports": {"cloud_http": {"enabled": False}, "cloud_mqtt": {"enabled": False}}},
    )
    assert entry.data[CONF_MODE] == MODE_LOCAL
    assert TransportKind.CLOUD_HTTP not in harness.transports
    assert TransportKind.CLOUD_MQTT not in harness.transports

    _, _, start = await ws("unihome/cloud_login_start", method=method, region="cn")
    assert start["flow_id"] == "flow-p0"

    if method == "qr":
        _, _, done = await ws("unihome/cloud_login_poll", flow_id="flow-p0")
    else:
        _, _, done = await ws(
            "unihome/cloud_oauth_submit",
            flow_id="flow-p0",
            code_or_url="http://homeassistant.local:8123/?code=CODE1&state=st-p0",
        )
    assert done["state"] == "done"
    await hass.async_block_till_done()

    assert entry.data[CONF_MODE] == MODE_CLOUD
    assert entry.options["transports"]["cloud_http"]["enabled"] is None
    assert entry.options["transports"]["cloud_mqtt"]["enabled"] is None
    assert hass.config_entries.reloads == 1
    assert TransportKind.CLOUD_HTTP in harness.transports
    assert TransportKind.CLOUD_MQTT in harness.transports


async def test_panel_login_promotes_mode_local_without_transport_overrides_and_reloads(hass, harness, ws):
    class _QrMgr:
        methods = ("qr",)

        def __init__(self, _region, store):
            self._store = store

        async def start(self, m="qr"):
            return SimpleNamespace(flow_id="flow-qr2", method=m, url="https://example.invalid", qr_image_url="", expires_in=60.0)

        async def poll(self, fid):
            await self._store.save({"kind": "oauth", "access_token": "tok-qr2"})
            return SimpleNamespace(flow_id=fid, method="qr", state="done", error="")

        def take_api(self, _fid):
            return SimpleNamespace(style="oauth", close=lambda: None)

        async def close(self):
            pass

    async def _fake_sync(_api, region, **_kw):
        return AccountSnapshot(region=region, auth_style="oauth", user_id="12345", devices=[light_info()])

    harness.account_kw = {
        "login_factory": _QrMgr,
        "sync": _fake_sync,
        "restore": lambda _r, _ts, _t: SimpleNamespace(style="oauth", close=lambda: None),
    }
    harness.add(TransportKind.CLOUD_HTTP, [light_info()])
    entry = await harness.setup(mode=MODE_LOCAL)
    assert entry.data[CONF_MODE] == MODE_LOCAL
    assert TransportKind.CLOUD_HTTP not in harness.transports

    await ws("unihome/cloud_login_start", method="qr", region="cn")
    _, _, done = await ws("unihome/cloud_login_poll", flow_id="flow-qr2")
    assert done["state"] == "done"
    await hass.async_block_till_done()

    assert entry.data[CONF_MODE] == MODE_CLOUD
    assert hass.config_entries.reloads == 1
    assert TransportKind.CLOUD_HTTP in harness.transports


async def test_cloud_account_quarantine_skips_dedupe_renewal_and_activates_on_qr_login():
    cert_pem, key_pem = _client_key_and_cert()
    mem = {
        SNAPSHOT_KEY: {
            "region": "cn",
            "auth_style": "oauth",
            "user_id": "12345",
            "devices": [{"did": "w1", "model": "fake.plug.v1", "token": FAKE_TOKEN}],
            "bindkeys": {"w1": "00112233445566778899aabbccddeeff"},
            "central": {
                "cn": "mips.1.x.1",
                "cert_pem": cert_pem.decode(),
                "key_pem": key_pem.decode(),
                "ca_pem": "",
                "client_id": "9000001",
            },
        },
        TOKEN_KEY: {"kind": "oauth", "access_token": "tok"},
    }
    xh_entry = SimpleNamespace(
        entry_id="xh-1",
        domain="xiaomi_home",
        disabled_by=None,
        data={"virtual_did": "9000001"},
    )
    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_entries=lambda dom=None: [xh_entry] if dom in (None, "xiaomi_home") else []
        )
    )
    sync_calls: list[str] = []

    class _FakeLoginMgr:
        methods = ("qr",)

        async def start(self, _method):
            return SimpleNamespace(flow_id="f1", url="https://example.invalid", qr_image_url="", expires_in=60)

        async def poll(self, _fid):
            return SimpleNamespace(state="done", method="qr", error="")

        def take_api(self, _fid):
            return SimpleNamespace(style="oauth", close=lambda: None)

    async def fake_sync(_api, region, **_kw):
        sync_calls.append(region)
        return AccountSnapshot(
            region=region,
            auth_style="oauth",
            user_id="12345",
            devices=[DeviceInfo(did="w1", model="fake.plug.v1", token=FAKE_TOKEN)],
            homes=[],
            miio_tokens={},
            ble_bindkeys={},
        )

    acc = CloudAccountManager(
        fake_hass,
        store_factory=lambda k: MemStore(mem, k),
        login_factory=lambda _r, _ts: _FakeLoginMgr(),
        sync=fake_sync,
        restore=lambda _r, _ts, _t: SimpleNamespace(style="oauth"),
        client_id="9000001",
    )
    await acc.async_load(auto_import=False, allow_session=False)
    assert acc.api is None
    assert acc.cloud() is None
    assert acc.central_cert() is not None  # preserved even with colliding xiaomi_home entry
    acc.start_cert_renewal()
    assert acc._renewer is None
    assert sync_calls == []

    # Completing QR login activates cloud session cleanly
    start_res = await acc.async_login_start("cn", "qr")
    poll_res = await acc.async_login_poll(start_res["flow_id"])
    assert poll_res["state"] == "done"
    assert acc.api is not None
    assert acc.cloud() is not None
    assert acc.logged_in is True
    await acc.async_close()
