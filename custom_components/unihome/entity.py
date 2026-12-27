"""Base entity and the per-entry entity manager (push model, no coordinator)."""
from __future__ import annotations



import asyncio
import contextlib
import copy
import logging
import math
import re
import time
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping, Sized
from contextlib import contextmanager
from functools import lru_cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeVar

from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity

from . import _util
from .const import DOMAIN, PLATFORMS
from .core.primary_label import apply_primary_label, feature_enabled
from .core.stack_adapter import kind_str
from unihome.core.customizes.names import clean_spec_label
from unihome.core.device_classify import is_lumi_motion_model, is_zigbee_or_lumi_device
from unihome.core.values import coerce_value, decode_value, safe_bool, safe_float

if TYPE_CHECKING:
    from .runtime import UniHomeRuntime

_LOG = logging.getLogger(__name__)

EntityFactory = Callable[["UniHomeRuntime", Any, Any, bool], Entity]
_V = TypeVar("_V")

SPEC_MISSING_KEY = "spec_missing"
_NUMERIC_SENSOR_COALESCE_S = 5.0
_PUSH_KINDS = frozenset({"prop", "avail", "device", "event", "display"})
_ENTITY_CAT_MAP: dict[str, EntityCategory] = {
    "config": EntityCategory.CONFIG,
    "diagnostic": EntityCategory.DIAGNOSTIC,
}
_NONE_TYPE = type(None)
_SNAP_AVAIL: tuple[bool] = (True,)
_SNAP_UNAVAIL: tuple[bool] = (False,)
_SNAP_NONE: dict[bool, tuple[bool, type, None]] = {
    True: (True, _NONE_TYPE, None),
    False: (False, _NONE_TYPE, None),
}
_SNAP_BOOL: dict[tuple[bool, bool], tuple[bool, type, bool]] = {
    (True, True): (True, bool, True),
    (True, False): (True, bool, False),
    (False, True): (False, bool, True),
    (False, False): (False, bool, False),
}
_EMPTY_MAP: Mapping[Any, Any] = MappingProxyType({})
_EMPTY_REFS: frozenset[tuple[int, int]] = frozenset()
_ENTITY_SLOT_DEFAULTS: dict[str, Any] = {
    "_refs": _EMPTY_REFS,
    "_sorted_refs": (),
    "_last_snap": None,
    "_throttle_numeric": False,
    "_last_write_ts": None,
    "_coalesce_handle": None,
    "_enum_cache": None,
    "_optimistic": None,
}
_BLE_DEDUP_DCS = frozenset({
    "battery",
    "door",
    "lock",
    "motion",
    "occupancy",
    "temperature",
    "humidity",
    "illuminance",
    "moisture",
    "smoke",
})


def _freeze_desc(d: Any) -> Any:
    """Return a shallow copy of ``d`` whose mapping fields are shared read-only proxies."""
    nd = copy.copy(d)
    for attr in ("props", "actions", "events", "options"):
        val = getattr(nd, attr, None)
        if not val:
            setattr(nd, attr, _EMPTY_MAP)
        elif not isinstance(val, MappingProxyType):
            setattr(nd, attr, MappingProxyType(dict(val)))
    return nd


def spec_missing_desc() -> Any:
    """Diagnostic sensor for a device whose spec could not be fetched.

    The device keeps its HA device entry and availability; this entity says why it has no
    other entities and carries the model and urn a user needs for a report.
    """
    from unihome.core.entities import EntityDesc, Platform

    return EntityDesc(platform=Platform.SENSOR, key=SPEC_MISSING_KEY, name="Spec missing", siid=0,
                      options={"diagnostic": SPEC_MISSING_KEY})


def merge_unrecorded_attributes(cls: type[Any], root_cls: type[Any]) -> None:
    """Merge ``_unrecorded_attributes`` across ``cls.__mro__`` unless explicitly narrowed."""
    own = cls.__dict__.get("_unrecorded_attributes")
    if own is not None and not root_cls._unrecorded_attributes.issubset(own):
        return
    merged: set[str] = set()
    for base in cls.__mro__:
        attrs = getattr(base, "_unrecorded_attributes", None)
        if attrs:
            merged.update(attrs)
    if merged:
        cls._unrecorded_attributes = frozenset(merged)


def first_keyword(description: str, table: tuple[tuple[tuple[str, ...], _V], ...]) -> _V | None:
    """Value of the first ``(words, value)`` row with a word inside ``description`` (any case)."""
    d = description.lower()
    for words, value in table:
        if any(w in d for w in words):
            return value
    return None


def role_ref(desc: Any, role: str) -> tuple[int, int] | None:
    r = (getattr(desc, "props", None) or {}).get(role)
    if r is None:
        return None
    return int(r.siid), int(r.piid)


@lru_cache(maxsize=1024)
def _shared_refs(refs: tuple[tuple[int, int], ...]) -> tuple[frozenset[tuple[int, int]], tuple[tuple[int, int], ...]]:
    """One ``(frozenset, tuple)`` per distinct sorted ref tuple: devices of one model share them."""
    return frozenset(refs), refs


def coerce_device_class(enum_cls: Any, raw: Any) -> Any:
    """Convert a raw device_class string to *enum_cls*, returning None if unknown."""
    if not raw:
        return None
    try:
        return enum_cls(raw)
    except ValueError:
        return None


def _map_get(mapping: Mapping[Any, Any], key: Any, default: Any = None) -> Any:
    """Lookup *key* in *mapping* with int/str key fallback for JSON-deserialized dicts."""
    if key in mapping:
        return mapping[key]
    if not isinstance(key, bool) and isinstance(key, (int, float)):
        s = str(key)
        if s in mapping:
            return mapping[s]
    elif isinstance(key, str):
        try:
            ik = int(key)
            if ik in mapping:
                return mapping[ik]
        except ValueError:
            pass
    return default


def _value_matches(a: Any, b: Any) -> bool:
    """Compare option values, allowing int/str equality from JSON-deserialized dicts."""
    if a == b:
        return True
    if a is None or b is None or isinstance(a, bool) or isinstance(b, bool):
        return False
    if isinstance(a, (int, str)) and isinstance(b, (int, str)):
        return str(a) == str(b)
    return False


def _match_value_label(pairs: list[tuple[Any, str]], value: Any) -> str | None:
    """Return the label matching *value* (exact first, then int/str fallback)."""
    for v, d in pairs:
        if v == value:
            return d
    for v, d in pairs:
        if _value_matches(v, value):
            return d
    return None


def _find_value_by_text(pairs: list[tuple[Any, str]], text: str) -> tuple[bool, Any]:
    """Find ``(found, value)`` in *pairs* matching *text* case-insensitively."""
    want = text.strip().lower()
    for v, d in pairs:
        if d.strip().lower() == want:
            return True, v
    return False, None


def _disambiguate_labels(pairs: list[tuple[Any, str]]) -> list[tuple[Any, str]]:
    """Ensure option labels are non-empty and unique by appending ``(value)`` on collisions."""
    if not pairs:
        return pairs
    cleaned = [(v, (lbl.strip() if isinstance(lbl, str) else str(lbl).strip()) or str(v)) for v, lbl in pairs]
    counts: dict[str, int] = {}
    for _, lbl in cleaned:
        k = lbl.lower()
        counts[k] = counts.get(k, 0) + 1
    if all(c == 1 for c in counts.values()):
        return cleaned
    used: set[str] = set()
    out: list[tuple[Any, str]] = []
    for v, lbl in cleaned:
        if counts[lbl.lower()] > 1:
            cand = f"{lbl} ({v})"
            while cand.lower() in used:
                cand = f"{cand}*"
            lbl = cand
        used.add(lbl.lower())
        out.append((v, lbl))
    return out


LINK_STATS = ("last_seen", "path", "latency", "failed")


def link_descs(info: Any) -> list[Any]:
    """Diagnostic link statistics for one device (option ``link_stats``)."""
    from unihome.core.entities import EntityDesc, Platform

    names = {"last_seen": "Last seen", "path": "Active path", "latency": "Path latency",
             "failed": "Failed requests", "rssi": "Signal strength"}
    stats = list(LINK_STATS)
    raw_rssi = (getattr(info, "extra", None) or {}).get("rssi")
    if isinstance(raw_rssi, (int, float)) and not isinstance(raw_rssi, bool) and math.isfinite(raw_rssi):
        stats.append("rssi")
    return [EntityDesc(platform=Platform.SENSOR, key=f"link_{k}", name=names[k], siid=0,
                       options={"diagnostic": "link", "stat": k}) for k in stats]


def _normalize_split_names(info: Any) -> dict[int, str]:
    raw = (getattr(info, "extra", None) or {}).get("split_names") if info is not None else None
    if not isinstance(raw, Mapping) or not raw:
        return {}
    return {
        int(k): v.strip()
        for k, v in raw.items()
        if not isinstance(k, bool)
        and isinstance(k, (int, str))
        and str(k).isascii()
        and str(k).isdigit()
        and isinstance(v, str)
        and v.strip()
    }


_ORPHAN_SUFFIX_RE = re.compile(
    r"(?:switch|select|number|sensor|binary_sensor|text|time)_(\d+)_(\d+)"
)
_ORPHAN_BUTTON_RE = re.compile(r"button_(\d+)_(\d+)")


_PROMOTABLE_PLATFORMS = frozenset({
    "switch", "select", "number", "time", "button", "light", "sensor", "binary_sensor",
})
_PROMOTABLE_CONFIG_PLATFORMS = frozenset({"switch", "select", "number", "time", "button", "light"})
_PROMOTE_NOISE_RE = re.compile(
    r"debug|private|counter|bitmask|位掩码|字节\s*\[?\d|byte\s*\[?\d|预留|废弃|deprecated|"
    r"遥控(?:[1-8]\b|cmd|指令|获取)|删除遥控|模式[1-4]配置|自定义模式[1-4]|"
    r"助眠自定义参数|唤醒自定义参数|yeelight-scene|智能场景(?:开|亮度|色温)|"
    r"异常卡片|不再提醒|配网时间戳|充满断电持续时间和|是否全天开启|待机超过\d+天为|"
    r"上报状态获取|联动水浸|获取所有菜谱|是否授权|默认展示模式序号|参数重置|^自定义功能$",
    re.I,
)
_ZH_EXACT_ENT_NAMES: dict[str, str] = {
    "motion": "人体移动",
    "idle time": "空闲时长",
    "firmware": "固件更新",
    "has someone duration": "有人持续时长",
    "no one duration": "无人持续时长",
    "customized property": "自定义属性",
    "led": "指示灯",
    "smoke": "烟雾告警",
    "conductivity": "电导率",
    "door": "门状态",
    "door open": "门状态",
    "formaldehyde": "甲醛",
    "gas": "燃气告警",
    "humidity": "湿度",
    "illuminance": "光照度",
    "lock": "门锁状态",
    "moisture": "浸水状态",
    "power": "电源",
    "sleep": "睡眠状态",
    "supply": "供电",
    "temperature": "温度",
    "water leak": "漏水检测",
    "pause program": "暂停程序",
    "resume program": "继续程序",
    "start program": "启动程序",
    "stop program": "停止程序",
    "remaining time": "剩余时间",
    "program progress": "程序进度",
    "silence on demand": "按需静音",
    "child lock": "童锁",
}
_ZH_YEELIGHT_SCENE_MAP: dict[str, str] = {
    "bright-adjust": "亮度调节",
    "bright-scene": "亮度情景",
    "color-scene": "色彩情景",
    "ct-adjust": "色温调节",
    "ct-scene": "色温情景",
    "delay-off": "延时关灯",
    "delay-scene": "延时情景",
    "smart-switch": "灵动开关",
    "toggle": "开关切换",
}
_ZH_REDUNDANT_PREFIX_RE = re.compile(
    r"^(?:BLE专用开关传感器|BLE专用自定义服务|自定义灯光内容|自定义水泵内容|自定义喂食器内容|"
    r"自定义勿扰模式内容|自定义鱼缸内容|自定义服务|自定义功能|自定义设置|推送&自动化|"
    r"默认状态|功能\s*\d*)[\s·_:：-]*"
)
_ZH_DISHWASHER_PREFIX_RE = re.compile(r"^洗碗机\s+(?=[A-Za-z])")
_ZH_SET_PREFIX_RE = re.compile(r"^设置[\s·_:：-]*(?=.{3,})")
_ZH_CUSTOM_PREFIX_RE = re.compile(r"^自定义[\s·_:：-]*(?=.{2,})")
_ZH_RECIPE_ID_RE = re.compile(r"食谱id\b", re.I)
_ZH_REMOTE_CMD_RE = re.compile(r"遥控cmd\b", re.I)


