"""Cloud API surface shared by the OAuth2 and legacy (RC4) clients.

Subclasses implement :meth:`CloudApi._call` (one authenticated JSON request
returning the decoded body). Everything MIoT-specific lives here once.
"""
from __future__ import annotations

import abc
from collections.abc import Iterable
from typing import Any

from unihome.core.types import ActionCall, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports.base import TransportError

# MIoT code used when the cloud answers but leaves a requested prop out.
CODE_NO_RESULT = -1


class CloudError(TransportError):
    def __init__(self, msg: str, *, code: int | None = None, status: int | None = None) -> None:
        super().__init__(msg)
        self.code = code
        self.status = status


class AuthError(CloudError):
    """Credentials missing, expired beyond refresh, or rejected. Needs the user."""


class TwoFactorRequired(AuthError):
    def __init__(self, url: str) -> None:
        super().__init__("account login needs 2-step verification in a browser")
        self.url = url  # verification page the user must open


def _result(body: Any, what: str) -> Any:
    if not isinstance(body, dict):
        raise CloudError(f"{what}: unexpected reply type {type(body).__name__}")
    code = body.get("code", 0)
    if code not in (0, None):
        raise CloudError(f"{what}: cloud code {code} {body.get('message', '')}".strip(), code=code)
    return body.get("result")


# what int() raises on a JSON value: missing key, null/list/dict, "abc"/NaN, +-Infinity
_BAD_ROW = (KeyError, TypeError, ValueError, OverflowError)


def _rows(res: Any) -> list[dict[str, Any]]:
    """The object entries of a JSON list result; any other shape gives ``[]``."""
    return [r for r in res if isinstance(r, dict)] if isinstance(res, list) else []


def _str_list(v: Any) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def device_rows(res: Any, what: str) -> list[dict[str, Any]]:
    """Device entries of a device-list result (``{"list": [...]}``)."""
    if not res:   # null / empty result: no devices
        return []
    if not isinstance(res, dict):
        raise CloudError(f"{what}: unexpected result type {type(res).__name__}")
    return _rows(res.get("list"))


def _opt_str(v: Any) -> str | None:
    if v in (None, "", 0, "0"):
        return None
    return str(v)


def parse_device(d: dict[str, Any]) -> DeviceInfo | None:
    if not isinstance(d, dict):
        return None
    did = d.get("did")
    model = d.get("model")
    if not did or not model:
        return None
    online = d.get("isOnline", d.get("is_online"))
    known = {"did", "model", "name", "spec_type", "urn", "token", "localip", "local_ip",
             "mac", "parent_id", "isOnline", "is_online"}
    return DeviceInfo(
        did=str(did),
        model=str(model),
        name=str(d.get("name") or ""),
        urn=str(d.get("spec_type") or d.get("urn") or ""),
        token=_opt_str(d.get("token")),
        ip=_opt_str(d.get("localip") or d.get("local_ip")),
        mac=_opt_str(d.get("mac")),
        parent_did=_opt_str(d.get("parent_id")),
        online=None if online is None else bool(online),
        extra={k: v for k, v in d.items() if k not in known},
    )


