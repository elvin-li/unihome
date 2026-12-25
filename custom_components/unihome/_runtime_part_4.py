# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get("__load_split_active__"):
    from . import runtime as _pm
    globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith("__")})


HISTORY = 60                 # latency samples kept per path (panel sparkline)
SAMPLE_S = 10.0              # how often a latency sample is taken while the panel is open
HEAVY_PROP_TTL_S = 300.0     # min refresh interval (s) for cached heavy router/diagnostic props
FAST_OCCUPANCY_POLL_S = 5.0  # fast sync cadence (s) for unpushed mains-powered occupancy sensors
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

        miio2miot.clear_cache()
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
    if did.startswith("blt."):
        if info is None:
            return True
        proto = str(getattr(info, "protocol", "") or "").strip().lower()
        model_low = str(getattr(info, "model", "") or "").strip().lower()
        if not (proto in ("mesh", "ble_mesh") and model_low in _MAINS_OCCUPANCY_MODELS):
            return True
    spec_fn = getattr(hub, "spec_for", None)
    spec = spec_fn(did) if callable(spec_fn) else None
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
            with contextlib.suppress(Exception):
                spec_arg = spec if hasattr(spec, "services") else None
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
