"""Tests for par1 item 1: Mi Home cloud scenes (list, sync, HA scene entities, run)."""
from __future__ import annotations

from typing import Any

import pytest

from custom_components.unihome.scene import UniHomeScene
from unihome.core.types import DeviceInfo, TransportKind
from unihome.transports.cloud import AuthError, CloudApi, CloudError, sync_account


class _MemStore:
    def __init__(self, initial: Any = None) -> None:
        self.val = initial

    async def async_load(self) -> Any:
        return self.val

    async def async_save(self, val: Any) -> None:
        self.val = val


class _FakeSceneCloudApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, *, scenes_by_home: dict[str, list[dict[str, Any]]] | None = None,
                 fail_list: Exception | None = None, fail_run: Exception | None = None) -> None:
        self.scenes_by_home = scenes_by_home or {}
        self.fail_list = fail_list
        self.fail_run = fail_run
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        self.calls.append((path, dict(payload)))
        if path == self.path_homes:
            return {"code": 0, "result": {"homelist": [
                {"id": "h1", "name": "Home", "uid": "123456", "roomlist": [], "dids": []},
                {"id": "h2", "name": "Office", "uid": "123456", "roomlist": [], "dids": []},
            ]}}
        if path == self.path_scenes_list:
            if self.fail_list is not None:
                raise self.fail_list
            hid = str(payload.get("home_id") or "")
            return {"code": 0, "result": {"scene_info_list": self.scenes_by_home.get(hid, [])}}
        if path == self.path_scene_run:
            if self.fail_run is not None:
                raise self.fail_run
            return {"code": 0, "result": {"ok": True, "scene_id": payload.get("scene_id")}}
        return {"code": 0, "result": {}}

    async def device_list(self) -> list[DeviceInfo]:
        return []


@pytest.mark.asyncio
async def test_sync_account_lists_dedupes_and_filters_scenes():
    api = _FakeSceneCloudApi(scenes_by_home={
        "h1": [
            {"scene_id": "101", "name": "Movie night", "home_id": "h1", "icon": "mdi:movie"},
            {"scene_id": "102", "name": "Auto light", "home_id": "h1", "scene_type": "automation"},
            {"scene_id": "103", "name": "Disabled manual", "home_id": "h1", "is_manual": False},
        ],
        "h2": [
            {"scene_id": "101", "name": "Movie night dup", "home_id": "h2"},
            {"us_id": "202", "name": "Leave office"},
        ],
    })
    snap = await sync_account(api, region="cn", want_central_cert=False)
    assert [(s.id, s.name, s.home_id) for s in snap.scenes] == [
        ("101", "Movie night", "h1"),
        ("202", "Leave office", "h2"),
    ]
    assert snap.warnings == []

    # Running a scene posts scene_id, trigger_key and home_id
    res = await api.run_scene("101", home_id="h1")
    assert res["ok"] is True
    assert any(p == api.path_scene_run and body["scene_id"] == "101" and body["home_id"] == "h1"
               for p, body in api.calls)


@pytest.mark.asyncio
async def test_sync_account_scene_failure_is_non_fatal_warning():
    api = _FakeSceneCloudApi(fail_list=CloudError("scenes down"))
    snap = await sync_account(api, region="cn", want_central_cert=False)
    assert snap.scenes == []
    assert any("scenes:" in w for w in snap.warnings)


@pytest.mark.asyncio
async def test_ha_scene_entities_setup_activate_and_refresh(hass, harness):
    from custom_components.unihome.core.cloud import SNAPSHOT_KEY, TOKEN_KEY, snapshot_to_dict

    api = _FakeSceneCloudApi(scenes_by_home={
        "h1": [{"scene_id": "s1", "name": "Good morning", "home_id": "h1"}],
        "h2": [{"scene_id": "s2", "name": "Good night", "home_id": "h2"}],
    })
    snap = await sync_account(api, region="cn", want_central_cert=False)

    harness.store_mem[SNAPSHOT_KEY] = snapshot_to_dict(snap)
    harness.store_mem[TOKEN_KEY] = {"kind": "oauth", "access_token": "tok"}
    harness.account_kw = {
        "restore": lambda _region, _ts: api,
        "sync": lambda _api, region: sync_account(api, region=region, want_central_cert=False),
    }
    harness.add(TransportKind.XIAOMIHUB, [])
    harness.probe_open.add(("127.0.0.1", 1883))
    entry = await harness.setup(mode="cloud")
    rt = entry.runtime_data
    acc = harness.account
    assert acc.summary()["scenes"] == 2

    assert set(rt._scene_entities) == {"s1", "s2"}
    s1: UniHomeScene = rt._scene_entities["s1"]
    assert s1.name == "Good morning"
    assert s1.available is True
    await s1.async_activate()
    assert any(p == api.path_scene_run and body["scene_id"] == "s1" for p, body in api.calls)

    # Renewing cloud account updates scene list dynamically (s2 removed, s3 added)
    api.scenes_by_home = {
        "h1": [{"scene_id": "s1", "name": "Good morning!", "home_id": "h1"}],
        "h2": [{"scene_id": "s3", "name": "Away", "home_id": "h2"}],
    }
    await acc.async_renew()
    await rt.async_sync_scenes()
    assert set(rt._scene_entities) == {"s1", "s3"}
    assert rt._scene_entities["s1"].name == "Good morning!"

    # Auth error during run flags account auth_failed and raises HomeAssistantError
    from homeassistant.exceptions import HomeAssistantError

    api.fail_run = AuthError("expired")
    with pytest.raises(HomeAssistantError):
        await rt._scene_entities["s1"].async_activate()
    assert acc.auth_failed is True