class CloudApi(abc.ABC):
    """Paths are relative to the API base (which ends in ``/app``)."""

    style: str = ""
    path_prop_get: str
    path_prop_set: str
    path_action: str
    max_batch: int = 100

    @abc.abstractmethod
    async def _call(self, path: str, payload: dict[str, Any]) -> Any: ...

    async def open(self) -> None:  # pragma: no cover - default no-op
        return None

    async def close(self) -> None:  # pragma: no cover - default no-op
        return None

    @abc.abstractmethod
    async def device_list(self) -> list[DeviceInfo]: ...

    async def prop_get(self, keys: Iterable[PropKey], source: TransportKind) -> list[PropValue]:
        keys = list(keys)
        out: list[PropValue] = []
        for i in range(0, len(keys), self.max_batch):
            chunk = keys[i:i + self.max_batch]
            params = [{"did": k.did, "siid": k.siid, "piid": k.piid} for k in chunk]
            res = _result(await self._call(self.path_prop_get, {"datasource": 1, "params": params}),
                          "prop/get")
            by_key: dict[tuple[str, int, int], tuple[Any, int]] = {}
            for r in _rows(res):
                try:
                    by_key[(str(r["did"]), int(r["siid"]), int(r["piid"]))] = (
                        r.get("value"), int(r.get("code", 0) or 0))
                except _BAD_ROW:
                    continue
            for k in chunk:
                got = by_key.get((k.did, k.siid, k.piid))
                if got is None:
                    out.append(PropValue(k, None, code=CODE_NO_RESULT, source=source))
                else:
                    out.append(PropValue(k, got[0], code=got[1], source=source))
        return out

    async def prop_set(self, values: Iterable[PropValue], source: TransportKind) -> list[PropValue]:
        values = list(values)
        out: list[PropValue] = []
        for i in range(0, len(values), self.max_batch):
            chunk = values[i:i + self.max_batch]
            params = [{"did": v.key.did, "siid": v.key.siid, "piid": v.key.piid, "value": v.value}
                      for v in chunk]
            res = _result(await self._call(self.path_prop_set, {"params": params}), "prop/set")
            codes = {}
            for r in _rows(res):
                try:
                    codes[(str(r["did"]), int(r["siid"]), int(r["piid"]))] = int(r.get("code", 0) or 0)
                except _BAD_ROW:
                    continue
            for v in chunk:
                code = codes.get((v.key.did, v.key.siid, v.key.piid), CODE_NO_RESULT)
                out.append(PropValue(v.key, v.value, code=code, source=source))
        return out

    # ---- account-level reads used by sync_account ----
    path_homes = "/v2/homeroom/gethome"
    path_beaconkey = "/v2/device/blt_get_beaconkey"
    path_scenes_list = "/appgateway/miot/appsceneservice/AppSceneService/GetSceneList"
    path_scene_run = "/appgateway/miot/appsceneservice/AppSceneService/RunScene"

    def account_uid(self) -> str:
        """Xiaomi user id if the auth style knows it without a request."""
        return ""

    async def get_homes(self) -> list[dict[str, Any]]:
        payload = {"fg": True, "fetch_share": True, "fetch_share_dev": True,
                   "limit": 300, "app_ver": 7}
        res = _result(await self._call(self.path_homes, payload), "gethome") or {}
        return _rows(res.get("homelist") if isinstance(res, dict) else None)

    async def list_scenes(self, home_id: str | None = None) -> list[dict[str, Any]]:
        """Manual Mi Home scenes for one home (or the whole account when ``home_id`` is omitted)."""
        payload: dict[str, Any] = {}
        if home_id:
            payload["home_id"] = str(home_id)
        res = _result(await self._call(self.path_scenes_list, payload), "list_scenes")
        if isinstance(res, list):
            return _rows(res)
        if isinstance(res, dict):
            for key in ("scene_info_list", "list", "scenes"):
                if isinstance(res.get(key), list):
                    return _rows(res[key])
        return []

    async def run_scene(self, scene_id: str, *, home_id: str = "") -> dict[str, Any]:
        """Trigger one manual Mi Home scene in the cloud."""
        sid = str(scene_id or "").strip()
        if not sid:
            raise CloudError("run_scene: scene_id is required")
        payload: dict[str, Any] = {"scene_id": sid, "trigger_key": "user.click"}
        if home_id:
            payload["home_id"] = str(home_id)
        res = _result(await self._call(self.path_scene_run, payload), "run_scene")
        return res if isinstance(res, dict) else {"result": res}

    async def ble_bindkey(self, did: str) -> str | None:
        res = _result(await self._call(self.path_beaconkey, {"did": did, "pdid": 1}), "beaconkey")
        key = res.get("beaconkey") if isinstance(res, dict) else None
        return str(key) if key else None

    async def central_cert(self, csr_pem: bytes) -> str | None:
        """Sign a central-hub client CSR. Only the OAuth API supports it."""
        return None

    async def action(self, call: ActionCall) -> dict[str, Any]:
        payload = {"params": {"did": call.did, "siid": call.siid, "aiid": call.aiid,
                              "in": list(call.params)}}
        res = _result(await self._call(self.path_action, payload), "action")
        return res if isinstance(res, dict) else {"result": res}