def _polish_zh_entity_name(name: str, platform: str) -> str:
    """Clean redundant MIoT service prefixes and translate residual English entity names to Chinese."""
    if not isinstance(name, str) or not name.strip():
        return name
    s = name.strip()
    s = _ZH_DISHWASHER_PREFIX_RE.sub("", s)
    if s.lower().startswith("yeelight-scene "):
        tail = s[15:].strip()
        s = _ZH_YEELIGHT_SCENE_MAP.get(tail.lower(), tail)
    stripped = _ZH_REDUNDANT_PREFIX_RE.sub("", s).strip()
    if stripped != s and len(stripped) >= 2:
        s = stripped
    else:
        for pat in (_ZH_SET_PREFIX_RE, _ZH_CUSTOM_PREFIX_RE):
            cand = pat.sub("", s).strip()
            if cand != s and len(cand) >= 2:
                s = cand
                break
    s = s.replace("TDS检测入水水质", "入水水质 TDS").replace("TDS检测出水水质", "出水水质 TDS")
    s = _ZH_RECIPE_ID_RE.sub("食谱 ID", s)
    s = _ZH_REMOTE_CMD_RE.sub("遥控指令", s)
    low = s.lower()
    if low == "light":
        return "光照状态" if platform == "binary_sensor" else "照明开关"
    return _ZH_EXACT_ENT_NAMES.get(low, s)


def _sanitize_entity_name(name: str | None) -> str | None:
    """Delegate MIoT engineering-note cleanup to shared core label sanitizer."""
    if not isinstance(name, str) or not name:
        return name
    cleaned = clean_spec_label(name)
    return cleaned or name.strip() or name


def _sanitize_desc_names(descs: list[Any], *, is_zh: bool = False) -> list[Any]:
    out: list[Any] = []
    for d in descs:
        raw_name = getattr(d, "name", None)
        cleaned = _sanitize_entity_name(raw_name)
        if is_zh and isinstance(cleaned, str):
            cleaned = _polish_zh_entity_name(cleaned, kind_str(getattr(d, "platform", "")))
        if cleaned != raw_name:
            d = copy.copy(d)
            d.name = cleaned
        out.append(d)
    return out


def _promote_useful_vendor_descs(
    descs: list[Any], *, hide_non_standard: bool, is_router: bool = False
) -> list[Any]:
    """Retain core-disabled status on vendor aux entities to minimize active Recorder load."""
    return descs


def effective_platform(desc: Any) -> str | None:
    """Resolve the effective HA platform for *desc*, mapping ``binary_text`` to ``sensor`` and ``expose_as_light`` to ``light``."""
    platform = kind_str(desc.platform)
    opts = getattr(desc, "options", None) or {}
    if opts.get("binary_text") and platform == "binary_sensor":
        platform = "sensor"
    elif opts.get("expose_as_light") and platform == "switch":
        platform = "light"
    return platform if platform in PLATFORMS else None


def binary_invert_flag(desc: Any) -> bool:
    """Return whether a binary-sensor description inverts raw device bools for HA."""
    opts = getattr(desc, "options", None) or {}
    dc = str(getattr(desc, "device_class", "") or "").lower()
    base_inv = bool(opts.get("invert", dc == "door"))
    return (not base_inv) if opts.get("reverse_state") else base_inv


_EMPTY_LABEL_BUNDLE: tuple[list[tuple[Any, str]], list[str], dict[Any, str], dict[str, str], dict[str, Any]] = (
    [],
    [],
    {},
    {},
    {},
)


def _build_label_bundle_uncached(
    lst: Iterable[tuple[Any, Any]],
    tr: Mapping[Any, Any] | None,
) -> tuple[list[tuple[Any, str]], list[str], dict[Any, str], dict[str, str], dict[str, Any]]:
    raw = (
        [(v, str(_map_get(tr, v, d))) for v, d in lst]
        if isinstance(tr, Mapping)
        else [(v, str(d)) for v, d in lst]
    )
    if not raw:
        return _EMPTY_LABEL_BUNDLE
    pairs = _disambiguate_labels(raw)
    opts = [d for _, d in pairs]
    val_map: dict[Any, str] = {}
    str_map: dict[str, str] = {}
    rev_map: dict[str, Any] = {}
    for v, lbl in pairs:
        if isinstance(v, Hashable):
            val_map.setdefault(v, lbl)
        if not isinstance(v, bool) and isinstance(v, (int, str)):
            str_map.setdefault(str(v), lbl)
        rev_map.setdefault(lbl.strip().lower(), v)
    return pairs, opts, val_map, str_map, rev_map


@lru_cache(maxsize=512)
def _cached_label_bundle(
    lst_key: tuple[tuple[Any, Any], ...],
    tr_key: tuple[tuple[Any, str], ...] | None,
) -> tuple[list[tuple[Any, str]], list[str], dict[Any, str], dict[str, str], dict[str, Any]]:
    if not lst_key:
        return _EMPTY_LABEL_BUNDLE
    tr_map = dict(tr_key) if tr_key is not None else None
    return _build_label_bundle_uncached(lst_key, tr_map)


def _apply_split_names(info: Any, descs: list[Any]) -> list[Any]:
    """Rename multi-gang primary switch/light entities using Mi Home per-key ``split_names``."""
    splits = _normalize_split_names(info)
    if not splits:
        return descs
    dev_name = (getattr(info, "name", None) or "").strip()
    out: list[Any] = []
    for d in descs:
        if (
            bool(getattr(d, "primary", False))
            and kind_str(d.platform) in ("switch", "light")
            and getattr(d, "siid", 0) in splits
        ):
            custom = splits[d.siid]
            if custom and custom != dev_name:
                d = copy.copy(d)
                d.name = custom
                d.options = {**(getattr(d, "options", None) or {}), "split_name": True}
        out.append(d)
    return out


