"""_call_with_refresh: refresh + resend only on an auth rejection, never on a server error."""
from __future__ import annotations

from typing import Any

import pytest

from unihome.core.types import DeviceInfo
from unihome.transports.cloud import AuthError, CloudApi, CloudError


class _Api(CloudApi):
    style = "oauth"
    path_prop_get = "/v2/miotspec/prop/get"
    path_prop_set = "/v2/miotspec/prop/set"
    path_action = "/v2/miotspec/action"

    def __init__(self, statuses: list[int]) -> None:
        self.statuses = list(statuses)
        self.posts: list[str] = []
        self.refreshes = 0

    async def _call(self, path: str, payload: dict[str, Any]) -> Any:
        async def _tok() -> str:
            return "old"

        async def _refresh(tok: str) -> str:
            self.refreshes += 1
            return "new"

        async def _post(tok: str) -> tuple[int, Any]:
            self.posts.append(tok)
            st = self.statuses.pop(0)
            return st, ({"code": 0, "result": {"ok": True}} if st == 200 else None)

        return await self._call_with_refresh(path, _post, _tok, _refresh, rejected_msg="token rejected")

    async def device_list(self) -> list[DeviceInfo]:
        return []


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_server_error_is_not_refreshed_or_resent(status):
    api = _Api([status, 200])
    with pytest.raises(CloudError) as ei:
        await api._call("/v2/scene/run", {})
    assert not isinstance(ei.value, AuthError)
    assert ei.value.status == status
    assert api.posts == ["old"]
    assert api.refreshes == 0


@pytest.mark.parametrize("status", [401, 403, 426])
async def test_auth_rejection_refreshes_and_resends_once(status):
    api = _Api([status, 200])
    assert await api._call("/v2/scene/run", {}) == {"code": 0, "result": {"ok": True}}
    assert api.posts == ["old", "new"]
    assert api.refreshes == 1


async def test_auth_rejection_twice_is_auth_error():
    api = _Api([401, 401])
    with pytest.raises(AuthError) as ei:
        await api._call("/x", {})
    assert ei.value.status == 401
    assert api.posts == ["old", "new"]


async def test_server_error_after_refresh_is_not_auth_error():
    api = _Api([401, 503])
    with pytest.raises(CloudError) as ei:
        await api._call("/x", {})
    assert not isinstance(ei.value, AuthError)
    assert ei.value.status == 503
    assert len(api.posts) == 2


async def test_server_error_does_not_report_auth_error_through_account():
    from custom_components.unihome.core.cloud import is_auth_error

    api = _Api([502])
    with pytest.raises(CloudError) as ei:
        await api._call("/x", {})
    assert not is_auth_error(ei.value)
