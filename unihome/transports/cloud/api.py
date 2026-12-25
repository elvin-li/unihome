# ruff: noqa: E402, F401, F811, F821, F822
"""Cloud API surface shared by the OAuth2 and legacy (RC4) clients.

Subclasses implement :meth:`CloudApi._call` (one authenticated JSON request
returning the decoded body). Everything MIoT-specific lives here once.
"""
from __future__ import annotations

from unihome._split_loader import load_split_part as _load_split_part


import abc
import asyncio
import contextlib
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from unihome.core.device_classify import (
    LUMI_MOTION_MODEL_PREFIXES,
    LUMI_PRESENCE_MODELS,
    MESH_MODEL_PREFIXES,
    WIFI_OVERRIDE_MODELS,
    is_lumi_motion_model,
    is_mains_occupancy_model,
    is_sleepy_device_info,
)
from unihome.core.types import ActionCall, CLIENT_FILLED_ORIGIN, DeviceInfo, PropKey, PropValue, TransportKind
from unihome.transports._common import coerce_int, is_strict_int
from unihome.transports.base import DEVICE_OFFLINE_CODES, DeviceOffline, TransportError

_LOG = logging.getLogger(__name__)

# MIoT code used when the cloud answers but leaves a requested prop out.
CODE_NO_RESULT = -1
_PERMANENT_PROP_ERRORS = frozenset({-4004, -4005})
_PROP_GET_CHUNK_CONCURRENCY = 4
# MIoT spec profile suffix for BLE Mesh devices (e.g. :0000C801, :0000C802).
_MESH_URN_RE = re.compile(r":0000[cC]8[0-9a-fA-F]{2}$")
_WIFI_OVERRIDE_MODELS = WIFI_OVERRIDE_MODELS
_SPLIT_DID_RE = re.compile(r"^(.+)\.s([0-9]{1,6})$")
_PID_PROTOCOLS = {"6": "ble", "16": "mesh", "21": "mesh", "3": "zigbee", "0": "wifi", "14": "cloud"}
_KEEP_CLOUD_EXTRA_KEYS = frozenset({
    "pid", "pdid", "uid", "owner", "fw_version", "split_names", "extra",
    "subclass_id", "members", "group_members", "child_dids", "member_dids",
})
_KEEP_INNER_EXTRA_KEYS = frozenset({
    "fw_version", "pdid", "pid", "members", "group_members", "child_dids", "member_dids",
})


class CloudError(TransportError):
    def __init__(self, msg: str, *, code: int | None = None, status: int | None = None) -> None:
        super().__init__(msg)
        self.code = code
        self.status = status


class CloudDeviceOffline(CloudError, DeviceOffline):
    """The cloud answered that the device is offline (see ``DEVICE_OFFLINE_CODES``)."""

    def __init__(self, msg: str, *, code: int | None = None, status: int | None = None) -> None:
        CloudError.__init__(self, msg, code=code, status=status)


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
        # JSON may carry any type here: only an int code can be an offline code
        if is_strict_int(code) and code in DEVICE_OFFLINE_CODES:
            raise CloudDeviceOffline(f"{what}: device offline (cloud code {code})", code=code)
        raise CloudError(f"{what}: cloud code {code} {body.get('message', '')}".strip(), code=code)
    return body.get("result")


# what int() raises on a JSON value: missing key, null/list/dict, "abc"/NaN, +-Infinity
_BAD_ROW = (KeyError, TypeError, ValueError, OverflowError)


def _int_field(v: Any) -> int:
    """Parse an integer ID/code while rejecting booleans and non-finite floats."""
    out = coerce_int(v)
    if out is None:
        raise ValueError(f"bad integer field {type(v).__name__}")
    return out


def _did_field(v: Any) -> str:
    """Parse a DID from JSON, rejecting null/bool/containers."""
    if v is None or isinstance(v, (bool, list, dict)):
        raise TypeError("invalid did")
    s = str(v)
    if not s:
        raise ValueError("empty did")
    return s


def _parse_update_time(raw_ut: Any) -> float | None:
    """Parse cloud updateTime (seconds or ms, int/float/str) into epoch seconds."""
    if raw_ut is None or isinstance(raw_ut, bool):
        return None
    if isinstance(raw_ut, str):
        try:
            val = float(raw_ut.strip())
        except ValueError:
            return None
    elif isinstance(raw_ut, (int, float)):
        val = float(raw_ut)
    else:
        return None
    if not math.isfinite(val):
        return None
    if val > 1_000_000_000_000:
        val /= 1000.0
    return val if val > 1_000_000_000 else None


