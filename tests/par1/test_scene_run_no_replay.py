"""run_scene must not replay RunScene when the first attempt may already have executed."""
from __future__ import annotations

from typing import Any

import pytest

from unihome.core.types import DeviceInfo
from unihome.transports.cloud import CloudApi, CloudError


class _ScriptedSceneApi(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        self.calls.append((path, dict(payload)))
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r

    async def device_list(self) -> list[DeviceInfo]:
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("err", [
    CloudError("/v2/scene/run: timeout"),
    CloudError("/v2/scene/run: ClientConnectorError"),
    CloudError("/v2/scene/run: bad gateway", status=502),
])
async def test_run_scene_uncertain_first_error_is_not_replayed(err):
    api = _ScriptedSceneApi([err, {"code": 0, "result": True}, {"code": 0, "result": True}])
    with pytest.raises(CloudError) as ei:
        await api.run_scene("101", home_id="h1")
    assert ei.value is err
    assert len(api.calls) == 1


@pytest.mark.asyncio
async def test_run_scene_unsupported_variant_falls_back():
    api = _ScriptedSceneApi([
        {"code": -1, "message": "int64 scene_id required"},
        {"code": 0, "result": {"ok": True}},
    ])
    assert await api.run_scene("101", home_id="h1") == {"ok": True}
    assert len(api.calls) == 2
    assert api.calls[1][1]["scene_id"] == 101


@pytest.mark.asyncio
async def test_run_scene_uncertain_fallback_error_stops_chain():
    timeout = CloudError("/v2/scene/run: timeout")
    api = _ScriptedSceneApi([
        {"code": -1, "message": "int64 scene_id required"},
        timeout,
        {"code": 0, "result": {"started": True}},
    ])
    with pytest.raises(CloudError) as ei:
        await api.run_scene("101", home_id="h1")
    assert ei.value is timeout
    assert len(api.calls) == 2


@pytest.mark.asyncio
async def test_run_scene_definite_fallback_errors_try_next_variant():
    api = _ScriptedSceneApi([
        {"code": -1, "message": "int64 scene_id required"},
        {"code": -2, "message": "legacy scene"},
        {"code": 0, "result": {"started": True}},
    ])
    assert await api.run_scene("101", home_id="h1") == {"started": True}
    assert len(api.calls) == 3
