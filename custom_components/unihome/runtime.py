"""Per-config-entry runtime: owns the stack, fans bus pushes out to entities and the panel."""
from __future__ import annotations



import asyncio
import collections
import contextlib
import copy  # noqa: F401
import gc
import inspect
import logging
import math
import random  # noqa: F401
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError  # noqa: F401
from homeassistant.helpers.dispatcher import async_dispatcher_send  # noqa: F401

from unihome.core.device_classify import APPLIANCE_DID_PREFIXES, MAINS_OCCUPANCY_MODELS

from . import _util
from .core import badge as bdg  # noqa: F401
from .core import display as disp
from .core import filters as flt
from .core import stack_adapter as sa
from .const import (  # noqa: F401
    DATA_YAML_OPTIONS,
    DEFAULT_FEATURES,
    DOMAIN,
    LOG_BUFFER,
    MESH_GATEWAY_MODEL_TOKENS,
    PANEL_URL_PATH,
    PUSH_COALESCE_S,
    fast_copy,
    hidden_tabs_from_options,
    merge_yaml_options,
    merged_options,
)
from .driver_registry import DRIVER_REGISTRY
from .entity import EntityManager, UniHomeEntity, effective_platform  # noqa: F401
from .core.latency_store import async_load_seeds, async_save_seeds
from .core.redact import scrub
from .core.supervisor import ISSUE_LOGIN, Supervisor  # noqa: F401
from .core import vrf_poll as _vrf_poll  # noqa: F401

if TYPE_CHECKING:
    from unihome.ble.router_ssh_proxy import RouterBleProxyManager
HISTORY = 60                 # latency samples kept per path (panel sparkline)
SAMPLE_S = 10.0              # how often a latency sample is taken while the panel is open
HEAVY_PROP_TTL_S = 300.0     # min refresh interval (s) for cached heavy router/diagnostic props
FAST_OCCUPANCY_POLL_S = 5.0  # fast sync cadence (s) for unpushed mains-powered occupancy sensors
FAST_LAN_POLL_ACTIVE_S = 5.0  # burst local UDP cadence (s) after writes/changes on non-push miio_lan devices
FAST_LAN_POLL_STEADY_S = 15.0  # steady local UDP cadence (s) for confirmed non-push mains miio_lan devices
FAST_LAN_POLL_BURST_WINDOW_S = 30.0  # duration (s) to stay at active cadence after write/change
_SLEEPY_CLOUD_POLL_INTERVAL_S = 600.0  # periodic cloud_http cooldown (s) for sleepy Wi-Fi / cloud-only blt.* devices without push
_MAINS_OCCUPANCY_MODELS = MAINS_OCCUPANCY_MODELS
_OCCUPANCY_PROP_NAMES = frozenset({
    "occupancy-status",
    "presence-status",
    "occupancy",
    "motion-state",
})
_MAINS_OCCUPANCY_FALLBACK_KEY: dict[str, tuple[int, int]] = {
    "ainice.sensor_occupy.rd": (3, 4),
}
_ROUTER_HEAVY_PROPS = frozenset({(2, 20), (2, 24)})
LOCAL_KINDS = frozenset({"xiaomihub", "gateway_root", "central_mips", "miio_lan", "esphome_mesh", "ble"})
_MIGRATION_SOURCE_DOMAINS = frozenset({"xiaomi_home", "xiaomi_miot", "xiaomi_gateway3"})
_CONFIGURATION_URL = f"homeassistant://{PANEL_URL_PATH}"
_LOG = logging.getLogger(__name__)
_MISSING = object()
def _is_xiaomi_cloud_did(did: str) -> bool:
    """Return True strictly for Xiaomi Cloud MIoT device IDs (numeric, ``blt.``, ``ir.``, C2C ``x.``)."""
    return bool(did) and ":" not in did and (did.isdigit() or did.startswith(("blt.", "ir.", "x.")))
_AI_UNSET = object()
_SGCC_UNSET = object()
_VIDEO_UNSET = object()
_BASE_ENTITY_ON_PUSH = UniHomeEntity._on_push
_FLEX_PROP_NAME_RE = re.compile(r"flex[-_]?switch|flex[-_]?mode|intel+igent[-_]?switch|lingdong")
_FLEX_DESC_RE = re.compile(r"灵动|凌动|flex\s*switch", re.I)
_FLEX_ON_VAL_RE = re.compile(r"^(?:on|open|enable|enabled|开启|打开|开|是)$", re.I)
_DIGIT_RE = re.compile(r"\d+")
_ZH_EXTRA = {
    "Today Power Cost": "今日用电量",
    "Month Power Cost": "本月用电量",
    "Gateway MQTT": "网关 MQTT 连接",
    "Gateway Alarm": "网关警戒",
    "Gateway Buzzer": "网关蜂鸣器",
    "Gateway LED": "网关指示灯",
    "Battery": "电池电量",
    "Battery low": "低电量",
    "Chip temperature": "芯片温度",
    "Action": "按键事件",
}
_APPLIANCE_PREFIXES = APPLIANCE_DID_PREFIXES
_BRIDGED_PROTOCOLS = frozenset({
    "homeconnect",
    "haier",
    "haier_lan",
    "daikin",
    "gree",
    "midea",
    "webostv",
    "apple_tv",
    "sonos",
})
_MESH_GATEWAY_MODEL_TOKENS = MESH_GATEWAY_MODEL_TOKENS
_BRAND_TRANSPORT_PREFIXES = frozenset(
    key for key, spec in DRIVER_REGISTRY.items() if spec.module_path.startswith("unihome.platforms.")
)
def find_switch_flex_prop(spec: Any, model: str = "") -> tuple[int, int, Any] | None:
    """Return ``(siid, piid, target_value)`` for enabling flex mode on a relay/wall switch."""
    if spec is None:
        return None
    urn_name = str(getattr(getattr(spec, "urn", None), "name", "") or "").lower()
    ml = (model or "").lower()
    if urn_name != "switch" and not any(tok in ml for tok in (".switch.", ".relay.", ".ctrl_")):
        return None
    services = getattr(spec, "services", None) or {}
    for svc in services.values():
        props = getattr(svc, "properties", None) or {}
        for p in props.values():
            if not getattr(p, "writable", False):
                continue
            p_norm = str(getattr(p, "name", "") or "").replace("_", "-").lower()
            p_desc = str(getattr(p, "description", "") or "")
            vlist = getattr(p, "value_list", None) or ()
            siid = int(getattr(p, "siid", getattr(svc, "siid", 0)))
            piid = int(getattr(p, "piid", 0))
            if _FLEX_PROP_NAME_RE.search(p_norm) or _FLEX_DESC_RE.search(p_desc):
                if getattr(p, "is_bool", False) or str(getattr(p, "format", "")).lower() == "bool":
                    return (siid, piid, True)
                if vlist:
                    for item in vlist:
                        if _FLEX_DESC_RE.search(str(getattr(item, "description", "") or "")):
                            return (siid, piid, item.value)
                    for item in vlist:
                        if _FLEX_ON_VAL_RE.match(str(getattr(item, "description", "") or "").strip()):
                            return (siid, piid, item.value)
            elif p_norm in ("mode", "switch-mode", "button-mode") and vlist:
                for item in vlist:
                    if _FLEX_DESC_RE.search(str(getattr(item, "description", "") or "")):
                        return (siid, piid, item.value)
    return None
DeviceCb = Callable[[str, Any], None]
_MAJOR_PLATFORMS = (
    "climate",
    "water_heater",
    "humidifier",
    "fan",
    "cover",
    "media_player",
    "alarm_control_panel",
)
_APPLIANCE_HINTS = (
    "dishwasher",
    "washer",
    "dryer",
    "fridge",
    "freezer",
    "oven",
    "hood",
    "cooker",
    "health-pot",
    "health_pot",
    "water-purifier",
    "waterpuri",
    "fish-tank",
    "fishbowl",
    "kettle",
    "coffee",
    "sterilizer",
    "pet-feeder",
    "litter-box",
    "timer",
)
_NATIVE_CLASSIFY_TALLY_FN: Any = _MISSING


def _get_native_classify_tally() -> Any:
    global _NATIVE_CLASSIFY_TALLY_FN
    if _NATIVE_CLASSIFY_TALLY_FN is _MISSING:
        try:
            from unihome.core.native import get_native_core

            _NATIVE_CLASSIFY_TALLY_FN = getattr(get_native_core(), "classify_and_tally_device_py", None)
        except Exception:
            _NATIVE_CLASSIFY_TALLY_FN = None
    return _NATIVE_CLASSIFY_TALLY_FN


def classify_and_tally_device(
    model: str, urn: str, ent_rows: Sequence[Mapping[str, Any]]
) -> tuple[str, dict[str, int]]:
    """Single-pass Rust device category classifier + entity-group tally with Python fallback."""
    fn = _get_native_classify_tally()
    if fn is not None and (not ent_rows or type(ent_rows[0]) is dict):
        try:
            return fn(model or "", urn or "", ent_rows)
        except Exception:
            pass
    return _infer_device_category_py(model, urn, ent_rows), disp.tally_entity_groups(ent_rows)


def _infer_device_category(model: str, urn: str, ent_rows: Sequence[Mapping[str, Any]]) -> str:
    fn = _get_native_classify_tally()
    if fn is not None and (not ent_rows or type(ent_rows[0]) is dict):
        try:
            return str(fn(model or "", urn or "", ent_rows)[0])
        except Exception:
            pass
    return _infer_device_category_py(model, urn, ent_rows)


def _infer_device_category_py(model: str, urn: str, ent_rows: Sequence[Mapping[str, Any]]) -> str:
    """Infer a canonical panel device category without letting config/indicator entities hijack it."""
    active_main = [
        er for er in ent_rows
        if er.get("entity_category") not in ("config", "diagnostic") and not er.get("disabled")
    ]
    primary = (
        next((er for er in active_main if er.get("primary")), None)
        or next(
            (er for er in ent_rows if er.get("primary") and er.get("entity_category") not in ("config", "diagnostic")),
            None,
        )
        or next(
            (er for er in active_main if er.get("device_class") not in ("battery", "signal_strength")),
            None,
        )
        or (active_main[0] if active_main else (ent_rows[0] if ent_rows else None))
    )
    m_low = (model or "").lower()
    u_low = (urn or "").lower()
    if (
        any(k in m_low for k in (".router.", "minet", "gateway", ".hub.", ".gw"))
        or any(k in u_low for k in (":gateway:", ":router:", ":hub:"))
    ):
        return "gateway"
    if (
        any(k in m_low for k in ("camera", ".cam", "cateye", "doorbell"))
        or any(k in u_low for k in (":camera:", ":video-doorbell:"))
        or any(e.get("platform") == "camera" for e in active_main)
    ):
        return "camera"
    if (
        ".lock." in m_low
        or ":lock:" in u_low
        or any(e.get("platform") == "lock" for e in active_main)
    ):
        return "lock"
    if (
        ".vacuum." in m_low
        or ".mop." in m_low
        or ":vacuum:" in u_low
        or ":mopping-machine:" in u_low
        or any(e.get("platform") == "vacuum" for e in active_main)
    ):
        return "vacuum"
    if (
        ":bath-heater:" in u_low
        or ":ptc-bath-heater:" in u_low
        or ".bhf_light." in m_low
        or ".bath_heater." in m_low
        or "bath-heater" in m_low
        or "bath_heater" in m_low
    ):
        return "climate"
    prim_plat = primary.get("platform") if primary else None
    if prim_plat in _MAJOR_PLATFORMS:
        return str(prim_plat)
    for plat in _MAJOR_PLATFORMS:
        if any(e.get("platform") == plat for e in active_main):
            return plat
    if (
        "plug" in m_low
        or "outlet" in m_low
        or ":outlet:" in u_low
        or ":plug:" in u_low
        or (prim_plat == "switch" and primary and primary.get("device_class") == "outlet")
    ):
        return "plug"
    if (
        any(k in m_low for k in ("occupy", "presence", "motion", "magnet", "flood", "leak", "sensor_smoke"))
        or any(
            k in u_low
            for k in (
                ":occupancy-sensor:",
                ":motion-sensor:",
                ":magnet-sensor:",
                ":submersion-sensor:",
                ":smoke-sensor:",
                ":gas-sensor:",
            )
        )
    ):
        return "binary_sensor"
    if ".remote." in m_low or ":remote-control:" in u_low:
        return "event"
    if any(k in u_low or k in m_low for k in _APPLIANCE_HINTS):
        return "other"
    if prim_plat in ("light", "switch", "sensor", "binary_sensor", "event", "button"):
        return str(prim_plat)
    return "other"
class _DidUnsub:
    __slots__ = ("_cb", "_did", "_listeners")

    def __init__(self, listeners: dict[str, tuple[DeviceCb, ...]], did: str, cb: DeviceCb) -> None:
        self._listeners = listeners
        self._did = did
        self._cb = cb

    def __call__(self) -> None:
        cur = self._listeners.get(self._did)
        if not cur:
            return
        try:
            idx = cur.index(self._cb)
        except ValueError:
            return
        nxt = cur[:idx] + cur[idx + 1:]
        if nxt:
            self._listeners[self._did] = nxt
        else:
            self._listeners.pop(self._did, None)
class _EntUnsub:
    __slots__ = ("_ent", "_listeners", "_prop_idx")

    def __init__(
        self,
        listeners: dict[str, tuple[Any, ...]],
        ent: Any,
        prop_idx: dict[str, tuple[dict[tuple[int, int], tuple[Any, ...]], tuple[Any, ...]]] | None = None,
    ) -> None:
        self._listeners = listeners
        self._ent = ent
        self._prop_idx = prop_idx

    def __call__(self) -> None:
        did = self._ent.did
        cur = self._listeners.get(did)
        if cur:
            try:
                idx = cur.index(self._ent)
            except ValueError:
                pass
            else:
                nxt = cur[:idx] + cur[idx + 1:]
                if nxt:
                    self._listeners[did] = nxt
                else:
                    self._listeners.pop(did, None)
        prop_idx = self._prop_idx
        if prop_idx is not None:
            entry = prop_idx.get(did)
            if entry is not None:
                prop_map, wild = entry
                if wild and self._ent in wild:
                    wild = tuple(x for x in wild if x is not self._ent)
                refs = getattr(self._ent, "_refs", None)
                if refs:
                    for ref in refs:
                        bucket = prop_map.get(ref)
                        if bucket and self._ent in bucket:
                            nxt_b = tuple(x for x in bucket if x is not self._ent)
                            if nxt_b:
                                prop_map[ref] = nxt_b
                            else:
                                prop_map.pop(ref, None)
                else:
                    for ref, bucket in list(prop_map.items()):
                        if self._ent in bucket:
                            nxt_b = tuple(x for x in bucket if x is not self._ent)
                            if nxt_b:
                                prop_map[ref] = nxt_b
                            else:
                                prop_map.pop(ref, None)
                if prop_map or wild:
                    prop_idx[did] = (prop_map, wild)
                else:
                    prop_idx.pop(did, None)
