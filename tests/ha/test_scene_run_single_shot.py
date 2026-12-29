"""CloudAccountManager.async_run_scene: one click must not trigger the scene more than once."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.unihome.core.cloud import CloudAccountManager, LoginError
from unihome.transports.base import AmbiguousTransportError, NotSupported, TransportError
from unihome.transports.cloud import AuthError, CloudError


class _Mem:
    def __init__(self, k: str) -> None:
        self.k = k

    async def async_load(self):
        return None

    async def async_save(self, v):
        return None


class _Cloud:
    style = "oauth"

    def __init__(self, err: BaseException | None = None) -> None:
        self.err = err
        self.calls: list[str] = []

    async def run_scene(self, sid: str, *, home_id: str = "") -> dict:
        self.calls.append(sid)
        if self.err is not None:
            raise self.err
        return {"ok": "cloud"}


class _Sibling:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.closed = False

    async def run_scene(self, sid: str, *, home_id: str = "") -> dict:
        self.calls.append(sid)
        return {"ok": "sibling"}

    async def close(self) -> None:
        self.closed = True


class _Central:
    kind = "central_mips"
    health = SimpleNamespace(connected=True)

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def run_scene(self, sid: str) -> dict:
        self.calls.append(sid)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _acc(cloud: _Cloud, sib: _Sibling) -> CloudAccountManager:
    acc = CloudAccountManager(None, store_factory=_Mem)
    acc.data = {"user_id": "1001", "region": "cn"}
    acc.api = cloud

    async def _open():
        return sib

    acc._open_sibling_legacy_api = _open  # type: ignore[method-assign]
    return acc


@pytest.mark.parametrize("err", [
    CloudError("/v2/scene/run: timeout"),
    CloudError("/v2/scene/run: ClientConnectorError"),
    CloudError("/v2/scene/run: HTTP 502", status=502),
    TimeoutError(),
    RuntimeError("boom"),
])
async def test_uncertain_cloud_error_does_not_run_sibling(err):
    cloud, sib = _Cloud(err), _Sibling()
    acc = _acc(cloud, sib)
    with pytest.raises(LoginError):
        await acc.async_run_scene("555", home_id="h1")
    assert cloud.calls == ["555"]
    assert sib.calls == []


@pytest.mark.parametrize("err", [
    CloudError("RunScene: HTTP 403", status=403),
    CloudError("RunScene: HTTP 404", status=404),
    CloudError("run_scene: cloud code -2 legacy scene", code=-2),
])
async def test_definite_cloud_rejection_still_falls_back_to_sibling(err):
    cloud, sib = _Cloud(err), _Sibling()
    acc = _acc(cloud, sib)
    assert await acc.async_run_scene("555", home_id="h1") == {"ok": "sibling"}
    assert cloud.calls == ["555"] and sib.calls == ["555"] and sib.closed


async def test_auth_error_does_not_run_sibling():
    cloud, sib = _Cloud(AuthError("x: token rejected", status=401)), _Sibling()
    acc = _acc(cloud, sib)
    reported: list[BaseException] = []
    acc.report_auth_error = reported.append  # type: ignore[method-assign]
    with pytest.raises(LoginError):
        await acc.async_run_scene("555", home_id="h1")
    assert sib.calls == [] and len(reported) == 1


@pytest.mark.parametrize("err", [
    AmbiguousTransportError("scene/run timed out"),
    TimeoutError(),
    RuntimeError("boom"),
])
async def test_uncertain_local_error_does_not_go_to_cloud(err):
    cloud, sib = _Cloud(), _Sibling()
    acc = _acc(cloud, sib)
    hub = _Central(err)
    rt = SimpleNamespace(stack=SimpleNamespace(transports=[hub]))
    with pytest.raises(LoginError):
        await acc.async_run_scene("555", home_id="h1", rt=rt)
    assert hub.calls == ["555"]
    assert cloud.calls == [] and sib.calls == []


@pytest.mark.parametrize("outcome", [
    TransportError("central_mips not connected"),
    TransportError("scene/run timed out"),  # never published
    NotSupported("scene not on this hub"),
    {"code": -704042011, "message": "scene not found"},
])
async def test_definite_local_failure_falls_back_to_cloud(outcome):
    cloud, sib = _Cloud(), _Sibling()
    acc = _acc(cloud, sib)
    hub = _Central(outcome)
    rt = SimpleNamespace(stack=SimpleNamespace(transports=[hub]))
    assert await acc.async_run_scene("555", home_id="h1", rt=rt) == {"ok": "cloud"}
    assert hub.calls == ["555"] and cloud.calls == ["555"] and sib.calls == []


async def test_local_success_runs_once():
    cloud, sib = _Cloud(), _Sibling()
    acc = _acc(cloud, sib)
    hub = _Central({"code": 0})
    rt = SimpleNamespace(stack=SimpleNamespace(transports=[hub]))
    assert await acc.async_run_scene("555", home_id="h1", rt=rt) == {"code": 0}
    assert hub.calls == ["555"] and cloud.calls == []