class UniHomeEntity(Entity):
    """One HA entity backed by one core ``EntityDesc``."""
    __slots__ = (
        "_coalesce_handle",
        "_enum_cache",
        "_last_snap",
        "_last_write_ts",
        "_optimistic",
        "_refs",
        "_sorted_refs",
        "_throttle_numeric",
        "desc",
        "did",
        "rt",
    )
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = True
    _attr_entity_registry_visible_default = True
    _unrecorded_attributes = getattr(Entity, "_unrecorded_attributes", frozenset()) | frozenset({
        "rssi",
        "ble_rssi",
        "proxy_node",
        "proxy_nodes",
        "proxy_rssi",
        "heartbeat_count",
        "frame_counter",
        "p2p_debug",
        "last_seen_proxy",
        "mesh_route",
        "raw_spec",
    })
    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        merge_unrecorded_attributes(cls, UniHomeEntity)
    def __init__(self, rt: UniHomeRuntime, info: Any, desc: Any, use_device_name: bool = False) -> None:
        self.rt = rt
        self.did: str = info.did
        self.desc = desc
        self._refs: frozenset[tuple[int, int]] = _EMPTY_REFS
        self._sorted_refs: tuple[tuple[int, int], ...] = ()
        self._last_snap: tuple[Any, ...] | None = None
        self._throttle_numeric: bool = False
        self._last_write_ts: float | None = None
        self._coalesce_handle: Any = None
        self._enum_cache: tuple[Any, ...] | None = None
        self._optimistic: dict[tuple[int, int], tuple[Any, object]] | None = None
        self._attr_unique_id = f"{info.did}_{desc.key}"
        self._attr_name = None if use_device_name else desc.name
        mgr = getattr(rt, "manager", None)
        dinfo_for = getattr(mgr, "device_info_for", None)
        self._attr_device_info = dinfo_for(info) if callable(dinfo_for) else rt.device_info(info)
        if getattr(desc, "disabled", False):
            self._attr_entity_registry_enabled_default = False
        opts = getattr(desc, "options", None)
        if (
            kind_str(getattr(desc, "platform", "")) == "sensor"
            and not (opts or {}).get("binary_text")
            and getattr(desc, "device_class", None) != "enum"
        ):
            self._throttle_numeric = True
        if opts:
            if opts.get("hidden_default"):
                self._attr_entity_registry_visible_default = False
            icon = opts.get("icon")
            if isinstance(icon, str) and icon.strip():
                self._attr_icon = icon.strip()
            cat = opts.get("entity_category")
            if (
                not cat
                and opts.get("settings_group") == "feature"
                and feature_enabled(rt, "feature_settings_as_config")
            ):
                cat = "config"
            if cat == "config" and kind_str(getattr(desc, "platform", "")) in ("sensor", "binary_sensor", "event"):
                cat = "diagnostic"
            ec = _ENTITY_CAT_MAP.get(cat) if isinstance(cat, str) else None
            if ec is not None:
                self._attr_entity_category = ec
        props = desc.props
        if props:
            if len(props) == 1:
                r0 = next(iter(props.values()))
                if r0 is not None:
                    self._refs, self._sorted_refs = _shared_refs(((int(r0.siid), int(r0.piid)),))
            else:
                refs = {(int(r.siid), int(r.piid)) for r in props.values() if r is not None}
                if refs:
                    self._refs, self._sorted_refs = _shared_refs(tuple(sorted(refs)))
    def __getattr__(self, name: str) -> Any:
        if name in _ENTITY_SLOT_DEFAULTS:
            return _ENTITY_SLOT_DEFAULTS[name]
        sup_getattr = getattr(super(), "__getattr__", None)
        if sup_getattr is not None:
            return sup_getattr(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
    async def async_will_remove_from_hass(self) -> None:
        self._cancel_coalesce()
        self._release_manager_object()
        await super().async_will_remove_from_hass()
    def add_to_platform_abort(self) -> None:
        """Release disabled entity reference from EntityManager when HA aborts platform add."""
        self._release_manager_object()
        sup = getattr(super(), "add_to_platform_abort", None)
        if callable(sup):
            sup()
    @callback
    def _async_write_ha_state(self) -> None:
        self._cancel_coalesce()
        sup = getattr(super(), "_async_write_ha_state", None)
        if callable(sup):
            sup()

    @property
    def info(self) -> Any:
        """Return live core ``DeviceInfo`` for this entity without adding a per-instance slot."""
        if "info" in self.__dict__:
            return self.__dict__["info"]
        hub = getattr(self.rt, "hub", None)
        fn = getattr(hub, "device", None)
        return fn(self.did) if callable(fn) else None

    @info.setter
    def info(self, value: Any) -> None:
        self.__dict__["info"] = value
    def _value(self, siid: int, piid: int) -> Any:
        opt = self._optimistic
        if opt:
            hit = opt.get((siid, piid))
            if hit is not None:
                return hit[0]
        return self.rt.value(self.did, siid, piid)
    def _state_snapshot(self) -> tuple[Any, ...]:
        srefs = self._sorted_refs
        avail = self.available
        if not srefs:
            return _SNAP_AVAIL if avail is True else (_SNAP_UNAVAIL if avail is False else (avail,))
        if not self._optimistic:
            val_fn = self.rt.value
            did = self.did
            if len(srefs) == 1:
                r0 = srefs[0]
                v0 = val_fn(did, r0[0], r0[1])
                if type(avail) is bool:
                    if v0 is None:
                        return _SNAP_NONE[avail]
                    if type(v0) is bool:
                        return _SNAP_BOOL[(avail, v0)]
                return (avail, type(v0), v0)
            flat: list[Any] = [avail]
            for s, p in srefs:
                v = val_fn(did, s, p)
                flat.append(type(v))
                flat.append(v)
            return tuple(flat)
        flat = [avail]
        for s, p in srefs:
            v = self._value(s, p)
            flat.append(type(v))
            flat.append(v)
        return tuple(flat)
    def _unchanged_or_update(self) -> bool:
        """Fast path when ``_last_snap`` exists, ``_sorted_refs`` is non-empty, and ``_optimistic`` is None.
        Returns True if state is unchanged (caller skips write); otherwise updates ``_last_snap`` and returns False."""
        last = self._last_snap
        if last is None:
            self._last_snap = self._state_snapshot()
            return False
        avail = self.available
        srefs = self._sorted_refs
        val_fn = self.rt.value
        did = self.did
        if len(srefs) == 1:
            r0 = srefs[0]
            v0 = val_fn(did, r0[0], r0[1])
            if avail == last[0] and type(v0) is last[1] and (v0 is last[2] or v0 == last[2]):
                return True
            if type(avail) is bool:
                if v0 is None:
                    self._last_snap = _SNAP_NONE[avail]
                    return False
                if type(v0) is bool:
                    self._last_snap = _SNAP_BOOL[(avail, v0)]
                    return False
            self._last_snap = (avail, type(v0), v0)
            return False
        if avail != last[0]:
            flat: list[Any] = [avail]
            for s, p in srefs:
                v = val_fn(did, s, p)
                flat.append(type(v))
                flat.append(v)
            self._last_snap = tuple(flat)
            return False
        for i, (s, p) in enumerate(srefs):
            v = val_fn(did, s, p)
            j = 1 + 2 * i
            if type(v) is not last[j] or (v is not last[j + 1] and v != last[j + 1]):
                flat = list(last[:j])
                flat.append(type(v))
                flat.append(v)
                for rs, rp in srefs[i + 1:]:
                    rv = val_fn(did, rs, rp)
                    flat.append(type(rv))
                    flat.append(rv)
                self._last_snap = tuple(flat)
                return False
        return True
    # ---- push

    async def async_added_to_hass(self) -> None:
        self._last_snap = self._state_snapshot()
        self.async_on_remove(self._cancel_coalesce)
        sub_ent = getattr(self.rt, "_subscribe_entity", None)
        if callable(sub_ent):
            self.async_on_remove(sub_ent(self))
        else:
            self.async_on_remove(self.rt.subscribe(self.did, self._on_push))
        if getattr(self.desc, "primary", False) and feature_enabled(self.rt, "primary_labels"):
            apply_primary_label(getattr(self, "hass", None), getattr(self, "entity_id", None))
    def _release_manager_object(self) -> None:
        mgr = getattr(getattr(self, "rt", None), "manager", None)
        objs = getattr(mgr, "objects", None)
        if isinstance(objs, dict):
            uid = getattr(self, "_attr_unique_id", None)
            if uid is not None and objs.get(uid) is self:
                objs.pop(uid, None)
    def _cancel_coalesce(self) -> None:
        h = self._coalesce_handle
        if h is not None:
            self._coalesce_handle = None
            h.cancel()
    def _flush_coalesced_write(self) -> None:
        self._coalesce_handle = None
        if getattr(self, "hass", None) is None:
            return
        self._last_write_ts = time.monotonic()
        self._safe_write_ha_state()
    def _is_numeric_snapshot(self, snap: tuple[Any, ...] | None) -> bool:
        if not self._throttle_numeric or not snap or len(snap) < 3:
            return False
        if len(snap) == 3:
            t = snap[1]
            return t is float or t is int
        return any(t is float or t is int for t in snap[1::2])
    def _schedule_coalesced_write(self, window_s: float) -> None:
        now = time.monotonic()
        last_ts = self._last_write_ts
        if last_ts is None or (now - last_ts) >= window_s:
            self._cancel_coalesce()
            self._last_write_ts = now
            self._safe_write_ha_state()
            return
        if self._coalesce_handle is not None:
            return
        loop = getattr(getattr(self, "hass", None), "loop", None)
        call_later = getattr(loop, "call_later", None)
        if not callable(call_later):
            try:
                call_later = asyncio.get_running_loop().call_later
            except RuntimeError:
                self._last_write_ts = now
                self._safe_write_ha_state()
                return
        delay = max(0.0, window_s - (now - last_ts))
        self._coalesce_handle = call_later(delay, self._flush_coalesced_write)
    def _write_or_coalesce(self, kind: str, prev_snap: tuple[Any, ...] | None) -> None:
        snap = self._last_snap
        prev_avail = prev_snap[0] if prev_snap is not None else None
        prev_is_none = (
            prev_snap is None
            or (len(prev_snap) == 3 and prev_snap[1] is _NONE_TYPE)
        )
        if (
            kind != "prop"
            or self._optimistic
            or snap is None
            or prev_avail is None
            or snap[0] != prev_avail
            or not self._is_numeric_snapshot(snap)
            or prev_is_none
        ):
            self._safe_write_ha_state()
            return
        self._schedule_coalesced_write(_NUMERIC_SENSOR_COALESCE_S)
    def _safe_write_ha_state(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        if not hasattr(Entity, "_async_write_ha_state"):
            # Test stub Entity.async_write_ha_state does not invoke _async_write_ha_state.
            self._async_write_ha_state()
        self.async_write_ha_state()
    @callback
    def _on_push(self, kind: str, payload: Any = None) -> None:
        if kind not in _PUSH_KINDS:
            return
        if kind == "prop" and payload is not None:
            if payload not in self._refs:
                return
            if not self._optimistic:
                prev_snap = self._last_snap
                if self._unchanged_or_update():
                    return
                self._write_or_coalesce(kind, prev_snap)
                return
        elif kind == "event":
            if self._handle_event(payload):
                self._safe_write_ha_state()
            return
        elif kind == "avail" and not self._sorted_refs:
            avail = self.available
            if self._last_snap is not None and avail == self._last_snap[0]:
                return
            self._last_snap = _SNAP_AVAIL if avail is True else (_SNAP_UNAVAIL if avail is False else (avail,))
            self._safe_write_ha_state()
            return
        elif kind in ("avail", "device", "prop") and self._sorted_refs and not self._optimistic:
            prev_snap = self._last_snap
            if self._unchanged_or_update():
                return
            self._write_or_coalesce(kind, prev_snap)
            return
        prev_snap = self._last_snap
        snap = self._state_snapshot()
        # Forced full refresh (kind == "display") and ref-less diagnostic entities always write;
        # prop/avail/device pushes skip no-op writes.
        if kind in ("avail", "device", "prop") and self._last_snap is not None and snap == self._last_snap:
            return
        self._last_snap = snap
        self._write_or_coalesce(kind, prev_snap)
    def _handle_event(self, ev: Any) -> bool:
        return False
    @property
    def available(self) -> bool:
        return self.rt.available(self.did)
    # ---- helpers

    @property
    def desc_opts(self) -> dict[str, Any]:
        return getattr(self.desc, "options", None) or {}
    def has(self, role: str) -> bool:
        return role_ref(self.desc, role) is not None
    def pv(self, role: str = "value") -> Any:
        ref = role_ref(self.desc, role)
        if ref is None:
            return None
        return self._value(*ref)
    def pv_bool(self, role: str = "value") -> bool | None:
        return safe_bool(self.pv(role))
    def pv_float(self, role: str = "value") -> float | None:
        return safe_float(self.pv(role))
    def pv_describe(self, role: str = "value") -> str | None:
        v = self.pv(role)
        return None if v is None else self.describe(role, v)
    def vlist_descriptions(self, role: str = "value") -> list[str]:
        return [d for _, d in self.vlist(role)]
    def init_temperature_range(self, entity_cls: Any, desc: Any, *, with_step: bool = False) -> None:
        """Configure HA temperature unit and optional min/max/step from *desc*."""
        from homeassistant.const import UnitOfTemperature

        unit = UnitOfTemperature.FAHRENHEIT if desc.unit == "°F" else UnitOfTemperature.CELSIUS
        if entity_cls is not None:
            from ._platform_helpers import set_temperature_unit

            set_temperature_unit(self, entity_cls, unit)
        else:
            self._attr_native_temperature_unit = unit
        tr = self.desc_opts.get("temp_range")
        if isinstance(tr, (list, tuple)) and len(tr) >= 2:
            tmin, tmax = safe_float(tr[0]), safe_float(tr[1])
            if tmin is not None and tmax is not None:
                self._attr_min_temp, self._attr_max_temp = tmin, tmax
            if with_step and len(tr) > 2 and tr[2]:
                tstep = safe_float(tr[2])
                if tstep is not None and tstep > 0:
                    self._attr_target_temperature_step = tstep
    async def async_restore_last_value(self, role: str = "value") -> str | None:
        """Return the last persisted HA state string when the cached prop value is None."""
        if self.pv(role) is not None:
            return None
        get_last = getattr(self, "async_get_last_state", None)
        if not callable(get_last):
            return None
        last = await get_last()
        if last is None or last.state in (None, "unknown", "unavailable"):
            return None
        return str(last.state)
    def vlist(self, role: str = "value") -> list[tuple[Any, str]]:
        ref = role_ref(self.desc, role)
        if ref is None:
            return []
        lst = self.rt.value_list(self.did, *ref)
        if lst:
            return lst
        vals = self.desc_opts.get("values")
        if role == "value" and isinstance(vals, Mapping):
            return [(k, str(v)) for k, v in vals.items()]
        return []
    def _spec_prop(self, ref: tuple[int, int]) -> Any | None:
        spec_for = getattr(getattr(self.rt, "hub", None), "spec_for", None)
        spec = spec_for(self.did) if callable(spec_for) else None
        return spec.prop(*ref) if spec is not None else None
    def role_prop(self, role: str) -> Any | None:
        """Return the MIoT spec property object for *role*, or None if unavailable."""
        ref = role_ref(self.desc, role)
        return self._spec_prop(ref) if ref is not None else None
    def prange(self, role: str) -> tuple[float, float, float | None] | None:
        """(min, max, step) of a role's spec value range, if the spec has one."""
        p = self.role_prop(role)
        r = getattr(p, "value_range", None)
        if r is None:
            return None
        rmin, rmax = safe_float(r.min), safe_float(r.max)
        if rmin is None or rmax is None:
            return None
        rstep = safe_float(r.step) if r.step else None
        return rmin, rmax, (rstep if rstep is not None and rstep > 0 else None)
    def _value_labels_bundle(
        self,
    ) -> tuple[list[tuple[Any, str]], list[str], dict[Any, str], dict[str, str], dict[str, Any]]:
        """Compute and cache ``(pairs, option_labels, val_map, str_map, rev_map)`` for ``value``."""
        rt = getattr(self, "rt", None)
        has_custom_vl = "value_list" in getattr(rt, "__dict__", {}) if rt is not None else True
        hub = getattr(rt, "hub", None)
        spec_for = getattr(hub, "spec_for", None)
        spec_obj = spec_for(self.did) if (not has_custom_vl and callable(spec_for)) else None
        tr = self.desc_opts.get("value_labels")
        cached = self._enum_cache
        if spec_obj is not None:
            if cached is not None and cached[0] is spec_obj and (cached[1] is tr or cached[1] == tr):
                return cached[2], cached[3], cached[4], cached[5], cached[6]
            lst = self.vlist("value")
            cache_key: Any = spec_obj
        else:
            lst = self.vlist("value")
            cache_key = tuple(lst)
            if cached is not None and cached[0] == cache_key and (cached[1] is tr or cached[1] == tr):
                return cached[2], cached[3], cached[4], cached[5], cached[6]
        if not lst:
            self._enum_cache = (cache_key, tr, *_EMPTY_LABEL_BUNDLE)
            return _EMPTY_LABEL_BUNDLE
        tr_key = (
            tuple(
                (k, str(v))
                for k, v in sorted(tr.items(), key=lambda kv: (type(kv[0]).__name__, str(kv[0])))
            )
            if isinstance(tr, Mapping)
            else None
        )
        try:
            bundle = _cached_label_bundle(tuple(lst), tr_key)
        except TypeError:
            bundle = _build_label_bundle_uncached(lst, tr if isinstance(tr, Mapping) else None)
        self._enum_cache = (cache_key, tr, *bundle)
        return bundle
    def _enum_label_of(self, value: Any) -> str | None:
        pairs, _opts, val_map, str_map, _rev = self._value_labels_bundle()
        if not pairs:
            return None
        if isinstance(value, Hashable):
            hit = val_map.get(value)
            if hit is not None:
                return hit
        if not isinstance(value, bool) and isinstance(value, (int, str)):
            hit = str_map.get(str(value))
            if hit is not None:
                return hit
        return _match_value_label(pairs, value)
    # Value labels in the user's language (display only; rules use spec text)
    def labels(self, role: str = "value") -> list[tuple[Any, str]]:
        if role == "value":
            return list(self._value_labels_bundle()[0])
        lst = self.vlist(role)
        if not lst:
            return []
        rvl = self.desc_opts.get("role_value_labels")
        tr = rvl.get(role) if isinstance(rvl, Mapping) else None
        if isinstance(tr, Mapping):
            raw = [(v, str(_map_get(tr, v, d))) for v, d in lst]
        else:
            raw = [(v, str(d)) for v, d in lst]
        return _disambiguate_labels(raw)
    def label_of(self, role: str, value: Any) -> str | None:
        if role == "value":
            return self._enum_label_of(value)
        return _match_value_label(self.labels(role), value)
    def lookup_label(self, role: str, label: str) -> Any:
        if role == "value":
            rev = self._value_labels_bundle()[4]
            want = label.strip().lower()
            if want in rev:
                return rev[want]
            return self.lookup(role, label)
        found, v = _find_value_by_text(self.labels(role), label)
        return v if found else self.lookup(role, label)
    def describe(self, role: str, value: Any) -> str | None:
        return _match_value_label(self.vlist(role), value)
    def lookup(self, role: str, description: str) -> Any:
        found, v = _find_value_by_text(self.vlist(role), description)
        if found:
            return v
        raise ValueError(f"{description!r} is not a valid option")
    def _coerce_for_role_write(self, ref: tuple[int, int], value: Any) -> Any:
        p = self._spec_prop(ref)
        if p is None:
            return value
        try:
            return coerce_value(p, value, clamp=True)
        except Exception:
            return value
    async def async_set_roles(self, values: Mapping[str, Any]) -> None:
        out: dict[tuple[int, int], Any] = {}
        for role, v in values.items():
            ref = role_ref(self.desc, role)
            if ref is not None:
                out[ref] = self._coerce_for_role_write(ref, v)
        if not out:
            return
        token = self._show_optimistic(out)
        try:
            await self.rt.async_set(self.did, out)
        finally:
            # success: the cache has the written value now; failure: back to what the
            # device has (the error still reaches the caller)
            if token is not None:
                self._end_optimistic(token)
    def _shown(self, ref: tuple[int, int], value: Any, *, coerced: bool = False) -> Any:
        """``value`` as the cache would hold it after the write (same type and units)."""
        p = self._spec_prop(ref)
        if p is None or not getattr(p, "readable", True):
            return value
        try:
            val = value if coerced else self._coerce_for_role_write(ref, value)
            return decode_value(p, val)
        except Exception:
            return value
    def _show_optimistic(self, out: Mapping[tuple[int, int], Any]) -> object | None:
        shown = {
            ref: self._shown(ref, v, coerced=True)
            for ref, v in out.items()
            if ref in self._refs
        }
        if not shown:
            return None
        token = object()
        opt = dict(self._optimistic or {})
        for ref, v in shown.items():
            opt[ref] = (v, token)
        self._optimistic = opt
        self._write_now()
        return token
    def _end_optimistic(self, token: object) -> None:
        opt = self._optimistic
        if not opt:
            return
        left = {ref: hit for ref, hit in opt.items() if hit[1] is not token}
        if len(left) == len(opt):
            return
        self._optimistic = left or None
        self._write_now()
    def _write_now(self) -> None:
        if getattr(self, "hass", None) is None:
            return
        snap = self._state_snapshot()
        if self._last_snap is not None and snap == self._last_snap:
            return
        self._last_snap = snap
        self._safe_write_ha_state()
    async def async_run_action(self, role: str, params: Iterable[Any] = ()) -> Any:
        ref = (getattr(self.desc, "actions", None) or {}).get(role)
        if ref is None:
            return None
        return await self.rt.async_action(self.did, int(ref.siid), int(ref.aiid), tuple(params))
    def action(self, role: str) -> Any:
        return (getattr(self.desc, "actions", None) or {}).get(role)
    def has_action(self, role: str) -> bool:
        return self.action(role) is not None


class EntityManager:
    """Turns hub devices into entities, adding new ones as devices appear."""
    __slots__ = (
        "__dict__",
        "rt",
        "_adders",
        "_pending",
        "known",
        "by_device",
        "descs",
        "objects",
        "_built",
        "_row_tpl_cache",
        "_shared_row_tpls",
        "_model_desc_cache",
        "_model_desc_inflight",
        "_dinfo",
        "_reg_idx_reg",
        "_reg_idx_buckets",
        "_reg_idx_len",
        "_reg_idx_del_len",
        "_disabled_descs_dids",
        "_did_reg_cache",
        "_did_reg_cache_sig",
        "_did_add_locks",
        "_known_by_did",
    )
    def __init__(self, rt: UniHomeRuntime) -> None:
        self.rt = rt
        self._adders: dict[str, tuple[Callable[[list[Entity]], None], EntityFactory]] = {}
        # descriptions waiting for their platform module to be set up
        self._pending: dict[str, list[tuple[Any, Any, bool]]] = {}
        self.known: set[str] = set()
        self._known_by_did: dict[str, set[str]] = {}
        self.by_device: dict[str, int] = {}
        self.descs: dict[str, list[Any]] = {}        # did -> active descriptions (disabled descs derived lazily)
        self.objects: dict[str, Entity] = {}         # unique id -> entity object
        # did -> the inputs of the last complete build; a repeat call with the same inputs adds nothing
        self._built: dict[str, tuple[Any, ...]] = {}
        self._row_tpl_cache: dict[str, tuple[tuple[Any, ...], Any, bool, tuple[Any, ...]]] = {}
        self._shared_row_tpls: dict[tuple[tuple[int, ...], int], tuple[tuple[Any, ...], Any, tuple[Any, ...]]] = {}
        self._model_desc_cache: dict[tuple[Any, ...], tuple[Any, Any, tuple[Any, ...]]] = {}
        self._model_desc_inflight: dict[tuple[Any, ...], asyncio.Future[tuple[Any, ...] | None]] = {}
        self._dinfo: dict[str, Any] | None = None    # device info shared while one device's entities are made
        self._reg_idx_reg: Any = None
        self._reg_idx_buckets: dict[str, list[Any]] | None = None
        self._reg_idx_len: int = -1
        self._reg_idx_del_len: int = -1
        self._disabled_descs_dids: set[str] = set()
        self._did_reg_cache: dict[str, list[Any]] = {}
        self._did_reg_cache_sig: tuple[int, int, int] | None = None
        self._did_add_locks: dict[str, asyncio.Lock] = {}

    def invalidate_reg_cache(self) -> None:
        """Clear cached EntityRegistry index and per-DID registry entry lookups."""
        self._reg_idx_reg = None
        self._reg_idx_buckets = None
        self._reg_idx_len = -1
        self._reg_idx_del_len = -1
        self._did_reg_cache.clear()
        self._did_reg_cache_sig = None
    def invalidate_did_reg_cache(self, did: str) -> None:
        """Drop cached EntityRegistry entries for *did*."""
        self._did_reg_cache.pop(did, None)
    def trim_caches(self, *, panel_active: bool = False) -> None:
        """Release transient model templates and idle panel row caches."""
        self._model_desc_cache.clear()
        self.invalidate_reg_cache()
        if not panel_active:
            self._row_tpl_cache.clear()
            self._shared_row_tpls.clear()
    @contextmanager
    def _one_device(self) -> Iterator[None]:
        """Entities made inside share one DeviceInfo per device (same content, one object)."""
        outer = self._dinfo
        if outer is None:
            self._dinfo = {}
        try:
            yield
        finally:
            if outer is None:
                self._dinfo = None
    def device_info_for(self, info: Any) -> Any:
        cache = self._dinfo
        if cache is None:
            return self.rt.device_info(info)
        got = cache.get(info.did)
        if got is None:
            got = cache[info.did] = self.rt.device_info(info)
        return got
    def forget(self, did: str) -> list[Entity]:
        """Drop everything known about ``did``; returns its live entity objects."""
        descs = self.descs.pop(did, [])
        had_disabled = did in self._disabled_descs_dids
        self._disabled_descs_dids.discard(did)
        known_uids = self._known_by_did.pop(did, None)
        self.by_device.pop(did, None)
        self._built.pop(did, None)
        self._row_tpl_cache.pop(did, None)
        self._did_reg_cache.pop(did, None)
        lock = self._did_add_locks.get(did)
        if lock is not None and not lock.locked():
            self._did_add_locks.pop(did, None)
        ents: list[Entity] = []
        drop_uids: set[str] = {f"{did}_{d.key}" for d in descs}
        if known_uids:
            drop_uids.update(known_uids)
        elif had_disabled:
            prefix = f"{did}_"
            other_dids = set(self.descs) | set(self._known_by_did) | set(self.by_device)
            other_prefixes = tuple(f"{o}_" for o in other_dids if o != did and o.startswith(prefix))
            for u in self.known:
                if not u.startswith(prefix):
                    continue
                if other_prefixes and u.startswith(other_prefixes):
                    continue
                obj = self.objects.get(u)
                if obj is not None and getattr(obj, "did", did) != did:
                    continue
                drop_uids.add(u)
        for uid in drop_uids:
            self.known.discard(uid)
            ent = self.objects.get(uid)
            if ent is not None and getattr(ent, "did", did) == did:
                self.objects.pop(uid, None)
                ents.append(ent)
        for platform, items in list(self._pending.items()):
            kept = [p for p in items if getattr(p[0][1], "did", None) != did]
            if kept:
                self._pending[platform] = kept
            else:
                self._pending.pop(platform, None)
        return ents
    def resolved_entity_state(
        self, did: str, desc: Any, platform: str, reg: Any = None
    ) -> tuple[str | None, bool]:
        """Resolve ``(entity_id, disabled)`` preferring live HA registry state over defaults."""
        uid = f"{did}_{desc.key}"
        ent = self.objects.get(uid)
        eid = getattr(ent, "entity_id", None) if ent is not None else None
        disabled = bool(getattr(desc, "disabled", False))
        if reg is not None and (
            callable(getattr(reg, "async_get_entity_id", None))
            or callable(getattr(reg, "async_get", None))
        ):
            try:
                reg_eid = eid or reg.async_get_entity_id(platform, DOMAIN, uid)
                if reg_eid:
                    eid = reg_eid
                    reg_entry = reg.async_get(reg_eid)
                    if reg_entry is not None:
                        disabled = getattr(reg_entry, "disabled_by", None) is not None
            except Exception:
                pass
        return eid, disabled
    def _all_descs_for_ui(self, did: str) -> tuple[Any, ...]:
        """Return active + lazily re-derived disabled ``EntityDesc``s for UI/admin views."""
        active = list(self.descs.get(did, ()))
        if did not in self._disabled_descs_dids:
            return tuple(active)
        derived: list[Any] = []
        info = self.rt.hub.device(did)
        spec = self.rt.hub.spec_for(did)
        model = str(getattr(info, "model", "") or "") if info is not None else ""
        is_zh = str(getattr(self.rt, "language", "") or "").lower().startswith("zh")
        hide_ns = bool(self.rt.option("hide_non_standard", True))
        overrides = getattr(self.rt.hub, "overrides", None)
        if info is not None and spec is not None and model:
            gw_check = getattr(self.rt, "has_gateway_root", None)
            has_gw = bool(callable(gw_check) and gw_check(did))
            key = (
                id(spec),
                id(overrides),
                model,
                str(getattr(info, "protocol", "") or ""),
                hide_ns,
                str(getattr(self.rt, "language", "") or ""),
                has_gw,
                did.startswith("lumi."),
                did.startswith("blt."),
            )
            hit = self._model_desc_cache.get(key)
            if hit is not None and hit[0] is spec and hit[1] is overrides:
                derived = list(hit[2])
        if not derived and spec is not None:
            with contextlib.suppress(Exception):
                from unihome.core.entities import build_entities

                raw = list(build_entities(spec, model, overrides, hide_non_standard=hide_ns))
                derived = _sanitize_desc_names(raw, is_zh=is_zh)
        if not derived and info is not None and model:
            with contextlib.suppress(Exception):
                proto = str(getattr(info, "protocol", "") or "").lower()
                if is_zigbee_or_lumi_device(model, proto, did):
                    from unihome.transports.gateway_root.converters.zigbee import entities_for as zigbee_entities_for

                    derived = _sanitize_desc_names(list(zigbee_entities_for(model)), is_zh=is_zh)
                elif proto == "ble" or did.startswith("blt."):
                    from unihome.ble import catalog as ble_catalog

                    derived = _sanitize_desc_names(list(ble_catalog.ble_entities(model)), is_zh=is_zh)
        if derived:
            if info is not None:
                derived = _apply_split_names(info, derived)
            derived = list(self.rt.apply_display(did, derived))
            if self.rt.option("link_stats") and info is not None:
                derived = [*derived, *link_descs(info)]
            active_by_key = {getattr(d, "key", None): d for d in active}
            seen: set[Any] = set()
            merged: list[Any] = []
            for d in derived:
                k = getattr(d, "key", None)
                seen.add(k)
                merged.append(active_by_key.get(k, d))
            for d in active:
                if getattr(d, "key", None) not in seen:
                    merged.append(d)
            return tuple(merged)
        return tuple(active)
    def find_desc(self, did: str, keys: str | Iterable[str]) -> Any | None:
        """Find one ``EntityDesc`` for *did* matching any key/unique_id in *keys* (including disabled descs)."""
        wanted = {keys} if isinstance(keys, str) else set(keys)
        prefix = f"{did}_"
        norm = {k[len(prefix):] if isinstance(k, str) and k.startswith(prefix) else k for k in wanted}
        wanted |= norm
        for d in self.descs.get(did, ()):
            if getattr(d, "key", None) in wanted:
                return d
        if did in self._disabled_descs_dids:
            for d in self._all_descs_for_ui(did):
                if getattr(d, "key", None) in wanted:
                    return d
        return None
    def entity_rows(self, did: str, *, _ent_reg: Any = None) -> list[dict[str, Any]]:
        """Panel rows: the core description plus HA ``entity_id`` and safe MIoT metadata."""
        reg = _ent_reg
        if reg is None:
            try:
                from homeassistant.helpers import entity_registry as er

                hass = getattr(self.rt, "hass", None)
                if hass is not None:
                    reg = er.async_get(hass)
            except Exception:
                reg = None
        use_reg = reg is not None and (
            callable(getattr(reg, "async_get_entity_id", None))
            or callable(getattr(reg, "async_get", None))
        )
        spec = None
        try:
            spec = self.rt.hub.spec_for(did)
        except Exception:
            spec = None

        descs = self._all_descs_for_ui(did)
        has_custom_vl = "value_list" in getattr(self.rt, "__dict__", {})
        cached = self._row_tpl_cache.get(did)
        if (
            not has_custom_vl
            and cached is not None
            and cached[0] == descs
            and cached[1] is spec
            and cached[2] is False
        ):
            entries = cached[3]
        else:
            shared_hit = None
            skey: tuple[tuple[int, ...], int] | None = None
            if not has_custom_vl:
                skey = (tuple(id(d) for d in descs), id(spec))
                got_shared = self._shared_row_tpls.get(skey)
                if got_shared is not None and got_shared[0] == descs and got_shared[1] is spec:
                    shared_hit = got_shared[2]
            if shared_hit is not None:
                entries = shared_hit
                self._row_tpl_cache[did] = (descs, spec, False, entries)
            else:
                built_entries: list[Any] = []
                for d in descs:
                    opts = getattr(d, "options", None) or {}
                    platform = effective_platform(d) or kind_str(d.platform)
                    is_disabled_default = bool(getattr(d, "disabled", False))
                    static_tpl: dict[str, Any] = {
                        "key": d.key,
                        "platform": platform,
                        "name": d.name,
                        "primary": bool(getattr(d, "primary", False)),
                        "device_class": d.device_class,
                        "unit": d.unit,
                    }
                    cat = opts.get("entity_category")
                    if cat:
                        static_tpl["entity_category"] = cat
                    sg = opts.get("settings_group")
                    if sg:
                        static_tpl["settings_group"] = sg
                    if opts.get("hidden_default"):
                        static_tpl["hidden"] = True

                    props = getattr(d, "props", None) or {}
                    ref = props.get("value") or props.get("on") or next(iter(props.values()), None)
                    has_value_ref = ref is not None
                    siid = 0
                    piid = 0
                    if has_value_ref:
                        siid, piid = int(ref.siid), int(ref.piid)
                        static_tpl["siid"] = siid
                        static_tpl["piid"] = piid
                        lst: list[tuple[Any, str]] = []
                        prop = None
                        if spec is not None and not has_custom_vl:
                            try:
                                prop = spec.prop(siid, piid)
                                if prop is not None and getattr(prop, "value_list", None):
                                    lst = [(i.value, i.description) for i in prop.value_list]
                            except Exception:
                                lst = []
                        else:
                            try:
                                lst = list(self.rt.value_list(did, siid, piid) or ())
                            except Exception:
                                lst = []
                        if not lst and isinstance(opts.get("values"), Mapping):
                            lst = [(k, str(v)) for k, v in opts["values"].items()]
                        if lst:
                            vlabels = opts.get("value_labels")
                            pairs = [
                                (
                                    v,
                                    str(_map_get(vlabels, v, lbl)) if isinstance(vlabels, Mapping) else str(lbl),
                                )
                                for v, lbl in lst[:50]
                                if isinstance(v, (str, int, bool)) or (isinstance(v, float) and math.isfinite(v))
                            ]
                            choices = [{"v": v, "l": text} for v, text in _disambiguate_labels(pairs)]
                            if choices:
                                static_tpl["choices"] = choices
                        if platform == "number" and spec is not None:
                            try:
                                if prop is None:
                                    prop = spec.prop(siid, piid)
                                vr = getattr(prop, "value_range", None) if prop is not None else None
                                if vr is not None:
                                    vmin = float(vr.min)
                                    vmax = float(vr.max)
                                    vstep = float(vr.step) if getattr(vr, "step", None) else 1.0
                                    if math.isfinite(vmin) and math.isfinite(vmax) and math.isfinite(vstep):
                                        static_tpl["vrange"] = [vmin, vmax, vstep]
                            except Exception:
                                pass

                    actions = getattr(d, "actions", None) or {}
                    aref = actions.get("press") or next(iter(actions.values()), None)
                    if aref is not None and ("siid" not in static_tpl or platform == "button"):
                        static_tpl["siid"] = int(aref.siid)
                        static_tpl["aiid"] = int(aref.aiid)
                        if platform == "button":
                            static_tpl.pop("piid", None)

                    built_entries.append((d, d.key, platform, is_disabled_default, has_value_ref, siid, piid, static_tpl))
                entries = tuple(built_entries)
                if not has_custom_vl and skey is not None:
                    self._shared_row_tpls[skey] = (descs, spec, entries)
                    self._row_tpl_cache[did] = (descs, spec, False, entries)

        out = []
        display_row_fn = self.rt.display_row
        value_fn = self.rt.value
        reg_arg = reg if use_reg else None
        feat_as_cfg = feature_enabled(self.rt, "feature_settings_as_config")
        for d, _uid, platform, _is_disabled_default, has_value_ref, siid, piid, static_tpl in entries:
            eid, disabled = self.resolved_entity_state(did, d, platform, reg_arg)
            row = dict(static_tpl)
            if (
                feat_as_cfg
                and not row.get("entity_category")
                and row.get("settings_group") == "feature"
                and platform not in ("sensor", "binary_sensor", "event")
            ):
                row["entity_category"] = "config"
            if "choices" in static_tpl:
                row["choices"] = list(static_tpl["choices"])
            if "vrange" in static_tpl:
                row["vrange"] = list(static_tpl["vrange"])
            row["entity_id"] = eid
            row["disabled"] = disabled
            if reg_arg is not None and eid:
                with contextlib.suppress(Exception):
                    reg_e = reg_arg.async_get(eid)
                    if reg_e is not None:
                        if getattr(reg_e, "hidden_by", None) is not None:
                            row["hidden"] = True
                        else:
                            row.pop("hidden", None)
            disp = display_row_fn(did, d)
            if disp is not None:
                row["display"] = disp
            if has_value_ref and (eid is None or disabled):
                try:
                    val = value_fn(did, siid, piid)
                except Exception:
                    val = None
                if isinstance(val, (bool, int)) or (isinstance(val, float) and math.isfinite(val)):
                    row["cur_val"] = val
            out.append(row)
        return out
    def entity_cur_vals(self, did: str, *, _ent_reg: Any = None) -> dict[str, Any]:
        """Return ``{entity_key: cur_val}`` for disabled/hidden entities using cached row templates."""
        cached = self._row_tpl_cache.get(did)
        if cached is None:
            return {}
        entries = cached[3]
        reg = _ent_reg
        if reg is None:
            try:
                from homeassistant.helpers import entity_registry as er

                reg = er.async_get(self.rt.hass)
            except Exception:
                reg = None
        use_reg = bool(reg is not None and callable(getattr(reg, "async_get_entity_id", None)))
        reg_arg = reg if use_reg else None
        value_fn = self.rt.value
        vals: dict[str, Any] = {}
        for d, uid, platform, _is_disabled_default, has_value_ref, siid, piid, _tpl in entries:
            if not has_value_ref:
                continue
            eid, disabled = self.resolved_entity_state(did, d, platform, reg_arg)
            if eid is None or disabled:
                try:
                    val = value_fn(did, siid, piid)
                except Exception:
                    val = None
                if isinstance(val, (bool, int)) or (isinstance(val, float) and math.isfinite(val)):
                    vals[uid] = val
        return vals
    async def _descriptions(self, did: str) -> list[Any]:
        info = self.rt.hub.device(did)
        spec = self.rt.hub.spec_for(did)
        if spec is None and info is not None:
            spec = await self.rt.hub.ensure_spec(did)
        model = str(getattr(info, "model", "") or "") if info is not None else ""
        is_ir = False
        if model:
            from unihome.core.entities import is_ir_remote_model

            is_ir = bool(is_ir_remote_model(model))
        rt_dict = getattr(self.rt, "__dict__", {})
        hub_dict = getattr(self.rt.hub, "__dict__", {})
        cacheable = (
            info is not None
            and spec is not None
            and bool(model)
            and not is_ir
            and "localize" not in rt_dict
            and "entities" not in hub_dict
        )
        is_zh = str(getattr(self.rt, "language", "") or "").lower().startswith("zh")
        hide_ns = bool(self.rt.option("hide_non_standard", True))
        is_router = ".router." in model.lower() or "minet" in model.lower()

        async def _build_descs() -> list[Any]:
            san = _sanitize_desc_names(
                await self.rt.localize(did, await self._raw_descriptions(did)),
                is_zh=is_zh,
            )
            return _promote_useful_vendor_descs(san, hide_non_standard=hide_ns, is_router=is_router)

        if cacheable:
            overrides = getattr(self.rt.hub, "overrides", None)
            gw_check = getattr(self.rt, "has_gateway_root", None)
            has_gw = bool(callable(gw_check) and gw_check(did))
            key = (
                id(spec),
                id(overrides),
                model,
                str(getattr(info, "protocol", "") or ""),
                hide_ns,
                str(getattr(self.rt, "language", "") or ""),
                has_gw,
                did.startswith("lumi."),
                did.startswith("blt."),
            )
            hit = self._model_desc_cache.get(key)
            if hit is not None and hit[0] is spec and hit[1] is overrides:
                descs = list(hit[2])
            else:
                inflight = self._model_desc_inflight.get(key)
                if inflight is not None:
                    res = await asyncio.shield(inflight)
                    if res is not None:
                        descs = list(res)
                    else:
                        descs = await _build_descs()
                else:
                    fut: asyncio.Future[tuple[Any, ...] | None] = asyncio.get_running_loop().create_future()
                    self._model_desc_inflight[key] = fut
                    try:
                        localized = await _build_descs()
                        frozen = tuple(_freeze_desc(d) for d in localized)
                        self._model_desc_cache[key] = (spec, overrides, frozen)
                        if not fut.done():
                            fut.set_result(frozen)
                        descs = list(frozen)
                    except BaseException:
                        if not fut.done():
                            fut.set_result(None)
                        raise
                    finally:
                        self._model_desc_inflight.pop(key, None)
        else:
            descs = await _build_descs()
        descs = _apply_split_names(info, descs)
        return self.rt.apply_display(did, descs)

    async def _raw_descriptions(self, did: str) -> list[Any]:
        from unihome.core.customizes.store import _shipped, _use_rodata

        if not _use_rodata() and _shipped.cache_info().currsize == 0:
            exec_job = getattr(self.rt.hass, "async_add_executor_job", None)
            if callable(exec_job):
                await exec_job(_shipped)
            else:
                await asyncio.to_thread(_shipped)
        if self.rt.option("hide_non_standard", True):
            descs = list(await self.rt.hub.entities(did))
        else:
            # show vendor-namespace entities too: same rules, nothing disabled for being non-standard
            await self.rt.hub.ensure_spec(did)
            spec = self.rt.hub.spec_for(did)
            if spec is None:
                descs = []
            else:
                from unihome.core.entities import build_entities

                info = self.rt.hub.device(did)
                descs = list(build_entities(spec, info.model if info else "",
                                            getattr(self.rt.hub, "overrides", None),
                                            hide_non_standard=False))
        info = self.rt.hub.device(did)
        if info is not None:
            from unihome.core.entities import EntityDesc, Platform, PropRef, ir_remote_desc, is_ir_remote_model

            model = str(getattr(info, "model", "") or "")
            model_low = model.lower()
            proto = str(getattr(info, "protocol", "") or "").lower()
            is_gw_prefix = model_low.startswith(
                ("lumi.gateway.", "aqara.gateway.", "xiaomi.gateway.", "aqara.hub.")
            )
            is_zg = bool(
                model
                and not is_gw_prefix
                and is_zigbee_or_lumi_device(model, proto, did)
            )
            is_ble = bool(not is_gw_prefix and (proto == "ble" or did.startswith("blt.")))
            if is_zg or is_ble:
                from unihome.transports.gateway_root.converters import catalog as xg3_catalog

                if not xg3_catalog.is_loaded():
                    exec_job = getattr(self.rt.hass, "async_add_executor_job", None)
                    if callable(exec_job):
                        await exec_job(xg3_catalog.load)
                    else:
                        await asyncio.to_thread(xg3_catalog.load)
            if is_zg:
                from unihome.transports.gateway_root.converters.zigbee import entities_for as zigbee_entities_for

                zg_descs = zigbee_entities_for(model)
                if not descs and zg_descs:
                    descs = list(zg_descs)
                elif zg_descs and not any(
                    d.platform == Platform.SENSOR and getattr(d, "device_class", None) == "battery"
                    for d in descs
                ):
                    bat = next(
                        (d for d in zg_descs if d.platform == Platform.SENSOR and d.device_class == "battery"),
                        None,
                    )
                    if bat is not None:
                        descs.append(copy.copy(bat))

            if is_ble:
                from unihome.ble import catalog as ble_catalog

                ble_descs = ble_catalog.ble_entities(model) if model else []
                if not ble_descs:
                    spec = self.rt.hub.spec_for(did)
                    is_lock_spec = (
                        spec is not None
                        and getattr(getattr(spec, "urn", None), "name", None) == "lock"
                    )
                    if (model and ".lock." in model_low) or is_lock_spec:
                        default_lock_fn = getattr(ble_catalog, "default_ble_lock_entities", None)
                        if callable(default_lock_fn):
                            ble_descs = list(default_lock_fn())
                if not descs and ble_descs:
                    descs = [copy.copy(d) for d in ble_descs]
                elif ble_descs:
                    spec = self.rt.hub.spec_for(did)
                    seen_keys = {d.key for d in descs}
                    existing_dc = {
                        (d.platform, getattr(d, "device_class", None))
                        for d in descs
                        if getattr(d, "device_class", None) in _BLE_DEDUP_DCS
                    }
                    existing_props = {
                        (r.siid, r.piid)
                        for d in descs
                        for r in (getattr(d, "props", None) or {}).values()
                    }
                    for bd in ble_descs:
                        if bd.key in seen_keys:
                            continue
                        dc = getattr(bd, "device_class", None)
                        if dc in _BLE_DEDUP_DCS and (bd.platform, dc) in existing_dc:
                            continue
                        bd_refs = tuple((getattr(bd, "props", None) or {}).values())
                        if spec is not None and bd_refs:
                            spec_props = [spec.prop(r.siid, r.piid) for r in bd_refs]
                            if all(sp is not None for sp in spec_props):
                                if any((r.siid, r.piid) in existing_props for r in bd_refs):
                                    continue
                                if all(
                                    not sp.readable and not sp.notifiable and not sp.writable
                                    for sp in spec_props
                                ):
                                    continue
                        descs.append(copy.copy(bd))
                        seen_keys.add(bd.key)
                        if dc in _BLE_DEDUP_DCS:
                            existing_dc.add((bd.platform, dc))
                        for r in bd_refs:
                            existing_props.add((r.siid, r.piid))

            if is_ir_remote_model(model) and not any(d.platform == Platform.REMOTE for d in descs):
                descs.insert(0, ir_remote_desc(info.name or "IR Remote"))
            gw_check = getattr(self.rt, "has_gateway_root", None)
            has_gw = bool(callable(gw_check) and gw_check(did))
            mgl03_hit = False
            if is_gw_prefix or has_gw:
                from unihome.transports.gateway_root.converters.mgl03 import (
                    PROP_ALARM_TRIGGER,
                    is_mgl03,
                    mgl03_entities,
                )

                mgl03_hit = is_mgl03(model)
                if mgl03_hit:
                    seen_keys = {d.key for d in descs}
                    has_alarm = any(d.platform == Platform.ALARM_CONTROL_PANEL for d in descs)
                    if has_alarm:
                        for idx, d in enumerate(descs):
                            if d.platform == Platform.ALARM_CONTROL_PANEL and "trigger" not in (d.props or {}):
                                cloned = copy.copy(d)
                                cloned.props = dict(d.props or {})
                                cloned.props["trigger"] = PropRef(*PROP_ALARM_TRIGGER)
                                descs[idx] = cloned
                    claimed_props = {
                        (r.siid, r.piid) for d in descs for r in (getattr(d, "props", None) or {}).values()
                    }
                    for extra in mgl03_entities():
                        if extra.key in seen_keys:
                            continue
                        if extra.platform == Platform.ALARM_CONTROL_PANEL and has_alarm:
                            continue
                        if extra.platform == Platform.SWITCH:
                            ref = extra.props.get("on")
                            if ref is not None and (ref.siid, ref.piid) in claimed_props:
                                continue
                        descs.append(extra)
            if (mgl03_hit or has_gw) and not any(d.key == "gateway_mqtt" for d in descs):
                descs.append(EntityDesc(
                    platform=Platform.BINARY_SENSOR,
                    key="gateway_mqtt",
                    name="Gateway MQTT",
                    siid=0,
                    device_class="connectivity",
                    options={"diagnostic": "gateway_mqtt", "entity_category": "diagnostic"},
                ))
            if model:
                try:
                    from unihome.core.customizes.store import load_customizes

                    cz = load_customizes()
                    mopts = cz.model_options(model)
                    stat_key = mopts.get("stat_power_cost_key")
                    if isinstance(stat_key, str) and stat_key.strip():
                        attrs = mopts.get("sensor_attributes") or ()
                        if isinstance(attrs, str):
                            attrs = [x.strip() for x in attrs.split(",") if x.strip()]
                        skey = stat_key.split(",", 1)[0].strip()
                        stype = str(mopts.get("stat_power_cost_type") or ("stat_day" if skey == "powerCost" else "stat_day_v3"))
                        eopts = cz.entity_options(model)
                        existing_keys = {d.key for d in descs}
                        for attr_key, label in (("power_cost_today", "Today Power Cost"), ("power_cost_month", "Month Power Cost")):
                            if (not attrs or attr_key in attrs) and attr_key not in existing_keys:
                                ratio = safe_float((eopts.get(attr_key) or {}).get("value_ratio"))
                                if ratio is None or ratio == 0.0:
                                    ratio = 0.01 if stype == "stat_day_v3" else 0.001
                                descs.append(EntityDesc(
                                    platform=Platform.SENSOR,
                                    key=attr_key,
                                    name=label,
                                    siid=0,
                                    device_class="energy",
                                    unit="kWh",
                                    options={
                                        "state_class": "total_increasing",
                                        "cloud_stat": attr_key,
                                        "stat_key": skey,
                                        "stat_type": stype,
                                        "value_ratio": float(ratio),
                                    },
                                ))
                    if is_lumi_motion_model(model_low):
                        raw_mt = mopts.get("occupancy_timeout", mopts.get("motion_timeout"))
                        if (
                            isinstance(raw_mt, (int, float))
                            and not isinstance(raw_mt, bool)
                            and math.isfinite(raw_mt)
                            and raw_mt > 0
                        ):
                            mt_val = float(max(raw_mt, 90.0) if raw_mt == 60 else raw_mt)
                        else:
                            mt_val = 90.0
                    else:
                        mt_val = None
                    for idx, d in enumerate(descs):
                        if (
                            d.platform == Platform.BINARY_SENSOR
                            and getattr(d, "device_class", None) in ("motion", "occupancy")
                            and "motion_timeout" not in (getattr(d, "options", None) or {})
                        ):
                            cloned = copy.copy(d)
                            cloned.options = {**(getattr(d, "options", None) or {}), "motion_timeout": mt_val}
                            descs[idx] = cloned
                except Exception:
                    pass
        return descs
    @callback
    def register(self, platform: str, add: Callable[[list[Entity]], None], factory: EntityFactory) -> None:
        self._adders[platform] = (add, factory)
        pend = self._pending.pop(platform, None)
        if pend:
            with self._one_device():
                ents = [e for p in pend if (e := self._make(factory, *p)) is not None]
            for e in ents:
                self.objects[getattr(e, "_attr_unique_id", None) or e.unique_id] = e
            if ents:
                add(ents)
    @staticmethod
    def _make(factory: EntityFactory, rt_info: tuple[Any, Any], desc: Any, use_dev: bool) -> Entity | None:
        try:
            return factory(rt_info[0], rt_info[1], desc, use_dev)
        except Exception:
            _LOG.exception("bad entity %s", getattr(desc, "key", "?"))
            return None
    def _build_inputs(self, did: str, info: Any) -> tuple[Any, ...] | None:
        """Everything that decides which entities a build of ``did`` yields (names and other
        text do not: an entity that is already known is never touched again). None while the
        spec is not here yet (unless catalog descs were built without a spec), so a spec
        that arrives later still adds its entities."""
        rt = self.rt
        spec = rt.hub.spec_for(did)
        if spec is None and not any(
            d.key != SPEC_MISSING_KEY
            and (getattr(d, "options", None) or {}).get("diagnostic") != "link"
            for d in self.descs.get(did, ())
        ):
            return None
        raw = (rt.entry.options or {}).get("display")
        shown = ()
        if isinstance(raw, Mapping) and raw:
            prefix = f"{did}_"
            shown = tuple(sorted((str(k), repr(v)) for k, v in raw.items() if str(k).startswith(prefix)))
        link_stats = bool(rt.option("link_stats"))
        extra = getattr(info, "extra", None)
        raw_rssi = extra.get("rssi") if isinstance(extra, Mapping) else None
        rssi = (
            link_stats
            and isinstance(raw_rssi, (int, float))
            and not isinstance(raw_rssi, bool)
            and math.isfinite(raw_rssi)
        )
        raw_splits = extra.get("split_names") if isinstance(extra, Mapping) else None
        splits_sig = tuple(sorted(_normalize_split_names(info).items())) if isinstance(raw_splits, Mapping) and raw_splits else ()
        return (spec, getattr(rt.hub, "overrides", None), info.model, rssi, bool(rt.option("hide_non_standard", True)),
                link_stats, shown, splits_sig)
    @staticmethod
    def _same_inputs(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
        # the spec and the customizes are compared by identity: a new object is a new build
        return a[0] is b[0] and a[1] is b[1] and a[2:] == b[2:]
    def _did_registry_entries(self, ent_reg: Any, did: str) -> list[Any]:
        """Return UniHome EntityRegistry entries for ``did`` without O(E_total) scans per device."""
        entities_obj = getattr(ent_reg, "entities", None)
        deleted_obj = getattr(ent_reg, "deleted_entities", None)
        cur_len = len(entities_obj) if isinstance(entities_obj, Sized) else -1
        cur_del = len(deleted_obj) if isinstance(deleted_obj, Sized) else -1
        sig = (id(ent_reg), cur_len, cur_del)
        if sig == self._did_reg_cache_sig and cur_len >= 0 and did in self._did_reg_cache:
            return list(self._did_reg_cache[did])
        if sig != self._did_reg_cache_sig:
            self._did_reg_cache.clear()
            self._did_reg_cache_sig = sig

        prefix = f"{did}_"
        dev_reg: Any = None
        dev_entry: Any = None
        if getattr(self.rt, "hass", None) is not None:
            try:
                from homeassistant.helpers import device_registry as dr

                dev_reg = dr.async_get(self.rt.hass)
                dev_entry = _util.get_device_by_did(
                    dev_reg, did, getattr(self.rt.entry, "entry_id", None)
                )
            except Exception:
                dev_reg = None
                dev_entry = None
        if hasattr(entities_obj, "get_entries_for_device_id") and dev_entry is not None:
            try:
                from homeassistant.helpers import entity_registry as er

                res = [
                    reg_e
                    for reg_e in er.async_entries_for_device(
                        ent_reg, dev_entry.id, include_disabled_entities=True
                    )
                    if getattr(reg_e, "platform", "") == DOMAIN
                    and str(getattr(reg_e, "unique_id", "") or "").startswith(prefix)
                ]
                if cur_len >= 0:
                    self._did_reg_cache[did] = res
                return list(res)
            except Exception:
                pass

        buckets = self._reg_idx_buckets
        if (
            buckets is None
            or self._reg_idx_reg is not ent_reg
            or cur_len < 0
            or cur_len != self._reg_idx_len
            or cur_del != self._reg_idx_del_len
        ):
            buckets = {}
            for reg_e in _util.iter_entity_entries(ent_reg):
                if getattr(reg_e, "platform", "") != DOMAIN:
                    continue
                ruid = str(getattr(reg_e, "unique_id", "") or "")
                if "_" not in ruid:
                    continue
                buckets.setdefault(ruid.split("_", 1)[0], []).append(reg_e)
            self._reg_idx_reg = ent_reg
            self._reg_idx_buckets = buckets
            self._reg_idx_len = cur_len
            self._reg_idx_del_len = cur_del
        bucket = buckets.get(did.split("_", 1)[0])
        if not bucket:
            res = []
        else:
            known_dids = set(self.descs) | set(self._known_by_did) | set(self.by_device)
            if dev_reg is not None:
                for d_entry in getattr(getattr(dev_reg, "devices", None), "values", lambda: ())():
                    for ident in getattr(d_entry, "identifiers", ()) or ():
                        if isinstance(ident, tuple) and len(ident) == 2 and ident[0] == DOMAIN:
                            known_dids.add(str(ident[1]))
            other_prefixes = tuple(f"{o}_" for o in known_dids if o != did and o.startswith(prefix))
            res = []
            for reg_e in bucket:
                ruid = str(getattr(reg_e, "unique_id", "") or "")
                if not ruid.startswith(prefix):
                    continue
                reg_dev_id = getattr(reg_e, "device_id", None)
                if dev_entry is not None and reg_dev_id is not None:
                    if reg_dev_id != dev_entry.id:
                        continue
                elif reg_dev_id is not None and dev_reg is not None:
                    reg_dev = dev_reg.async_get(reg_dev_id)
                    if reg_dev is not None:
                        dev_dids = {
                            str(ident[1])
                            for ident in (getattr(reg_dev, "identifiers", ()) or ())
                            if isinstance(ident, tuple) and len(ident) == 2 and ident[0] == DOMAIN
                        }
                        if dev_dids and did not in dev_dids:
                            continue
                elif other_prefixes and ruid.startswith(other_prefixes):
                    continue
                obj = self.objects.get(ruid)
                if obj is not None and getattr(obj, "did", did) != did:
                    continue
                res.append(reg_e)
        if cur_len >= 0:
            self._did_reg_cache[did] = res
        return list(res)
    def _remove_reg_entry(self, ent_reg: Any, did: str, reg_e: Any) -> None:
        eid = reg_e.entity_id
        ent_reg.async_remove(eid)
        self._did_reg_cache.pop(did, None)
        if self._reg_idx_reg is ent_reg and self._reg_idx_buckets is not None:
            bucket = self._reg_idx_buckets.get(did.split("_", 1)[0])
            if bucket:
                self._reg_idx_buckets[did.split("_", 1)[0]] = [
                    x for x in bucket if getattr(x, "entity_id", None) != eid
                ]
            entities_obj = getattr(ent_reg, "entities", None)
            deleted_obj = getattr(ent_reg, "deleted_entities", None)
            if isinstance(entities_obj, Sized):
                self._reg_idx_len = len(entities_obj)
            if isinstance(deleted_obj, Sized):
                self._reg_idx_del_len = len(deleted_obj)
            self._did_reg_cache_sig = (id(ent_reg), self._reg_idx_len, self._reg_idx_del_len)
    async def async_add_device(self, did: str) -> int:
        lock = self._did_add_locks.get(did)
        if lock is None:
            lock = self._did_add_locks[did] = asyncio.Lock()
        async with lock:
            return await self._async_add_device_locked(did)
    async def _async_add_device_locked(self, did: str) -> int:
        info = self.rt.hub.device(did)
        if info is None or did in self.rt.excluded:
            return 0
        inputs = self._build_inputs(did, info)
        done = self._built.get(did)
        if inputs is not None and done is not None and self._same_inputs(done, inputs):
            return 0       # a second call for the same device (device event plus add_all): nothing new
        urn_shifted = (
            did.startswith("haier:")
            and inputs is not None
            and done is not None
            and getattr(done[0], "urn", None) != getattr(inputs[0], "urn", None)
        )
        if urn_shifted:
            for old_ent in self.forget(did):
                rem = getattr(old_ent, "async_remove", None)
                if callable(rem):
                    with contextlib.suppress(Exception):
                        await rem(force_remove=True)
            refreshed = getattr(self.rt, "_refreshed", None)
            if isinstance(refreshed, set):
                refreshed.discard(did)
        try:
            descs = await self._descriptions(did)
        except Exception:
            _LOG.exception("cannot build entities for %s", did)
            return 0
        if not descs and self.rt.hub.spec_for(did) is None:
            # Keep devices whose MIoT spec failed to resolve visible via a diagnostic entity.
            descs = [spec_missing_desc()]
        if self.rt.option("link_stats"):
            descs = [*descs, *link_descs(info)]
        if did in getattr(self.rt, "bridge_only", ()):
            kept_descs = [
                desc
                for desc in descs
                if effective_platform(desc) is not None and not getattr(desc, "disabled", False)
            ]
            self.descs[did] = kept_descs
            self._built[did] = self._build_inputs(did, info)
            self.by_device[did] = 0
            return 0
        did_entries: list[Any] | None = None
        if descs and self.rt.hub.spec_for(did) is not None:
            model_l = (info.model or "").lower()
            is_router = ".router." in model_l or "minet" in model_l
            if is_router:
                try:
                    from homeassistant.helpers import entity_registry as er

                    ent_reg = er.async_get(self.rt.hass)
                    router_entries = self._did_registry_entries(ent_reg, did)
                    did_entries = router_entries
                    if router_entries:
                        valid_uids = {f"{did}_{d.key}": d for d in descs}
                        removed_stale = False
                        for reg_e in router_entries:
                            ruid = str(getattr(reg_e, "unique_id", "") or "")
                            if ruid not in valid_uids:
                                self._remove_reg_entry(ent_reg, did, reg_e)
                                removed_stale = True
                        if removed_stale:
                            dis = er.RegistryEntryDisabler.INTEGRATION
                            for reg_e in router_entries:
                                ruid = str(getattr(reg_e, "unique_id", "") or "")
                                d_match = valid_uids.get(ruid)
                                if (
                                    d_match is not None
                                    and d_match.disabled
                                    and getattr(reg_e, "disabled_by", None) is None
                                ):
                                    ent_reg.async_update_entity(reg_e.entity_id, disabled_by=dis)
                except Exception:
                    _LOG.debug("router entity cleanup skipped for %s", did, exc_info=True)
            elif not any(d.key == SPEC_MISSING_KEY for d in descs):
                try:
                    from homeassistant.helpers import entity_registry as er

                    ent_reg = er.async_get(self.rt.hass)
                    did_entries = self._did_registry_entries(ent_reg, did)
                    if did_entries:
                        prefix = f"{did}_"
                        valid_pairs = {
                            (f"{prefix}{d.key}", plat)
                            for d in descs
                            if (plat := effective_platform(d)) is not None
                        }
                        claimed_props: set[tuple[int, int]] | None = None
                        claimed_actions: set[tuple[int, int]] | None = None
                        force_prune = urn_shifted or did.startswith("haier:")
                        pruned_uids: set[str] = set()
                        for reg_e in did_entries:
                            ruid = str(getattr(reg_e, "unique_id", "") or "")
                            reg_domain = str(
                                getattr(reg_e, "domain", None)
                                or str(getattr(reg_e, "entity_id", "")).split(".", 1)[0]
                            )
                            if (ruid, reg_domain) in valid_pairs:
                                continue
                            if force_prune:
                                self._remove_reg_entry(ent_reg, did, reg_e)
                                if ruid:
                                    pruned_uids.add(ruid)
                                continue
                            suffix = ruid[len(prefix):]
                            m = _ORPHAN_SUFFIX_RE.fullmatch(suffix)
                            if m:
                                if claimed_props is None:
                                    claimed_props = {
                                        (r.siid, r.piid)
                                        for d in descs
                                        for r in (getattr(d, "props", None) or {}).values()
                                    }
                                if (int(m.group(1)), int(m.group(2))) in claimed_props:
                                    self._remove_reg_entry(ent_reg, did, reg_e)
                                    if ruid:
                                        pruned_uids.add(ruid)
                                    continue
                            mb = _ORPHAN_BUTTON_RE.fullmatch(suffix)
                            if mb:
                                if claimed_actions is None:
                                    claimed_actions = {
                                        (a.siid, a.aiid)
                                        for d in descs
                                        for a in (getattr(d, "actions", None) or {}).values()
                                    }
                                if (int(mb.group(1)), int(mb.group(2))) in claimed_actions:
                                    self._remove_reg_entry(ent_reg, did, reg_e)
                                    if ruid:
                                        pruned_uids.add(ruid)
                        if pruned_uids:
                            did_entries = [
                                e for e in did_entries if str(getattr(e, "unique_id", "") or "") not in pruned_uids
                            ]
                            known_did = self._known_by_did.get(did)
                            for ruid in pruned_uids:
                                self.known.discard(ruid)
                                if known_did is not None:
                                    known_did.discard(ruid)
                                self.objects.pop(ruid, None)
                except Exception:
                    _LOG.debug("superseded entity cleanup skipped for %s", did, exc_info=True)
        if did_entries is None and getattr(self.rt, "hass", None) is not None and any(
            getattr(d, "disabled", False) for d in descs
        ):
            with contextlib.suppress(Exception):
                from homeassistant.helpers import entity_registry as er

                ent_reg = er.async_get(self.rt.hass)
                did_entries = self._did_registry_entries(ent_reg, did)
        reg_by_uid: dict[str, Any] = {}
        if did_entries:
            for reg_e in did_entries:
                ruid = str(getattr(reg_e, "unique_id", "") or "")
                if ruid:
                    reg_by_uid[ruid] = reg_e
        by_platform: dict[str, list[Entity]] = {}
        primary_done = any(
            bool(getattr(d, "primary", False))
            and (getattr(d, "options", None) or {}).get("entity_category") not in ("config", "diagnostic")
            for d in self.descs.get(did, ())
        )
        added = 0
        with self._one_device():
            for desc in descs:
                platform = effective_platform(desc)
                if platform is None:
                    continue  # a platform this HA build has no module for
                uid = f"{did}_{desc.key}"
                opts = getattr(desc, "options", None) or {}
                is_aux = opts.get("entity_category") in ("config", "diagnostic")
                is_prim = bool(getattr(desc, "primary", False)) and not is_aux
                if uid in self.known:
                    primary_done = primary_done or is_prim
                    continue
                is_disabled_default = bool(getattr(desc, "disabled", False))
                reg_e = reg_by_uid.get(uid)
                if is_disabled_default:
                    self._disabled_descs_dids.add(did)
                user_enabled = reg_e is not None and getattr(reg_e, "disabled_by", None) is None
                already_disabled_in_reg = (
                    is_disabled_default
                    and reg_e is not None
                    and getattr(reg_e, "disabled_by", None) is not None
                )
                has_split = bool(opts.get("split_name"))
                use_dev = is_prim and not has_split and not primary_done
                primary_done = primary_done or is_prim
                self.known.add(uid)
                self._known_by_did.setdefault(did, set()).add(uid)
                if not is_disabled_default or user_enabled:
                    self.descs.setdefault(did, []).append(desc)
                if already_disabled_in_reg:
                    continue
                if platform in self._adders:
                    ent = self._make(self._adders[platform][1], (self.rt, info), desc, use_dev)
                    if ent is not None:
                        ent_uid = getattr(ent, "_attr_unique_id", uid)
                        self.objects[ent_uid] = ent
                        by_platform.setdefault(platform, []).append(ent)
                        added += 1
                else:
                    self._pending.setdefault(platform, []).append(((self.rt, info), desc, use_dev))
                    added += 1
        for platform, ents in by_platform.items():
            self._adders[platform][0](ents)
        self.by_device[did] = self.by_device.get(did, 0) + added
        if added:
            self._row_tpl_cache.pop(did, None)
        after = self._build_inputs(did, info)
        if after is not None and (inputs is None or self._same_inputs(inputs, after)):
            self._built[did] = after             # (inputs that moved during the build are not trusted)
        return added


async def async_setup_platform_entities(hass: Any, entry: Any, async_add_entities: Any,
                                        platform: str, factory: EntityFactory,
                                        *, esphome: bool = False) -> None:
    """Shared ``async_setup_entry`` body of every platform module."""
    rt: UniHomeRuntime = entry.runtime_data
    rt.manager.register(platform, async_add_entities, factory)
    if esphome:
        esp_enabled_fn = getattr(rt, "is_esphome_enabled", None)
        if not callable(esp_enabled_fn) or esp_enabled_fn():
            from .bridges.esphome import async_setup_esphome_entities

            await async_setup_esphome_entities(hass, entry, async_add_entities, platform)