class LogBuffer(logging.Handler):
    """Ring buffer of recent ``unihome`` log records for the panel (scrubbed)."""

    def __init__(self, size: int = LOG_BUFFER) -> None:
        super().__init__(logging.DEBUG)
        self._rows: collections.deque[tuple[float, str, str, str]] = collections.deque(maxlen=size)
        self.listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def records(self) -> list[dict[str, Any]]:
        """Materialize log row dicts on demand from compact 4-tuples."""
        return [
            {"ts": ts, "level": lvl, "logger": log, "msg": msg}
            for ts, lvl, log, msg in self._rows
        ]

    def clear(self) -> None:
        self._rows.clear()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = scrub(record.getMessage())
        except Exception:
            msg = "(unformattable log record)"
        tup = (record.created, record.levelname.upper(), record.name, msg[:500])
        self._rows.append(tup)
        if self.listeners:
            row = {"ts": tup[0], "level": tup[1], "logger": tup[2], "msg": tup[3]}
            for cb in tuple(self.listeners):
                with contextlib.suppress(Exception):
                    cb(row)
def _gc_and_trim_os_allocator() -> dict[str, Any]:
    """Run full GC and ask the C allocator to release free pages off the event loop."""
    gc.collect()
    import ctypes
    import os
    import sys

    proc = None
    with contextlib.suppress(Exception):
        proc = ctypes.CDLL(None)

    if proc is not None:
        mallctl = getattr(proc, "mallctl", None)
        if mallctl is not None:
            with contextlib.suppress(Exception):
                mallctl.argtypes = [
                    ctypes.c_char_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_size_t,
                ]
                mallctl.restype = ctypes.c_int
                r1 = mallctl(b"arena.4096.purge", None, None, None, 0)
                r2 = mallctl(b"arena.4096.decay", None, None, None, 0)
                return {"allocator": "jemalloc", "purged": bool(r1 == 0 or r2 == 0)}

        malloc_trim = getattr(proc, "malloc_trim", None)
        if malloc_trim is not None:
            with contextlib.suppress(Exception):
                malloc_trim.argtypes = [ctypes.c_size_t]
                malloc_trim.restype = ctypes.c_int
                return {"allocator": "glibc", "purged": bool(malloc_trim(0))}

    if sys.platform.startswith("linux"):
        with contextlib.suppress(Exception):
            libc = ctypes.CDLL("libc.so.6")
            malloc_trim = getattr(libc, "malloc_trim", None)
            if malloc_trim is not None:
                malloc_trim.argtypes = [ctypes.c_size_t]
                malloc_trim.restype = ctypes.c_int
                return {"allocator": "glibc", "purged": bool(malloc_trim(0))}
        is_musl = os.path.exists("/etc/alpine-release") or any(Path("/lib").glob("ld-musl-*"))
        return {"allocator": "musl" if is_musl else "unknown", "purged": False}

    if sys.platform == "darwin":
        fn = getattr(proc, "malloc_zone_pressure_relief", None) if proc is not None else None
        if fn is None:
            with contextlib.suppress(Exception):
                libc = ctypes.CDLL("libc.dylib")
                fn = getattr(libc, "malloc_zone_pressure_relief", None)
        if fn is not None:
            with contextlib.suppress(Exception):
                fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
                fn.restype = ctypes.c_size_t
                fn(None, 0)
                return {"allocator": "darwin", "purged": True}
        return {"allocator": "darwin", "purged": False}

    return {"allocator": "unknown", "purged": False}
def _spec_loader_of(rt: Any) -> Any:
    hub_specs = getattr(getattr(rt, "hub", None), "specs", None)
    if hub_specs is not None:
        return hub_specs
    stack = getattr(rt, "stack", None)
    return getattr(stack, "spec_loader", None) or getattr(getattr(stack, "providers", None), "spec_loader", None)
def _trim_all_caches(loader: Any) -> None:
    """Release transient spec/miio2miot/derived customizes and label caches.

    Keep shipped customizes and the XG3 converter catalog warm so event-loop
    callbacks (BLE advertisement decoding, supervisor tick, and poll loop)
    never re-open bundled data files synchronously on the event loop.
    """
    trim = getattr(loader, "trim_caches", None)
    if callable(trim):
        with contextlib.suppress(Exception):
            trim()
    try:
        from unihome.core.customizes.store import clear_caches

        clear_caches()
    except Exception:
        pass
    try:
        from unihome.core.customizes import miio2miot

        miio2miot.clear_derived_caches()
    except Exception:
        pass
    try:
        from unihome.core import spec_store

        spec_store.clear_cache()
    except Exception:
        pass
    try:
        from . import entity as _ent_mod

        clear_labels = getattr(_ent_mod._cached_label_bundle, "cache_clear", None)
        if callable(clear_labels):
            clear_labels()
    except Exception:
        pass
def esphome_enabled(options: Mapping[str, Any] | None) -> bool:
    """Return True unless built-in ESPHome integration is explicitly disabled."""
    esp = (options or {}).get("esphome")
    return bool(esp.get("enabled", True)) if isinstance(esp, Mapping) else True
def _is_sleepy_or_passive_device(hub: Any, did: str, info: Any = None) -> bool:
    """Return True for sleepy/passive battery devices that cannot answer polling."""
    hub_fn = getattr(hub, "is_sleepy_or_passive_device", None)
    if callable(hub_fn):
        with contextlib.suppress(Exception):
            return bool(hub_fn(did))
    if info is None:
        dev_fn = getattr(hub, "device", None)
        info = dev_fn(did) if callable(dev_fn) else None
    spec_fn = getattr(hub, "spec_for", None)
    spec = spec_fn(did) if callable(spec_fn) else None
    if did.startswith("blt."):
        from unihome.core.device_classify import is_mains_mesh_device

        if info is None or not is_mains_mesh_device(info, spec):
            return True
    from .core.supervisor import is_sleepy_or_passive_device as _sup_sleepy

    return _sup_sleepy(info, spec)
def _sleepy_wifi_cloud_pollable(info: Any, srcs: Iterable[Any], spec: Any = None) -> bool:
    """Return True for sleepy Wi-Fi or cloud-only blt.* sensors pollable via cloud_http."""
    if info is None:
        return False
    did = str(getattr(info, "did", "") or "")
    if not did:
        return False
    src_kinds = {sa.kind_str(s) for s in (srcs or ())}
    if did.startswith("blt."):
        if "cloud_http" not in src_kinds or not (src_kinds <= {"cloud_http", "cloud_mqtt"}) or spec is None:
            return False
        from unihome.core.customizes.hints import device_hints

        from .core.supervisor import _MAINS_ACTUATOR_SERVICES

        model = str(getattr(info, "model", "") or "").strip()
        hints = None
        if model:
            allow_io = True
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                allow_io = False
            with contextlib.suppress(Exception):
                spec_arg = spec if hasattr(spec, "services") else None
                try:
                    hints = device_hints(spec_arg, model, allow_io=allow_io)
                except TypeError:
                    hints = device_hints(spec_arg, model)
        if hints is not None and bool(getattr(hints, "unreadable", False)):
            return False
        services = getattr(spec, "services", None)
        if isinstance(services, Mapping):
            svc_names = {
                str(getattr(svc, "name", "") or "").lower()
                for svc in services.values()
            }
            if svc_names & _MAINS_ACTUATOR_SERVICES:
                return False
            dev_info_siids = {
                str(getattr(svc, "siid", k))
                for k, svc in services.items()
                if str(getattr(svc, "name", "") or "").lower() == "device-information"
            }
        else:
            dev_info_siids = set()
        iter_props = getattr(spec, "iter_props", None)
        if not callable(iter_props):
            return False
        return any(
            bool(getattr(p, "readable", False))
            and str(getattr(p, "siid", "")) not in dev_info_siids
            for p in iter_props()
        )
    proto = str(getattr(info, "protocol", "") or "").strip().lower()
    if proto not in ("wifi", "cloud"):
        return False
    return "cloud_http" in src_kinds
class _CompiledFilterFallback:
    __slots__ = ("exc_cats", "homes", "inc_cats", "is_and", "is_default")

    def __init__(self, f: Mapping[str, Any]) -> None:
        self.is_default = flt.is_default(f)
        self.homes = frozenset(f.get("homes") or ())
        self.is_and = f.get("logic", "or") == "and"
        inc: list[tuple[str, frozenset[str]]] = []
        exc: list[tuple[str, frozenset[str]]] = []
        for c in flt.CATEGORIES:
            body = f.get(c) or {}
            items = body.get("items") or ()
            if not items:
                continue
            target = inc if body.get("mode") == "include" else exc
            target.append((c, frozenset(items)))
        self.inc_cats = tuple(inc)
        self.exc_cats = tuple(exc)

    def matches(self, info: Any) -> bool:
        if self.is_default:
            return True
        extra = getattr(info, "extra", None) or {}
        if self.homes:
            home = str(extra.get("home") or extra.get("home_name") or "")
            if home and home not in self.homes:
                return False
        did_val: str | None = None
        room_val: str | None = None
        conn_val: str | None = None
        model_val: str | None = None

        def _val(cat: str) -> str:
            nonlocal did_val, room_val, conn_val, model_val
            if cat == "devices":
                if did_val is None:
                    did_val = str(info.did)
                return did_val
            if cat == "rooms":
                if room_val is None:
                    room_val = str(extra.get("room") or extra.get("room_name") or "")
                return room_val
            if cat == "connection":
                if conn_val is None:
                    conn_val = flt.connection_of(info)
                return conn_val
            if model_val is None:
                model_val = str(getattr(info, "model", "") or "")
            return model_val

        if self.inc_cats:
            if self.is_and:
                if not all(_val(cat) in items for cat, items in self.inc_cats):
                    return False
            elif not any(_val(cat) in items for cat, items in self.inc_cats):
                return False
        if self.exc_cats:
            if self.is_and:
                if all(_val(cat) in items for cat, items in self.exc_cats):
                    return False
            elif any(_val(cat) in items for cat, items in self.exc_cats):
                return False
        return True
def _compile_filter_obj(f: Mapping[str, Any]) -> Any:
    compile_fn = getattr(flt, "compile_filters", None)
    if callable(compile_fn):
        return compile_fn(f)
    return _CompiledFilterFallback(f)


from .runtime_domains import (  # noqa: E402
    BleMeshOpsMixin,
    CatalogFiltersBusMixin,
    DeviceRegistryMixin,
    PanelStatusMixin,
    PollingVrfMixin,
    bind_runtime_module as _bind_runtime_domains,
)


