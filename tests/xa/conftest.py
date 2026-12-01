"""Lane xa (R4) harness: the tests/ha offline harness plus transports that talk to a cloud API."""
from __future__ import annotations

from typing import Any

import pytest

from tests.ha.conftest import (  # noqa: F401  (fixtures re-exported for this folder)
    DOMAIN,
    FakeTransport,
    Harness,
    hass,
    spec_loader,
    ws,
)
from unihome.core import bus as topics
from unihome.core.types import DeviceInfo, PropValue, TransportKind
from unihome.stack import FactoryUnavailable
from unihome.transports.cloud import AuthError


class FakeSessionApi:
    """Cloud API session; ``dead`` makes every call fail the way an expired login does."""

    style = "legacy"

    def __init__(self, name: str = "old", dead: bool = False) -> None:
        self.name, self.dead = name, dead
        self.calls: list[str] = []
        self.closed = False

    async def _call(self, path: str, payload: dict) -> Any:
        self.calls.append(path)
        if self.dead:
            raise AuthError(f"{path}: session rejected after re-login", status=401)
        return {"result": [{"did": p["did"], "siid": p["siid"], "piid": p["piid"], "code": 0, "value": 7}
                           for p in payload.get("params", [])]}

    async def close(self) -> None:
        self.closed = True


class ApiCloudTransport(FakeTransport):
    """CLOUD_HTTP fake that really goes through the session API the stack handed it."""

    def __init__(self, bus, kind, devices=(), *, session=None, **kw) -> None:
        super().__init__(bus, kind, devices, push=False, **kw)
        self.api = session["api"]

    async def list_devices(self):
        await self.api._call("/home/device_list", {})
        self.bus.publish(topics.DEVICES, (self.kind, list(self.devices.values())))
        return list(self.devices.values())

    async def get_props(self, keys):
        keys = list(keys)
        try:
            res = await self.api._call("/miotspec/prop/get", {"params": [
                {"did": k.did, "siid": k.siid, "piid": k.piid} for k in keys]})
        except Exception:
            self.health.connected = False
            raise
        self.health.connected = True
        return [PropValue(k, r["value"], source=self.kind) for k, r in zip(keys, res["result"])]


class XaHarness(Harness):
    """``custom[kind] = callable(ctx, spec) -> transport`` overrides the plain fake for that kind."""

    def __init__(self, hass, spec_loader) -> None:
        super().__init__(hass, spec_loader)
        self.custom: dict[TransportKind, Any] = {}
        self.built: dict[TransportKind, list[Any]] = {}

    def _factory(self, kind):
        plain = super()._factory(kind)

        def make(ctx):
            spec = self.specs.get(kind)
            if spec is None:
                raise FactoryUnavailable(f"{kind.value} is not faked in this test")
            if kind in self.custom:
                t = self.custom[kind](ctx, spec)
                self.transports[kind] = t
            else:
                t = plain(ctx)
            self.built.setdefault(kind, []).append(t)
            return t
        return make


@pytest.fixture
def harness(hass, spec_loader):
    return XaHarness(hass, spec_loader)


def cloud_plug(**kw) -> DeviceInfo:
    base = dict(did="2001", model="fake.plug.v1", name="Cloud Plug",
                urn="urn:miot-spec-v2:device:outlet:0000A002:fake-plug1:2", protocol="wifi")
    base.update(kw)
    return DeviceInfo(**base)


def stored_account(devices: list[dict], region: str = "cn") -> dict:
    return {"region": region, "auth_style": "legacy", "user_id": "4242", "devices": devices,
            "bindkeys": {}, "central": None, "warnings": [], "fetched_at": 1.0}


class CountingTransport(FakeTransport):
    """Plain fake that counts reads per device."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.reads: dict[str, int] = {}

    async def get_props(self, keys):
        keys = list(keys)
        for did in {k.did for k in keys}:
            self.reads[did] = self.reads.get(did, 0) + 1
        return await super().get_props(keys)


def counting(ctx, spec, kind):
    return CountingTransport(ctx.bus, kind, spec["devices"], push=spec.get("push", True),
                             state=spec.get("state"))


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t