def _rows(res: Any) -> list[dict[str, Any]]:
    """The object entries of a JSON list result; any other shape gives ``[]``."""
    return [r for r in res if isinstance(r, dict)] if isinstance(res, list) else []


def _str_list(v: Any) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def device_rows(res: Any, what: str) -> list[dict[str, Any]]:
    """Device entries of a device-list result (``{"list": [...]}`` or ``{"device_info": [...]}``)."""
    if res is None:
        raise CloudError(f"{what}: empty result (null)")
    if not isinstance(res, dict):
        raise CloudError(f"{what}: unexpected result type {type(res).__name__}")
    raw = res.get("list") if "list" in res else res.get("device_info")
    return _rows(raw)


def _opt_str(v: Any) -> str | None:
    if v in (None, "", 0, "0"):
        return None
    return str(v)


_NATIVE_SANITIZE_CLOUD_IP: Any = False


def _clean_cloud_local_ip(did: str, raw: Mapping[str, Any]) -> str | None:
    """Strip duplicated cloud WAN `internet_ip` copied into `localip` on BLE/Mesh/Zigbee rows (PR #12 parity)."""
    global _NATIVE_SANITIZE_CLOUD_IP
    raw_ip = _opt_str(raw.get("localip") or raw.get("local_ip"))
    if not raw_ip:
        return None
    wan_ip = str(raw.get("internet_ip") or raw.get("internetIp") or "").strip()
    if not wan_ip:
        return raw_ip
    pid_s = str(raw.get("pid")).strip() if raw.get("pid") is not None else ""
    if _NATIVE_SANITIZE_CLOUD_IP is False:
        try:
            from unihome.core.native import get_native_core

            _NATIVE_SANITIZE_CLOUD_IP = getattr(get_native_core(), "sanitize_cloud_local_ip", None)
        except Exception:
            _NATIVE_SANITIZE_CLOUD_IP = None
        if not callable(_NATIVE_SANITIZE_CLOUD_IP):
            _NATIVE_SANITIZE_CLOUD_IP = None
    if _NATIVE_SANITIZE_CLOUD_IP is not None:
        cleaned = _NATIVE_SANITIZE_CLOUD_IP(raw_ip, wan_ip, pid_s, did)
        return cleaned or None
    if raw_ip.strip() == wan_ip and (
        pid_s in ("3", "6", "16", "21") or did.startswith(("blt.", "lumi."))
    ):
        return None
    return raw_ip


def _catalog_model_kind(model: str) -> str:
    from unihome.transports.gateway_root.converters.catalog import model_kind

    return model_kind(model)


def infer_device_protocol(
    did: str,
    urn: str = "",
    model: str = "",
    explicit: str = "",
    *,
    ip: str | None = None,
    pid: Any = None,
) -> str:
    explicit_s = str(explicit or "").strip().lower()
    model_low = str(model or "").strip().lower()
    if model_low in _WIFI_OVERRIDE_MODELS and explicit_s in ("", "mesh"):
        return "wifi"
    if explicit_s:
        return explicit_s
    did_s = str(did or "")
    if did_s.startswith("blt."):
        return "ble"
    if did_s.startswith("x."):
        return "cloud"
    pid_s = str(pid).strip() if pid is not None else ""
    if pid_s in ("0", "8") and ip:
        return "wifi"
    urn_s = str(urn or "")
    if urn_s and _MESH_URN_RE.search(urn_s):
        return "mesh"
    if pid_s:
        if pid_s == "8":
            return "wifi" if ip else "mesh"
        if pid_s == "17":
            return "wifi" if ip else "subdevice"
        mapped = _PID_PROTOCOLS.get(pid_s)
        if mapped:
            return mapped
    if did_s.startswith("lumi.") and not ip:
        return "zigbee"
    model_s = str(model or "").strip()
    if model_s and not ip:
        kind = _catalog_model_kind(model_s)
        if kind in ("mesh", "ble", "zigbee"):
            return kind
        if model_low.startswith(MESH_MODEL_PREFIXES):
            return "mesh"
    if ip:
        return "wifi"
    return ""


def _infer_protocol(did: str, urn: str, raw: dict[str, Any]) -> str:
    return infer_device_protocol(
        did,
        urn,
        str(raw.get("model") or ""),
        str(raw.get("protocol") or ""),
        ip=_clean_cloud_local_ip(did, raw),
        pid=raw.get("pid"),
    )


