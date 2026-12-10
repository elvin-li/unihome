"""Aqara cloud fallback: interface only in this release.

:class:`AqaraCloudApi` is the contract a real client (Aqara open API, OAuth) will
implement later. Until one is injected, :class:`UnconfiguredAqaraCloud` makes every
call raise :class:`~unihome.transports.base.NotSupported`, so the router skips the
cloud path silently. :class:`AqaraCloudTransport` is complete against the interface
and is tested with a fake API.

Resource ids are the cloud's attribute ids (e.g. ``"4.1.85"``); each device maps
them to MIoT ``(siid, piid)`` via ``res_maps[model]``. Unmapped resources are skipped.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from unihome.core.bus import DEVICES, DevicesEvent, EventBus
from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import NotSupported, Transport, TransportError

CLOUD_KIND = TransportKind.CLOUD_HTTP

ResMap = Mapping[str, tuple[int, int]]


@runtime_checkable
class AqaraCloudApi(Protocol):
    async def list_devices(self) -> list[dict[str, Any]]:
        """``[{"did", "model", "name", "parent_did"?, "online"?}]``."""

    async def read(self, did: str, resource_ids: Sequence[str]) -> dict[str, Any]:
        """``{resource_id: value}`` for what the cloud returned."""

    async def write(self, did: str, values: Mapping[str, Any]) -> dict[str, int]:
        """``{resource_id: code}``; 0 = ok."""


class UnconfiguredAqaraCloud:
    """Placeholder until a real Aqara cloud client exists."""

    __slots__ = ()

    async def list_devices(self) -> list[dict[str, Any]]:
        raise NotSupported("aqara cloud not configured")

    async def read(self, did: str, resource_ids: Sequence[str]) -> dict[str, Any]:
        raise NotSupported("aqara cloud not configured")

    async def write(self, did: str, values: Mapping[str, Any]) -> dict[str, int]:
        raise NotSupported("aqara cloud not configured")


class AqaraCloudTransport(Transport):
    kind = CLOUD_KIND

    def __init__(self, bus: EventBus, api: AqaraCloudApi | None = None,
                 res_maps: Mapping[str, ResMap] | None = None) -> None:
        super().__init__(bus)
        self.api: AqaraCloudApi = api or UnconfiguredAqaraCloud()
        self.res_maps = {k: dict(v) for k, v in (res_maps or {}).items()}
        self.devices: dict[str, DeviceInfo] = {}

    @property
    def configured(self) -> bool:
        return not isinstance(self.api, UnconfiguredAqaraCloud)

    async def start(self) -> None:
        if not self.configured:
            self.health.state = "waiting_login"
            return
        await self.refresh()
        self.health.connected = True
        self.health.state = "connected"

    async def stop(self) -> None:
        self.health.connected = False
        self.health.state = "idle"

    async def refresh(self) -> list[DeviceInfo]:
        try:
            rows = await self.api.list_devices()
        except NotSupported:
            raise
        except Exception as exc:
            self._record_error(exc)
            raise TransportError("aqara cloud list_devices failed") from exc
        self.devices = {}
        for r in rows:
            did = str(r.get("did") or "")
            if not did:
                continue
            self.devices[did] = DeviceInfo(did=did, model=str(r.get("model") or ""),
                                           name=str(r.get("name") or ""),
                                           parent_did=r.get("parent_did"),
                                           online=r.get("online"), extra={"aqara_cloud": True})
        self.bus.publish(DEVICES, DevicesEvent(self.kind, list(self.devices.values()), origin=self))
        return list(self.devices.values())

    async def list_devices(self) -> list[DeviceInfo]:
        return list(self.devices.values())

    def can_reach(self, did: str) -> bool:
        return self.configured and did in self.devices

    def _map(self, did: str) -> ResMap:
        dev = self.devices.get(did)
        return self.res_maps.get(dev.model, {}) if dev else {}

    async def get_props(self, keys: Iterable[PropKey]) -> list[PropValue]:
        keys = list(keys)
        if not self.configured:
            raise NotSupported("aqara cloud not configured")
        got: dict[PropKey, PropValue] = {}
        by_did: dict[str, list[PropKey]] = {}
        for k in keys:
            by_did.setdefault(k.did, []).append(k)
        for did, ks in by_did.items():
            rmap = self._map(did)
            rev = {v: r for r, v in rmap.items()}
            rids = [rev[(k.siid, k.piid)] for k in ks if (k.siid, k.piid) in rev]
            if not rids:
                continue
            try:
                vals = await self.api.read(did, rids)
            except NotSupported:
                raise
            except Exception as exc:
                self._record_error(exc)
                raise TransportError("aqara cloud read failed") from exc
            for rid, val in vals.items():
                pos = rmap.get(rid)
                if pos is None:
                    continue
                k = PropKey(did, *pos)
                got[k] = PropValue(key=k, value=val, source=self.kind)
        return [got.get(k) or PropValue(key=k, value=None, code=-1, source=self.kind) for k in keys]

    async def set_props(self, values: Iterable[PropValue]) -> list[PropValue]:
        values = list(values)
        if not self.configured:
            raise NotSupported("aqara cloud not configured")
        out: dict[PropKey, PropValue] = {}
        by_did: dict[str, list[PropValue]] = {}
        for v in values:
            by_did.setdefault(v.key.did, []).append(v)
        for did, vs in by_did.items():
            rev = {pos: r for r, pos in self._map(did).items()}
            payload: dict[str, Any] = {}
            for v in vs:
                rid = rev.get((v.key.siid, v.key.piid))
                if rid is None:
                    out[v.key] = PropValue(key=v.key, value=v.value, code=-4004, source=self.kind)
                else:
                    payload[rid] = v.value
            if not payload:
                continue
            try:
                codes = await self.api.write(did, payload)
            except NotSupported:
                raise
            except Exception as exc:
                self._record_error(exc)
                raise TransportError("aqara cloud write failed") from exc
            for v in vs:
                rid = rev.get((v.key.siid, v.key.piid))
                if rid is not None:
                    out[v.key] = PropValue(key=v.key, value=v.value,
                                           code=int(codes.get(rid, -1)), source=self.kind)
        return [out[v.key] for v in values]

    async def call_action(self, call: ActionCall) -> dict:
        raise NotSupported("aqara cloud actions not implemented")