class UniHomeRuntime(PollingVrfMixin, BleMeshOpsMixin, CatalogFiltersBusMixin, PanelStatusMixin, DeviceRegistryMixin):
    def __init__(self, hass: HomeAssistant, entry: Any, stack: Any, bus: Any, account: Any = None,
                 wizard: Any = None) -> None:
        self.hass = hass
        self.entry = entry
        self.stack = stack
        self.bus = bus
        self.hub = stack.hub
        self.hub.refresh_filter = self._active_refresh_keys
        self.account = account
        if wizard is None:
            from .core.wizard import RootWizard

            wizard = RootWizard(lambda: list(self.hub.devices.values()))
        self.wizard = wizard
        self._refreshed: set[str] = set()
        self._refreshing: set[str] = set()
        self._flex_applied: set[str] = set()
        self._flex_inflight: set[str] = set()
        self._bulk_adding: bool = False
        self._refresh_failed_at: dict[str, float] = {}
        self._heavy_read_at: dict[tuple[str, int, int], float] = {}
        self._seeds_loaded = False
        self._seed_load_task: asyncio.Task | None = None
        self.pending_region: str | None = None    # region of a running cloud login
        self.reload_scheduled = False
        self._poll_task: asyncio.Task | None = None
        self._poll_interval: int = 0
        self._poll_backoff: dict[str, tuple[int, float]] = {}
        self._sleepy_cloud_poll_at: dict[str, float] = {}
        self._fast_occ_backoff: dict[str, tuple[int, float]] = {}
        self._fast_lan_state: dict[str, dict[str, Any]] = {}
        self._fast_lan_inflight: set[str] = set()
        self.manager = EntityManager(self)
        self._scene_adder: Callable[[list[Any]], None] | None = None
        self._scene_entities: dict[str, Any] = {}
        self.logs = LogBuffer()
        self.excluded: set[str] = set()          # dids dropped by the import filters
        self.bridge_only: set[str] = set()       # dids exposed only to SmartCore bridges (no HA entities)
        self.bridge_only_eids: dict[str, list[str]] = {}
        self.started = time.time()
        self._listeners: dict[str, tuple[DeviceCb, ...]] = {}
        dom_data = getattr(hass, "data", None)
        if isinstance(dom_data, dict):
            eid_key = str(getattr(entry, "entry_id", "") or "_default")
            self._trigger_dids: dict[str, int] = (
                dom_data.setdefault(DOMAIN, {}).setdefault("_trigger_dids", {}).setdefault(eid_key, {})
            )
        else:
            self._trigger_dids = {}
        self._ent_listeners: dict[str, list[Any]] = {}
        self._ent_prop_idx: dict[str, tuple[dict[tuple[int, int], tuple[Any, ...]], tuple[Any, ...]]] = {}
        self._enable_refresh_handles: dict[str, asyncio.TimerHandle] = {}
        self._pending_props: dict[str, Any] = {}
        self._prop_notify_scheduled = False
        self._unsubs: list[Callable[[], None]] = []
        self._panel_subs: list[Callable[[dict[str, Any]], None]] = []
        self._log_cancels: list[Callable[[], None]] = []
        self._shared_log_pending: collections.deque[dict[str, Any]] | None = None
        self._shared_log_handle: asyncio.TimerHandle | None = None
        self._shared_log_cb: Callable[[dict[str, Any]], None] | None = None
        self._dirty: set[str] = set()
        self._dirty_state_only: set[str] = set()
        self._flush_handle: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task] = set()
        self._init_sem = asyncio.Semaphore(4)
        self.applied_options: dict[str, Any] = dict(entry.options)
        self.pins: dict[str, str] = {}
        self.pending_pins: dict[str, str] = {}   # stored pins whose path cannot reach yet
        self.latency_history: dict[str, collections.deque[float]] = {}
        self._sample_handle: asyncio.TimerHandle | None = None
        self._health_handle: asyncio.TimerHandle | None = None   # Path Health push
        self._trim_handle: asyncio.TimerHandle | None = None
        self._cloud_stat_handle: asyncio.TimerHandle | None = None
        self._cloud_stat_next_at: float = 0.0
        self._cloud_stats: dict[str, dict[str, Any]] = {}
        self._cloud_stat_specs: dict[str, tuple[str, str, float]] = {}
        self._cloud_stat_dates: dict[str, tuple[int, int, int]] = {}
        self._pushing_shared_log: bool = False
        self._suppress_shared_log_recursion: bool = False
        self._scene_sync_lock = asyncio.Lock()
        self._cached_version: str | None = _INTEGRATION_VERSION or _STALE_INTEGRATION_VERSION
        self._product_names: dict[str, str] = {}
        self._active_product_names: dict[tuple[bool, str], str] = {}
        self._known_catalog_models: set[str] = set()
        self._dev_reg_sig: dict[str, tuple[Any, ...]] = {}
        self._ble_checked_unknown_macs: dict[str, float] = {}
        self._product_names_loaded: bool = False
        self._product_names_warming: bool = False
        self._product_names_preload_task: asyncio.Task[Any] | None = None
        self._bridged_ha_cache: dict[str, dict[str, Any]] = {}
        self._devices_rev: int = 1
        self._ai: Any = _AI_UNSET
        self._stopped = False
        self._stop_done = False
        self._stop_lock = asyncio.Lock()
        self._stop_task: asyncio.Task[None] | None = None
        self._started_at: float = time.monotonic()
        self._local_ready_ev: asyncio.Event | None = None
        self._initial_sync_done = False
        self.last_seen: dict[str, float] = {}     # did -> wall time of its last push (link stats)
        self.supervisor = Supervisor(self, DOMAIN)
        self.reauth_started = False
        self.filters = flt.stored(entry.options)
        self._compiled_filters_src: Any = self.filters
        self._compiled_filters: Any = _compile_filter_obj(self.filters)
        self._esphome: Any = None
        if esphome_enabled(entry.options):
            self._ensure_esphome()
        self.mesh_pool: Any = getattr(stack, "mesh_pool", None)
        if self.mesh_pool is None:
            for tr in getattr(stack, "transports", None) or ():
                if getattr(tr, "pool", None) is not None and sa.kind_str(getattr(tr, "kind", "")) == "esphome_mesh":
                    self.mesh_pool = tr.pool
                    break
        self._mesh_mgr_detach: Callable[[], None] | None = None
        self._esphome_bridge: Any = None
        self._router_ble: RouterBleProxyManager | None = None
        self._ext_reg_idx: Any = None
        self._ext_reg_idx_fp: Any = None
        self._ext_reg_gen: int = 0
        if self.option("ble_ssh_proxies"):
            rble = self.router_ble
            if self.mesh_pool is not None and callable(getattr(self.mesh_pool, "set_excluded_sources", None)):
                self.mesh_pool.set_excluded_sources(rble.proxy_ids())
        self._sgcc: Any = _SGCC_UNSET
        self.sgcc_bridge: Any = None
        self._video: Any = _VIDEO_UNSET
        self._router_wan: Any = None
        self._router_wan_lock = asyncio.Lock()
        self._deferred_add_task: asyncio.Task[Any] | None = None
        self._post_trim_handle: asyncio.TimerHandle | None = None
        self._auto_trim_handle: asyncio.TimerHandle | None = None
        self._cloud_room_sync_handle: asyncio.TimerHandle | None = None
        from .core.light_groups import LightGroupManager

        self.light_groups = LightGroupManager(hass, entry, self)
        from unihome.core.customizes.store import set_user_customizes

        set_user_customizes(self.option("customizes") or {})
        from .core.device_notices import DeviceNotices

        self.notices = DeviceNotices(self)        # device added / removed notices
    # ``merged_options`` copies defaults; ``option()`` caches one merged view and
    # avoids full-dict equality when the underlying options mapping object hasn't changed,
    # checking only the requested key for in-place edits and returning fast copies.
    _opt_src: Any = None
    _opt_raw: dict[str, Any] | None = None
    _opt_yaml_src: Any = None
    _opt_yaml: dict[str, Any] | None = None
    _opt_merged: dict[str, Any] | None = None
    _stopped: bool = False
    _dirty_state_only: set[str] | None = None
    _started_at: float = 0.0
    _local_ready_ev: asyncio.Event | None = None
    _initial_sync_done: bool = True
    _STOP_TIMEOUT_S: float = 5.0
    _poll_backoff: dict[str, tuple[int, float]] | None = None
    _unpushed_poll_at: dict[str, float] | None = None
    _catchup_poll_at: dict[str, float] | None = None
    _pending_props: dict[str, Any] | None = None
    _prop_notify_scheduled: bool = False
    _reg_idx_src: Any = None
    _reg_idx_fp: tuple[int, Any] = (-1, None)
    _did_to_dev_id: dict[str, str] | None = None
    _ent_listeners: dict[str, tuple[Any, ...]] | None = None
    _ent_prop_idx: dict[str, tuple[dict[tuple[int, int], tuple[Any, ...]], tuple[Any, ...]]] | None = None
    _cloud_stat_handle: asyncio.TimerHandle | None = None
    _cloud_stats: dict[str, dict[str, Any]] | None = None
    _cloud_stat_specs: dict[str, tuple[str, str, float]] | None = None
    _product_names: dict[str, str] | None = None
    _active_product_names: dict[tuple[bool, str], str] | None = None
    _known_catalog_models: set[str] | None = None
    _dev_reg_sig: dict[str, tuple[Any, ...]] | None = None
    _ble_checked_unknown_macs: dict[str, float] | None = None
    _shared_log_pending: collections.deque[dict[str, Any]] | None = None
    _shared_log_handle: asyncio.TimerHandle | None = None
    _shared_log_cb: Callable[[dict[str, Any]], None] | None = None
    _ai: Any = None
    _smartcore: Any = None
    _router_wan: Any = None
    _product_names_loaded: bool = False
    _product_names_warming: bool = False
    _product_names_preload_task: asyncio.Task[Any] | None = None
    _esphome: Any = None
    _esphome_bridge: Any = None
    _product_names_store: Any = None
    _last_esphome_room_assign_ts: float | None = None
    _known_esphome_room_nids: set[str] | None = None
    _compiled_filters: Any = None
    _compiled_filters_src: Any = None
    _flex_applied: set[str] | None = None
    _flex_inflight: set[str] | None = None
    _bulk_adding: bool = False
    _cloud_deleted_dids: set[str] | None = None

    def _esphome_mac_owner_map(self) -> dict[str, str]:
        """Return ``{norm_colon_mac: esphome_did}`` for all local ESPHome nodes (Wi-Fi, BT, and +2 derived)."""
        owners: dict[str, str] = {}

        def _record(owner_did: str, wifi_raw: Any = "", bt_raw: Any = "") -> None:
            w_col = _util.norm_mac_colon(wifi_raw)
            b_col = _util.norm_mac_colon(bt_raw)
            eff_owner = owner_did or (f"esphome:{w_col.upper()}" if w_col else "")
            if not eff_owner:
                return
            if w_col:
                owners.setdefault(w_col, eff_owner)
                d_bt = _util.esp32_derived_bt_mac(w_col)
                if d_bt:
                    owners.setdefault(d_bt, eff_owner)
            if b_col:
                owners.setdefault(b_col, eff_owner)

        is_esp_on = (
            self.is_esphome_enabled()
            if callable(getattr(self, "is_esphome_enabled", None))
            else esphome_enabled(getattr(getattr(self, "entry", None), "options", None))
        )
        if is_esp_on:
            esp = getattr(self, "_esphome", None)
            if esp is not None and callable(getattr(esp, "node_ids", None)):
                for nid in esp.node_ids():
                    spec = esp.get_spec(nid) if callable(getattr(esp, "get_spec", None)) else None
                    dinfo = esp.device_info(nid) if callable(getattr(esp, "device_info", None)) else {}
                    w_raw = (dinfo or {}).get("mac_address") or getattr(spec, "mac", "") or ""
                    b_raw = (dinfo or {}).get("bluetooth_mac_address") or getattr(spec, "bt_mac", "") or ""
                    w_col = _util.norm_mac_colon(w_raw)
                    owner = f"esphome:{w_col.upper()}" if w_col else f"esphome:{nid}"
                    _record(owner, w_raw, b_raw)

        hass = getattr(self, "hass", None)
        if hass is not None:
            active_official_cids: set[str] = set()
            ce = getattr(hass, "config_entries", None)
            entries_fn = getattr(ce, "async_entries", None) if ce is not None else None
            if callable(entries_fn):
                with contextlib.suppress(Exception):
                    for e in entries_fn("esphome") or ():
                        eid_s = str(getattr(e, "entry_id", "") or "").strip()
                        if eid_s and getattr(e, "disabled_by", None) is None and getattr(e, "source", None) != "ignore":
                            active_official_cids.add(eid_s)
            dev_reg, _ = self._reg_lookups() if callable(getattr(self, "_reg_lookups", None)) else (None, None)
            if dev_reg is not None:
                entry_id = str(getattr(getattr(self, "entry", None), "entry_id", "") or "").strip()
                for dev in _util.iter_device_entries(dev_reg):
                    if getattr(dev, "disabled_by", None) is not None:
                        continue
                    owner_did = ""
                    is_official_dev = False
                    for ns, ident in _util.iter_pairs(getattr(dev, "identifiers", None)):
                        if ns == DOMAIN and ident.lower().startswith("esphome:"):
                            if is_esp_on and (not entry_id or entry_id in _util.device_config_entry_ids(dev)):
                                owner_did = ident
                                raw_tail = ident.split(":", 1)[1]
                                _record(owner_did, raw_tail, "")
                        elif ns == "esphome":
                            if not active_official_cids or (set(_util.device_config_entry_ids(dev)) & active_official_cids):
                                is_official_dev = True
                                w_c = _util.norm_mac_colon(ident)
                                owner_did = owner_did or (f"esphome:{w_c.upper()}" if w_c else f"esphome:{ident}")
                                _record(owner_did, ident, "")
                    if not owner_did and not is_official_dev:
                        continue
                    for ckind, cval in _util.iter_pairs(getattr(dev, "connections", None)):
                        ck = ckind.lower()
                        if ck == "mac":
                            _record(owner_did, cval, "")
                        elif ck == "bluetooth":
                            _record(owner_did, "", cval)
        return owners

    def _esphome_owned_macs(self) -> frozenset[str]:
        """Return normalized lowercase colon MACs owned by local ESPHome nodes."""
        return frozenset(self._esphome_mac_owner_map())

    def _esphome_shadow_owner(self, did: str, info: Any = None) -> str | None:
        """Return owning ``esphome:*`` DID when ``did`` is a duplicate Mijia BLE/Cloud shadow of a local ESPHome node."""
        s_did = str(did or "").strip()
        if not s_did or s_did.lower().startswith("esphome:"):
            return None
        if info is None:
            hub = getattr(self, "hub", None)
            dev_fn = getattr(hub, "device", None) if hub is not None else None
            info = dev_fn(s_did) if callable(dev_fn) else None
            if info is None:
                acct = getattr(self, "account", None)
                devs_fn = getattr(acct, "devices", None) if acct is not None else None
                if callable(devs_fn):
                    info = next((d for d in (devs_fn() or ()) if str(getattr(d, "did", "")) == s_did), None)
        proto = str(getattr(info, "protocol", "") or "").strip().lower() if info is not None else ""
        is_ble_shadow = s_did.startswith(("blt.", "ble_")) or proto in ("ble", "bt", "mesh", "ble_mesh")
        if not is_ble_shadow:
            return None
        mac = _util.norm_mac_colon(getattr(info, "mac", "") if info is not None else "")
        if not mac and s_did.startswith("ble_"):
            mac = _util.norm_mac_colon(s_did[4:])
        if not mac:
            return None
        return self._esphome_mac_owner_map().get(mac)

    def _is_esphome_shadow_device(self, did: str, info: Any = None) -> bool:
        """Return True when ``did`` is an auto-deduplicated Mijia BLE/Cloud shadow of a local ESPHome node."""
        return self._esphome_shadow_owner(did, info) is not None

    def schedule_reconcile_esphome_shadows(self) -> None:
        """Schedule background cleanup of any duplicate Mijia BLE/Cloud shadow devices."""
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop()
            self._spawn(self.async_reconcile_esphome_shadow_devices(), name="unihome_dedup_esphome_shadows")

    async def async_reconcile_esphome_shadow_devices(self) -> int:
        """Suppress and remove duplicate Mijia BLE/Cloud shadow devices matching local ESPHome nodes."""
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return 0
        owner_map = self._esphome_mac_owner_map()
        if not owner_map:
            return 0
        dev_reg, area_reg = self._reg_lookups() if callable(getattr(self, "_reg_lookups", None)) else (None, None)
        candidates: dict[str, tuple[Any, str]] = {}
        for did, info in list((getattr(getattr(self, "hub", None), "devices", None) or {}).items()):
            owner = self._esphome_shadow_owner(did, info)
            if owner:
                candidates[did] = (info, owner)
        if dev_reg is not None:
            entry_id = str(getattr(getattr(self, "entry", None), "entry_id", "") or "").strip()
            for dev in (list(_util.entries_for_config_entry(dev_reg, entry_id)) if entry_id else list(_util.iter_device_entries(dev_reg))):
                for ns, ident in _util.iter_pairs(getattr(dev, "identifiers", None)):
                    if ns == DOMAIN and ident not in candidates and not ident.lower().startswith("esphome:"):
                        owner = self._esphome_shadow_owner(ident)
                        if owner:
                            candidates[ident] = (self.hub.device(ident) if getattr(self, "hub", None) is not None else None, owner)
        if not candidates:
            return 0

        cleaned = 0
        deduped_dids: list[str] = []
        descs = getattr(getattr(self, "manager", None), "descs", None) or {}
        for shadow_did, (info, owner_did) in sorted(candidates.items()):
            if getattr(self, "_stopped", False):
                break
            was_excluded = shadow_did in self.excluded
            self.excluded.add(shadow_did)
            if getattr(self, "bridge_only", None) is not None:
                self.bridge_only.discard(shadow_did)
            if getattr(self, "bridge_only_eids", None) is not None:
                self.bridge_only_eids.pop(shadow_did, None)

            shadow_dev = self._lookup_ha_device(dev_reg, shadow_did) if dev_reg is not None else None
            if dev_reg is not None and owner_did:
                esp_dev = self._lookup_ha_device(dev_reg, owner_did)
                if esp_dev is not None and not getattr(esp_dev, "area_id", None):
                    inherit_area_id = getattr(shadow_dev, "area_id", None) if shadow_dev is not None else None
                    if not inherit_area_id and area_reg is not None and info is not None:
                        s_room = room_of(info)
                        if s_room and callable(getattr(area_reg, "async_get_or_create", None)):
                            inherit_area_id = getattr(area_reg.async_get_or_create(s_room), "id", None)
                    if inherit_area_id and callable(getattr(dev_reg, "async_update_device", None)):
                        with contextlib.suppress(Exception):
                            dev_reg.async_update_device(esp_dev.id, area_id=inherit_area_id)

            if shadow_did in descs or shadow_dev is not None:
                dropped = await self.async_drop_device(shadow_did, keep_hub_device=True)
                if dropped > 0 or shadow_dev is not None:
                    cleaned += 1
                    deduped_dids.append(shadow_did)
                    _LOG.info(
                        "Auto-deduplicated Mijia BLE/Cloud shadow device %s in favor of local ESPHome %s",
                        shadow_did,
                        owner_did,
                    )
            elif not was_excluded:
                cleaned += 1
                deduped_dids.append(shadow_did)

        if cleaned > 0 and not getattr(self, "_stopped", False):
            with contextlib.suppress(Exception):
                await self._async_sync_transport_exclusions()
            if self._has_panel_subs():
                with contextlib.suppress(Exception):
                    self._push_devices_delta_or_full(deduped_dids)
                with contextlib.suppress(Exception):
                    rows = self.transport_rows()
                    self.panel_push("status", {
                        "counts": self.counts(),
                        "transports": rows,
                        "hubs": self.hubs_payload(rows),
                        "excluded": len(self.excluded),
                    })
        return cleaned

    def _tracked_ble_macs(self) -> frozenset[str]:
        esp_owned = {m.upper() for m in self._esphome_owned_macs()}
        macs: set[str] = set()
        pool = getattr(self, "mesh_pool", None)
        if pool is not None and callable(getattr(pool, "_tracked_macs", None)):
            with contextlib.suppress(Exception):
                macs.update(str(m).strip().upper() for m in pool._tracked_macs() if m)
        for d in getattr(getattr(self, "hub", None), "devices", {}).values():
            mac = getattr(d, "mac", None)
            if mac:
                m_up = str(mac).strip().upper()
                if m_up not in esp_owned:
                    macs.add(m_up)
        macs.difference_update(esp_owned)
        return frozenset(macs)
    @property
    def router_ble(self) -> RouterBleProxyManager:
        """Return lazily instantiated SSH router BLE proxy manager."""
        mgr = getattr(self, "_router_ble", None)
        if mgr is None:
            from unihome.ble.router_ssh_proxy import RouterBleProxyManager

            cfg_dir = getattr(getattr(self.hass, "config", None), "config_dir", None)
            mgr = RouterBleProxyManager(
                self._on_router_ble_adv,
                known_hosts=sa.central_ssh_known_hosts(cfg_dir),
                tracked_macs=self._tracked_ble_macs,
            )
            mgr.set_proxies(self.option("ble_ssh_proxies") or ())
            self._router_ble = mgr
        return mgr

    @router_ble.setter
    def router_ble(self, value: RouterBleProxyManager | None) -> None:
        self._router_ble = value
    @property
    def ai(self) -> Any:
        ai = getattr(self, "_ai", _AI_UNSET)
        if ai is _AI_UNSET:
            if not getattr(self, "_stopped", False) and getattr(self, "hass", None) is not None:
                from .ai.control import attach as attach_ai

                ai = attach_ai(self.hass, self)
                self._ai = ai
                return ai
            return None
        return ai

    @ai.setter
    def ai(self, value: Any) -> None:
        self._ai = value
    @property
    def attached_ai(self) -> Any:
        ai = getattr(self, "_ai", _AI_UNSET)
        return None if ai is _AI_UNSET else ai
    @property
    def smartcore(self) -> Any:
        sc = getattr(self, "_smartcore", None)
        if sc is None and not getattr(self, "_stopped", False) and getattr(self, "hass", None) is not None:
            from .bridges.omni_bridge import SmartCoreOmniManager

            sc = SmartCoreOmniManager(self.hass, self)
            self._smartcore = sc
        return sc
    @property
    def attached_smartcore(self) -> Any:
        return getattr(self, "_smartcore", None)
    @property
    def sgcc(self) -> Any:
        hub = getattr(self, "_sgcc", _SGCC_UNSET)
        if hub is _SGCC_UNSET:
            if getattr(self, "hass", None) is None:
                return None
            from .ecosystems.sgcc_hub import SgccHub

            hub = SgccHub(self.hass, self)
            self._sgcc = hub
        return hub

    @sgcc.setter
    def sgcc(self, value: Any) -> None:
        self._sgcc = value
    @property
    def attached_sgcc(self) -> Any:
        hub = getattr(self, "_sgcc", _SGCC_UNSET)
        return None if hub is _SGCC_UNSET else hub
    @property
    def video(self) -> Any:
        mgr = getattr(self, "_video", _VIDEO_UNSET)
        if mgr is _VIDEO_UNSET:
            if getattr(self, "hass", None) is None or getattr(self, "_stopped", False):
                return None
            from .video import VideoManager

            mgr = VideoManager(self.hass, self.entry, self)
            self._video = mgr
            pending_cam = getattr(self, "_pending_camera_adder", None)
            if callable(pending_cam):
                self._pending_camera_adder = None
                mgr.attach_camera_platform(pending_cam)
            pending_sw = getattr(self, "_pending_switch_adder", None)
            if callable(pending_sw):
                self._pending_switch_adder = None
                mgr.attach_switch_platform(pending_sw)
            if float(getattr(self, "_started_at", 0.0) or 0.0) > 0.0 and not getattr(self, "_stopped", False):
                vid_cfg = self.option("video")
                if not isinstance(vid_cfg, Mapping) or vid_cfg.get("enabled", True) is not False:
                    mgr.start()
        return mgr

    @video.setter
    def video(self, value: Any) -> None:
        self._video = value
    @property
    def attached_video(self) -> Any:
        mgr = getattr(self, "_video", _VIDEO_UNSET)
        return None if mgr is _VIDEO_UNSET else mgr
    @property
    def attached_router_wan(self) -> Any:
        return getattr(self, "_router_wan", None)
    async def async_ensure_router_wan(self) -> Any:
        """Create and initially refresh the RouterWanCoordinator on demand."""
        coord = getattr(self, "_router_wan", None)
        if coord is not None or getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return coord
        lock = getattr(self, "_router_wan_lock", None)
        if lock is None:
            lock = self._router_wan_lock = asyncio.Lock()
        async with lock:
            coord = getattr(self, "_router_wan", None)
            if coord is not None or getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
                return coord
            from .ecosystems.router_wan import RouterWanCoordinator

            coord = RouterWanCoordinator(self.hass, self.entry)
            self._router_wan = coord
            try:
                await coord.async_config_entry_first_refresh()
            except Exception as err:
                _LOG.debug("router_wan initial refresh deferred: %s", err)
            return coord
    def _on_task_done(self, task: asyncio.Future[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOG.debug("runtime background task failed: %s", type(exc).__name__)

    def _spawn_gc_trim(self) -> None:
        hass = getattr(self, "hass", None)
        exec_job = getattr(hass, "async_add_executor_job", None) if hass is not None else None
        if callable(exec_job):
            res = exec_job(_gc_and_trim_os_allocator)
            if asyncio.iscoroutine(res):
                self._spawn(res, name="unihome_gc_trim")
            elif isinstance(res, asyncio.Future) or (
                hasattr(res, "add_done_callback") and inspect.isawaitable(res)
            ):
                self._tasks.add(res)
                res.add_done_callback(self._on_task_done)
    def schedule_post_setup_trim(self, delay_s: float = 5.0) -> None:
        """Debounced one-shot trim releasing transient catalog/AST caches after setup."""
        handle = getattr(self, "_post_trim_handle", None)
        if getattr(self, "_stopped", False):
            if handle is not None:
                handle.cancel()
                self._post_trim_handle = None
            return
        def_task = getattr(self, "_deferred_add_task", None)
        try:
            cur_task = asyncio.current_task()
        except RuntimeError:
            cur_task = None
        if def_task is not None and def_task is not cur_task and not def_task.done():
            return
        if handle is not None:
            handle.cancel()
            self._post_trim_handle = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if getattr(loop, "is_closed", lambda: False)():
            return
        if isinstance(delay_s, bool) or not isinstance(delay_s, (int, float)):
            eff_delay = 5.0
        else:
            raw_d = float(delay_s)
            eff_delay = max(0.1, raw_d) if math.isfinite(raw_d) and raw_d > 0.0 else 5.0

        def _run_trim() -> None:
            self._post_trim_handle = None
            if getattr(self, "_stopped", False):
                return
            _trim_all_caches(_spec_loader_of(self))
            self._spawn_gc_trim()

        self._post_trim_handle = loop.call_later(eff_delay, _run_trim)
    def trim_runtime_caches(self) -> None:
        """Trim transient integration, spec, and manager caches on the event loop."""
        _trim_all_caches(_spec_loader_of(self))
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            with contextlib.suppress(Exception):
                trim_mgr(panel_active=bool(getattr(self, "_panel_subs", None)))
    async def async_trim_memory(self) -> dict[str, Any]:
        """Release transient caches and purge free pages in the OS allocator."""
        self.trim_runtime_caches()
        hass = getattr(self, "hass", None)
        if hass is not None:
            res = await _util.run_blocking(hass, _gc_and_trim_os_allocator)
        else:
            res = await asyncio.to_thread(_gc_and_trim_os_allocator)
        return dict(res) if isinstance(res, Mapping) else {"allocator": "unknown", "purged": False}
    def _cancel_auto_trim_handle(self) -> None:
        old_handle, self._auto_trim_handle = getattr(self, "_auto_trim_handle", None), None
        if old_handle is not None:
            old_handle.cancel()
    def _on_auto_trim_timer(self) -> None:
        self._auto_trim_handle = None
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        opt = self.option("system_optimizer")
        cfg = opt if isinstance(opt, Mapping) else {}
        if not bool(cfg.get("auto_trim_enabled", True)):
            return
        self.reconfigure_auto_trim()
        if _INTEGRATION_VERSION is None and callable(getattr(self.hass, "async_add_executor_job", None)):
            self._spawn(_util.run_blocking(self.hass, integration_version), name="unihome_warm_version")
        self._spawn(
            self.async_trim_memory(),
            background=True,
            name="unihome_auto_trim",
        )
    def reconfigure_auto_trim(self) -> None:
        """Start, stop, or reschedule the periodic background memory trim timer."""
        self._cancel_auto_trim_handle()
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        opt = self.option("system_optimizer")
        cfg = opt if isinstance(opt, Mapping) else {}
        if not bool(cfg.get("auto_trim_enabled", True)):
            return
        try:
            hours = float(cfg.get("trim_interval_hours", 6))
        except (TypeError, ValueError):
            hours = 6.0
        if not math.isfinite(hours) or hours <= 0:
            hours = 6.0
        interval_s = max(60.0, min(hours, 168.0) * 3600.0)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if getattr(loop, "is_closed", lambda: False)():
            return
        self._auto_trim_handle = loop.call_later(interval_s, self._on_auto_trim_timer)
    def _cancel_cloud_room_sync_handle(self) -> None:
        old_handle, self._cloud_room_sync_handle = getattr(self, "_cloud_room_sync_handle", None), None
        if old_handle is not None:
            old_handle.cancel()
    async def _run_cloud_room_sync(self) -> None:
        acct = getattr(self, "account", None)
        inc_fn = getattr(acct, "async_refresh_devices_incremental", None) if acct is not None else None
        if acct is None or getattr(acct, "api", None) is None or not callable(inc_fn):
            return
        try:
            sync_res = await inc_fn()
        except Exception as exc:
            _LOG.debug("periodic cloud room refresh failed: %s", type(exc).__name__)
            return
        updated_rooms = sync_res.get("updated_rooms") if isinstance(sync_res, Mapping) else None
        if updated_rooms:
            await self.async_sync_cloud_rooms(updated_rooms)
        removed_dids = sync_res.get("removed_dids") if isinstance(sync_res, Mapping) else None
        if removed_dids:
            await self.async_sync_cloud_removed_devices(removed_dids)
        reconciled = (
            await self.async_reconcile_cloud_deleted_devices()
            if isinstance(sync_res, Mapping) and sync_res.get("ok")
            else 0
        )
        if removed_dids or reconciled:
            with contextlib.suppress(Exception):
                apply_fn = getattr(self, "_async_apply_account", None)
                if callable(apply_fn):
                    await apply_fn(acct)
                else:
                    await UniHomeRuntime._async_apply_account(self, acct)
    def _on_cloud_room_sync_timer(self) -> None:
        self._cloud_room_sync_handle = None
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        if getattr(getattr(self, "account", None), "api", None) is None:
            return
        self.reconfigure_cloud_room_sync()
        self._spawn(
            self._run_cloud_room_sync(),
            background=True,
            name="unihome_cloud_room_sync",
        )
    def reconfigure_cloud_room_sync(self, *, initial_delay_s: float | None = None) -> None:
        """Start, stop, or reschedule periodic Mi Home cloud room change sync (900s interval)."""
        self._cancel_cloud_room_sync_handle()
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        if getattr(getattr(self, "account", None), "api", None) is None:
            return
        if initial_delay_s is None or isinstance(initial_delay_s, bool):
            delay_s = 900.0
        else:
            parsed = float(initial_delay_s)
            delay_s = 900.0 if not math.isfinite(parsed) else max(1.0, parsed)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if getattr(loop, "is_closed", lambda: False)():
            return
        self._cloud_room_sync_handle = loop.call_later(delay_s, self._on_cloud_room_sync_timer)
    async def async_sync_cloud_rooms(
        self,
        updated_rooms: Mapping[str, Mapping[str, str]] | None = None,
        *,
        force: bool = False,
    ) -> int:
        """Apply Xiaomi Cloud room renames/moves to HA device_registry and live hub metadata."""
        if not updated_rooms or getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return 0
        from homeassistant.helpers import area_registry as ar, device_registry as dr

        dev_reg = dr.async_get(self.hass)
        area_reg = ar.async_get(self.hass)
        sig_cache = getattr(self, "_dev_reg_sig", None)
        moved = 0
        for did, change in updated_rooms.items():
            if getattr(self, "_stopped", False) or did in self.excluded or not isinstance(change, Mapping):
                continue
            new_room = str(change.get("room") or "").strip()
            old_room = str(change.get("old_room") or "").strip()
            new_home = str(change.get("home") or "").strip()
            if not new_room:
                continue
            hub_info = self.hub.device(did)
            if hub_info is not None and isinstance(getattr(hub_info, "extra", None), dict):
                hub_info.extra["room"] = new_room
                if new_home:
                    hub_info.extra["home"] = new_home
            dev = self._lookup_ha_device(dev_reg, did)
            if dev is None:
                continue
            cur_area_id = getattr(dev, "area_id", None)
            cur_area_name = ""
            if cur_area_id:
                cur_area = area_reg.async_get_area(cur_area_id)
                cur_area_name = str(getattr(cur_area, "name", "") or "").strip()
            if cur_area_name == new_room:
                continue
            if force or not cur_area_id or (old_room and cur_area_name == old_room):
                area = area_reg.async_get_or_create(new_room)
                dev_reg.async_update_device(dev.id, area_id=area.id)
                if isinstance(sig_cache, dict):
                    sig_cache.pop(did, None)
                moved += 1
                _LOG.info(
                    "Synced Mi Home room change for %s: %s -> %s",
                    did,
                    cur_area_name or "<none>",
                    new_room,
                )
        if moved > 0 and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
            with contextlib.suppress(Exception):
                self.panel_push("devices", self.devices_payload())
        return moved
    def _authoritative_cloud_dids(self) -> set[str] | None:
        """Return the current Xiaomi Cloud DID set when logged in with a non-empty snapshot."""
        acct = getattr(self, "account", None)
        if acct is None:
            return None
        if not (getattr(acct, "logged_in", False) or getattr(acct, "api", None) is not None):
            return None
        acct_data = getattr(acct, "data", None)
        if not isinstance(acct_data, Mapping):
            return None
        cloud_dids = {
            str(r["did"]).strip()
            for r in (acct_data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did") and str(r["did"]).strip()
        }
        return cloud_dids or None
    _BOOT_RECONCILE_PROTECT_S: float = 180.0

    def _local_sources_of(self, did: str) -> set[str]:
        """Return non-cloud local transport kind names currently recorded for ``did`` in ``hub``."""
        hub = getattr(self, "hub", None)
        if hub is None or not did:
            return set()
        raw: Any = None
        sv_fn = getattr(hub, "sources_view", None)
        if callable(sv_fn):
            with contextlib.suppress(Exception):
                raw = sv_fn(did)
        if not raw:
            s_fn = getattr(hub, "sources", None)
            if callable(s_fn):
                with contextlib.suppress(Exception):
                    raw = s_fn(did)
        if not raw:
            dev_fn = getattr(hub, "device", None)
            info = dev_fn(did) if callable(dev_fn) else None
            raw = getattr(info, "sources", None) if info is not None else None
        if not raw or not isinstance(raw, Iterable) or isinstance(raw, (str, bytes)):
            return set()
        return {k for item in raw if (k := sa.kind_str(item)) in LOCAL_KINDS}

    def _has_active_local_source(
        self,
        did: str,
        *,
        require_live_for_explicit_remove: bool = False,
    ) -> bool:
        """Return True when ``did`` is currently backed by an active non-cloud local transport."""
        if not did:
            return False
        local_srcs = self._local_sources_of(did)
        hub = getattr(self, "hub", None)
        dev_fn = getattr(hub, "device", None) if hub is not None else None
        info = dev_fn(did) if callable(dev_fn) else None
        if require_live_for_explicit_remove and info is not None and getattr(info, "online", None) is False:
            return False
        try:
            transports = list(self._router_transports())
        except Exception:
            transports = []
        from .core.device_notices import _is_ecosystem_transport

        if not local_srcs:
            for _, t in transports:
                if getattr(t, "_stopped", False) or getattr(t, "_stopping", False):
                    continue
                k = sa.kind_str(getattr(t, "kind", ""))
                if k not in LOCAL_KINDS or (k == "miio_lan" and _is_ecosystem_transport(t)):
                    continue
                can_reach = getattr(t, "can_reach", None)
                if callable(can_reach):
                    with contextlib.suppress(Exception):
                        if can_reach(did):
                            return True
            return False

        for k in local_srcs:
            trs_k = [
                t
                for _, t in transports
                if sa.kind_str(getattr(t, "kind", "")) == k
                and not getattr(t, "_stopped", False)
                and not getattr(t, "_stopping", False)
                and (k != "miio_lan" or not _is_ecosystem_transport(t))
            ]
            if not trs_k:
                return True
            for t in trs_k:
                if k == "central_mips":
                    t_devs = getattr(t, "_devices", None)
                    if isinstance(t_devs, Mapping):
                        if did in t_devs and (
                            getattr(t, "_devlist_known", True) or not require_live_for_explicit_remove
                        ):
                            return True
                        continue
                elif k == "xiaomihub":
                    t_devs = getattr(t, "_devs", None)
                    if t_devs is None:
                        t_devs = getattr(t, "_devices", None)
                    if isinstance(t_devs, Mapping):
                        if did in t_devs:
                            cloud_absent_xiaomi = False
                            if _is_xiaomi_cloud_did(did):
                                cloud_dids = self._authoritative_cloud_dids()
                                if cloud_dids is not None and did not in cloud_dids:
                                    cloud_absent_xiaomi = True
                            if cloud_absent_xiaomi:
                                conf = getattr(t, "is_device_confirmed_online", None)
                                if callable(conf):
                                    if not conf(did):
                                        continue
                                elif getattr(t_devs.get(did), "online", None) is False:
                                    continue
                            elif require_live_for_explicit_remove:
                                conf = getattr(t, "is_device_confirmed_online", None)
                                cr = getattr(t, "can_reach", None)
                                if callable(conf) and not conf(did) and not (callable(cr) and cr(did)):
                                    continue
                            return True
                        continue
                elif k == "gateway_root":
                    b_devs = getattr(getattr(t, "bridge", None), "devices", None)
                    if isinstance(b_devs, Mapping):
                        if did in b_devs:
                            return True
                        continue
                elif k == "miio_lan":
                    m_devs = getattr(t, "_devs", None)
                    m_children = getattr(t, "_children", None)
                    if isinstance(m_devs, Mapping) or isinstance(m_children, Mapping):
                        if (isinstance(m_devs, Mapping) and did in m_devs) or (
                            isinstance(m_children, Mapping) and did in m_children
                        ):
                            return True
                        continue
                elif k == "esphome_mesh":
                    st_devs = getattr(getattr(t, "state", None), "devices", None)
                    if isinstance(st_devs, Mapping):
                        if (
                            did in st_devs
                            and did not in (getattr(t, "_reset_dids", None) or ())
                            and did not in (getattr(t, "_unreachable_dids", None) or ())
                        ):
                            need_live = require_live_for_explicit_remove
                            if not need_live and _is_xiaomi_cloud_did(did):
                                cloud_dids = self._authoritative_cloud_dids()
                                if cloud_dids is not None and did not in cloud_dids:
                                    need_live = True
                            if need_live:
                                conf = getattr(t, "is_device_confirmed_online", None)
                                if callable(conf) and not conf(did):
                                    continue
                            return True
                        continue
                can_reach = getattr(t, "can_reach", None)
                has_push = getattr(t, "has_push", None)
                if callable(can_reach):
                    with contextlib.suppress(Exception):
                        if can_reach(did):
                            return True
                if callable(has_push):
                    with contextlib.suppress(Exception):
                        if has_push(did):
                            return True
                if not callable(can_reach) and not callable(has_push):
                    return True
        return False

    def _is_boot_protected_local_did(self, did: str) -> bool:
        """Return True during the bounded startup window while known local sources are still loading."""
        pending_boot_fn = getattr(self, "_has_pending_local_boot", None)
        if callable(pending_boot_fn):
            with contextlib.suppress(Exception):
                if pending_boot_fn(did):
                    return True
        started_at = float(getattr(self, "_started_at", 0.0) or 0.0)
        protect_s = float(getattr(self, "_BOOT_RECONCILE_PROTECT_S", 180.0) or 180.0)
        if started_at > 0.0 and (time.monotonic() - started_at) >= protect_s:
            return False
        notices = getattr(self, "notices", None)
        known = getattr(notices, "known", None) if notices is not None else None
        rec = known.get(did) if isinstance(known, Mapping) else None
        if not isinstance(rec, Mapping):
            return False
        hist_local = {
            k
            for s in (rec.get("sources") or ())
            if isinstance(s, str) and (k := sa.kind_str(s)) in LOCAL_KINDS
        }
        if not hist_local:
            return False
        reported = getattr(notices, "reported_kinds", None) or ()
        pending = hist_local - {sa.kind_str(r) for r in reported}
        if not pending:
            return False
        try:
            transports = list(self._router_transports())
        except Exception:
            transports = []
        if not transports:
            return True
        from .core.device_notices import _is_ecosystem_transport

        for k in pending:
            if k == "ble":
                if getattr(getattr(self, "stack", None), "ble", None) is not None:
                    return True
                continue
            trs_k = [
                t
                for _, t in transports
                if sa.kind_str(getattr(t, "kind", "")) == k
                and not getattr(t, "_stopped", False)
                and not getattr(t, "_stopping", False)
                and (k != "miio_lan" or not _is_ecosystem_transport(t))
            ]
            if not trs_k:
                if (
                    k == "esphome_mesh"
                    and callable(getattr(self, "is_esphome_enabled", None))
                    and self.is_esphome_enabled()
                ):
                    return True
                continue
            for t in trs_k:
                if (
                    k == "central_mips"
                    and getattr(t, "_devlist_known", False)
                    and isinstance(getattr(t, "_devices", None), Mapping)
                    and did not in t._devices
                ):
                    continue
                if k == "xiaomihub":
                    t_devs = getattr(t, "_devs", None)
                    if t_devs is None:
                        t_devs = getattr(t, "_devices", None)
                    if isinstance(t_devs, Mapping) and getattr(getattr(t, "health", None), "connected", False):
                        if did not in t_devs:
                            continue
                        conf = getattr(t, "is_device_confirmed_online", None)
                        if callable(conf) and not conf(did):
                            continue
                if k == "esphome_mesh" and (
                    getattr(getattr(t, "state", None), "_loaded", False)
                    or getattr(getattr(t, "health", None), "connected", False)
                ):
                    st_devs = getattr(getattr(t, "state", None), "devices", None)
                    if isinstance(st_devs, Mapping):
                        if did not in st_devs:
                            continue
                        conf = getattr(t, "is_device_confirmed_online", None)
                        if (
                            getattr(getattr(t, "health", None), "connected", False)
                            and callable(conf)
                            and not conf(did)
                        ):
                            continue
                return True
        return False

    def _detach_cloud_sources(self, did: str) -> None:
        """Strip cloud transport sources from ``hub`` and active cloud transports when a local device leaves cloud scope."""
        from unihome.core.types import TransportKind

        hub = getattr(self, "hub", None)
        detach_fn = getattr(hub, "detach_sources", None) if hub is not None else None
        if callable(detach_fn):
            with contextlib.suppress(Exception):
                detach_fn(did, (TransportKind.CLOUD_HTTP, TransportKind.CLOUD_MQTT))
        for t in getattr(getattr(self, "stack", None), "transports", None) or ():
            kind = getattr(t, "kind", None)
            if kind is TransportKind.CLOUD_HTTP:
                devs = getattr(t, "_devices", None)
                if isinstance(devs, dict):
                    devs.pop(did, None)
                seeded = getattr(t, "_seeded_dids", None)
                if isinstance(seeded, set):
                    seeded.discard(did)
                conf = getattr(t, "_confirmed_online_dids", None)
                if isinstance(conf, dict):
                    conf.pop(did, None)
            elif kind is TransportKind.CLOUD_MQTT:
                unwatch_fn = getattr(t, "unwatch", None)
                known = getattr(t, "_known_dids", ()) or ()
                watched = getattr(t, "_watched", ()) or ()
                pending = getattr(t, "_pending_watch", ()) or ()
                if (
                    not getattr(self, "_stopped", False)
                    and callable(unwatch_fn)
                    and (did in known or did in watched or did in pending)
                ):
                    if getattr(self, "_tasks", None) is not None and callable(getattr(self, "_spawn", None)):
                        self._spawn(unwatch_fn(did), name="unihome_unwatch_cloud_did")
                    elif _util.has_running_loop():
                        from unihome.net.engine import spawn_bg_task

                        tasks = getattr(self, "_tasks", None)
                        if tasks is None:
                            tasks = set()
                            self._tasks = tasks
                        spawn_bg_task(tasks, unwatch_fn(did), name="unihome_unwatch_cloud_did")

    async def async_reconcile_cloud_deleted_devices(self) -> int:
        """Prune Xiaomi Cloud DIDs present in hub/HA registry but missing from the cloud snapshot."""
        if getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return 0
        cloud_dids = self._authoritative_cloud_dids()
        if cloud_dids is None:
            return 0
        notices = getattr(self, "notices", None)
        ensure_notices = getattr(notices, "async_ensure_loaded", None) if notices is not None else None
        if callable(ensure_notices):
            with contextlib.suppress(Exception):
                await ensure_notices()
        deleted_set = getattr(self, "_cloud_deleted_dids", None)
        if deleted_set is None:
            deleted_set = set()
            self._cloud_deleted_dids = deleted_set
        deleted_set.difference_update(cloud_dids)
        candidates: list[str] = []
        seen: set[str] = set()

        def _consider(raw_did: Any) -> None:
            did = str(raw_did or "").strip()
            if not did or did in seen or not _is_xiaomi_cloud_did(did) or did in cloud_dids:
                return
            seen.add(did)
            if self._has_active_local_source(did):
                deleted_set.discard(did)
                self._detach_cloud_sources(did)
                return
            if self._is_boot_protected_local_did(did):
                return
            candidates.append(did)

        for raw_did in list(getattr(self.hub, "devices", None) or ()):
            _consider(raw_did)
        entry = getattr(self, "entry", None)
        entry_id = getattr(entry, "entry_id", None) if entry is not None else None
        if entry_id:
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(self.hass)
            entries_fn = getattr(dr, "async_entries_for_config_entry", None)
            if callable(entries_fn):
                for dev in entries_fn(dev_reg, entry_id):
                    for ident in getattr(dev, "identifiers", None) or ():
                        if len(ident) == 2 and ident[0] == DOMAIN:
                            _consider(ident[1])
        if not candidates:
            return 0
        return await self.async_sync_cloud_removed_devices(candidates, explicit_cloud_remove=False)

    async def async_sync_cloud_removed_devices(
        self,
        removed_dids: Iterable[str] | None = None,
        *,
        explicit_cloud_remove: bool = True,
    ) -> int:
        """Remove Mi Home cloud-deleted devices from HA registry, entities, router, and hub."""
        if not removed_dids or getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return 0
        acct = getattr(self, "account", None)
        acct_data = getattr(acct, "data", None) if acct is not None else None
        still_present = {
            str(r["did"]).strip()
            for r in (acct_data.get("devices") or ())
            if isinstance(r, Mapping) and r.get("did") and str(r["did"]).strip()
        } if isinstance(acct_data, Mapping) else set()
        deleted_set = getattr(self, "_cloud_deleted_dids", None)
        if deleted_set is None:
            deleted_set = set()
            self._cloud_deleted_dids = deleted_set
        removed = 0
        seen: set[str] = set()
        for raw_did in removed_dids:
            if getattr(self, "_stopped", False):
                break
            did = str(raw_did or "").strip()
            if not did or did in seen:
                continue
            seen.add(did)
            if not _is_xiaomi_cloud_did(did):
                continue
            if did in still_present:
                deleted_set.discard(did)
                continue
            if self._has_active_local_source(
                did,
                require_live_for_explicit_remove=explicit_cloud_remove,
            ):
                deleted_set.discard(did)
                self._detach_cloud_sources(did)
                continue
            if not explicit_cloud_remove and self._is_boot_protected_local_did(did):
                continue
            deleted_set.add(did)
            had_hub_dev = self.hub.device(did) is not None
            dropped = await self.async_drop_device(did, keep_hub_device=False)
            if dropped > 0 or had_hub_dev:
                removed += 1
                _LOG.info("Removed Mi Home deleted device %s from UniHome", did)
        if removed > 0 and not getattr(self, "_stopped", False) and getattr(self, "_panel_subs", None):
            with contextlib.suppress(Exception):
                self.panel_push("devices", self.devices_payload())
            with contextlib.suppress(Exception):
                rows = self.transport_rows()
                self.panel_push("status", {
                    "counts": self.counts(),
                    "transports": rows,
                    "hubs": self.hubs_payload(rows),
                    "excluded": len(self.excluded),
                })
        return removed
    @property
    def esphome(self) -> Any:
        if self._esphome is None:
            return self._ensure_esphome()
        return self._esphome

    @esphome.setter
    def esphome(self, value: Any) -> None:
        self._esphome = value
    def _ensure_esphome(self) -> Any:
        if self._esphome is not None:
            return self._esphome
        from unihome.platforms.esphome import EspHomeManager

        esp_opt = self.option("esphome") or {}
        mgr = EspHomeManager(
            idle_ttl_s=float(esp_opt.get("idle_ttl_s") or 120.0),
            persistent=bool(esp_opt.get("persistent", True)),
        )
        ble = getattr(getattr(self, "stack", None), "ble", None)
        ingest = getattr(ble, "ingest_advertisement", None)
        set_ble_cb = getattr(mgr, "set_ble_adv_callback", None)
        if callable(ingest) and callable(set_ble_cb):
            set_ble_cb(ingest)
        self._esphome = mgr
        return mgr
    @property
    def esphome_bridge(self) -> Any:
        if self._esphome_bridge is None:
            from .bridges.esphome import EspHomeHaBridge

            self._esphome_bridge = EspHomeHaBridge(self)
        return self._esphome_bridge

    @esphome_bridge.setter
    def esphome_bridge(self, value: Any) -> None:
        self._esphome_bridge = value
    def _yaml_options_ref(self) -> Any:
        hass = getattr(self, "hass", None)
        hass_data = getattr(hass, "data", None)
        if not isinstance(hass_data, Mapping):
            return None
        dom = hass_data.get(DOMAIN)
        if not isinstance(dom, Mapping):
            return None
        return dom.get(DATA_YAML_OPTIONS)
    @property
    def options(self) -> dict[str, Any]:
        raw = self.entry.options
        yaml_opts = self._yaml_options_ref()
        if (
            self._opt_merged is None
            or self._opt_raw is None
            or raw != self._opt_raw
            or (yaml_opts or {}) != (self._opt_yaml or {})
        ):
            self._opt_src = raw
            self._opt_raw = fast_copy(dict(raw))
            self._opt_yaml_src = yaml_opts
            self._opt_yaml = fast_copy(dict(yaml_opts)) if isinstance(yaml_opts, Mapping) else {}
            base = merge_yaml_options(self._opt_raw, self._opt_yaml) if self._opt_yaml else self._opt_raw
            self._opt_merged = merged_options(base)
        return fast_copy(self._opt_merged)
    def option(self, key: str, default: Any = None) -> Any:
        """``self.options.get(key, default)`` from the cached merged view. Containers come back
        as copies, so a caller can never change the cache."""
        raw = self.entry.options
        yaml_opts = self._yaml_options_ref()
        rebuild = self._opt_raw is None or self._opt_merged is None
        if not rebuild:
            if raw is self._opt_src:
                cur_val = raw.get(key, _MISSING)
                prev_val = self._opt_raw.get(key, _MISSING)
                if cur_val != prev_val or type(cur_val) is not type(prev_val):
                    rebuild = True
                elif key == "ble_bindkeys":
                    cur_bk = raw.get("bindkeys", _MISSING)
                    prev_bk = self._opt_raw.get("bindkeys", _MISSING)
                    if cur_bk != prev_bk or type(cur_bk) is not type(prev_bk):
                        rebuild = True
            elif raw != self._opt_raw:
                rebuild = True
            else:
                self._opt_src = raw
        if not rebuild:
            if yaml_opts is not self._opt_yaml_src:
                if (yaml_opts or {}) != (self._opt_yaml or {}):
                    rebuild = True
                else:
                    self._opt_yaml_src = yaml_opts
            elif key in ("ai", "features") and isinstance(yaml_opts, Mapping):
                if yaml_opts.get(key, _MISSING) != (self._opt_yaml or {}).get(key, _MISSING):
                    rebuild = True
        if rebuild:
            self._opt_src = raw
            self._opt_raw = fast_copy(dict(raw))
            self._opt_yaml_src = yaml_opts
            self._opt_yaml = fast_copy(dict(yaml_opts)) if isinstance(yaml_opts, Mapping) else {}
            base = merge_yaml_options(self._opt_raw, self._opt_yaml) if self._opt_yaml else self._opt_raw
            self._opt_merged = merged_options(base)
        v = self._opt_merged.get(key, default)
        return fast_copy(v)
    def is_esphome_enabled(self) -> bool:
        """Return True unless built-in ESPHome integration is explicitly disabled."""
        return esphome_enabled(getattr(getattr(self, "entry", None), "options", None))

    def start(self) -> None:
        self._started_at = time.monotonic()
        prop, event, avail, devices = sa.bus_topics()
        self._unsubs += [
            self.bus.subscribe(devices, self.notices.on_devices),
            self.bus.subscribe(devices, self._on_devices_refresh),
            self.bus.subscribe(prop, self._on_prop),
            self.bus.subscribe(event, self._on_event),
            self.bus.subscribe(avail, self._on_avail),
            self.hub.on_device(self._on_device),
        ]
        on_spec = getattr(self.hub, "on_spec", None)
        if callable(on_spec):
            unsub_spec = on_spec(self._on_spec)
            if callable(unsub_spec):
                self._unsubs.append(unsub_spec)
        ha_bus = getattr(self.hass, "bus", None)
        listen = getattr(ha_bus, "async_listen", None)
        if callable(listen):
            self._unsubs.append(listen("device_registry_updated", self._on_ha_reg_updated))
            self._unsubs.append(listen("area_registry_updated", self._on_ha_reg_updated))
            self._unsubs.append(listen("entity_registry_updated", self._on_entity_reg_updated))
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).addHandler(self.logs)
        if self.account is not None:
            self.account.on_auth_error = self._on_auth_error
            self.account.on_auth_ok = self._on_auth_ok
        self.supervisor.start()
        sgcc_opt = self.option("sgcc")
        if self.attached_sgcc is not None or (isinstance(sgcc_opt, Mapping) and sgcc_opt.get("enabled")):
            self.sgcc.start()
        self.apply_ble_discovery_options()
        if self.option("ble_mesh_reset_self_heal", True):
            self._spawn(self._async_load_mesh_self_heal_if_saved())
        self.start_ble_mesh_self_heal_watchdog()
        vid_opt = self.option("video")
        if self.attached_video is not None or (
            isinstance(vid_opt, Mapping)
            and vid_opt.get("enabled", True) is not False
            and (
                vid_opt.get("sources")
                or vid_opt.get("lock_cameras")
                or (isinstance(vid_opt.get("archive"), Mapping) and vid_opt["archive"].get("enabled"))
            )
        ):
            self.video.start()
        self._start_seed_load()
        self._spawn(self.notices.async_start())
        if self.account is not None:
            self._spawn(self._async_warm_product_names())
        if self.is_esphome_enabled():
            self._spawn(self._async_start_esphome())
        if getattr(self, "_router_ble", None) is not None or self.option("ble_ssh_proxies"):
            self._spawn(self.router_ble.start())
        self.reconfigure_auto_trim()
        self.reconfigure_cloud_room_sync(initial_delay_s=60.0)
        if _INTEGRATION_VERSION is None and callable(getattr(self.hass, "async_add_executor_job", None)):
            self._spawn(_util.run_blocking(self.hass, integration_version), name="unihome_warm_version")
    def _start_seed_load(self) -> None:
        if getattr(self, "_stopped", False) or getattr(self, "_seeds_loaded", False):
            return
        if getattr(self, "_seed_load_task", None) is not None:
            return
        router = getattr(getattr(self, "stack", None), "router", None)
        if router is None or getattr(self, "hass", None) is None:
            self._seeds_loaded = True
            return
        bg = getattr(getattr(self, "entry", None), "async_create_background_task", None)
        if callable(bg):
            t = bg(self.hass, self._run_seed_load(), "unihome_seed_load")
        elif callable(hbg := getattr(self.hass, "async_create_background_task", None)):
            t = hbg(self._run_seed_load(), name="unihome_seed_load")
        else:
            t = self.hass.async_create_task(self._run_seed_load())
        self._seed_load_task = t
        self._tasks.add(t)
        t.add_done_callback(self._on_task_done)
    async def _run_seed_load(self) -> int:
        try:
            router = getattr(getattr(self, "stack", None), "router", None)
            if router is None or getattr(self, "hass", None) is None:
                return 0
            return await async_load_seeds(self.hass, router)
        finally:
            self._seeds_loaded = True
            self._seed_load_task = None
    async def _async_ensure_seeds(self) -> int:
        if getattr(self, "_seeds_loaded", False):
            return 0
        task = getattr(self, "_seed_load_task", None)
        if task is not None:
            if not task.done():
                try:
                    return await asyncio.shield(task)
                except Exception:
                    return 0
            return 0
        return await self._run_seed_load()
    def _ui_lang(self) -> str:
        return str(getattr(getattr(self.hass, "config", None), "language", "") or "zh")
    def _allow_product_names_io(self) -> bool:
        """Never open ``product_names.json.gz`` synchronously on HA's event loop."""
        from unihome.core.customizes.product_names import (
            _use_rodata_product_names,
            is_product_names_cached,
            load_product_names,
        )

        if is_product_names_cached() or _use_rodata_product_names():
            return True
        hass = getattr(self, "hass", None)
        if hass is not None and callable(getattr(hass, "async_add_executor_job", None)):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return True
            task = getattr(self, "_product_names_preload_task", None)
            if (task is None or task.done()) and not getattr(self, "_stopped", False):
                async def _preload() -> None:
                    try:
                        await _util.run_blocking(hass, load_product_names)
                    finally:
                        self._product_names_preload_task = None

                t = self._spawn(_preload(), background=True, name="unihome_product_names_preload")
                self._product_names_preload_task = t
            return False
        return True
    def product_name(self, model: str | None, *, lang: str | None = None) -> str:
        if not model:
            return ""
        m = str(model).strip()
        if not m:
            return ""
        extra = getattr(self, "_product_names", None)
        if extra is not None:
            ev = extra.get(m)
            if isinstance(ev, str):
                ev_s = ev.strip()
                if ev_s:
                    return ev_s
        resolved_lang = lang or self._ui_lang()
        is_zh = str(resolved_lang or "zh").strip().lower().startswith("zh")
        active = getattr(self, "_active_product_names", None)
        if active:
            hit = active.get((is_zh, m))
            if hit:
                return hit
        from unihome.core.customizes.product_names import product_name as _pname

        return _pname(
            model,
            lang=resolved_lang,
            extra=extra,
            allow_io=self._allow_product_names_io(),
        )
    def model_names_map(self, models: Iterable[str], *, lang: str | None = None) -> dict[str, str]:
        from unihome.core.customizes.product_names import disambiguate_model_names

        return disambiguate_model_names(
            models,
            lang=lang or self._ui_lang(),
            extra=getattr(self, "_product_names", None),
            allow_io=self._allow_product_names_io(),
        )
    async def _async_warm_product_names(self) -> None:
        if self.account is None or getattr(self, "_stopped", False) or getattr(self, "hass", None) is None:
            return
        if self._product_names_warming:
            return
        self._product_names_warming = True
        try:
            from homeassistant.helpers import aiohttp_client
            from homeassistant.helpers.storage import Store
            from unihome.core.customizes.product_names import (
                _use_rodata_product_names,
                async_fetch_product_names,
                is_queryable_miot_model,
                load_product_names,
                product_name as _rodata_pname,
            )

            if getattr(self, "_product_names", None) is None:
                self._product_names = {}
            store = getattr(self, "_product_names_store", None)
            if store is None:
                store = self._product_names_store = Store(self.hass, 1, f"{DOMAIN}.product_names")
            if not self._product_names_loaded:
                try:
                    raw = await store.async_load()
                    if isinstance(raw, Mapping):
                        for k, v in raw.items():
                            if isinstance(k, str) and isinstance(v, str):
                                self._product_names.setdefault(k, v)
                except Exception:
                    pass
                self._product_names_loaded = True

            cands = sorted({
                str(d.model).strip()
                for d in self.hub.devices.values()
                if getattr(d, "model", None)
                and is_queryable_miot_model(d.model)
                and str(d.model).strip() not in self._product_names
            })
            if not cands:
                return
            if _use_rodata_product_names():
                def _missing_rodata() -> list[str]:
                    return [m for m in cands if not _rodata_pname(m, lang="zh", allow_io=True)]

                missing = await _util.run_blocking(self.hass, _missing_rodata)
            else:
                zh_map, _en_map = await _util.run_blocking(self.hass, load_product_names)
                missing = [m for m in cands if m not in zh_map]
            if not missing:
                return
            session = aiohttp_client.async_get_clientsession(self.hass)
            fetched = await async_fetch_product_names(session, missing)
            if not fetched or getattr(self, "_stopped", False):
                return
            self._product_names.update(fetched)
            with contextlib.suppress(Exception):
                await store.async_save(self._product_names)
            named_models = {m for m, nm in fetched.items() if nm}
            if named_models:
                for d in list(self.hub.devices.values()):
                    if d.model in named_models and d.did not in self.excluded:
                        self.async_register_device(d)
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOG.debug("product name warm failed: %s", type(err).__name__)
        finally:
            self._product_names_warming = False
    async def _async_load_mesh_self_heal_if_saved(self) -> None:
        if getattr(self, "_stopped", False) or getattr(self, "entry", None) is None:
            return
        if getattr(self, "_mesh_self_healer", None) is None:
            eid = str(getattr(self.entry, "entry_id", "") or "")
            skey = f"unihome.{eid}.mesh_self_heal"
            stores_mem = (getattr(self.hass, "data", None) or {}).get("_stores")
            has_mem = isinstance(stores_mem, Mapping) and skey in stores_mem
            if not has_mem:
                cfg_path = getattr(getattr(self.hass, "config", None), "path", None)
                if callable(cfg_path):
                    try:
                        spath = Path(cfg_path(".storage", skey))
                        if not await _util.run_blocking(self.hass, spath.is_file):
                            return
                    except Exception:
                        pass
        await self.mesh_self_healer.async_load()
        if getattr(self.mesh_self_healer, "_pending_reset_macs", None):
            self.schedule_ble_mesh_self_heal(delay_s=3.0)
    async def _async_start_esphome(self) -> None:
        if getattr(self, "_stopped", False) or not self.is_esphome_enabled():
            return
        from .ecosystems import async_sync_esphome_specs

        try:
            esp_opt = self.option("esphome") or {}
            await async_sync_esphome_specs(
                self.hass,
                self.esphome,
                yaml_dir=str(esp_opt.get("yaml_dir") or ""),
                options=self.options,
            )
            if getattr(self, "_stopped", False):
                return
            nids = self.esphome.node_ids()
            if nids:
                try:
                    from homeassistant.components import zeroconf as ha_zc

                    zc = await ha_zc.async_get_instance(self.hass)
                    if getattr(self, "_stopped", False):
                        return
                    self.esphome.set_zeroconf_instance(zc)
                except Exception:
                    pass
            if getattr(self, "_stopped", False):
                return
            for nid in nids:
                self.esphome_bridge.sync_node_entities(nid, only_domain="update")
            if self.mesh_pool is not None and self._mesh_mgr_detach is None:
                attach = getattr(self.mesh_pool, "attach_esphome_manager", None)
                if callable(attach):
                    self._mesh_mgr_detach = attach(self.esphome)
            if self.esphome.persistent and not getattr(self, "_stopped", False):
                await self.esphome.start_persistent()
            if getattr(self, "_stopped", False):
                return
            with contextlib.suppress(Exception):
                await self.async_reconcile_esphome_shadow_devices()
            if nids:
                self._spawn(self.esphome_bridge.async_refresh_versions())
                self._schedule_esphome_room_warmup()
        except Exception as err:
            _LOG.warning("ESPHome startup failed: %s", err)
    async def async_ensure_esphome_mesh_ready(
        self,
        *,
        sync_keys: bool = True,
        replay_bt: bool = True,
    ) -> tuple[Any, Any]:
        """Dynamically create/attach/start ESPHome Mesh transport when keys or proxies arrive post-boot."""
        if getattr(self, "_stopped", False):
            return None, None
        from .ecosystems.payload import find_mesh_pool_and_transport
        from unihome.core.types import TransportKind

        pool, mesh_tr = find_mesh_pool_and_transport(self)
        esp_opt = self.option("esphome") or {}
        proxies_cfg: list[dict[str, Any]] = []
        for p in esp_opt.get("proxies") or ():
            if not isinstance(p, Mapping) or p.get("enabled") is False:
                continue
            host = str(p.get("host") or "").strip()
            if not host:
                continue
            row: dict[str, Any] = {"host": host, "port": int(p.get("port") or 6053)}
            pid = str(p.get("proxy_id") or p.get("node_id") or p.get("name") or "").strip()
            if pid:
                row["proxy_id"] = pid
                row["name"] = str(p.get("name") or pid)
            if p.get("noise_psk"):
                row["noise_psk"] = str(p["noise_psk"])
            if p.get("mac"):
                row["mac"] = str(p["mac"]).strip().upper()
            proxies_cfg.append(row)

        if mesh_tr is None and self.stack is not None:
            tr_map = getattr(self.stack, "options", {}).setdefault("transports", {})
            cfg = tr_map.setdefault(TransportKind.ESPHOME_MESH, {"enabled": None})
            opts = cfg.setdefault("options", {})
            opts["allow_shared_manager"] = True
            cfg_dir = getattr(getattr(self.hass, "config", None), "config_dir", None)
            if cfg_dir:
                opts.setdefault("state_path", str(Path(str(cfg_dir)) / ".storage" / "unihome_mesh_state.json"))
            if proxies_cfg:
                opts["proxies"] = proxies_cfg
            rescan_fn = getattr(self.stack, "rescan", None)
            if callable(rescan_fn):
                try:
                    await rescan_fn()
                except Exception as err:
                    _LOG.warning("ESPHome Mesh rescan failed: %s", err)
                if getattr(self, "_stopped", False):
                    return pool, mesh_tr
            pool, mesh_tr = find_mesh_pool_and_transport(self)

        if getattr(self, "_stopped", False):
            return pool, mesh_tr

        if pool is not None:
            if getattr(self, "mesh_pool", None) is None:
                self.mesh_pool = pool
            if self._mesh_mgr_detach is None and self.is_esphome_enabled():
                attach = getattr(pool, "attach_esphome_manager", None)
                if callable(attach):
                    self._mesh_mgr_detach = attach(self.esphome)
            if getattr(self, "_router_ble", None) is not None:
                excl_fn = getattr(pool, "set_excluded_sources", None)
                ids_fn = getattr(self._router_ble, "proxy_ids", None)
                if callable(excl_fn) and callable(ids_fn):
                    excl_fn(ids_fn())
            add_fn = getattr(pool, "add_proxy", None)
            if callable(add_fn):
                existing_cfgs = getattr(pool, "_configs", {}) or {}
                shared_nodes = getattr(pool, "_shared_nodes", set()) or set()
                for row in proxies_cfg:
                    pkey = str(row.get("proxy_id") or row.get("name") or f"{row['host']}:{row['port']}")
                    if pkey not in shared_nodes and (
                        pkey not in existing_cfgs or (row.get("mac") and not getattr(existing_cfgs[pkey], "mac", ""))
                    ):
                        add_fn(dict(row))
            if not getattr(pool, "_running", False) and not getattr(self, "_stopped", False):
                start_fn = getattr(pool, "start", None)
                if callable(start_fn):
                    try:
                        res = start_fn()
                        if inspect.isawaitable(res):
                            await res
                    except Exception as err:
                        _LOG.debug("ESPHome Mesh pool start skipped: %s", err)
                    if getattr(self, "_stopped", False):
                        return pool, mesh_tr

        if getattr(self, "_stopped", False):
            return pool, mesh_tr

        if sync_keys and mesh_tr is not None:
            sk_fn = getattr(mesh_tr, "sync_keys", None)
            if callable(sk_fn):
                try:
                    sk_fn()
                except Exception as err:
                    _LOG.debug("ESPHome Mesh sync_keys failed: %s", err)

        if replay_bt:
            ble_src = getattr(self.stack, "ble_source", None) if self.stack is not None else None
            replay_fn = getattr(ble_src, "replay_mesh_proxies", None) if ble_src is not None else None
            if callable(replay_fn):
                replay_fn()
            if pool is not None:
                recheck = getattr(pool, "recheck_nearby_network_matches", None)
                if callable(recheck):
                    recheck()
                if getattr(pool, "_candidates", None) and not getattr(pool, "has_active_gatt", False):
                    wake = getattr(pool, "_gatt_wake", None)
                    if wake is not None:
                        wake.set()

        return pool, mesh_tr
    def _schedule_esphome_room_warmup(self, *, delay_s: float = 25.0) -> None:
        """Schedule a one-shot proximity room check after ESPHome proxies warm up BLE scan data."""
        if (
            getattr(self, "_stopped", False)
            or getattr(self, "entry", None) is None
            or not self.option("auto_assign_ble_mesh_room", True)
            or getattr(self, "_esphome_room_warmup_handle", None) is not None
        ):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def _fire() -> None:
            self._esphome_room_warmup_handle = None
            if not getattr(self, "_stopped", False):
                self._spawn(self.async_assign_esphome_rooms())

        self._esphome_room_warmup_handle = loop.call_later(delay_s, _fire)
    async def async_stop(self) -> None:
        if getattr(self, "_stop_done", False):
            return
        running = getattr(self, "_stop_task", None)
        me = asyncio.current_task()
        if running is not None and not running.done() and running is not me:
            try:
                await asyncio.shield(running)
            except asyncio.CancelledError:
                if me is not None and me.cancelling():
                    raise
            except Exception:
                pass
            return
        lock = getattr(self, "_stop_lock", None)
        if lock is None:
            lock = self._stop_lock = asyncio.Lock()
        async with lock:
            if getattr(self, "_stop_done", False):
                return
            self._stop_task = me
            try:
                await self._async_stop_impl()
                self._stop_done = True
            finally:
                if getattr(self, "_stop_task", None) is me:
                    self._stop_task = None

    async def _async_stop_impl(self) -> None:
        self._stopped = True
        local_ev = getattr(self, "_local_ready_ev", None)
        if local_ev is not None:
            local_ev.set()
        self.supervisor.stop()
        self.supervisor.issues.clear_all()
        me = asyncio.current_task()
        early_tasks = [t for t in tuple(self._tasks) if t is not me and not t.done()]
        for t in early_tasks:
            t.cancel()
        if self.account is not None:
            self.account.on_auth_error = None
            self.account.on_auth_ok = None
        for u in self._unsubs:
            with contextlib.suppress(Exception):
                u()
        self._unsubs.clear()
        for name in ("unihome", "custom_components.unihome"):
            logging.getLogger(name).removeHandler(self.logs)
        self.logs.listeners.clear()
        shared_log_h = getattr(self, "_shared_log_handle", None)
        if shared_log_h is not None:
            shared_log_h.cancel()
            self._shared_log_handle = None
        shared_log_pending = getattr(self, "_shared_log_pending", None)
        if shared_log_pending is not None:
            shared_log_pending.clear()
            self._shared_log_pending = None
        self._shared_log_cb = None
        for cancel_log in tuple(getattr(self, "_log_cancels", ())):
            with contextlib.suppress(Exception):
                cancel_log()
        log_cancels = getattr(self, "_log_cancels", None)
        if log_cancels is not None:
            log_cancels.clear()
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if self._sample_handle is not None:
            self._sample_handle.cancel()
            self._sample_handle = None
        if getattr(self, "_health_handle", None) is not None:
            self._health_handle.cancel()
            self._health_handle = None
        if getattr(self, "_trim_handle", None) is not None:
            self._trim_handle.cancel()
            self._trim_handle = None
        if getattr(self, "_cloud_stat_handle", None) is not None:
            self._cloud_stat_handle.cancel()
            self._cloud_stat_handle = None
        if getattr(self, "_esphome_room_warmup_handle", None) is not None:
            self._esphome_room_warmup_handle.cancel()
            self._esphome_room_warmup_handle = None
        er_handles = getattr(self, "_enable_refresh_handles", None)
        if er_handles:
            for handle in er_handles.values():
                handle.cancel()
            er_handles.clear()
        stop_timeout = max(0.02, float(getattr(self, "_STOP_TIMEOUT_S", 5.0) or 5.0))
        poll_task, self._poll_task = self._poll_task, None
        if poll_task is not None and not poll_task.done():
            poll_task.cancel()
            try:
                async with asyncio.timeout(min(3.0, stop_timeout)):
                    await poll_task
            except asyncio.CancelledError:
                cur_task = asyncio.current_task()
                if cur_task is not None and cur_task.cancelling():
                    raise
            except TimeoutError:
                _LOG.warning("poll task timed out after %.1fs during stop", min(3.0, stop_timeout))
            except Exception:
                _LOG.debug("poll task raised during stop", exc_info=True)
        self._cancel_auto_trim_handle()
        self._cancel_cloud_room_sync_handle()
        self._cancel_vrf_confirm_timers()
        self._cancel_vrf_read_tasks()
        vrf_inflight = getattr(self, "_vrf_inflight", None)
        if vrf_inflight is not None:
            vrf_inflight.clear()
        vrf_pilot = getattr(self, "_vrf_pilot", None)
        if vrf_pilot is not None:
            vrf_pilot.clear()
        self._poll_backoff.clear()
        fast_bo = getattr(self, "_fast_occ_backoff", None)
        if fast_bo is not None:
            fast_bo.clear()
        fast_lan = getattr(self, "_fast_lan_state", None)
        if fast_lan is not None:
            fast_lan.clear()
        fast_lan_inf = getattr(self, "_fast_lan_inflight", None)
        if fast_lan_inf is not None:
            fast_lan_inf.clear()
        meter_at = getattr(self, "_meter_poll_at", None)
        if meter_at is not None:
            meter_at.clear()
        unpushed_at = getattr(self, "_unpushed_poll_at", None)
        if unpushed_at is not None:
            unpushed_at.clear()
        catchup_at = getattr(self, "_catchup_poll_at", None)
        if catchup_at is not None:
            catchup_at.clear()
        self._dirty.clear()
        state_only = getattr(self, "_dirty_state_only", None)
        if state_only is not None:
            state_only.clear()
        self._panel_subs.clear()
        self._listeners.clear()
        ent_listeners = getattr(self, "_ent_listeners", None)
        if ent_listeners is not None:
            ent_listeners.clear()
        ent_prop_idx = getattr(self, "_ent_prop_idx", None)
        if ent_prop_idx is not None:
            ent_prop_idx.clear()
        coal = getattr(self, "_native_prop_coalescer", None)
        if coal is not None:
            coal.clear()
        if getattr(self, "_pending_props", None):
            self._pending_props.clear()
        self._prop_notify_scheduled = False
        if getattr(self, "_ble_discover_handle", None) is not None:
            self._ble_discover_handle.cancel()
            self._ble_discover_handle = None
        self.stop_ble_mesh_self_heal_watchdog()
        room_handles = getattr(self, "_room_assign_handles", None)
        if room_handles:
            for h in list(room_handles.values()):
                h.cancel()
            room_handles.clear()

        async def _bounded_stop(label: str, target: Any, timeout_s: float = stop_timeout) -> None:
            try:
                async with asyncio.timeout(timeout_s):
                    await sa.maybe_await(target() if callable(target) else target)
            except TimeoutError:
                _LOG.warning("%s timed out after %.1fs during stop", label, timeout_s)
            except Exception:
                _LOG.debug("%s did not stop cleanly", label)

        trim_h = getattr(self, "_post_trim_handle", None)
        if trim_h is not None:
            trim_h.cancel()
            self._post_trim_handle = None
        sup_reads = getattr(self.supervisor, "reads", None)
        if callable(getattr(sup_reads, "async_stop", None)):
            await _bounded_stop(
                "supervisor reads",
                lambda: sup_reads.async_stop(timeout=min(2.0, stop_timeout)),
                min(2.5, stop_timeout),
            )
        def_task = getattr(self, "_deferred_add_task", None)
        self._deferred_add_task = None
        if def_task is not None and not def_task.done():
            def_task.cancel()
        healer = getattr(self, "_mesh_self_healer", None)
        if healer is not None and callable(getattr(healer, "async_close", None)):
            await _bounded_stop("mesh self healer", healer.async_close, min(3.0, stop_timeout))
        if getattr(self, "light_groups", None) is not None:
            await _bounded_stop("light group manager", self.light_groups.async_stop)
        if self.attached_video is not None:
            await _bounded_stop("video manager", self.attached_video.async_stop)
        if self.attached_router_wan is not None:
            rw = self._router_wan
            self._router_wan = None
            shut = getattr(rw, "async_shutdown", None)
            if callable(shut):
                await _bounded_stop("router_wan coordinator", shut)
        if self.attached_smartcore is not None:
            await _bounded_stop("smartcore omni", self.attached_smartcore.async_stop)
        if getattr(self, "notices", None) is not None:
            await _bounded_stop("device notices", self.notices.async_stop)
        try:
            if self._esphome_bridge is not None:
                self._esphome_bridge.close()
        except Exception:
            _LOG.debug("esphome bridge did not close cleanly")
        detach_mesh, self._mesh_mgr_detach = getattr(self, "_mesh_mgr_detach", None), None
        if callable(detach_mesh):
            with contextlib.suppress(Exception):
                detach_mesh()
        esp = getattr(self, "_esphome", None)
        if esp is not None:
            set_ble_cb = getattr(esp, "set_ble_adv_callback", None)
            if callable(set_ble_cb):
                with contextlib.suppress(Exception):
                    set_ble_cb(None)
            await _bounded_stop("esphome manager", esp.async_close)
        sgcc_bridge, self.sgcc_bridge = getattr(self, "sgcc_bridge", None), None
        if sgcc_bridge is not None and callable(getattr(sgcc_bridge, "close", None)):
            with contextlib.suppress(Exception):
                sgcc_bridge.close()
        if self.attached_sgcc is not None:
            await _bounded_stop("sgcc hub", self.attached_sgcc.async_close)
        if getattr(self, "_router_ble", None) is not None:
            await _bounded_stop(
                "router BLE proxy manager",
                lambda: self._router_ble.stop(restore_router=False),
            )
        self._seed_load_task = None
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            with contextlib.suppress(Exception):
                trim_mgr(panel_active=False)
        heavy_read_at = getattr(self, "_heavy_read_at", None)
        if heavy_read_at is not None:
            heavy_read_at.clear()
        last_seen = getattr(self, "last_seen", None)
        if last_seen is not None:
            last_seen.clear()
        for cache_attr in (
            "_dev_reg_sig",
            "_active_product_names",
            "_known_catalog_models",
            "_ble_checked_unknown_macs",
            "_bridged_ha_cache",
            "_vrf_group_cache",
            "latency_history",
        ):
            cache_obj = getattr(self, cache_attr, None)
            if cache_obj is not None:
                cache_obj.clear()
        self._ext_reg_idx = None
        self._ext_reg_idx_fp = None
        _trim_all_caches(_spec_loader_of(self))
        router = getattr(getattr(self, "stack", None), "router", None)
        if router is not None and getattr(self, "hass", None) is not None:
            await _bounded_stop("latency seed save", lambda: async_save_seeds(self.hass, router), min(3.0, stop_timeout))
        try:
            await _bounded_stop("transport stack", self.stack.stop, max(stop_timeout, min(8.0, stop_timeout * 1.6)))
        finally:
            try:
                from unihome.net.io_hub import async_close_io_hub
            except Exception:
                async_close_io_hub = None  # type: ignore[assignment]
            if async_close_io_hub is not None:
                await _bounded_stop("native io hub", async_close_io_hub, min(3.0, stop_timeout))
            close = getattr(self.account, "async_close", None)
            if callable(close):
                await _bounded_stop("cloud account", close, stop_timeout)
            rem_tasks = [t for t in dict.fromkeys((*early_tasks, *tuple(self._tasks))) if t is not me and not t.done()]
            for t in rem_tasks:
                t.cancel()
            if rem_tasks:
                try:
                    async with asyncio.timeout(3.0):
                        await asyncio.gather(*rem_tasks, return_exceptions=True)
                except TimeoutError:
                    _LOG.warning("runtime background tasks did not finish within 3.0s")
            self._tasks.clear()
            trigger_dids = getattr(self, "_trigger_dids", None)
            if isinstance(trigger_dids, dict):
                trigger_dids.clear()
            dom_data = getattr(getattr(self, "hass", None), "data", None)
            if isinstance(dom_data, dict):
                dom_bucket = dom_data.get(DOMAIN)
                if isinstance(dom_bucket, dict):
                    td_map = dom_bucket.get("_trigger_dids")
                    if isinstance(td_map, dict):
                        eid_key = str(getattr(getattr(self, "entry", None), "entry_id", "") or "_default")
                        if not td_map.get(eid_key):
                            td_map.pop(eid_key, None)
    def _spawn(
        self,
        coro: Any,
        *,
        background: bool = True,
        name: str | None = None,
    ) -> asyncio.Task[Any] | None:
        if getattr(self, "_stopped", False):
            if asyncio.iscoroutine(coro):
                coro.close()
            return None
        t: asyncio.Task[Any] | None = None
        if background:
            entry_bg = getattr(getattr(self, "entry", None), "async_create_background_task", None)
            if callable(entry_bg):
                t = entry_bg(self.hass, coro, name or "unihome_bg")
            else:
                hass_bg = getattr(self.hass, "async_create_background_task", None)
                if callable(hass_bg):
                    t = hass_bg(coro, name=name or "unihome_bg")
        if t is None:
            t = self.hass.async_create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._on_task_done)
        return t
    def _schedule_memory_trim(self, delay_s: float = 45.0) -> None:
        if getattr(self, "_stopped", False):
            return
        if getattr(self, "_trim_handle", None) is not None:
            self._trim_handle.cancel()
            self._trim_handle = None
        loop = getattr(self.hass, "loop", None)
        if loop is not None:
            self._trim_handle = loop.call_later(delay_s, self._trim_memory)
    @callback
    def _trim_memory(self) -> None:
        self._trim_handle = None
        if getattr(self, "_stopped", False):
            return
        router = getattr(getattr(self, "stack", None), "router", None)
        if router is not None and getattr(self, "hass", None) is not None:
            self._spawn(async_save_seeds(self.hass, router, min_interval_s=1800.0))
        loader = getattr(getattr(self, "hub", None), "specs", None)
        trim = getattr(loader, "trim_caches", None)
        if callable(trim):
            with contextlib.suppress(Exception):
                trim()
        panel_active = bool(getattr(self, "_panel_subs", None))
        mgr = getattr(self, "manager", None)
        trim_mgr = getattr(mgr, "trim_caches", None)
        if callable(trim_mgr):
            with contextlib.suppress(Exception):
                trim_mgr(panel_active=panel_active)
        if not panel_active:
            with contextlib.suppress(Exception):
                self._bridged_ha_cache.clear()
            lat = getattr(self, "latency_history", None)
            if isinstance(lat, dict):
                lat.clear()
            with contextlib.suppress(Exception):
                from .core import settings as _settings
                from unihome.core.customizes.catalog import clear_market_cache
                from unihome.core.customizes.product_names import (
                    clear_product_names_cache,
                    is_product_names_cached,
                    load_product_names,
                )
                from unihome.core.customizes.store import clear_caches as clear_cust_caches

                clear_schema = getattr(_settings, "clear_schema_cache", None)
                if callable(clear_schema):
                    clear_schema()
                if is_product_names_cached():
                    zh_map, en_map = load_product_names(allow_io=False)
                    active_names: dict[tuple[bool, str], str] = {}
                    known_models: set[str] = set()
                    devices = getattr(getattr(self, "hub", None), "devices", None) or {}
                    for d in devices.values():
                        m = str(getattr(d, "model", "") or "").strip()
                        if not m:
                            continue
                        zh_val = zh_map.get(m) or en_map.get(m) or ""
                        en_val = en_map.get(m) or zh_map.get(m) or ""
                        if zh_val:
                            active_names[(True, m)] = zh_val
                        if en_val:
                            active_names[(False, m)] = en_val
                        if m in zh_map:
                            known_models.add(m)
                    self._active_product_names = active_names
                    self._known_catalog_models = known_models
                clear_product_names_cache()
                clear_market_cache()
                clear_cust_caches()
    async def _async_add_dids_paced(
        self,
        dids: list[str],
        *,
        batch_size: int = 24,
        concurrency: int = 6,
        pause_s: float = 0.04,
    ) -> int:
        if not dids or getattr(self, "_stopped", False):
            return 0
        sem = asyncio.Semaphore(concurrency)

        async def _add_one(did: str) -> int:
            if getattr(self, "_stopped", False):
                return 0
            async with sem:
                if getattr(self, "_stopped", False):
                    return 0
                return await self.async_add_device(did, force_retry=True)

        total = 0
        step = max(1, batch_size)
        for idx in range(0, len(dids), step):
            if getattr(self, "_stopped", False):
                break
            chunk = dids[idx:idx + step]
            total += sum(await asyncio.gather(*(_add_one(did) for did in chunk)))
            if pause_s > 0.0 and idx + step < len(dids) and not getattr(self, "_stopped", False):
                await asyncio.sleep(pause_s)
        return total
    def _has_panel_subs(self) -> bool:
        return bool(getattr(self, "_panel_subs", None)) or "panel_push" in getattr(self, "__dict__", ())
    async def _async_finish_deferred_add(self, dids: list[str]) -> None:
        try:
            self._bulk_adding = True
            try:
                await self._async_add_dids_paced(dids, batch_size=24, concurrency=6, pause_s=0.04)
            finally:
                self._bulk_adding = False
            if getattr(self, "_stopped", False):
                return
            self.apply_pins()
            if self._has_panel_subs():
                with contextlib.suppress(Exception):
                    self.panel_push("devices", self.devices_payload())
            if getattr(self, "entry", None) is not None and self.option("auto_enable_switch_flex_mode", False):
                self.schedule_switch_flex_mode()
            self._schedule_memory_trim()
            self._deferred_add_task = None
            self.schedule_post_setup_trim(delay_s=1.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.debug("deferred batch device add stopped early", exc_info=True)
        finally:
            self._deferred_add_task = None
    async def async_add_all(self, *, background_threshold: int = 0) -> int:
        await self._async_ensure_seeds()
        with contextlib.suppress(Exception):
            await self.async_reconcile_esphome_shadow_devices()
        await self._async_sync_transport_exclusions()
        with contextlib.suppress(Exception):
            await self.async_reconcile_cloud_deleted_devices()

        included_dids = [did for did in list(self.hub.devices) if not self._judge(did)]

        def _priority_key(did: str) -> tuple[int, int]:
            dev = self.hub.device(did)
            model = str(getattr(dev, "model", "") or "").lower()
            is_gw = 0 if any(tok in model for tok in (".gateway.", ".hub", ".router.")) else 1
            has_spec = 0 if self.hub.spec_for(did) is not None else 1
            return (is_gw, has_spec)

        included_dids.sort(key=_priority_key)
        self._initial_sync_done = True
        if getattr(self, "_router_ble", None) is not None:
            with contextlib.suppress(Exception):
                self._router_ble.push_tracked_macs()
        if background_threshold > 0 and len(included_dids) > background_threshold:
            first_count = min(48, background_threshold)
            first_batch = included_dids[:first_count]
            rest_batch = included_dids[first_count:]
            self._bulk_adding = True
            try:
                n = await self._async_add_dids_paced(first_batch, batch_size=24, concurrency=6, pause_s=0.04)
            finally:
                self._bulk_adding = False
            if rest_batch and not getattr(self, "_stopped", False):
                self._deferred_add_task = self._spawn(self._async_finish_deferred_add(rest_batch))
            else:
                if getattr(self, "entry", None) is not None and self.option("auto_enable_switch_flex_mode", False):
                    self.schedule_switch_flex_mode()
                self._schedule_memory_trim()
                self.schedule_post_setup_trim(delay_s=1.0)
            return n
        pause_s = 0.04 if len(included_dids) > 32 else 0.0
        self._bulk_adding = True
        try:
            n = await self._async_add_dids_paced(included_dids, batch_size=24, concurrency=6, pause_s=pause_s)
        finally:
            self._bulk_adding = False
        if getattr(self, "entry", None) is not None and self.option("auto_enable_switch_flex_mode", False):
            self.schedule_switch_flex_mode()
        self._schedule_memory_trim()
        return n


def _host_of(t: Any) -> str:
    """The host a path talks to, when it has exactly one (central hub, gateway)."""
    cfg = getattr(t, "config", None)
    host = getattr(cfg, "host", None) or (getattr(t, "endpoint", None) or (None,))[0]
    return str(host) if isinstance(host, str) else ""


def _safe(fn: Any) -> Any:
    if not callable(fn):
        return None
    try:
        return fn()
    except Exception as e:
        return {"error": type(e).__name__}


_INTEGRATION_VERSION: str | None = None
_STALE_INTEGRATION_VERSION: str | None = None
_SPEC_PAGE_URL_FN: Callable[[str | None, str | None], str | None] | None = None
_TR_EXPLAIN_PAIR: tuple[Any, Any] | None = None


def _spec_page_url(model: str | None, urn: str | None) -> str | None:
    global _SPEC_PAGE_URL_FN
    fn = _SPEC_PAGE_URL_FN
    if fn is None:
        from unihome.core.spec import spec_page_url

        _SPEC_PAGE_URL_FN = fn = spec_page_url
    return fn(model, urn)


def _transport_router_explain() -> tuple[Any, Any]:
    global _TR_EXPLAIN_PAIR
    pair = _TR_EXPLAIN_PAIR
    if pair is None:
        try:
            from unihome.router.router import TransportRouter

            pair = _TR_EXPLAIN_PAIR = (TransportRouter, TransportRouter.explain)
        except Exception:
            return None, None
    return pair


def integration_version() -> str:
    global _INTEGRATION_VERSION, _STALE_INTEGRATION_VERSION
    if _INTEGRATION_VERSION is not None:
        return _INTEGRATION_VERSION
    import json

    try:
        _INTEGRATION_VERSION = str(
            json.loads((Path(__file__).parent / "manifest.json").read_text(encoding="utf-8"))["version"]
        )
        _STALE_INTEGRATION_VERSION = _INTEGRATION_VERSION
    except Exception:
        _INTEGRATION_VERSION = "0"
    return _INTEGRATION_VERSION


def reset_integration_version() -> None:
    """Clear the cached manifest version so in-place upgrades pick up new files on reload."""
    global _INTEGRATION_VERSION, _STALE_INTEGRATION_VERSION
    if _INTEGRATION_VERSION is not None:
        _STALE_INTEGRATION_VERSION = _INTEGRATION_VERSION
    _INTEGRATION_VERSION = None


def get_device_by_did(dev_reg: Any, did: str, config_entry_id: str | None = None) -> Any:
    """Resolve a HA DeviceEntry for ``(DOMAIN, did)`` by identifier."""
    return _util.get_device_by_did(dev_reg, did, config_entry_id)


def room_of(info: Any) -> str | None:
    extra = getattr(info, "extra", None) or {}
    room = extra.get("room") or extra.get("room_name")
    return str(room) if room else None


_FW_KEYS = ("fw_version", "cloud_fw_version", "fw_ver", "firmware_version", "firmware")
_NATIVE_PARSE_VERSION_KEY = getattr(
    __import__("unihome.core.native", fromlist=["get_native_core"]).get_native_core(),
    "parse_version_key",
    None,
)


def version_key(v: str) -> tuple[int, ...]:
    """``"1.4.1_0012"`` -> ``(1, 4, 1, 12)`` for ordering firmware versions."""
    if _NATIVE_PARSE_VERSION_KEY is not None:
        return _NATIVE_PARSE_VERSION_KEY(str(v))
    return tuple(int(x) for x in _DIGIT_RE.findall(v)[:8])


def sw_version(info: Any) -> str | None:
    """Newest firmware version any source reported (cloud list, central hub, LAN info)."""
    extra = getattr(info, "extra", None) or {}
    found: list[str] = []
    for src in (extra, extra.get("extra") if isinstance(extra.get("extra"), Mapping) else {}):
        for k in _FW_KEYS:
            v = src.get(k)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
                found.append(str(v).strip()[:64])
    if not found:
        return None
    return max(found, key=version_key)     # max keeps the first of equal keys


def manufacturer(model: str | None) -> str:
    vendor = (model or "").split(".", 1)[0].lower()
    return {
        "lumi": "Aqara",
        "yeelink": "Yeelight",
        "zhimi": "Smartmi",
        "chuangmi": "Chuangmi",
        "roborock": "Roborock",
        "dreame": "Dreame",
        "narwa": "Narwal",
        "narwal": "Narwal",
        "yunwhale": "Narwal",
        "dmaker": "Dmaker",
        "gree": "Gree",
        "midea": "Midea",
        "daikin": "Daikin",
        "aux": "AUX",
        "broadlink": "Broadlink",
        "tuya": "Tuya",
        "haier": "Haier",
        "zhonghong": "ZhongHong",
        "aqara": "Aqara",
        "bosch": "Bosch",
        "siemens": "Siemens",
        "neff": "Neff",
        "gaggenau": "Gaggenau",
        "homeconnect": "Bosch / Siemens",
        "tplink": "TP-Link",
        "shelly": "Shelly",
        "yeelight": "Yeelight",
        "wiz": "WiZ",
        "hue": "Philips Hue",
        "signify": "Philips Hue",
    }.get(vendor, "Xiaomi")


_bind_runtime_domains(sys.modules[__name__])