def parse_device(d: dict[str, Any]) -> DeviceInfo | None:
    if not isinstance(d, dict):
        return None
    did = d.get("did")
    model = d.get("model")
    if not did or not model:
        return None
    did_s = str(did)
    urn_s = str(d.get("spec_type") or d.get("urn") or "")
    online = d.get("isOnline", d.get("is_online"))
    extra: dict[str, Any] = {}
    for k in _KEEP_CLOUD_EXTRA_KEYS:
        if k not in d:
            continue
        v = d[k]
        if k == "extra":
            if isinstance(v, Mapping):
                inner = {ik: v[ik] for ik in _KEEP_INNER_EXTRA_KEYS if ik in v}
                if inner:
                    extra["extra"] = inner
        else:
            extra[k] = v
    return DeviceInfo(
        did=did_s,
        model=str(model),
        name=str(d.get("name") or ""),
        urn=urn_s,
        token=_opt_str(d.get("token")),
        ip=_clean_cloud_local_ip(did_s, d),
        mac=_opt_str(d.get("mac")),
        parent_did=_opt_str(d.get("parent_id")),
        protocol=_infer_protocol(did_s, urn_s, d),
        online=None if online is None else bool(online),
        extra=extra,
    )


def is_ghost_cloud_did(did: str) -> bool:
    """Return True for virtual Mi Home cloud rows (``<did>.sN`` key aliases and ``miwifi.*``)."""
    return did.startswith("miwifi.") or bool(_SPLIT_DID_RE.match(did))


def fold_split_devices(devs: list[DeviceInfo]) -> list[DeviceInfo]:
    """Fold virtual multi-gang split devices (``<did>.s<siid>``) into ``parent.extra['split_names']``
    and skip ``miwifi.*`` ghost SPEC devices."""
    splits: dict[str, dict[int, str]] = {}
    keep: list[DeviceInfo] = []
    for d in devs:
        if d.did.startswith("miwifi."):
            continue
        m = _SPLIT_DID_RE.match(d.did)
        if m:
            try:
                siid = int(m.group(2))
            except ValueError:
                keep.append(d)
                continue
            parent_did = m.group(1)
            splits.setdefault(parent_did, {})[siid] = d.name
            continue
        keep.append(d)
    if not splits:
        return keep
    out: list[DeviceInfo] = []
    for d in keep:
        names = splits.get(d.did)
        if not names:
            out.append(d)
            continue
        extra = dict(d.extra)
        raw_sn = extra.get("split_names")
        merged_names: dict[int, str] = {}
        if isinstance(raw_sn, Mapping):
            for k_siid, v_name in raw_sn.items():
                try:
                    merged_names[int(k_siid)] = str(v_name)
                except (TypeError, ValueError):
                    continue
        for siid, split_name in names.items():
            if split_name or siid not in merged_names:
                merged_names[siid] = split_name
        extra["split_names"] = merged_names
        out.append(DeviceInfo(
            did=d.did, model=d.model, name=d.name, urn=d.urn, token=d.token,
            ip=d.ip, mac=d.mac, parent_did=d.parent_did, protocol=d.protocol,
            online=d.online, extra=extra,
        ))
    return out


_LUMI_MOTION_MODEL_PREFIXES: tuple[str, ...] = LUMI_MOTION_MODEL_PREFIXES
_LUMI_PRESENCE_MODELS: frozenset[str] = LUMI_PRESENCE_MODELS


_load_split_part('_api_cloudapi_1_1', globals())
class CloudApi(_CloudApiSplitMixin1, abc.ABC):
    """Paths are relative to the API base (which ends in ``/app``)."""
    style: str = ""
    path_prop_get: str
    path_prop_set: str
    path_action: str
    max_batch: int = 100
    on_http_rtt: Callable[[float], None] | None = None
    _http_rtt_observed: int = 0
    # ---- account-level reads used by sync_account ----
    path_homes = "/v2/homeroom/gethome"
    path_dev_room_page = "/v2/homeroom/get_dev_room_page"
    path_beaconkey = "/v2/device/blt_get_beaconkey"
    path_scenes_list = "/appgateway/miot/appsceneservice/AppSceneService/GetSceneList"
    path_scene_run = "/appgateway/miot/appsceneservice/AppSceneService/RunScene"
    path_statistics = "/v2/user/statistics"
    path_blemesh_ctl_info = "/v2/blemesh/ctl_info"
    path_blemesh_ctl_netkey_get = "/v2/blemesh/ctl_netkey_get"
    path_blemesh_ctl_appkey_get = "/v2/blemesh/ctl_appkey_get"
    path_blemesh_dev_ctl_info = "/v2/blemesh/get_dev_mesh_ctl_info"
    path_blemesh_query_dev = "/v2/blemesh/query_dev"
    path_blemesh_query_model = "/v2/blemesh/query_model"
    path_scene_start_legacy = "/scene/start"
