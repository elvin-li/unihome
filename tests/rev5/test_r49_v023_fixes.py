"""Regression tests for UniHome v0.2.3: bath-heater startup state & Haier/Casarte model fidelity."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.climate import UniHomeClimate
from custom_components.unihome.core.supervisor import Supervisor
from custom_components.unihome.ecosystems.haier_cloud import HaierAccountManager
from tests.ha.conftest import harness, hass, spec_loader, ws  # noqa: E402, F401
from unihome.core.bus import EventBus
from unihome.core.entities import EntityDesc, Platform, PropRef
from unihome.core.spec import parse_spec
from unihome.core.types import DeviceInfo, PropKey, PropValue, TransportKind
from unihome.core.values import safe_bool
from unihome.platforms.haier.cloud import HaierCloudWsSession, HaierCredentials
from unihome.platforms.haier.profiles import HAIER_PROFILES, profile_for
from unihome.platforms.haier.transport import HaierLanConfig, HaierLanTransport
from unihome.transports.cloud.api import CloudApi


class _ScriptedCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((path, payload))
        return await self._handler(path, payload)

    async def device_list(self) -> list[DeviceInfo]:
        return []


def test_bath_heater_climate_unknown_when_no_on_and_mode_none() -> None:
    """yeelink.bhf_light.v13 ptc-bath-heater without `on` must not fabricate active HVACMode when mode=None."""
    from homeassistant.components.climate import HVACMode

    spec = parse_spec(
        {
            "type": "urn:miot-spec-v2:device:bath-heater:0000A028:yeelink-v13:1",
            "description": "Bath Heater",
            "services": [
                {
                    "iid": 3,
                    "type": "urn:miot-spec-v2:service:ptc-bath-heater:0000783B:yeelink-v13:1",
                    "description": "PTC Bath Heater",
                    "properties": [
                        {
                            "iid": 1,
                            "type": "urn:miot-spec-v2:property:mode:00000008:yeelink-v13:1",
                            "description": "Mode",
                            "format": "uint8",
                            "access": ["read", "write", "notify"],
                            "value-list": [
                                {"value": 0, "description": "Idle"},
                                {"value": 1, "description": "Heat"},
                                {"value": 2, "description": "Cool"},
                                {"value": 3, "description": "Dry"},
                            ],
                        }
                    ],
                }
            ],
        }
    )
    mode_prop = spec.service(3).properties[1]
    assert mode_prop is not None
    desc = EntityDesc(
        platform=Platform.CLIMATE,
        key="climate_3",
        name="PTC Bath Heater",
        siid=3,
        primary=True,
        props={"mode": PropRef(3, 1)},
    )

    bus = EventBus()
    state: dict[tuple[int, int], Any] = {}
    hub = SimpleNamespace(
        cached=lambda did, s, p: state.get((s, p)),
        spec_for=lambda did: spec,
        online=lambda did: True,
        write=None,
        call=None,
    )
    rt = SimpleNamespace(
        hub=hub,
        bus=bus,
        entry=SimpleNamespace(entry_id="e1", options={}),
        value=lambda did, s, p: state.get((s, p)),
        value_list=lambda did, s, p: [
            (item.value, item.description) for item in spec.service(s).properties[p].value_list
        ],
        subscribe_entity=lambda did, cb: (lambda: None),
        device_info=lambda info: {"identifiers": {("unihome", info.did)}},
        excluded=set(),
    )
    info = DeviceInfo(did="bhf1", model="yeelink.bhf_light.v13", name="Bath Heater")
    ent = UniHomeClimate(rt, info, desc, True)

    assert ent.hvac_mode is None
    state[(3, 1)] = 0
    assert ent.hvac_mode == HVACMode.OFF
    state[(3, 1)] = 1
    assert ent.hvac_mode == HVACMode.HEAT
    assert safe_bool("unknown_mode") is None


@pytest.mark.asyncio
async def test_cloud_prop_get_keeps_ok_datasource1_and_retries_errors_with_datasource2() -> None:
    """OK results from datasource=1 are preserved even with old updateTime; only errors/misses retry datasource=2."""
    now = time.time()
    seen_ds: list[int] = []

    async def handle(_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        ds = int(payload["datasource"])
        seen_ds.append(ds)
        if ds == 1:
            return {
                "code": 0,
                "result": [
                    {"did": "2001", "siid": 2, "piid": 1, "code": 0, "value": False, "updateTime": now - 3600},
                    {"did": "2001", "siid": 2, "piid": 2, "code": -4001, "value": None, "updateTime": now - 5},
                    {"did": "blt.3.abc", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now - 7200},
                    {"did": "lumi.158d0001", "siid": 2, "piid": 1, "code": 0, "value": True, "updateTime": now - 7200},
                ],
            }
        assert ds == 2
        assert payload["params"] == [{"did": "2001", "siid": 2, "piid": 2}]
        return {
            "code": 0,
            "result": [{"did": "2001", "siid": 2, "piid": 2, "code": 0, "value": True, "updateTime": now}],
        }

    api = _ScriptedCloudApi(handle)
    res = await api.prop_get(
        [
            PropKey("2001", 2, 1),
            PropKey("2001", 2, 2),
            PropKey("blt.3.abc", 2, 1),
            PropKey("lumi.158d0001", 2, 1),
        ],
        TransportKind.CLOUD_HTTP,
    )
    assert seen_ds == [1, 2]
    assert [(p.key.did, p.key.piid, p.value) for p in res] == [
        ("2001", 1, False),
        ("2001", 2, True),
        ("blt.3.abc", 1, True),
        ("lumi.158d0001", 1, True),
    ]


@pytest.mark.asyncio
async def test_supervisor_local_path_back_overrides_cloud_bootstrap_immediately(hass) -> None:
    """When miio_lan comes up after a cloud_http bootstrap read, cloud-only devices re-read at once."""
    re_read: list[str] = []

    async def _refresh(did: str) -> list[PropValue]:
        re_read.append(did)
        return []

    pk_lan_only_from_cloud = PropKey("bhf1", 3, 1)
    pk_already_local = PropKey("sw1", 2, 1)
    hub = SimpleNamespace(
        devices={"bhf1": SimpleNamespace(did="bhf1", online=True), "sw1": SimpleNamespace(did="sw1", online=True)},
        device=lambda did: SimpleNamespace(did=did, online=True),
        spec_for=lambda did: object(),
        sources=lambda did: [TransportKind.CLOUD_HTTP, TransportKind.MIIO_LAN],
        _state={
            pk_lan_only_from_cloud: PropValue(pk_lan_only_from_cloud, True, code=0, source=TransportKind.CLOUD_HTTP),
            pk_already_local: PropValue(pk_already_local, False, code=0, source=TransportKind.MIIO_LAN),
        },
        refresh=_refresh,
    )
    rt = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(entry_id="e1"),
        hub=hub,
        excluded=set(),
        _spawn=lambda coro: asyncio.create_task(coro),
        _notify=lambda *a: None,
        _router_transports=lambda: [],
    )
    sup = Supervisor(rt, "unihome")
    sup.reads.mark_read("bhf1")
    sup.reads.last_read["bhf1"] = sup.clock()
    sup.reads.mark_read("sw1")
    sup.reads.last_read["sw1"] = sup.clock()

    t_lan = SimpleNamespace(kind=TransportKind.MIIO_LAN, can_reach=lambda did: True)
    sup.on_path_back(t_lan, boot=True)
    await asyncio.sleep(0.75)

    assert "bhf1" in re_read
    assert "sw1" not in re_read


@pytest.mark.asyncio
async def test_casarte_c1_hd10lz6clu1_washer_fallback_upgrade_and_persistence(hass) -> None:
    """Casarte C1 HD10LZ6CLU1 resolves as washer immediately and persists digitalModel across restarts."""
    model = "C1 HD10LZ6CLU1"
    HAIER_PROFILES.pop(model, None)

    fb = profile_for(model)
    assert fb.category == "washer"
    assert ":washer:" in fb.urn
    assert ":water-heater:" not in fb.urn
    assert model not in HAIER_PROFILES

    bus = EventBus()
    persisted: list[tuple[str, Any]] = []
    tr = HaierLanTransport(
        bus,
        [HaierLanConfig(host="192.0.2.99", mac="AA11BB22CC33", model=model, name="卡萨帝洗烘")],
        persist=lambda k, v: persisted.append((k, v)),
    )
    did = "haier:AA11BB22CC33"
    assert ":washer:" in tr._devs[did].info.urn

    raw_dm = [
        {"name": "onOffStatus", "desc": "开关", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "true"}, {"data": "false"}]}},
        {"name": "washProg", "desc": "程序", "readable": True, "writable": True, "valueRange": {"type": "LIST", "dataList": [{"data": "1", "desc": "混合洗"}, {"data": "2", "desc": "羊毛"}]}},
        {"name": "spinSpeed", "desc": "转速", "readable": True, "writable": False, "valueRange": {"type": "STEP", "dataStep": {"minValue": 0, "maxValue": 1400, "step": 200, "dataType": "int"}}},
    ]
    tr._on_cloud_schema("AA11BB22CC33", raw_dm)
    assert model in HAIER_PROFILES
    assert any(k == "haier_digital_model" and v.get("model") == model for k, v in persisted)

    entry = SimpleNamespace(entry_id="haier_dm_test", options={}, data={})
    mgr = HaierAccountManager(hass, entry)
    await mgr.async_save_digital_model(model, "卡萨帝洗烘", raw_dm)
    HAIER_PROFILES.pop(model, None)
    assert await mgr.async_preload_profiles() >= 1
    assert model in HAIER_PROFILES
    assert profile_for(model).category == "washer"

    # Also verify HaierCloudWsSession fetches digitalModel via HTTP even when WSS gateway fails.
    calls: list[str] = []

    class _FakeClient:
        async def ensure_access_token(self, creds: HaierCredentials):
            return "tok", creds, False

        async def fetch_digital_model(self, _creds: HaierCredentials, _did: str):
            calls.append("fetch_digital_model")
            return raw_dm

        async def fetch_wss_gateway(self, _creds: HaierCredentials):
            calls.append("fetch_wss_gateway")
            raise RuntimeError("ws blocked")

    ws_sess = HaierCloudWsSession(
        lambda: asyncio.sleep(0, result=(_FakeClient(), HaierCredentials(access_token="tok", client_id="c1"))),
        ["AA11BB22CC33"],
    )
    schemas: list[str] = []
    ws_sess._on_schema = lambda d, _a: schemas.append(d)
    with pytest.raises(RuntimeError, match="ws blocked"):
        await ws_sess._connect_once()
    assert calls == ["fetch_wss_gateway", "fetch_digital_model"]
    assert schemas == ["AA11BB22CC33"]
    HAIER_PROFILES.pop(model, None)
